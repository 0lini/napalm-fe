"""Converters from Fabric Engine OpenAPI responses to NAPALM structures.

Pure functions: they take decoded JSON and return NAPALM structures. Field
names and formats are from real responses of Fabric Engine 9.4 (OpenAPI
server 0.1.13.12, schema 0.2.0).
"""

import ipaddress
import re
from datetime import datetime
from typing import Any

from napalm.base import models
from napalm.base.helpers import mac as napalm_mac

DEFAULT_VRF = "GlobalRouter"

# LLDP capabilities of the API (schema enum) -> NAPALM's names
LLDP_CAPABILITIES = {
    "OTHER": "other",
    "REPEATER": "repeater",
    "BRIDGE": "bridge",
    "WLAN_AP": "wlan-access-point",
    "ROUTER": "router",
    "TELEPHONE": "telephone",
    "DOCSIS": "docsis-cable-device",
    "STATION_ONLY": "station",
}

# configuration/accounts levels -> NAPALM privilege level (0 - 15)
USER_LEVELS = {
    "ADMIN": 15,  # rwa
    "ADMIN_LIMITED": 14,  # rw
    "L3_LIMITED": 4,
    "L2_LIMITED": 3,
    "L1_LIMITED": 2,
    "READ_ONLY": 1,  # ro
}

# state/route origins whose NAPALM name is not the lower case origin
ROUTE_PROTOCOLS = {"DIRECT": "connected"}


# --------------------------------------------------------------------------
# Names and values
# --------------------------------------------------------------------------


def port_name(name: str) -> str:
    """API port name -> CLI / NAPALM name: ``1:2`` -> ``1/2`` (``cpp`` unchanged)."""
    return name.replace(":", "/")


def lag_name(lag_id: Any) -> str:
    """MLT ``1`` -> ``MLT-1``, the name the CLI uses in its ARP / FDB tables."""
    return f"MLT-{lag_id}"


def interface_name(kind: str, name: Any) -> str:
    """An API interface (``interfaceType`` / ``localInterfaceType`` + name) named
    as in ``get_interfaces``: ``LAG 1`` -> ``MLT-1``, ``VLAN 10`` -> ``Vlan10``,
    ``OOB`` -> ``mgmt-oob``, ports ``1:2`` -> ``1/2``; ``""`` for none."""
    name = str(name or "")
    if kind == "LAG":
        return lag_name(name)
    if kind == "VLAN":
        return f"Vlan{name}"
    if kind == "OOB":
        return "mgmt-oob"
    return port_name(name) if kind in ("PORT", "ETHERNET", "") else ""


def mac(value: str) -> str:
    """MAC address in NAPALM's format (``AC:4D:D9:43:D8:00``), ``""`` if empty."""
    return napalm_mac(value) if value else ""


def speed_mbps(value: str) -> float:
    """``operSpeed`` (``"1G"``, ``"100M"``, ``"2.5G"``) in Mbit/s, 0 if unknown."""
    match = re.fullmatch(r"([\d.]+)\s*([MG])", str(value).strip(), re.I)
    if not match:
        return 0.0
    return float(match.group(1)) * (1000 if match.group(2).upper() == "G" else 1)


def nominal_speeds(capabilities: list[dict[str, Any]]) -> dict[str, float]:
    """``state/capabilities/system/ports`` -> the highest speed each port supports
    (Mbit/s, from ``"1000-FULL"`` / ``"40000-FULL"`` ...), by NAPALM port name."""
    result: dict[str, float] = {}
    for port in capabilities:
        caps = port.get("capabilities", {})
        modes = caps.get("autoNegOnSupportedAdvList", []) + caps.get(
            "autoNegOffSupportedSpeedDuplexList", []
        )
        speeds = [float(m.split("-")[0]) for m in modes if m.split("-")[0].isdigit()]
        if speeds and "port" in port:
            result[port_name(port["port"])] = max(speeds)
    return result


def _card(system: dict[str, Any]) -> dict[str, Any]:
    """The first card of ``state/system`` (the switch itself)."""
    card: dict[str, Any] = (system.get("cards") or [{}])[0]
    return card


def brouter_vlans(vlan_config: list[dict[str, Any]]) -> dict[int, str]:
    """Internal VLAN of each brouter port: ``configuration/vlan`` entries of type
    ``BROUTER`` are named after their port (``BP-1:3``)."""
    return {
        vlan["id"]: port_name(vlan["name"][3:])
        for vlan in vlan_config
        if vlan.get("vlanType") == "BROUTER" and vlan.get("name", "").startswith("BP-")
    }


