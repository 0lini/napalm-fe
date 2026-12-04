"""Tests for the configuration management workflow."""

import re

import pytest
from napalm.base.exceptions import MergeConfigException
from netmiko.exceptions import ConfigInvalidException

from .conftest import PatchedFEDriver


@pytest.fixture
def driver():
    driver = PatchedFEDriver("host", "user", "pass")
    # compare_config() reads the running config of the real Fabric Engine 9.4 capture
    driver.device.current_test = "test_get_config"
    driver.device.current_test_case = "fabric_engine_9.4"
    return driver


CONFIG = """
# comment
interface gigabitEthernet 1/2
name "new port"
exit
"""


def test_merge_compare_commit(driver):
    driver.load_merge_candidate(config=CONFIG)
    # interface exists already (case-insensitive match), only the name changes
    assert driver.compare_config() == 'interface gigabitEthernet 1/2\n+name "new port"\nexit'
    driver.commit_config()
    assert driver.device.sent_config == [
        "interface gigabitEthernet 1/2",
        'name "new port"',
        "exit",
    ]
    assert driver.compare_config() == ""


def test_merge_from_file(driver, tmp_path):
    path = tmp_path / "cfg.txt"
    path.write_text("ntp server 10.0.0.1\n")
    driver.load_merge_candidate(filename=str(path))
    assert driver.compare_config() == "+ntp server 10.0.0.1"


def test_compare_incremental(driver):
    driver.load_merge_candidate(
        config="\n".join(
            [
                "ntp server 192.0.2.21",  # already configured -> not shown
                "no ntp server 192.0.2.22",  # configured -> removal
                "no snmp-server location",  # not configured -> addition of the "no" form
                "interface GigabitEthernet 1/1",
                "no shutdown",  # already configured
                "exit",
                "interface vlan 2000",  # new context
                "ip address 10.0.0.1/24",
                "exit",
            ]
        )
    )
    assert driver.compare_config().splitlines() == [
        "-ntp server 192.0.2.22",
        "+no snmp-server location",
        "+interface vlan 2000",
        "+ip address 10.0.0.1/24",
        "exit",
    ]


def test_compare_no_changes(driver):
    driver.load_merge_candidate(config="ntp server 192.0.2.21\nsys mtu 9600")
    assert driver.compare_config() == ""


def test_merge_missing_file(driver):
    with pytest.raises(MergeConfigException):
        driver.load_merge_candidate(filename="/does/not/exist")


def test_discard(driver):
    driver.load_merge_candidate(config="ntp server 10.0.0.1")
    driver.discard_config()
    assert driver.compare_config() == ""


def test_commit_without_candidate(driver):
    with pytest.raises(MergeConfigException):
        driver.commit_config()


def test_commit_error(driver):
    def fail(lines, **kwargs):
        assert kwargs.get("error_pattern")
        raise ConfigInvalidException("foo\n% Invalid input detected at '^' marker.")

    driver.device.send_config_set = fail
    driver.load_merge_candidate(config="foo")
    with pytest.raises(MergeConfigException):
        driver.commit_config()


def test_commit_no_save(driver):
    driver.save_on_commit = False
    driver.device.save_config = lambda *a, **kw: pytest.fail("save_config must not be called")
    driver.load_merge_candidate(config="ntp server 10.0.0.1")
    driver.commit_config()


def test_netmiko_device_type():
    from netmiko.ssh_dispatcher import CLASS_MAPPER

    from napalm_fe.fe import NETMIKO_DEVICE_TYPE

    assert NETMIKO_DEVICE_TYPE in CLASS_MAPPER


def test_save_failure_detected(driver):
    from napalm.base.exceptions import CommandErrorException

    driver.device.save_config = lambda *a, **kw: "save config\nSave config failed."
    driver.load_merge_candidate(config="ntp server 192.0.2.99")
    with pytest.raises(CommandErrorException):
        driver.commit_config()


def test_sanitize_filters():
    from napalm.base.helpers import sanitize_config

    from napalm_fe.fe import SANITIZE_FILTERS

    config = "\n".join(
        [
            "password hash sha2",
            "auto-sense isis hello-auth type hmac-sha-256",
            "isis hello-auth type hmac-md5 key isiskey key-id 1",
            "radius server host 10.0.0.1 key ******  used-by eapol  priority 1",
            "radius dynamic-server client 10.0.0.1 secret s3cr3t enable",
            'snmp-server community "public" index first secname readgrp',
            "snmp-server user admin md5 authpass aes privpass",
            "ntp authentication-key 1 md5 ntpkey",
            "#",
        ]
    )
    assert sanitize_config(config, SANITIZE_FILTERS).splitlines() == [
        "password hash sha2",
        "auto-sense isis hello-auth type hmac-sha-256",
        "isis hello-auth type hmac-md5 key <removed> key-id 1",
        "radius server host 10.0.0.1 key <removed>  used-by eapol  priority 1",
        "radius dynamic-server client 10.0.0.1 secret <removed> enable",
        "snmp-server community <removed> index first secname readgrp",
        "snmp-server user admin md5 <removed> aes <removed>",
        "ntp authentication-key 1 md5 <removed>",
        "#",
    ]


