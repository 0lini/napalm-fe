"""Tests for the OpenAPI session and the driver plumbing."""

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
        self.content = b"" if body is None else b"{}"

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
    with pytest.raises(openapi.OpenApiError) as exc:
        session.get("/v0/state/forwarding/ip-arp?vr_name=TEST")
    assert (exc.value.status, exc.value.error_code) == (404, 404)
    assert exc.value.message == "VRF does not exist"
    message = str(exc.value)
    assert message.endswith("failed: HTTP 404 VRF does not exist")
    assert "decoded_payload" not in message and "192.0.2.50" not in message


def test_login_failures(monkeypatch):
    session, _ = _session(monkeypatch, [FakeResponse(401, {"errorCode": 401, "errorMessage": "x"})])
    with pytest.raises(ConnectionException, match="login failed") as refused:
        session.open()
    # a refused login (9.4: 401 "Invalid username or password"): the API is
    # there, so no hint about what it needs
    assert "local-mgmt" not in str(refused.value)
    # Fabric Engine 9.3.0.0 (no OpenAPI): the reply tells what is needed
    session, _ = _session(monkeypatch, [requests.ConnectionError("Connection reset by peer")])
    with pytest.raises(ConnectionException, match="9.3.1 or later.*local-mgmt enable"):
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

        def get(self, path):
            opened.append(path)
            return {}

    monkeypatch.setattr("napalm_fe.fe.OpenApiSession", Session)
    driver = FEDriver(
        "192.0.2.10", "rwa", "secret", optional_args={"port": "8443", "ssl_verify": "/etc/ca.pem"}
    )
    driver.open()
    assert opened == [("192.0.2.10", 8443, "/etc/ca.pem", 60)]
    assert driver.is_alive() == {"is_alive": True}
    assert opened[-1] == "/v0/state/capabilities/openapi"
    driver.close()
    assert opened[-1] == "closed"
    assert driver.is_alive() == {"is_alive": False}


def test_default_options():
    driver = FEDriver("192.0.2.10", "rwa", "secret")
    assert (driver.port, driver.ssl_verify) == (9443, False)


def _api_driver(test, case="fabric_engine_9.4_lab"):
    from .conftest import PatchedFEDriver

    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = test
    driver.api.current_test_case = case
    return driver


def test_lldp_detail_for_one_port():
    driver = _api_driver("test_get_lldp_neighbors_detail")
    assert list(driver.get_lldp_neighbors_detail("1/1")) == ["1/1"]
    assert driver.get_lldp_neighbors_detail("1/20") == {}


def test_arp_vrf_case_and_unknown_vrf():
    driver = _api_driver("test_get_arp_table_with_vrf", "fabric_engine_9.4_lab")
    # the switch stores VRF names in lower case ("test"); the lookup ignores the case
    assert driver.get_arp_table(vrf="test") == driver.get_arp_table(vrf="TEST")
    driver.api.get = lambda path: (
        [{"name": "GlobalRouter"}, {"name": "test"}] if path.endswith("/vrf") else []
    )
    assert driver.get_arp_table(vrf="TEST") == []  # VRF exists, no entries
    with pytest.raises(CommandErrorException, match="does not exist"):
        driver.get_arp_table(vrf="NOPE")


def test_driver_without_connection():
    driver = FEDriver("192.0.2.10", "rwa", "secret")
    with pytest.raises(ConnectionClosedException):
        driver._api_get("/v0/state/system")


def test_insecure_warning_only_for_the_switch(monkeypatch):
    """verify=False mutes urllib3's warning for requests to the switch's
    address (urllib3's own message), not for other hosts; the filter stays,
    so it also holds for sessions in other threads."""
    import threading
    import warnings

    insecure = openapi.urllib3.exceptions.InsecureRequestWarning
    message = "Unverified HTTPS request is being made to host '{}'. Adding certificate ..."

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        session, http = _session(monkeypatch, [FakeResponse(200, {"token": "t1"})])
        session.open()  # verify=False is the default
        thread = threading.Thread(
            target=lambda: warnings.warn(message.format("192.0.2.10"), insecure, stacklevel=1)
        )
        thread.start()
        thread.join()
        warnings.warn(message.format("192.0.2.10"), insecure, stacklevel=1)
        assert caught == []
        warnings.warn(message.format("192.0.2.100"), insecure, stacklevel=1)
        assert len(caught) == 1
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        session, http = _session(monkeypatch, [FakeResponse(200, {"token": "t1"})], verify=True)
        session.open()
        warnings.warn(message.format("192.0.2.10"), insecure, stacklevel=1)
        assert len(caught) == 1


