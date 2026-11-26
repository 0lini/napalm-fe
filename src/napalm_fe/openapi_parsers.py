"""Converters from Fabric Engine OpenAPI responses to NAPALM structures.

Pure functions like ``parsers.py``: they take decoded JSON and return the
same structures as the CLI path. Field names and formats are from real
responses of Fabric Engine 9.4 (OpenAPI server 0.1.13.12, schema 0.2.0).
"""

from typing import Any, Dict, List, Optional

from napalm.base.helpers import mac as napalm_mac

from napalm_fe.parsers import parse_os_version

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
