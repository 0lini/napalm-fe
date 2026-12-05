"""Unit tests for the SSH driver beyond NAPALM's getter suite.

CLI outputs are real (Fabric Engine 9.4 lab, banner removed).
"""

import pytest
from napalm.base.exceptions import CommandErrorException, ConnectionClosedException
from netmiko.exceptions import ReadTimeout

from napalm_fe import cli_parsers
from napalm_fe.fe_ssh import FESSHDriver

from .conftest import PatchedFESSHDriver

PING_NO_ANSWER = """
Sending ping in context grt
PING 192.0.2.99: 56 data bytes
ping: timeout
ping: timeout
no answer from 192.0.2.99
"""

PING_ALIVE = """
Sending ping in context vrf test
198.51.100.1 is alive
"""

PING_UNKNOWN = "\tUnknown Destination: srv1.example.com\n"

PING_IPV6 = """
Sending ping in context grt
64 bytes from 2001:db8:10:0:0:0:0:1: icmp_seq=0. time=0.018 ms
64 bytes from 2001:db8:10:0:0:0:0:1: icmp_seq=1. time=0.017 ms
------2001:db8:10:0:0:0:0:1 PING Statistics------
 2 packets transmitted, 2 packets received, 0% packet loss
round-trip (ms) min/avg/max = 0.017/0.017/0.018
"""

PING_VRF_WITHOUT_SOURCE = """
Sending ping in context vrf test
ping: timeout
no answer from 198.51.100.10

Please specify a sourceIp for a VRF ping!
"""

INVALID_INPUT = """                                                                      ^
% Invalid input detected at '^' marker.
"""

TRACEROUTE_NO_ANSWER = """
Sending traceroute in context vrf test
traceroute to 10.40.0.9, 3 hops max, 56 byte packets (vrf test)
 1  * * *
 2  * * *
 3  * * *
"""

TRACEROUTE_IPV6 = """
Sending traceroute in context grt
traceroute to 2001:db8:10:0:0:0:0:1, 3 hops max, 56 byte packets
 1 2001:db8:10:0:0:0:0:1 0.662 ms 0.024 ms 0.021 ms
"""


class Recorder:
    """Netmiko session that records the commands and answers with ``output``."""

    def __init__(self, output=""):
        self.output = output
        self.commands = []

    def send_command(self, command, read_timeout=None):
        self.commands.append((command, read_timeout))
        return self.output


def _driver(output=""):
    driver = FESSHDriver("192.0.2.10", "rwa", "secret")
    driver.device = Recorder(output)
    return driver


def test_ping_command():
    driver = _driver(PING_NO_ANSWER)
    driver.ping("192.0.2.99", source="192.0.2.1", vrf="TEST", count=2, size=64, timeout=1)
    # the CLI only accepts this order; VRF names in lower case
    assert driver.device.commands == [
        ("ping 192.0.2.99 datasize 64 count 2 -t 1 vrf test source 192.0.2.1", 62)
    ]
    driver.device.commands.clear()
    driver.ping("192.0.2.10", source_interface="Vlan10")
    driver.ping("192.0.2.10", source_interface="1/3")
    assert [c for c, _ in driver.device.commands] == [
        "ping 192.0.2.10 datasize 100 count 5 -t 2 interface vlan 10",
        "ping 192.0.2.10 datasize 100 count 5 -t 2 interface gigabitEthernet 1/3",
    ]
    with pytest.raises(ValueError):
        driver.ping("192.0.2.10", source_interface="MLT-1")
    with pytest.raises(NotImplementedError):
        driver.ping("192.0.2.10", ttl=10)


def test_ping_results():
    assert cli_parsers.parse_ping(PING_NO_ANSWER, 2) == {
        "success": {
            "probes_sent": 2,
            "packet_loss": 2,
            "rtt_min": -1.0,
            "rtt_max": -1.0,
            "rtt_avg": -1.0,
            "rtt_stddev": -1.0,
            "results": [],
        }
    }
    alive = cli_parsers.parse_ping(PING_ALIVE, 1)["success"]
    assert (alive["probes_sent"], alive["packet_loss"]) == (1, 0)
    assert alive["results"] == [{"ip_address": "198.51.100.1", "rtt": -1.0}]
    ipv6 = cli_parsers.parse_ping(PING_IPV6, 2)["success"]
    assert ipv6["results"][0] == {"ip_address": "2001:db8:10::1", "rtt": 0.018}
    assert (ipv6["probes_sent"], ipv6["packet_loss"], ipv6["rtt_min"]) == (2, 0, 0.017)
    assert cli_parsers.parse_ping(PING_VRF_WITHOUT_SOURCE, 1)["success"]["packet_loss"] == 1
    assert cli_parsers.parse_ping(PING_UNKNOWN, 5) == {
        "error": "Unknown Destination: srv1.example.com"
    }
    assert "Invalid input" in cli_parsers.parse_ping(INVALID_INPUT, 5)["error"]
    # real outputs (9.4) of a ping the switch does not send
    assert cli_parsers.parse_ping("\nInvalid Vlan Id.\n", 5) == {"error": "Invalid Vlan Id."}
    assert cli_parsers.parse_ping("Error: No IP address configured on outgoing interface ", 5) == {
        "error": "Error: No IP address configured on outgoing interface"
    }


