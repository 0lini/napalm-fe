"""NAPALM driver for Extreme Networks Fabric Engine over the OpenAPI (``fe``).

The getters use the switch's OpenAPI (HTTPS, Fabric Engine 9.3.1 or later
with a Premier license, ``openapi local-mgmt enable``): JSON from its GET
endpoints and its ping / traceroute operations. What the API has no endpoint
for (counters, BGP, NTP state, the configuration as text) comes from ``show``
commands through its CLI operation (``napalm_fe.cli_getters``). Configuration
management (``napalm_fe.config``) uses SSH and SCP: the API has no file
transfer and no immediate reboot; the SSH session is opened on first use.
"""

import ipaddress
import logging
import re
import time
from typing import Any, Dict, List, Optional, Union
from urllib.parse import quote

from napalm.base import models
from napalm.base.exceptions import (
    CommandErrorException,
    ConnectionClosedException,
    ConnectionException,
)
from napalm.base.netmiko_helpers import netmiko_args

from napalm_fe import openapi_parsers
from napalm_fe.base import FEDriverBase
from napalm_fe.cli_getters import CliGetters
from napalm_fe.config import CLI_ERROR_RE, NETMIKO_DEVICE_TYPE, PASSWORD_LINE_RE
from napalm_fe.openapi import DEFAULT_PORT, OpenApiError, OpenApiSession

logger = logging.getLogger(__name__)

# HTTP statuses with which the switch refuses an operation's request itself
REFUSED_STATUSES = (400, 404, 422)

# How long the OpenAPI may take to answer after a reboot (it starts a few
# minutes after SSH, Fabric Engine 9.4)
API_START_TIMEOUT = 600

# small GET endpoint for is_alive (the API's request limits)
ALIVE_PATH = "/v0/state/capabilities/openapi"