# --- rollback file (like the IOS driver: saved before every commit) --------


# --- replace (Site Engine style: install as boot config + reboot) ----------


# --- rollback -----------------------------------------------------------------


# Real output of a rejected config line (Fabric Engine 9.4 VM)
COMMUNITY_EXISTS = """\
snmp-server community "napalm-ro" index first secname readgrp

Error: The community entry already exists.
"""


def test_config_error_pattern_matches_real_errors():

    from napalm_fe.fe import CLI_ERROR_RE

    pattern = CLI_ERROR_RE.pattern  # as passed to Netmiko, which applies re.M
    # the match is the whole message: Netmiko puts it into its exception
    match = re.search(pattern, COMMUNITY_EXISTS, flags=re.M)
    assert match and match.group(0) == "Error: The community entry already exists."
    match = re.search(pattern, "foo\n% Invalid input detected at '^' marker.\n", flags=re.M)
    assert match and match.group(0) == "% Invalid input detected at '^' marker."
    # log lines with severity ERROR are not config errors
    log = (
        "1 2026-11-17T15:51:40.608Z 5520-24T-FabricEngine CP1 - 0x00030606 - 00000000 "
        "GlobalRouter SW ERROR Could not open primary config file /intflash/config.cfg"
    )
    assert not re.search(pattern, log, flags=re.M)


def test_merge_fails_on_error_without_percent(driver):
    driver.device.send_config_set = lambda lines, **kw: COMMUNITY_EXISTS
    driver.load_merge_candidate(
        config='snmp-server community "napalm-ro" index first secname readgrp'
    )
    with pytest.raises(MergeConfigException, match="already exists"):
        driver.commit_config()


def test_get_config_without_saved_config(driver):
    """Real output of a switch that never saved its configuration (9.4 VM)."""
    original = driver.device.send_command

    def send_command(command, **kwargs):
        if command.startswith("more "):
            return 'Can\'t open "/intflash/config.cfg" 0x2 to read'
        return original(command, **kwargs)

    driver.device.send_command = send_command
    config = driver.get_config()
    assert config["startup"] == ""
    assert config["running"]


def test_driver_name():
    from napalm import get_network_driver

    assert get_network_driver("fe").__name__ == "FEDriver"


def test_failed_merge_message(driver):
    """Says that nothing was rolled back (like napalm-dellos10)."""
    driver.device.send_config_set = lambda lines, **kw: COMMUNITY_EXISTS
    driver.load_merge_candidate(config="foo")
    with pytest.raises(MergeConfigException) as exc:
        driver.commit_config()
    message = str(exc.value)
    assert "automatic rollback not available" in message
    assert "Error: The community entry already exists." in message


def test_commit_updates_the_prompt(driver):
    """A new system name (prompt "...") changes the SSH prompt: Netmiko's base
    prompt is updated after the commit, like the NX-OS driver does."""
    prompts = []
    driver.device.set_base_prompt = lambda: prompts.append(1)
    driver.load_merge_candidate(config='prompt "sw1"')
    driver.commit_config()
    assert driver.device.sent_config == ['prompt "sw1"'] and prompts == [1]


def test_commit_confirm_not_supported(driver):
    driver.load_merge_candidate(config=CONFIG)
    with pytest.raises(NotImplementedError):
        driver.commit_config(revert_in=300)


def test_commit_timeout(driver):
    """A line the switch does not finish in time fails the merge as well."""
    from netmiko.exceptions import ReadTimeout

    left_config_mode = []

    def fail(lines, **kwargs):
        raise ReadTimeout("no prompt")

    driver.device.send_config_set = fail
    driver.device.exit_config_mode = lambda *a, **kw: left_config_mode.append(1)
    driver.load_merge_candidate(config="foo")
    with pytest.raises(MergeConfigException, match="automatic rollback not available"):
        driver.commit_config()
    assert left_config_mode == [1]
    # the candidate is kept, as after every failed commit
    assert driver.candidate_config == "foo"


def test_commit_connection_lost(driver):
    from napalm.base.exceptions import ConnectionClosedException

    def fail(lines, **kwargs):
        raise EOFError("closed")

    driver.device.send_config_set = fail
    driver.load_merge_candidate(config="foo")
    with pytest.raises(ConnectionClosedException):
        driver.commit_config()


def test_commit_message_not_supported(driver):
    driver.load_merge_candidate(config=CONFIG)
    with pytest.raises(NotImplementedError):
        driver.commit_config(message="change 42")


def test_load_merge_candidate_arguments(driver, tmp_path):
    path = tmp_path / "cfg.txt"
    path.write_text("ntp server 10.0.0.1\n")
    with pytest.raises(MergeConfigException):
        driver.load_merge_candidate()
    with pytest.raises(MergeConfigException):
        driver.load_merge_candidate(filename=str(path), config="ntp server 10.0.0.1")


# --- candidates taken from a complete configuration --------------------------


