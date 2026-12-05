"""Shared base of the Fabric Engine drivers (``fe``: OpenAPI, ``fe_ssh``: SSH).

The transports differ in where the data comes from; what a getter makes of it
(names, filters, the selection of routes) is the same and lives here. Each
driver implements the hooks (``_facts``, ``_lldp_neighbors_detail``,
``_network_instances``, ``_routes``) and its transport primitives.
Configuration management (``config.ConfigManagement``) works over SSH for
both.
"""

import ipaddress
from typing import Any, Dict, List, Optional

from napalm.base import NetworkDriver, models

from napalm_fe.config import ConfigManagement


class FEDriverBase(ConfigManagement, NetworkDriver):
    """Getters and configuration management both Fabric Engine drivers share."""

    platform = "fe"

    def __init__(
        self,
        hostname: str,
        username: str,
        password: str,
        timeout: int = 60,
        optional_args: Optional[Dict] = None,
    ) -> None:
        self.hostname = hostname
        self.username = username
        self.password = password
        self.timeout = timeout
        self.optional_args = optional_args or {}
        self.profile = [self.platform]
        self._init_config()

    # ------------------------------------------------------------------
    # Hooks of the transports
    # ------------------------------------------------------------------

    def _facts(self) -> Dict[str, Any]:
        """The facts without ``interface_list``."""
        raise NotImplementedError

    def _lldp_neighbors_detail(self) -> Dict[str, List[models.LLDPNeighborDetailDict]]:
        raise NotImplementedError

    def _network_instances(self) -> Dict[str, models.NetworkInstanceDict]:
        raise NotImplementedError

    def _vist(self) -> Optional[Dict[str, Any]]:
        """The vIST of the switch, ``None`` without a peer: ``system_id``,
        ``peer_system_id``, ``primary`` (split-BEB role), ``serial``,
        ``model``, ``mac``, ``state``, ``address`` and ``vlan`` of the peer."""
        raise NotImplementedError

    def _routes(self) -> List[Dict[str, Any]]:
        """All routes of all VRFs: ``{"prefix": "<network>", **RouteDict}``."""
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Getters
    # ------------------------------------------------------------------

    def get_facts(self) -> models.FactsDict:
        """Return a set of facts about the device.

        ``interface_list`` holds the interfaces of ``get_interfaces``.
        """
        return {**self._facts(), "interface_list": list(self.get_interfaces())}  # type: ignore[typeddict-item]

    def get_lldp_neighbors(self) -> Dict[str, List[models.LLDPNeighborDict]]:
        """Return LLDP neighbors (the system name, or the chassis ID without one)."""
        return {
            port: [
                {
                    "hostname": n["remote_system_name"] or n["remote_chassis_id"],
                    "port": n["remote_port"],
                }
                for n in neighbors
            ]
            for port, neighbors in self.get_lldp_neighbors_detail().items()
        }

    def get_lldp_neighbors_detail(self, interface: str = "") -> models.LLDPNeighborsDetailDict:
        """Return detailed LLDP neighbor information."""
        detail = self._lldp_neighbors_detail()
        if interface:
            detail = {port: n for port, n in detail.items() if port == interface}
        return detail

    def get_network_instances(self, name: str = "") -> Dict[str, models.NetworkInstanceDict]:
        """Return the VRFs and their IP interfaces (names of ``get_interfaces_ip``).

        ``GlobalRouter`` (VRF 0) is the ``DEFAULT_INSTANCE``, every other VRF
        (also ``MgmtRouter``) an ``L3VRF``; no route distinguisher.
        """
        result = self._network_instances()
        return {k: v for k, v in result.items() if k == name} if name else result

    def get_chassis_members(self) -> Optional[Dict[str, Any]]:
        """Return the switch's own entry in its vIST pair (NetBox discovery),
        ``None`` without a vIST peer.

        The two switches of a pair are managed separately, so each reports
        only itself, with a ``name`` both agree on: their IS-IS system IDs in
        ascending order (a switch knows its peer by system ID and address,
        not by name or serial number). The split-BEB primary is member 1,
        the secondary member 2.
        """
        vist = self._vist()
        if vist is None:
            return None
        system_ids = sorted((vist["system_id"].lower(), vist["peer_system_id"].lower()))
        return {
            "name": "vist-" + "-".join(system_ids),
            "domain": None,
            "members": [
                {
                    "id": 1 if vist["primary"] else 2,
                    "serial": vist["serial"],
                    "model": vist["model"],
                    "role": "member",
                    "priority": None,
                    "mac": vist["mac"],
                    "state": vist["state"],
                }
            ],
            "peer": {
                "address": vist["address"],
                "system_id": vist["peer_system_id"].lower(),
                "vlan": vist["vlan"],
            },
        }

    def get_route_to(
        self, destination: str = "", protocol: str = "", longer: bool = False
    ) -> Dict[str, models.RouteDict]:
        """Return the routes to ``destination`` from the routing tables of all VRFs.

        Without ``longer`` the most specific matching prefixes of each VRF,
        with ``longer`` every prefix within ``destination``. ``protocol``
        filters by protocol (``connected``, ``static``, ``bgp``, ...).
        """
        return select_routes(self._routes(), destination, protocol, longer)  # type: ignore[return-value]


def select_routes(
    routes: List[Dict[str, Any]], destination: str, protocol: str = "", longer: bool = False
) -> Dict[str, List[models.RouteDict]]:
    """NAPALM ``get_route_to`` from ``{"prefix": ..., **RouteDict}`` entries.

    Without ``longer`` the most specific prefixes containing ``destination``
    (an address or a prefix) in each VRF (``routing_table``); with ``longer``
    every prefix within it.
    """
    target = ipaddress.ip_network(destination, strict=False) if destination else None
    matches = []
    for route in routes:
        network = ipaddress.ip_network(route["prefix"])
        if protocol and route["protocol"] != protocol.lower():
            continue
        if target is not None:
            inner, outer = (network, target) if longer else (target, network)
            if network.version != target.version or not inner.subnet_of(outer):  # type: ignore[arg-type]
                continue
        matches.append((network, route))
    if target is not None and not longer:
        best: Dict[str, int] = {}  # longest match per VRF
        for network, route in matches:
            vrf = route["routing_table"]
            best[vrf] = max(best.get(vrf, 0), network.prefixlen)
        matches = [m for m in matches if m[0].prefixlen == best[m[1]["routing_table"]]]
    result: Dict[str, List[models.RouteDict]] = {}
    for network, route in matches:
        entry = {k: v for k, v in route.items() if k != "prefix"}
        result.setdefault(str(network), []).append(entry)  # type: ignore[arg-type]
    return result
