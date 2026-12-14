"""Getters that read CLI text (mixin of the Fabric Engine driver).

Fabric Engine's OpenAPI has no endpoint for interface counters, BGP, the NTP
state or the configuration as text, so the driver gets them from ``show``
commands through the API's CLI operation (``POST /v0/operation/system/cli``),
which returns the CLI's text without the ``Command Execution Time`` banner.
The driver provides the two primitives:

* ``_cli(command)`` - the output, a CLI error included
* ``_cli_show(command)`` - the output; a CLI error is raised
"""

import re
from typing import Any

from napalm.base import models
from napalm.base.helpers import sanitize_configs

from napalm_fe import cli_parsers as parsers

# Output that shows that the CLI rejected a command. Fabric Engine 9.4 also
# reports errors as e.g. "Error: The VRF Name entered does not correspond to
# any VRF" (no "%"), sometimes after a BEL. The match runs to the end of the
# line, so that an exception carries the switch's message.
CLI_ERROR_RE = re.compile(
    r"(?:% (?:Invalid input|Incomplete command|Ambiguous command|Unrecognized command"
    r"|Cannot |Error)|^[ \t\x07]*Error[ \t]*:).*$",
    re.M,
)

# Commands that ask for a password. The API's CLI operation cannot answer that
# prompt: on Fabric Engine 9.4 the switch's main process crashed and the
# switch rebooted. "no username <name>" only asks (y/n) and is fine. The CLI
# accepts abbreviated words ("usern add ...", "cli pass ..."), so every
# abbreviation counts, also an ambiguous one the switch would reject.
PASSWORD_PROMPT_WORDS = (("username",), ("cli", "password"), ("password", "create-user"))


def asks_for_password(command: str) -> bool:
    """Whether ``command`` (also one of several lines) asks for a password."""
    for line in command.splitlines():
        words = line.lower().split()
        for prompt in PASSWORD_PROMPT_WORDS:
            if len(words) >= len(prompt) and all(
                full.startswith(word) for word, full in zip(words, prompt, strict=False)
            ):
                return True
    return False


# Filters for get_config(sanitized=True). They only match within a line
# ([ \t] instead of \s) so that they never swallow the following line.
SANITIZE_FILTERS = {
    r'^([ \t]*snmp-server community[ \t]+)"?[^"\s]+"?': r"\1<removed>",
    r'^([ \t]*ntp authentication-key[ \t]+\d+[ \t]+\S+[ \t]+)"?[^"\s]+"?': r"\1<removed>",
    # not "lacp key <id>" / "lacp enable key <id>": the key of an LACP aggregation
    r'^((?![ \t]*lacp\b).*?(?<![-\w])key[ \t]+)"?[^"\s]+"?': r"\1<removed>",
    r'(\bsecret[ \t]+)"?[^"\s]+"?': r"\1<removed>",
    # "password hash sha2" is a setting, not a secret
    r'(\bpassword[ \t]+)(?!hash\b)"?[^"\s]+"?': r"\1<removed>",
    # SNMPv3 user auth / privacy passwords
    r"^([ \t]*snmp-server user\b.*?\b(?:md5|sha|sha2|sha256|sha384|sha512)[ \t]+)\S+": (
        r"\1<removed>"
    ),
    r"^([ \t]*snmp-server user\b.*?\b(?:aes|aes192|aes256|des|3des)[ \t]+)\S+": r"\1<removed>",
}