class FEDriver(CliGetters, FEDriverBase):
    """NAPALM driver for Extreme Networks Fabric Engine (OpenAPI)."""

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
        * ``ssh_port`` (default ``22``) and Netmiko's arguments (``secret``,
          ``key_file``, ``ssh_config_file``, ...): the SSH session of the
          configuration management.
        * configuration management (see ``napalm_fe.config``): ``allow_reboot``
          (default ``False``), ``save_config`` (``True``), ``reboot_timeout``
          (1200 s), ``dest_file_system`` (``/intflash``), ``candidate_cfg``
          (``napalm_candidate.cfg``), ``rollback_cfg`` (``napalm_rollback.cfg``).
        """
        super().__init__(hostname, username, password, timeout, optional_args)
        self._init_cli_getters()
        self.port = int(self.optional_args.get("port", DEFAULT_PORT))
        self.ssl_verify: Union[bool, str] = self.optional_args.get("ssl_verify", False)
        self.api: Optional[OpenApiSession] = None
        ssh_args = {k: v for k, v in self.optional_args.items() if k != "port"}
        self.ssh_optional_args = netmiko_args(ssh_args)
        self.ssh_optional_args["port"] = int(self.optional_args.get("ssh_port", 22))
        self.force_no_enable = False
        self.ssh_device: Any = None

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
        """Close the API session (the token is left to expire) and SSH."""
        if self.api is not None:
            self.api.close()
            self.api = None
        self._ssh_close()

    def _ssh(self) -> Any:
        """The SSH session of the configuration management (opened on first use)."""
        if self.ssh_device is None:
            self._ssh_open()
        return self.ssh_device

    def _ssh_open(self) -> None:
        self.ssh_device = self._netmiko_open(
            NETMIKO_DEVICE_TYPE, netmiko_optional_args=self.ssh_optional_args
        )

    def _ssh_close(self) -> None:
        if self.ssh_device is not None:
            try:
                self._netmiko_close()
            except Exception:  # noqa: BLE001 - the session may be gone (reboot)
                pass
            self.ssh_device = None

    def _after_reboot(self) -> None:
        """Get a new token once the OpenAPI answers again; a timeout is only
        logged (the getters then fail until the API is up)."""
        if self.api is None:
            return
        deadline = time.monotonic() + API_START_TIMEOUT
        while True:
            try:
                self.api.open()
                return
            except ConnectionException as exc:
                if time.monotonic() > deadline:
                    logger.warning("%s: the OpenAPI does not answer: %s", self.hostname, exc)
                    return
                time.sleep(10)

    def is_alive(self) -> models.AliveDict:
        """Whether the API answers (one small GET; an expired token is renewed)."""
        if self.api is None or self.api.token is None:
            return {"is_alive": False}
        try:
            self.api.get(ALIVE_PATH)
        except ConnectionException:
            return {"is_alive": False}
        except OpenApiError as exc:
            # the API answered: only a token it no longer accepts (401 after
            # a new login was tried) means the session is dead
            return {"is_alive": exc.status != 401}
        return {"is_alive": True}

    def _api(self) -> OpenApiSession:
        if self.api is None:
            raise ConnectionClosedException("Not connected to the device, call open() first")
        return self.api

    def _cli(self, command: str) -> str:
        """Run a CLI command through the API's CLI operation and return its
        output (a CLI error included).

        Commands that ask for a password are refused: the operation cannot
        answer the prompt, and on Fabric Engine 9.4 the switch's main process
        crashed and the switch rebooted.
        """
        if PASSWORD_LINE_RE.match(command):
            raise CommandErrorException(
                f"{command!r} asks for a password, which the API's CLI operation cannot answer"
            )
        output = self._api().cli([command])[0]
        return re.sub(r"^Please widen the terminal.*$", "", output, flags=re.M).strip()

    def _cli_show(self, command: str) -> str:
        """Run a ``show`` command through the CLI operation; a CLI error is raised."""
        output = self._cli(command)
        error = CLI_ERROR_RE.search(output)
        if error:
            raise CommandErrorException(f"{command!r} failed: {error.group().strip()}")
        return output

    def _api_get(self, path: str, missing: Any = None) -> Any:
        """GET an OpenAPI path (below ``/rest/openapi``).

        With ``missing``, an endpoint this release does not have (HTTP 404)
        gives that value instead of an error: for data a getter only adds to
        its result (the API differs between releases; Extreme's Ansible
        collection reads such endpoints the same way).
        """
        try:
            return self._api().get(path)
        except OpenApiError as exc:
            if missing is None or exc.status != 404:
                raise
            logger.debug("%s: no %s on this switch", self.hostname, path)
            return missing

    # ------------------------------------------------------------------
    # Getters
    # ------------------------------------------------------------------

    def _facts(self) -> Dict[str, Any]:
        return openapi_parsers.facts(
            self._api_get("/v0/state/system"), self._api_get("/v0/configuration/dns")
        )

    def get_environment(self) -> models.EnvironmentDict:
        """Return fans, power supplies, temperatures, CPU and memory.

        Fans and power supplies from the API (with capacity and output);
        temperature, CPU and memory are in no GET endpoint and come from the
        CLI (``show sys-info``, ``show khi performance cpu`` / ``memory``).
        """
        environment = openapi_parsers.environment(
            self._api_get("/v0/state/system/fans"),
            self._api_get("/v0/state/system/power-supplies"),
        )
        cli = self._cli_environment()
        for key in ("temperature", "cpu", "memory"):
            environment[key] = cli[key]  # type: ignore[literal-required]
        return environment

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
        ``is_up`` of loopbacks and ``mgmt-oob`` is their admin state; a VLAN
        interface is up if its VLAN is, or if the switch has an active
        direct route of the VLAN. A port without link reports its highest
        supported speed.
        """
        flaps = self._api_get("/v0/state/link-flap-detect", missing=[])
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
            openapi_parsers.nominal_speeds(
                self._api_get("/v0/state/capabilities/system/ports", missing=[])
            ),
            self._api_get("/v0/state/route", missing=[]),
        )

    def get_interfaces_ip(self) -> Dict[str, models.InterfacesIPDict]:
        """Return the IPv4 and IPv6 addresses of the IP interfaces."""
        return openapi_parsers.interfaces_ip(self._ip_interfaces())

    def _lldp_neighbors_detail(self) -> Dict[str, List[models.LLDPNeighborDetailDict]]:
        return openapi_parsers.lldp_neighbors_detail(self._api_get("/v0/state/lldp"))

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
        """Return the configured VLANs (keyed by VLAN ID, a string) and their
        member ports."""
        return openapi_parsers.vlans(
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

    def _network_instances(self) -> Dict[str, models.NetworkInstanceDict]:
        return openapi_parsers.network_instances(
            self._api_get("/v0/configuration/vrf"), self._ip_interfaces()
        )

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

    def _routes(self) -> List[Dict[str, Any]]:
        """``state/route`` (all VRFs; no BGP path attributes in the API)."""
        return openapi_parsers.routes(self._api_get("/v0/state/route"))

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

    def get_l2vpns(self) -> Dict[str, Dict]:
        """Return the L2 VSNs, keyed by the I-SID (a string), with the VLAN
        and the ports / MLTs attached to each: ``{"10010": {"name": "users",
        "type": "spb", "vlans": [10], "interfaces": []}, "20600": {"name":
        "cust-c", "type": "spb", "vlans": [], "interfaces": ["1/14"]}}``."""
        return openapi_parsers.l2vpns(self._api_get("/v0/configuration/spbm/l2/isid"))

    def _transceivers(self) -> Dict[str, Dict]:
        """``state/transceiver/{port}`` of every port with a transceiver in
        it, by port name: one request per port that takes one
        (``connectorType`` of ``v1/state/ports``). The switch refuses the
        request for other ports (422 "not a transceiver port")."""
        transceivers = {}
        for port in openapi_parsers.transceiver_ports(self._api_get("/v1/state/ports")):
            try:
                state = self._api_get(f"/v0/state/transceiver/{port}", missing={})
            except OpenApiError as exc:
                if exc.status != 422:
                    raise
                continue
            if state.get("populated"):
                transceivers[openapi_parsers.port_name(port)] = state
        return transceivers

    def get_optics(self) -> Dict[str, models.OpticsDict]:
        """Return the optical power (dBm) and laser bias current (mA) of the
        transceivers with diagnostics (``state/transceiver/{port}``).

        One channel (index 0) per port. The API has the current values
        only: ``avg``, ``min`` and ``max`` are -1.0.
        """
        return openapi_parsers.optics(self._transceivers())

    def get_modules(self) -> Dict[str, Dict]:
        """Return the installed power supplies and transceivers as module
        bays (the agent's ``{"members": {None: {"bays": [...]}}}``), with
        the airflow of the switch (its fan trays) and of each power supply."""
        return openapi_parsers.modules(
            self._api_get("/v0/state/system/power-supplies"),
            self._transceivers(),
            self._api_get("/v0/state/system/fans", missing=[]),
        )

    def _vist(self) -> Optional[Dict[str, Any]]:
        return openapi_parsers.vist(
            self._api_get("/v0/state/mlag/peers", missing=[]), self._api_get("/v0/state/system")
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

        ``source_interface`` is a port (``1/3``) or a VLAN interface
        (``Vlan10``); ``ttl`` is not supported by the switch's operation
        (``NotImplementedError`` unless left at its default). A refused or
        timed-out operation is returned as ``error``.
        """
        if ttl != 255:
            raise NotImplementedError("ttl is not supported by the switch's ping operation")
        body: Dict[str, Any] = {"count": count, "datasize": size, "timeoutInterval": timeout}
        if source_interface and not source:
            body["interface"] = self._interface_body(source_interface)
        try:
            reply = self._operation("ping", destination, body, source, vrf, count * timeout)
        except (OpenApiError, ConnectionException) as exc:
            return {"error": self._operation_error(exc)}
        return openapi_parsers.ping(reply or {}, count)

    @staticmethod
    def _interface_body(name: str) -> Dict[str, Any]:
        """``Vlan10`` / ``1/3`` -> the ``interface`` of the ping operation."""
        vlan = re.fullmatch(r"Vlan(\d+)", name)
        if vlan:
            return {"interfaceType": "VLAN", "vlanId": int(vlan.group(1))}
        if re.fullmatch(r"\d+/\d+(?:/\d+)?", name):
            return {"interfaceType": "GIGABITETHERNET", "port": name.replace("/", ":")}
        raise ValueError(f"source_interface must be a port or Vlan<id>, not {name!r}")

    def traceroute(
        self,
        destination: str,
        source: str = "",
        ttl: int = 255,
        timeout: int = 2,
        vrf: str = "",
    ) -> models.TracerouteResultDict:
        """Traceroute through ``operation/system/traceroute``; a refused or
        timed-out operation is returned as ``error``.

        The switch sends three probes per hop and only answers when it is
        done: without a reply from the destination that takes ``3 * timeout``
        seconds per hop up to ``ttl`` (25 minutes with the defaults), so the
        driver waits that long.
        """
        max_ttl = max(1, min(ttl, 255))
        body = {"TTL": max_ttl, "waitTime": timeout}
        try:
            reply = self._operation(
                "traceroute", destination, body, source, vrf, 3 * timeout * max_ttl
            )
        except (OpenApiError, ConnectionException) as exc:
            return {"error": self._operation_error(exc)}
        return openapi_parsers.traceroute(reply or [])

    @staticmethod
    def _operation_error(exc: Exception) -> str:
        """The ``error`` of ping / traceroute, by the reply's status: the
        switch's own message when it refused the request (400 a malformed
        request, 404 / 422 e.g. ``VRF does not exist``, ``Failed to resolve
        host``); the whole error for a timeout. Any other status (the switch
        stayed busy, a server error) is not a result of the operation and is
        raised."""
        if isinstance(exc, OpenApiError):
            if exc.status not in REFUSED_STATUSES:
                raise exc
            return exc.message or str(exc)
        return str(exc)

    def _operation(
        self, kind: str, destination: str, body: Dict[str, Any], source: str, vrf: str, wait: int
    ) -> Any:
        """POST ``operation/system/<kind>/<IPv4|IPv6|hostname>/host/<destination>/:transmit``.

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
        host names are ``hostname`` (9.4 refuses any other spelling: 400)."""
        try:
            return "IPv6" if ipaddress.ip_address(address).version == 6 else "IPv4"
        except ValueError:
            return "hostname"
