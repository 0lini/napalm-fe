Extreme Fabric Engine
---------------------

Caveats of the community drivers for Extreme Networks Fabric Engine
(formerly VOSS): ``fe`` (OpenAPI) and ``fe_ssh`` (SSH, see `SSH driver
(fe_ssh)`_). Both have the same getters, interface names and values where
both transports have the data.


Minimum Version
~~~~~~~~~~~~~~~

``fe``: Fabric Engine 9.3.1 - the driver uses the switch's OpenAPI, which
older releases do not have (9.1 / 9.2: no ``openapi`` command; 9.3.0: refused
for the license of the image). From 9.4.2 the API needs no license; before
that a Premier (or Pilot / Extreme Platform ONE) license. ``fe_ssh``: SSH
access, no license.

Tested: Fabric Engine 9.4.0.0 (GNS3 VMs of Extreme, 2026-12-05): NAPALM's
getter suite against two switches with both drivers, both drivers compared
getter by getter, and the configuration management; hardware not tested.


Prerequisites
_____________

Enable the OpenAPI on the switch (application mode)::

    application
    openapi local-mgmt enable

The server then listens on TCP 9443 (TLS, self-signed certificate). It can
take a few minutes until it answers (``show application openapi``:
``Server State Local Port : Enabled``).

The driver gets a token (``POST /v0/operation/auth-token/:generate``,
valid 24 hours) on ``open()`` and renews it once when it expires. It reads
JSON from the API's GET endpoints, uses its ping / traceroute operations,
and sends ``show`` commands through its CLI operation for what the API has
no endpoint for. Configuration management uses an SSH session, opened on first
use (`Configuration management`_).


Optional arguments
__________________

* :code:`port` - TCP port of the OpenAPI (default: ``9443``).
* :code:`ssl_verify` - Check the TLS certificate: ``True``, ``False`` or the path of a CA bundle (default: ``False``). The OpenAPI server has a certificate of its own, generated when the API is first enabled: self-signed, without the switch's name in it (subject ``CommonNameOrHostname``, no subject alternative name). It never passes the check, and Fabric Engine 9.4.0 has no supported way to give the API another one (the switch's certificate store is not used for it). With a certificate that names the switch (or its address) and is issued by the CA in ``ssl_verify``, the check works; Python 3.13 and later also require the certificate to carry an authority key identifier.
* :code:`ssh_port` (default ``22``) and Netmiko's arguments (``secret``, ``key_file``, ...) - the SSH session of the configuration management.
* the options of the configuration management, see `Configuration management`_.

The driver ``timeout`` (default 60 s) is the timeout of every request.

A switch can be addressed by name. Fabric Engine 9.4.0 ends a TLS handshake
that carries the server name (SNI), which every client sends when it
connects by name; so the driver looks the name up and connects to the
address (the first one that accepts a connection, if the name has several).
With ``ssl_verify`` the certificate is still checked against the name.


Data source per getter
~~~~~~~~~~~~~~~~~~~~~~

================================ ==========================================================
Method                           OpenAPI request (GET unless noted, below ``/rest/openapi``)
================================ ==========================================================
``get_facts``                    ``v0/state/system``, ``v0/configuration/dns``;
                                 ``interface_list`` = the interfaces of ``get_interfaces``
``get_environment``              ``v0/state/system/fans``, ``v0/state/system/power-supplies``
``get_interfaces``               ``v1/state/ports``, ``v0/configuration/ports``,
                                 ``v0/state/lag``, ``v0/configuration/vlan``,
                                 ``v1/state/vlan``, ``v0/configuration/loopback``,
                                 ``v0/configuration/mgmt-interface``,
                                 ``v0/configuration/forwarding``,
                                 ``v0/state/link-flap-detect``,
                                 ``v0/state/capabilities/system/ports``,
                                 ``v0/state/route``
``get_interfaces_ip``            ``v0/configuration/vlan``, ``v0/configuration/loopback``,
                                 ``v0/configuration/mgmt-interface``
``get_lldp_neighbors[_detail]``  ``v0/state/lldp``
``get_arp_table``                ``v0/state/forwarding/ip-arp``, ``v0/configuration/lag``,
                                 ``v0/configuration/vlan`` (``v0/configuration/vrf`` to tell
                                 an unknown VRF from an empty one)
