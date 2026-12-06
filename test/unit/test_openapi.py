"""Tests for the OpenAPI session and the driver plumbing."""

import re

import pytest
import requests
from napalm.base.exceptions import (
    CommandErrorException,
    ConnectionClosedException,
    ConnectionException,
)

from napalm_fe import openapi
from napalm_fe.fe import FEDriver
from napalm_fe.openapi import OpenApiSession

# Real error body (Fabric Engine 9.4): "debugLog" holds the decoded token
VRF_ERROR = {
    "debugLog": "[__init__.py:94:verify_auth_token] decoded_payload :{'username': 'rwa', "
    "'source': '192.0.2.50', 'iat': 1795191457, 'nbf': 1795191457, 'exp': 1795277857, "
    "'nonce': 'xxxxxxxxxxxxxxxxxxxxxx'}",
    "errorCode": 404,
    "errorMessage": "VRF does not exist",
    "resource": "/rest/openapi/v0/state/forwarding/ip-arp?vr_name=TEST",
}


class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code = status
        self.body = body

    def json(self):
        if self.body is None:
            raise ValueError("no JSON")
        return self.body


class FakeHttp:
    """requests.Session replacement: answers from a list, records the requests."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.requests = []
        self.headers = {}
        self.verify = None
        self.closed = False

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, dict(self.headers), kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self):
        self.closed = True


def _session(monkeypatch, answers, **kwargs):
    http = FakeHttp(answers)
    monkeypatch.setattr(openapi.requests, "Session", lambda: http)
    session = OpenApiSession("192.0.2.10", "rwa", "secret", **kwargs)
    return session, http


def test_login_and_get(monkeypatch):
    session, http = _session(
        monkeypatch,
        [FakeResponse(200, {"token": "t1", "ttl": 86400}), FakeResponse(200, {"sysName": "sw"})],
        verify="/etc/ca.pem",
    )
    session.open()
    assert session.get("/v0/state/system") == {"sysName": "sw"}
    method, url, _, kwargs = http.requests[0]
    assert (method, url) == (
        "POST",
        "https://192.0.2.10:9443/rest/openapi/v0/operation/auth-token/:generate",
    )
    assert kwargs["json"] == {"username": "rwa", "password": "secret"}
    assert http.requests[1][2]["X-Auth-Token"] == "t1"
    assert http.verify == "/etc/ca.pem"
    session.close()
    assert http.closed and session.token is None
    # the token is never ended: :disable may switch token authentication off
    assert not any(":disable" in url for _, url, _, _ in http.requests)


def test_expired_token_is_renewed_once(monkeypatch):
    session, http = _session(
        monkeypatch,
        [
            FakeResponse(200, {"token": "t1"}),
            FakeResponse(401, {"errorCode": 401}),
            FakeResponse(200, {"token": "t2"}),
            FakeResponse(200, []),
        ],
    )
    session.open()
    assert session.get("/v0/state/lldp") == []
    assert http.requests[-1][2]["X-Auth-Token"] == "t2"


def test_error_body_without_debug_log(monkeypatch):
    session, _ = _session(
        monkeypatch, [FakeResponse(200, {"token": "t1"}), FakeResponse(404, VRF_ERROR)]
    )
    session.open()
    with pytest.raises(CommandErrorException) as exc:
        session.get("/v0/state/forwarding/ip-arp", {"vr_name": "TEST"})
    message = str(exc.value)
    assert "VRF does not exist" in message and "404" in message
    assert "decoded_payload" not in message and "192.0.2.50" not in message


def test_login_failures(monkeypatch):
    session, _ = _session(monkeypatch, [FakeResponse(401, {"errorCode": 401, "errorMessage": "x"})])
    with pytest.raises(ConnectionException, match="login failed"):
        session.open()
    # Fabric Engine 9.3.0.0 (no OpenAPI): the reply tells what is needed
    session, _ = _session(monkeypatch, [requests.ConnectionError("Connection reset by peer")])
    with pytest.raises(ConnectionException, match="9.3.1 or later.*9.4.2"):
        session.open()
    session, _ = _session(monkeypatch, [FakeResponse(200, {"ttl": 86400})])
    with pytest.raises(ConnectionException, match="no token"):
        session.open()
    session, _ = _session(monkeypatch, [requests.ConnectionError("refused")])
    with pytest.raises(ConnectionException, match="refused"):
        session.open()


def test_error_without_json(monkeypatch):
    session, _ = _session(monkeypatch, [FakeResponse(200, {"token": "t1"}), FakeResponse(500)])
    session.open()
    with pytest.raises(CommandErrorException, match="HTTP 500$"):
        session.get("/v0/state/system")


# Real reply (Fabric Engine 9.4) of POST operation/system/cli?continue_on_failure=true:
# "show sys-info" counts as failed because its output contains "System Error Info"
CLI_REPLY = {
    "data": [
        {
            "cliInput": "show clock",
            "cliOutput": "\nFri Nov 20 16:31:55 2026 UTC\n\n",
            "statusCode": 200,
        },
        {
            "cliInput": "show bogus-command",
            "cliOutput": "        ^\r\n% Invalid input detected at '^' marker.\r\n",
            "statusCode": 400,
        },
        {
            "cliInput": "show sys-info",
            "cliOutput": "\nSystem Error Info : \n\tError Code                : 0\n",
            "statusCode": 400,
        },
    ],
    "metadata": {"failed": 2, "skipped": 0, "succeeded": 1},
}


def test_cli(monkeypatch):
    session, http = _session(
        monkeypatch, [FakeResponse(200, {"token": "t1"}), FakeResponse(207, CLI_REPLY)]
    )
    session.open()
    commands = ["show clock", "show bogus-command", "show sys-info"]
    outputs = session.cli(commands)
    method, url, _, kwargs = http.requests[-1]
    assert (method, url.rsplit("/rest/openapi", 1)[1]) == ("POST", "/v0/operation/system/cli")
    assert kwargs["params"] == {"continue_on_failure": "true"} and kwargs["json"] == commands
    # all outputs are returned, whatever the switch's statusCode; "\r\n" -> "\n"
    assert outputs[0] == "\nFri Nov 20 16:31:55 2026 UTC\n\n"
    assert outputs[1] == "        ^\n% Invalid input detected at '^' marker.\n"
    assert "System Error Info" in outputs[2]


def test_cli_output_count_checked(monkeypatch):
    reply = {"data": CLI_REPLY["data"][:1], "metadata": {}}
    session, _ = _session(
        monkeypatch, [FakeResponse(200, {"token": "t1"}), FakeResponse(200, reply)]
    )
    session.open()
    with pytest.raises(CommandErrorException, match="1 outputs for 2 commands"):
        session.cli(["show clock", "show sys-info"])


def test_cli_getter_without_banner():
    """The API's CLI output has no "Command Execution Time" banner:
    last_flapped then comes from "show clock"."""
    driver = _api_driver("test_get_interfaces", "fabric_engine_9.3")
    banner = re.compile(r"^\*+\n\s*Command Execution Time:.*\n\*+\n", re.M)
    files = {
        "show interfaces gigabitEthernet": banner.sub(
            "",
            driver.api.read_txt_file(driver.api.find_file("show_interfaces_gigabitEthernet.txt")),
        ),
        "show clock": "\nWed Nov 18 19:21:18 2026 UTC\n\n",
    }
    driver.api.cli = lambda commands: [files[c] for c in commands]
    interfaces = driver.get_interfaces()
    assert interfaces["1/1"]["last_flapped"] == 782.0  # as with the banner


def test_not_open():
    with pytest.raises(ConnectionException, match="not open"):
        OpenApiSession("192.0.2.10", "rwa", "secret").get("/v0/state/system")


def test_ipv6_host():
    assert OpenApiSession("2001:db8::10", "u", "p", port=8443).base_url == (
        "https://[2001:db8::10]:8443/rest/openapi"
    )


def test_driver_open_close(monkeypatch):
    opened = []

    class Session:
        token = "t1"

        def __init__(self, hostname, username, password, port, verify, timeout):
            opened.append((hostname, port, verify, timeout))

        def open(self):
            pass

        def close(self):
            opened.append("closed")

    monkeypatch.setattr("napalm_fe.fe.OpenApiSession", Session)
    driver = FEDriver("192.0.2.10", "rwa", "secret", optional_args={"ssl_verify": False})
    driver.open()
    assert opened == [("192.0.2.10", 9443, False, 60)]
    assert driver.is_alive() == {"is_alive": True}

    driver.close()
    assert opened[-1] == "closed"
    assert driver.is_alive() == {"is_alive": False}


def _api_driver(test, case="fabric_engine_9.4"):
    from .conftest import PatchedFEDriver

    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = test
    driver.api.current_test_case = case
    return driver


def test_lldp_detail_for_one_port():
    driver = _api_driver("test_get_lldp_neighbors_detail")
    assert list(driver.get_lldp_neighbors_detail("1/1")) == ["1/1"]
    assert driver.get_lldp_neighbors_detail("1/9") == {}


def test_arp_vrf_case_and_unknown_vrf():
    driver = _api_driver("test_get_arp_table_with_vrf")
    # the switch stores VRF names in lower case ("test"); the lookup ignores the case
    assert driver.get_arp_table(vrf="test") == driver.get_arp_table(vrf="TEST")
    driver.api.get = lambda path, params=None: (
        [] if path.endswith("/ip-arp") else [{"name": "GlobalRouter"}, {"name": "test"}]
    )
    assert driver.get_arp_table(vrf="TEST") == []  # VRF exists, no entries
    with pytest.raises(CommandErrorException, match="does not exist"):
        driver.get_arp_table(vrf="NOPE")


def test_driver_without_connection():
    driver = FEDriver("192.0.2.10", "rwa", "secret")
    with pytest.raises(ConnectionClosedException):
        driver._api_get("/v0/state/system")


def test_save_config(monkeypatch):
    session, http = _session(
        monkeypatch,
        [FakeResponse(200, {"token": "t1"}), FakeResponse(204), FakeResponse(204)],
    )
    session.open()
    session.save_config()
    session.save_config("/intflash/napalm_rollback.cfg")
    (_, url1, _, kwargs1), (_, _, _, kwargs2) = http.requests[1:]
    assert url1.endswith("/rest/openapi/v0/operation/system/config/:save")
    assert kwargs1["json"] == {}  # boot configuration file ("save config")
    assert kwargs2["json"] == {"name": "/intflash/napalm_rollback.cfg"}


# Real reply (Fabric Engine 9.4) of POST operation/system/cli?continue_on_failure=false:
# the commands after the failed one are skipped (statusCode 409)
CONFIG_REPLY = {
    "data": [
        {
            "cliInput": "configure terminal",
            "cliOutput": "Enter configuration commands, one per line.  End with CNTL/Z.\r\n",
            "statusCode": 200,
        },
        {
            "cliInput": "vlan create 10 type port-mstprstp 0",
            "cliOutput": "\n\x07Error: The specified VLAN ID is invalid or already in use \n\n",
            "statusCode": 400,
        },
        {"cliInput": "end", "cliOutput": "", "statusCode": 409},
    ],
    "metadata": {"failed": 1, "skipped": 1, "succeeded": 1},
}


def test_cli_stop_on_failure(monkeypatch):
    # the skipped commands (409) are left out
    reply = CONFIG_REPLY
    session, http = _session(
        monkeypatch, [FakeResponse(200, {"token": "t1"}), FakeResponse(207, reply)]
    )
    session.open()
    commands = ["configure terminal", "vlan create 10 type port-mstprstp 0", "end"]
    outputs = session.cli(commands, continue_on_failure=False, timeout=120)
    assert len(outputs) == 2
    assert http.requests[-1][3]["params"] == {"continue_on_failure": "false"}
    assert http.requests[-1][3]["timeout"] == 120


def test_insecure_warning_disabled_without_verify(monkeypatch):
    disabled = []
    monkeypatch.setattr(openapi.urllib3, "disable_warnings", disabled.append)
    session, _ = _session(monkeypatch, [FakeResponse(200, {"token": "t1"})])
    session.open()  # verify=False is the default, like NX-OS
    assert disabled == [openapi.urllib3.exceptions.InsecureRequestWarning]
    session, _ = _session(monkeypatch, [FakeResponse(200, {"token": "t1"})], verify=True)
    session.open()
    assert len(disabled) == 1


# --- connecting by name: no SNI, the certificate is still checked -----------


@pytest.fixture
def tls_switch(tmp_path):
    """A local HTTPS server that answers the token request and records the SNI
    of every handshake; its certificate is for ``switch.example.com``."""
    import datetime
    import http.server
    import json
    import ssl
    import threading

    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "switch.example.com")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("switch.example.com")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = json.dumps({"token": "t", "ttl": 86400}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    sni = []
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    context.sni_callback = lambda sock, server_name, ctx: sni.append(server_name)
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"port": server.server_address[1], "ca": str(cert_file), "sni": sni}
    server.shutdown()
    server.server_close()


def _resolve_to_localhost(monkeypatch):
    lookups = []

    def getaddrinfo(host, port, *args, **kwargs):
        lookups.append(host)
        return [(2, 1, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(openapi.socket, "getaddrinfo", getaddrinfo)
    return lookups


def test_connect_by_name_sends_no_sni_and_checks_the_certificate(monkeypatch, tls_switch):
    """Fabric Engine 9.3.2 / 9.4.0 abort a handshake with SNI: the session
    connects to the name's address, and still checks the name."""
    lookups = _resolve_to_localhost(monkeypatch)
    session = OpenApiSession(
        "switch.example.com", "rwa", "secret", port=tls_switch["port"], verify=tls_switch["ca"]
    )
    session.open()
    assert session.token == "t"
    # the name is looked up once; the connection itself goes to the address
    assert lookups[0] == "switch.example.com" and lookups.count("switch.example.com") == 1
    assert session.base_url == f"https://127.0.0.1:{tls_switch['port']}/rest/openapi"
    assert tls_switch["sni"] == [None]
    session.close()


