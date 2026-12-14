"""Unit tests for ping / traceroute, routes, BGP and NTP beyond NAPALM's suite."""

import pytest
from napalm.base.exceptions import ConnectionException

from napalm_fe import openapi_parsers
from napalm_fe.openapi import OpenApiError

from .conftest import PatchedFEDriver

CASE = "fabric_engine_9.4_lab"


def _driver(test):
    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = test
    driver.api.current_test_case = CASE
    return driver


def test_ping_without_answer():
    """Real reply (9.4) when nothing answers: only isTimeout (no round trip times: -1)."""
    assert openapi_parsers.ping({"isTimeout": True}, 5) == {
        "success": {
            "probes_sent": 5,
            "packet_loss": 5,
            "rtt_min": -1.0,
            "rtt_max": -1.0,
            "rtt_avg": -1.0,
            "rtt_stddev": -1.0,
            "results": [],
        }
    }


def test_ping_request_body():
    driver = _driver("test_ping")
    sent = []
    driver.api.post = lambda path, body, timeout=None: (
        sent.append((path, body)) or {"isTimeout": True}
    )
    driver.ping("198.51.100.10", source="198.51.100.1", vrf="TEST", count=2, size=64)
    path, body = sent[0]
    assert path == "/v0/operation/system/ping/IPv4/host/198.51.100.10/:transmit"
    # the switch stores VRF names in lower case
    assert body == {
        "count": 2,
        "datasize": 64,
        "timeoutInterval": 2,
        "vrf": "test",
        "sourceIpAddress": {"address": "198.51.100.1", "ipAddressType": "IPv4"},
    }
    with pytest.raises(NotImplementedError):
        driver.ping("192.0.2.2", ttl=10)


def test_ping_source_interface():
    """The operation's ``interface`` (9.4: a VLAN that does not exist is 422
    "VLAN with ID 999 does not exist", a port is written ``1:3``)."""
    driver = _driver("test_ping")
    sent = []
    driver.api.post = lambda path, body, timeout=None: sent.append(body) or {"isTimeout": True}
    driver.ping("192.0.2.2", source_interface="Vlan10", timeout=1, count=1)
    driver.ping("10.3.0.2", source_interface="1/3", count=1)
    assert sent[0]["interface"] == {"interfaceType": "VLAN", "vlanId": 10}
    assert sent[0]["timeoutInterval"] == 1
    assert sent[1]["interface"] == {"interfaceType": "GIGABITETHERNET", "port": "1:3"}
    with pytest.raises(ValueError, match="port or Vlan"):
        driver.ping("192.0.2.2", source_interface="mgmt-oob")


def test_destination_is_quoted():
    """A host name cannot change the operation's path."""
    driver = _driver("test_ping")
    sent = []
    driver.api.post = lambda path, body, timeout=None: sent.append(path) or {"isTimeout": True}
    driver.ping("../../configuration/x?y")
    assert sent == [
        "/v0/operation/system/ping/hostname/host/..%2F..%2Fconfiguration%2Fx%3Fy/:transmit"
    ]


def test_ping_and_traceroute_errors():
    """What ping / traceroute return depends on the reply's status: the
    switch's own message when it refused the request (real, 9.4: 422 for an
    unknown VRF or a name it cannot resolve); any other status is raised."""
    driver = _driver("test_ping")

    def answer(status, message):
        def post(path, body, timeout=None):
            raise OpenApiError("POST", path, status, status, message)

        return post

    driver.api.post = answer(422, "VRF does not exist")
    assert driver.ping("192.0.2.2", vrf="nope") == {"error": "VRF does not exist"}
    assert driver.traceroute("192.0.2.2", vrf="nope") == {"error": "VRF does not exist"}
    driver.api.post = answer(422, "Failed to resolve host nowhere.example.com")
    assert driver.ping("nowhere.example.com") == {
        "error": "Failed to resolve host nowhere.example.com"
    }
    for status, message in ((429, "Client generic API limit reached"), (500, "")):
        driver.api.post = answer(status, message)
        with pytest.raises(OpenApiError):
            driver.ping("192.0.2.2")
        with pytest.raises(OpenApiError):
            driver.traceroute("192.0.2.2")