``get_mac_address_table``        ``v0/state/forwarding/mac-fdb``
``get_vlans``                    ``v0/configuration/vlan``, ``v1/state/vlan``
``get_ntp_servers``              ``v0/configuration/ntp``
``get_snmp_information``         ``v0/configuration/snmp``, ``v0/state/system``
``get_network_instances``        ``v0/configuration/vrf`` + the sources of ``get_interfaces_ip``
``get_users``                    ``v0/configuration/accounts``
``get_ipv6_neighbors_table``     ``v0/state/forwarding/ipv6-nd``
``get_route_to``                 ``v0/state/route``
``get_optics``                   ``v1/state/ports``, ``v0/state/transceiver/<port>`` for each
                                 port that takes a transceiver
``ping``                         POST ``v0/operation/system/ping/<type>/host/<host>/:transmit``
``traceroute``                   POST ``v0/operation/system/traceroute/<type>/host/<host>/:transmit``
``is_alive``                     ``v0/state/capabilities/openapi``
================================ ==========================================================

The API has no endpoint for the following (Fabric Engine 9.4 schema 0.2.0,
searched completely; counters and CPU are only in the telemetry the switch
pushes to its own agent). The driver gets them from ``show`` commands
through the API's CLI operation (``POST v0/operation/system/cli``), with the
parsers of ``fe_ssh`` and the same results; no SSH session is needed:

================================ ==========================================================
Method                           CLI commands (through the API)
================================ ==========================================================
``get_environment``              temperature, CPU, memory: ``show sys-info``,
                                 ``show khi performance cpu``, ``... memory``
``get_interfaces_counters``      ``show interfaces gigabitEthernet statistics``,
                                 ``... statistics verbose``, ``... error``
``get_bgp_neighbors``,           ``show ip bgp summary``, ``show ip bgp neighbors``,
``get_bgp_neighbors_detail``     ``... <peer> routes``, ``... <peer> advertised-routes``
``get_bgp_config``               ``show running-config``
``get_ntp_stats``                ``show ntp statistics``
``get_config``                   ``show running-config [verbose]``,
                                 ``show boot config choice``, ``more <file>``
``cli``                          the commands it is given
================================ ==========================================================

What the driver does with an error depends on the HTTP status of the reply:

* 401 - the token expired: the driver gets a new one and sends the request
  again (once).
* 429 - the switch carries out three requests of a client address at a time
  and refuses one more. The driver sends it again with growing pauses until
  ``timeout`` is used up, so parallel sessions (threads or processes) are
  slowed down, not failed.
* any other status - ``OpenApiError`` (a ``CommandErrorException``) with
  ``status``, ``error_code`` and ``message`` of the switch's reply.

``cli()`` returns the output of each command (a CLI error as output; without
the ``Command Execution Time`` banner an SSH session prints). It
refuses commands that ask for a password (``username ...``, ``cli password
...``): the operation cannot answer the prompt, and Fabric Engine 9.4
crashed on one. The operation rejects pipes (``| include``).
:code:`startup_config_file` is the file ``get_config`` returns as
``startup`` (default: the boot configuration).

Not implemented: NTP peers (Fabric Engine has NTP servers only).


Interface names
_______________

The names the switch's CLI uses, the same in every getter:

============== ==============================================================
``1/1``        ports: state, speed and MAC from ``v1/state/ports``, admin state
               and description from ``v0/configuration/ports``; MTU is the
               switch's single MTU (``l2mtu``). A port without link reports
               its highest supported speed (``v0/state/capabilities/system/ports``)
``MLT-1``      MLTs (as in the CLI's ARP / FDB tables): description = MLT name,
               up if a member is up, speed = sum of the members that are up.
               An MLT has no administrative state (``is_enabled`` is always
               true).
``Vlan10``     VLANs with an IP interface: up if the VLAN is up, MTU = the
               VLAN's L3 MTU
``Clip1``      loopbacks (``interface loopback 1``)
``mgmt-oob``   the out-of-band management port's IP interface (speed of the
               management port)
============== ==============================================================

