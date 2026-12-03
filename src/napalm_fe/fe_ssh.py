"""NAPALM driver for Extreme Networks Fabric Engine over SSH (``fe_ssh``).

The SSH transport of the Fabric Engine driver: Netmiko (device type
``extreme_vsp``) and the CLI's ``show`` commands. It works without the
OpenAPI (any 9.x release, no Premier license) and has what only the CLI
shows: interface counters, CPU / memory / temperature, BGP, NTP state, the
configuration as text and ``cli()``. Read-only: it never changes the
configuration. Getters, names and values are those of the OpenAPI driver
(``fe``) where the CLI has the same data.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple, Union

from napalm.base import models
from napalm.base.exceptions import CommandErrorException, ConnectionClosedException
from napalm.base.helpers import mac as napalm_mac
from napalm.base.helpers import sanitize_configs
from napalm.base.netmiko_helpers import netmiko_args

from napalm_fe import cli_parsers as parsers
from napalm_fe.base import FEDriverBase

logger = logging.getLogger(__name__)

# Extreme renamed VOSS (VSP Operating System Software) to Fabric Engine;
# Netmiko still calls it "extreme_vsp".
NETMIKO_DEVICE_TYPE = "extreme_vsp"

# Output that shows that the CLI rejected a command. Fabric Engine 9.4 also
# reports errors as e.g. "Error: The VRF Name entered does not correspond to
# any VRF" (no "%"), sometimes after a BEL.
CLI_ERROR_RE = re.compile(
    r"% (?:Invalid input|Incomplete command|Ambiguous command|Unrecognized command|Cannot |Error)"
    r"|^[\s\x07]*Error\s*:",
    re.M,
)

# All VRFs (0 = GlobalRouter, 512 = MgmtRouter); the switch skips the IDs it
# does not have ("Info: No VRF exists with id: 2-511")
ALL_VRFS = "vrfids 0-512"

# Lines of "show running-config" / the saved config file that change on every
# call; removed so that get_config() output is stable.
CONFIG_VOLATILE_LINES = (
    r"^\*+[ \t]*$",
    r"^[ \t]*Command Execution Time:.*$",
    r"^Preparing to Display Configuration.*$",
    r"^# \w{3} \w{3} +\d+ \d+:\d+:\d+ \d{4}.*$",
)

# Filters for get_config(sanitized=True). They only match within a line
# ([ \t] instead of \s) so that they never swallow the following line.
SANITIZE_FILTERS = {
    r'^([ \t]*snmp-server community[ \t]+)"?[^"\s]+"?': r"\1<removed>",
    r'^([ \t]*ntp authentication-key[ \t]+\d+[ \t]+\S+[ \t]+)"?[^"\s]+"?': r"\1<removed>",
    r'((?<![-\w])key[ \t]+)"?[^"\s]+"?': r"\1<removed>",
    r'(\bsecret[ \t]+)"?[^"\s]+"?': r"\1<removed>",
    # "password hash sha2" is a setting, not a secret
    r'(\bpassword[ \t]+)(?!hash\b)"?[^"\s]+"?': r"\1<removed>",
    # SNMPv3 user auth / privacy passwords
    r"^([ \t]*snmp-server user\b.*?\b(?:md5|sha|sha2|sha256|sha384|sha512)[ \t]+)\S+": (
        r"\1<removed>"
    ),
    r"^([ \t]*snmp-server user\b.*?\b(?:aes|aes192|aes256|des|3des)[ \t]+)\S+": r"\1<removed>",
}


def _mac(value: str) -> str:
    """MAC address in NAPALM's format, ``""`` if empty."""
    return napalm_mac(value) if value else ""