def test_post_operation(monkeypatch):
    reply = {"isTimeout": True}  # real reply (9.4) of a ping without answer
    session, http = _session(
        monkeypatch,
        [FakeResponse(200, {"token": "t1"}), FakeResponse(200, reply), FakeResponse(204)],
    )
    session.open()
    path = "/v0/operation/system/ping/IPv4/host/192.0.2.99/:transmit"
    assert session.post(path, {"count": 2}, timeout=30) == reply
    method, url, _, kwargs = http.requests[1]
    assert (method, url.rsplit("/rest/openapi", 1)[1]) == ("POST", path)
    assert kwargs["json"] == {"count": 2} and kwargs["timeout"] == 30
    assert session.post(path, {}) is None  # 204 without a body


def test_is_alive_asks_the_switch():
    driver = _api_driver("test_is_alive")

    def unreachable(path):
        raise ConnectionException("OpenAPI GET ... failed: Read timed out")

    def answer(status):
        def get(path):
            raise openapi.OpenApiError("GET", path, status, status, "")

        return get

    driver.api.get = unreachable
    assert driver.is_alive() == {"is_alive": False}
    driver.api.get = answer(503)  # the API answered
    assert driver.is_alive() == {"is_alive": True}
    driver.api.get = answer(401)  # the switch no longer accepts a new token either
    assert driver.is_alive() == {"is_alive": False}
    driver.api.get = lambda path: {}
    driver.api.token = None
    assert driver.is_alive() == {"is_alive": False}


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
    server.handle_error = lambda *args: None  # a refused certificate ends the handshake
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


def test_name_with_several_addresses_uses_one_that_answers(monkeypatch, tls_switch):
    """``localhost`` on the lab host is ``::1`` and ``127.0.0.1``; the API
    only listens on the second (seen 2026-12-05)."""

    def getaddrinfo(host, port, *args, **kwargs):
        v6, v4 = (10, 1, 6, "", ("::1", port, 0, 0)), (2, 1, 6, "", ("127.0.0.1", port))
        return {"::1": [v6], "127.0.0.1": [v4]}.get(host, [v6, v4])

    monkeypatch.setattr(openapi.socket, "getaddrinfo", getaddrinfo)
    assert openapi.resolve("switch.example.com", tls_switch["port"]) == "127.0.0.1"
    # no address answers: the first one, the request then reports the error
    monkeypatch.setattr(
        openapi.socket, "create_connection", lambda *a, **kw: (_ for _ in ()).throw(OSError())
    )
    assert openapi.resolve("switch.example.com", tls_switch["port"]) == "::1"


def test_tls_record_errors_are_retried(monkeypatch):
    """The switch's TLS server sometimes fails a record
    (DECRYPTION_FAILED_OR_BAD_RECORD_MAC, LENGTH_MISMATCH); the request is
    sent again. Other TLS errors (a certificate) are not."""
    monkeypatch.setattr(openapi.time, "sleep", lambda seconds: None)
    glitch = requests.exceptions.SSLError("[SSL: DECRYPTION_FAILED_OR_BAD_RECORD_MAC] decryption")
    session, http = _session(
        monkeypatch,
        [FakeResponse(200, {"token": "t"}), glitch, glitch, FakeResponse(200, {"sysName": "fe1"})],
    )
    session.open()
    assert session.get("/v0/state/system") == {"sysName": "fe1"}
    assert len(http.requests) == 4
    session, http = _session(monkeypatch, [FakeResponse(200, {"token": "t"})] + [glitch] * 5)
    session.open()
    with pytest.raises(ConnectionException, match="BAD_RECORD_MAC"):
        session.get("/v0/state/system")
    assert len(http.requests) == 6
    session, http = _session(
        monkeypatch, [requests.exceptions.SSLError("CERTIFICATE_VERIFY_FAILED")]
    )
    with pytest.raises(ConnectionException, match="CERTIFICATE_VERIFY_FAILED"):
        session.open()
    assert len(http.requests) == 1


