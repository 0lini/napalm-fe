"""Text parsers for Extreme Networks Fabric Engine (VOSS) CLI output.

All functions in this module are pure: they take raw CLI output and return
Python data structures. Keeping them separate from the driver makes them easy
to unit test without a device or a mocked SSH session.
"""

import ipaddress
import re
from datetime import datetime
from typing import Dict, Iterator, List, Optional, Tuple

IPV4_RE = r"\d{1,3}(?:\.\d{1,3}){3}"
MAC_RE = r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}"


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


def tables_by_title(output: str, title: str) -> List[Tuple[str, List[str], List[str]]]:
    """Return the tables whose title matches ``title`` (case insensitive)."""
    return [t for t in iter_tables(output) if t[0].lower() == title.lower()]


def _switch_time(output: str, prefix: str) -> Optional[datetime]:
    """``<prefix> Fri Nov 20 16:31:55 2026 UTC`` -> datetime (without the zone)."""
    match = re.search(prefix + r"\w+\s+(\w+\s+\d+\s+\d+:\d+:\d+\s+\d{4})", output)
    if not match:
        return None
    try:
        return datetime.strptime(" ".join(match.group(1).split()), "%b %d %H:%M:%S %Y")
    except ValueError:
        return None


def command_execution_time(output: str) -> Optional[datetime]:
    """Parse the ``Command Execution Time`` banner printed by Fabric Engine."""
    return _switch_time(output, r"Command Execution Time:\s+")


def parse_clock(output: str) -> Optional[datetime]:
    """Parse ``show clock`` (``Fri Nov 20 16:31:55 2026 UTC``, Fabric Engine 9.4)."""
    return _switch_time(output, r"^\s*")


def _rows_of(output: str, title: str) -> List[str]:
    """Rows of the tables titled ``title``; all rows if no table has a title."""
    tables = list(iter_tables(output))
    if any(t[0] for t in tables):
        tables = [t for t in tables if t[0].lower() == title.lower()]
    return [row for _, _, data in tables for row in data]


def table_rows(output: str) -> List[str]:
    """Return the data lines of every table in ``output``."""
    return [row for _, _, data in iter_tables(output) for row in data]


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


def netmask_to_prefixlen(netmask: str) -> int:
    """Convert ``255.255.255.0`` into ``24``."""
    return sum(bin(int(octet)).count("1") for octet in netmask.split("."))


# --------------------------------------------------------------------------
# Command specific parsers
# --------------------------------------------------------------------------


def parse_os_version(sys_descr: str) -> str:
    """Extract the software version from the SysDescr string.

    ``5520-24T (9.0.0.0_B020) BoxType: 5520-24T`` -> ``9.0.0.0_B020``
    """
    match = re.search(r"\(([\w.\-]+)\)", sys_descr)
    return match.group(1) if match else ""


def parse_interfaces(output: str) -> Dict[str, Dict]:
    """Parse ``show interfaces gigabitEthernet`` (and ``show interfaces mgmt``,
    port ``mgmt``).

    Columns: PORT NUM, INDEX, DESCRIPTION, LINK TRAP, PORT LOCK, MTU,
    PHYSICAL ADDRESS, ADMIN STATUS, OPERATE STATUS.
    """
    result: Dict[str, Dict] = {}
    for row in _rows_of(output, "Port Interface"):
        match = re.match(
            r"^(?P<port>\d+/\d+(?:/\d+)?|mgmt)\s+\d+\s+.*?\s+"
            r"(?P<mtu>\d+)\s+(?P<mac>" + MAC_RE + r")\s+"
            r"(?P<admin>up|down)\s+(?P<oper>up|down)",
            row.strip(),
            re.IGNORECASE,
        )
        if not match:
            continue
        result[match.group("port")] = {
            "mtu": int(match.group("mtu")),
            "mac_address": match.group("mac"),
            "is_enabled": match.group("admin").lower() == "up",
            "is_up": match.group("oper").lower() == "up",
        }
    return result


def parse_interfaces_name(output: str) -> Dict[str, Dict]:
    """Parse the ``Port Name`` table of ``show interfaces gigabitEthernet``.

    Columns: PORT NUM, NAME, DESCRIPTION, OPERATE STATUS, OPERATE DUPLEX,
    OPERATE SPEED, VLAN. The NAME column is optional and may contain spaces,
    so the line is parsed from both ends.
    """
    result: Dict[str, Dict] = {}
    for row in _rows_of(output, "Port Name"):
        tokens = row.split()
        if len(tokens) < 6 or not re.match(r"^\d+/\d+", tokens[0]):
            continue
        port = tokens[0]
        speed = _to_int(tokens[-2], default=0)
        result[port] = {"name": " ".join(tokens[1:-5]), "speed": float(speed)}
    return result


