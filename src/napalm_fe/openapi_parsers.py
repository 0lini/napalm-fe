"""Converters from Fabric Engine OpenAPI responses to NAPALM structures.

Pure functions like ``parsers.py``: they take decoded JSON and return the
same structures as the CLI path. Field names and formats are from real
responses of Fabric Engine 9.4 (OpenAPI server 0.1.13.12, schema 0.2.0).
"""

import ipaddress
from typing import Dict, List

from napalm.base import models

from napalm_fe.parsers import normalize_mac, parse_os_version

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

# Access levels of the accounts (ro, l1, l2, l3, rw, rwa) -> NAPALM privilege
# level (0 - 15, like IOS: 15 = full access, 1 = read only)
ACCOUNT_LEVELS = {
    "READ_ONLY": 1,
    "L1_LIMITED": 2,
    "L2_LIMITED": 3,
    "L3_LIMITED": 4,
    "ADMIN_LIMITED": 14,
    "ADMIN": 15,
}

# "origin" of a route -> NAPALM protocol name; origins that are not listed
# are returned in lower case ("OSPF_EXT1" -> "ospf", see route_protocol)
ROUTE_PROTOCOLS = {
    "DIRECT": "connected",
    "DIRECT_INTER_VR": "connected",
    "EBGP": "bgp",
    "IBGP": "bgp",
    "SPBM_L1": "isis",
}


def port_name(name: str) -> str:
    """API port name -> CLI / NAPALM name: ``1:2`` -> ``1/2`` (``cpp`` unchanged)."""
    return name.replace(":", "/")


def facts(system: Dict, dns: Dict, ports: List[Dict]) -> models.FactsDict:
    """``state/system``, ``configuration/dns`` and ``v1/state/ports``."""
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
        "interface_list": [
            p["settings"]["localName"]
            for p in ports
            if p.get("settings", {}).get("type") == "ETHERNET"
        ],
    }


def _capabilities(values: List[str]) -> List[str]:
    return sorted({LLDP_CAPABILITIES[v] for v in values if v in LLDP_CAPABILITIES})


def lldp_neighbors_detail(lldp: Dict) -> Dict[str, List[models.LLDPNeighborDetailDict]]:
    """``state/lldp`` -> ``{local port: [NAPALM detail dict]}``."""
    result: Dict[str, List[models.LLDPNeighborDetailDict]] = {}
    for neighbor in lldp.get("neighbors", []):
        result.setdefault(port_name(neighbor.get("portName", "")), []).append(
            {
                "parent_interface": "",
                "remote_port": neighbor.get("portId", ""),
                "remote_port_description": neighbor.get("portDesc", ""),
                "remote_chassis_id": normalize_mac(neighbor.get("chassisId", "")),
                "remote_system_name": neighbor.get("sysName", ""),
                "remote_system_description": neighbor.get("sysDesc", ""),
                "remote_system_capab": _capabilities(neighbor.get("sysCapSupported", [])),
                "remote_system_enable_capab": _capabilities(neighbor.get("sysCapEnabled", [])),
            }
        )
    return result


def arp_table(arp: List[Dict], vrf: str = "") -> List[models.ARPTableDict]:
    """``state/forwarding/ip-arp`` (all VRFs) -> the entries of one VRF.

    ``vrf`` is compared case-insensitively: the switch stores VRF names in
    lower case. The switch's own addresses (port ``cpp``) are reported on
    their VLAN interface, broadcast entries are skipped; the TTL is not an
    age, so ``age`` is -1 (as on the CLI path).
    """
    wanted = (vrf or DEFAULT_VRF).lower()
    entries: List[models.ARPTableDict] = []
    for table in arp:
        if table.get("vrName", "").lower() != wanted:
            continue
        for entry in table.get("arpList", []):
            mac = entry.get("physicalAddress", "")
            if mac.lower() == "ff:ff:ff:ff:ff:ff":
                continue
            port = entry.get("port", "")
            if port in ("cpp", "") and entry.get("vlanId"):
                interface = f"Vlan{entry['vlanId']}"
            else:
                interface = port_name(port)
            entries.append(
                {
                    "interface": interface,
                    "mac": normalize_mac(mac),
                    "ip": entry.get("ipAddress", ""),
                    "age": -1.0,
                }
            )
    return entries


