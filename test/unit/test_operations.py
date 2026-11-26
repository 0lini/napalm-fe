"""Unit tests for ping / traceroute, routes, BGP and NTP beyond NAPALM's suite."""

import pytest
from napalm.base.exceptions import CommandErrorException

from napalm_fe import openapi_parsers, parsers

from .conftest import PatchedFEDriver

CASE = "fabric_engine_9.4_lab"


def _driver(test):
    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = test
    driver.api.current_test_case = CASE
    return driver


def test_ping_without_answer():
    """Real reply (9.4) when nothing answers: only isTimeout."""
    assert openapi_parsers.ping({"isTimeout": True}, 5) == {
        "success": {
            "probes_sent": 5,
            "packet_loss": 5,
            "rtt_min": 0.0,
            "rtt_max": 0.0,
            "rtt_avg": 0.0,
            "rtt_stddev": 0.0,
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
    # the switch stores VRF names in lower case; "timeoutInterval" breaks every ping
    assert body == {
        "count": 2,
        "datasize": 64,
        "vrf": "test",
        "sourceIpAddress": {"address": "198.51.100.1", "ipAddressType": "IPv4"},
    }
    with pytest.raises(NotImplementedError):
        driver.ping("192.0.2.2", source_interface="Vlan10")


def test_ping_and_traceroute_errors():
    """Real error (9.4) for an unknown VRF: returned as NAPALM's "error"."""
    driver = _driver("test_ping")

    def post(path, body, timeout=None):
        raise CommandErrorException("OpenAPI POST ... failed: HTTP 422 VRF does not exist")

    driver.api.post = post
    assert "VRF does not exist" in driver.ping("192.0.2.2", vrf="nope")["error"]
    assert "VRF does not exist" in driver.traceroute("192.0.2.2", vrf="nope")["error"]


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
    assert driver._ip_type("switch.example.com") == "HostName"


@pytest.mark.parametrize(
    "destination, protocol, longer, expected",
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


def test_route_interfaces():
    driver = _driver("test_get_route_to")
    routes = driver.get_route_to("10.0.2.15")  # MgmtRouter
    assert routes["10.0.2.0/24"][0]["outgoing_interface"] == "mgmt-oob"
    assert routes["10.0.2.0/24"][0]["routing_table"] == "MgmtRouter"
    loopback = driver.get_route_to("203.0.113.1")["203.0.113.1/32"][0]
    assert (loopback["protocol"], loopback["outgoing_interface"]) == ("connected", "")
    assert openapi_parsers.route_interface(
        {"localInterfaceType": "LAG", "localInterfaceName": 1}
    ) == ("MLT-1")


# Real output of a reachable server (Extreme KB 000115041, VOSS 8.10)
NTP_REACHABLE = """\
              NTP Server : 192.0.2.30
------------------------------------------
                 Stratum : 2
                 Version : NTPv3
               Broadcast : No
            Auth Enabled : Disabled
             Auth Status : Not-Auth
             Sync Status : Discarded-not valid
            Reachability : Reachable
              Root Delay : 0.519
               Root Disp : 10292.313
                   Delay : 1.146
              Dispersion : 3.862
                  Offset : 32556.205
               Precision : -23
                  Jitter : 14.496
              Last Event : Reachable
"""

# Real output of a server name that is not resolved (lab, Fabric Engine 9.4)
NTP_UNKNOWN = """\
              NTP Server : 0.aerohive.pool.ntp.org
------------------------------------------
                 Stratum : Unknown
                 Version : Unknown
               Broadcast : Unknown
            Auth Enabled : Unknown
             Auth Status : Unknown
"""


def test_ntp_statistics_values():
    reachable, unknown = parsers.parse_ntp_statistics(NTP_REACHABLE + "\n" + NTP_UNKNOWN)
    assert reachable == {
        "remote": "192.0.2.30",
        "referenceid": "",
        "synchronized": False,
        "stratum": 2,
        "type": "",
        "when": "",
        "hostpoll": -1,
        "reachability": -1,
        "delay": 1.146,
        "offset": 32556.205,
        "jitter": 14.496,
    }
    assert (unknown["stratum"], unknown["delay"], unknown["reachability"]) == (-1, -1.0, -1)


def test_bgp_not_configured():
    driver = _driver("test_get_bgp_neighbors")
    driver.api.cli = lambda commands, **kw: ["" for _ in commands]
    assert driver.get_bgp_neighbors() == {}
    assert driver.get_bgp_neighbors_detail() == {}
    assert driver.get_bgp_config() == {}


def test_bgp_filters():
    driver = _driver("test_get_bgp_neighbors_detail")
    detail = driver.get_bgp_neighbors_detail("192.0.2.2")["global"]
    assert list(detail) == [65002] and detail[65002][0]["remote_address"] == "192.0.2.2"
    driver = _driver("test_get_bgp_config")
    assert list(driver.get_bgp_config(neighbor="192.0.2.10")["_"]["neighbors"]) == ["192.0.2.10"]
    assert driver.get_bgp_config(group="nope") == {}
    assert parsers.parse_bgp_route_count("") == -1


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
