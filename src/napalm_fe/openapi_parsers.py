"""Converters from Fabric Engine OpenAPI responses to NAPALM structures.

Pure functions: they take decoded JSON and return NAPALM structures. Field
names and formats are from real responses of Fabric Engine 9.4 (OpenAPI
server 0.1.13.12, schema 0.2.0).
"""

import ipaddress
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from napalm.base.helpers import mac as napalm_mac

# sysCapSupported / sysCapEnabled values -> NAPALM capability names (the CLI
# path maps the letters of the same LLDP capabilities)
LLDP_CAPABILITIES = {
    "OTHER": "other",
    "REPEATER": "repeater",
    "BRIDGE": "bridge",
    "WLAN_ACCESS_POINT": "wlan-access-point",
    "ROUTER": "router",
    "TELEPHONE": "telephone",
    "DOCSIS_CABLE_DEVICE": "docsis-cable-device",
    "STATION": "station",
}

DEFAULT_VRF = "GlobalRouter"


def parse_os_version(sys_descr: str) -> str:
    """``5520-24T-FabricEngine (9.4.0.0)`` -> ``9.4.0.0``."""
    match = re.search(r"\(([\w.\-]+)\)", sys_descr)
    return match.group(1) if match else ""


def port_name(name: str) -> str:
    """API port name -> CLI / NAPALM name: ``1:2`` -> ``1/2`` (``cpp`` unchanged)."""
    return name.replace(":", "/")


def lag_name(lag_id: Any) -> str:
    """MLT ``1`` -> ``MLT-1``, the name the CLI uses in its ARP / FDB tables."""
    return f"MLT-{lag_id}"


def interface_name(interface_type: str, name: str) -> str:
    """``{"interfaceType": "LAG", "interfaceName": "1"}`` -> ``MLT-1``; ports ``1:2`` -> ``1/2``."""
    return lag_name(name) if interface_type == "LAG" else port_name(name)


def mac(value: str) -> str:
    """MAC address in NAPALM's format (``AC:4D:D9:43:D8:00``), ``""`` if empty."""
    return napalm_mac(value) if value else ""


def brouter_vlans(vlan_config: List[Dict]) -> Dict[int, str]:
    """Internal VLAN of each brouter port: ``configuration/vlan`` entries of type
    ``BROUTER`` are named after their port (``BP-1:3``, Fabric Engine 9.4)."""
    result: Dict[int, str] = {}
    for vlan in vlan_config:
        if vlan.get("vlanType") == "BROUTER" and vlan.get("name", "").startswith("BP-"):
            result[vlan["id"]] = port_name(vlan["name"][3:])
    return result


