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

A switch can be addressed by name or address. **Configuration management**
(merge, replace, rollback, commit confirm) works over SSH - the driver opens
an SSH session for it. Tested on Fabric Engine 9.4.0.0 (GNS3 VMs). Details in
[docs/fe.rst](docs/fe.rst).

> **Status: beta.** The getters are tested against real API responses and CLI
> output (see `test/unit/mocked_data/`). If a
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
| `startup_config_file` | the boot config (`boot config choice`) | File `get_config` returns as `startup` |
| `ssh_port`, `secret`, `key_file`, ... | `22` | SSH session of the configuration management |
| `allow_reboot` | `False` | Allow replace, `rollback()` and `revert_in` (they reboot) |
| `save_config` | `True` | Save after a merge |
| `reboot_timeout` | `1200` | Seconds to wait for the switch after a reboot |
| `candidate_cfg`, `rollback_cfg` | `napalm_candidate.cfg`, `napalm_rollback.cfg` | Files in `dest_file_system` (`/intflash`) |

## Support matrix

Getters: `get_facts`, `get_environment`, `get_interfaces` (ports, MLTs
and IP interfaces), `get_interfaces_ip`, `get_interfaces_counters`,
`get_lldp_neighbors`, `get_lldp_neighbors_detail`, `get_arp_table`,
`get_mac_address_table`, `get_vlans`, `get_ntp_servers`, `get_ntp_stats`,
`get_snmp_information`, `get_network_instances`, `get_users`,
`get_ipv6_neighbors_table`, `get_route_to`, `get_bgp_neighbors`,
`get_bgp_neighbors_detail`, `get_bgp_config` (GlobalRouter), `get_optics`,
`get_config`, `cli`, `is_alive`; `ping` and `traceroute`.

Configuration management: `load_merge_candidate`,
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
probes, firewall policies.

**NetBox discovery** (orb-agent and Diode): the driver also has the agent's
optional `get_interfaces_lag`, `get_interfaces_vlans`, `get_modules` (power
supplies and transceivers, with the airflow of the switch and of each power
supply), `get_chassis_members` (the vIST pair as a virtual chassis) and
`get_l2vpns` (the I-SIDs with their VLAN or their switched / transparent UNI
ports, as NetBox L2VPNs of type SPB terminated on the VLAN or the interface). Airflow, the vIST pair and L2VPNs need agent
changes, see the docs. Tested with
NetBox 4.7 and Diode. Policy example and interface type patterns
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

- `test/unit/test_getters.py` runs NAPALM's getter test suite against
  mocked responses in `test/unit/mocked_data/<test>/<case>/` (one JSON file
  per API request or one text file per CLI command, plus
  `expected_result.json`); all cases are real, anonymised responses.
- `test_openapi.py`, `test_operations.py`, `test_discovery.py`,
  `test_config.py` and `test_file_transfer.py` are unit tests for the
  transports, ping / traceroute / routes, the NetBox discovery getters and the
  configuration management (a fake CLI session with the switch's real
  answers).

Releases: bump `version` in `pyproject.toml`, update `CHANGELOG.md`, push a tag
`v<version>`; the release workflow tests, builds and publishes to PyPI.

## License

Apache 2.0
