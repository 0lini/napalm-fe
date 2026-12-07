"""Parsers for Extreme Networks Fabric Engine CLI output.

Pure functions: they take the text of a ``show`` command (from the API's CLI
operation, or from an SSH session with its ``Command Execution Time``
banner) and return plain data. Formats are from real output of Fabric Engine
9.3 / 9.4. Interface names are those of the API getters: ports ``1/1``,
MLTs ``MLT-1``, ``Vlan10``, loopbacks ``Clip1``, ``mgmt-oob``.
"""

import difflib
import re
from datetime import datetime
from typing import Dict, Iterator, List, Optional, Tuple

# Fabric Engine LLDP capability letters -> NAPALM capability names. From the
# legend of "show lldp neighbor": B= Bridge, D= DOCSIS, O= Other,
# R= Repeater, S= Station, T= Telephone, W= WLAN, r= Router
LLDP_CAPABILITIES = {
    "O": "other",
    "R": "repeater",
    "B": "bridge",
    "W": "wlan-access-point",
    "r": "router",
    "T": "telephone",
    "D": "docsis-cable-device",
    "S": "station",
}

# Columns of the "show interfaces gigabitEthernet statistics [verbose]" and
# "... error" tables, mapped to NAPALM counter keys. Fabric Engine reports no
# transmit errors / discards (they stay -1).
COUNTER_COLUMNS = {
    "IN_OCTETS": "rx_octets",
    "OUT_OCTETS": "tx_octets",
    "IN_UNICST": "rx_unicast_packets",
    "OUT_UNICST": "tx_unicast_packets",
    "IN_MULTICST": "rx_multicast_packets",
    "OUT_MULTICST": "tx_multicast_packets",
    "IN_BRDCST": "rx_broadcast_packets",
    "OUT_BRDCST": "tx_broadcast_packets",
    "IN_DISCARD": "rx_discards",
}

# Receive error columns of the "error" table, summed up into rx_errors (there
# is no total)
RX_ERROR_COLUMNS = {"ERROR_ALIGN", "ERROR_FCS", "FRAMES_LONG", "TOO_SHORT"}

COUNTER_KEYS = (
    "tx_errors",
    "rx_errors",
    "tx_discards",
    "rx_discards",
    "tx_octets",
    "rx_octets",
    "tx_unicast_packets",
    "rx_unicast_packets",
    "tx_multicast_packets",
    "rx_multicast_packets",
    "tx_broadcast_packets",
    "rx_broadcast_packets",
)


# Route protocols whose NAPALM name is not the lower case CLI name
# ("show ip route": LOC / STAT, "show ipv6 route": LOCAL / STATIC)
ROUTE_PROTOCOLS = {"LOC": "connected", "LOCAL": "connected", "STAT": "static"}


# --------------------------------------------------------------------------
# Generic helpers
# --------------------------------------------------------------------------


def _is_rule(line: str, char: str) -> bool:
    stripped = line.strip()
    return len(stripped) >= 5 and set(stripped) == {char}


def _is_footer(line: str) -> bool:
    stripped = line.strip().lower()
    return stripped.startswith("all ") or stripped.startswith("total ") or " out of " in stripped