def test_connect_by_name_refuses_a_certificate_for_another_name(monkeypatch, tls_switch):
    _resolve_to_localhost(monkeypatch)
    session = OpenApiSession(
        "other.example.com", "rwa", "secret", port=tls_switch["port"], verify=tls_switch["ca"]
    )
    with pytest.raises(ConnectionException, match="(?i)certificate|hostname"):
        session.open()
    assert session.token is None


def test_connect_by_name_without_verify(monkeypatch, tls_switch):
    _resolve_to_localhost(monkeypatch)
    session = OpenApiSession("switch.example.com", "rwa", "secret", port=tls_switch["port"])
    session.open()
    assert session.token == "t" and tls_switch["sni"] == [None]


def test_name_that_does_not_resolve(monkeypatch):
    def getaddrinfo(*args, **kwargs):
        raise OSError("Name or service not known")

    monkeypatch.setattr(openapi.socket, "getaddrinfo", getaddrinfo)
    with pytest.raises(ConnectionException, match="Cannot resolve nowhere.example.com"):
        OpenApiSession("nowhere.example.com", "rwa", "secret").open()


def test_address_is_not_looked_up(monkeypatch):
    monkeypatch.setattr(openapi.socket, "getaddrinfo", lambda *a, **kw: pytest.fail("lookup"))
    session, http = _session(monkeypatch, [FakeResponse(200, {"token": "t"})])
    session.open()
    assert http.requests[0][1].startswith("https://192.0.2.10:9443/")
    assert openapi.resolve("2001:db8::1", 9443) == "2001:db8::1"