def facts(system: Dict, dns: Dict) -> Dict[str, Any]:
    """``state/system`` and ``configuration/dns`` (without ``interface_list``)."""
    hostname = system.get("sysName", "")
    card = (system.get("cards") or [{}])[0]
    domains = [d["name"] for d in dns.get("domains", []) if d.get("name") and not d.get("dynamic")]
    uptime = card.get("sysUpTime")  # 1/100 s
    return {
        "hostname": hostname,
        "fqdn": f"{hostname}.{domains[0]}" if hostname and domains else hostname,
        "vendor": "Extreme Networks",
        "model": card.get("modelName", ""),
        "serial_number": card.get("serialNumber", ""),
        "os_version": parse_os_version(system.get("sysDescription", "")),
        "uptime": float(uptime // 100) if isinstance(uptime, int) else -1.0,
    }


def _capabilities(values: List[str]) -> List[str]:
    return sorted({LLDP_CAPABILITIES[v] for v in values if v in LLDP_CAPABILITIES})


def lldp_neighbors_detail(lldp: Dict) -> Dict[str, List[Dict]]:
    """``state/lldp`` -> ``{local port: [NAPALM detail dict]}``."""
    result: Dict[str, List[Dict]] = {}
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
    arp: List[Dict],
    vrf: str = "",
    lags: Optional[List[Dict]] = None,
    vlan_config: Optional[List[Dict]] = None,
) -> List[Dict]:
    """``state/forwarding/ip-arp`` (all VRFs) -> the entries of one VRF.

    ``vrf`` is compared case-insensitively: the switch stores VRF names in
    lower case. The switch's own addresses (port ``cpp``) are reported on
    their VLAN interface, or on the port for the internal VLAN of a brouter
    port (``vlan_config``); the loopback's entry has no interface. Entries
    learned on an MLT name the MLT (``port: "to-fe2"``, Fabric Engine 9.4),
    reported as ``MLT-<id>`` (``lags``: ``configuration/lag``). Broadcast
    entries are skipped; the TTL is not an age, so ``age`` is -1.
    """
    lag_by_name = {lag.get("name"): lag_name(lag["lagId"]) for lag in lags or [] if "lagId" in lag}
    brouter = brouter_vlans(vlan_config or [])
    wanted = (vrf or DEFAULT_VRF).lower()
    entries: List[Dict] = []
    for table in arp:
        if table.get("vrName", "").lower() != wanted:
            continue
        for entry in table.get("arpList", []):
            address = entry.get("physicalAddress", "")
            if address.lower() == "ff:ff:ff:ff:ff:ff":
                continue
            port = entry.get("port", "")
            vlan_id = entry.get("vlanId")
            if port in ("cpp", "") and vlan_id:
                interface = brouter.get(vlan_id, f"Vlan{vlan_id}")
            elif port in ("cpp", ""):
                interface = ""
            else:
                interface = lag_by_name.get(port) or port_name(port)
            entries.append(
                {
                    "interface": interface,
                    "mac": mac(address),
                    "ip": entry.get("ipAddress", ""),
                    "age": -1.0,
                }
            )
    return entries


def mac_address_table(fdb: List[Dict]) -> List[Dict]:
    """``state/forwarding/mac-fdb`` -> NAPALM MAC table (``LEARNED`` = dynamic).

    Entries on an MLT (``interfaceType: LAG``) name it ``MLT-<id>``.
    """
    return [
        {
            "mac": mac(str(entry.get("macAddress", ""))),
            "interface": interface_name(
                entry.get("interfaceType", ""), entry.get("interfaceName", "")
            ),
            "vlan": int(entry.get("vlanId", 0)),
            "static": entry.get("status") != "LEARNED",
            "active": True,
            "moves": -1,
            "last_move": -1.0,
        }
        for entry in fdb
    ]


def vlans(config: List[Dict], state: List[Dict]) -> Dict[int, Dict]:
    """``configuration/vlan`` (names) and ``v1/state/vlan`` (member ports / MLTs).

    Lists the VLANs the API reports, also the internal ones ``show vlan
    basic`` hides (4092 ``Mgmt``, 4094 ``Null`` with the unassigned ports),
    but not the internal VLANs of brouter ports (``BROUTER``, part of a
    routed port). Member MLTs are ``MLT-<id>``.
    """
    members = {
        v["vlanId"]: [
            interface_name(i.get("interfaceType", ""), i["interfaceName"])
            for i in v.get("memberInterfaces", [])
            if i.get("interfaceType") in ("PORT", "LAG")
        ]
        for v in state
    }
    return {
        v["id"]: {"name": v.get("name", ""), "interfaces": members.get(v["id"], [])}
        for v in config
        if v.get("vlanType") != "BROUTER"
    }


def interfaces_lag(lags: List[Dict]) -> Dict[str, str]:
    """``state/lag`` -> ``{member port: "MLT-<id>"}`` (NetBox discovery)."""
    return {
        port_name(port): lag_name(lag["lagId"])
        for lag in lags
        if "lagId" in lag
        for port in lag.get("memberPorts", [])
    }