def iter_tables(output: str) -> Iterator[Tuple[str, List[str], List[str]]]:
    """Split typical Fabric Engine tabular output into tables.

    Fabric Engine tables look like this::

        ==================================================
                           Table Title
        ==================================================
        COL1     COL2     COL3
        NUM      ...
        --------------------------------------------------
        row      row      row

        COL4     COL5            <- untitled sub-table
        --------------------------------------------------
        row      row

        All 2 out of 2 Total Num of ... displayed

    Handles sub-tables (sharing the title of the table above), dashed lines
    directly under the title, dashed end markers and footers.
    Yields ``(title, header_lines, data_lines)`` tuples; blank lines are
    removed from ``data_lines``.
    """
    tables: List[Tuple[str, List[str], List[str]]] = []
    title = ""
    header: List[str] = []
    buf: List[str] = []
    state = "idle"  # idle -> title -> header -> data

    def emit(rows: List[str]) -> None:
        tables.append((title, header, [r for r in rows if r.strip()]))

    for line in output.splitlines():
        if _is_rule(line, "="):
            if state == "data":
                emit(buf)
            if state == "title":
                state, header = "header", []
            else:
                state, title = "title", ""
            continue
        if _is_rule(line, "-"):
            if state == "header":
                if header:
                    state, buf = "data", []
                continue
            if state == "data":
                while buf and not buf[-1].strip():
                    buf.pop()
                blanks = [i for i, row in enumerate(buf) if not row.strip()]
                if blanks:
                    # rows after the last blank line are the header of a sub-table
                    emit(buf[: blanks[-1]])
                    header, buf = buf[blanks[-1] + 1 :], []
                else:
                    emit(buf)
                    state, header, buf = "header", [], []
            continue
        if state == "title":
            if line.strip():
                title = line.strip()
        elif state == "header":
            if line.strip():
                header.append(line)
        elif state == "data":
            if _is_footer(line):
                emit(buf)
                state, buf = "idle", []
                continue
            buf.append(line)
    if state == "data":
        emit(buf)
    return iter(tables)


def header_columns(header: List[str], tolerance: int = 3) -> List[str]:
    """Merge multi-line table headers into column names.

    ``["PORT     IN        OUT", "NUM      OCTETS    OCTETS"]`` ->
    ``["PORT_NUM", "IN_OCTETS", "OUT_OCTETS"]``

    Words are grouped into columns by their start position (within
    ``tolerance`` characters) and joined with ``_`` in line order.
    """
    columns: List[Tuple[int, List[str]]] = []
    for line in header:
        for match in re.finditer(r"\S+", line):
            pos = match.start()
            for col_pos, words in columns:
                if abs(col_pos - pos) <= tolerance:
                    words.append(match.group())
                    break
            else:
                columns.append((pos, [match.group()]))
    columns.sort(key=lambda c: c[0])
    return ["_".join(words).upper() for _, words in columns]


def _rows_of(output: str, title: str) -> List[str]:
    """Rows of the tables titled ``title``; all rows if no table has a title."""
    tables = list(iter_tables(output))
    if any(t[0] for t in tables):
        tables = [t for t in tables if t[0].lower() == title.lower()]
    return [row for _, _, data in tables for row in data]


def _split_port(port: str) -> Tuple[str, int]:
    prefix, _, last = port.rpartition("/")
    return prefix, int(last)


def expand_port_list(ports: str) -> List[str]:
    """Expand a Fabric Engine port list into individual ports.

    ``"1/1-1/3,1/5,1/49/1-1/49/2"`` ->
    ``["1/1", "1/2", "1/3", "1/5", "1/49/1", "1/49/2"]``
    """
    result: List[str] = []
    ports = ports.strip()
    if not ports or ports in ("-", "none", "N/A"):
        return result
    for item in ports.split(","):
        item = item.strip()
        if not item:
            continue
        if "-" in item:
            start, end = (x.strip() for x in item.split("-", 1))
            try:
                start_prefix, start_num = _split_port(start)
                end_prefix, end_num = _split_port(end)
            except ValueError:
                result.append(item)
                continue
            if start_prefix != end_prefix or end_num < start_num:
                result.extend([start, end])
                continue
            result.extend(f"{start_prefix}/{num}" for num in range(start_num, end_num + 1))
        else:
            result.append(item)
    return result