The IP address of a brouter port is reported on the port itself (``1/3``).
A VLAN interface is up if its VLAN is up or if the switch has an active
direct route of the VLAN (a VLAN without ports that reaches the fabric
through an I-SID, such as the vIST VLAN, is ``DOWN`` in the API's VLAN state
while its IP interface is up).
Loopbacks and ``mgmt-oob`` have no operational state in the API: ``is_up``
is their admin state. VLAN interfaces, loopbacks and MLTs have no MAC address
in the API (``""``). ``last_flapped`` is only known for ports whose link
changed since the boot (``v0/state/link-flap-detect``, Unix time, compared
with the ``Date`` header of the reply - the switch's clock); otherwise -1.
MAC addresses are in NAPALM's format (``AC:4D:D9:43:D8:00``).

``get_interfaces_ip`` also lists the dynamic IPv6 link-local addresses and
the management port's link-local IPv4 address (``169.254.0.0/16``), as the
API does. ``get_network_instances`` reports ``GlobalRouter`` as
``DEFAULT_INSTANCE`` and every other VRF (also ``MgmtRouter``) as
``L3VRF``, with the interfaces of ``get_interfaces_ip``; VRF names are lower
case, as the switch stores them, and there is no route distinguisher.


Other getters
_____________

* ``get_environment``: fans and power supplies from the API, with the PSU's
  capacity and output; temperature, CPU and memory from the CLI.
* ``get_optics``: receive and transmit power (dBm) and laser bias current
  (mA) of every transceiver that reports diagnostics, as one channel (index
  0); a direct attach cable without diagnostics and an empty port are not
  listed. The API has the current values only: ``avg``, ``min`` and ``max``
  are -1.0. The per-lane values of a multi-lane transceiver are not read
  (no data from such a transceiver yet). Written from the responses of a
  9.4.2 switch with transceivers, not run live; the tested VM has none.
* ``get_snmp_information`` returns the SNMPv1/v2c community strings in plain
  text, once per context (``public``, ``public::1``, ...).
* ``get_vlans`` also lists the internal VLANs ``show vlan basic`` hides
  (4092 ``Mgmt``, 4094 ``Null``), but not the internal VLAN of a brouter
  port.
* ``get_users``: level ``rwa`` 15, ``rw`` 14, ``l3`` 4, ``l2`` 3, ``l1`` 2,
  ``ro`` 1, a disabled account 0 (NAPALM has no "enabled"). ``password`` is
  the secret as the API returns it: encrypted for the default accounts,
  ``********`` for accounts created later. No SSH keys.
* ``get_route_to`` searches the routing tables of all VRFs (``routing_table``
  is the VRF); without ``longer`` it returns the most specific match of each
  VRF. ``protocol`` is ``connected``, ``static``, ``bgp``, ``ospf``,
  ... No protocol attributes (the API has no BGP path attributes).
* ``get_ipv6_neighbors_table`` lists the switch's own addresses too (as the
  switch does); ``age`` is not reported (-1).
* ``ping``: ``source_interface`` is a port (``1/3``) or a VLAN interface
  (``Vlan10``); ``ttl`` is not supported by the API's operation
  (``NotImplementedError`` unless left at its default). ``size`` must be
  28 - 9216. VRF names are sent in lower case. ``ping`` and ``traceroute``
  return the switch's message as ``error`` when it refuses the request (HTTP
  400 / 404 / 422: ``VRF does not exist``, ``Failed to resolve host ...``) and
  for a timeout; any other error status is raised. A ping without any
  answer has the round trip times -1.
* ``traceroute``: the switch answers when it is done. Without a reply from
  the destination that is ``3 * timeout`` seconds per hop up to ``ttl`` -
  25 minutes with NAPALM's defaults (``ttl=255``, ``timeout=2``); pass a
  smaller ``ttl`` (30 hops: 3 minutes). The driver waits that long.
* ``is_alive`` sends one small GET (``v0/state/capabilities/openapi``).


SSH driver (fe_ssh)
~~~~~~~~~~~~~~~~~~~

``get_network_driver("fe_ssh")``: Netmiko (device type ``extreme_vsp``), the
CLI's ``show`` commands in privileged EXEC mode; configuration management as
in ``fe`` (`Configuration management`_). ``cli()`` returns the output of the
commands it is given (CLI errors as output, not raised). A getter raises ``CommandErrorException`` when
the CLI rejects its command (e.g. ``get_arp_table(vrf=...)`` for an unknown
VRF).

Optional arguments: Netmiko's (``port`` - default 22 -, ``secret``,
``key_file``, ``ssh_config_file``, ...) and :code:`startup_config_file` - the
file ``get_config`` returns as ``startup`` (default: the boot configuration,
see ``get_config`` below).
The driver ``timeout`` (default 60 s) is the read timeout of every command.

================================ ==========================================================
Method                           CLI commands
================================ ==========================================================
``get_facts``                    ``show sys-info``, ``show ip dns``; ``interface_list`` =
                                 the interfaces of ``get_interfaces``
``get_environment``              ``show sys-info``, ``show khi performance cpu``,
                                 ``show khi performance memory``