# --- the API's CLI operation --------------------------------------------------

# Real reply (Fabric Engine 9.4): the second command is counted as failed
CLI_REPLY = {
    "data": [
        {"cliInput": "show clock", "cliOutput": "Sun Dec 06 11:55:30 2026 UTC", "statusCode": 200},
        {
            "cliInput": "show bogus",
            "cliOutput": "^\r\n% Invalid input detected at '^' marker.",
            "statusCode": 400,
        },
    ],
    "metadata": {"failed": 1, "skipped": 0, "succeeded": 1},
}


def test_cli_operation(monkeypatch):
    """One request for the list; every command runs; the text is returned
    whatever the statusCode says, with the line ends of the CLI."""
    session, http = _session(
        monkeypatch, [FakeResponse(200, {"token": "t"}), FakeResponse(207, CLI_REPLY)]
    )
    session.open()
    assert session.cli(["show clock", "show bogus"]) == [
        "Sun Dec 06 11:55:30 2026 UTC",
        "^\n% Invalid input detected at '^' marker.",
    ]
    method, url, _, kwargs = http.requests[1]
    assert (method, url) == ("POST", "https://192.0.2.10:9443/rest/openapi/v0/operation/system/cli")
    assert kwargs["params"] == {"continue_on_failure": "true"}
    assert kwargs["json"] == ["show clock", "show bogus"]
    # a reply that does not have one output per command is not trusted
    session, http = _session(
        monkeypatch, [FakeResponse(200, {"token": "t"}), FakeResponse(200, {"data": []})]
    )
    session.open()
    with pytest.raises(CommandErrorException, match="0 outputs for 1 commands"):
        session.cli(["show clock"])


def test_cli_operation_is_sent_once(monkeypatch):
    """A command may change something: no second attempt after a TLS failure."""
    monkeypatch.setattr(openapi.time, "sleep", lambda seconds: None)
    glitch = requests.exceptions.SSLError("[SSL: DECRYPTION_FAILED_OR_BAD_RECORD_MAC] decryption")
    session, http = _session(monkeypatch, [FakeResponse(200, {"token": "t"}), glitch])
    session.open()
    with pytest.raises(ConnectionException, match="BAD_RECORD_MAC"):
        session.cli(["show clock"])
    assert len(http.requests) == 2


def test_driver_cli_through_the_operation():
    """cli() returns the output by command; a show getter raises a CLI error;
    commands that ask for a password never reach the switch (9.4 crashed)."""
    driver = FEDriver("192.0.2.10", "rwa", "secret")
    sent = []

    class Api:
        def cli(self, commands, timeout=None):
            sent.append(commands)
            return ["^\n% Invalid input detected at '^' marker." for _ in commands]

    driver.api = Api()
    assert driver.cli(["show bogus"]) == {
        "show bogus": "^\n% Invalid input detected at '^' marker."
    }
    with pytest.raises(CommandErrorException, match="'show ntp statistics' failed: % Invalid"):
        driver.get_ntp_stats()
    sent.clear()
    for command in ("username add x level ro enable", "cli password rwa read-write-all"):
        with pytest.raises(CommandErrorException, match="asks for a password"):
            driver.cli([command])
    assert sent == []
    with pytest.raises(TypeError):
        driver.cli("show clock")
    with pytest.raises(NotImplementedError):
        driver.cli(["show clock"], encoding="json")