def _to_int(value: str, default: int = -1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# Command specific parsers
# --------------------------------------------------------------------------


def parse_mlt(output: str) -> Dict[int, Dict]:
    """Parse the ``Mlt Info`` table of ``show mlt``.

    Columns: MLTID, IFINDEX, NAME, PORT TYPE, MLT ADMIN, MLT CURRENT, PORT
    MEMBERS, ORIGIN, VLAN IDS. Names may contain spaces, members and VLAN IDs
    may be empty, so the row is split at the port type (``trunk`` /
    ``access``). Returns ``{mlt id: {"name", "type", "members": [ports],
    "vlans": [vlan ids]}}``.
    """
    result: Dict[int, Dict] = {}
    for row in _rows_of(output, "Mlt Info"):
        match = re.match(r"^(\d+)\s+\d+\s+(.*?)\s+(trunk|access)\s+\S+\s+\S+\s*(.*)$", row.strip())
        if not match:
            continue
        rest = match.group(4).split()
        members = rest.pop(0) if rest and re.match(r"^\d+/\d+", rest[0]) else ""
        result[int(match.group(1))] = {
            "name": match.group(2).strip(),
            "type": match.group(3),
            "members": expand_port_list(members),
            "vlans": [int(v) for v in rest[1:] if v.isdigit()],
        }
    return result


def mlt_members(mlts: Dict[int, Dict]) -> Dict[str, str]:
    """``parse_mlt`` -> ``{member port: "MLT-<id>"}``."""
    return {port: f"MLT-{mlt_id}" for mlt_id, mlt in mlts.items() for port in mlt["members"]}


def parse_interface_counters(output: str) -> Dict[str, Dict[str, int]]:
    """Parse the per-port counter tables.

    Works with any table whose first header line contains known counter
    column names (see ``COUNTER_COLUMNS``), e.g. the outputs of
    ``show interfaces gigabitEthernet statistics`` and
    ``show interfaces gigabitEthernet error``.
    """
    result: Dict[str, Dict[str, int]] = {}
    for _, header, data in iter_tables(output):
        columns = header_columns(header)
        if not columns or not columns[0].startswith("PORT"):
            continue
        for row in data:
            tokens = row.split()
            if len(tokens) != len(columns) or not re.match(r"^\d+/\d+", tokens[0]):
                continue
            counters = result.setdefault(tokens[0], {k: -1 for k in COUNTER_KEYS})
            for column, value in zip(columns[1:], tokens[1:], strict=True):
                if not value.isdigit():
                    continue
                key = COUNTER_COLUMNS.get(column)
                if key:
                    counters[key] = int(value)
                elif column in RX_ERROR_COLUMNS:
                    counters["rx_errors"] = max(counters["rx_errors"], 0) + int(value)
    return result


def split_sections(output: str) -> Dict[str, List[str]]:
    """Split ``show sys-info`` into its sections.

    A section starts with a non-indented line ending in ``:`` such as
    ``Temperature Info :`` or ``Advanced Feature Bandwidth Reservation:``.
    """
    sections: Dict[str, List[str]] = {}
    current: Optional[List[str]] = None
    for line in output.splitlines():
        match = re.match(r"^(\S.*?)\s*:\s*$", line)
        if match:
            current = sections.setdefault(match.group(1).strip(), [])
            continue
        if current is not None:
            current.append(line)
    return sections


def _threshold(value: str) -> Optional[float]:
    try:
        return float(value)
    except ValueError:
        return None


def parse_sys_info_temperature(output: str) -> Dict[str, Dict]:
    """Parse the ``Temperature Info`` section of ``show sys-info``.

    Rows: ``<description> <temperature> <warning threshold> <critical threshold>``
    where thresholds may be ``N/A``. Sensors without a description (seen on the
    Fabric Engine VM) are named ``Sensor <n>`` by their position.
    """
    result: Dict[str, Dict] = {}
    position = 0
    for line in split_sections(output).get("Temperature Info", []):
        match = re.match(r"^\s*(.*?)\s*(?<!\S)(\d+(?:\.\d+)?)\s+(\S+)\s+(\S+)\s*$", line)
        if not match:
            continue
        position += 1
        name = match.group(1).strip() or f"Sensor {position}"
        temperature = float(match.group(2))
        warning = _threshold(match.group(3))
        critical = _threshold(match.group(4))
        is_critical = critical is not None and temperature >= critical
        result[name] = {
            "temperature": temperature,
            "is_alert": is_critical or (warning is not None and temperature >= warning),
            "is_critical": is_critical,
        }
    return result


def parse_sys_info_fans(output: str) -> Dict[str, Dict]:
    """Parse the ``Fan Info`` section of ``show sys-info``.

    Rows: ``<description> <oper status> <oper speed> <rpm> <airflow>``.
    """
    result: Dict[str, Dict] = {}
    for line in split_sections(output).get("Fan Info", []):
        match = re.match(r"^\s*(.+?)\s+(\S+)\s+(\S+)\s+(\d+)\s+(\S+)\s*$", line)
        if not match:
            continue
        result[match.group(1)] = {"status": match.group(2).lower() == "up"}
    return result


def parse_sys_info_power(output: str) -> Dict[str, Dict]:
    """Parse the ``Power Supply Info`` section of ``show sys-info``.

    Per-PSU output and capacity are not reported, so they are set to -1.0.
    """
    result: Dict[str, Dict] = {}
    for line in split_sections(output).get("Power Supply Info", []):
        match = re.match(r"^\s*(Ps#\d+)\s+Status\s*:\s*(\S+)", line)
        if not match:
            continue
        result[match.group(1)] = {
            "status": match.group(2).lower() == "up",
            "capacity": -1.0,
            "output": -1.0,
        }
    return result


def parse_khi_cpu(output: str) -> Dict[int, Dict[str, float]]:
    """Parse ``show khi performance cpu``.

    Returns ``{slot: {"%usage": current utilization}}``.
    """
    result: Dict[int, Dict[str, float]] = {}
    slot: Optional[int] = None
    for line in output.splitlines():
        slot_match = re.match(r"^\s*Slot\s*:\s*(\d+)", line)
        if slot_match:
            slot = int(slot_match.group(1))
            continue
        usage = re.match(r"^\s*Current utilization\s*:\s*(\d+(?:\.\d+)?)", line)
        if usage and slot is not None:
            result[slot] = {"%usage": float(usage.group(1))}
    return result


def parse_khi_memory(output: str) -> Dict[str, int]:
    """Parse ``show khi performance memory`` (summed over all slots).

    Returns NAPALM's memory dict in bytes: ``used_ram`` and ``available_ram``
    (total = used + free).
    """
    used = free = 0
    found = False
    for line in output.splitlines():
        match = re.match(r"^\s*(Used|Free)\s*:\s*(\d+)\s*\(KB\)", line)
        if not match:
            continue
        found = True
        if match.group(1) == "Used":
            used += int(match.group(2)) * 1024
        else:
            free += int(match.group(2)) * 1024
    if not found:
        return {"used_ram": -1, "available_ram": -1}
    return {"used_ram": used, "available_ram": used + free}


def _seconds(value: str) -> int:
    """``0 day(s), 00:14:07`` -> 847."""
    match = re.search(r"(\d+)\s*day\S*,?\s*(\d+):(\d+):(\d+)", value)
    if not match:
        return -1
    days, hours, minutes, seconds = (int(x) for x in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def parse_bgp_summary(output: str) -> Dict[str, str]:
    """``show ip bgp summary``: ``local_as`` and ``router_id`` (``Identifier``),
    ``""`` if BGP is not configured."""
    local_as = re.search(r"^\s*local-as - (\d+)", output, re.M)
    router_id = re.search(r"^\s*Identifier - (\S+)", output, re.M)
    return {
        "local_as": local_as.group(1) if local_as else "",
        "router_id": router_id.group(1) if router_id else "",
    }


def parse_bgp_neighbors(output: str) -> List[Dict]:
    """Parse ``show ip bgp neighbors`` (Fabric Engine 9.4).

    Each neighbor starts with ``BGP neighbor is <ip> remote AS <as>,
    External|Internal Peer, ...``, then ``BGP state [<state>] UP Time <d>
    day(s), hh:mm:ss``, ``remote router ID <id>`` and ``key - value`` lines
    (``admin-state - BGP ON``, ``hold-time``, ``ebgp-multihop``, ...).
    """
    neighbors: List[Dict] = []
    current: Optional[Dict] = None
    for line in output.splitlines():
        start = re.match(r"^BGP neighbor is (\S+) remote AS (\d+), (\w+) Peer", line)
        if start:
            current = {
                "address": start.group(1),
                "remote_as": int(start.group(2)),
                "type": start.group(3).lower(),
                "settings": {},
            }
            neighbors.append(current)
            continue
        if current is None:
            continue
        state = re.match(r"^BGP state \[(\w+)\](?:\s+UP Time (.*))?$", line.strip())
        if state:
            current["state"] = state.group(1)
            current["uptime"] = _seconds(state.group(2) or "")
            continue
        remote = re.match(r"^remote router ID (\S+)", line.strip())
        if remote:
            current["remote_id"] = remote.group(1)
            continue
        setting = re.match(r"^\s*([\w -]+?) - (.*)$", line)
        if setting:
            current["settings"][setting.group(1).strip()] = setting.group(2).strip()
    return neighbors


def parse_bgp_route_count(output: str) -> int:
    """The route count of ``show ip bgp neighbors <ip> routes`` (``The total
    number of accepted routes ...``) or ``... advertised-routes``; -1 without."""
    match = re.search(r"The total number of (?:accepted|routes advertised)\D*?(\d+)", output)
    return int(match.group(1)) if match else -1


def _float(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return -1.0


def parse_ntp_statistics(output: str) -> List[Dict]:
    """Parse ``show ntp statistics`` into NAPALM NTP stats.

    One block per server (``NTP Server : <address>`` + ``Key : Value``
    lines). ``Sync Status`` is ntpq's peer condition (``Rejected``,
    ``Candidate``, ``Discarded-not valid``, ...); only the selected server
    (ntpq ``sys.peer``) is synchronized. ``Reachability`` is only
    ``Reachable`` / ``Unreachable``: ``0`` for unreachable, otherwise -1 (the
    reach register is not shown). No reference ID, poll or last-packet time.
    Values ``Unknown`` (e.g. a host name not resolved yet) are -1.
    """
    blocks: List[Dict[str, str]] = []
    for line in output.splitlines():
        match = re.match(r"^\s*([\w ]+?)\s*:\s*(.*?)\s*$", line)
        if not match:
            continue
        key, value = match.groups()
        if key == "NTP Server":
            blocks.append({"NTP Server": value})
        elif blocks:
            blocks[-1][key] = value
    stats = []
    for block in blocks:
        stratum = block.get("Stratum", "")
        stats.append(
            {
                "remote": block["NTP Server"],
                "referenceid": "",
                "synchronized": "peer" in block.get("Sync Status", "").lower(),
                "stratum": int(stratum) if stratum.isdigit() else -1,
                "type": "",
                "when": "",
                "hostpoll": -1,
                "reachability": 0 if block.get("Reachability") == "Unreachable" else -1,
                "delay": _float(block.get("Delay", "")),
                "offset": _float(block.get("Offset", "")),
                "jitter": _float(block.get("Jitter", "")),
            }
        )
    return stats


def parse_bgp_config(running_config: str) -> Dict:
    """BGP of the GlobalRouter from the running configuration.

    The section ``# BGP CONFIGURATION - GlobalRouter`` holds ``router bgp
    <as> enable`` and, in ``router bgp``, ``neighbor <ip> remote-as <as>``
    (Fabric Engine 9.4). Returns ``{"local_as": int | -1, "neighbors": {ip:
    {"remote_as": int}}}``.
    """
    section: List[str] = []
    inside = False
    for line in running_config.splitlines():
        if line.startswith("# BGP CONFIGURATION - "):
            inside = line.strip().endswith("GlobalRouter")
            continue
        if inside and line.startswith("# ") and "CONFIGURATION" in line:
            break
        if inside:
            section.append(line.strip())
    local_as = -1
    neighbors: Dict[str, Dict] = {}
    for line in section:
        enable = re.match(r"^router bgp (\d+) enable$", line)
        if enable:
            local_as = int(enable.group(1))
        remote = re.match(r'^neighbor "?([^"\s]+)"? remote-as (\d+)$', line)
        if remote:
            neighbors[remote.group(1)] = {"remote_as": int(remote.group(2))}
    return {"local_as": local_as, "neighbors": neighbors}


def parse_sys_info(output: str) -> Dict[str, str]:
    """Parse ``show sys-info`` (``Key : Value`` lines; the first occurrence wins)."""
    result: Dict[str, str] = {}
    for line in output.splitlines():
        match = re.match(r"^\s*([^:]+?)\s*:\s?(.*)$", line)
        if not match:
            continue
        key, value = match.group(1).strip(), match.group(2).strip()
        if key and key not in result:
            result[key] = value
    return result


def parse_uptime(uptime: str) -> float:
    """Convert ``12 day(s), 03:14:15`` into seconds."""
    seconds = 0.0
    days = re.search(r"(\d+)\s*day", uptime)
    if days:
        seconds += int(days.group(1)) * 86400
    hms = re.search(r"(\d+):(\d+):(\d+)", uptime)
    if hms:
        hours, minutes, secs = (int(x) for x in hms.groups())
        seconds += hours * 3600 + minutes * 60 + secs
    if not days and not hms:
        return -1.0
    return float(seconds)


def _vlan_list(value: str) -> List[int]:
    """``10,20,30-32`` -> ``[10, 20, 30, 31, 32]`` (``0`` / ``-``: none)."""
    vlans: List[int] = []
    for item in value.split(","):
        low, _, high = item.strip().partition("-")
        if low.isdigit() and (not high or high.isdigit()):
            vlans.extend(range(int(low), int(high or low) + 1))
    return [v for v in vlans if 1 <= v <= 4094]


def parse_port_vlans(output: str) -> Dict[str, Dict]:
    """The ``Port Vlans`` table of ``show interfaces gigabitEthernet``.

    Columns (9.4): PORT NUM, TAGGING, DISCARD TAGFRAM, DISCARD UNTAGFRAM,
    DEFAULT VLANID, VLAN IDS, PORT TYPE, UNTAG DEFVLAN, DYNAMIC VLANS, UNTAG
    VLANS, FA/Flex UNI. Returns ``{port: {"tagging": bool, "default_vlan":
    int, "vlans": [ids], "untag_default": bool}}``.
    """
    result: Dict[str, Dict] = {}
    for row in _rows_of(output, "Port Vlans"):
        tokens = row.split()
        if len(tokens) < 8 or not re.match(r"^\d+/\d+", tokens[0]):
            continue
        result[tokens[0]] = {
            "tagging": tokens[1] == "enable",
            "default_vlan": _to_int(tokens[4], 0),
            "vlans": _vlan_list(tokens[5]),
            "untag_default": tokens[7] == "enable",
        }
    return result


def interfaces_vlans(
    port_vlans: Dict[str, Dict], mlts: Dict[int, Dict], brouter_ports: List[str]
) -> Dict[str, Dict]:
    """802.1Q mode per port / MLT (NetBox discovery), from ``parse_port_vlans``,
    ``parse_mlt`` and the brouter ports.

    A port with tagging is a trunk (tagged = its VLANs; untagged = the
    default VLAN if ``untag-port-default-vlan`` is enabled), without tagging
    an access port of its default VLAN. Brouter ports are ``routed``. MLT
    members are left out; an MLT is a trunk of its VLANs (``show mlt`` has no
    untagged VLAN) or an access MLT of its only VLAN. Ports without a VLAN
    are left out.
    """
    members = mlt_members(mlts)
    result: Dict[str, Dict] = {}
    for port, settings in port_vlans.items():
        if port in members:
            continue
        native = settings["default_vlan"] or None
        if port in brouter_ports:
            result[port] = {"mode": "routed", "tagged": [], "untagged": None}
        elif settings["tagging"]:
            untagged = native if settings["untag_default"] else None
            result[port] = {
                "mode": "trunk",
                "tagged": sorted(v for v in settings["vlans"] if v != untagged),
                "untagged": untagged,
            }
        elif native:
            result[port] = {"mode": "access", "tagged": [], "untagged": native}
    for mlt_id, mlt in mlts.items():
        if mlt["type"] == "trunk":
            result[f"MLT-{mlt_id}"] = {
                "mode": "trunk",
                "tagged": sorted(mlt["vlans"]),
                "untagged": None,
            }
        elif mlt["vlans"]:
            result[f"MLT-{mlt_id}"] = {"mode": "access", "tagged": [], "untagged": mlt["vlans"][0]}
    return result


def parse_boot_config_choice(output: str) -> Dict[str, str]:
    """Parse ``show boot config choice``: the primary boot configuration files.

    ``choice primary config-file "/intflash/config.cfg"`` and ``choice
    primary backup-config-file "..."`` (9.4) -> ``{"config-file": path,
    "backup-config-file": path}`` (in this order).
    """
    found = dict(
        re.findall(
            r'^\s*choice primary (config-file|backup-config-file)\s+"?([^"\s]+)"?', output, re.M
        )
    )
    return {k: found[k] for k in ("config-file", "backup-config-file") if k in found}


# Commands that enter a configuration context which is left with "exit".
# "router isis enable" is a plain command, "router isis" enters a context.
# "ip vrf <name>" only creates the VRF (its context is "router vrf <name>").
CONTEXT_RE = re.compile(
    r"^(?:interface\s+\S+(?:\s+\S+)?|router\s+(?:isis|ospf|rip|bgp(?:\s+\d+)?|vrf\s+\S+)"
    r"|mgmt\s+\S+(?:\s+\S+)?|logical-intf\s+.+|application|i-sid\s+\d+.*)\s*$",
    re.IGNORECASE,
)
# Lines around a configuration ("show running-config" prints "config terminal"
# first and "end" last) that are not configuration themselves. "enable" is not
# one of them for the diff: it is a real command in the "mgmt" contexts.
IGNORED_LINES = {"end", "config terminal", "configure terminal"}
SESSION_PREFIX_LINES = {"enable", "config terminal", "configure terminal"}


def _normalize(line: str) -> str:
    return " ".join(line.split()).lower()


def _config_contexts(config: str) -> Dict[str, List[str]]:
    """Map each context ("" for global) to its normalized lines.

    Fabric Engine does not indent context blocks; a context is entered by a
    line matching ``CONTEXT_RE`` and left by ``exit``.
    """
    contexts: Dict[str, List[str]] = {"": []}
    current = ""
    for raw in config.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        norm = _normalize(line)
        if norm == "exit":
            current = ""
            continue
        if not current and norm in IGNORED_LINES:
            continue
        if not current and CONTEXT_RE.match(line):
            current = norm
            contexts.setdefault(current, [])
            contexts[""].append(norm)
            continue
        contexts.setdefault(current, []).append(norm)
    return contexts


def _merge_changes(running_config: str, candidate: str) -> List[Tuple[str, str]]:
    """The candidate lines that change the running configuration.

    ``(kind, line)`` in the candidate's order; ``kind`` is ``"+"`` (a new
    line), ``"-"`` (``no <line>`` of a configured line), ``""`` (the line of
    an existing context that has changes) or ``"exit"``. A line the running
    configuration already has in the same context is left out; lines earlier
    in the candidate count (``no x`` followed by ``x`` are both changes).
    """
    running = {ctx: set(lines) for ctx, lines in _config_contexts(running_config).items()}
    changes: List[Tuple[str, str]] = []
    context = ""
    context_line = ""
    context_shown = False

    def emit(kind: str, entry: str) -> None:
        nonlocal context_shown
        if context and not context_shown:
            changes.append(("" if context in running else "+", context_line))
            context_shown = True
        changes.append((kind, entry))

    for raw in candidate.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        norm = _normalize(line)
        if norm == "exit":
            if context_shown:
                changes.append(("exit", "exit"))
            context, context_line, context_shown = "", "", False
            continue
        if not context and norm in IGNORED_LINES:
            continue
        if not context and CONTEXT_RE.match(line):
            context, context_line, context_shown = norm, line, False
            if norm not in running:
                changes.append(("+", line))
                context_shown = True
                running[""].add(norm)
            continue
        existing = running.setdefault(context, set())
        if norm in existing:
            continue
        if norm.startswith("no ") and norm[3:] in existing:
            existing.discard(norm[3:])
            emit("-", line[3:].strip())
            continue
        existing.add(norm)
        emit("+", line)
    if context_shown:
        changes.append(("exit", "exit"))
    return changes


def merge_diff(running_config: str, candidate: str) -> str:
    """Incremental diff of a merge candidate against the running config.

    * a candidate line already in the running config (same context) is not shown
    * a new line is shown as ``+line``
    * ``no <x>`` is shown as ``-<x>`` when ``<x>`` is configured, as ``+no <x>``
      when neither is configured, and not at all if ``no <x>`` is configured
    * context lines (``interface ...``) are shown unprefixed before their
      changes, or as ``+interface ...`` if the context itself is new
    """
    return "\n".join(
        line if kind in ("", "exit") else f"{kind}{line}"
        for kind, line in _merge_changes(running_config, candidate)
    )


def merge_commands(running_config: str, candidate: str) -> List[str]:
    """The lines a merge sends: what ``merge_diff`` shows, as commands.

    Fabric Engine rejects some lines that are already configured (``ip vrf
    test vrfid 1``: ``Error: VRF ID already exists``, seen on 9.4), so only
    the lines that change something are sent.
    """
    return [
        f"no {line}" if kind == "-" else line
        for kind, line in _merge_changes(running_config, candidate)
    ]


def config_lines(config: str) -> List[str]:
    """Configuration lines to send: without comments and blank lines.

    The lines that wrap a complete configuration (``enable`` and ``config
    terminal`` first, ``end`` last, as ``show running-config`` prints them)
    are dropped as well: the driver enters and leaves configuration mode
    itself, so the output of ``get_config()`` can be loaded as a candidate.
    """
    lines = [
        line.rstrip()
        for line in config.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    while lines and _normalize(lines[0]) in SESSION_PREFIX_LINES:
        del lines[0]
    while lines and _normalize(lines[-1]) == "end":
        del lines[-1]
    return lines


def replace_diff(running_config: str, candidate: str) -> str:
    """Line diff for a replace: ``-line`` (removed) / ``+line`` (added).

    ``running_config`` without banners (``clean_config``).
    """
    diff = difflib.unified_diff(
        config_lines(running_config), config_lines(candidate), lineterm="", n=0
    )
    return "\n".join(line for line in diff if not line.startswith(("---", "+++", "@@")))


# Lines of "show running-config" / a saved config file that change on every
# call (banner, timestamp)
CONFIG_VOLATILE_RE = re.compile(
    r"^\*+[ \t]*$|^[ \t]*Command Execution Time:.*$|^Preparing to Display Configuration.*$"
    r"|^# \w{3} \w{3} +\d+ \d+:\d+:\d+ \d{4}.*$",
    re.M,
)


def clean_config(output: str) -> str:
    """A configuration without the banner and timestamps, so that it is stable."""
    output = CONFIG_VOLATILE_RE.sub("", output)
    return output.strip() + "\n" if output.strip() else ""


# An entry of "show logging file" (RFC 5424 time), Fabric Engine 9.4:
#   1 2026-12-03T09:40:50.132Z fe2cand CP1 - 0x00004596 - 00000000 GlobalRouter SNMP INFO Booted ...
LOG_ENTRY_RE = re.compile(
    r"^\s*\d+ (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(?:Z|[+-]\d{2}:?\d{2})? "
    r"\S+ \S+ - 0x[0-9a-fA-F]+ - (.*)$",
    re.M,
)


def parse_log(output: str) -> List[Tuple[datetime, str]]:
    """Entries of ``show logging file [event-code ...]``: ``(time, text)``,
    the text after the event code."""
    return [
        (
            datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S").replace(
                microsecond=int(fraction.ljust(6, "0")[:6]) if fraction else 0
            ),
            text.strip(),
        )
        for stamp, fraction, text in LOG_ENTRY_RE.findall(output)
    ]
