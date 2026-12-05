"""Parsers for Extreme Networks Fabric Engine CLI output (the ``fe_ssh`` driver).

Pure functions: they take the text of a ``show`` command (as Netmiko returns
it, with the ``Command Execution Time`` banner of SSH sessions) and return
plain data. Formats are from real output of Fabric Engine 9.3 / 9.4.
Interface names are those of the OpenAPI driver: ports ``1/1``, MLTs
``MLT-1``, ``Vlan10``, loopbacks ``Clip1``, ``mgmt-oob``.
"""

import difflib
import ipaddress
import re
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional, Tuple

IPV4_RE = r"\d{1,3}(?:\.\d{1,3}){3}"
MAC_RE = r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}"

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

# "show cli username" access levels -> NAPALM privilege level (0 - 15)
ACCESS_LEVELS = {"rwa": 15, "rw": 14, "l3": 4, "l2": 3, "l1": 2, "ro": 1}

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


def parse_sys_info_modules(output: str) -> Dict[str, Dict]:
    """Module bays (NetBox discovery) from the power supplies of ``show sys-info``::

        Ps#1 Status       : UP
        Ps#1 Description  : 1100W AC Power Supply
        Ps#1 Serial Number:
        Ps#1 Part Number  : XN-ACPWR-1100W-FB

    One bay ``Ps#<n>`` per power supply with a part number (the model). The
    description is left out: the API has none, and both drivers report the
    same modules.
    """
    supplies: Dict[str, Dict[str, str]] = {}
    for number, field, value in re.findall(
        r"^\s*Ps#(\d+) (Serial Number|Part Number)[ \t]*:[ \t]*(.*)$", output, re.M
    ):
        supplies.setdefault(number, {})[field] = value.strip()
    bays = [
        {
            "name": f"Ps#{number}",
            "position": number,
            "module": {
                "model": fields["Part Number"],
                "serial": fields.get("Serial Number", ""),
                "type": "psu",
                "description": "",
                "sub_bays": [],
            },
        }
        for number, fields in supplies.items()
        if fields.get("Part Number")
    ]
    return {"members": {None: {"bays": bays, "interfaces_by_bay": {}}}}


def parse_virtual_ist(output: str) -> Dict[str, Any]:
    """Parse ``show virtual-ist``: ``{"address", "vlan", "state"}``, empty
    without a vIST peer::

        PEER-IP              VLAN     ENABLE   IST
        ADDRESS              ID       IST      STATUS
        10.99.0.2            4000     true     down
    """
    match = re.search(rf"^\s*({IPV4_RE})\s+(\d+)\s+(?:true|false)\s+(\S+)\s*$", output, re.M)
    if not match or match.group(1) == "0.0.0.0":
        return {}
    return {"address": match.group(1), "vlan": int(match.group(2)), "state": match.group(3).lower()}


def parse_isis_spbm_smlt(output: str) -> Dict[str, str]:
    """Parse the ``ISIS SPBM SMLT Info`` table of ``show isis spbm``:
    ``{"split_beb": "primary" | "secondary", "peer_system_id"}``::

        SPBM       SMLT-SPLIT-BEB       SMLT-VIRTUAL-BMAC    SMLT-PEER-SYSTEM-ID  ...
        1          secondary            02:00:00:00:99:00    0c55.3799.0084        N/A
    """
    match = re.search(
        rf"^\s*\d+\s+(primary|secondary)\s+{MAC_RE}\s+([0-9a-fA-F]{{4}}\.[0-9a-fA-F]{{4}}\.[0-9a-fA-F]{{4}})?",
        output,
        re.M,
    )
    if not match:
        return {}
    return {"split_beb": match.group(1), "peer_system_id": (match.group(2) or "").lower()}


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


def parse_domain_name(output: str) -> str:
    """Parse the default domain name from ``show ip dns``.

    ``DNS Default Domain Name : example.com`` (empty after the colon when no
    domain is set); the ``DNS Default Domain Name Origin`` line is ignored.
    """
    match = re.search(r"^\s*DNS Default Domain Name\s*:[ \t]*(\S*)", output, re.M)
    return match.group(1) if match else ""


