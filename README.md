# napalm-fe

[NAPALM](https://github.com/napalm-automation/napalm) community driver for
**Extreme Networks Fabric Engine** (formerly VOSS, the VSP Operating System
Software). It works with any switch running Fabric Engine; there is no
model-specific code.

Two drivers, one per transport, with the same getters, interface names and
values where both have the data:

| Driver   | Transport | Needs |
|----------|-----------|-------|
| `fe`     | the switch's native **OpenAPI** (HTTPS; JSON, and its CLI operation for what it has no endpoint for) | Fabric Engine 9.3.1 or later, `openapi local-mgmt enable`; before 9.4.2 a **Premier license** |
| `fe_ssh` | **SSH** (Netmiko, CLI `show` commands) | SSH access; no license |

A switch can be addressed by name or address. Both drivers have every
getter; `fe` reads counters, CPU / memory / temperature, BGP, NTP state and
the configuration as text through the API's CLI operation, without an SSH
session. Only `fe` has what only the API shows: SNMP community strings, the
encrypted account secrets, PSU capacity and output. Both have **configuration management**
(merge, replace, rollback, commit confirm) over SSH - `fe` opens an SSH
session for it. Tested on Fabric Engine 9.4.0.0 (GNS3 VMs), both drivers.
Details in [docs/fe.rst](docs/fe.rst).

> **Status: beta.** The getters are tested against real API responses and CLI
> output (see `test/unit/mocked_data/` and `test/ssh/mocked_data/`). If a
> getter fails on your switch, please open an issue with the response (see
> [Reporting problems](#reporting-problems)).

Caveats and the optional arguments are in [docs/fe.rst](docs/fe.rst).

## Installation

```bash
pip install napalm-fe
```

Requires Python 3.10+ and NAPALM 5.

## Usage

```python
from napalm import get_network_driver

driver = get_network_driver("fe")  # OpenAPI; "fe_ssh" for SSH
with driver("192.0.2.10", "admin", "secret") as device:
    print(device.get_facts())
    print(device.get_lldp_neighbors())
    print(device.ping("192.0.2.1"))
```

Optional arguments (details in [docs/fe.rst](docs/fe.rst#optional-arguments)):

| Driver   | Argument     | Default | Description |
|----------|--------------|---------|-------------|
| `fe`     | `port`       | `9443`  | TCP port of the OpenAPI |
| `fe`     | `ssl_verify` | `False` | Check the TLS certificate (`True` or a CA bundle path) |
| `fe_ssh` | `port`, `secret`, `key_file`, ... | `22` | Netmiko's arguments |
| `fe_ssh` | `startup_config_file` | the boot config (`boot config choice`) | File `get_config` returns as `startup` |
| `fe`     | `ssh_port`, `secret`, `key_file`, ... | `22` | SSH session of the configuration management |
| both     | `allow_reboot` | `False` | Allow replace, `rollback()` and `revert_in` (they reboot) |
| both     | `save_config` | `True` | Save after a merge |
| both     | `reboot_timeout` | `1200` | Seconds to wait for the switch after a reboot |
| both     | `candidate_cfg`, `rollback_cfg` | `napalm_candidate.cfg`, `napalm_rollback.cfg` | Files in `dest_file_system` (`/intflash`) |

## Support matrix

Both drivers: `get_facts`, `get_environment`, `get_interfaces` (ports, MLTs
and IP interfaces), `get_interfaces_ip`, `get_interfaces_counters`,
`get_lldp_neighbors`, `get_lldp_neighbors_detail`, `get_arp_table`,
`get_mac_address_table`, `get_vlans`, `get_ntp_servers`, `get_ntp_stats`,
`get_snmp_information`, `get_network_instances`, `get_users`,
`get_ipv6_neighbors_table`, `get_route_to`, `get_bgp_neighbors`,
`get_bgp_neighbors_detail`, `get_bgp_config` (GlobalRouter), `get_config`,
`cli`, `is_alive`; `ping` and `traceroute`.

Configuration management (both): `load_merge_candidate`,
`load_replace_candidate`, `compare_config`, `commit_config` (with
`revert_in`), `confirm_commit`, `has_pending_commit`, `discard_config`,
`rollback`. A replace reboots the switch (Fabric Engine cannot replace the
running configuration) and needs `allow_reboot=True`:

```python
with driver("192.0.2.10", "admin", "secret", optional_args={"allow_reboot": True}) as device:
    device.load_replace_candidate(filename="new.cfg")  # SCP upload
    print(device.compare_config())
    device.commit_config()  # boots the candidate, waits, saves it
```

The candidate becomes the primary boot configuration and the configuration
before the commit the backup, so a candidate the switch rejects falls back to
the old configuration (the driver raises `ReplaceConfigException`). Details in
[docs/fe.rst](docs/fe.rst#configuration-management).

Not implemented: `get_ntp_peers` (Fabric Engine has NTP servers only),
probes, firewall policies; `get_optics` only in `fe`.

**NetBox discovery** (orb-agent and Diode): both drivers also have the agent's
optional `get_interfaces_lag`, `get_interfaces_vlans`, `get_modules` (power
supplies; `fe` also transceivers) and `get_chassis_members` (the vIST pair as a virtual chassis; needs
an agent change, see the docs). Tested with NetBox 4.7 and Diode (`fe`). Policy example and interface type patterns
in [docs/fe.rst](docs/fe.rst#netbox-discovery).

## Reporting problems

Please open an issue with the Fabric Engine release and the API response or
CLI output that does not fit (the endpoints and commands per getter are listed
in [docs/fe.rst](docs/fe.rst#data-source-per-getter)). Remove anything sensitive
(hostnames, IP addresses, serial numbers, SNMP communities, secrets) first.

## Development

```bash
pip install -e ".[dev]"
pytest --cov                 # unit tests (mocked API / CLI responses), coverage >= 85 %
ruff check . && ruff format --check .
mypy src
```

Tests:

- `test/unit/test_getters.py` (`fe`) and `test/ssh/test_getters.py`
  (`fe_ssh`) run NAPALM's getter test suite against mocked responses in
  `test/<unit|ssh>/mocked_data/<test>/<case>/` (one JSON file per API request
  or one text file per CLI command, plus `expected_result.json`); all cases
  are real, anonymised responses.
- `test_openapi.py`, `test_operations.py`, `test_discovery.py`,
  `test_config.py` and `test_file_transfer.py` are unit tests for the
  transports, ping / traceroute / routes, the NetBox discovery getters and the
  configuration management (a fake CLI session with the switch's real
  answers).

Releases: bump `version` in `pyproject.toml`, update `CHANGELOG.md`, push a tag
`v<version>`; the release workflow tests, builds and publishes to PyPI.

## License

Apache 2.0
