# napalm-fe

[NAPALM](https://github.com/napalm-automation/napalm) community driver for
**Extreme Networks Fabric Engine** (formerly VOSS, the VSP Operating System
Software). It works with any switch running Fabric Engine; there is no
model-specific code.

The driver `fe` uses the switch's native **OpenAPI** (HTTPS): JSON from its
endpoints, and its CLI operation for what it has no endpoint for (counters,
CPU / memory / temperature, BGP, NTP state, the configuration as text). It
needs Fabric Engine 9.3.1 or later with `openapi local-mgmt enable`; before
9.4.2 a **Premier license**.

A switch can be addressed by name or address. The driver only reads: it has
no configuration management and opens no SSH session. Tested on Fabric Engine
9.4.0.0 (GNS3 VMs). Details in [docs/fe.rst](docs/fe.rst).

> **Status: beta.** The getters are tested against real API responses and CLI
> output (see `test/unit/mocked_data/`). If a
> getter fails on your switch, please open an issue with the response (see
> [Reporting problems](#reporting-problems)).

Caveats and the optional arguments are in [docs/fe.rst](docs/fe.rst).

## Installation

```bash
pip install napalm-fe
```

Requires Python 3.10+ and NAPALM 5.1 or later.

## Usage

```python
from napalm import get_network_driver

driver = get_network_driver("fe")
with driver("192.0.2.10", "admin", "secret") as device:
    print(device.get_facts())
    print(device.get_lldp_neighbors())
    print(device.ping("192.0.2.1"))
```

Optional arguments (details in [docs/fe.rst](docs/fe.rst#optional-arguments)):

| Argument     | Default | Description |
|--------------|---------|-------------|
| `port`       | `9443`  | TCP port of the OpenAPI |
| `ssl_verify` | `False` | Check the TLS certificate (`True` or a CA bundle path) |
| `cvid_vlans` | `False` | Report the C-VIDs of switched UNIs as VLANs (for a fabric where a C-VID means the same I-SID on every switch) |
| `startup_config_file` | the boot config (`boot config choice`) | File `get_config` returns as `startup` |

## Support matrix

Getters: `get_facts`, `get_environment`, `get_interfaces` (ports, MLTs
and IP interfaces), `get_interfaces_ip`, `get_interfaces_counters`,
`get_lldp_neighbors`, `get_lldp_neighbors_detail`, `get_arp_table`,
`get_mac_address_table`, `get_vlans`, `get_ntp_servers`, `get_ntp_peers`
(always empty: Fabric Engine has NTP servers only), `get_ntp_stats`,
`get_snmp_information`, `get_network_instances`, `get_users`,
`get_ipv6_neighbors_table`, `get_route_to`, `get_bgp_neighbors`,
`get_bgp_neighbors_detail`, `get_bgp_config` (GlobalRouter), `get_optics`,
`get_config`, `cli`, `is_alive`; `ping` and `traceroute`.

Not implemented: configuration management (`load_merge_candidate`,
`load_replace_candidate`, `commit_config`, `rollback`, ...), probes,
firewall policies.

**NetBox discovery** (orb-agent and Diode): the driver also has the agent's
optional `get_interfaces_lag`, `get_interfaces_vlans`, `get_modules` (power
supplies and transceivers, with the airflow of the switch and of each power
supply) and `get_chassis_members` (the vIST pair as a virtual chassis).
Airflow and the vIST pair need agent changes, see the docs. Tested with
NetBox 4.7 and Diode. Policy example and interface type patterns
in [docs/fe.rst](docs/fe.rst#netbox-discovery).

## Reporting problems

Please open an issue with the Fabric Engine release and the API response or
CLI output that does not fit (the endpoints and commands per getter are listed
in [docs/fe.rst](docs/fe.rst#data-source-per-getter)). Remove anything sensitive
(hostnames, IP addresses, serial numbers, SNMP communities, secrets) first.

## Development

```bash
uv sync --locked --all-extras    # the versions of uv.lock, as CI
uv run pytest --cov              # unit tests (mocked API / CLI responses), coverage >= 85 %
uv run ruff check . && uv run ruff format --check .
uv run mypy src
```

Without [uv](https://docs.astral.sh/uv/): `pip install -e ".[dev]"` and the
same commands without `uv run` (the newest versions instead of the locked
ones). See [CONTRIBUTING.md](CONTRIBUTING.md).

Tests:

- `test/unit/test_getters.py` runs NAPALM's getter test suite against
  mocked responses in `test/unit/mocked_data/<test>/<case>/` (one JSON file
  per API request or one text file per CLI command, plus
  `expected_result.json`); all cases are real, anonymised responses.
- `test_replay.py` runs the same suite with the real driver against a local
  HTTPS server that replays those responses as the switch sends them, and
  refuses every request that is not a read.
- `test_openapi.py`, `test_operations.py`, `test_cli_getters.py` and
  `test_discovery.py` are unit tests for the transport, ping / traceroute /
  routes, the getters that read CLI text and the NetBox discovery getters.

Releases: bump `version` in `pyproject.toml`, update `CHANGELOG.md`, push a tag
`v<version>`; the release workflow tests, builds and publishes to PyPI.

## License

Apache 2.0
