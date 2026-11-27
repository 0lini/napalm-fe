# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

First release (0.1.0). Requires Python 3.10+, NAPALM 5 and Fabric Engine
9.3.1 or later with a Premier license (OpenAPI). Tested on Fabric Engine 9.4
(GNS3 VM, see `docs/fe.rst`).

### Added

- NAPALM driver `fe` for Extreme Networks Fabric Engine (formerly VOSS):
  `get_network_driver("fe")`. Read-only, and uses only the switch's native
  OpenAPI (HTTPS, token authentication, JSON) - no CLI.
- Getters: `get_facts`, `get_environment` (fans and power supplies),
  `get_interfaces` (ports, MLTs `MLT-1`, VLAN interfaces `Vlan10`, loopbacks
  `Clip1`, `mgmt-oob`; a port without link reports its highest supported
  speed), `get_interfaces_ip`, `get_lldp_neighbors`,
  `get_lldp_neighbors_detail`, `get_arp_table`, `get_mac_address_table`,
  `get_vlans`, `get_ntp_servers`, `get_snmp_information` (with the community
  strings), `get_network_instances`, `get_users`, `get_ipv6_neighbors_table`,
  `get_route_to`, `is_alive`; `ping` and `traceroute` through the API's
  operations. The same interface names in every getter, MAC addresses in
  NAPALM's format.
- Driver `fe_discovery` for NetBox discovery (orb-agent): adds
  `get_interfaces_lag` and `get_interfaces_vlans`. Tested end to end with
  NetBox 4.7, Diode and orb-agent.
- `docs/fe.rst`: caveats in the format of NAPALM's driver docs.