def _parse_lldp_capabilities(raw: str) -> Tuple[List[str], List[str]]:
    raw = re.sub(r"\(.*?\)", "", raw).strip()
    if "/" in raw:
        supported, enabled = (x.strip() for x in raw.split("/", 1))
    else:
        supported = enabled = raw

    def _letters(value: str) -> List[str]:
        return sorted({LLDP_CAPABILITIES[c] for c in value if c in LLDP_CAPABILITIES})

    return _letters(supported), _letters(enabled)


def parse_lldp_neighbors(output: str) -> List[Dict[str, str]]:
    """Parse ``show lldp neighbor`` (detailed, per neighbor blocks).

    Returns a list of dicts with the raw fields plus ``local_port``.
    """
    neighbors: List[Dict[str, str]] = []
    current: Optional[Dict[str, str]] = None
    for line in output.splitlines():
        port_match = re.match(r"^\s*Port\s*:\s*(\S+)(.*)$", line)
        if port_match:
            current = {"local_port": port_match.group(1)}
            neighbors.append(current)
            rest = port_match.group(2)
            index = re.search(r"Index\s*:\s*(\S+)", rest)
            if index:
                current["Index"] = index.group(1)
            continue
        if _is_rule(line, "-") or _is_rule(line, "="):
            current = None  # a rule ends the neighbor block
            continue
        if current is None:
            continue
        kv = re.match(r"^\s*([A-Za-z][\w ]*?)\s*:\s*(.*)$", line)
        if kv:
            current.setdefault(kv.group(1).strip(), kv.group(2).strip())
    return neighbors


def lldp_neighbor_to_napalm(raw: Dict[str, str]) -> Dict:
    """Convert a raw LLDP neighbor block into a NAPALM detail dict."""

    def _last_token(value: str) -> str:
        tokens = value.split()
        return tokens[-1] if tokens else ""

    supported, enabled = _parse_lldp_capabilities(raw.get("SysCap", ""))
    return {
        "parent_interface": "",
        "remote_port": _last_token(raw.get("PortId", "")),
        "remote_port_description": raw.get("PortDescr", ""),
        "remote_chassis_id": _last_token(raw.get("ChassisId", "")),
        "remote_system_name": raw.get("SysName", ""),
        "remote_system_description": raw.get("SysDescr", ""),
        "remote_system_capab": supported,
        "remote_system_enable_capab": enabled,
    }


def parse_arp_table(output: str) -> List[Dict]:
    """Parse ``show ip arp``.

    Columns: IP_ADDRESS, MAC_ADDRESS, VLAN, PORT, TYPE, TTL, TUNNEL.
    """
    entries: List[Dict] = []
    for row in table_rows(output):
        match = re.match(
            r"^(?P<ip>" + IPV4_RE + r")\s+(?P<mac>" + MAC_RE + r")\s+"
            r"(?P<vlan>\S+)\s+(?P<port>\S+)",
            row.strip(),
        )
        if not match:
            continue
        if match.group("mac").lower() == "ff:ff:ff:ff:ff:ff":
            continue
        port, vlan = match.group("port"), match.group("vlan")
        if port in ("-", "--") and vlan.isdigit():
            interface = f"Vlan{vlan}"
        elif port in ("-", "--"):
            interface = ""
        else:
            interface = port
        entries.append(
            {
                "interface": interface,
                "mac": match.group("mac"),
                "ip": match.group("ip"),
                "age": -1.0,
            }
        )
    return entries


def parse_mac_address_table(output: str) -> List[Dict]:
    """Parse ``show vlan mac-address-entry``.

    Columns: VLAN ID, STATUS, MAC ADDRESS, INTERFACE, SMLT REMOTE, TUNNEL.
    Interfaces like ``Port-1/56`` or ``c1:1/3`` are normalised to ``1/56`` / ``1/3``.
    """
    entries: List[Dict] = []
    for row in table_rows(output):
        tokens = row.split()
        if len(tokens) < 4 or not tokens[0].isdigit() or not re.fullmatch(MAC_RE, tokens[2]):
            continue
        mac_type, mac, port = tokens[1], tokens[2], tokens[3]
        port = re.sub(r"^(?:[cu]\d*:|Port-)", "", port)
        if port in ("-", "--"):
            port = ""
        entries.append(
            {
                "mac": mac,
                "interface": port,
                "vlan": int(tokens[0]),
                "static": mac_type.lower() != "learned",
                "active": True,
                "moves": -1,
                "last_move": -1.0,
            }
        )
    return entries