def test_busy_switch_throttles_the_session(monkeypatch):
    """Real reply (9.4) to a fourth request of a client address at a time:
    429 "Client generic API limit reached", no Retry-After. The request is
    sent again with growing pauses until the timeout is used up."""
    clock = [1000.0]
    pauses = []

    def sleep(seconds):
        pauses.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(openapi.time, "sleep", sleep)
    monkeypatch.setattr(openapi.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(openapi.random, "uniform", lambda low, high: high)
    busy = FakeResponse(429, "Client generic API limit reached")
    session, http = _session(
        monkeypatch,
        [
            FakeResponse(200, {"token": "t"}),
            busy,
            busy,
            busy,
            FakeResponse(200, {"sysName": "fe1"}),
        ],
    )
    session.open()
    assert session.get("/v0/state/system") == {"sysName": "fe1"}
    assert pauses == [0.25, 0.5, 1.0]
    # a switch that stays busy: the error after the timeout (10 s), not before
    pauses.clear()
    session, http = _session(
        monkeypatch, [FakeResponse(200, {"token": "t"})] + [busy] * 20, timeout=10
    )
    session.open()
    with pytest.raises(CommandErrorException, match="HTTP 429"):
        session.get("/v0/state/system")
    assert pauses == [0.25, 0.5, 1.0, 2.0, 4.0]  # the next pause would pass the timeout


# Real error bodies (Fabric Engine 9.4)
GENERIC_404 = {
    "detail": "The requested URL was not found on the server. If you entered the URL manually "
    "please check your spelling and try again.",
    "status": 404,
    "title": "Not Found",
    "type": "about:blank",
}
REFUSED_422 = {
    "errorCode": 422,
    "errorMessage": "Port 1:1 is not a transceiver port",
    "resource": "/rest/openapi/v0/state/transceiver/1:1",
}


@pytest.mark.parametrize(
    "status, body, error_code, message",
    [
        (404, VRF_ERROR, 404, "VRF does not exist"),
        (404, GENERIC_404, 404, GENERIC_404["detail"]),
        (422, REFUSED_422, 422, "Port 1:1 is not a transceiver port"),
        (500, None, 500, ""),
        (503, ["not an object"], 503, ""),
    ],
)
def test_error_statuses_are_raised_with_their_codes(monkeypatch, status, body, error_code, message):
    """Every status but 401 and 429 is raised once, with the status, the
    body's errorCode and the switch's message - never repeated."""
    session, http = _session(
        monkeypatch, [FakeResponse(200, {"token": "t"}), FakeResponse(status, body)]
    )
    session.open()
    with pytest.raises(openapi.OpenApiError) as exc:
        session.get("/v0/state/system")
    assert (exc.value.status, exc.value.error_code, exc.value.message) == (
        status,
        error_code,
        message,
    )
    assert isinstance(exc.value, CommandErrorException)
    assert len(http.requests) == 2


def test_statuses_of_the_login(monkeypatch):
    """A login answered 401 is a wrong password (9.4: "Invalid username or
    password") and is not tried again; a busy switch (429) is waited out."""
    monkeypatch.setattr(openapi.time, "sleep", lambda seconds: None)
    wrong = FakeResponse(401, {"errorCode": 401, "errorMessage": "Invalid username or password"})
    session, http = _session(monkeypatch, [wrong])
    with pytest.raises(ConnectionException, match="HTTP 401 Invalid username or password$"):
        session.open()
    assert len(http.requests) == 1
    busy = FakeResponse(429, "Client generic API limit reached")
    session, http = _session(monkeypatch, [busy, busy, FakeResponse(200, {"token": "t"})])
    session.open()
    assert session.token == "t" and len(http.requests) == 3
    # a token the switch stops accepting: one new login, then the error
    session, http = _session(
        monkeypatch,
        [FakeResponse(200, {"token": "t"}), FakeResponse(401), FakeResponse(200, {"token": "u"})]
        + [FakeResponse(401)],
    )
    session.open()
    with pytest.raises(openapi.OpenApiError) as exc:
        session.get("/v0/state/system")
    assert exc.value.status == 401 and len(http.requests) == 4