def test_compare_enable_in_mgmt_context(driver):
    """``enable`` is a configuration line in the ``mgmt`` contexts (real 9.4
    config: ``mgmt vlan 1006`` ... ``enable``), not the session command."""
    driver.load_merge_candidate(config="mgmt vlan 1006\nenable\nexit")
    assert driver.compare_config() == ""
    driver.load_merge_candidate(config="mgmt vlan 1006\nno enable\nexit")
    assert driver.compare_config() == "mgmt vlan 1006\n-enable\nexit"
    driver.load_merge_candidate(config="mgmt clip\nenable\nexit")
    assert driver.compare_config() == "+mgmt clip\n+enable\nexit"
    assert driver.candidate_config == "mgmt clip\nenable\nexit"


def test_compare_ip_vrf_is_not_a_context(driver):
    """``ip vrf <name>`` creates a VRF and stays in global configuration mode
    (real 9.3 config: ``ip vrf test vrfid 1`` without ``exit``)."""
    driver.load_merge_candidate(config="ip vrf blue\nsys mtu 9600\nntp server 192.0.2.99")
    assert driver.compare_config() == "+ip vrf blue\n+ntp server 192.0.2.99"


@pytest.mark.parametrize("case", ["fabric_engine_9.3", "fabric_engine_9.4", "fabric_engine_9.4_vm"])
def test_running_config_as_candidate(driver, case):
    """The output of get_config() can be loaded: the lines around it (``config
    terminal`` / ``end``) are not sent, and nothing would change."""
    driver.device.current_test_case = case
    driver.load_merge_candidate(config=driver.get_config(retrieve="running")["running"])
    lines = driver.candidate_config.splitlines()
    assert lines[0] != "config terminal" and lines[-1] != "end"
    assert "enable" in lines  # the one of the mgmt context
    assert driver.compare_config() == ""


def test_candidate_session_lines():
    from napalm_fe import parsers

    assert parsers.config_lines("enable\nconfigure terminal\n# c\n\nprompt x\nend\n") == [
        "prompt x"
    ]
    assert parsers.config_lines("end\n") == []


# --- driver basics ------------------------------------------------------------


def test_cli(driver):
    driver.device.current_test = "test_get_vlans"
    result = driver.cli(["show vlan basic"])
    assert list(result) == ["show vlan basic"]
    assert "Vlan Basic" in result["show vlan basic"]
    with pytest.raises(TypeError):
        driver.cli("show vlan basic")
    with pytest.raises(NotImplementedError):
        driver.cli(["show vlan basic"], encoding="json")


def test_not_connected():
    from napalm.base.exceptions import ConnectionClosedException

    from napalm_fe import FEDriver

    driver = FEDriver("host", "user", "pass")
    assert driver.is_alive() == {"is_alive": False}
    with pytest.raises(ConnectionClosedException):
        driver.get_facts()
    driver.close()  # closing a closed driver is fine


def test_connection_lost(driver):
    from napalm.base.exceptions import ConnectionClosedException

    def fail(*args, **kwargs):
        raise OSError("Socket is closed")

    driver.device.send_command = fail
    driver.device.write_channel = fail
    with pytest.raises(ConnectionClosedException):
        driver.get_vlans()
    assert driver.is_alive() == {"is_alive": False}


def test_command_timeout_is_the_driver_timeout():
    driver = PatchedFEDriver("host", "user", "pass", timeout=7)
    seen = {}

    def send_command(command, **kwargs):
        seen.update(kwargs)
        return ""

    driver.device.send_command = send_command
    driver.cli(["show clock"])
    assert seen == {"read_timeout": 7}


def test_get_config_format(driver):
    with pytest.raises(NotImplementedError):
        driver.get_config(format="json")
    assert driver.get_config(retrieve="startup")["running"] == ""


def test_get_vlans_keys_are_strings(driver):
    """Like the official drivers (and NAPALM's model): VLAN IDs as strings."""
    driver.device.current_test = "test_get_vlans"
    assert list(driver.get_vlans()) == ["1", "865", "1006", "4048", "4051", "4052"]


def test_get_arp_table_unknown_vrf(driver):
    from napalm.base.exceptions import CommandErrorException

    driver.device.send_command = lambda command, **kw: "% Invalid input detected at '^' marker."
    with pytest.raises(CommandErrorException, match="show ip arp vrf nope"):
        driver.get_arp_table(vrf="nope")


def test_get_lldp_neighbors_detail_interface(driver):
    """Only the asked port is returned (real 9.4 output, sent for one port)."""
    original = driver.device.send_command
    commands = []

    def send_command(command, **kwargs):
        commands.append(command)
        return original("show lldp neighbor", **kwargs)

    driver.device.current_test = "test_get_lldp_neighbors_detail"
    driver.device.send_command = send_command
    result = driver.get_lldp_neighbors_detail(interface="1/56")
    assert commands == ["show lldp neighbor port 1/56"]
    assert list(result) == ["1/56"]
    assert result["1/56"][0]["remote_chassis_id"] == "AC:4D:D9:38:30:00"