# --- converters of the getters added from the schema -------------------------


def test_network_instances_by_name():
    driver = _api_driver("test_get_network_instances", "synthetic")
    assert list(driver.get_network_instances()) == ["GlobalRouter", "test", "MgmtRouter"]
    # VRF names are stored in lower case: compared case-insensitively
    assert list(driver.get_network_instances(name="TEST")) == ["test"]
    assert driver.get_network_instances(name="nope") == {}


def test_route_to_filters():
    driver = _api_driver("test_get_route_to", "synthetic")
    everything = driver.get_route_to()
    # only the GlobalRouter; both families
    assert list(everything) == [
        "0.0.0.0/0",
        "192.0.2.0/24",
        "1.0.4.0/24",
        "1.0.4.128/25",
        "1.0.5.0/24",
        "2001:db8:4::/48",
    ]
    assert [r["protocol"] for r in everything["1.0.4.0/24"]] == ["bgp", "ospf"]
    assert everything["192.0.2.0/24"][0]["protocol"] == "connected"
    inactive = driver.get_route_to("1.0.4.0/24", protocol="ospf")["1.0.4.0/24"][0]
    assert inactive["current_active"] is False and inactive["outgoing_interface"] == "1/5"
    # a host address selects the route to its network only with the exact prefix
    assert driver.get_route_to("1.0.4.1") == {}
    assert list(driver.get_route_to("1.0.0.0/8", longer=True)) == [
        "1.0.4.0/24",
        "1.0.4.128/25",
        "1.0.5.0/24",
    ]
    assert list(driver.get_route_to("2001:db8::/32", longer=True)) == ["2001:db8:4::/48"]
    with pytest.raises(CommandErrorException, match="Invalid destination"):
        driver.get_route_to("not-a-prefix")