def test_traceroute():
    driver = _driver(TRACEROUTE_NO_ANSWER)
    result = driver.traceroute("10.40.0.9", source="10.3.0.1", ttl=3, timeout=1, vrf="TEST")
    assert driver.device.commands == [
        ("traceroute 10.40.0.9 -m 3 -w 1 vrf test source 10.3.0.1", 69)
    ]
    assert result["success"][3]["probes"][1] == {"rtt": -1.0, "ip_address": "", "host_name": ""}
    assert len(result["success"]) == 3
    ipv6 = cli_parsers.parse_traceroute(TRACEROUTE_IPV6)["success"][1]["probes"]
    assert ipv6[1] == {"rtt": 0.662, "ip_address": "2001:db8:10::1", "host_name": "2001:db8:10::1"}
    assert len(ipv6) == 3
    assert "Invalid input" in cli_parsers.parse_traceroute(INVALID_INPUT)["error"]


def test_traceroute_waits_for_every_hop_and_stops_one_that_does_not_end():
    """Without an answer the switch needs 3 * timeout seconds per hop (9.4:
    ``-m 30 -w 2`` took 180 s); a traceroute that still runs after that is
    stopped with Ctrl-C, so that the session is at a prompt again."""
    driver = _driver(TRACEROUTE_NO_ANSWER)
    driver.traceroute("192.0.2.77")
    assert driver.device.commands == [("traceroute 192.0.2.77 -m 255 -w 2", 60 + 3 * 2 * 255)]
    sent = []

    def send_command(command, **kwargs):
        raise ReadTimeout("Pattern not detected")

    driver.device.send_command = send_command
    driver.device.write_channel = sent.append
    driver.device.find_prompt = lambda: sent.append("find_prompt") or "fe2:1#"
    driver.device.clear_buffer = lambda: sent.append("clear_buffer")
    result = driver.traceroute("192.0.2.77", ttl=30)
    assert result == {"error": "'traceroute 192.0.2.77 -m 30 -w 2' did not finish in 240 s"}
    assert sent == ["\x03", "find_prompt", "clear_buffer"]


def test_cli_returns_errors_as_output():
    driver = _driver(INVALID_INPUT)
    assert "Invalid input" in driver.cli(["show nonsense"])["show nonsense"]
    with pytest.raises(TypeError):
        driver.cli("show clock")
    with pytest.raises(NotImplementedError):
        driver.cli(["show clock"], encoding="json")


def test_getter_raises_cli_errors():
    """Real error (9.4) for an unknown VRF."""
    driver = _driver("Error: The VRF Name entered does not correspond to any VRF")
    with pytest.raises(CommandErrorException, match="does not correspond"):
        driver.get_arp_table(vrf="NOPE")
    assert driver.device.commands[0][0] == "show ip arp vrf NOPE"


def test_not_connected():
    driver = FESSHDriver("192.0.2.10", "rwa", "secret")
    with pytest.raises(ConnectionClosedException):
        driver.cli(["show clock"])
    assert driver.is_alive() == {"is_alive": False}


def test_connection_lost():
    driver = _driver()

    def lost(command, read_timeout=None):
        raise OSError("Socket is closed")

    driver.device.send_command = lost
    with pytest.raises(ConnectionClosedException, match="Socket is closed"):
        driver.cli(["show clock"])

    class Broken:
        def write_channel(self, data):
            raise OSError("Socket is closed")

    driver.device = Broken()
    assert driver.is_alive() == {"is_alive": False}


def test_open_close(monkeypatch):
    opened = []
    driver = FESSHDriver(
        "192.0.2.10", "rwa", "secret", optional_args={"port": 2201, "ssh_config_file": "x"}
    )

    def netmiko_open(device_type, netmiko_optional_args=None):
        opened.append((device_type, netmiko_optional_args))
        return Recorder()

    monkeypatch.setattr(driver, "_netmiko_open", netmiko_open)
    monkeypatch.setattr(driver, "_netmiko_close", lambda: opened.append("closed"))
    driver.open()
    assert opened[0][0] == "extreme_vsp"
    assert opened[0][1]["port"] == 2201 and opened[0][1]["ssh_config_file"] == "x"
    driver.close()
    assert opened[-1] == "closed" and driver.device is None