class CliGetters:
    """``cli()``, counters, BGP, NTP statistics and ``get_config``."""

    optional_args: dict[str, Any]
    startup_config_file: str | None

    def _init_cli_getters(self) -> None:
        """Read the options of these getters (called by ``__init__``)."""
        self.startup_config_file = self.optional_args.get("startup_config_file")

    def _cli(self, command: str) -> str:
        raise NotImplementedError

    def _cli_show(self, command: str) -> str:
        raise NotImplementedError

    def _cli_environment(self) -> dict[str, Any]:
        """Temperatures, CPU and memory (and the CLI's view of fans and power
        supplies): ``show sys-info``, ``show khi performance cpu`` / ``memory``."""
        output = self._cli_show("show sys-info")
        return {
            "fans": parsers.parse_sys_info_fans(output),
            "temperature": parsers.parse_sys_info_temperature(output),
            "power": parsers.parse_sys_info_power(output),
            "cpu": parsers.parse_khi_cpu(self._cli_show("show khi performance cpu")),
            "memory": parsers.parse_khi_memory(self._cli_show("show khi performance memory")),
        }

    def cli(self, commands: list[str], encoding: str = "text") -> dict[str, str | dict[str, Any]]:
        """Run commands and return their output by command.

        CLI errors are returned as output (not raised), so that the caller
        sees the switch's own message.
        """
        if encoding != "text":
            raise NotImplementedError(f"{encoding} is not a supported encoding")
        if not isinstance(commands, list):
            raise TypeError("Please enter a valid list of commands!")
        return {command: self._cli(command) for command in commands}

    def get_interfaces_counters(self) -> dict[str, models.InterfaceCounterDict]:
        """Return the port counters.

        ``statistics`` has the octets, ``statistics verbose`` the unicast /
        multicast / broadcast packets, ``error`` the discards and receive
        errors; no transmit errors / discards (-1).
        """
        output = "\n".join(
            self._cli_show(f"show interfaces gigabitEthernet {table}")
            for table in ("statistics", "statistics verbose", "error")
        )
        return parsers.parse_interface_counters(output)

    def get_ntp_stats(self) -> list[models.NTPStats]:
        """Return the state of the NTP servers (``show ntp statistics``)."""
        return parsers.parse_ntp_statistics(self._cli_show("show ntp statistics"))

    def _bgp_neighbors(self) -> tuple[dict[str, str], list[dict[str, Any]]]:
        """BGP summary, neighbors and route counts of the GlobalRouter."""
        summary = parsers.parse_bgp_summary(self._cli_show("show ip bgp summary"))
        if not summary["local_as"]:
            return summary, []
        neighbors = parsers.parse_bgp_neighbors(self._cli_show("show ip bgp neighbors"))
        for neighbor in neighbors:
            neighbor["accepted"] = neighbor["advertised"] = -1
            if neighbor.get("state") == "Established":
                address = neighbor["address"]
                neighbor["accepted"] = parsers.parse_bgp_route_count(
                    self._cli_show(f"show ip bgp neighbors {address} routes")
                )
                neighbor["advertised"] = parsers.parse_bgp_route_count(
                    self._cli_show(f"show ip bgp neighbors {address} advertised-routes")
                )
        return summary, neighbors

    def get_bgp_neighbors(self) -> dict[str, models.BGPStateNeighborsPerVRFDict]:
        """Return the BGP neighbors of the GlobalRouter (``global``).

        Fabric Engine has no neighbor description. ``received_prefixes`` is
        not reported (-1); ``accepted_prefixes`` and ``sent_prefixes`` come
        from ``show ip bgp neighbors <ip> routes|advertised-routes``.
        """
        summary, neighbors = self._bgp_neighbors()
        if not summary["local_as"]:
            return {}
        peers = {
            n["address"]: {
                "local_as": int(summary["local_as"]),
                "remote_as": n["remote_as"],
                "remote_id": n.get("remote_id", ""),
                "is_up": n.get("state") == "Established",
                "is_enabled": n["settings"].get("admin-state") == "BGP ON",
                "description": "",
                "uptime": n.get("uptime", -1) if n.get("state") == "Established" else -1,
                "address_family": {
                    "ipv4": {
                        "received_prefixes": -1,
                        "accepted_prefixes": n["accepted"],
                        "sent_prefixes": n["advertised"],
                    }
                },
            }
            for n in neighbors
        }
        return {"global": {"router_id": summary["router_id"], "peers": peers}}

    def get_bgp_neighbors_detail(
        self, neighbor_address: str = ""
    ) -> dict[str, dict[int, list[models.PeerDetailsDict]]]:
        """Return details of the GlobalRouter's BGP neighbors (``global``).

        Values ``show ip bgp neighbors`` does not show (ports, message
        counters, flaps, ...) are -1 / ``""``.
        """
        summary, neighbors = self._bgp_neighbors()
        if not summary["local_as"]:
            return {}
        result: dict[int, list[Any]] = {}
        for n in neighbors:
            if neighbor_address and n["address"] != neighbor_address:
                continue
            settings = n["settings"]
            result.setdefault(n["remote_as"], []).append(
                {
                    "up": n.get("state") == "Established",
                    "local_as": int(summary["local_as"]),
                    "remote_as": n["remote_as"],
                    "router_id": summary["router_id"],
                    "local_address": "",
                    "routing_table": "global",
                    "local_address_configured": False,
                    "local_port": -1,
                    "remote_address": n["address"],
                    "remote_port": -1,
                    "multihop": settings.get("ebgp-multihop") == "enable",
                    "multipath": False,
                    "remove_private_as": settings.get("remove-private-as") == "enable",
                    "import_policy": settings.get("Route Policy In", ""),
                    "export_policy": settings.get("Route Policy Out", ""),
                    "input_messages": -1,
                    "output_messages": -1,
                    "input_updates": -1,
                    "output_updates": -1,
                    "messages_queued_out": -1,
                    "connection_state": n.get("state", ""),
                    "previous_connection_state": "",
                    "last_event": "",
                    "suppress_4byte_as": False,
                    "local_as_prepend": False,
                    "holdtime": parsers.to_int(settings.get("hold-time", "")),
                    "configured_holdtime": parsers.to_int(settings.get("hold-time-configured", "")),
                    "keepalive": parsers.to_int(settings.get("keepalive-time", "")),
                    "configured_keepalive": parsers.to_int(
                        settings.get("keepalive-time-configured", "")
                    ),
                    "active_prefix_count": -1,
                    "received_prefix_count": -1,
                    "accepted_prefix_count": n["accepted"],
                    "suppressed_prefix_count": -1,
                    "advertised_prefix_count": n["advertised"],
                    "flap_count": -1,
                }
            )
        return {"global": result}

    def get_bgp_config(self, group: str = "", neighbor: str = "") -> models.BGPConfigGroupDict:
        """Return the BGP configuration of the GlobalRouter.

        Neighbors without a peer group are in the group ``_``; only the
        remote AS is read from the configuration, the other attributes have
        their NAPALM defaults.
        """
        config = parsers.parse_bgp_config(self._cli_show("show running-config"))
        if config["local_as"] < 0:
            return {}
        neighbors = {
            address: {
                "description": "",
                "import_policy": "",
                "export_policy": "",
                "local_address": "",
                "authentication_key": "",
                "nhs": False,
                "route_reflector_client": False,
                "local_as": config["local_as"],
                "remote_as": data["remote_as"],
                "prefix_limit": {},
            }
            for address, data in config["neighbors"].items()
            if not neighbor or address == neighbor
        }
        groups = {
            "_": {
                "type": "",
                "description": "",
                "apply_groups": [],
                "multihop_ttl": -1,
                "multipath": False,
                "local_address": "",
                "local_as": config["local_as"],
                "remote_as": -1,
                "import_policy": "",
                "export_policy": "",
                "remove_private_as": False,
                "prefix_limit": {},
                "neighbors": neighbors,
            }
        }
        if group:
            return {group: groups[group]} if group in groups else {}
        return groups

    def get_config(
        self,
        retrieve: str = "all",
        full: bool = False,
        sanitized: bool = False,
        format: str = "text",
    ) -> models.ConfigDict:
        """Return the running and / or startup configuration.

        ``full`` adds the defaults (``show running-config verbose``); there is
        no candidate configuration (``""``). The banner and timestamps are
        removed, so the text is stable.
        """
        if format != "text":
            raise NotImplementedError("Only 'text' format is supported")
        config: models.ConfigDict = {"running": "", "startup": "", "candidate": ""}
        if retrieve in ("all", "running"):
            command = "show running-config verbose" if full else "show running-config"
            config["running"] = parsers.clean_config(self._cli_show(command))
        if retrieve in ("all", "startup"):
            config["startup"] = parsers.clean_config(self._startup_config())
        if sanitized:
            return sanitize_configs(config, SANITIZE_FILTERS)
        return config

    def _startup_config(self) -> str:
        """The configuration the switch boots with: ``startup_config_file``,
        or the primary ``config-file`` of ``show boot config choice`` and, if
        that cannot be read, its ``backup-config-file`` (the order the switch
        tries them at boot). ``""`` if none can be read (e.g. a new switch).
        """
        if self.startup_config_file:
            files = [self.startup_config_file]
        else:
            choice = parsers.parse_boot_config_choice(self._cli_show("show boot config choice"))
            files = list(dict.fromkeys(f for f in choice.values() if f))
        for name in files:
            output = self._cli(f"more {name}")
            # 9.4: Can't open "/intflash/config.cfg" 0x2 to read
            if not re.search(r"^\s*Can't open ", output, re.M):
                return output
        return ""
