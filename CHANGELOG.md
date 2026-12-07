# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

First release (0.1.0). Requires Python 3.10+ and NAPALM 5; `fe` needs Fabric
Engine 9.3.1 or later (OpenAPI; before 9.4.2 with a Premier license), `fe_ssh`
SSH access.
Tested on Fabric Engine 9.4.0.0 (GNS3 VMs, see `docs/fe.rst`).

### Added

- NAPALM driver `fe` for Extreme Networks Fabric Engine (formerly VOSS):
  `get_network_driver("fe")`. The getters use the switch's native OpenAPI
  (HTTPS, token authentication, JSON). What the API has no endpoint for -
  `get_interfaces_counters`, temperature / CPU / memory in
  `get_environment`, the BGP getters, `get_ntp_stats`, `get_config` and
  `cli()` - goes through the API's CLI operation, without an SSH session.
- NAPALM driver `fe_ssh`: the same getters over SSH (Netmiko, CLI `show`
  commands), with the same interface names and values where the CLI has
  the data.
- Configuration management in both drivers (over SSH; `fe` opens the
  session on first use): merge, replace (SCP upload; the candidate becomes
  the primary boot configuration with the configuration before the commit as
  backup, the switch reboots, the driver waits and checks which file was
  booted), `rollback()`, commit confirm (`revert_in`, `confirm_commit`,
  `has_pending_commit`). Rebooting needs `allow_reboot=True`.
- Getters: `get_facts`, `get_environment` (fans and power supplies),
  `get_interfaces` (ports, MLTs `MLT-1`, VLAN interfaces `Vlan10`, loopbacks
  `Clip1`, `mgmt-oob`; a port without link reports its highest supported
  speed), `get_interfaces_ip`, `get_lldp_neighbors`,
  `get_lldp_neighbors_detail`, `get_arp_table`, `get_mac_address_table`,
  `get_vlans` (keyed by the VLAN ID as a string), `get_ntp_servers`,
  `get_snmp_information` (with the community strings),
  `get_network_instances`, `get_users`, `get_ipv6_neighbors_table`,
  `get_route_to`, `is_alive`; `ping` (with `source_interface`) and
  `traceroute` through the API's operations. The same interface names in
  every getter, MAC addresses in NAPALM's format.
- A switch can be addressed by name: `fe` connects to the name's address,
  because Fabric Engine 9.4.0 ends a TLS handshake with SNI; with
  `ssl_verify` the certificate is still checked against the name.
- A merge sends only the lines that change something (what `compare_config`
  shows): Fabric Engine rejects some lines that are already configured. The
  output of `get_config` can be loaded as a merge candidate.
- NetBox discovery (orb-agent): `get_interfaces_lag`,
  `get_interfaces_vlans`, `get_modules` (power supplies) and
  `get_chassis_members` (the switch's entry in its vIST pair), in both
  drivers. Tested end to end with
  NetBox 4.7, Diode and orb-agent.
- `fe`: `get_optics` (receive / transmit power and laser bias current of
  transceivers with diagnostics) and transceivers as module bays in
  `get_modules`, from the API's transceiver state. Not yet run against a
  switch with transceivers.
- `docs/fe.rst`: caveats in the format of NAPALM's driver docs.
