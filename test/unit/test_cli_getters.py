"""The getters that read CLI text: options and filters.

The outputs are the recorded ones of ``mocked_data`` (Fabric Engine 9.4 lab)
unless a test says where its text is from.
"""

import pytest
from napalm.base.exceptions import CommandErrorException

from napalm_fe.cli_getters import asks_for_password

from .conftest import PatchedFEDriver

LAB = "fabric_engine_9.4_lab"
# Fabric Engine 9.4 (lab, 2026-12-14): the reply to "more" of a file that
# does not exist - the lab switches never save their configuration
NO_FILE = 'Can\'t open "/intflash/config.cfg" 0x2 to read\n'
BOOT_CHOICE = (
    'choice primary config-file "/intflash/config.cfg"\n'
    'choice primary backup-config-file "/intflash/config.cfg"\n'
)


def _driver(test, case=LAB, optional_args=None):
    driver = PatchedFEDriver("h", "u", "p", optional_args=optional_args)
    driver.api.current_test = test
    driver.api.current_test_case = case
    return driver


def _cli_driver(outputs, optional_args=None):
    """A driver whose CLI operation answers from ``outputs`` (command -> text)."""
    driver = PatchedFEDriver("h", "u", "p", optional_args=optional_args)
    sent = []

    def cli(commands, timeout=None):
        sent.extend(commands)
        return [outputs[command] for command in commands]

    driver.api.cli = cli
    return driver, sent


def test_get_config_only_as_text():
    with pytest.raises(NotImplementedError):
        _driver("test_get_config").get_config(format="xml")


def test_get_config_reads_only_what_is_asked_for():
    driver = _driver("test_get_config")
    config = driver.get_config(retrieve="running")
    assert "software version" in config["running"]
    assert config["startup"] == ""
    assert driver.api.requests == ["cli: ['show running-config']"]


def test_get_config_full_asks_for_the_defaults():
    # which command is sent; the text is the recorded one without defaults
    recorded = _driver("test_get_config").api.cli(["show running-config"])[0]
    driver, sent = _cli_driver({"show running-config verbose": recorded})
    assert "software version" in driver.get_config(retrieve="running", full=True)["running"]
    assert sent == ["show running-config verbose"]


def test_startup_config_without_a_saved_file():
    driver, sent = _cli_driver(
        {"show boot config choice": BOOT_CHOICE, "more /intflash/config.cfg": NO_FILE}
    )
    assert driver.get_config(retrieve="startup")["startup"] == ""
    # primary and backup are the same file: it is read once
    assert sent == ["show boot config choice", "more /intflash/config.cfg"]


def test_startup_config_file_option():
    saved = _driver("test_get_config").api.cli(["more /intflash/config.cfg"])[0]
    driver, sent = _cli_driver(
        {"more /intflash/saved.cfg": saved}, {"startup_config_file": "/intflash/saved.cfg"}
    )
    startup = driver.get_config(retrieve="startup")["startup"]
    assert sent == ["more /intflash/saved.cfg"]
    assert startup == _driver("test_get_config").get_config(retrieve="startup")["startup"]


def test_startup_config_file_option_with_a_missing_file():
    driver, _ = _cli_driver(
        {"more /intflash/config.cfg": NO_FILE}, {"startup_config_file": "/intflash/config.cfg"}
    )
    assert driver.get_config(retrieve="startup")["startup"] == ""


@pytest.mark.parametrize(
    ("group", "neighbor", "expected"),
    [
        ("", "", ["192.0.2.10", "192.0.2.2", "192.0.2.99"]),
        ("_", "", ["192.0.2.10", "192.0.2.2", "192.0.2.99"]),
        ("", "192.0.2.2", ["192.0.2.2"]),
        ("_", "192.0.2.99", ["192.0.2.99"]),
        ("", "192.0.2.77", []),
    ],
)
def test_bgp_config_filters(group, neighbor, expected):
    config = _driver("test_get_bgp_config").get_bgp_config(group=group, neighbor=neighbor)
    assert sorted(config["_"]["neighbors"]) == expected


def test_bgp_config_of_an_unknown_group():
    assert _driver("test_get_bgp_config").get_bgp_config(group="core") == {}


def test_a_rejected_show_command_is_an_error():
    # Fabric Engine 9.4 (lab): the CLI operation's text for an unknown command
    driver, _ = _cli_driver({"show nosuch": "        ^\n% Invalid input detected at '^' marker.\n"})
    with pytest.raises(CommandErrorException, match="Invalid input detected"):
        driver._cli_show("show nosuch")
    # cli() returns the switch's text instead
    assert "Invalid input" in driver.cli(["show nosuch"])["show nosuch"]


@pytest.mark.parametrize(
    "command",
    [
        "username add ops level ro enable",
        "usern add ops level ro enable",  # the CLI accepts abbreviations (9.4: "sh clock")
        "user ops level rw",
        "cli password rwa read-write-all",
        "cli pass rwa read-write-all",
        "cl p rwa read-write-all",
        "password create-user operator ops",
        "pass create operator ops",
        "prompt x\n  USERNAME add ops level ro",
    ],
)
def test_cli_refuses_commands_that_ask_for_a_password(command):
    driver, sent = _cli_driver({})
    with pytest.raises(CommandErrorException, match="asks for a password"):
        driver.cli([command])
    assert sent == []


@pytest.mark.parametrize(
    "command",
    [
        "no username ops",
        "password hash sha2",
        "password change-interval 24",
        "cli timeout 900",
        "snmp-server user x group y",
        "clock time-zone Europe Berlin",
        "prompt fe1",
        "show cli username",
        "",
    ],
)
def test_other_commands_are_not_taken_for_password_prompts(command):
    assert not asks_for_password(command)


def test_sanitized_config_keeps_the_lacp_key():
    # Fabric Engine 9.4 (lab, fe2): lines of "show running-config"; the key of
    # an LACP aggregation is an ID, no secret
    lines = [
        "interface mlt 2",
        "lacp enable key 2",
        "exit",
        "interface GigabitEthernet 1/9",
        "no shutdown",
        "lacp key 2 aggregation enable timeout-time short",
        "lacp enable",
        "exit",
    ]
    text = "\n".join(lines) + "\n"
    driver, _ = _cli_driver({"show running-config": text})
    assert driver.get_config(retrieve="running", sanitized=True)["running"] == text
