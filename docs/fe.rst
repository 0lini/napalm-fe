Extreme Fabric Engine
---------------------

Caveats of the ``fe`` community driver for Extreme Networks Fabric
Engine (formerly VOSS), in the format of NAPALM's driver caveats
(``docs/support/<driver>.rst``).


Minimum Version
~~~~~~~~~~~~~~~

Fabric Engine 9.3.1 with a Premier (or Pilot / Extreme Platform ONE)
license: the driver uses only the switch's OpenAPI, which older releases
do not have (9.1 / 9.2: no ``openapi`` command; 9.3.0: refused for the
license of the image).

Tested releases (GNS3 VMs of Extreme, 2026-11; hardware not tested):

=================== ======================== =========================
Release             NAPALM getter suite      config tests
=================== ======================== =========================
Fabric Engine 9.3.1 pass                     pass
Fabric Engine 9.4   pass                     pass
=================== ======================== =========================


Prerequisites
_____________

Enable the OpenAPI on the switch (application mode)::

    application
    openapi local-mgmt enable

The server then listens on TCP 9443 (TLS, self-signed certificate). It can
take a few minutes until it answers (``show application openapi``:
``Server State Local Port : Enabled``).

The driver gets a token (``POST /v0/operation/auth-token/:generate``,
valid 24 hours) on ``open()`` and renews it once when it expires. Getters
whose data the API returns completely read its JSON; all others, ``cli()``
and configuration changes run CLI commands through the API's CLI operation
(``POST /v0/operation/system/cli``). It returns the same text as the CLI
and starts every request in privileged EXEC mode.


Optional arguments
__________________

* :code:`port` - TCP port of the OpenAPI (default: ``9443``).
* :code:`ssl_verify` - Check the TLS certificate: ``True``, ``False`` or the path of a CA bundle (default: ``False``, like NX-API).
* :code:`save_config` - Run ``save config`` after a successful commit (default: ``True``).
* :code:`startup_config_file` - File returned as ``startup`` by ``get_config()`` (default: ``/intflash/config.cfg``).

The driver ``timeout`` (default 60 s) is the timeout of every request.


Data source per getter
~~~~~~~~~~~~~~~~~~~~~~

============================== ==========================================================
Method                         OpenAPI request (GET) / CLI commands (CLI operation)
============================== ==========================================================
``get_facts``                  ``v0/state/system``, ``v0/configuration/dns``;
                               ``interface_list`` = the interfaces of ``get_interfaces``
``get_environment``            CLI: ``show sys-info``, ``show khi performance cpu|memory``
``get_interfaces``             CLI: ``show interfaces gigabitEthernet``, ``show clock``,
                               ``show mlt``, ``show ip interface vrfids 0-512``,
                               ``show vlan advance``, ``show interfaces mgmt``
``get_interfaces_ip``          CLI: ``show ip interface vrfids 0-512``,
                               ``show ipv6 address interface``
``get_interfaces_counters``    CLI: ``show interfaces gigabitEthernet statistics|statistics
                               verbose|error``
``get_lldp_neighbors[_detail]`` ``v0/state/lldp``
``get_arp_table``              ``v0/state/forwarding/ip-arp``, ``v0/configuration/lag``,
                               ``v0/configuration/vlan`` (``v0/configuration/vrf`` to tell
                               an unknown VRF from an empty one)
``get_mac_address_table``      ``v0/state/forwarding/mac-fdb``
``get_vlans``                  ``v0/configuration/vlan``, ``v1/state/vlan``
``get_ntp_servers``            ``v0/configuration/ntp``
``get_snmp_information``       ``v0/configuration/snmp``, ``v0/state/system``
``get_network_instances``      CLI: ``show ip vrf``, ``show ip interface vrfids 0-512``
``get_config``                 CLI: ``show running-config [verbose]``, ``more <startup file>``
``get_users``                  ``v0/configuration/accounts``
``get_ipv6_neighbors_table``   ``v0/state/forwarding/ipv6-nd``
``get_route_to``               ``v0/state/route``
``get_ntp_stats``              CLI: ``show ntp statistics``
``get_bgp_neighbors[_detail]`` CLI: ``show ip bgp summary``, ``show ip bgp neighbors``,
                               ``show ip bgp neighbors <ip> routes|advertised-routes``
``get_bgp_config``             CLI: ``show running-config``
``ping``                       POST ``v0/operation/system/ping/<type>/host/<host>/:transmit``
``traceroute``                 POST ``v0/operation/system/traceroute/<type>/host/<host>/:transmit``
``cli``                        any command; CLI errors are returned as output
============================== ==========================================================

``get_snmp_information`` returns the SNMPv1/v2c community strings: unlike
the CLI, the API shows them in plain text, once per context (``public``,
``public::1``, ...). ``get_vlans`` also lists the internal VLANs ``show vlan
basic`` hides (4092 ``Mgmt``, 4094 ``Null``), but not the internal VLAN of a
brouter port.


Interface names
_______________

The names the switch's CLI uses, the same in every getter:

============== ==============================================================
``1/1``        ports (``show interfaces gigabitEthernet``)
``MLT-1``      MLTs (as in the CLI's ARP / FDB tables): description = MLT name,
               up if a member is up, speed = sum of the members that are up.
               An MLT has no administrative state (``is_enabled`` is always
               true).
``Vlan10``     VLAN IP interfaces
``Clip1``      loopbacks (``interface loopback 1``)
``mgmt-oob``   the out-of-band management port's IP interface (MAC address and
               MTU of ``show interfaces mgmt``)