def mac_address_table(fdb: List[Dict]) -> List[models.MACAdressTable]:
    """``state/forwarding/mac-fdb`` -> NAPALM MAC table (``LEARNED`` = dynamic)."""
    return [
        {
            "mac": normalize_mac(str(entry.get("macAddress", ""))),
            "interface": port_name(entry.get("interfaceName", "")),
            "vlan": int(entry.get("vlanId", 0)),
            "static": entry.get("status") != "LEARNED",
            "active": True,
            "moves": -1,
            "last_move": -1.0,
        }
        for entry in fdb
    ]


def vlans(config: List[Dict], state: List[Dict]) -> Dict[str, models.VlanDict]:
    """``configuration/vlan`` (names) and ``v1/state/vlan`` (member ports).

    Lists every VLAN the API reports, also the internal ones ``show vlan
    basic`` hides (4092 ``Mgmt``, 4094 ``Null`` with the unassigned ports).
    Keyed by the VLAN ID as a string, like the official drivers.
    """
    members = {
        v["vlanId"]: [
            port_name(i["interfaceName"])
            for i in v.get("memberInterfaces", [])
            if i.get("interfaceType") == "PORT"
        ]
        for v in state
    }
    return {
        str(v["id"]): {"name": v.get("name", ""), "interfaces": members.get(v["id"], [])}
        for v in config
    }


def ntp_servers(ntp: Dict) -> Dict[str, models.NTPServerDict]:
    """``configuration/ntp``: the servers of all VRFs (also those the cloud agent set)."""
    return {
        server["ipAddress"]["address"]: {}
        for settings in ntp.get("vrBasedSettings", [])
        for server in settings.get("servers", [])
        if server.get("ipAddress", {}).get("address")
    }


def snmp_information(snmp: Dict, system: Dict) -> models.SNMPDict:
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


def users(accounts: List[Dict]) -> Dict[str, models.UsersDict]:
    """``configuration/accounts`` -> NAPALM users.

    ``password`` is the encrypted secret as the switch stores it (like IOS
    returns the hash); SSH keys are not in the API, so ``sshkeys`` is empty.
    """
    return {
        account["username"]: {
            "level": ACCOUNT_LEVELS.get(account.get("level", ""), 0),
            "password": account.get("secret", {}).get("value", ""),
            "sshkeys": [],
        }
        for account in accounts
        if account.get("username")
    }


def network_instances(vrfs: List[Dict], name: str = "") -> Dict[str, models.NetworkInstanceDict]:
    """``configuration/vrf`` -> NAPALM network instances.

    The router with ID 0 (``GlobalRouter``) is the ``DEFAULT_INSTANCE``, all
    others (also ``MgmtRouter``) are ``L3VRF``. Interfaces are the VLAN
    interfaces (``Vlan<id>``) and routed ports of the instance. Fabric Engine
    has no route distinguisher here. ``name`` is compared case-insensitively
    (the switch stores VRF names in lower case).
    """
    result: Dict[str, models.NetworkInstanceDict] = {}
    for vrf in vrfs:
        vrf_name = vrf.get("name", "")
        if not vrf_name or (name and vrf_name.lower() != name.lower()):
            continue
        interfaces = [f"Vlan{vlan_id}" for vlan_id in vrf.get("vlanIdList") or []]
        interfaces += [port_name(port) for port in vrf.get("portList") or []]
        result[vrf_name] = {
            "name": vrf_name,
            "type": "DEFAULT_INSTANCE" if vrf.get("id") == 0 else "L3VRF",
            "state": {"route_distinguisher": ""},
            "interfaces": {"interface": {interface: {} for interface in interfaces}},
        }
    return result


