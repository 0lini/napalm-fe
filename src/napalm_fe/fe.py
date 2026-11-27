"""NAPALM driver for Extreme Networks Fabric Engine (formerly VOSS / VSP).

The driver only uses the switch's OpenAPI (HTTPS, Fabric Engine 9.3.1 or
later with a Premier license, ``openapi local-mgmt enable``): JSON from its
GET endpoints and its ping / traceroute operations. No CLI: getters whose
data the API does not have (counters, BGP, NTP state, the configuration as
text) are not implemented, and so are ``cli()`` and configuration changes.
"""

import ipaddress
from typing import Any, Dict, List, Optional, Union
from urllib.parse import quote

from napalm.base import NetworkDriver, models
from napalm.base.exceptions import (
    CommandErrorException,
    ConnectionClosedException,
    ConnectionException,
)

from napalm_fe import openapi_parsers
from napalm_fe.openapi import DEFAULT_PORT, OpenApiSession

# small GET endpoint for is_alive (the API's request limits)
ALIVE_PATH = "/v0/state/capabilities/openapi"


class FEDriver(NetworkDriver):
    """NAPALM driver for Extreme Networks Fabric Engine."""

    platform = "fe"

    def __init__(
        self,
        hostname: str,
        username: str,
        password: str,
        timeout: int = 60,
        optional_args: Optional[Dict] = None,
    ) -> None:
        """Constructor.

        Supported ``optional_args``:

        * ``port`` (default ``9443``): TCP port of the OpenAPI.
        * ``ssl_verify`` (default ``False``): check the API's TLS certificate;
          ``True`` or the path of a CA bundle.
        """
        self.hostname = hostname
        self.username = username
        self.password = password
        self.timeout = timeout
        optional_args = optional_args or {}

        self.port = int(optional_args.get("port", DEFAULT_PORT))
        self.ssl_verify: Union[bool, str] = optional_args.get("ssl_verify", False)
        self.api: Optional[OpenApiSession] = None
        self.profile = [self.platform]

    # ------------------------------------------------------------------
    # Connection handling
    # ------------------------------------------------------------------

    def open(self) -> None:
        """Open the API session (gets a token)."""
        self.api = OpenApiSession(
            self.hostname,
            self.username,
            self.password,
            port=self.port,
            verify=self.ssl_verify,
            timeout=self.timeout,
        )
        self.api.open()

    def close(self) -> None:
        """Close the API session (the token is left to expire)."""
        if self.api is not None:
            self.api.close()
            self.api = None

    def is_alive(self) -> models.AliveDict:
        """Whether the API answers (one small GET; an expired token is renewed)."""
        if self.api is None or self.api.token is None:
            return {"is_alive": False}
        try:
            self.api.get(ALIVE_PATH)
        except ConnectionException:
            return {"is_alive": False}
        except CommandErrorException:
            pass  # the API answered, with an error
        return {"is_alive": True}

    def _api(self) -> OpenApiSession:
        if self.api is None:
            raise ConnectionClosedException("Not connected to the device, call open() first")
        return self.api

    def _api_get(self, path: str) -> Any:
        """GET an OpenAPI path (below ``/rest/openapi``)."""
        return self._api().get(path)

    # ------------------------------------------------------------------
    # Getters
    # ------------------------------------------------------------------

    def get_facts(self) -> models.FactsDict:
        """Return a set of facts about the device.

        ``interface_list`` holds the interfaces of ``get_interfaces``.
        """
        facts = openapi_parsers.facts(
            self._api_get("/v0/state/system"), self._api_get("/v0/configuration/dns")
        )
        return {**facts, "interface_list": list(self.get_interfaces())}  # type: ignore[typeddict-item]

    def get_environment(self) -> models.EnvironmentDict:
        """Return fans and power supplies.

        Temperature, CPU and memory are not in the API's GET endpoints (only
        in the telemetry the switch pushes): ``temperature`` and ``cpu`` are
        empty, ``memory`` is -1.
        """
        return openapi_parsers.environment(
            self._api_get("/v0/state/system/fans"),
            self._api_get("/v0/state/system/power-supplies"),
        )

    def _ip_interfaces(self) -> List[Dict]:
        return openapi_parsers.ip_interfaces(
            self._api_get("/v0/configuration/vlan"),
            self._api_get("/v0/configuration/loopback"),
            self._api_get("/v0/configuration/mgmt-interface"),
        )

    def get_interfaces(self) -> Dict[str, models.InterfaceDict]:
        """Return all interfaces: ports, MLTs and IP interfaces.

        Names as on the CLI: ports ``1/1``, MLTs ``MLT-1``, ``Vlan10``,
        loopbacks ``Clip1``, ``mgmt-oob``. ``last_flapped`` is only known for
        ports that changed state since the boot (``state/link-flap-detect``);
        ``is_up`` of loopbacks and ``mgmt-oob`` is their admin state. A port
        without link reports its highest supported speed.
        """
        flaps = self._api_get("/v0/state/link-flap-detect")
        now = self._api().last_date  # the switch's clock (Date header)
        return openapi_parsers.interfaces(
            self._api_get("/v1/state/ports"),
            self._api_get("/v0/configuration/ports"),
            self._api_get("/v0/state/lag"),
            self._ip_interfaces(),
            self._api_get("/v1/state/vlan"),
            int(self._api_get("/v0/configuration/forwarding").get("l2mtu", -1)),
            flaps,
            now,
            openapi_parsers.nominal_speeds(self._api_get("/v0/state/capabilities/system/ports")),
        )

    def get_config(
        self,
        retrieve: str = "all",
        full: bool = False,
        sanitized: bool = False,
        format: str = "text",
    ) -> models.ConfigDict:
        """Not available: the OpenAPI has no configuration as text."""
        raise NotImplementedError("Fabric Engine's OpenAPI has no configuration as text")

    def get_interfaces_ip(self) -> Dict[str, models.InterfacesIPDict]:
        """Return the IPv4 and IPv6 addresses of the IP interfaces."""
        return openapi_parsers.interfaces_ip(self._ip_interfaces())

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
        detail = openapi_parsers.lldp_neighbors_detail(self._api_get("/v0/state/lldp"))
        if interface:
            detail = {port: n for port, n in detail.items() if port == interface}
        return detail

    def get_arp_table(self, vrf: str = "") -> List[models.ARPTableDict]:
        """Return the ARP table, optionally for a given VRF."""
        # all VRFs in one response; vr_name=... would be case-sensitive
        arp = self._api_get("/v0/state/forwarding/ip-arp")
        if vrf and vrf.lower() not in {t.get("vrName", "").lower() for t in arp}:
            configured = self._api_get("/v0/configuration/vrf")
            if vrf.lower() not in {v.get("name", "").lower() for v in configured}:
                raise CommandErrorException(f"VRF {vrf!r} does not exist")
        return openapi_parsers.arp_table(
            arp,
            vrf,
            self._api_get("/v0/configuration/lag"),
            self._api_get("/v0/configuration/vlan"),
        )

    def get_mac_address_table(self) -> List[models.MACAdressTable]:
        """Return the MAC address table."""
        return openapi_parsers.mac_address_table(self._api_get("/v0/state/forwarding/mac-fdb"))

    def get_vlans(self) -> Dict[str, models.VlanDict]:
        """Return the configured VLANs (keyed by VLAN ID) and their member ports."""
        # NAPALM annotates str keys, but its getter tests expect the VLAN ID (int)
        return openapi_parsers.vlans(  # type: ignore[return-value]
            self._api_get("/v0/configuration/vlan"), self._api_get("/v1/state/vlan")
        )

    def get_ntp_servers(self) -> Dict[str, models.NTPServerDict]:
        """Return the NTP servers of all VRFs (also the one the cloud agent sets)."""
        return openapi_parsers.ntp_servers(self._api_get("/v0/configuration/ntp"))

    def get_snmp_information(self) -> models.SNMPDict:
        """Return SNMP information, including the SNMPv1/v2c communities.

        Unlike the CLI, the API returns the community strings in plain text.
        """
        return openapi_parsers.snmp_information(
            self._api_get("/v0/configuration/snmp"), self._api_get("/v0/state/system")
        )

    def get_network_instances(self, name: str = "") -> Dict[str, models.NetworkInstanceDict]:
        """Return the VRFs and their IP interfaces (names of ``get_interfaces_ip``).

        ``GlobalRouter`` (VRF 0) is the ``DEFAULT_INSTANCE``, every other VRF
        (also ``MgmtRouter``) an ``L3VRF``; no route distinguisher in the API.
        """
        result = openapi_parsers.network_instances(
            self._api_get("/v0/configuration/vrf"), self._ip_interfaces()
        )
        return {k: v for k, v in result.items() if k == name} if name else result

    def get_ipv6_neighbors_table(self) -> List[models.IPV6NeighborDict]:
        """Return the IPv6 neighbor table of all VRFs (with the switch's own
        addresses, as the switch lists them)."""
        return openapi_parsers.ipv6_neighbors(self._api_get("/v0/state/forwarding/ipv6-nd"))

    def get_users(self) -> Dict[str, models.UsersDict]:
        """Return the CLI accounts (``configuration/accounts``).

        Levels: ``rwa`` 15, ``rw`` 14, ``l3`` 4, ``l2`` 3, ``l1`` 2, ``ro`` 1;
        a disabled account 0. ``password`` is the encrypted secret.
        """
        return openapi_parsers.users(self._api_get("/v0/configuration/accounts"))

    def get_route_to(
        self, destination: str = "", protocol: str = "", longer: bool = False
    ) -> Dict[str, models.RouteDict]:
        """Return the routes to ``destination`` from the routing tables of all VRFs.

        Without ``longer`` the most specific matching prefixes, with
        ``longer`` every prefix within ``destination``. No protocol attributes
        (``state/route`` has no BGP path attributes).
        """
        return openapi_parsers.route_to(
            self._api_get("/v0/state/route"), destination, protocol, longer
        )

    # ------------------------------------------------------------------
    # NetBox discovery (orb-agent device-discovery calls these when a driver
    # has them; they are not part of NAPALM's NetworkDriver)
    # ------------------------------------------------------------------

    def get_interfaces_lag(self) -> Dict[str, str]:
        """Return ``{member port: "MLT-<id>"}`` from the operational MLT state."""
        return openapi_parsers.interfaces_lag(self._api_get("/v0/state/lag"))

    def get_interfaces_vlans(self) -> Dict[str, Dict]:
        """Return the 802.1Q mode of each port / MLT (members of an MLT are left
        out): ``{"1/5": {"mode": "access", "tagged": [], "untagged": 10}, ...}``."""
        return openapi_parsers.interfaces_vlans(
            self._api_get("/v0/configuration/vlan/interfaces"),
            self._api_get("/v0/configuration/vlan/ports"),
        )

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
        """Ping through ``operation/system/ping``.

        ``ttl`` and ``source_interface`` are not supported by the switch's
        operation (``NotImplementedError`` unless left at their defaults).
        ``timeout`` is not passed on: with ``timeoutInterval`` every ping of
        Fabric Engine 9.4 times out, whatever its value, so the switch's
        default applies (``timeout`` only extends the HTTP timeout). A
        refused or timed-out operation is returned as ``error``.
        """
        if source_interface:
            raise NotImplementedError("source_interface is not supported, use source")
        if ttl != 255:
            raise NotImplementedError("ttl is not supported by the switch's ping operation")
        body = {"count": count, "datasize": size}
        try:
            reply = self._operation("ping", destination, body, source, vrf, count * timeout)
        except (CommandErrorException, ConnectionException) as exc:
            return {"error": str(exc)}
        return openapi_parsers.ping(reply or {}, count)

    def traceroute(
        self,
        destination: str,
        source: str = "",
        ttl: int = 255,
        timeout: int = 2,
        vrf: str = "",
    ) -> models.TracerouteResultDict:
        """Traceroute through ``operation/system/traceroute``; a refused or
        timed-out operation is returned as ``error``."""
        body = {"TTL": min(ttl, 255), "waitTime": timeout}
        try:
            reply = self._operation(
                "traceroute", destination, body, source, vrf, 3 * timeout * min(ttl, 30)
            )
        except (CommandErrorException, ConnectionException) as exc:
            return {"error": str(exc)}
        return openapi_parsers.traceroute(reply or [])

    def _operation(
        self, kind: str, destination: str, body: Dict[str, Any], source: str, vrf: str, wait: int
    ) -> Any:
        """POST ``operation/system/<kind>/<IPv4|IPv6|HostName>/host/<destination>/:transmit``.

        The switch stores VRF names in lower case and only accepts those;
        ``wait`` (seconds) is added to the HTTP timeout. The destination is
        URL-quoted, so a host name cannot change the path.
        """
        if vrf:
            body["vrf"] = vrf.lower()
        if source:
            body["sourceIpAddress"] = {"address": source, "ipAddressType": self._ip_type(source)}
        host = quote(destination, safe=":")
        path = f"/v0/operation/system/{kind}/{self._ip_type(destination)}/host/{host}/:transmit"
        return self._api().post(path, body, timeout=self.timeout + wait)

    @staticmethod
    def _ip_type(address: str) -> str:
        """``IPv4`` / ``IPv6`` (host type of the ping / traceroute operations);
        host names are ``HostName``."""
        try:
            return "IPv6" if ipaddress.ip_address(address).version == 6 else "IPv4"
        except ValueError:
            return "HostName"