============== ==============================================================

The IP address of a brouter port (``show ip interface``: ``Port1/3``) is
reported on the port itself (``1/3``). MAC addresses are in NAPALM's format
(``AC:4D:D9:43:D8:00``). ``get_network_instances`` reports ``GlobalRouter``
as ``DEFAULT_INSTANCE`` and every other VRF (also ``MgmtRouter``) as
``L3VRF``, with the interfaces of ``get_interfaces_ip``; VRF names are lower
case, as the switch stores them, and there is no route distinguisher.


Users, routes, BGP, NTP, ping
_____________________________

* ``get_users``: level ``rwa`` 15, ``rw`` 14, ``l3`` 4, ``l2`` 3, ``l1`` 2,
  ``ro`` 1, a disabled account 0 (NAPALM has no "enabled"). ``password`` is
  the secret as the API returns it: encrypted for the default accounts,
  ``********`` for accounts created later. No SSH keys.
* ``get_route_to`` searches the routing tables of all VRFs (``routing_table``
  is the VRF); ``protocol`` is ``connected``, ``static``, ``bgp``, ``ospf``,
  ... No protocol attributes (the API has no BGP path attributes).
* BGP getters cover the GlobalRouter only (``global``). Fabric Engine has no
  neighbor description and does not show received (before policy) prefix
  counts or message counters: they are -1 / ``""``. ``get_bgp_config`` puts
  every neighbor in the group ``_`` (like IOS) with its remote AS.
* ``get_ntp_stats``: ``synchronized`` is true for the selected server only
  (ntpq ``sys.peer``); ``reachability`` is 0 for an unreachable server, -1
  otherwise (the switch shows no reach register). Fabric Engine has no NTP
  peers (only servers), so ``get_ntp_peers`` is not implemented.
* ``get_ipv6_neighbors_table`` lists the switch's own addresses too (as the
  switch does); ``age`` is not reported (-1).
* ``ping``: ``ttl`` and ``source_interface`` are not supported by the API's
  operation, and ``timeout`` is not passed on (with ``timeoutInterval`` every
  ping of Fabric Engine 9.4 times out). VRF names are sent in lower case.


NetBox discovery
~~~~~~~~~~~~~~~~

NetBox Labs' discovery agent (orb-agent, ``device_discovery`` backend) finds
installed NAPALM community drivers. Use the driver ``fe_discovery``: it is
``fe`` plus the two optional getters the agent calls when a driver has them
(not part of NAPALM, so they are not on ``fe``):

* ``get_interfaces_lag()`` - ``{"1/1": "MLT-1", ...}`` (``v0/state/lag``)
* ``get_interfaces_vlans()`` - 802.1Q mode per port / MLT:
  ``{"1/5": {"mode": "access", "tagged": [], "untagged": 10}, "MLT-1":
  {"mode": "trunk", "tagged": [10, 20], "untagged": None}, "1/3": {"mode":
  "routed", ...}}`` (``v0/configuration/vlan/interfaces``, brouter ports from
  ``v0/configuration/vlan/ports``). A trunk's untagged VLAN is the port's
  default VLAN if it is sent untagged (``untag-port-default-vlan``).
  Members of an MLT are not listed.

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
              interface_patterns:
                - match: "^MLT-\\d+$"
                  type: lag
                - match: "^(Clip\\d+|Vlan\\d+)$"
                  type: virtual
            options:
              discover_vrfs: true
          scope:
            - driver: fe_discovery
              hostname: 192.0.2.10
              username: rwa
              password: ${FE_PASSWORD}

Ports are typed by their speed (``get_interfaces``).


Notes on configuration merging
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``load_merge_candidate`` keeps the lines in memory; ``commit_config`` sends
them in configuration mode through the CLI operation. The first line the
switch rejects stops the merge and raises ``MergeConfigException``; the
lines before it stay applied.

A merge is **not atomic**. Fabric Engine can only roll back by rebooting, so
a failed merge is not rolled back automatically (like napalm-dellos10). The
configuration is saved (``POST /v0/operation/system/config/:save``, like
``save config``) after a successful merge unless ``save_config`` is
``False``. Replace, ``rollback()`` and commit confirm (``revert_in``) are not
supported.

Diffs
_____

Fabric Engine has no on-box diff and netutils has no parser for it, so the
driver compares offline. The diff only contains the lines that would change
something (like the IOS driver's incremental diff): ``+line`` is added,
``-line`` removed (``no ...``), context lines (``interface ...``) have no
prefix::

    interface gigabitEthernet 1/2
    +name "new port"
    exit


Known gotchas
_____________

* VRF names are stored in lower case (``ip vrf TEST`` becomes ``test``).
* The CLI operation rejects pipes (``show running-config | include ...``).
* Commands that ask for a password (``username ... level ...``, ``cli
  password ...``) must never be sent: the CLI operation answers (y/n)
  questions itself, but not password prompts (on 9.4 the switch rebooted).
* API responses contain secrets (SNMP communities); error bodies contain the
  decoded token (``debugLog``), which the driver never passes on.
* Values the switch does not report are ``-1`` / ``-1.0`` / ``""``, never
  guessed (NAPALM convention), e.g. ``tx_errors`` in
  ``get_interfaces_counters``.