``get_interfaces``               ``show interfaces gigabitEthernet``, ``show mlt``,
                                 ``show vlan advance``, ``show interfaces mgmt``,
                                 ``show ip interface vrfids 0-512``
``get_interfaces_ip``            ``show ip interface vrfids 0-512``,
                                 ``show ipv6 address interface vrfids 0-512``
``get_interfaces_counters``      ``show interfaces gigabitEthernet statistics``,
                                 ``... statistics verbose``, ``... error``
``get_lldp_neighbors[_detail]``  ``show lldp neighbor``
``get_arp_table``                ``show ip arp [vrf <vrf>]``
``get_mac_address_table``        ``show vlan mac-address-entry``
``get_vlans``                    ``show vlan basic``, ``show vlan members``, ``show mlt``
``get_ntp_servers``              ``show ntp server``
``get_ntp_stats``                ``show ntp statistics``
``get_snmp_information``         ``show sys-info``
``get_network_instances``        ``show ip vrf``, ``show ip interface vrfids 0-512``
``get_users``                    ``show cli username``
``get_ipv6_neighbors_table``     ``show ipv6 neighbor vrfids 0-512``
``get_route_to``                 ``show ip route vrfids 0-512``,
                                 ``show ipv6 route vrfids 0-512``, ``show mgmt ip route``
``get_bgp_neighbors[_detail]``   ``show ip bgp summary``, ``show ip bgp neighbors``,
                                 ``show ip bgp neighbors <ip> routes|advertised-routes``
``get_bgp_config``               ``show running-config``
``get_config``                   ``show running-config [verbose]``,
                                 ``show boot config choice``, ``more <file>``
``get_interfaces_lag``           ``show mlt``
``get_interfaces_vlans``         ``show interfaces gigabitEthernet``, ``show mlt``,
                                 ``show ip interface vrfids 0-512``
``ping``                         ``ping <dest> datasize <size> count <count> -t <timeout>
                                 [vrf <vrf>] [source <ip> | interface ...]``
``traceroute``                   ``traceroute <dest> -m <ttl> -w <timeout> [vrf <vrf>]
                                 [source <ip>]``
