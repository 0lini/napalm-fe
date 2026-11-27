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
    with pytest.raises(CommandErrorException) as exc:
        session.get("/v0/state/forwarding/ip-arp?vr_name=TEST")
    message = str(exc.value)
    assert "VRF does not exist" in message and "404" in message
    assert "decoded_payload" not in message and "192.0.2.50" not in message


def test_login_failures(monkeypatch):
    session, _ = _session(monkeypatch, [FakeResponse(401, {"errorCode": 401, "errorMessage": "x"})])
    with pytest.raises(ConnectionException, match="login failed"):
        session.open()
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


def test_insecure_warning_only_for_own_requests(monkeypatch):
    """verify=False mutes urllib3's warning for the session's requests, not
    process-wide."""
    import warnings

    session, http = _session(monkeypatch, [FakeResponse(200, {"token": "t1"})])

    def request(method, url, **kwargs):
        warnings.warn("unverified", openapi.urllib3.exceptions.InsecureRequestWarning, stacklevel=1)
        return FakeHttp.request(http, method, url, **kwargs)

    http.request = request
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        session.open()  # verify=False is the default
        assert caught == []
        warnings.warn("other", openapi.urllib3.exceptions.InsecureRequestWarning, stacklevel=1)
        assert len(caught) == 1
    session, http = _session(monkeypatch, [FakeResponse(200, {"token": "t1"})], verify=True)
    http.request = request
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        session.open()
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

    def refused(path):
        raise CommandErrorException("OpenAPI GET ... failed: HTTP 503")

    driver.api.get = unreachable
    assert driver.is_alive() == {"is_alive": False}
    driver.api.get = refused  # the API answered
    assert driver.is_alive() == {"is_alive": True}
    driver.api.token = None
    assert driver.is_alive() == {"is_alive": False}