def test_ping_and_traceroute_http_timeout():
    """An operation that does not answer in time is an error, not an exception."""
    driver = _driver("test_ping")

    def post(path, body, timeout=None):
        raise ConnectionException("OpenAPI POST ... failed: Read timed out")

    driver.api.post = post
    assert "timed out" in driver.ping("192.0.2.2")["error"]
    assert "timed out" in driver.traceroute("192.0.2.2")["error"]


def test_traceroute_request_body():
    driver = _driver("test_traceroute")
    sent = []
    driver.api.post = lambda path, body, timeout=None: sent.append((path, body)) or []
    assert driver.traceroute("2001:db8::1", ttl=8, timeout=1, vrf="TEST") == {"success": {}}
    assert sent == [
        (
            "/v0/operation/system/traceroute/IPv6/host/2001:db8::1/:transmit",
            {"TTL": 8, "waitTime": 1, "vrf": "test"},
        )
    ]
    assert driver._ip_type("switch.example.com") == "hostname"


def test_traceroute_waits_for_every_hop():
    """The switch only answers when it is done: 3 probes of ``timeout``
    seconds per hop (9.4: TTL 30 without an answer took 180 s)."""
    driver = _driver("test_traceroute")
    waits = []
    driver.api.post = lambda path, body, timeout=None: waits.append((body["TTL"], timeout)) or []
    driver.traceroute("192.0.2.77")
    driver.traceroute("192.0.2.77", ttl=30, timeout=1)
    assert waits == [(255, 60 + 3 * 2 * 255), (30, 60 + 3 * 1 * 30)]


def test_host_names_use_the_type_the_switch_accepts():
    """9.4 answers 400 to any spelling but ``hostname`` (and 422 "Failed to
    resolve host" for a name it cannot resolve)."""
    driver = _driver("test_ping")
    paths = []
    driver.api.post = lambda path, body, timeout=None: paths.append(path) or {"isTimeout": True}
    driver.ping("srv1.example.com", count=1)
    assert paths == ["/v0/operation/system/ping/hostname/host/srv1.example.com/:transmit"]


@pytest.mark.parametrize(
    ("destination", "protocol", "longer", "expected"),
    [
        ("10.3.0.1", "", False, ["10.3.0.0/30"]),  # VRF test, connected (brouter port)
        ("10.40.0.5", "static", False, ["10.40.0.0/24"]),
        ("1.0.4.200", "bgp", False, ["1.0.4.128/25"]),  # most specific
        ("1.0.4.0/24", "connected", False, []),
        ("2001:db8:10::5", "", False, ["2001:db8:10::/64"]),
        ("203.0.113.0/24", "", True, ["203.0.113.0/24", "203.0.113.1/32", "203.0.113.100/32"]),
    ],
)
def test_route_to_filters(destination, protocol, longer, expected):
    driver = _driver("test_get_route_to")
    routes = driver.get_route_to(destination, protocol, longer)
    assert sorted(routes) == expected


def test_route_to_longest_match_per_vrf():
    """10.30.0.0/24 (GlobalRouter, static) and 10.30.0.0/25 (VRF test): the
    more specific route of one VRF does not hide the other VRF's route."""
    driver = _driver("test_get_route_to")
    routes = driver.get_route_to("10.30.0.5")
    assert {p: [r["routing_table"] for r in rs] for p, rs in routes.items()} == {
        "10.30.0.0/24": ["GlobalRouter"],
        "10.30.0.0/25": ["test"],
    }