``is_alive``                     (the SSH transport's state)
================================ ==========================================================

Differences from ``fe``, because the CLI shows other data than the API:

* ``get_environment``: fans and power supplies with the names the CLI shows
  (``Tray 1 Fan 1``, ``Ps#1``) and without PSU capacity / output (-1).
  Temperature sensors without a description are ``Sensor <n>``; CPU is the
  current utilization per slot, memory in bytes, summed over all slots
  (``available_ram`` is the total) - these are the same in ``fe``.
* ``get_interfaces``: ``last_flapped`` is the time since the port's last
  state change (``Port State`` of ``show interfaces gigabitEthernet``; at
  boot for a port that never changed since), measured with the switch's clock
  (``Command Execution Time``). A port without link reports its highest
  advertised speed, or its configured speed without advertisements. VLAN
  interfaces and ``mgmt-oob`` have their MAC address, ``mgmt-oob`` its MTU but
  no speed; VLAN interfaces have no MTU in the CLI (-1). An MLT has the ports'
  (system) MTU.
* ``get_interfaces_ip``: no link-local addresses of ``mgmt-oob``.
* ``get_vlans``: without the internal VLANs the CLI hides (4092, 4094), and
  without an LACP MLT that has no active link (``show mlt`` lists no members
  for it).
* ``get_snmp_information``: no communities (the CLI never shows them).
* ``get_users``: no passwords.
* ``get_route_to``: the management routes (``MgmtRouter``) have no age and
  preference (-1).
* ``get_bgp_*``: the GlobalRouter only (``global``); no neighbor description,
  no received prefixes (-1).
* ``get_mac_address_table``: without the entries of a brouter port's internal
  VLAN - the switch's own MAC and the neighbour's (not in ``show vlan
  mac-address-entry``).
* ``get_config``: ``startup`` is the configuration the switch boots with: the
  primary ``config-file`` of ``boot config choice``, or its
  ``backup-config-file`` if the switch cannot read the first (the order the
  switch tries them); ``""`` if neither exists. The banner and timestamps are
  removed; ``sanitized`` masks
  SNMP communities, keys, secrets and passwords. No candidate configuration.
* ``ping``: for a single probe the switch only says ``is alive`` (no round
  trip time: -1). In a VRF the switch wants a ``source``.
* ``traceroute``: as with ``fe`` the driver waits for every hop that was
  asked for; a traceroute that still does not end is stopped (Ctrl-C) and
  returned as ``error``.
* ``get_interfaces_vlans``: ``show mlt`` has no untagged VLAN for an MLT.
* ``get_optics`` is not implemented and ``get_modules`` has no transceivers
  (no CLI output of a switch with transceivers yet).


Configuration management
~~~~~~~~~~~~~~~~~~~~~~~~

Both drivers, over SSH (``fe`` opens the session on first use; SCP for the
upload). Files in ``dest_file_system`` (default ``/intflash``):
``candidate_cfg`` (``napalm_candidate.cfg``) and ``rollback_cfg``
(``napalm_rollback.cfg``). Every commit first saves the running
configuration to ``rollback_cfg``.

Options: :code:`allow_reboot` (default ``False``) - replace, ``rollback()``
and ``revert_in`` reboot the switch and are refused without it;
:code:`save_config` (``True``) - save after a merge; :code:`reboot_timeout`
(1200 s) - how long to wait for the switch after a reboot.

* **Merge** (``load_merge_candidate``): the lines that change something
  (what ``compare_config`` shows) are sent in configuration mode - Fabric
  Engine rejects some lines that are already configured (``ip vrf test vrfid
  1``: ``Error: VRF ID already exists``). The lines around a complete
  configuration (``enable``, ``config terminal``, ``end``) are dropped, so
  the output of ``get_config`` can be loaded. The first line the switch
  rejects stops the merge
  (``MergeConfigException`` with the switch's message, e.g. ``Error: The
  specified Vlan name has been used.``); the lines before it stay applied
  (not saved). ``compare_config`` shows only lines that would change
  something. Lines that ask for a password (``username ...``, ``cli password
  ...``) are refused.
* **Replace** (``load_replace_candidate``): the file is uploaded with SCP
  (checked by size and MD5); ``config terminal`` / ``end`` are added if
  missing. ``commit_config`` sets ``boot config choice primary config-file``
  to the candidate and ``backup-config-file`` to ``rollback_cfg``, reboots
  (``reset -y``) and waits for the switch. Fabric Engine checks the whole
  file before it applies it: a candidate with an error is not applied at
  all, the switch boots the backup file instead. The driver reads from the
  log which file the switch booted (``Booted with PRIMARY [BACKUP] boot
  config source``), sets the boot config choice back and saves the new
  running configuration to the primary config file - or raises
  ``ReplaceConfigException`` if the candidate was not booted (the switch then
  runs the configuration from before the commit). A rejected candidate stays
  on the switch until ``discard_config()``.
* **rollback()**: boots ``rollback_cfg`` the same way and saves it.
* **Commit confirm** (``revert_in``, whole minutes, up to 9 days 23:59):
  the configuration before the commit is saved to the primary config file
  and ``reset -in`` is scheduled - for a replace after the reboot into the
  candidate. Unless ``confirm_commit()`` cancels it in time the switch
  reboots into that saved configuration. ``has_pending_commit()`` reads the
  log (scheduled / cancelled reset, system boot), so it also sees a commit of
  another session; ``rollback()`` while a commit is pending reverts now.

After a reboot ``fe``'s OpenAPI answers a few minutes later than SSH; the
driver waits up to 10 minutes for it. A candidate that cuts off the
management access still boots - the boot config choice only falls back for
a file the switch rejects; with ``revert_in`` the reset is only scheduled
once the driver reached the switch again after the reboot.

Tested on the Fabric Engine 9.4 VM (2026-12-05), through both drivers:
merge, a rejected merge line, replace, a candidate with an invalid line
(fallback), ``rollback()``, an expired ``revert_in``, a confirmed one
(replace) and ``rollback()`` while a commit is pending.


NetBox discovery
~~~~~~~~~~~~~~~~

NetBox Labs' discovery agent (orb-agent, ``device_discovery`` backend) finds
installed NAPALM community drivers; use the driver ``fe`` or ``fe_ssh``. Besides
NAPALM's getters it calls optional ones when a driver has them, and both
drivers have these three:

* ``get_interfaces_lag()`` - ``{"1/1": "MLT-1", ...}`` (``v0/state/lag``)
* ``get_interfaces_vlans()`` - 802.1Q mode per port / MLT:
  ``{"1/5": {"mode": "access", "tagged": [], "untagged": 10}, "MLT-1":
  {"mode": "trunk", "tagged": [10, 20], "untagged": None}, "1/3": {"mode":
  "routed", ...}}`` (``v0/configuration/vlan/interfaces``, brouter ports from
  ``v0/configuration/vlan/ports``). A trunk's untagged VLAN is the port's
  default VLAN if it is sent untagged (``untag-port-default-vlan``).
  Members of an MLT are not listed.
* ``get_modules()`` - the installed power supplies as module bays ``Ps#1``,
  ``Ps#2`` with their model and serial number (``v0/state/system/power-supplies``;
  ``fe_ssh``: ``show sys-info``); set ``discover_modules`` in the policy.
  ``fe`` adds one bay per transceiver, named like its port (``1/25``), with
  the part number as model, the vendor's serial number, type ``transceiver``
  and vendor, speed and type as description (``v0/state/transceiver/<port>``),
  and names the port as the bay's interface, so that NetBox links the
  interface to its transceiver. The agent only takes transceivers with
  ``discover_modules: full`` (``linecards`` leaves them out). A built-in power supply reports no model
  and is not listed. Fans are not listed (the switch reports no
  model for them); uplink modules are not implemented (no data from the
  tested VM).

* ``get_chassis_members()`` - the switch's own entry in its vIST pair, or
  ``None`` without a vIST peer: ``{"name": "vist-0c55.3799.0084-0c88.f990.0084",
  "domain": None, "members": [{"id": 2, "serial": ..., "model": ..., "role":
  "member", "priority": None, "mac": ..., "state": "up"}], "peer": {"address":
  ..., "system_id": ..., "vlan": ...}}`` (``v0/state/mlag/peers``,
  ``v0/state/system``; ``fe_ssh``: ``show virtual-ist``, ``show isis spbm``,
  ``show isis``, ``show sys-info``). The two switches of a pair are managed
  and discovered separately and know each other only by IS-IS system ID and
  address, so each reports itself: ``name`` is the two system IDs in
  ascending order (the same on both), ``id`` is 1 on the split-BEB primary
  and 2 on the secondary, ``state`` the state of the IST.

  The released agent only builds a virtual chassis from a stack (two or more
  members behind one address) and ignores this single-member form. With the
  agent change "virtual chassis membership for separately managed pairs"
  both switches join one NetBox virtual chassis named ``name``, at position
  ``id``, and keep their own names and interfaces. A switch whose vIST was
  removed returns ``None``; the agent then leaves its device in the virtual
  chassis (remove it in NetBox by hand).

Enable ``discover_vrfs`` for the VRFs (``get_network_instances``). NetBox
only accepts a LAG member if the aggregate has the type ``lag``; the agent's
built-in name patterns do not know Fabric Engine's names, so add them to the
policy::

    policies:
      device_discovery:
        fabric_engine:
          config:
            defaults:
              site: DC1
              device:
                platform: Fabric Engine
              interface_patterns:
                - match: "^MLT-\\d+$"
                  type: lag
                - match: "^(Clip\\d+|Vlan\\d+)$"
                  type: virtual
            options:
              discover_vrfs: true
          scope:
            - driver: fe
              hostname: 192.0.2.10
              username: rwa
              password: ${FE_PASSWORD}

Ports are typed by their speed (``get_interfaces``; a port without link by its
highest supported speed). Both drivers return the configuration for
``capture_running_config``.

Platform: orb-agent names it ``<DRIVER> <os_version>`` (``FE 9.4.0.0``,
``FE_SSH 9.4.0.0``, one platform per release); a driver cannot choose this name. Set
``defaults.device.platform: Fabric Engine`` (as above) for one platform
``Fabric Engine`` for all switches; the software version stays on the device.

Tested with ``fe`` (2026-11, Fabric Engine 9.4 VM): NetBox 4.7 with the Diode NetBox plugin
1.17, Diode server and orb-agent (``netboxlabs/orb-agent`` with napalm-fe
installed). One run created the device (type, manufacturer, serial), all
interfaces with type, speed, MTU, MAC address, description, LAG membership and
802.1Q mode / VLANs, the IP addresses on their interfaces, the VRFs, VLANs and
prefixes.


Known gotchas
_____________

* VRF names are stored in lower case (``ip vrf TEST`` becomes ``test``); the
  API's operations only accept the lower case name, and both drivers send it
  so (``ping`` / ``traceroute``).
* API responses contain secrets (SNMP communities, encrypted account
  secrets); error bodies contain the decoded token (``debugLog``), which the
  driver never passes on.
* Values the switch does not report are ``-1`` / ``-1.0`` / ``""``, never
  guessed (NAPALM convention).