def test_route_protocol_names():
    from napalm_fe.openapi_parsers import route_protocol

    assert [
        route_protocol(o) for o in ("STATIC", "DIRECT", "OSPF_INTRA", "OSPFV3_EXT1", "ISIS_L1")
    ] == ["static", "connected", "ospf", "ospfv3", "isis"]
    assert [route_protocol(o) for o in ("IBGP", "RIPNG", "RIP", "SPBM_L1", "DVR", "")] == [
        "bgp",
        "ripng",
        "rip",
        "isis",
        "dvr",
        "",
    ]


def test_converters_tolerate_missing_fields():
    from napalm_fe import openapi_parsers

    assert openapi_parsers.users([{"level": "ADMIN"}, {"username": "x"}]) == {
        "x": {"level": 0, "password": "", "sshkeys": []}
    }
    assert openapi_parsers.network_instances([{}, {"name": "v", "id": 3}]) == {
        "v": {
            "name": "v",
            "type": "L3VRF",
            "state": {"route_distinguisher": ""},
            "interfaces": {"interface": {}},
        }
    }
    assert (
        openapi_parsers.ipv6_neighbors_table(
            [{"vrName": "GlobalRouter", "ipv6NdList": [{"ipAddress": "bad"}, {}]}]
        )
        == []
    )
    assert (
        openapi_parsers.route_to([{"vrName": "GlobalRouter"}, {"prefix": {"address": "x"}}]) == {}
    )
    route = {"prefix": {"address": "10.0.0.0", "maskLength": 8}, "localInterfaceType": "NONE"}
    assert openapi_parsers.route_to([route])["10.0.0.0/8"][0] == {
        "protocol": "",
        "current_active": False,
        "last_active": False,
        "age": -1,
        "next_hop": "",
        "outgoing_interface": "",
        "selected_next_hop": False,
        "preference": -1,
        "inactive_reason": "",
        "routing_table": "GlobalRouter",
        "protocol_attributes": {},
    }


