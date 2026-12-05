"""Configuration management (both drivers, over SSH) with a fake CLI session.

The CLI outputs are real (Fabric Engine 9.4 lab, fe2, 2026-12-03); the fake
keeps the boot config choice and the log as state.
"""

import re
from pathlib import Path

import pytest
from napalm.base.exceptions import (
    CommandErrorException,
    CommitConfirmException,
    ConnectionClosedException,
    MergeConfigException,
    ReplaceConfigException,
)
from netmiko.exceptions import ConfigInvalidException, ReadTimeout

from napalm_fe import cli_parsers as parsers
from napalm_fe import config as config_module
from napalm_fe.fe import FEDriver
from napalm_fe.fe_ssh import FESSHDriver

LOG = {
    "boot": "1 2026-12-03T12:05:43.255Z 5520-24T-FabricEngine CP1 - 0x00034594 - 00000000 "
    "GlobalRouter SW INFO System boot",
    "primary": "1 2026-12-03T12:06:28.031Z fe2conf CP1 - 0x00004596 - 00000000 GlobalRouter "
    "SNMP INFO Booted with PRIMARY boot config source - {file}",
    "backup": "1 2026-12-03T12:06:28.031Z fe2conf CP1 - 0x00004640 - 00000000 GlobalRouter "
    "SNMP INFO Booted with PRIMARY BACKUP boot config source - {file}",
    "scheduled": "1 2026-12-03T12:07:57.485Z fe2conf CP1 - 0x0003068e - 00000000 GlobalRouter "
    "SW INFO Scheduled reset enabled! Unit will reset in 0 days 0 hours 5 minutes!",
    "canceled": "1 2026-12-03T12:08:04.501Z fe2conf CP1 - 0x0003068f - 00000000 GlobalRouter "
    "SW INFO Scheduled reset canceled!",
}
CODES = {
    "0x00034594": "boot",
    "0x00004596": "primary",
    "0x00004640": "backup",
    "0x0003068e": "scheduled",
    "0x0003068f": "canceled",
}
VLAN_NAME_USED = "Error: The specified Vlan name has been used."


class FakeCli:
    """Netmiko session of a switch (state: boot config choice, files, log)."""

    def __init__(self, boots="primary"):
        self.commands = []
        self.config_lines = []
        self.choice = ["/intflash/config.cfg", "/intflash/config.cfg"]
        self.files = {"/intflash/config.cfg"}
        self.log = {"boot"}
        self.boots = boots  # what the switch boots after a reset: primary, backup, none
        self.uptime = "0 day(s), 03:00:00"
        self.booted = ""  # the file the last boot loaded (logged at boot time)
        self.waiting = None  # a command that asked (y/n)
        self.reject = None  # a config line the switch rejects

    def find_prompt(self):
        return "fe2:1#"

    def set_base_prompt(self):
        return "fe2:1"

    def exit_config_mode(self):
        pass

    def send_config_set(self, lines, **kwargs):
        for line in lines:
            if line == self.reject:
                raise ConfigInvalidException(
                    f"Invalid input detected at command: {line}, matched error: {VLAN_NAME_USED}"
                )
            self.config_lines.append(line)
            match = re.match(
                r"boot config choice primary (config-file|backup-config-file) (\S+)", line
            )
            if match:
                self.choice[0 if match.group(1) == "config-file" else 1] = match.group(2)
        return "\n".join(f"fe2:1(config)#{line}" for line in lines)

    def send_command(self, command, **kwargs):
        self.commands.append(command)
        if command == "y":
            asked, self.waiting = self.waiting, None
            return self._after_yes(asked)
        if command == "show boot config choice":
            return (
                f'choice primary config-file "{self.choice[0]}"\n'
                f'choice primary backup-config-file "{self.choice[1]}"'
            )
        match = re.match(r"save config file (\S+)", command)
        if match:
            if match.group(1) in self.files:
                self.waiting = command
                return f"File [{match.group(1)}] already existing, overwrite (y/n) ?"
            return self._after_yes(command)
        if command.startswith("reset -in"):
            self.waiting = command
            return "Are you sure you want to perform a scheduled reset? (y/n) ?"
        if command == "reset -cancel":
            if "scheduled" in self.log and "canceled" not in self.log:
                self.log.add("canceled")
                return "Scheduled reset successfully canceled!"
            return "Warning! No ongoing scheduled reset!"
        if command == "reset -y":
            self.log = {"boot"}
            if self.boots != "none":
                self.log.add(self.boots)
                self.booted = self.choice[0] if self.boots == "primary" else self.choice[1]
            self.uptime = "0 day(s), 00:00:05"
            raise OSError("Socket is closed")
        if command.startswith("delete "):
            self.files.discard(command.split()[1])
            return ""
        if command == "show sys-info":
            return f"\tSysName      : fe2\n\tSysUpTime    : {self.uptime}"
        if command == "show running-config":
            return 'config terminal\nprompt "fe2"\nvlan create 10 name "users" type port-mstprstp 0 \nend'
        match = re.match(r"show logging file event-code (\S+)", command)
        if match:
            kind = CODES[match.group(1)]
            if kind not in self.log:
                return ""
            return LOG[kind].format(file=self.booted)
        raise AssertionError(f"unexpected command {command!r}")

    def _after_yes(self, command):
        match = re.match(r"save config file (\S+)", command)
        if match:
            self.files.add(match.group(1))
            return (
                f"CP-1: Save config to file {match.group(1)} successful.\n"
                'WARNING: Choice Primary Node Config file is "/intflash/config.cfg".'
            )
        if command.startswith("reset -in"):
            self.log.add("scheduled")
            self.log.discard("canceled")
            return ""
        raise AssertionError(command)