class FESSHDriver(FEDriverBase):
    """NAPALM driver for Extreme Networks Fabric Engine (SSH)."""

    platform = "fe_ssh"

    def __init__(
        self,
        hostname: str,
        username: str,
        password: str,
        timeout: int = 60,
        optional_args: Optional[Dict] = None,
    ) -> None:
        """Constructor.

        Supported ``optional_args``: the Netmiko arguments (``port``,
        ``secret``, ``key_file``, ``ssh_config_file``, ...) and

        * ``startup_config_file``: the file ``get_config`` returns as the
          ``startup`` configuration (default: the boot configuration the
          switch uses, ``show boot config choice``).
        """
        super().__init__(hostname, username, password, timeout, optional_args)
        self.startup_config_file: Optional[str] = self.optional_args.get("startup_config_file")
        self.force_no_enable = bool(self.optional_args.get("force_no_enable", False))
        self.netmiko_optional_args = netmiko_args(self.optional_args)
        self.device: Any = None

    # ------------------------------------------------------------------
    # Connection handling and transport primitives: everything that talks
    # to Netmiko is here.
    # ------------------------------------------------------------------

    def open(self) -> None:
        """Open the SSH connection (privileged EXEC mode)."""
        self.device = self._netmiko_open(
            NETMIKO_DEVICE_TYPE, netmiko_optional_args=self.netmiko_optional_args
        )

    def close(self) -> None:
        """Close the SSH connection."""
        if self.device is not None:
            self._netmiko_close()
            self.device = None

    def is_alive(self) -> models.AliveDict:
        """Whether the SSH connection is still usable."""
        if self.device is None:
            return {"is_alive": False}
        try:
            # an ASCII NUL keeps the session alive; then ask the transport
            self.device.write_channel(chr(0))
            return {"is_alive": bool(self.device.remote_conn.transport.is_active())}
        except (OSError, EOFError, AttributeError):
            return {"is_alive": False}

    def _ssh(self) -> Any:
        if self.device is None:
            raise ConnectionClosedException("Not connected to the device, call open() first")
        return self.device

    def _send_command(self, command: str, read_timeout: Optional[int] = None) -> str:
        """Send a command and return its output (without the "Please widen
        the terminal" hint). Large tables can take longer than Netmiko's 10 s
        default: the driver ``timeout`` applies."""
        logger.debug("%s: sending %r", self.hostname, command)
        try:
            output = str(
                self._ssh().send_command(command, read_timeout=read_timeout or self.timeout)
            )
        except (OSError, EOFError) as exc:
            raise ConnectionClosedException(str(exc)) from exc
        return re.sub(r"^Please widen the terminal.*$", "", output, flags=re.M).strip()

    def _show(self, command: str) -> str:
        """Send a ``show`` command of a getter; a CLI error is raised."""
        output = self._send_command(command)
        if CLI_ERROR_RE.search(output):
            raise CommandErrorException(f"{command!r} failed: {output.strip()}")
        return output

    def cli(
        self, commands: List[str], encoding: str = "text"
    ) -> Dict[str, Union[str, Dict[str, Any]]]:
        """Run commands and return their output by command.

        CLI errors are returned as output (not raised), so that the caller
        sees the switch's own message.
        """
        if encoding != "text":
            raise NotImplementedError(f"{encoding} is not a supported encoding")
        if not isinstance(commands, list):
            raise TypeError("Please enter a valid list of commands!")
        return {command: self._send_command(command) for command in commands}

    # ------------------------------------------------------------------
    # Getters
    # ------------------------------------------------------------------

    def _facts(self) -> Dict[str, Any]:
        """``show sys-info`` and ``show ip dns`` (default domain name)."""
        info = parsers.parse_sys_info(self._show("show sys-info"))
        domain = parsers.parse_domain_name(self._show("show ip dns"))
        hostname = info.get("SysName", "")
        return {
            "hostname": hostname,
            "fqdn": f"{hostname}.{domain}" if hostname and domain else hostname,
            "vendor": "Extreme Networks",
            "model": info.get("ModelName", ""),
            "serial_number": info.get("Serial#", ""),
            "os_version": parsers.parse_os_version(info.get("SysDescr", "")),
            "uptime": parsers.parse_uptime(info.get("SysUpTime", "")),
        }

    def get_environment(self) -> models.EnvironmentDict:
        """Return fans, temperatures, power supplies, CPU and memory.

        ``show sys-info`` (sensors without a description are ``Sensor <n>``;
        no power capacity / output: -1), ``show khi performance cpu`` (current
        utilization per slot) and ``... memory`` (bytes, summed over all
        slots; ``available_ram`` is the total).
        """
        output = self._show("show sys-info")
        return {
            "fans": parsers.parse_sys_info_fans(output),
            "temperature": parsers.parse_sys_info_temperature(output),
            "power": parsers.parse_sys_info_power(output),
            "cpu": parsers.parse_khi_cpu(self._show("show khi performance cpu")),
            "memory": parsers.parse_khi_memory(self._show("show khi performance memory")),
        }  # type: ignore[return-value]

    def _ip_rows(self) -> List[Dict[str, str]]:
        return parsers.parse_ip_interface_rows(self._show(f"show ip interface {ALL_VRFS}"))

    def get_interfaces(self) -> Dict[str, models.InterfaceDict]:
        """Return all interfaces: ports, MLTs and IP interfaces.

        * ports (``show interfaces gigabitEthernet``): description = port
          name; ``last_flapped`` from the time of the last state change
          (``Port State``) and the switch's clock (``Command Execution
          Time``); a port without link reports its highest advertised speed
        * MLTs (``show mlt``): description = MLT name, up if a member is up,
          speed = sum of the members that are up, MTU = the ports' (system)
          MTU; no admin state
        * IP interfaces (``show ip interface``: ``Vlan10``, ``Clip1``,
          ``mgmt-oob``): state from that table, the MAC address of a VLAN
          interface from ``show vlan advance``, ``mgmt-oob`` from ``show
          interfaces mgmt``. A brouter port's IP is on the port itself. No
          MTU for VLAN interfaces in the CLI (-1).
        """
        output = self._show("show interfaces gigabitEthernet")
        now = parsers.command_execution_time(output)
        ports = parsers.parse_interfaces(output)
        names = parsers.parse_interfaces_name(output)
        changes = parsers.parse_port_state(output)
        advertised = parsers.parse_advertised_speeds(output)
        result: Dict[str, models.InterfaceDict] = {}
        for port, data in ports.items():
            name = names.get(port, {})
            last_flapped = -1.0
            if now and port in changes:
                last_flapped = max((now - changes[port]).total_seconds(), 0.0)
            result[port] = {
                "is_up": data["is_up"],
                "is_enabled": data["is_enabled"],
                "description": name.get("name", ""),
                "last_flapped": last_flapped,
                "speed": name.get("speed", 0.0) if data["is_up"] else advertised.get(port, 0.0),
                "mtu": data["mtu"],
                "mac_address": _mac(data["mac_address"]),
            }
        # one MTU for all ports (the system MTU); also for an MLT without members
        port_mtu = min((p["mtu"] for p in result.values()), default=-1)
        for mlt_id, mlt in parsers.parse_mlt(self._show("show mlt")).items():
            members = [result[p] for p in mlt["members"] if p in result]
            result[f"MLT-{mlt_id}"] = {
                "is_up": any(m["is_up"] for m in members),
                "is_enabled": True,
                "description": mlt["name"],
                "last_flapped": -1.0,
                "speed": sum((m["speed"] for m in members if m["is_up"]), 0.0),
                "mtu": port_mtu,
                "mac_address": "",
            }
        vlan_macs = parsers.parse_vlan_advance(self._show("show vlan advance"))
        mgmt = parsers.parse_interfaces(self._show("show interfaces mgmt")).get("mgmt", {})
        for row in self._ip_rows():
            intf = row["interface"]
            if intf in result:  # a brouter port, or a second address
                continue
            vlan = re.fullmatch(r"Vlan(\d+)", intf)
            mac = vlan_macs.get(int(vlan.group(1)), "") if vlan else ""
            mtu = -1
            if intf == "mgmt-oob" and mgmt:
                mac, mtu = mgmt["mac_address"], mgmt["mtu"]
            result[intf] = {
                "is_up": row["oper"].lower() == "up",
                "is_enabled": row["admin"].lower() == "enable",
                "description": "",
                "last_flapped": -1.0,
                "speed": 0.0,
                "mtu": mtu,
                "mac_address": _mac(mac),
            }
        return result

    def get_interfaces_ip(self) -> Dict[str, models.InterfacesIPDict]:
        """Return the IPv4 and IPv6 addresses of the IP interfaces (all VRFs)."""
        result: Dict[str, Dict] = {}
        for row in self._ip_rows():
            result.setdefault(row["interface"], {}).setdefault("ipv4", {})[row["ip"]] = {
                "prefix_length": parsers.netmask_to_prefixlen(row["mask"])
            }
        ipv6 = parsers.parse_ipv6_interfaces(self._show(f"show ipv6 address interface {ALL_VRFS}"))
        for intf, data in ipv6.items():
            result.setdefault(intf, {})["ipv6"] = data["ipv6"]
        return result

    def get_interfaces_counters(self) -> Dict[str, models.InterfaceCounterDict]:
        """Return the port counters.

        ``statistics`` has the octets, ``statistics verbose`` the unicast /
        multicast / broadcast packets, ``error`` the discards and receive
        errors; no transmit errors / discards (-1).
        """
        output = "\n".join(
            self._show(f"show interfaces gigabitEthernet {table}")
            for table in ("statistics", "statistics verbose", "error")
        )
        return parsers.parse_interface_counters(output)  # type: ignore[return-value]

    def _lldp_neighbors_detail(self) -> Dict[str, List[models.LLDPNeighborDetailDict]]:
        result: Dict[str, List] = {}
        for raw in parsers.parse_lldp_neighbors(self._show("show lldp neighbor")):
            result.setdefault(raw["local_port"], []).append(parsers.lldp_neighbor_to_napalm(raw))
        return result

    def get_arp_table(self, vrf: str = "") -> List[models.ARPTableDict]:
        """Return the ARP table of a VRF (default: GlobalRouter).

        The switch's own addresses are reported on their VLAN interface (a
        brouter port's on the port), the loopback's without an interface;
        broadcast entries are skipped. The TTL is not an age (-1).
        """
        command = f"show ip arp vrf {vrf}" if vrf else "show ip arp"
        return [
            {**entry, "mac": _mac(entry["mac"])}
            for entry in parsers.parse_arp_table(self._show(command))
        ]  # type: ignore[misc]

    def get_mac_address_table(self) -> List[models.MACAdressTable]:
        """Return the MAC address table (``learned`` = dynamic)."""
        return [
            {**entry, "mac": _mac(entry["mac"])}
            for entry in parsers.parse_mac_address_table(self._show("show vlan mac-address-entry"))
        ]  # type: ignore[misc]

    def get_vlans(self) -> Dict[str, models.VlanDict]:
        """Return the VLANs (keyed by VLAN ID) and their member ports / MLTs.

        ``show vlan basic`` and ``show vlan members``; the members of an MLT
        are reported as the MLT (``show mlt``), after the ports. The internal VLANs the CLI
        hides (4092 ``Mgmt``, 4094 ``Null``) are not listed.
        """
        names = parsers.parse_vlan_basic(self._show("show vlan basic"))
        members = parsers.parse_vlan_members(self._show("show vlan members"))
        mlt_of = parsers.mlt_members(parsers.parse_mlt(self._show("show mlt")))
        # NAPALM annotates str keys, but its getter tests expect the VLAN ID (int)
        result: Dict[int, Dict[str, Any]] = {}
        for vid, name in names.items():
            ports = [p for p in members.get(vid, []) if p not in mlt_of]
            mlts = dict.fromkeys(mlt_of[p] for p in members.get(vid, []) if p in mlt_of)
            result[vid] = {"name": name, "interfaces": ports + list(mlts)}
        return result  # type: ignore[return-value]

    def get_ntp_servers(self) -> Dict[str, models.NTPServerDict]:
        """Return the NTP servers (``show ntp server``, also the one the cloud
        agent sets)."""
        return {server: {} for server in parsers.parse_ntp_servers(self._show("show ntp server"))}

    def get_ntp_stats(self) -> List[models.NTPStats]:
        """Return the state of the NTP servers (``show ntp statistics``)."""
        return parsers.parse_ntp_statistics(self._show("show ntp statistics"))  # type: ignore[return-value]

    def get_snmp_information(self) -> models.SNMPDict:
        """Return SNMP contact, location and chassis ID (``show sys-info``).

        The CLI never shows community strings, so ``community`` is empty.
        """
        info = parsers.parse_sys_info(self._show("show sys-info"))
        return {
            "chassis_id": info.get("Serial#", ""),
            "contact": info.get("SysContact", ""),
            "location": info.get("SysLocation", ""),
            "community": {},
        }

    def _network_instances(self) -> Dict[str, models.NetworkInstanceDict]:
        vrfs = parsers.parse_ip_vrf(self._show("show ip vrf"))
        members: Dict[str, Dict[str, Dict]] = {}
        for row in self._ip_rows():
            members.setdefault(row["vrf"].lower(), {})[row["interface"]] = {}
        return {
            name: {
                "name": name,
                "type": "DEFAULT_INSTANCE" if vrf_id == 0 else "L3VRF",
                "state": {"route_distinguisher": ""},
                "interfaces": {"interface": members.get(name.lower(), {})},
            }
            for name, vrf_id in vrfs.items()
        }

    def get_ipv6_neighbors_table(self) -> List[models.IPV6NeighborDict]:
        """Return the IPv6 neighbor table of all VRFs (with the switch's own
        addresses, as the switch lists them)."""
        return [
            {**entry, "mac": _mac(entry["mac"])}
            for entry in parsers.parse_ipv6_neighbors(self._show(f"show ipv6 neighbor {ALL_VRFS}"))
        ]  # type: ignore[misc]

    def get_users(self) -> Dict[str, models.UsersDict]:
        """Return the CLI accounts (``show cli username``).

        Levels: ``rwa`` 15, ``rw`` 14, ``l3`` 4, ``l2`` 3, ``l1`` 2, ``ro`` 1;
        a disabled account 0. The CLI shows no passwords and no SSH keys.
        """
        return parsers.parse_cli_username(self._show("show cli username"))  # type: ignore[return-value]

    def _routes(self) -> List[Dict[str, Any]]:
        """IPv4 and IPv6 routes of all VRFs and the management routes
        (``MgmtRouter``); no protocol attributes."""
        return parsers.parse_routes(
            "\n".join(
                self._show(command)
                for command in (
                    f"show ip route {ALL_VRFS}",
                    f"show ipv6 route {ALL_VRFS}",
                    "show mgmt ip route",
                )
            )
        )

    # ------------------------------------------------------------------
    # BGP (GlobalRouter)
    # ------------------------------------------------------------------

    def _bgp_neighbors(self) -> Tuple[Dict[str, str], List[Dict]]:
        """BGP summary, neighbors and route counts of the GlobalRouter."""
        summary = parsers.parse_bgp_summary(self._show("show ip bgp summary"))
        if not summary["local_as"]:
            return summary, []
        neighbors = parsers.parse_bgp_neighbors(self._show("show ip bgp neighbors"))
        for neighbor in neighbors:
            neighbor["accepted"] = neighbor["advertised"] = -1
            if neighbor.get("state") == "Established":
                address = neighbor["address"]
                neighbor["accepted"] = parsers.parse_bgp_route_count(
                    self._show(f"show ip bgp neighbors {address} routes")
                )
                neighbor["advertised"] = parsers.parse_bgp_route_count(
                    self._show(f"show ip bgp neighbors {address} advertised-routes")
                )
        return summary, neighbors

    def get_bgp_neighbors(self) -> Dict[str, models.BGPStateNeighborsPerVRFDict]:
        """Return the BGP neighbors of the GlobalRouter (``global``).

        Fabric Engine has no neighbor description. ``received_prefixes`` is
        not reported (-1); ``accepted_prefixes`` and ``sent_prefixes`` come
        from ``show ip bgp neighbors <ip> routes|advertised-routes``.
        """
        summary, neighbors = self._bgp_neighbors()
        if not summary["local_as"]:
            return {}
        peers = {
            n["address"]: {
                "local_as": int(summary["local_as"]),
                "remote_as": n["remote_as"],
                "remote_id": n.get("remote_id", ""),
                "is_up": n.get("state") == "Established",
                "is_enabled": n["settings"].get("admin-state") == "BGP ON",
                "description": "",
                "uptime": n.get("uptime", -1) if n.get("state") == "Established" else -1,
                "address_family": {
                    "ipv4": {
                        "received_prefixes": -1,
                        "accepted_prefixes": n["accepted"],
                        "sent_prefixes": n["advertised"],
                    }
                },
            }
            for n in neighbors
        }
        return {"global": {"router_id": summary["router_id"], "peers": peers}}  # type: ignore[dict-item]

    def get_bgp_neighbors_detail(
        self, neighbor_address: str = ""
    ) -> Dict[str, Dict[int, List[models.PeerDetailsDict]]]:
        """Return details of the GlobalRouter's BGP neighbors (``global``).

        Values ``show ip bgp neighbors`` does not show (ports, message
        counters, flaps, ...) are -1 / ``""``.
        """
        summary, neighbors = self._bgp_neighbors()
        if not summary["local_as"]:
            return {}
        result: Dict[int, List] = {}
        for n in neighbors:
            if neighbor_address and n["address"] != neighbor_address:
                continue
            settings = n["settings"]
            result.setdefault(n["remote_as"], []).append(
                {
                    "up": n.get("state") == "Established",
                    "local_as": int(summary["local_as"]),
                    "remote_as": n["remote_as"],
                    "router_id": summary["router_id"],
                    "local_address": "",
                    "routing_table": "global",
                    "local_address_configured": False,
                    "local_port": -1,
                    "remote_address": n["address"],
                    "remote_port": -1,
                    "multihop": settings.get("ebgp-multihop") == "enable",
                    "multipath": False,
                    "remove_private_as": settings.get("remove-private-as") == "enable",
                    "import_policy": settings.get("Route Policy In", ""),
                    "export_policy": settings.get("Route Policy Out", ""),
                    "input_messages": -1,
                    "output_messages": -1,
                    "input_updates": -1,
                    "output_updates": -1,
                    "messages_queued_out": -1,
                    "connection_state": n.get("state", ""),
                    "previous_connection_state": "",
                    "last_event": "",
                    "suppress_4byte_as": False,
                    "local_as_prepend": False,
                    "holdtime": parsers._to_int(settings.get("hold-time", "")),
                    "configured_holdtime": parsers._to_int(
                        settings.get("hold-time-configured", "")
                    ),
                    "keepalive": parsers._to_int(settings.get("keepalive-time", "")),
                    "configured_keepalive": parsers._to_int(
                        settings.get("keepalive-time-configured", "")
                    ),
                    "active_prefix_count": -1,
                    "received_prefix_count": -1,
                    "accepted_prefix_count": n["accepted"],
                    "suppressed_prefix_count": -1,
                    "advertised_prefix_count": n["advertised"],
                    "flap_count": -1,
                }
            )
        return {"global": result}

    def get_bgp_config(self, group: str = "", neighbor: str = "") -> models.BGPConfigGroupDict:
        """Return the BGP configuration of the GlobalRouter.

        Neighbors without a peer group are in the group ``_``; only the
        remote AS is read from the configuration, the other attributes have
        their NAPALM defaults.
        """
        config = parsers.parse_bgp_config(self._show("show running-config"))
        if config["local_as"] < 0:
            return {}  # type: ignore[typeddict-item]
        neighbors = {
            address: {
                "description": "",
                "import_policy": "",
                "export_policy": "",
                "local_address": "",
                "authentication_key": "",
                "nhs": False,
                "route_reflector_client": False,
                "local_as": config["local_as"],
                "remote_as": data["remote_as"],
                "prefix_limit": {},
            }
            for address, data in config["neighbors"].items()
            if not neighbor or address == neighbor
        }
        groups = {
            "_": {
                "type": "",
                "description": "",
                "apply_groups": [],
                "multihop_ttl": -1,
                "multipath": False,
                "local_address": "",
                "local_as": config["local_as"],
                "remote_as": -1,
                "import_policy": "",
                "export_policy": "",
                "remove_private_as": False,
                "prefix_limit": {},
                "neighbors": neighbors,
            }
        }
        if group:
            return {group: groups[group]} if group in groups else {}  # type: ignore[return-value]
        return groups  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def get_config(
        self,
        retrieve: str = "all",
        full: bool = False,
        sanitized: bool = False,
        format: str = "text",
    ) -> models.ConfigDict:
        """Return the running and / or startup configuration.

        ``full`` adds the defaults (``show running-config verbose``); there is
        no candidate configuration (``""``). The banner and timestamps are
        removed, so the text is stable.
        """
        if format != "text":
            raise NotImplementedError("Only 'text' format is supported")
        config: models.ConfigDict = {"running": "", "startup": "", "candidate": ""}
        if retrieve in ("all", "running"):
            command = "show running-config verbose" if full else "show running-config"
            config["running"] = self._clean_config(self._show(command))
        if retrieve in ("all", "startup"):
            config["startup"] = self._clean_config(self._startup_config())
        if sanitized:
            return sanitize_configs(config, SANITIZE_FILTERS)
        return config

    def _startup_config(self) -> str:
        """The configuration the switch boots with: ``startup_config_file``,
        or the primary ``config-file`` of ``show boot config choice`` and, if
        that cannot be read, its ``backup-config-file`` (the order the switch
        tries them at boot). ``""`` if none can be read (e.g. a new switch).
        """
        if self.startup_config_file:
            files = [self.startup_config_file]
        else:
            choice = parsers.parse_boot_config_choice(self._show("show boot config choice"))
            files = list(dict.fromkeys(f for f in choice.values() if f))
        for name in files:
            output = self._send_command(f"more {name}")
            # 9.4: Can't open "/intflash/config.cfg" 0x2 to read
            if not re.search(r"^\s*Can't open ", output, re.M):
                return output
        return ""

    @staticmethod
    def _clean_config(output: str) -> str:
        """Remove the banner and timestamps."""
        pattern = "|".join(f"(?:{p})" for p in CONFIG_VOLATILE_LINES)
        output = re.sub(pattern, "", output, flags=re.M)
        return output.strip() + "\n" if output.strip() else ""

    # ------------------------------------------------------------------
    # NetBox discovery (orb-agent device-discovery calls these when a driver
    # has them; they are not part of NAPALM's NetworkDriver)
    # ------------------------------------------------------------------

    def get_interfaces_lag(self) -> Dict[str, str]:
        """Return ``{member port: "MLT-<id>"}`` (``show mlt``)."""
        return parsers.mlt_members(parsers.parse_mlt(self._show("show mlt")))

    def get_interfaces_vlans(self) -> Dict[str, Dict]:
        """Return the 802.1Q mode of each port / MLT (members of an MLT are left
        out): ``{"1/5": {"mode": "access", "tagged": [], "untagged": 10}, ...}``.

        ``Port Vlans`` of ``show interfaces gigabitEthernet``, ``show mlt``
        (no untagged VLAN for an MLT) and the brouter ports of ``show ip
        interface``.
        """
        brouter = [r["interface"] for r in self._ip_rows() if r["brouter"] == "true"]
        return parsers.interfaces_vlans(
            parsers.parse_port_vlans(self._show("show interfaces gigabitEthernet")),
            parsers.parse_mlt(self._show("show mlt")),
            brouter,
        )

    # ------------------------------------------------------------------
    # Ping / traceroute
    # ------------------------------------------------------------------

    def ping(
        self,
        destination: str,
        source: str = "",
        ttl: int = 255,
        timeout: int = 2,
        size: int = 100,
        count: int = 5,
        vrf: str = "",
        source_interface: str = "",
    ) -> models.PingResultDict:
        """Ping from the switch's CLI.

        ``ping <dest> datasize <size> count <count> -t <timeout> [vrf <vrf>]
        [source <ip> | interface ...]`` (the CLI only accepts this order).
        ``source_interface`` is a port (``1/3``) or a VLAN interface
        (``Vlan10``); ``ttl`` is not supported (``NotImplementedError``
        unless left at its default). VRF names are sent in lower case, as
        the switch stores them.
        """
        if ttl != 255:
            raise NotImplementedError("ttl is not supported by the switch's ping")
        command = f"ping {destination} datasize {size} count {count} -t {timeout}"
        if vrf:
            command += f" vrf {vrf.lower()}"
        if source:
            command += f" source {source}"
        elif source_interface:
            command += f" interface {self._interface_argument(source_interface)}"
        output = self._send_command(command, read_timeout=self.timeout + count * timeout)
        return parsers.parse_ping(output, count)  # type: ignore[return-value]

    @staticmethod
    def _interface_argument(name: str) -> str:
        """``Vlan10`` -> ``vlan 10``, ``1/3`` -> ``gigabitEthernet 1/3``."""
        vlan = re.fullmatch(r"Vlan(\d+)", name)
        if vlan:
            return f"vlan {vlan.group(1)}"
        if re.fullmatch(r"\d+/\d+(?:/\d+)?", name):
            return f"gigabitEthernet {name}"
        raise ValueError(f"source_interface must be a port or Vlan<id>, not {name!r}")

    def traceroute(
        self,
        destination: str,
        source: str = "",
        ttl: int = 255,
        timeout: int = 2,
        vrf: str = "",
    ) -> models.TracerouteResultDict:
        """Traceroute from the switch's CLI (``traceroute <dest> -m <ttl> -w
        <timeout> [vrf <vrf>] [source <ip>]``; three probes per hop)."""
        max_ttl = max(1, min(ttl, 255))
        command = f"traceroute {destination} -m {max_ttl} -w {timeout}"
        if vrf:
            command += f" vrf {vrf.lower()}"
        if source:
            command += f" source {source}"
        wait = 3 * timeout * min(max_ttl, 30)
        output = self._send_command(command, read_timeout=self.timeout + wait)
        return parsers.parse_traceroute(output)  # type: ignore[return-value]