# --- transient TLS failures (the list of Extreme's own client) ---------------


def test_transient_tls_failure_is_retried_for_reads(monkeypatch):
    delays = []
    monkeypatch.setattr(openapi.time, "sleep", delays.append)
    broken = requests.exceptions.SSLError("[SSL: DECRYPTION_FAILED_OR_BAD_RECORD_MAC] bad mac")
    session, http = _session(
        monkeypatch,
        [broken, FakeResponse(200, {"token": "t"}), broken, broken, FakeResponse(200, {"a": 1})],
    )
    session.open()
    assert session.get("/v0/state/system") == {"a": 1}
    assert delays == [openapi.RETRY_DELAY] * 3


def test_transient_tls_failure_gives_up(monkeypatch):
    monkeypatch.setattr(openapi.time, "sleep", lambda seconds: None)
    broken = requests.exceptions.SSLError("LENGTH_MISMATCH")
    session, http = _session(
        monkeypatch, [FakeResponse(200, {"token": "t"}), *[broken] * openapi.ATTEMPTS]
    )
    session.open()
    with pytest.raises(ConnectionException, match="LENGTH_MISMATCH"):
        session.get("/v0/state/system")
    assert len(http.requests) == 1 + openapi.ATTEMPTS


def test_writes_and_other_failures_are_not_retried(monkeypatch):
    """A CLI or save request may have been applied: it is sent once."""
    monkeypatch.setattr(openapi.time, "sleep", lambda seconds: pytest.fail("retried"))
    broken = requests.exceptions.SSLError("DECRYPTION_FAILED_OR_BAD_RECORD_MAC")
    refused = requests.exceptions.ConnectionError("Connection refused")
    session, http = _session(
        monkeypatch, [FakeResponse(200, {"token": "t"}), broken, broken, refused]
    )
    session.open()
    with pytest.raises(ConnectionException):
        session.cli(["show clock"])
    with pytest.raises(ConnectionException):
        session.save_config()
    with pytest.raises(ConnectionException, match="refused"):
        session.get("/v0/state/system")
    assert len(http.requests) == 4