def parse_vlan_basic(output: str) -> Dict[int, str]:
    """Parse ``show vlan basic``.

    VLAN names may contain spaces, so the number of columns after NAME is
    taken from the header.
    """
    vlans: Dict[int, str] = {}
    for _, header, data in iter_tables(output):
        columns = header_columns(header)
        if "NAME" not in columns:
            continue
        after_name = len(columns) - columns.index("NAME") - 1
        for row in data:
            tokens = row.split()
            if len(tokens) < after_name + 2 or not tokens[0].isdigit():
                continue
            vlans[int(tokens[0])] = " ".join(tokens[1 : len(tokens) - after_name])
    return vlans


def parse_vlan_members(output: str) -> Dict[int, List[str]]:
    """Parse ``show vlan members``.

    Port lists can be long and wrap onto continuation lines, so the column
    positions of the header are used to find the "PORT MEMBER" column.
    """
    members: Dict[int, List[str]] = {}
    for _, header, data in iter_tables(output):
        if not header:
            continue
        first = header[0]
        start = first.find("PORT")
        end = first.find("ACTIVE")
        if start < 0:
            continue
        if end <= start:
            end = None  # type: ignore[assignment]
        current: Optional[int] = None
        for row in data:
            vlan_match = re.match(r"^(\d+)\s", row)
            if vlan_match:
                current = int(vlan_match.group(1))
                members.setdefault(current, [])
            if current is None:
                continue
            column = row[start:end].strip() if len(row) > start else ""
            if column:
                members[current].extend(expand_port_list(column.rstrip(",")))
    return members


def parse_ntp_servers(output: str) -> List[str]:
    """Parse the ``NTP Server`` table of ``show ntp server``.

    Columns: Server Address, Enabled, Auth, Key Id, Auth Type. The table also
    lists servers that are not in the running configuration, e.g. the one the
    cloud agent sets.
    """
    servers = (row.split()[0] for row in _rows_of(output, "NTP Server") if row.strip())
    return list(dict.fromkeys(servers))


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


def parse_advertised_speeds(output: str) -> Dict[str, float]:
    """The highest speed (Mbit/s) of each port from the ``Port Config L1`` table:
    its ``AUTO NEGOTIATION ADVERTISEMENTS`` (``10F 10H 100F 100H 1000F``), or
    the configured speed (``ADMIN SPD``) of a port without them (``Not
    Configured``, e.g. a 40G port: ``full 40000``)."""
    result: Dict[str, float] = {}
    for row in _rows_of(output, "Port Config L1"):
        tokens = row.split()
        if not tokens or not re.match(r"^\d+/\d+", tokens[0]):
            continue
        speeds = [int(t[:-1]) for t in tokens[3:] if re.fullmatch(r"\d+[FH]", t)]
        admin = re.search(r"\s(?:half|full)\s+(\d+)", row)
        if speeds:
            result[tokens[0]] = float(max(speeds))
        elif admin:
            result[tokens[0]] = float(admin.group(1))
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


def parse_cli_username(output: str) -> Dict[str, Dict]:
    """Parse ``show cli username`` (columns UserName, AccessLevel, State, Type).

    The CLI shows no password and no SSH keys. A disabled account (State
    ``disable``) has level 0; ``rwa`` shows ``NA``. The header sits between
    two ``===`` rules (no dashed rule), so the rows are matched directly:
    four columns, the second an access level.
    """
    users: Dict[str, Dict] = {}
    for row in output.splitlines():
        tokens = row.split()
        if len(tokens) == 4 and tokens[1] in ACCESS_LEVELS:
            level = 0 if tokens[2] == "disable" else ACCESS_LEVELS[tokens[1]]
            users[tokens[0]] = {"level": level, "password": "", "sshkeys": []}
    return users


def _vrf_of(title: str) -> str:
    """``IP Route - VRF test`` / ``... - GlobalRouter`` -> ``test`` / ``GlobalRouter``."""
    match = re.search(r" - (?:VRF )?(\S+)$", title)
    return match.group(1) if match else ""


