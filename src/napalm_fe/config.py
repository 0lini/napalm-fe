"""Configuration management of the Fabric Engine drivers (``fe`` and ``fe_ssh``).

Both drivers change the configuration over SSH (Netmiko, ``extreme_vsp``):
the candidate is uploaded with SCP, configuration lines are sent in
configuration mode. ``fe`` opens the SSH session when it first needs it.

Fabric Engine cannot replace the running configuration. A replace makes
the uploaded candidate the boot configuration and reboots the switch:

* ``boot config choice primary config-file`` = the candidate,
  ``backup-config-file`` = the configuration before the commit. The switch
  checks the whole file before it applies it and boots the backup file if
  the candidate has an error or is missing (Fabric Engine 9.4); nothing of
  a rejected candidate is applied.
* the switch logs which file it booted (``Booted with PRIMARY [BACKUP] boot
  config source - <file>``); the driver waits for the switch, reads that,
  sets the boot config choice back to what it was and saves the new running
  configuration to the primary config file.

``revert_in`` (commit confirm) schedules a reset (``reset -in``) into the
configuration saved before the commit; ``confirm_commit()`` cancels it.
Rebooting needs ``optional_args`` ``allow_reboot=True``.
"""

import logging
import os
import re
import tempfile
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from napalm.base.exceptions import (
    CommandErrorException,
    CommitConfirmException,
    ConnectionClosedException,
    MergeConfigException,
    ReplaceConfigException,
)
from netmiko.exceptions import ConfigInvalidException, ReadTimeout

from napalm_fe import cli_parsers as parsers
from napalm_fe.file_transfer import ExtremeVspFileTransfer

logger = logging.getLogger(__name__)

# Extreme renamed VOSS (VSP Operating System Software) to Fabric Engine;
# Netmiko still calls it "extreme_vsp".
NETMIKO_DEVICE_TYPE = "extreme_vsp"

# Output that shows that the CLI rejected a command. Fabric Engine 9.4 also
# reports errors as e.g. "Error: The VRF Name entered does not correspond to
# any VRF" (no "%"), sometimes after a BEL. Also passed to Netmiko's
# send_config_set(error_pattern=...), which applies it with re.M as well.
# The match runs to the end of the line, so that an exception carries the
# switch's message ("Error: The specified Vlan name has been used.").
CLI_ERROR_RE = re.compile(
    r"(?:% (?:Invalid input|Incomplete command|Ambiguous command|Unrecognized command"
    r"|Cannot |Error)|^[ \t\x07]*Error[ \t]*:).*$",
    re.M,
)

# Lines that ask for a password interactively; a merge never sends them.
PASSWORD_LINE_RE = re.compile(r"^\s*(?:username\b|cli\s+password\b|password\s+create-user\b)", re.I)

# Log event codes (show logging file event-code <code>), Fabric Engine 9.4
EVENT_SYSTEM_BOOT = "0x00034594"  # System boot
EVENT_RESET_SCHEDULED = "0x0003068e"  # Scheduled reset enabled! Unit will reset in ...
EVENT_RESET_CANCELED = "0x0003068f"  # Scheduled reset canceled!
EVENT_BOOTED_PRIMARY = "0x00004596"  # Booted with PRIMARY boot config source - <file>
EVENT_BOOTED_BACKUP = "0x00004640"  # Booted with PRIMARY BACKUP boot config source - <file>

# Seconds the switch may take to log a scheduled / cancelled reset
LOG_DELAY = 30
# Maximum of "reset -in": 9 days, 23 hours, 59 minutes
REVERT_MAX_MINUTES = 9 * 1440 + 23 * 60 + 59


