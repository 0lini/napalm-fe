"""Tests for the configuration management workflow."""

import pytest
from napalm.base.exceptions import MergeConfigException

from .conftest import PatchedFEDriver


@pytest.fixture
def driver():
    driver = PatchedFEDriver("host", "user", "pass")
    # compare_config() reads the running config of the real Fabric Engine 9.4 capture
    driver.api.current_test = "test_get_config"
    driver.api.current_test_case = "fabric_engine_9.4"
    return driver


CONFIG = """
# comment
interface gigabitEthernet 1/2
name "new port"
exit
"""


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


# Real output of a rejected config line (Fabric Engine 9.4 VM)
COMMUNITY_EXISTS = """\
snmp-server community "napalm-ro" index first secname readgrp

Error: The community entry already exists.
"""


def test_driver_name():
    from napalm import get_network_driver

    assert get_network_driver("fe").__name__ == "FEDriver"


def test_merge_compare_commit(driver):
    driver.load_merge_candidate(config=CONFIG)
    # interface exists already (case-insensitive match), only the name changes
    assert driver.compare_config() == 'interface gigabitEthernet 1/2\n+name "new port"\nexit'
    driver.commit_config()
    assert driver.api.config == [
        "configure terminal",
        "interface gigabitEthernet 1/2",
        'name "new port"',
        "exit",
        "end",
    ]
    assert driver.api.saved == [None]  # "save config" through the API


def test_commit_no_save(driver):
    driver.save_on_commit = False
    driver.load_merge_candidate(config="ntp server 10.0.0.1")
    driver.commit_config()
    assert driver.api.saved == []


def test_get_config_without_saved_config(driver):
    """Real output of a switch that never saved its configuration (9.4 VM)."""
    original = driver.api.cli

    def cli(commands, **kwargs):
        return [
            'Can\'t open "/intflash/config.cfg" 0x2 to read'
            if command.startswith("more ")
            else original([command], **kwargs)[0]
            for command in commands
        ]

    driver.api.cli = cli
    config = driver.get_config()
    assert config["startup"] == ""
    assert config["running"]


def test_config_error_pattern_matches_real_errors():
    from napalm_fe.fe import CLI_ERROR_RE

    assert CLI_ERROR_RE.search(COMMUNITY_EXISTS)
    assert CLI_ERROR_RE.search("% Invalid input detected at '^' marker.")
    # log lines with severity ERROR are not config errors
    log = (
        "1 2026-11-17T15:51:40.608Z 5520-24T-FabricEngine CP1 - 0x00030606 - 00000000 "
        "GlobalRouter SW ERROR Could not open primary config file /intflash/config.cfg"
    )
    assert not CLI_ERROR_RE.search(log)


def test_options():
    driver = PatchedFEDriver("h", "u", "p")
    assert (driver.port, driver.ssl_verify) == (9443, False)
    driver = PatchedFEDriver(
        "h", "u", "p", optional_args={"port": "8443", "ssl_verify": "/etc/ca.pem"}
    )
    assert (driver.port, driver.ssl_verify) == (8443, "/etc/ca.pem")


def test_failed_merge_message(driver):
    """Says that nothing was rolled back (like napalm-dellos10)."""
    driver.api.cli = lambda commands, **kw: ["", COMMUNITY_EXISTS, ""]
    driver.load_merge_candidate(config="foo")
    with pytest.raises(MergeConfigException) as exc:
        driver.commit_config()
    message = str(exc.value)
    assert "automatic rollback not available" in message
    assert "Error: The community entry already exists." in message


# Real reply of the API's CLI operation (Fabric Engine 9.4) for a rejected command
API_INVALID_INPUT = "        ^\n% Invalid input detected at '^' marker.\n"


@pytest.mark.parametrize(
    "outputs",
    [
        ["", API_INVALID_INPUT, "", ""],  # error output (continue_on_failure)
        ["", API_INVALID_INPUT],  # the switch skipped the rest
        ["", "something with Error"],  # skipped after a line the switch counts as failed
    ],
)
def test_merge_error(driver, outputs):
    driver.api.cli = lambda commands, continue_on_failure=True, timeout=None: outputs
    driver.load_merge_candidate(config="foo\nbar")
    with pytest.raises(MergeConfigException, match="automatic rollback not available") as exc:
        driver.commit_config()
    assert "foo" in str(exc.value)
    assert driver.api.saved == []  # not saved