def _route_interface(value: str) -> str:
    """Outgoing interface of a route: VLAN ``10`` / ``V-10`` -> ``Vlan10``,
    ports and MLTs as they are, ``Mgmt-oob1`` -> ``mgmt-oob``; ``0`` / ``-``
    (local addresses of a loopback) -> ``""``."""
    if value in ("0", "-", "--", ""):
        return ""
    vlan = re.fullmatch(r"(?:V-)?(\d+)", value)
    if vlan:
        return f"Vlan{vlan.group(1)}"
    if value.lower().startswith("mgmt-oob"):
        return "mgmt-oob"
    return value


def _route(prefix: str, protocol: str, vrf: str, **values: Any) -> Dict[str, Any]:
    active = values.get("active", False)
    return {
        "prefix": prefix,
        "protocol": ROUTE_PROTOCOLS.get(protocol, protocol.lower()),
        "current_active": active,
        "last_active": False,
        "age": values.get("age", -1),
        "next_hop": values.get("next_hop", ""),
        "outgoing_interface": values.get("interface", ""),
        "selected_next_hop": active,
        "preference": values.get("preference", -1),
        "inactive_reason": "",
        "routing_table": vrf,
        "protocol_attributes": {},
    }


def parse_routes(output: str) -> List[Dict[str, Any]]:
    """Routes of ``show ip route vrfids ...``, ``show ipv6 route vrfids ...``
    and ``show mgmt ip route`` (VRF ``MgmtRouter``) as ``{"prefix", **RouteDict}``.

    * IPv4 (``IP Route - <VRF>``): DST, MASK, NEXT, NH VRF/ISID, COST, INTER
      FACE, PROT, AGE, TYPE, PRF, ACCESS
    * IPv6 (``IPv6 Routing Table Information - <VRF>``): Destination/PrefixLen,
      NEXT HOP, NH VRF/ISID, VID/BID/TID, PROTO, COST, AGE, TYPE, PREF
    * management (``Mgmt IPv4 Route Information``): DEST/MASK, NEXTHOP,
      METRIC, INTERFACE, TYPE; no age / preference

    A route is active if its TYPE has ``B`` (best route). Addresses are
    passed on as the switch prints them.
    """
    routes: List[Dict[str, Any]] = []
    for title, _, data in iter_tables(output):
        for row in data:
            t = row.split()
            try:
                if title.startswith("IP Route") and len(t) >= 10:
                    prefix = f"{t[0]}/{netmask_to_prefixlen(t[1])}"
                    routes.append(
                        _route(
                            str(ipaddress.ip_network(prefix, strict=False)),
                            t[6],
                            _vrf_of(title),
                            active="B" in t[8],
                            age=_to_int(t[7]),
                            next_hop=t[2],
                            interface=_route_interface(t[5]),
                            preference=_to_int(t[9]),
                        )
                    )
                elif title.startswith("IPv6 Routing Table") and len(t) >= 9:
                    routes.append(
                        _route(
                            str(ipaddress.ip_network(t[0], strict=False)),
                            t[4],
                            _vrf_of(title),
                            active="B" in t[7],
                            age=_to_int(t[6]),
                            next_hop=t[1],
                            interface=_route_interface(t[3]),
                            preference=_to_int(t[8]),
                        )
                    )
                elif title.startswith("Mgmt IPv4 Route") and len(t) >= 5:
                    routes.append(
                        _route(
                            str(ipaddress.ip_network(t[0], strict=False)),
                            "LOCAL" if t[4] == "LOCAL" else t[4],
                            "MgmtRouter",
                            active=True,
                            next_hop=t[1],
                            interface=_route_interface(t[3]),
                        )
                    )
            except ValueError:
                continue
    return routes


def parse_ipv6_neighbors(output: str) -> List[Dict]:
    """Parse ``show ipv6 neighbor vrfids ...`` (all VRFs).

    Each entry has two lines: ``<address>/  V-10  cpp  LOCAL  REACHABLE  0
    days 00h:00m:00s`` and the MAC address. The interface is the IPv6
    interface (``V-10`` -> ``Vlan10``), otherwise the physical one. The
    switch lists its own addresses too (``LOCAL``); ``LAST UPD`` is not an
    age, so ``age`` is -1. Addresses are compressed.
    """
    entries: List[Dict] = []
    current: Optional[Dict] = None
    for row in table_rows(output):
        match = re.match(r"^([0-9a-fA-F:]+)/\s+(\S+)\s+(\S+)\s+\S+\s+(\S+)", row)
        if match:
            try:
                address = ipaddress.IPv6Address(match.group(1)).compressed
            except ValueError:
                current = None
                continue
            ipv6_intf, phys = match.group(2), match.group(3)
            interface = _route_interface(ipv6_intf) if ipv6_intf not in ("-", "--") else phys
            current = {
                "interface": interface,
                "mac": "",
                "ip": address,
                "age": -1.0,
                "state": match.group(4),
            }
            entries.append(current)
            continue
        mac = re.match(r"^\s+(" + MAC_RE + r")\s*$", row)
        if mac and current is not None:
            current["mac"] = mac.group(1)
    return entries