def interfaces_vlans(interfaces: List[Dict], ports: List[Dict]) -> Dict[str, Dict]:
    """``configuration/vlan/interfaces`` -> 802.1Q mode per port / MLT (NetBox discovery).

    ``configuration/vlan/interfaces`` lists the MLTs (``LAG``) and the ports
    outside an MLT with ``portType`` (``ACCESS`` / ``TRUNK``), ``portVlan``
    (the port's default VLAN), ``allowedVlans`` (the tagged VLANs; a trunk's
    untagged VLAN is not in it) and ``untaggedEgress`` (the default VLAN is
    sent untagged). Brouter ports are ``routed``; Fabric Engine 9.4 only marks
    them in ``configuration/vlan/ports`` (``isBrouter``). Ports without any
    VLAN are left out. Shape (orb-agent ``get_interfaces_vlans``)::

        {"mode": "access" | "trunk" | "routed", "tagged": [vid], "untagged": vid | None}
    """
    brouter = {
        port_name(p["portName"])
        for p in ports
        if p.get("portSettings", {}).get("isBrouter") and "portName" in p
    }
    result: Dict[str, Dict] = {}
    for entry in interfaces:
        name = interface_name(entry.get("interfaceType", ""), entry.get("interfaceName", ""))
        settings = entry.get("interfaceSettings", {})
        native = settings.get("portVlan") or None
        allowed = sorted(v for v in settings.get("allowedVlans", []) if 1 <= v <= 4094)
        if name in brouter:
            result[name] = {"mode": "routed", "tagged": [], "untagged": None}
        elif settings.get("portType") == "TRUNK":
            untagged = native if settings.get("untaggedEgress") else None
            result[name] = {
                "mode": "trunk",
                "tagged": [v for v in allowed if v != untagged],
                "untagged": untagged,
            }
        elif native:
            result[name] = {"mode": "access", "tagged": [], "untagged": native}
    return result


def ntp_servers(ntp: Dict) -> Dict[str, Dict]:
    """``configuration/ntp``: the servers of all VRFs (also those the cloud agent set)."""
    return {
        server["ipAddress"]["address"]: {}
        for settings in ntp.get("vrBasedSettings", [])
        for server in settings.get("servers", [])
        if server.get("ipAddress", {}).get("address")
    }