def test_save_failure(driver):
    from napalm.base.exceptions import CommandErrorException

    def save_config(name=None):
        if name is None:
            raise CommandErrorException("OpenAPI POST ... failed: HTTP 500")

    driver.api.save_config = save_config
    driver.load_merge_candidate(config="foo")
    with pytest.raises(CommandErrorException, match="Saving the configuration failed"):
        driver.commit_config()


def test_merge_stops_at_vlan_error(driver):
    """Real error output of the API (9.4) starts with a BEL; "end" is skipped."""
    error = "\n\x07Error: The specified VLAN ID is invalid or already in use \n\n"
    driver.api.cli = lambda commands, **kw: ["Enter configuration commands...\n", error]
    driver.load_merge_candidate(config="vlan create 10 type port-mstprstp 0")
    with pytest.raises(MergeConfigException, match="already in use"):
        driver.commit_config()


def test_commit_confirm_not_supported(driver):
    driver.load_merge_candidate(config=CONFIG)
    with pytest.raises(NotImplementedError):
        driver.commit_config(revert_in=300)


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
    driver.api.current_test_case = case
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


# --- commands that ask for a password are never sent (the switch crashed) ----


@pytest.mark.parametrize(
    "line",
    [
        "username admin2 level rw",
        "username add ops level ro enable",
        "  cli password rwa read-write-all",
        "password create-user operator ops",
    ],
)
def test_password_prompt_commands_are_refused(driver, line):
    from napalm.base.exceptions import CommandErrorException

    with pytest.raises(MergeConfigException, match="ask for a password"):
        driver.load_merge_candidate(config=f"prompt x\n{line}")
    assert driver.candidate_config is None
    with pytest.raises(CommandErrorException, match="ask for a password"):
        driver.cli([line])
    # also if a candidate was set without load_merge_candidate
    driver.candidate_config = line
    with pytest.raises(MergeConfigException, match="ask for a password"):
        driver.commit_config()
    assert driver.api.requests == [] and driver.api.config == []


def test_harmless_user_and_password_lines_are_sent(driver):
    """``no username`` only asks (y/n), which the CLI operation answers."""
    lines = ["no username ops", "password hash sha2", "snmp-server user x group y"]
    driver.load_merge_candidate(config="\n".join(lines))
    driver.commit_config()
    assert driver.api.config == ["configure terminal", *lines, "end"]


def test_get_vlans_keys_are_strings(driver):
    """Like the official drivers (and NAPALM's model): VLAN IDs as strings."""
    driver.api.current_test = "test_get_vlans"
    vlans = driver.get_vlans()
    assert vlans and all(isinstance(vlan_id, str) for vlan_id in vlans)


# --- one request per getter ----------------------------------------------------


def test_cli_commands_of_a_getter_go_in_one_request(driver):
    """The CLI operation takes a list: a getter sends its commands together."""
    calls = []
    original = driver.api.cli

    def cli(commands, **kwargs):
        calls.append(list(commands))
        return original(commands, **kwargs)

    driver.api.cli = cli
    driver.api.current_test = "test_get_environment"
    driver.get_environment()
    driver.api.current_test = "test_get_interfaces_counters"
    driver.get_interfaces_counters()
    driver.api.current_test = "test_get_config"
    driver.get_config()
    driver.get_config(retrieve="startup")
    assert driver.get_config(retrieve="candidate") == {
        "running": "",
        "startup": "",
        "candidate": "",
    }
    assert calls == [
        ["show sys-info", "show khi performance cpu", "show khi performance memory"],
        [
            "show interfaces gigabitEthernet statistics",
            "show interfaces gigabitEthernet statistics verbose",
            "show interfaces gigabitEthernet error",
        ],
        ["show running-config", "more /intflash/config.cfg"],
        ["more /intflash/config.cfg"],
    ]


def test_cli_runs_its_commands_in_one_request(driver):
    calls = []
    driver.api.cli = lambda commands, **kw: calls.append(list(commands)) or ["a", "b"]
    assert driver.cli(["show clock", "show sys-info"]) == {"show clock": "a", "show sys-info": "b"}
    assert calls == [["show clock", "show sys-info"]]