def _sent(fake):
    """The commands without the answers to (y/n) questions and the log queries."""
    return [c for c in fake.commands if c != "y" and not c.startswith("show logging")]


def _driver(fake, **options):
    driver = FESSHDriver("192.0.2.10", "rwa", "secret", optional_args=options)
    driver.device = fake
    driver._ssh_open = lambda: setattr(driver, "device", fake)
    driver._ssh_close = lambda: setattr(driver, "device", None)
    uploads = []
    driver._upload = lambda content, path: (uploads.append((path, content)), fake.files.add(path))
    driver.uploads = uploads
    return driver


class Clock:
    """time.monotonic / time.sleep without waiting: sleep advances the clock."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(config_module, "time", fake)
    return fake


def test_merge():
    fake = FakeCli()
    driver = _driver(fake)
    driver.load_merge_candidate(config='# comment\nvlan create 89 name "x" type port-mstprstp 0\n')
    assert driver.compare_config() == '+vlan create 89 name "x" type port-mstprstp 0'
    driver.commit_config()
    assert fake.config_lines == ['vlan create 89 name "x" type port-mstprstp 0']
    assert [c for c in fake.commands if c.startswith("save")] == [
        "save config file /intflash/napalm_rollback.cfg",
        "save config file /intflash/config.cfg",
    ]
    assert driver.candidate_config is None


def test_merge_without_save_and_failures():
    fake = FakeCli()
    driver = _driver(fake, save_config=False)
    driver.load_merge_candidate(config="vlan create 88 name merged type port-mstprstp 0")
    fake.reject = "vlan create 88 name merged type port-mstprstp 0"
    with pytest.raises(MergeConfigException, match="Vlan name has been used"):
        driver.commit_config()
    with pytest.raises(MergeConfigException, match="ask for a password"):
        driver.load_merge_candidate(config="username add test level rw")
    with pytest.raises(MergeConfigException, match="Either"):
        driver.load_merge_candidate()
    driver.discard_config()
    with pytest.raises(MergeConfigException, match="No candidate"):
        driver.commit_config()
    with pytest.raises(NotImplementedError):
        driver.commit_config(message="x")
    assert driver.compare_config() == ""


def test_replace():
    fake = FakeCli()
    driver = _driver(fake, allow_reboot=True)
    driver.load_replace_candidate(config='prompt "fe2rep"')
    assert driver.uploads == [
        ("/intflash/napalm_candidate.cfg", 'config terminal\nprompt "fe2rep"\nend\n')
    ]
    assert driver.compare_config() == (
        '-prompt "fe2"\n-vlan create 10 name "users" type port-mstprstp 0\n+prompt "fe2rep"'
    )
    driver.commit_config()
    # candidate as primary, the configuration before the commit as backup; restored afterwards
    assert fake.config_lines == [
        "boot config choice primary config-file /intflash/napalm_candidate.cfg",
        "boot config choice primary backup-config-file /intflash/napalm_rollback.cfg",
        "boot config choice primary config-file /intflash/config.cfg",
        "boot config choice primary backup-config-file /intflash/config.cfg",
    ]
    assert _sent(fake)[-2:] == [
        "save config file /intflash/config.cfg",
        "delete /intflash/napalm_candidate.cfg",
    ]
    assert "reset -y" in fake.commands


def test_replace_rejected():
    """The switch rejected the candidate and booted the backup file."""
    fake = FakeCli(boots="backup")
    driver = _driver(fake, allow_reboot=True)
    driver.load_replace_candidate(config="config terminal\nbroken\nend")
    with pytest.raises(ReplaceConfigException, match="before the commit"):
        driver.commit_config()
    assert fake.choice == ["/intflash/config.cfg", "/intflash/config.cfg"]
    assert "save config file /intflash/config.cfg" not in fake.commands
    driver.discard_config()  # deletes the uploaded candidate
    assert fake.commands[-1] == "delete /intflash/napalm_candidate.cfg"


def test_replace_factory_boot():
    fake = FakeCli(boots="none")
    driver = _driver(fake, allow_reboot=True)
    driver.load_replace_candidate(config="x")
    with pytest.raises(ReplaceConfigException, match="booted from: nothing"):
        driver.commit_config()


def test_replace_needs_allow_reboot_and_a_free_file_name():
    fake = FakeCli()
    driver = _driver(fake)
    driver.load_replace_candidate(config="x")
    with pytest.raises(ReplaceConfigException, match="allow_reboot"):
        driver.commit_config()
    assert "reset -y" not in fake.commands
    fake.choice[0] = "/intflash/napalm_candidate.cfg"
    with pytest.raises(ReplaceConfigException, match="boot config choice"):
        driver.load_replace_candidate(config="x")


def test_replace_switch_does_not_come_back(monkeypatch):
    fake = FakeCli()
    driver = _driver(fake, allow_reboot=True, reboot_timeout=30)

    def unreachable():
        raise OSError("Connection refused")

    driver.load_replace_candidate(config="x")
    driver._ssh_open = unreachable
    with pytest.raises(ReplaceConfigException, match="did not come back"):
        driver.commit_config()


def test_reboot_waits_for_a_new_uptime():
    """Until the switch reboots, the old session still answers with the old uptime."""
    fake = FakeCli()
    driver = _driver(fake, allow_reboot=True)
    real = fake.send_command
    calls = []

    def slow_reset(command, **kwargs):
        if command == "show sys-info" and not calls:
            calls.append(command)
            return "\tSysUpTime    : 0 day(s), 03:00:10"  # not rebooted yet
        return real(command, **kwargs)

    fake.send_command = slow_reset
    driver._reboot_and_wait(ReplaceConfigException)
    assert calls and fake.commands.count("show sys-info") == 1  # + one answered by slow_reset


def test_replace_with_commit_confirm():
    fake = FakeCli()
    driver = _driver(fake, allow_reboot=True)
    driver.load_replace_candidate(config="x")
    driver.commit_config(revert_in=300)
    # the revert target: the configuration before the commit, in the primary file
    assert [c for c in fake.commands if c.startswith("save")][:2] == [
        "save config file /intflash/napalm_rollback.cfg",
        "save config file /intflash/config.cfg",
    ]
    assert fake.config_lines[1] == (
        "boot config choice primary backup-config-file /intflash/config.cfg"
    )
    assert "reset -in 5" in fake.commands
    assert driver.has_pending_commit()
    with pytest.raises(CommitConfirmException, match="waiting"):
        driver.load_merge_candidate(config="x") or driver.commit_config(revert_in=60)
    driver.confirm_commit()
    assert not driver.has_pending_commit()
    assert _sent(fake)[-1] == "save config file /intflash/config.cfg"
    with pytest.raises(CommitConfirmException, match="No pending"):
        driver.confirm_commit()


def test_merge_with_commit_confirm_and_rollback_now():
    fake = FakeCli()
    driver = _driver(fake, allow_reboot=True)
    driver.load_merge_candidate(config="vlan create 99 type port-mstprstp 0")
    driver.commit_config(revert_in=3700)
    assert "reset -in 01:01" in fake.commands
    # saved before the reset was scheduled, the merged line is not saved
    assert fake.commands.index("save config file /intflash/config.cfg") < fake.commands.index(
        "reset -in 01:01"
    )
    assert fake.commands[-1] != "save config file /intflash/config.cfg"
    driver.rollback()  # revert now
    assert fake.commands.count("reset -y") == 1 and not driver.has_pending_commit()


def test_commit_confirm_errors():
    fake = FakeCli()
    driver = _driver(fake)
    driver.load_merge_candidate(config="x")
    with pytest.raises(CommitConfirmException, match="allow_reboot"):
        driver.commit_config(revert_in=60)
    driver = _driver(fake, allow_reboot=True)
    driver.load_merge_candidate(config="x")
    with pytest.raises(CommitConfirmException, match="whole minutes"):
        driver.commit_config(revert_in=30)
    assert driver._revert_time(2 * 86400 + 3600) == "2:01:00"
    driver.pending_revert = True
    fake.log.add("scheduled")
    fake.commands.clear()
    with pytest.raises(CommitConfirmException, match="may already have reverted"):
        fake.log.add("canceled")
        driver.confirm_commit()


def test_rollback():
    fake = FakeCli()
    driver = _driver(fake, allow_reboot=True)
    driver.rollback()
    assert fake.config_lines[:2] == [
        "boot config choice primary config-file /intflash/napalm_rollback.cfg",
        "boot config choice primary backup-config-file /intflash/config.cfg",
    ]
    assert fake.choice == ["/intflash/config.cfg", "/intflash/config.cfg"]
    assert _sent(fake)[-1] == "save config file /intflash/config.cfg"
    with pytest.raises(CommandErrorException, match="allow_reboot"):
        _driver(FakeCli()).rollback()


def test_save_failure():
    fake = FakeCli()
    driver = _driver(fake)
    real = fake.send_command
    fake.send_command = lambda command, **kwargs: (
        "% Invalid input detected at '^' marker."
        if command.startswith("save")
        else real(command, **kwargs)
    )
    driver.load_merge_candidate(config="x")
    with pytest.raises(MergeConfigException, match="Could not save"):
        driver.commit_config()


def test_fe_opens_ssh_on_demand(monkeypatch):
    """fe: SSH on ssh_port (not the API port) only when the configuration changes."""
    driver = FEDriver(
        "192.0.2.10", "rwa", "secret", optional_args={"port": 9443, "ssh_port": 2202, "secret": "e"}
    )
    opened = []
    monkeypatch.setattr(
        driver,
        "_netmiko_open",
        lambda device_type, netmiko_optional_args: (
            opened.append(netmiko_optional_args) or FakeCli()
        ),
    )
    monkeypatch.setattr(driver, "_netmiko_close", lambda: opened.append("closed"))
    assert driver.ssh_device is None
    assert driver._boot_config_choice() == ("/intflash/config.cfg", "/intflash/config.cfg")
    assert opened[0]["port"] == 2202 and opened[0]["secret"] == "e"
    driver.close()
    assert opened[-1] == "closed" and driver.ssh_device is None


def test_fe_reconnects_the_api_after_a_reboot(monkeypatch):
    driver = FEDriver("192.0.2.10", "rwa", "secret")
    attempts = []

    class Api:
        def open(self):
            attempts.append(1)
            if len(attempts) < 3:
                raise config_module.ConnectionClosedException("refused")

    monkeypatch.setattr("napalm_fe.fe.time", Clock())
    monkeypatch.setattr("napalm_fe.fe.ConnectionException", config_module.ConnectionClosedException)
    driver.api = Api()
    driver._after_reboot()
    assert len(attempts) == 3
    driver.api = None
    driver._after_reboot()  # nothing to reconnect


class FakeTransfer:
    """ExtremeVspFileTransfer replacement (the class has its own tests)."""

    space, verified, error = True, True, None
    done = []

    def __init__(self, ssh_conn, source_file, dest_file, file_system):
        with open(source_file) as fh:
            self.content = fh.read()
        self.target = f"{file_system}/{dest_file}"

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def verify_space_available(self):
        return self.space

    def transfer_file(self):
        if self.error:
            raise self.error
        FakeTransfer.done.append((self.target, self.content))

    def verify_file(self):
        return self.verified


@pytest.mark.parametrize(
    "space, verified, error, message",
    [
        (True, True, None, None),
        (False, True, None, "Insufficient space"),
        (True, False, None, "transfer to /intflash/napalm_candidate.cfg failed"),
        (True, True, OSError("No route"), "No route"),
    ],
)
def test_upload(monkeypatch, space, verified, error, message):
    monkeypatch.setattr(config_module, "ExtremeVspFileTransfer", FakeTransfer)
    monkeypatch.setattr(FakeTransfer, "space", space)
    monkeypatch.setattr(FakeTransfer, "verified", verified)
    monkeypatch.setattr(FakeTransfer, "error", error)
    FakeTransfer.done.clear()
    driver = FESSHDriver("192.0.2.10", "rwa", "secret")
    driver.device = FakeCli()
    if message:
        with pytest.raises(ReplaceConfigException, match=message):
            driver.load_replace_candidate(config="x")
        assert driver.candidate_config is None
    else:
        driver.load_replace_candidate(config="config terminal\nx\nend")
        assert FakeTransfer.done == [
            ("/intflash/napalm_candidate.cfg", "config terminal\nx\nend\n")
        ]


def test_cleanup_and_choice_failures(caplog):
    fake = FakeCli()
    driver = _driver(fake)
    fake.send_command = lambda command, **kwargs: "Error: can't delete"
    driver._delete_file("/intflash/x.cfg")
    fake.send_command = lambda command, **kwargs: (_ for _ in ()).throw(OSError("gone"))
    driver._delete_file("/intflash/x.cfg")
    assert caplog.text.count("could not delete") == 2
    fake.reject = "boot config choice primary config-file /intflash/a.cfg"
    with pytest.raises(ReplaceConfigException, match="boot config choice"):
        driver._set_boot_config_choice("/intflash/a.cfg", "/intflash/b.cfg", ReplaceConfigException)


# --- merge diff and candidate lines (real 9.4 running configuration) ---------

RUNNING_CONFIG = (
    Path(__file__).parent
    / "mocked_data/test_get_config/fabric_engine_9.4_lab/show_running_config.txt"
).read_text()


def test_merge_diff_enable_in_mgmt_context():
    """``enable`` is a configuration line in the ``mgmt`` contexts, not the
    session command."""
    assert parsers.merge_diff(RUNNING_CONFIG, "mgmt oob\nenable\nexit") == ""
    assert parsers.merge_diff(RUNNING_CONFIG, "mgmt oob\nno enable\nexit") == (
        "mgmt oob\n-enable\nexit"
    )
    assert parsers.merge_diff(RUNNING_CONFIG, "mgmt clip\nenable\nexit") == (
        "+mgmt clip\n+enable\nexit"
    )


def test_merge_diff_ip_vrf_is_not_a_context():
    """``ip vrf <name>`` creates a VRF and stays in global configuration mode
    (the running configuration has ``ip vrf test vrfid 1`` without ``exit``)."""
    candidate = "ip vrf blue\nip vrf test vrfid 1\nntp server 192.0.2.99"
    assert parsers.merge_diff(RUNNING_CONFIG, candidate) == ("+ip vrf blue\n+ntp server 192.0.2.99")


def test_running_config_as_merge_candidate():
    """The lines around a complete configuration (``enable`` / ``config
    terminal`` / ``end``) are not sent; ``enable`` of a context is."""
    config = parsers.clean_config(RUNNING_CONFIG)
    lines = parsers.config_lines("enable\n" + config)
    assert lines[0] not in ("enable", "config terminal") and lines[-1] != "end"
    assert "enable" in lines and "config terminal" not in lines
    assert parsers.merge_diff(RUNNING_CONFIG, config) == ""


def test_merge_read_timeout_and_lost_connection():
    """A line the switch does not finish in time fails the merge; a lost
    connection is reported as such."""
    fake = FakeCli()
    driver = _driver(fake)
    driver.load_merge_candidate(config="vlan create 89 type port-mstprstp 0")
    fake.send_config_set = lambda lines, **kw: (_ for _ in ()).throw(ReadTimeout("no prompt"))
    with pytest.raises(MergeConfigException, match="no prompt"):
        driver.commit_config()
    fake.send_config_set = lambda lines, **kw: (_ for _ in ()).throw(EOFError("closed"))
    with pytest.raises(ConnectionClosedException):
        driver.commit_config()


def test_merge_sends_only_the_lines_that_change_something():
    """Fabric Engine rejects some lines that are already configured (9.4:
    ``ip vrf test vrfid 1`` -> ``Error: VRF ID already exists``), so a merge
    sends what compare_config() shows."""
    candidate = (
        "ip vrf test vrfid 1\nmgmt oob\nenable\nexit\n"
        'vlan create 89 name "x" type port-mstprstp 0\n'
        "mgmt oob\nno enable\nexit\nno ntp server 192.0.2.10\nrouter vrf blue\nip bgp\nexit\n"
    )
    assert parsers.merge_commands(RUNNING_CONFIG, candidate) == [
        'vlan create 89 name "x" type port-mstprstp 0',
        "mgmt oob",
        "no enable",
        "exit",
        "no ntp server 192.0.2.10",
        "router vrf blue",
        "ip bgp",
        "exit",
    ]
    # lines earlier in the candidate count: removed and added again
    assert parsers.merge_commands(RUNNING_CONFIG, "mgmt oob\nno enable\nenable\nexit") == [
        "mgmt oob",
        "no enable",
        "enable",
        "exit",
    ]
    assert parsers.merge_diff(RUNNING_CONFIG, "vlan create 89 type port-mstprstp 0\n" * 2) == (
        "+vlan create 89 type port-mstprstp 0"
    )
    fake = FakeCli()
    driver = _driver(fake)
    driver.load_merge_candidate(
        config='vlan create 10 name "users" type port-mstprstp 0\nprompt "fe2"\nsys mtu 9000'
    )
    driver.commit_config()
    assert fake.config_lines == ["sys mtu 9000"]
    # nothing to change: nothing is sent, the commit still saves
    fake.config_lines.clear()
    driver.load_merge_candidate(config='prompt "fe2"')
    driver.commit_config()
    assert fake.config_lines == []
    assert fake.commands[-1] == "y" or fake.commands[-1].startswith("save config file")
