# napalm-fe

[NAPALM](https://github.com/napalm-automation/napalm) community driver for
**Extreme Networks Fabric Engine** (formerly VOSS, the VSP Operating System
Software). It works with any switch running Fabric Engine; there is no
model-specific code.

The driver uses only the switch's native **OpenAPI** (HTTPS, JSON) - no CLI.
This needs **Fabric Engine 9.3.1 or later with a Premier license** and
`openapi local-mgmt enable` (application mode). Tested (GNS3 VMs): Fabric
Engine 9.3.1 and 9.4. Details in [docs/fe.rst](docs/fe.rst#minimum-version).

The driver is read-only: it has getters, `ping` and `traceroute`, but no
configuration management and no `cli()` (both would need the CLI). Getters
whose data the API does not have (interface counters, BGP, NTP state, the
configuration as text) are not implemented.

> **Status: beta.** The getters are tested against real API responses (see
> `test/unit/mocked_data/`). If a getter fails on your switch, please open an
> issue with the API response (see [Reporting problems](#reporting-problems)).

Caveats and the optional arguments are in [docs/fe.rst](docs/fe.rst) (same
format as NAPALM's driver caveats).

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

## Support matrix

Getters: `get_facts`, `get_environment` (fans and power supplies only),
`get_interfaces` (ports, MLTs and IP interfaces), `get_interfaces_ip`,
`get_lldp_neighbors`, `get_lldp_neighbors_detail`, `get_arp_table`,
`get_mac_address_table`, `get_vlans`, `get_ntp_servers`,
`get_snmp_information`, `get_network_instances`, `get_users`,
`get_ipv6_neighbors_table`, `get_route_to`, `is_alive`; `ping` and
`traceroute`.

Not implemented (no data in the API): `get_interfaces_counters`,
`get_bgp_neighbors`, `get_bgp_neighbors_detail`, `get_bgp_config`,
`get_ntp_stats`, `get_ntp_peers`, `get_optics`, `get_config`, `cli`, and
configuration management (merge, replace, rollback).

**NetBox discovery** (orb-agent): use the driver `fe_discovery`, which adds the
agent's optional `get_interfaces_lag` and `get_interfaces_vlans`. Policy
example and interface type patterns in
[docs/fe.rst](docs/fe.rst#netbox-discovery).

## Reporting problems

Please open an issue with the Fabric Engine release and the API response that
does not fit (the endpoints per getter are listed in
[docs/fe.rst](docs/fe.rst#data-source-per-getter)). Remove anything sensitive
(hostnames, IP addresses, serial numbers, SNMP communities, secrets) first.

## Development

```bash
pip install -e ".[dev]"
pytest --cov                 # unit tests (mocked API responses), coverage >= 85 %
ruff check . && ruff format --check .
mypy src
```

Tests are organised like NAPALM's driver tests:

- `test/unit/test_getters.py` runs NAPALM's getter test suite against mocked
  API responses in `test/unit/mocked_data/<test>/<case>/` (one JSON file per
  request plus `expected_result.json`); all cases are real, anonymised
  responses.
- `test/unit/test_openapi.py`, `test_operations.py` and `test_discovery.py`
  are unit tests for the API session, ping / traceroute / routes and the
  NetBox discovery driver.

Releases: bump `version` in `pyproject.toml`, update `CHANGELOG.md`, push a tag
`v<version>`; the release workflow tests, builds and publishes to PyPI.

## License

Apache 2.0