def test_route_interfaces():
    driver = _driver("test_get_route_to")
    routes = driver.get_route_to("10.0.2.15")  # MgmtRouter
    assert routes["10.0.2.0/24"][0]["outgoing_interface"] == "mgmt-oob"
    assert routes["10.0.2.0/24"][0]["routing_table"] == "MgmtRouter"
    loopback = driver.get_route_to("203.0.113.1")["203.0.113.1/32"][0]
    assert (loopback["protocol"], loopback["outgoing_interface"]) == ("connected", "")
    names = [("LAG", 1), ("VLAN", 10), ("OOB", "Mgmt-oob1"), ("PORT", "1:3"), ("NONE", "")]
    assert [openapi_parsers.interface_name(k, n) for k, n in names] == [
        "MLT-1",
        "Vlan10",
        "mgmt-oob",
        "1/3",
        "",
    ]


def test_users_levels():
    accounts = [
        {"username": "a", "level": "ADMIN", "enabled": True, "secret": {"value": "x"}},
        {"username": "b", "level": "READ_ONLY", "enabled": False},
        {"username": "c", "level": "SOMETHING_NEW"},
        {"level": "ADMIN"},
    ]
    assert openapi_parsers.users(accounts) == {
        "a": {"level": 15, "password": "x", "sshkeys": []},
        "b": {"level": 0, "password": "", "sshkeys": []},
        "c": {"level": 0, "password": "", "sshkeys": []},
    }


def test_ipv6_neighbor_interfaces():
    tables = [
        {
            "ipv6NdList": [
                {"interfaceType": "LAG", "interfaceName": "2", "ipAddress": "2001:db8::2"},
                {"interfaceType": "PORT", "port": "1:3", "ipAddress": "2001:db8::3"},
                {"interfaceType": "VLAN", "interfaceName": "10", "ipAddress": "bogus"},
            ]
        }
    ]
    result = openapi_parsers.ipv6_neighbors(tables)
    assert [(n["interface"], n["ip"], n["mac"]) for n in result] == [
        ("MLT-2", "2001:db8::2", ""),
        ("1/3", "2001:db8::3", ""),
    ]


def test_vlan_interface_state_from_the_direct_route():
    """A VLAN without ports that is attached to the fabric (the vIST VLAN) is
    DOWN in state/vlan while its IP interface is up; the API shows that only
    as an active direct route. Without the route the interface is down (9.4:
    a VLAN interface on a VLAN without an active port had none)."""
    driver = _driver("test_get_interfaces")
    driver.api.current_test_case = "fabric_engine_9.4_vist"
    assert driver.get_interfaces()["Vlan4000"]["is_up"] is True
    get = driver.api.get
    driver.api.get = lambda path: (
        [r for r in get(path) if r.get("vlanId") != 4000]
        if path == "/v0/state/route"
        else get(path)
    )
    interfaces = driver.get_interfaces()
    assert interfaces["Vlan4000"]["is_up"] is False
    assert interfaces["Vlan10"]["is_up"] is True


def test_endpoints_a_release_does_not_have():
    """A missing endpoint (HTTP 404) only costs the data it adds: no
    last_flapped, no speed of ports without link, no vIST. Any other status,
    and a 404 of a getter's main source, is an error."""
    driver = _driver("test_get_interfaces")
    get = driver.api.get
    optional = (
        "/v0/state/link-flap-detect",
        "/v0/state/capabilities/system/ports",
        "/v0/state/route",
        "/v0/state/mlag/peers",
    )

    def answer(status, paths):
        def fake(path):
            if path in paths:
                raise OpenApiError("GET", path, status, status, "Not Found")
            return get(path)

        return fake

    complete = driver.get_interfaces()
    driver.api.get = answer(404, optional)
    reduced = driver.get_interfaces()
    assert set(reduced) == set(complete)
    assert reduced["1/1"]["is_up"] == complete["1/1"]["is_up"]
    assert all(entry["last_flapped"] == -1.0 for entry in reduced.values())
    driver.api.current_test = "test_get_chassis_members"
    assert driver.get_chassis_members() is None
    driver.api.current_test = "test_get_interfaces"
    driver.api.get = answer(500, optional)
    with pytest.raises(OpenApiError):
        driver.get_interfaces()
    driver.api.get = answer(404, ("/v1/state/ports",))
    with pytest.raises(OpenApiError):
        driver.get_interfaces()