def test_startup_config_file_option():
    """``startup_config_file`` replaces the boot config choice; a file the
    switch cannot open (real 9.4 message) is an empty startup config."""
    driver = _driver('Can\'t open "/intflash/mine.cfg" 0x2 to read')
    driver.startup_config_file = "/intflash/mine.cfg"
    assert driver.get_config(retrieve="startup")["startup"] == ""
    assert [c for c, _ in driver.device.commands] == ["more /intflash/mine.cfg"]
    with pytest.raises(NotImplementedError):
        driver.get_config(format="json")


def test_boot_config_choice():
    """Real 9.4 output; the same file twice is read once."""
    output = (
        'choice primary config-file "/intflash/ahdhdbfi.cfg"\n'
        'choice primary backup-config-file "/intflash/aufbringen.cfg"\n'
    )
    assert cli_parsers.parse_boot_config_choice(output) == {
        "config-file": "/intflash/ahdhdbfi.cfg",
        "backup-config-file": "/intflash/aufbringen.cfg",
    }
    driver = _patched("test_get_config")  # default choice, nothing saved
    assert driver.get_config(retrieve="startup")["startup"] == ""
    assert driver.device.commands == ["show boot config choice", "more /intflash/config.cfg"]
    driver = _patched("test_get_config", "fabric_engine_9.4_lab_boot_choice")
    assert driver.get_config(retrieve="startup")["startup"].startswith("#\n")
    assert driver.device.commands == [
        "show boot config choice",
        "more /intflash/ahdhdbfi.cfg",  # missing: the backup file is used
        "more /intflash/aufbringen.cfg",
    ]


def _patched(test, case="fabric_engine_9.4_lab"):
    driver = PatchedFESSHDriver("h", "u", "p")
    driver.device.current_test = test
    driver.device.current_test_case = case
    return driver


def test_bgp_filters():
    driver = _patched("test_get_bgp_neighbors_detail")
    detail = driver.get_bgp_neighbors_detail("192.0.2.10")["global"]
    assert list(detail) == [65010]
    driver = _patched("test_get_bgp_config")
    assert list(driver.get_bgp_config(group="_")) == ["_"]
    assert driver.get_bgp_config(group="nope") == {}
    assert list(driver.get_bgp_config(neighbor="192.0.2.2")["_"]["neighbors"]) == ["192.0.2.2"]


def test_without_bgp():
    """``show ip bgp summary`` without BGP: no local AS, no neighbors."""
    driver = _driver("")
    assert driver.get_bgp_neighbors() == {}
    assert driver.get_bgp_neighbors_detail() == {}
    assert driver.get_bgp_config() == {}


def test_route_to_vrfs_and_mgmt():
    driver = _patched("test_get_route_to")
    routes = driver.get_route_to("10.0.2.15")  # MgmtRouter (show mgmt ip route)
    assert routes["10.0.2.0/24"][0]["outgoing_interface"] == "mgmt-oob"
    assert routes["10.0.2.0/24"][0]["routing_table"] == "MgmtRouter"
    # longest match per VRF: 10.30.0.0/24 GlobalRouter, 10.30.0.0/25 VRF test
    assert sorted(driver.get_route_to("10.30.0.5")) == ["10.30.0.0/24", "10.30.0.0/25"]
    brouter = driver.get_route_to("10.3.0.2")["10.3.0.0/30"][0]
    assert (brouter["protocol"], brouter["outgoing_interface"]) == ("connected", "1/3")
    loopback = driver.get_route_to("203.0.113.1")["203.0.113.1/32"][0]
    assert loopback["outgoing_interface"] == ""
    ipv6 = driver.get_route_to("2001:db8:10::5")["2001:db8:10::/64"][0]
    assert (ipv6["protocol"], ipv6["outgoing_interface"]) == ("connected", "Vlan10")


def test_interfaces_vlans_access_mlt():
    """An MLT without tagging: access MLT of its VLAN."""
    mlts = {3: {"name": "x", "type": "access", "members": ["1/7"], "vlans": [30]}}
    ports = {"1/7": {"tagging": False, "default_vlan": 30, "vlans": [30], "untag_default": False}}
    assert cli_parsers.interfaces_vlans(ports, mlts, []) == {
        "MLT-3": {"mode": "access", "tagged": [], "untagged": 30}
    }
