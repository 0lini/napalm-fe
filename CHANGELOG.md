# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

First release (0.1.0). Requires Python 3.10+ and NAPALM 5.
Tested on Fabric Engine 9.4 (GNS3 VM, see `docs/fe.rst`).

### Added

- NAPALM driver `fe` for Extreme Networks Fabric Engine (formerly VOSS):
  `get_network_driver("fe")`. API only (OpenAPI over HTTPS, no SSH): Fabric
  Engine 9.4.2 or later needs no license (9.3.1 / 9.4.0: Premier license).
- Getters: `get_facts`, `get_environment`, `get_interfaces`,
  `get_interfaces_ip`, `get_interfaces_counters`, `get_lldp_neighbors`,
  `get_lldp_neighbors_detail`, `get_arp_table`, `get_mac_address_table`,
  `get_vlans`, `get_ntp_servers`, `get_snmp_information`, `get_users`,
  `get_network_instances`, `get_ipv6_neighbors_table`, `get_route_to`,
  `get_config` (with `sanitized`), `cli`, `is_alive`. MAC addresses and VLAN IDs are
  formatted like the official drivers (`AC:4D:D9:43:D8:00`, `"10"`).
- Configuration merge like the IOS driver: `load_merge_candidate`,
  incremental `compare_config`, `commit_config` (saves with `save config`
  unless `save_config=False`), `discard_config`. The output of `get_config`
  can be loaded as a candidate.
- A switch can be addressed by name: the driver connects to the name's
  address, because Fabric Engine 9.3.2 / 9.4.0 abort a TLS handshake with SNI;
  with `ssl_verify` the certificate is still checked against the name.
- `docs/fe.rst`: caveats in the format of NAPALM's driver docs.
