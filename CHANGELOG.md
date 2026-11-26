# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

First release (0.1.0). Requires Python 3.10+, NAPALM 5 and Fabric Engine
9.3.1 or later with a Premier license (OpenAPI). Tested on Fabric Engine
9.3.1 and 9.4 (GNS3 VMs, see `docs/fe.rst`).

### Added

- NAPALM driver `fe` for Extreme Networks Fabric Engine (formerly VOSS):
  `get_network_driver("fe")`. Uses only the switch's OpenAPI (HTTPS, token
  authentication): JSON where the API has the data, CLI commands through the
  API's CLI operation for the rest.
- Getters: `get_facts`, `get_environment`, `get_interfaces`,
  `get_interfaces_ip`, `get_interfaces_counters`, `get_lldp_neighbors`,
  `get_lldp_neighbors_detail`, `get_arp_table`, `get_mac_address_table`,
  `get_vlans`, `get_ntp_servers`, `get_snmp_information` (with the
  community strings, which only the API shows), `get_config`
  (with `sanitized`), `cli`, `is_alive`.
- `get_network_instances` (VRFs with their IP interfaces).
- `get_interfaces` lists MLTs (`MLT-1`), VLAN interfaces (`Vlan10`),
  loopbacks (`Clip1`) and `mgmt-oob` besides the ports, like IOS lists
  port-channels and SVIs; the same names in every getter. MAC addresses in
  NAPALM's format.
- `get_users`, `get_ipv6_neighbors_table`, `get_route_to`, `get_ntp_stats`, `get_bgp_neighbors`,
  `get_bgp_neighbors_detail`, `get_bgp_config` (GlobalRouter), `ping` and
  `traceroute` (the API's operations).
- Driver `fe_discovery` for NetBox discovery (orb-agent): adds
  `get_interfaces_lag` and `get_interfaces_vlans`.
- Configuration merge like the IOS driver: `load_merge_candidate`,
  incremental `compare_config`, `commit_config` (saves with `save config`
  unless `save_config=False`), `discard_config`.
- `docs/fe.rst`: caveats in the format of NAPALM's driver docs.