def _addresses(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """API address list -> ``{"ipv4": {...}, "ipv6": {...}}`` (IPv6 compressed).

    ``configuration/vlan`` nests each address (``{"address": {...}}``),
    loopbacks and the management interface do not.
    """
    result: dict[str, dict[str, Any]] = {}
    for entry in entries:
        address = entry["address"] if isinstance(entry.get("address"), dict) else entry
        try:
            ip = ipaddress.ip_address(address.get("address", ""))
        except ValueError:
            continue
        family = f"ipv{ip.version}"
        result.setdefault(family, {})[ip.compressed] = {
            "prefix_length": int(address.get("maskLength", -1))
        }
    return result


# --------------------------------------------------------------------------
# Getters
# --------------------------------------------------------------------------


def facts(system: dict[str, Any], dns: dict[str, Any]) -> dict[str, Any]:
    """``state/system`` and ``configuration/dns`` (without ``interface_list``)."""
    hostname = system.get("sysName", "")
    card = _card(system)
    domains = [d["name"] for d in dns.get("domains", []) if d.get("name") and not d.get("dynamic")]
    version = re.search(r"\(([\w.\-]+)\)", system.get("sysDescription", ""))
    uptime = card.get("sysUpTime")  # 1/100 s
    return {
        "hostname": hostname,
        "fqdn": f"{hostname}.{domains[0]}" if hostname and domains else hostname,
        "vendor": "Extreme Networks",
        "model": card.get("modelName", ""),
        "serial_number": card.get("serialNumber", ""),
        "os_version": version.group(1) if version else "",
        "uptime": float(uptime // 100) if isinstance(uptime, int) else -1.0,
    }


def environment(
    fans: list[dict[str, Any]], power_supplies: list[dict[str, Any]]
) -> models.EnvironmentDict:
    """``state/system/fans`` and ``state/system/power-supplies``.

    Temperature, CPU and memory are only in the telemetry the switch pushes
    (``subscription/stats``), not in a GET endpoint: empty / -1.
    """
    return {
        "fans": {
            f"Slot {tray.get('slot')} Tray {tray.get('tray')} Fan {fan.get('fan')}": {
                "status": fan.get("operStatus") == "OK"
            }
            for tray in fans
            for fan in tray.get("fans", [])
        },
        "power": {
            f"Slot {psu.get('slot')} Unit {psu.get('unit')}": {
                "status": psu.get("operStatus") == "OK",
                "capacity": float(psu.get("capacity", -1.0)),
                "output": float(psu.get("outputPower", -1.0)),
            }
            for psu in power_supplies
        },
        "temperature": {},
        "cpu": {},
        "memory": {"available_ram": -1, "used_ram": -1},
    }


def ip_interfaces(
    vlan_config: list[dict[str, Any]], loopbacks: list[dict[str, Any]], mgmt: dict[str, Any]
) -> list[dict[str, Any]]:
    """The IP interfaces: ``{"name", "vrf", "addresses", "mtu", "vlan", "enabled"}``.

    * VLANs with an IP interface (``ipInterfaceEnabled``) -> ``Vlan<id>``; the
      internal VLAN of a brouter port (``BROUTER``, ``BP-1:3``) -> the port.
      VLANs without one (onboarding VLAN 4048 with a dynamic link-local
      address, 4092 ``Mgmt`` = the management port) are left out.
    * loopbacks (``configuration/loopback``) -> ``Clip<id>`` (the CLI's name)
    * the out-of-band management port (``configuration/mgmt-interface``,
      ``mode: OOB``) -> ``mgmt-oob``, VRF ``MgmtRouter``
    """
    result = []
    brouter = brouter_vlans(vlan_config)
    for vlan in vlan_config:
        if vlan["id"] not in brouter and not vlan.get("ipInterfaceEnabled"):
            continue
        result.append(
            {
                "name": brouter.get(vlan["id"]) or interface_name("VLAN", vlan["id"]),
                "vrf": vlan.get("vrName", DEFAULT_VRF),
                "addresses": _addresses(vlan.get("addressList", [])),
                "mtu": int(vlan.get("l3Mtu", -1)),
                "vlan": vlan["id"],
                "enabled": True,
            }
        )
    for loopback in loopbacks:
        result.append(
            {
                "name": f"Clip{loopback.get('id')}",
                "vrf": loopback.get("vrName", DEFAULT_VRF),
                "addresses": _addresses(loopback.get("ipAddressList", [])),
                "mtu": -1,
                "vlan": None,
                "enabled": True,
            }
        )
    if mgmt.get("mode") == "OOB":
        result.append(
            {
                "name": "mgmt-oob",
                "vrf": "MgmtRouter",
                "addresses": _addresses(mgmt.get("addresses", [])),
                "mtu": -1,
                "vlan": None,
                "enabled": bool(mgmt.get("enabled")),
            }
        )
    return result


def interfaces(
    port_state: list[dict[str, Any]],
    port_config: list[dict[str, Any]],
    lags: list[dict[str, Any]],
    l3_interfaces: list[dict[str, Any]],
    vlan_state: list[dict[str, Any]],
    l2mtu: int,
    flaps: list[dict[str, Any]],
    now: datetime | None,
    nominal: dict[str, float],
    routes: list[dict[str, Any]],
) -> dict[str, models.InterfaceDict]:
    """NAPALM ``get_interfaces`` (one MTU for all ports: ``l2mtu``).

    * ports: ``v1/state/ports`` (state, speed, MAC), ``configuration/ports``
      (enabled, description). ``speed`` is the operational speed, for a port
      without link its highest supported speed (``nominal_speeds``), so that a
      port that is down still has its type. ``last_flapped``: ``now`` (the switch's time)
      minus ``lastLinkFlapTime`` of ``state/link-flap-detect`` (Unix time;
      0 - no change since the boot - is -1)
    * MLTs (``state/lag``): description = MLT name, up if a member is up,
      speed = sum of the members that are up; no admin state
    * IP interfaces (``ip_interfaces``): a VLAN interface is up if its VLAN is
      (``v1/state/vlan``) or if the switch has an active direct route of the
      VLAN (``state/route``): a VLAN without ports that is attached to the
      fabric by an I-SID is ``DOWN`` in ``state/vlan`` while its IP interface
      is up, and the API has no state of the IP interface itself (9.4: an
      interface that is down has no direct route). Loopbacks and
      ``mgmt-oob`` have no operational
      state in the API, so ``is_up`` is ``is_enabled``. ``mgmt-oob`` has the
      speed of the management port. No MAC address.
    """
    config = {p.get("name"): p.get("settings", {}) for p in port_config}
    flapped = {f.get("port"): f["lastLinkFlapTime"] for f in flaps if f.get("lastLinkFlapTime")}
    vlan_up = {v.get("vlanId"): v.get("state") == "UP" for v in vlan_state}
    routed_vlans = {
        r.get("vlanId")
        for r in routes
        if r.get("origin") == "DIRECT" and r.get("status") == "ACTIVE"
    }

    def entry(up: bool, enabled: bool, mtu: int, **values: Any) -> models.InterfaceDict:
        return {
            "is_up": up,
            "is_enabled": enabled,
            "description": values.get("description", ""),
            "last_flapped": values.get("last_flapped", -1.0),
            "speed": values.get("speed", 0.0),
            "mtu": mtu,
            "mac_address": values.get("mac_address", ""),
        }

    result: dict[str, models.InterfaceDict] = {}
    for port in port_state:
        settings = port.get("settings", {})
        if settings.get("type") != "ETHERNET":
            continue
        name = port.get("name", "")
        up = settings.get("operState") == "UP"
        result[settings.get("localName") or port_name(name)] = entry(
            up,
            bool(config.get(name, {}).get("enabled")),
            l2mtu,
            description=config.get(name, {}).get("description", ""),
            last_flapped=(
                max(now.timestamp() - flapped[name], 0.0) if now and name in flapped else -1.0
            ),
            speed=speed_mbps(settings.get("operSpeed", ""))
            if up
            else nominal.get(port_name(name), 0.0),
            mac_address=mac(settings.get("macAddress", "")),
        )
    for lag in lags:
        if "lagId" not in lag:
            continue
        members = [result[m] for m in map(port_name, lag.get("memberPorts", [])) if m in result]
        up_members = [m for m in members if m["is_up"]]
        result[lag_name(lag["lagId"])] = entry(
            bool(up_members),
            True,
            l2mtu,
            description=lag.get("name", ""),
            speed=sum((m["speed"] for m in up_members), 0.0),
        )
    for l3 in l3_interfaces:
        if l3["name"] not in result:  # brouter ports are already there
            if l3["vlan"]:
                up = vlan_up.get(l3["vlan"], False) or l3["vlan"] in routed_vlans
            else:
                up = l3["enabled"]
            speed = nominal.get("mgmt", 0.0) if l3["name"] == "mgmt-oob" else 0.0
            result[l3["name"]] = entry(up, l3["enabled"], l3["mtu"], speed=speed)
    return result


def interfaces_ip(l3_interfaces: list[dict[str, Any]]) -> dict[str, models.InterfacesIPDict]:
    """NAPALM ``get_interfaces_ip`` from ``ip_interfaces`` (with the dynamic
    IPv6 link-local addresses the API lists)."""
    return {l3["name"]: l3["addresses"] for l3 in l3_interfaces if l3["addresses"]}


def network_instances(
    vrfs: list[dict[str, Any]], l3_interfaces: list[dict[str, Any]]
) -> dict[str, models.NetworkInstanceDict]:
    """``configuration/vrf`` + ``ip_interfaces`` -> NAPALM network instances.

    VRF 0 (``GlobalRouter``) is the ``DEFAULT_INSTANCE``, every other VRF
    (also ``MgmtRouter``) an ``L3VRF``. No route distinguisher in the API.
    """
    members: dict[str, dict[str, dict[str, Any]]] = {}
    for l3 in l3_interfaces:
        members.setdefault(l3["vrf"].lower(), {})[l3["name"]] = {}
    return {
        vrf["name"]: {
            "name": vrf["name"],
            "type": "DEFAULT_INSTANCE" if vrf.get("id") == 0 else "L3VRF",
            "state": {"route_distinguisher": ""},
            "interfaces": {"interface": members.get(vrf["name"].lower(), {})},
        }
        for vrf in vrfs
        if "name" in vrf
    }


def _capabilities(values: list[str]) -> list[str]:
    """``["BRIDGE", "WLAN_AP", "STATION_ONLY"]`` -> ``["bridge", "station",
    "wlan-access-point"]`` (unknown values are left out)."""
    return sorted({LLDP_CAPABILITIES[v] for v in values if v in LLDP_CAPABILITIES})


def lldp_neighbors_detail(lldp: dict[str, Any]) -> dict[str, list[models.LLDPNeighborDetailDict]]:
    """``state/lldp`` -> ``{local port: [NAPALM detail dict]}``."""
    result: dict[str, list[models.LLDPNeighborDetailDict]] = {}
    for neighbor in lldp.get("neighbors", []):
        result.setdefault(port_name(neighbor.get("portName", "")), []).append(
            {
                "parent_interface": "",
                "remote_port": neighbor.get("portId", ""),
                "remote_port_description": neighbor.get("portDesc", ""),
                "remote_chassis_id": neighbor.get("chassisId", ""),
                "remote_system_name": neighbor.get("sysName", ""),
                "remote_system_description": neighbor.get("sysDesc", ""),
                "remote_system_capab": _capabilities(neighbor.get("sysCapSupported", [])),
                "remote_system_enable_capab": _capabilities(neighbor.get("sysCapEnabled", [])),
            }
        )
    return result


def arp_table(
    arp: list[dict[str, Any]],
    vrf: str,
    lags: list[dict[str, Any]],
    vlan_config: list[dict[str, Any]],
) -> list[models.ARPTableDict]:
    """``state/forwarding/ip-arp`` (all VRFs) -> the entries of one VRF.

    ``vrf`` is compared case-insensitively: the switch stores VRF names in
    lower case. The switch's own addresses (port ``cpp``) are reported on
    their VLAN interface, or on the port for the internal VLAN of a brouter
    port; the loopback's entry has no interface. Entries learned on an MLT
    name the MLT (``port: "to-fe2"``), reported as ``MLT-<id>``
    (``configuration/lag``). Broadcast entries are skipped; the TTL is not
    an age, so ``age`` is -1.
    """
    lag_by_name = {lag.get("name"): lag_name(lag["lagId"]) for lag in lags if "lagId" in lag}
    brouter = brouter_vlans(vlan_config)
    wanted = (vrf or DEFAULT_VRF).lower()
    entries: list[models.ARPTableDict] = []
    for table in arp:
        if table.get("vrName", "").lower() != wanted:
            continue
        for entry in table.get("arpList", []):
            address = entry.get("physicalAddress", "")
            if address.lower() == "ff:ff:ff:ff:ff:ff":
                continue
            port, vlan_id = entry.get("port", ""), entry.get("vlanId")
            if port not in ("cpp", ""):
                interface = lag_by_name.get(port) or port_name(port)
            elif vlan_id:
                interface = brouter.get(vlan_id) or interface_name("VLAN", vlan_id)
            else:
                interface = ""
            entries.append(
                {
                    "interface": interface,
                    "mac": mac(address),
                    "ip": entry.get("ipAddress", ""),
                    "age": -1.0,
                }
            )
    return entries


def mac_address_table(fdb: list[dict[str, Any]]) -> list[models.MACAdressTable]:
    """``state/forwarding/mac-fdb`` -> NAPALM MAC table (``LEARNED`` = dynamic)."""
    return [
        {
            "mac": mac(str(entry.get("macAddress", ""))),
            "interface": interface_name(entry.get("interfaceType", ""), entry.get("interfaceName")),
            "vlan": int(entry.get("vlanId", 0)),
            "static": entry.get("status") != "LEARNED",
            "active": True,
            "moves": -1,
            "last_move": -1.0,
        }
        for entry in fdb
    ]


def vlans(
    config: list[dict[str, Any]],
    state: list[dict[str, Any]],
    cvids: dict[int, dict[str, Any]] | None = None,
) -> dict[str, models.VlanDict]:
    """``configuration/vlan`` (names) and ``v1/state/vlan`` (member ports / MLTs).

    Lists the VLANs the API reports, also the internal ones ``show vlan
    basic`` hides (4092 ``Mgmt``, 4094 ``Null`` with the unassigned ports),
    but not the internal VLANs of brouter ports (``BROUTER``, part of a
    routed port). Keyed by the VLAN ID as a string, as NAPALM declares it.
    ``cvids`` (``cvid_vlans()``) are added after the switch's VLANs.
    """
    members = {
        v["vlanId"]: [
            interface_name(i.get("interfaceType", ""), i.get("interfaceName"))
            for i in v.get("memberInterfaces", [])
            if i.get("interfaceType") in ("PORT", "LAG")
        ]
        for v in state
    }
    result: dict[str, models.VlanDict] = {
        str(v["id"]): {"name": v.get("name", ""), "interfaces": members.get(v["id"], [])}
        for v in config
        if v.get("vlanType") != "BROUTER"
    }
    for vid, vlan in (cvids or {}).items():
        known = result.setdefault(str(vid), {"name": vlan["name"], "interfaces": []})
        known["interfaces"] += [n for n in vlan["interfaces"] if n not in known["interfaces"]]
    return result


def ntp_servers(ntp: dict[str, Any]) -> dict[str, models.NTPServerDict]:
    """``configuration/ntp``: the servers of all VRFs (also those the cloud agent set)."""
    return {
        server["ipAddress"]["address"]: {}
        for settings in ntp.get("vrBasedSettings", [])
        for server in settings.get("servers", [])
        if server.get("ipAddress", {}).get("address")
    }


def snmp_information(snmp: dict[str, Any], system: dict[str, Any]) -> models.SNMPDict:
    """``configuration/snmp`` and ``state/system``.

    The API returns the SNMPv1/v2c community strings. An entry with a write
    view is ``rw``, otherwise ``ro``; there is no ACL.
    """
    return {
        "chassis_id": _card(system).get("serialNumber", ""),
        "contact": snmp.get("contact", ""),
        "location": snmp.get("location", ""),
        "community": {
            access["community"]: {
                "acl": "N/A",
                "mode": "rw" if access.get("writeViewName") else "ro",
            }
            for access in snmp.get("v1v2", {}).get("access", [])
            if access.get("community")
        },
    }


def users(accounts: list[dict[str, Any]]) -> dict[str, models.UsersDict]:
    """``configuration/accounts`` -> NAPALM users.

    ``password`` is the secret as the switch returns it. A disabled account
    has level 0 (no access); the API has no SSH keys per user.
    """
    return {
        account["username"]: {
            "level": USER_LEVELS.get(account.get("level", ""), 0)
            if account.get("enabled", True)
            else 0,
            "password": account.get("secret", {}).get("value", ""),
            "sshkeys": [],
        }
        for account in accounts
        if account.get("username")
    }


def ipv6_neighbors(tables: list[dict[str, Any]]) -> list[models.IPV6NeighborDict]:
    """``state/forwarding/ipv6-nd`` (all VRFs) -> NAPALM IPv6 neighbors.

    The switch lists its own addresses too (``nbrType: LOCAL``).
    ``lastUpdatedTime`` is not an age (the CLI's ``LAST UPD`` differs), so
    ``age`` is -1.
    """
    result: list[models.IPV6NeighborDict] = []
    for table in tables:
        for entry in table.get("ipv6NdList", []):
            kind = entry.get("interfaceType", "")
            name = entry.get("interfaceName") if kind in ("VLAN", "LAG") else entry.get("port")
            try:
                address = ipaddress.IPv6Address(entry.get("ipAddress", "")).compressed
            except ValueError:
                continue
            result.append(
                {
                    "interface": interface_name(kind, name),
                    "mac": mac(entry.get("physicalAddress", "")),
                    "ip": address,
                    "age": -1.0,
                    "state": entry.get("nbrDetectionState", ""),
                }
            )
    return result


def routes(state: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``state/route`` (all VRFs) -> ``{"prefix": "<network>", **RouteDict}``
    (``base.select_routes`` picks the routes of ``get_route_to``).

    ``protocol`` is the lower case origin (``bgp``, ``static``, ...;
    ``DIRECT`` is ``connected``). No protocol attributes (no BGP path
    attributes in the API).
    """
    result: list[dict[str, Any]] = []
    for route in state:
        prefix = route.get("prefix", {})
        try:
            network = ipaddress.ip_network(
                f"{prefix['address']}/{prefix['maskLength']}", strict=False
            )
        except (KeyError, ValueError):
            continue
        origin = route.get("origin", "")
        active = route.get("status") == "ACTIVE"
        result.append(
            {
                "prefix": str(network),
                "protocol": ROUTE_PROTOCOLS.get(origin, origin.lower()),
                "current_active": active,
                "last_active": False,
                "age": int(route.get("age", -1)),
                "next_hop": route.get("nextHop", {}).get("address", ""),
                "outgoing_interface": interface_name(
                    route.get("localInterfaceType", ""), route.get("localInterfaceName")
                ),
                "selected_next_hop": active,
                "preference": int(route.get("preference", -1)),
                "inactive_reason": "",
                "routing_table": route.get("vrName", ""),
                "protocol_attributes": {},
            }
        )
    return result


def ping(reply: dict[str, Any], count: int) -> models.PingResultDict:
    """Reply of ``operation/system/ping/...:transmit`` -> NAPALM ``ping``.

    Without an answer the switch only says ``{"isTimeout": true}``: every
    probe is lost, and the round trip times are -1 (not reported).
    """
    answers = [p for p in reply.get("icmpPackets", []) if "roundtripTime" in p]
    rtts = [float(p["roundtripTime"]) for p in answers]
    sent = int(reply.get("packetsTransmitted", count))
    avg = sum(rtts) / len(rtts) if rtts else -1.0
    return {
        "success": {
            "probes_sent": sent,
            "packet_loss": sent - int(reply.get("packetsReceived", len(rtts))),
            "rtt_min": min(rtts, default=-1.0),
            "rtt_max": max(rtts, default=-1.0),
            "rtt_avg": avg,
            "rtt_stddev": (sum((r - avg) ** 2 for r in rtts) / len(rtts)) ** 0.5 if rtts else -1.0,
            "results": [
                {"ip_address": p.get("host", {}).get("address", ""), "rtt": rtt}
                for p, rtt in zip(answers, rtts, strict=True)
            ],
        }
    }


def traceroute(hops: list[dict[str, Any]]) -> models.TracerouteResultDict:
    """Reply of ``operation/system/traceroute/...:transmit`` -> NAPALM ``traceroute``.

    A probe without an answer (``RTT`` not a number, e.g. ``*``) has rtt -1
    and no address.
    """
    result: dict[int, dict[str, Any]] = {}
    for number, hop in enumerate(hops, start=1):
        probes: dict[int, dict[str, Any]] = {}
        for server in hop.get("servers", []):
            address = server.get("serverIpAddr", {}).get("address", "")
            for probe in server.get("probePackets", []):
                try:
                    probe_result = {
                        "rtt": float(probe.get("RTT", "")),
                        "ip_address": address,
                        "host_name": server.get("serverName", address),
                    }
                except ValueError:
                    probe_result = {"rtt": -1.0, "ip_address": "", "host_name": ""}
                probes[len(probes) + 1] = probe_result
        result[int(hop.get("hopNumber", number))] = {"probes": probes}
    return {"success": result}


def transceiver_ports(ports: list[dict[str, Any]]) -> list[str]:
    """``v1/state/ports`` -> the API names of the ports that take a transceiver."""
    return [
        port["name"]
        for port in ports
        if port.get("settings", {}).get("connectorType") == "TRANSCEIVER" and port.get("name")
    ]


def optics(transceivers: dict[str, dict[str, Any]]) -> dict[str, models.OpticsDict]:
    """``state/transceiver/{port}`` per port name -> ``get_optics``.

    Only transceivers that report the receive or transmit power of the
    module (``ddi.rxPower`` / ``txPower``, dBm; ``bias`` in mA): a cable
    without diagnostics has no ``ddi``. One channel, index 0. The API has
    the current value only; ``avg`` / ``min`` / ``max`` are -1.0.
    """

    def state(ddi: dict[str, Any], field: str) -> models.OpticsStateDict:
        value = ddi.get(field, {}).get("value")
        return {
            "instant": float(value) if value is not None else -1.0,
            "avg": -1.0,
            "min": -1.0,
            "max": -1.0,
        }

    result: dict[str, models.OpticsDict] = {}
    for name, transceiver in transceivers.items():
        ddi = transceiver.get("ddi") or {}
        if "rxPower" not in ddi and "txPower" not in ddi:
            continue
        channel: models.OpticsPerChannelDict = {
            "index": 0,
            "state": {
                "input_power": state(ddi, "rxPower"),
                "output_power": state(ddi, "txPower"),
                "laser_bias_current": state(ddi, "bias"),
            },
        }
        result[name] = {"physical_channels": {"channel": [channel]}}
    return result


def _reported(value: Any) -> str:
    """A text field of the API; ``--`` (the switch has no value) is ``""``."""
    text = str(value or "").strip()
    return "" if text == "--" else text


#: ``airFlowDirection`` of the API -> NetBox's airflow values
AIRFLOW = {
    "FRONT_TO_BACK": "front-to-rear",
    "FRONTTOBACK": "front-to-rear",
    "BACK_TO_FRONT": "rear-to-front",
    "BACKTOFRONT": "rear-to-front",
    "LEFT_TO_RIGHT": "left-to-right",
    "LEFTTORIGHT": "left-to-right",
    "RIGHT_TO_LEFT": "right-to-left",
    "RIGHTTOLEFT": "right-to-left",
}


def airflow(direction: str | None) -> str:
    """``airFlowDirection`` -> ``front-to-rear`` / ``rear-to-front`` /
    ``left-to-right`` / ``right-to-left``, ``""`` if not reported."""
    return AIRFLOW.get((direction or "").upper(), "")


def device_airflow(fan_trays: list[dict[str, Any]]) -> str:
    """The switch's airflow: the direction of its fan trays
    (``state/system/fans``), ``mixed`` if they differ, ``""`` if none
    reports one."""
    directions = {
        airflow(tray.get("airFlowDirection")) for tray in fan_trays if tray.get("presence", True)
    } - {""}
    if len(directions) > 1:
        return "mixed"
    return next(iter(directions), "")


def modules(
    power_supplies: list[dict[str, Any]],
    transceivers: dict[str, dict[str, Any]] | None = None,
    fan_trays: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """``state/system/power-supplies`` and ``state/transceiver/{port}`` per
    port name -> module bays (NetBox discovery).

    One bay ``Ps#<unit>`` per power supply that reports a model (a built-in
    one has ``--`` as model and serial number: no bay); the serial number is
    what the switch reports (``""`` on the VM). One bay named like its port
    per transceiver that reports a part number, with the port as the bay's
    interface (``interfaces_by_bay``).

    ``airflow`` (NetBox's values, ``""`` if not reported): of the switch
    from its fan trays (``state/system/fans``), of a power supply its own.
    """
    bays = [
        {
            "name": f"Ps#{psu['unit']}",
            "position": str(psu["unit"]),
            "module": {
                "model": _reported(psu["modelName"]),
                "serial": _reported(psu.get("serialNumber")),
                "type": "psu",
                "description": "",
                "airflow": airflow(psu.get("airFlowDirection")),
                "sub_bays": [],
            },
        }
        for psu in power_supplies
        if _reported(psu.get("modelName")) and "unit" in psu
    ]
    transceiver_bays = [
        {
            "name": name,
            "position": name,
            "module": {
                "model": transceiver["partNumber"].strip(),
                "serial": transceiver.get("vendorSn", "").strip(),
                "type": "transceiver",
                "description": " ".join(
                    part
                    for part in (
                        transceiver.get("vendorName", "").strip(),
                        transceiver.get("transceiverSpeed", ""),
                        transceiver.get("transceiverType", ""),
                    )
                    if part
                ),
                "airflow": "",
                "sub_bays": [],
            },
        }
        for name, transceiver in (transceivers or {}).items()
        if transceiver.get("partNumber", "").strip()
    ]
    # the port is the interface of its transceiver: the agent then links the two
    interfaces_by_bay = {bay["name"]: [bay["name"]] for bay in transceiver_bays}
    return {
        "members": {
            None: {
                "airflow": device_airflow(fan_trays or []),
                "bays": bays + transceiver_bays,
                "interfaces_by_bay": interfaces_by_bay,
            }
        }
    }


def vist(peers: list[dict[str, Any]], system: dict[str, Any]) -> dict[str, Any] | None:
    """``state/mlag/peers`` + ``state/system`` -> the vIST of the switch (the
    hook of ``get_chassis_members``), ``None`` without a vIST peer.

    ``state`` is the checkpoint state of the IST (``up`` / ``down`` /
    ``unknown``).
    """
    card: dict[str, Any] = next(iter(system.get("cards", [])), {})
    for peer in peers:
        address = peer.get("peerIpAddress", {}).get("address", "")
        if not peer.get("peerIdentifier") or address in ("", "0.0.0.0"):
            continue
        return {
            "system_id": peer.get("localIdentifier", ""),
            "peer_system_id": peer["peerIdentifier"],
            "primary": peer.get("smltSplitBeb") == "PRIMARY",
            "serial": card.get("serialNumber", ""),
            "model": card.get("modelName", ""),
            "mac": mac(card.get("baseMacAddress", "")),
            "state": peer.get("chkptState", "").lower(),
            "address": address,
            "vlan": peer.get("localVlanId", -1),
        }
    return None


def interfaces_lag(lags: list[dict[str, Any]]) -> dict[str, str]:
    """``configuration/lag`` and ``state/lag`` entries -> ``{member port:
    "MLT-<id>"}`` (NetBox discovery)."""
    return {
        port_name(port): lag_name(lag["lagId"])
        for lag in lags
        if "lagId" in lag
        for port in lag.get("memberPorts", [])
    }


def _uni_interfaces(entry: dict[str, Any]) -> list[str]:
    """The ports and MLTs (``portMembers`` / ``lagIds``) of a UNI entry."""
    return [port_name(port) for port in entry.get("portMembers", [])] + [
        lag_name(lag) for lag in entry.get("lagIds", [])
    ]


def cvid_vlans(
    isids: dict[str, Any], vlan_config: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """The C-VIDs of the switched UNIs as VLANs (option ``cvid_vlans``).

    A switched UNI maps a C-VID on a port or MLT to an I-SID (``c-vid <id>
    port``). In a fabric where a C-VID means the same I-SID everywhere, the
    C-VID can be documented as a VLAN: ``{vid: {"isid": <I-SID>, "name":
    <name>, "interfaces": [ports / MLTs]}}``.

    ``name`` is the name of the switch's VLAN of that ID if it is the VLAN of
    the same I-SID (``vlan i-sid``; ``platformVlanId``). A C-VID the switch
    has no VLAN for is named ``<I-SID name>-<vid>``.

    Left out, so that these endpoints stay attached by their interface: a
    C-VID that is the ID of a VLAN of the switch which is not the VLAN of
    this I-SID, a C-VID that two I-SIDs use on this switch, and untagged
    endpoints (``cvid`` 4096).
    """
    names = {v["id"]: v.get("name", "") for v in vlan_config if "id" in v}
    vlan_isid = {
        entry["platformVlanId"]: entry["isid"]
        for kind in ("cvlan", "suni")
        for entry in isids.get(kind, [])
        if "isid" in entry and "platformVlanId" in entry
    }
    found: dict[int, dict[str, Any]] = {}
    ambiguous: set[int] = set()
    for entry in isids.get("suni", []):
        if "isid" not in entry:
            continue
        for endpoint in entry.get("endpoints", []):
            vid = endpoint.get("cvid")
            if not isinstance(vid, int) or not 1 <= vid <= 4094:
                continue
            if vid in names and vlan_isid.get(vid) != entry["isid"]:
                continue
            fallback = f"{entry.get('name', '')}-{vid}".lstrip("-")
            vlan = found.setdefault(
                vid,
                {"isid": entry["isid"], "name": names.get(vid) or fallback, "interfaces": []},
            )
            if vlan["isid"] != entry["isid"]:
                ambiguous.add(vid)
                continue
            vlan["interfaces"] += [
                name for name in _uni_interfaces(endpoint) if name not in vlan["interfaces"]
            ]
    return {vid: vlan for vid, vlan in sorted(found.items()) if vid not in ambiguous}


def l2vpns(
    isids: dict[str, Any],
    cvids: dict[int, dict[str, Any]] | None = None,
    vlan_names: dict[int, str] | None = None,
) -> dict[str, Any]:
    """``configuration/spbm/l2/isid`` -> the switch's L2 VSNs (NetBox discovery).

    One entry per I-SID, keyed by the I-SID as a string; ``name`` is the
    I-SID's name, ``type`` NetBox's L2VPN type for a Shortest Path Bridging
    service. What is attached to the I-SID:

    * ``vlans``: the VLAN of a ``cvlan`` I-SID (``vlan i-sid``). The VLAN's
      member ports are not listed again (``get_interfaces_vlans`` has them).
    * ``interfaces``: the ports and MLTs attached directly, without a VLAN -
      the endpoints of a switched UNI (``suni``: ``c-vid <id> port`` /
      ``untagged-traffic port``) and the members of a transparent UNI
      (``tuni``).

    With ``cvids`` (``cvid_vlans()``, the option ``cvid_vlans``) a switched
    UNI's C-VID is in ``vlans`` instead and its port or MLT is not in
    ``interfaces``: NetBox allows an interface one L2VPN termination, and a
    port can carry C-VIDs of several I-SIDs.

    With ``vlan_names`` (VLAN ID -> name; the option ``l2vpn_vlan_names``)
    an I-SID that has a VLAN is named like that VLAN.

    ::

        {"10010": {"name": "users", "type": "spb", "vlans": [10], "interfaces": []},
         "20600": {"name": "cust-c", "type": "spb", "vlans": [], "interfaces": ["1/14"]}}
    """
    result: dict[str, dict[str, Any]] = {}

    def l2vpn(entry: dict[str, Any]) -> dict[str, Any]:
        name = entry.get("name", "")
        if vlan_names and "platformVlanId" in entry:
            name = vlan_names.get(entry["platformVlanId"]) or name
        found = result.setdefault(
            str(entry["isid"]), {"name": name, "type": "spb", "vlans": [], "interfaces": []}
        )
        if "platformVlanId" in entry and entry["platformVlanId"] not in found["vlans"]:
            found["vlans"].append(entry["platformVlanId"])
        return found

    def attach(found: dict[str, Any], interfaces: list[str]) -> None:
        found["interfaces"] += [name for name in interfaces if name not in found["interfaces"]]

    for entry in isids.get("cvlan", []):
        if "isid" in entry:
            l2vpn(entry)
    for entry in isids.get("suni", []):
        if "isid" in entry:
            found = l2vpn(entry)
            for endpoint in entry.get("endpoints", []):
                vid = endpoint.get("cvid")
                if cvids and cvids.get(vid, {}).get("isid") == entry["isid"]:
                    if vid not in found["vlans"]:
                        found["vlans"].append(vid)
                else:
                    attach(found, _uni_interfaces(endpoint))
    for entry in isids.get("tuni", []):
        if "isid" in entry:
            attach(l2vpn(entry), _uni_interfaces(entry))
    return result


def interfaces_vlans(
    interfaces: list[dict[str, Any]],
    ports: list[dict[str, Any]],
    cvids: dict[int, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """``configuration/vlan/interfaces`` -> 802.1Q mode per port / MLT (NetBox discovery).

    ``configuration/vlan/interfaces`` lists the MLTs (``LAG``) and the ports
    outside an MLT with ``portType`` (``ACCESS`` / ``TRUNK``), ``portVlan``
    (the port's default VLAN), ``allowedVlans`` (the tagged VLANs; a trunk's
    untagged VLAN is not in it) and ``untaggedEgress`` (the default VLAN is
    sent untagged). Brouter ports are ``routed``; only
    ``configuration/vlan/ports`` marks them (``isBrouter``). Ports without
    any VLAN are left out. Shape (orb-agent ``get_interfaces_vlans``)::

        {"mode": "access" | "trunk" | "routed", "tagged": [vid], "untagged": vid | None}
    """
    brouter = {
        port_name(p["portName"])
        for p in ports
        if p.get("portSettings", {}).get("isBrouter") and "portName" in p
    }
    result: dict[str, dict[str, Any]] = {}
    for entry in interfaces:
        name = interface_name(entry.get("interfaceType", ""), entry.get("interfaceName"))
        settings = entry.get("interfaceSettings", {})
        native = settings.get("portVlan") or None
        if name in brouter:
            result[name] = {"mode": "routed", "tagged": [], "untagged": None}
        elif settings.get("portType") == "TRUNK":
            untagged = native if settings.get("untaggedEgress") else None
            tagged = sorted(v for v in settings.get("allowedVlans", []) if 1 <= v <= 4094)
            result[name] = {
                "mode": "trunk",
                "tagged": [v for v in tagged if v != untagged],
                "untagged": untagged,
            }
        elif native:
            result[name] = {"mode": "access", "tagged": [], "untagged": native}
    # the C-VIDs of a switched UNI port are its tagged VLANs (option cvid_vlans)
    for vid, vlan in (cvids or {}).items():
        for name in vlan["interfaces"]:
            entry = result.setdefault(name, {"mode": "trunk", "tagged": [], "untagged": None})
            if entry["mode"] == "trunk" and vid not in entry["tagged"]:
                entry["tagged"] = sorted([*entry["tagged"], vid])
    return result