def ipv6_neighbors_table(neighbors: List[Dict]) -> List[models.IPV6NeighborDict]:
    """``state/forwarding/ipv6-nd`` -> the neighbors of the ``GlobalRouter``.

    Like the ARP table: a neighbor is reported on its port, the switch's own
    addresses on their VLAN interface. ``state`` is the API's
    ``nbrDetectionState`` (``REACHABLE``, ``STALE``, ...). The unit of
    ``lastUpdatedTime`` is not documented, so ``age`` is -1.
    """
    entries: List[models.IPV6NeighborDict] = []
    for table in neighbors:
        if table.get("vrName", "").lower() != DEFAULT_VRF.lower():
            continue
        for entry in table.get("ipv6NdList", []):
            port = entry.get("port", "")
            interface_name = str(entry.get("interfaceName", ""))
            if port and port != "cpp":
                interface = port_name(port)
            elif entry.get("interfaceType") == "VLAN" and interface_name.isdigit():
                interface = f"Vlan{interface_name}"
            else:
                interface = interface_name
            try:
                address = ipaddress.IPv6Address(entry.get("ipAddress", "")).compressed
            except ValueError:
                continue
            entries.append(
                {
                    "interface": interface,
                    "mac": normalize_mac(entry.get("physicalAddress", "")),
                    "ip": address,
                    "age": -1.0,
                    "state": entry.get("nbrDetectionState", ""),
                }
            )
    return entries


def route_protocol(origin: str) -> str:
    """``OSPF_EXT1`` -> ``ospf``, ``DIRECT`` -> ``connected``, ``STATIC`` -> ``static``."""
    if origin in ROUTE_PROTOCOLS:
        return ROUTE_PROTOCOLS[origin]
    for family in ("OSPFV3", "OSPF", "ISIS", "MBGP", "BGP", "RIPNG", "RIP", "MPLS"):
        if origin == family or origin.startswith(family + "_"):
            return family.lower()
    return origin.lower()


def _route_interface(route: Dict) -> str:
    name = route.get("localInterfaceName", "")
    kind = route.get("localInterfaceType", "")
    if name in ("", None) or kind == "NONE":
        return ""
    if kind == "VLAN":
        return f"Vlan{name}"
    if kind == "PORT":
        return port_name(str(name))
    return str(name)


def route_to(
    routes: List[Dict], destination: str = "", protocol: str = "", longer: bool = False
) -> Dict[str, List[models.RouteDict]]:
    """``state/route`` -> NAPALM routes of the ``GlobalRouter``.

    ``destination`` selects the routes to exactly that prefix, with ``longer``
    also the more specific ones; without it all routes are returned.
    ``age`` is the API's value as reported (-1 without one).
    """
    wanted = ipaddress.ip_network(destination, strict=False) if destination else None
    result: Dict[str, List[models.RouteDict]] = {}
    for route in routes:
        if route.get("vrName", DEFAULT_VRF).lower() != DEFAULT_VRF.lower():
            continue
        prefix = route.get("prefix") or {}
        try:
            network = ipaddress.ip_network(
                f"{prefix.get('address')}/{prefix.get('maskLength')}", strict=False
            )
        except ValueError:
            continue
        if wanted is not None:
            if network.version != wanted.version:
                continue
            if not (network == wanted or (longer and network.subnet_of(wanted))):  # type: ignore[arg-type]
                continue
        route_protocol_name = route_protocol(route.get("origin", ""))
        if protocol and protocol.lower() != route_protocol_name:
            continue
        active = route.get("status") == "ACTIVE"
        age = route.get("age")
        preference = route.get("preference")
        result.setdefault(str(network), []).append(
            {
                "protocol": route_protocol_name,
                "current_active": active,
                "last_active": active,
                "age": age if isinstance(age, int) else -1,
                "next_hop": (route.get("nextHop") or {}).get("address", ""),
                "outgoing_interface": _route_interface(route),
                "selected_next_hop": active,
                "preference": preference if isinstance(preference, int) else -1,
                "inactive_reason": "",
                "routing_table": route.get("vrName", DEFAULT_VRF),
                "protocol_attributes": {},
            }
        )
    return result