def parse_port_state(output: str) -> Dict[str, datetime]:
    """Parse the ``Port State`` table: time of the last port state change."""
    result: Dict[str, datetime] = {}
    for row in _rows_of(output, "Port State"):
        match = re.match(
            r"^(\d+/\d+(?:/\d+)?)\s+\S+\s+\S+\s+.*?(\d{2}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})",
            row.strip(),
        )
        if not match:
            continue
        try:
            result[match.group(1)] = datetime.strptime(match.group(2), "%m/%d/%y %H:%M:%S")
        except ValueError:
            continue
    return result


def parse_mlt(output: str) -> Dict[int, Dict]:
    """Parse the ``Mlt Info`` table of ``show mlt``.

    Columns: MLTID, IFINDEX, NAME, PORT TYPE, MLT ADMIN, MLT CURRENT, PORT
    MEMBERS, ORIGIN, VLAN IDS. Names may contain spaces, members and VLAN IDs
    may be empty, so the row is split at the port type (``trunk`` /
    ``access``). Returns ``{mlt id: {"name": ..., "members": [ports]}}``.
    """
    result: Dict[int, Dict] = {}
    for row in _rows_of(output, "Mlt Info"):
        match = re.match(
            r"^(\d+)\s+\d+\s+(.*?)\s+(?:trunk|access)\s+\S+\s+\S+\s*(.*)$", row.strip()
        )
        if not match:
            continue
        rest = match.group(3).split()
        members = rest[0] if rest and re.match(r"^\d+/\d+", rest[0]) else ""
        result[int(match.group(1))] = {
            "name": match.group(2).strip(),
            "members": expand_port_list(members),
        }
    return result


def ip_interface_name(name: str) -> str:
    """Name of an IP interface as in ``get_interfaces``.

    ``show ip interface`` calls a brouter port ``Port1/3``; its address is
    reported on the port itself (``1/3``). ``Vlan10``, ``Clip1`` (loopback)
    and ``mgmt-oob`` are kept.
    """
    return re.sub(r"^Port(\d+/\d+(?:/\d+)?)$", r"\1", name)


def parse_ip_interface_rows(output: str) -> List[Dict[str, str]]:
    """Parse the rows of ``show ip interface [vrfids ...]``.

    One table per VRF, titled ``IP Interface - GlobalRouter`` or ``IP
    Interface - VRF <name>``. Columns (9.3, 9.4): INTERFACE, IP ADDRESS, NET
    MASK, ADMIN STATUS, OPER STATE, VLAN ID, BROUTER PORT, IPSEC STATE, ...
    Returns dicts with ``interface`` (see ``ip_interface_name``), ``ip``,
    ``mask``, ``admin``, ``oper``, ``vlan``, ``brouter`` and ``vrf`` (``""``
    without a title).
    """
    rows: List[Dict[str, str]] = []
    for title, _, data in iter_tables(output):
        title_match = re.match(r"^IP Interface - (?:VRF )?(\S+)$", title)
        vrf = title_match.group(1) if title_match else ""
        for row in data:
            match = re.match(
                r"^(?P<intf>\S+)\s+(?P<ip>" + IPV4_RE + r")\s+(?P<mask>" + IPV4_RE + r")"
                r"(?:\s+(?P<admin>\S+)\s+(?P<oper>\S+)\s+(?P<vlan>\S+)\s+(?P<brouter>\S+))?",
                row.strip(),
            )
            if not match:
                continue
            rows.append(
                {
                    "interface": ip_interface_name(match.group("intf")),
                    "ip": match.group("ip"),
                    "mask": match.group("mask"),
                    "admin": match.group("admin") or "",
                    "oper": match.group("oper") or "",
                    "vlan": match.group("vlan") or "",
                    "brouter": match.group("brouter") or "",
                    "vrf": vrf,
                }
            )
    return rows


def parse_ip_interfaces(output: str) -> Dict[str, Dict]:
    """Parse ``show ip interface``.

    Returns ``{interface: {"ipv4": {address: {"prefix_length": n}}}}``.
    """
    result: Dict[str, Dict] = {}
    for row in parse_ip_interface_rows(output):
        entry = result.setdefault(row["interface"], {"ipv4": {}})
        entry["ipv4"][row["ip"]] = {"prefix_length": netmask_to_prefixlen(row["mask"])}
    return result


def parse_vlan_advance(output: str) -> Dict[int, str]:
    """Parse ``show vlan advance``: ``{vlan id: MAC address}`` of the VLAN's IP
    interface (``00:00:00:00:00:00`` - no IP interface - is left out).

    Columns: VLAN ID, NAME, IF INDEX, AGING TIME, MAC ADDRESS, ... (9.4).
    """
    result: Dict[int, str] = {}
    for row in _rows_of(output, "Vlan Advance"):
        match = re.match(r"^(\d+)\s.*?\s(" + MAC_RE + r")\s", row.strip() + " ")
        if match and match.group(2) != "00:00:00:00:00:00":
            result[int(match.group(1))] = match.group(2)
    return result