def snmp_information(snmp: Dict, system: Dict) -> Dict[str, Any]:
    """``configuration/snmp`` and ``state/system``.

    Unlike the CLI, the API returns the SNMPv1/v2c community strings. An
    entry with a write view is ``rw``, otherwise ``ro``; there is no ACL.
    """
    card = (system.get("cards") or [{}])[0]
    return {
        "chassis_id": card.get("serialNumber", ""),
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


# configuration/accounts levels -> NAPALM privilege level (0 - 15, like the
# Junos driver's mapping of its login classes)
USER_LEVELS = {
    "ADMIN": 15,  # rwa
    "ADMIN_LIMITED": 14,  # rw
    "L3_LIMITED": 4,
    "L2_LIMITED": 3,
    "L1_LIMITED": 2,
    "READ_ONLY": 1,  # ro
}


def users(accounts: List[Dict]) -> Dict[str, Dict]:
    """``configuration/accounts`` -> NAPALM users.

    ``password`` is the encrypted secret as the switch returns it. A disabled
    account has level 0 (no access); the switch has no SSH keys per user in
    the API.
    """
    result: Dict[str, Dict] = {}
    for account in accounts:
        name = account.get("username")
        if not name:
            continue
        level = USER_LEVELS.get(account.get("level", ""), 0)
        result[name] = {
            "level": level if account.get("enabled", True) else 0,
            "password": account.get("secret", {}).get("value", ""),
            "sshkeys": [],
        }
    return result


# state/route origins -> NAPALM protocol names
ROUTE_PROTOCOLS = {"DIRECT": "connected", "STATIC": "static", "LOCAL": "local"}


def route_interface(route: Dict) -> str:
    """Outgoing interface of a ``state/route`` entry, named as in ``get_interfaces``."""
    kind, name = route.get("localInterfaceType", ""), str(route.get("localInterfaceName", ""))
    if kind == "VLAN" and name:
        return f"Vlan{name}"
    if kind == "PORT":
        return port_name(name)
    if kind == "OOB":
        return "mgmt-oob"
    if kind == "LAG" and name:
        return lag_name(name)
    return ""


def route_to(
    routes: List[Dict], destination: str, protocol: str = "", longer: bool = False
) -> Dict[str, List[Dict]]:
    """``state/route`` (all VRFs) -> NAPALM ``get_route_to``.

    Without ``longer`` the most specific prefixes containing ``destination``
    (an address or a prefix); with ``longer`` every prefix within it.
    ``protocol`` filters by origin (``bgp``, ``static``, ``connected``, ...).
    """
    target = ipaddress.ip_network(destination, strict=False) if destination else None
    candidates = []
    for route in routes:
        prefix = route.get("prefix", {})
        try:
            network = ipaddress.ip_network(
                f"{prefix['address']}/{prefix['maskLength']}", strict=False
            )
        except (KeyError, ValueError):
            continue
        origin = route.get("origin", "")
        name = ROUTE_PROTOCOLS.get(origin, origin.lower())
        if protocol and name != protocol.lower():
            continue
        if target is not None:
            if network.version != target.version:
                continue
            if longer:
                if not network.subnet_of(target):  # type: ignore[arg-type]
                    continue
            elif not target.subnet_of(network):  # type: ignore[arg-type]
                continue
        candidates.append((network, name, route))
    if target is not None and not longer and candidates:
        best = max(n.prefixlen for n, _, _ in candidates)
        candidates = [c for c in candidates if c[0].prefixlen == best]
    result: Dict[str, List[Dict]] = {}
    for network, name, route in candidates:
        active = route.get("status") == "ACTIVE"
        result.setdefault(str(network), []).append(
            {
                "protocol": name,
                "current_active": active,
                "last_active": False,
                "age": int(route.get("age", -1)),
                "next_hop": route.get("nextHop", {}).get("address", ""),
                "outgoing_interface": route_interface(route),
                "selected_next_hop": active,
                "preference": int(route.get("preference", -1)),
                "inactive_reason": "",
                "routing_table": route.get("vrName", ""),
                "protocol_attributes": {},
            }
        )
    return result


def ping(reply: Dict, count: int) -> Dict:
    """Reply of ``operation/system/ping/...:transmit`` -> NAPALM ``ping``.

    Without an answer the switch only says ``{"isTimeout": true}``: every
    probe is lost.
    """
    packets = reply.get("icmpPackets", [])
    rtts = [float(p["roundtripTime"]) for p in packets if "roundtripTime" in p]
    sent = int(reply.get("packetsTransmitted", count))
    received = int(reply.get("packetsReceived", len(rtts)))
    avg = sum(rtts) / len(rtts) if rtts else 0.0
    stddev = (sum((r - avg) ** 2 for r in rtts) / len(rtts)) ** 0.5 if rtts else 0.0
    return {
        "success": {
            "probes_sent": sent,
            "packet_loss": sent - received,
            "rtt_min": min(rtts) if rtts else 0.0,
            "rtt_max": max(rtts) if rtts else 0.0,
            "rtt_avg": avg,
            "rtt_stddev": stddev,
            "results": [
                {
                    "ip_address": p.get("host", {}).get("address", ""),
                    "rtt": float(p["roundtripTime"]),
                }
                for p in packets
                if "roundtripTime" in p
            ],
        }
    }


def traceroute(hops: List[Dict]) -> Dict:
    """Reply of ``operation/system/traceroute/...:transmit`` -> NAPALM ``traceroute``.

    A probe without an answer (``RTT`` not a number, e.g. ``*``) has rtt -1
    and no address.
    """
    result: Dict[int, Dict] = {}
    for hop in hops:
        probes: Dict[int, Dict] = {}
        for server in hop.get("servers", []):
            address = server.get("serverIpAddr", {}).get("address", "")
            for probe in server.get("probePackets", []):
                try:
                    rtt = float(probe.get("RTT", ""))
                except ValueError:
                    probes[len(probes) + 1] = {"rtt": -1.0, "ip_address": "", "host_name": ""}
                    continue
                probes[len(probes) + 1] = {
                    "rtt": rtt,
                    "ip_address": address,
                    "host_name": server.get("serverName", address),
                }
        result[int(hop.get("hopNumber", len(result) + 1))] = {"probes": probes}
    return {"success": result}


def ipv6_neighbors(tables: List[Dict]) -> List[Dict]:
    """``state/forwarding/ipv6-nd`` (all VRFs) -> NAPALM IPv6 neighbors.

    The switch lists its own addresses too (``nbrType: LOCAL``). VLAN
    interfaces are ``Vlan<id>``, addresses compressed. ``lastUpdatedTime`` is
    not an age (the CLI's ``LAST UPD`` differs), so ``age`` is -1.
    """
    result = []
    for table in tables:
        for entry in table.get("ipv6NdList", []):
            kind, name = entry.get("interfaceType", ""), str(entry.get("interfaceName", ""))
            if kind == "VLAN":
                interface = f"Vlan{name}"
            elif kind == "LAG":
                interface = lag_name(name)
            else:
                interface = port_name(entry.get("port", name))
            try:
                address = ipaddress.IPv6Address(entry.get("ipAddress", "")).compressed
            except ValueError:
                continue
            result.append(
                {
                    "interface": interface,
                    "mac": mac(entry.get("physicalAddress", "")),
                    "ip": address,
                    "age": -1.0,
                    "state": entry.get("nbrDetectionState", ""),
                }
            )
    return result


def speed_mbps(value: str) -> float:
    """``operSpeed`` (``"1G"``, ``"100M"``, ``"2.5G"``, ``"0M"``) in Mbit/s, -1 if unknown."""
    match = re.fullmatch(r"([\d.]+)\s*([MG])", str(value).strip(), re.I)
    if not match:
        return -1.0
    number = float(match.group(1))
    return number * 1000 if match.group(2).upper() == "G" else number


def _addresses(entries: List[Dict]) -> Dict[str, Dict]:
    """API address list -> NAPALM ``{"ipv4": {...}, "ipv6": {...}}`` (IPv6 compressed)."""
    result: Dict[str, Dict] = {}
    for entry in entries:
        address = entry.get("address", {}) if "ipAddressType" not in entry else entry
        kind = address.get("ipAddressType", "")
        try:
            ip = ipaddress.ip_address(address.get("address", ""))
        except ValueError:
            continue
        family = "ipv6" if kind == "IPv6" or ip.version == 6 else "ipv4"
        result.setdefault(family, {})[ip.compressed] = {
            "prefix_length": int(address.get("maskLength", -1))
        }
    return result


def ip_interfaces(vlan_config: List[Dict], loopbacks: List[Dict], mgmt: Dict) -> List[Dict]:
    """The IP interfaces: ``{"name", "vrf", "addresses", "mtu", "vlan"}`` each.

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
        if vlan["id"] in brouter:
            name = brouter[vlan["id"]]
        elif vlan.get("ipInterfaceEnabled"):
            name = f"Vlan{vlan['id']}"
        else:
            continue
        result.append(
            {
                "name": name,
                "vrf": vlan.get("vrName", DEFAULT_VRF),
                "addresses": _addresses(vlan.get("addressList", [])),
                "mtu": int(vlan.get("l3Mtu", -1)),
                "vlan": vlan["id"],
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
    port_state: List[Dict],
    port_config: List[Dict],
    lags: List[Dict],
    l3_interfaces: List[Dict],
    vlan_state: List[Dict],
    l2mtu: int,
    flaps: List[Dict],
    now: Optional[datetime],
) -> Dict[str, Dict]:
    """NAPALM ``get_interfaces`` from the API (Fabric Engine has one MTU for
    all ports, ``configuration/forwarding`` ``l2mtu``).

    * ports: ``v1/state/ports`` (state, speed, MAC), ``configuration/ports``
      (enabled, description). ``last_flapped``: ``now`` (the switch's time)
      minus ``lastLinkFlapTime`` of ``state/link-flap-detect`` (Unix time;
      0 - no change since the boot - is -1)
    * MLTs (``state/lag``): description = MLT name, up if a member is up,
      speed = sum of the members that are up; no admin state
    * IP interfaces (``ip_interfaces``): a VLAN interface is up if its VLAN is
      (``v1/state/vlan``); loopbacks and ``mgmt-oob`` have no operational
      state in the API, so ``is_up`` is ``is_enabled``. No MAC address.
    """
    config = {p.get("name"): p.get("settings", {}) for p in port_config}
    flapped = {
        f.get("port"): f.get("lastLinkFlapTime", 0) for f in flaps if f.get("lastLinkFlapTime")
    }
    result: Dict[str, Dict] = {}
    for port in port_state:
        settings = port.get("settings", {})
        if settings.get("type") != "ETHERNET":
            continue
        name = port.get("name", "")
        up = settings.get("operState") == "UP"
        last_flapped = -1.0
        if now is not None and name in flapped:
            last_flapped = max(now.timestamp() - flapped[name], 0.0)
        result[settings.get("localName") or port_name(name)] = {
            "is_up": up,
            "is_enabled": bool(config.get(name, {}).get("enabled", False)),
            "description": config.get(name, {}).get("description", ""),
            "last_flapped": last_flapped,
            "speed": max(speed_mbps(settings.get("operSpeed", "")), 0.0) if up else 0.0,
            "mtu": l2mtu,
            "mac_address": mac(settings.get("macAddress", "")),
        }
    for lag in lags:
        members = [
            result[port_name(p)] for p in lag.get("memberPorts", []) if port_name(p) in result
        ]
        result[lag_name(lag["lagId"])] = {
            "is_up": any(m["is_up"] for m in members),
            "is_enabled": True,
            "description": lag.get("name", ""),
            "last_flapped": -1.0,
            "speed": sum(m["speed"] for m in members if m["is_up"]),
            "mtu": l2mtu,
            "mac_address": "",
        }
    vlan_up = {v.get("vlanId"): v.get("state") == "UP" for v in vlan_state}
    for l3 in l3_interfaces:
        if l3["name"] in result:  # brouter port
            continue
        enabled = l3.get("enabled", True)
        result[l3["name"]] = {
            "is_up": vlan_up.get(l3["vlan"], False) if l3["vlan"] else enabled,
            "is_enabled": enabled,
            "description": "",
            "last_flapped": -1.0,
            "speed": 0.0,
            "mtu": l3["mtu"],
            "mac_address": "",
        }
    return result


def interfaces_ip(l3_interfaces: List[Dict]) -> Dict[str, Dict]:
    """NAPALM ``get_interfaces_ip`` from ``ip_interfaces`` (with the dynamic
    IPv6 link-local addresses the API lists)."""
    return {l3["name"]: l3["addresses"] for l3 in l3_interfaces if l3["addresses"]}


def network_instances(vrfs: List[Dict], l3_interfaces: List[Dict]) -> Dict[str, Dict]:
    """``configuration/vrf`` + ``ip_interfaces`` -> NAPALM network instances.

    VRF 0 (``GlobalRouter``) is the ``DEFAULT_INSTANCE``, every other VRF
    (also ``MgmtRouter``) an ``L3VRF``. No route distinguisher in the API.
    """
    members: Dict[str, Dict[str, Dict]] = {}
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


def environment(fans: List[Dict], power_supplies: List[Dict]) -> Dict[str, Any]:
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