class ConfigManagement:
    """Merge, replace, rollback and commit confirm over SSH (mixin of the drivers).

    The driver provides ``_ssh()`` (the connected Netmiko session),
    ``_ssh_open()`` and ``_ssh_close()``; ``_after_reboot()`` may reconnect
    other transports.
    """

    hostname: str
    timeout: int
    optional_args: Dict[str, Any]

    def _init_config(self) -> None:
        """Read the configuration management options (called by ``__init__``)."""
        args = self.optional_args
        self.allow_reboot = bool(args.get("allow_reboot", False))
        self.save_on_commit = bool(args.get("save_config", True))
        self.dest_file_system = str(args.get("dest_file_system", "/intflash")).rstrip("/")
        self.candidate_cfg = self._full_path(args.get("candidate_cfg", "napalm_candidate.cfg"))
        self.rollback_cfg = self._full_path(args.get("rollback_cfg", "napalm_rollback.cfg"))
        self.reboot_timeout = int(args.get("reboot_timeout", 1200))
        self.candidate_config: Optional[str] = None
        self.config_replace = False
        self.candidate_uploaded = False
        self.pending_revert = False

    # ------------------------------------------------------------------
    # Hooks of the drivers
    # ------------------------------------------------------------------

    def _ssh(self) -> Any:
        """The connected Netmiko session."""
        raise NotImplementedError

    def _ssh_open(self) -> None:
        raise NotImplementedError

    def _ssh_close(self) -> None:
        raise NotImplementedError

    def _after_reboot(self) -> None:
        """Reconnect other transports once the switch is back (SSH is)."""

    # ------------------------------------------------------------------
    # CLI primitives
    # ------------------------------------------------------------------

    def _send_command(self, command: str, read_timeout: Optional[int] = None, **kwargs: Any) -> str:
        """Send a command and return its output (without the "Please widen
        the terminal" hint). Large tables can take longer than Netmiko's 10 s
        default: the driver ``timeout`` applies."""
        logger.debug("%s: sending %r", self.hostname, command)
        try:
            output = str(
                self._ssh().send_command(
                    command, read_timeout=read_timeout or self.timeout, **kwargs
                )
            )
        except (OSError, EOFError) as exc:
            raise ConnectionClosedException(str(exc)) from exc
        return re.sub(r"^Please widen the terminal.*$", "", output, flags=re.M).strip()

    def _show(self, command: str) -> str:
        """Send a ``show`` command; a CLI error is raised."""
        output = self._send_command(command)
        error = CLI_ERROR_RE.search(output)
        if error:
            # the switch's message, without the banner before it
            raise CommandErrorException(f"{command!r} failed: {error.group().strip()}")
        return output

    def _confirm(self, command: str) -> str:
        """Run a command that may ask ``(y/n)`` and answer ``y``.

        e.g. ``save config file`` / ``delete`` / ``reset -in``.
        """
        prompt = re.escape(self._ssh().find_prompt())
        output = self._send_command(command, expect_string=rf"\(y/n\)|{prompt}")
        if re.search(r"\(y/n\)", output):
            output += "\n" + self._send_command("y", expect_string=prompt, cmd_verify=False)
        return output

    def _send_config(self, lines: List[str]) -> str:
        """Send lines in configuration mode; stop at the first rejected line.

        Raises ``ConfigInvalidException`` for a rejected line and
        ``ReadTimeout`` for one the switch does not finish in time; the
        session is taken out of configuration mode before either is raised.
        """
        device = self._ssh()
        try:
            return str(
                device.send_config_set(
                    lines,
                    cmd_verify=False,
                    error_pattern=CLI_ERROR_RE.pattern,
                    read_timeout=self.timeout,
                )
            )
        except (ConfigInvalidException, ReadTimeout):
            try:
                device.exit_config_mode()
            except Exception:  # pragma: no cover - best effort
                pass
            raise
        except (OSError, EOFError) as exc:
            raise ConnectionClosedException(str(exc)) from exc

    def _save_config_file(self, path: str, exc_class: type) -> None:
        """Save the running configuration to ``path`` (``save config file``).

        If the file exists the switch asks ``File [...] already existing,
        overwrite (y/n) ?``. Success: ``Save config to file <path> successful.``
        """
        output = self._confirm(f"save config file {path}")
        if CLI_ERROR_RE.search(output) or not re.search(
            r"Save config to file \S+ successful", output, re.I
        ):
            raise exc_class(f"Could not save the configuration to {path}:\n{output.strip()}")

    def _boot_config_choice(self) -> Tuple[str, str]:
        """The primary ``config-file`` and ``backup-config-file``."""
        choice = parsers.parse_boot_config_choice(self._show("show boot config choice"))
        primary = choice.get("config-file", f"{self.dest_file_system}/config.cfg")
        return primary, choice.get("backup-config-file", primary)

    def _set_boot_config_choice(self, primary: str, backup: str, exc_class: type) -> None:
        try:
            self._send_config(
                [
                    f"boot config choice primary config-file {primary}",
                    f"boot config choice primary backup-config-file {backup}",
                ]
            )
        except ConfigInvalidException as exc:
            raise exc_class(f"Could not set the boot config choice: {exc}") from exc

    def _delete_file(self, path: str) -> None:
        """Delete a file on the switch; a failure is logged, not raised."""
        try:
            output = self._confirm(f"delete {path}")
        except Exception as exc:  # noqa: BLE001 - cleanup must not fail
            logger.warning("%s: could not delete %s: %s", self.hostname, path, exc)
            return
        if CLI_ERROR_RE.search(output) or re.search(r"can't|cannot|fail", output, re.I):
            logger.warning("%s: could not delete %s: %s", self.hostname, path, output.strip())

    def _full_path(self, filename: str) -> str:
        return filename if filename.startswith("/") else f"{self.dest_file_system}/{filename}"

    def _upload(self, content: str, path: str) -> None:
        """Copy ``content`` to ``path`` on the switch (SCP, checked by size and MD5)."""
        directory, name = path.rsplit("/", 1)
        handle, tmp_file = tempfile.mkstemp(prefix="napalm_fe_", suffix=".cfg")
        try:
            with os.fdopen(handle, "w") as tmp:
                tmp.write(content)
            with ExtremeVspFileTransfer(
                ssh_conn=self._ssh(), source_file=tmp_file, dest_file=name, file_system=directory
            ) as transfer:
                if not transfer.verify_space_available():
                    raise CommandErrorException("Insufficient space on the switch")
                transfer.transfer_file()
                if not transfer.verify_file():
                    raise CommandErrorException(f"File transfer to {path} failed")
        except CommandErrorException:
            raise
        except Exception as exc:
            raise CommandErrorException(f"File transfer to {path} failed: {exc}") from exc
        finally:
            os.remove(tmp_file)

    # ------------------------------------------------------------------
    # Log
    # ------------------------------------------------------------------

    def _log(self, code: str) -> List[Tuple[datetime, str]]:
        """Entries of ``show logging file event-code <code>``: (time, message)."""
        return parsers.parse_log(self._send_command(f"show logging file event-code {code}"))

    def _latest(self, code: str) -> Optional[datetime]:
        return max((t for t, _ in self._log(code)), default=None)

    def has_pending_commit(self) -> bool:
        """Whether a revert reset is scheduled on the switch.

        No command shows a scheduled reset, but the switch logs scheduling,
        cancelling and booting: pending if the newest "Scheduled reset
        enabled" entry is newer than the newest "canceled" and "System boot"
        entries (an expired timer reboots the switch). A commit with
        ``revert_in`` by another session is found too.
        """
        scheduled = self._latest(EVENT_RESET_SCHEDULED)
        if scheduled is None:
            return False
        others = (self._latest(EVENT_RESET_CANCELED), self._latest(EVENT_SYSTEM_BOOT))
        return all(scheduled > other for other in others if other)

    def _wait_for_log(self, pending: bool) -> None:
        """Wait until ``has_pending_commit()`` shows the reset just (un)scheduled
        (the switch logs it a few seconds after the command)."""
        deadline = time.monotonic() + LOG_DELAY
        while self.has_pending_commit() != pending:
            if time.monotonic() > deadline:
                logger.warning("%s: the switch log does not show the change yet", self.hostname)
                return
            time.sleep(1)

    def _booted_from(self) -> str:
        """The file the switch booted from (log), ``""`` without one (factory
        default: neither file could be loaded)."""
        boot = self._latest(EVENT_SYSTEM_BOOT)
        entries = [
            (t, message)
            for code in (EVENT_BOOTED_PRIMARY, EVENT_BOOTED_BACKUP)
            for t, message in self._log(code)
            if boot is None or t >= boot
        ]
        if not entries:
            return ""
        match = re.search(r"boot config source - (\S+)", max(entries)[1])
        return match.group(1) if match else ""

    # ------------------------------------------------------------------
    # Reboot
    # ------------------------------------------------------------------

    def _check_reboot_allowed(self, what: str, exc_class: type) -> None:
        if not self.allow_reboot:
            raise exc_class(
                f"{what} reboots the switch (Fabric Engine has no configuration "
                "replace); set optional_args allow_reboot=True to allow it"
            )

    def _reboot_and_wait(self, exc_class: type) -> None:
        """Reboot (``reset -y``) and wait until the switch is back (SSH, uptime)."""
        logger.warning("%s: rebooting the switch", self.hostname)
        started = time.monotonic()
        try:
            self._send_command("reset -y", read_timeout=10)
        except Exception:  # noqa: BLE001 - the session ends when the switch reboots
            pass
        self._ssh_close()
        deadline = started + self.reboot_timeout
        while time.monotonic() < deadline:
            time.sleep(10)
            try:
                self._ssh_open()
                info = parsers.parse_sys_info(self._send_command("show sys-info"))
            except Exception:  # noqa: BLE001 - not reachable yet
                self._ssh_close()
                continue
            uptime = parsers.parse_uptime(info.get("SysUpTime", ""))
            if 0 <= uptime <= time.monotonic() - started:
                self._after_reboot()
                return
            self._ssh_close()  # still the old session: not rebooted yet
        raise exc_class(f"The switch did not come back within {self.reboot_timeout} s")

    # ------------------------------------------------------------------
    # NAPALM configuration methods
    # ------------------------------------------------------------------

    @staticmethod
    def _read_candidate(filename: Optional[str], config: Optional[str]) -> str:
        if filename and config:
            raise ValueError("Pass either 'filename' or 'config', not both")
        if filename:
            with open(filename) as handle:
                return handle.read()
        if config is None:
            raise ValueError("Either 'filename' or 'config' must be provided")
        return config

    def load_merge_candidate(
        self, filename: Optional[str] = None, config: Optional[str] = None
    ) -> None:
        """Load configuration lines to be merged on commit (kept in memory).

        Lines that ask for a password (``username ...``, ``cli password ...``)
        are refused: the CLI asks for them interactively.
        """
        try:
            lines = parsers.config_lines(self._read_candidate(filename, config))
        except (OSError, ValueError) as exc:
            raise MergeConfigException(str(exc)) from exc
        refused = [line for line in lines if PASSWORD_LINE_RE.match(line)]
        if refused:
            raise MergeConfigException(
                f"Lines that ask for a password are not supported: {refused}"
            )
        self.discard_config()
        self.candidate_config = "\n".join(lines)

    def load_replace_candidate(
        self, filename: Optional[str] = None, config: Optional[str] = None
    ) -> None:
        """Upload a full configuration to ``candidate_cfg`` on the switch (SCP).

        The file gets ``config terminal`` / ``end`` if it has none (as a saved
        configuration file has). ``commit_config`` boots it.
        """
        try:
            content = self._read_candidate(filename, config).strip()
        except (OSError, ValueError) as exc:
            raise ReplaceConfigException(str(exc)) from exc
        if not re.search(r"^\s*conf(?:ig(?:ure)?)?\s+t(?:erminal)?\s*$", content, re.I | re.M):
            content = "config terminal\n" + content
        if not re.search(r"^\s*end\s*$", content, re.M):
            content += "\nend"
        self.discard_config()
        if self.candidate_cfg in self._boot_config_choice():
            raise ReplaceConfigException(
                f"{self.candidate_cfg} is in the boot config choice; use another candidate_cfg"
            )
        try:
            self._upload(content + "\n", self.candidate_cfg)
        except CommandErrorException as exc:
            raise ReplaceConfigException(str(exc)) from exc
        self.candidate_config = content
        self.config_replace = True
        self.candidate_uploaded = True

    def compare_config(self) -> str:
        """The difference between the running configuration and the candidate.

        Merge: only lines that would change something (``+line`` added,
        ``-line`` removed by ``no ...``; context lines without a prefix).
        Replace: ``-line`` / ``+line`` for every line that differs.
        """
        if not self.candidate_config:
            return ""
        running = parsers.clean_config(self._show("show running-config"))
        if self.config_replace:
            return parsers.replace_diff(running, self.candidate_config)
        return parsers.merge_diff(running, self.candidate_config)

    def discard_config(self) -> None:
        """Discard the candidate (an uploaded replace candidate is deleted)."""
        if self.candidate_uploaded:
            self._delete_file(self.candidate_cfg)
        self.candidate_config = None
        self.config_replace = False
        self.candidate_uploaded = False

    @staticmethod
    def _revert_time(revert_in: int) -> str:
        """Seconds -> ``reset -in`` time (``mm``, ``hh:mm`` or ``d:hh:mm``)."""
        minutes = int(revert_in) // 60
        if not 1 <= minutes <= REVERT_MAX_MINUTES:
            raise CommitConfirmException(
                "revert_in is rounded down to whole minutes and must be between "
                f"60 and {REVERT_MAX_MINUTES * 60} seconds"
            )
        days, rest = divmod(minutes, 1440)
        hours, mins = divmod(rest, 60)
        if days:
            return f"{days}:{hours:02d}:{mins:02d}"
        if hours:
            return f"{hours:02d}:{mins:02d}"
        return str(mins)

    def commit_config(self, message: str = "", revert_in: Optional[int] = None) -> None:
        """Apply the candidate. The running configuration is first saved to
        ``rollback_cfg`` (for ``rollback()``).

        * merge: the lines that change something (``compare_config()``) are
          sent in configuration mode; the first rejected line stops the merge
          (``MergeConfigException``; the lines before it stay applied,
          unsaved). Saved to the primary config file unless ``save_config``
          is ``False``.
        * replace (``allow_reboot``): the candidate becomes the primary boot
          configuration, the configuration before the commit the backup; the
          switch reboots, the driver waits for it (``reboot_timeout``). If
          the switch rejected the candidate it runs the configuration from
          before the commit and ``ReplaceConfigException`` is raised.
          Otherwise the running configuration is saved to the primary config
          file. The boot config choice is restored either way.
        * ``revert_in`` (seconds, whole minutes; ``allow_reboot``): the
          configuration before the commit is saved to the primary config file
          and a reset is scheduled (after the reboot of a replace); unless
          ``confirm_commit()`` is called in time the switch reboots into it.
        """
        if message:
            raise NotImplementedError("Commit message not implemented for this platform")
        exc_class = ReplaceConfigException if self.config_replace else MergeConfigException
        if not self.candidate_config:
            raise exc_class("No candidate configuration loaded")
        revert_time = None
        if revert_in is not None:
            self._check_reboot_allowed("revert_in", CommitConfirmException)
            revert_time = self._revert_time(revert_in)
            if self.pending_revert or self.has_pending_commit():
                raise CommitConfirmException(
                    "A commit is waiting for confirm_commit() or rollback()"
                )
        if self.config_replace:
            self._check_reboot_allowed("A replace commit", ReplaceConfigException)
        primary, backup = self._boot_config_choice()
        self._save_config_file(self.rollback_cfg, exc_class)
        if revert_time:
            # the revert target: the configuration before the commit
            self._save_config_file(primary, CommitConfirmException)

        if self.config_replace:
            self._boot_candidate(
                self.candidate_cfg, primary, backup, primary if revert_time else self.rollback_cfg
            )
            if revert_time:
                self._schedule_reset(revert_time)
            else:
                self._save_config_file(primary, ReplaceConfigException)
            self._delete_file(self.candidate_cfg)
            self.candidate_uploaded = False
        else:
            if revert_time:
                self._schedule_reset(revert_time)
            self._merge()
            if self.save_on_commit and not revert_time:
                self._save_config_file(primary, MergeConfigException)
        self.candidate_config = None
        self.config_replace = False

    def _merge(self) -> None:
        # only the lines compare_config() shows: the switch rejects some
        # lines that are already configured
        running = parsers.clean_config(self._show("show running-config"))
        lines = parsers.merge_commands(running, self.candidate_config or "")
        logger.info("%s: merging %d line(s)", self.hostname, len(lines))
        if not lines:
            return
        try:
            output = self._send_config(lines)
        except (ConfigInvalidException, ReadTimeout) as exc:
            raise self._merge_failed(str(exc)) from exc
        if CLI_ERROR_RE.search(output):
            raise self._merge_failed(output)
        try:
            # a new prompt ("prompt <name>") changes the session's prompt
            self._ssh().set_base_prompt()
        except AttributeError:  # pragma: no cover - not a Netmiko session
            pass

    def _merge_failed(self, output: str) -> MergeConfigException:
        return MergeConfigException(
            "Configuration merge failed; the lines before the rejected one are "
            "applied (not saved). The configuration before the commit is in "
            f"{self.rollback_cfg}; rollback() (allow_reboot=True) restores it:\n"
            f"{output.strip()}"
        )

    def _boot_candidate(self, candidate: str, primary: str, backup: str, fallback: str) -> None:
        """Boot ``candidate`` (backup ``fallback``), then restore the boot config
        choice. Raises ``ReplaceConfigException`` if the switch did not boot it."""
        self._set_boot_config_choice(candidate, fallback, ReplaceConfigException)
        try:
            self._reboot_and_wait(ReplaceConfigException)
        finally:
            try:
                self._set_boot_config_choice(primary, backup, ReplaceConfigException)
            except Exception as exc:  # noqa: BLE001 - reported below
                logger.error("%s: could not restore the boot config choice: %s", self.hostname, exc)
        booted = self._booted_from()
        if booted != candidate:
            raise ReplaceConfigException(
                f"The switch did not boot {candidate} (booted from: {booted or 'nothing'}); "
                f"it runs the configuration from before the commit ({fallback})"
                if booted == fallback
                else f"The switch did not boot {candidate} (booted from: {booted or 'nothing'})"
            )

    def _schedule_reset(self, revert_time: str) -> None:
        """Schedule the revert reset (``reset -in``; asks ``(y/n)``)."""
        output = self._confirm(f"reset -in {revert_time}")
        if CLI_ERROR_RE.search(output) or re.search(r"aborted", output, re.I):
            raise CommitConfirmException(f"Could not schedule the revert reset:\n{output}")
        self.pending_revert = True
        logger.info("%s: revert reset scheduled in %s", self.hostname, revert_time)
        self._wait_for_log(pending=True)

    def confirm_commit(self) -> None:
        """Cancel the revert reset and save the configuration (primary config file)."""
        if not (self.pending_revert or self.has_pending_commit()):
            raise CommitConfirmException("No pending configuration")
        output = self._send_command("reset -cancel")
        self.pending_revert = False
        if not re.search(r"successfully cancel", output, re.I):
            raise CommitConfirmException(
                "Could not cancel the revert reset - the switch may already have "
                f"reverted the configuration:\n{output.strip()}"
            )
        self._wait_for_log(pending=False)
        self._save_config_file(self._boot_config_choice()[0], CommitConfirmException)

    def rollback(self) -> None:
        """Restore the configuration from before the last commit (``allow_reboot``).

        With a pending ``revert_in`` the revert happens now (reboot into the
        configuration saved before the commit). Otherwise ``rollback_cfg`` is
        booted like a replace candidate and then saved to the primary config
        file.
        """
        self._check_reboot_allowed("rollback()", CommandErrorException)
        if self.pending_revert or self.has_pending_commit():
            self.pending_revert = False
            self._reboot_and_wait(CommandErrorException)
            return
        primary, backup = self._boot_config_choice()
        self._boot_candidate(self.rollback_cfg, primary, backup, primary)
        self._save_config_file(primary, CommandErrorException)