def parse_ip_vrf(output: str) -> Dict[str, int]:
    """Parse the VRF list of ``show ip vrf``: ``{name: VRF id}``.

    The ``VRF INFORMATION`` table has a summary row (counts only) and one row
    per VRF: VRF NAME, VRF ID, VLAN COUNT, ARP COUNT, RIP (TRUE / FALSE), ...
    (Fabric Engine 9.4).
    """
    result: Dict[str, int] = {}
    for row in _rows_of(output, "VRF INFORMATION"):
        match = re.match(r"^(\S+)\s+(\d+)\s+\d+\s+\d+\s+(?:TRUE|FALSE)\b", row.strip())
        if match:
            result[match.group(1)] = int(match.group(2))
    return result


def parse_ipv6_interfaces(output: str) -> Dict[str, Dict]:
    """Parse ``show ipv6 address interface``.

    Rows look like (Fabric Engine 9.3)::

        IPV6 ADDRESS/PREFIX LENGTH        VID/BID/TID  TYPE    ORIGIN    STATUS ...
        2001:db8:10:0:0:0:0:1/64          V-10         UNICAST MANUAL    PREFERRED ...

    ``V-<vid>`` is returned as ``Vlan<vid>``, the name ``show ip interface``
    uses, so both address families end up under the same interface; other
    values (``B-``/``T-``, not seen yet) are kept. Addresses are returned in
    their compressed form (``2001:db8:10::1``).
    """
    result: Dict[str, Dict] = {}
    for row in table_rows(output):
        tokens = row.split()
        if len(tokens) < 2 or ":" not in tokens[0]:
            continue
        address, _, plen = tokens[0].partition("/")
        if not plen.isdigit():
            continue
        try:
            address = ipaddress.IPv6Address(address).compressed
        except ValueError:
            continue
        intf = re.sub(r"^V-(\d+)$", r"Vlan\1", tokens[1])
        entry = result.setdefault(intf, {"ipv6": {}})
        entry.setdefault("ipv6", {})[address] = {"prefix_length": int(plen)}
    return result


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


# Commands that enter a configuration context which is left with "exit".
# "router isis enable" is a plain command, "router isis" enters a context.
CONTEXT_RE = re.compile(
    r"^(?:interface\s+\S+(?:\s+\S+)?|router\s+(?:isis|ospf|rip|bgp(?:\s+\d+)?|vrf\s+\S+)"
    r"|mgmt\s+\S+(?:\s+\S+)?|logical-intf\s+.+|application|i-sid\s+\d+.*|ip\s+vrf\s+\S+)\s*$",
    re.IGNORECASE,
)
IGNORED_LINES = {"exit", "end", "config terminal", "configure terminal", "enable"}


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
        if norm in IGNORED_LINES:
            continue
        if not current and CONTEXT_RE.match(line):
            current = norm
            contexts.setdefault(current, [])
            contexts[""].append(norm)
            continue
        contexts.setdefault(current, []).append(norm)
    return contexts


def merge_diff(running_config: str, candidate: str) -> str:
    """Incremental diff of a merge candidate against the running config.

    * a candidate line already in the running config (same context) is not shown
    * a new line is shown as ``+line``
    * ``no <x>`` is shown as ``-<x>`` when ``<x>`` is configured, as ``+no <x>``
      when neither is configured, and not at all if ``no <x>`` is configured
    * context lines (``interface ...``) are shown unprefixed before their
      changes, or as ``+interface ...`` if the context itself is new
    """
    running = {ctx: set(lines) for ctx, lines in _config_contexts(running_config).items()}
    diff: List[str] = []
    context = ""
    context_line = ""
    context_shown = False

    def emit(entry: str) -> None:
        nonlocal context_shown
        if context and not context_shown:
            prefix = "" if context in running else "+"
            diff.append(f"{prefix}{context_line}")
            context_shown = True
        diff.append(entry)

    for raw in candidate.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        norm = _normalize(line)
        if norm == "exit":
            if context_shown:
                diff.append("exit")
            context, context_line, context_shown = "", "", False
            continue
        if norm in IGNORED_LINES:
            continue
        if not context and CONTEXT_RE.match(line):
            context, context_line, context_shown = norm, line, False
            if norm not in running:
                diff.append(f"+{line}")
                context_shown = True
            continue
        existing = running.get(context, set())
        if norm in existing:
            continue
        if norm.startswith("no "):
            positive = norm[3:]
            if positive in existing:
                emit(f"-{line[3:].strip()}")
                continue
        emit(f"+{line}")
    if context_shown:
        diff.append("exit")
    return "\n".join(diff)


def config_lines(config: str) -> List[str]:
    """Configuration lines without comments and blank lines."""
    return [
        line.rstrip()
        for line in config.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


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