def parse_ping(output: str, count: int) -> Dict:
    """Parse the output of ``ping``.

    Answers: ``64 bytes from 192.0.2.10: icmp_seq=0. time=45.804 ms``;
    summary ``3 packets transmitted, 3 packets received, 0% packet loss``.
    Without an answer the switch prints ``ping: timeout`` / ``no answer from
    ...``; for a single probe it prints only ``<host> is alive`` (no round
    trip time: -1). ``Unknown Destination`` and CLI errors are errors, and so
    is anything else the switch prints instead of pinging (``Invalid Vlan
    Id.``).
    """
    error = re.search(r"Unknown Destination.*|^\s*% .*|^\s*Error\s*:.*", output, re.M)
    if error:
        return {"error": error.group(0).strip()}
    answers = re.findall(r"bytes from ([0-9a-fA-F:.]+): icmp_seq=\d+\.? time=([\d.]+) ms", output)
    results = []
    for address, rtt in answers:
        try:
            address = ipaddress.ip_address(address).compressed
        except ValueError:
            pass
        results.append({"ip_address": address, "rtt": float(rtt)})
    summary = re.search(r"(\d+) packets transmitted, (\d+) packets received", output)
    alive = re.search(r"^\s*(\S+) is alive", output, re.M)
    if summary:
        sent, received = int(summary.group(1)), int(summary.group(2))
    elif alive:
        sent, received = count, 1
        results = [{"ip_address": alive.group(1), "rtt": -1.0}]
    elif results or re.search(r"ping: timeout|no answer from", output):
        sent, received = count, len(results)
    else:
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        return {"error": lines[-1] if lines else "no output from ping"}
    rtts = [r["rtt"] for r in results if r["rtt"] >= 0]
    avg = sum(rtts) / len(rtts) if rtts else -1.0
    return {
        "success": {
            "probes_sent": sent,
            "packet_loss": sent - received,
            "rtt_min": min(rtts, default=-1.0),
            "rtt_max": max(rtts, default=-1.0),
            "rtt_avg": avg,
            "rtt_stddev": (sum((r - avg) ** 2 for r in rtts) / len(rtts)) ** 0.5 if rtts else -1.0,
            "results": results,
        }
    }


def parse_traceroute(output: str) -> Dict:
    """Parse the output of ``traceroute``.

    One line per hop: `` 1  192.0.2.10  61.469 ms 81.231 ms 76.225 ms`` (an
    address, then its probes; a new address may follow), `` 1  * * *`` for
    probes without an answer (rtt -1, no address). IPv6 addresses are
    compressed. CLI errors are errors.
    """
    error = re.search(r"^\s*% .*|^\s*Error\s*:.*|Unknown Destination.*", output, re.M)
    if error:
        return {"error": error.group(0).strip()}
    hops: Dict[int, Dict] = {}
    for line in output.splitlines():
        match = re.match(r"^\s*(\d+)\s+(.*)$", line)
        if not match or "hops max" in line:
            continue
        tokens = match.group(2).split()
        probes: Dict[int, Dict] = {}
        address = ""
        i = 0
        while i < len(tokens):
            token = tokens[i]
            if token == "*":
                probes[len(probes) + 1] = {"rtt": -1.0, "ip_address": "", "host_name": ""}
            elif i + 1 < len(tokens) and tokens[i + 1] == "ms" and re.fullmatch(r"[\d.]+", token):
                probes[len(probes) + 1] = {
                    "rtt": float(token),
                    "ip_address": address,
                    "host_name": address,
                }
                i += 1
            else:
                try:
                    address = ipaddress.ip_address(token).compressed
                except ValueError:
                    address = token
            i += 1
        if probes:
            hops[int(match.group(1))] = {"probes": probes}
    return {"success": hops}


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
