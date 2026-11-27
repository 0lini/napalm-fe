Extreme Fabric Engine
---------------------

Caveats of the ``fe`` community driver for Extreme Networks Fabric
Engine (formerly VOSS).


Minimum Version
~~~~~~~~~~~~~~~

Fabric Engine 9.3.1 with a Premier (or Pilot / Extreme Platform ONE)
license: the driver uses only the switch's OpenAPI, which older releases
do not have (9.1 / 9.2: no ``openapi`` command; 9.3.0: refused for the
license of the image).

Tested: Fabric Engine 9.4 (GNS3 VM of Extreme, 2026-11, NAPALM's getter
suite); hardware not tested.


Prerequisites
_____________

Enable the OpenAPI on the switch (application mode)::

    application
    openapi local-mgmt enable

The server then listens on TCP 9443 (TLS, self-signed certificate). It can
take a few minutes until it answers (``show application openapi``:
``Server State Local Port : Enabled``).

The driver gets a token (``POST /v0/operation/auth-token/:generate``,
valid 24 hours) on ``open()`` and renews it once when it expires. It only
reads JSON from the API's GET endpoints and uses its ping / traceroute
operations; it never runs CLI commands and never changes the
configuration.


Optional arguments
__________________

* :code:`port` - TCP port of the OpenAPI (default: ``9443``).
* :code:`ssl_verify` - Check the TLS certificate: ``True``, ``False`` or the path of a CA bundle (default: ``False``: the switch's certificate is self-signed).

The driver ``timeout`` (default 60 s) is the timeout of every request.


Data source per getter
~~~~~~~~~~~~~~~~~~~~~~

============================== ==========================================================
Method                         OpenAPI request (GET unless noted, below ``/rest/openapi``)
============================== ==========================================================
``get_facts``                  ``v0/state/system``, ``v0/configuration/dns``;
                               ``interface_list`` = the interfaces of ``get_interfaces``
``get_environment``            ``v0/state/system/fans``, ``v0/state/system/power-supplies``
``get_interfaces``             ``v1/state/ports``, ``v0/configuration/ports``,
                               ``v0/state/lag``, ``v0/configuration/vlan``,
                               ``v1/state/vlan``, ``v0/configuration/loopback``,
                               ``v0/configuration/mgmt-interface``,
                               ``v0/configuration/forwarding``,
                               ``v0/state/link-flap-detect``,
                               ``v0/state/capabilities/system/ports``
``get_interfaces_ip``          ``v0/configuration/vlan``, ``v0/configuration/loopback``,
                               ``v0/configuration/mgmt-interface``
``get_lldp_neighbors[_detail]`` ``v0/state/lldp``
``get_arp_table``              ``v0/state/forwarding/ip-arp``, ``v0/configuration/lag``,
                               ``v0/configuration/vlan`` (``v0/configuration/vrf`` to tell
                               an unknown VRF from an empty one)
``get_mac_address_table``      ``v0/state/forwarding/mac-fdb``
``get_vlans``                  ``v0/configuration/vlan``, ``v1/state/vlan``
``get_ntp_servers``            ``v0/configuration/ntp``
``get_snmp_information``       ``v0/configuration/snmp``, ``v0/state/system``
``get_network_instances``      ``v0/configuration/vrf`` + the sources of ``get_interfaces_ip``
``get_users``                  ``v0/configuration/accounts``
``get_ipv6_neighbors_table``   ``v0/state/forwarding/ipv6-nd``
``get_route_to``               ``v0/state/route``
``ping``                       POST ``v0/operation/system/ping/<type>/host/<host>/:transmit``
``traceroute``                 POST ``v0/operation/system/traceroute/<type>/host/<host>/:transmit``
``is_alive``                   ``v0/state/capabilities/openapi``
============================== ==========================================================

Not implemented, because the API has no such data (Fabric Engine 9.4 schema
0.2.0, searched completely): interface counters, CPU, memory and
temperature (only in the telemetry the switch pushes to its own agent,
``subscription/stats``), BGP, NTP state and NTP peers, transceivers of the
tested VM, the configuration as text (``get_config``). ``cli()`` and
configuration management (merge, replace, rollback) would need the CLI.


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

* ``get_environment`` has fans and power supplies only; ``temperature`` and
  ``cpu`` are empty, ``memory`` is -1 (not in the API).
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
* ``ping``: ``ttl`` and ``source_interface`` are not supported by the API's
  operation (``NotImplementedError`` unless left at their defaults), and
  ``timeout`` is not passed on (with ``timeoutInterval`` every ping of Fabric
  Engine 9.4 times out). VRF names are sent in lower case. ``ping`` and
  ``traceroute`` return a refused or timed-out operation as ``error``.
* ``is_alive`` sends one small GET (``v0/state/capabilities/openapi``).


NetBox discovery
~~~~~~~~~~~~~~~~

NetBox Labs' discovery agent (orb-agent, ``device_discovery`` backend) finds
installed NAPALM community drivers; use the driver ``fe``. Besides NAPALM's
getters it calls two optional ones when a driver has them, and ``fe`` has
both:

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
highest supported speed). There is no ``get_config``, so ``capture_running_config``
only logs ``Error getting config: Fabric Engine's OpenAPI has no configuration as
text``.

Platform: orb-agent names it ``<DRIVER> <os_version>`` (``FE 9.4.0.0``, one
platform per release); a driver cannot choose this name. Set
``defaults.device.platform: Fabric Engine`` (as above) for one platform
``Fabric Engine`` for all switches; the software version stays on the device.

Tested (2026-11, Fabric Engine 9.4 VM): NetBox 4.7 with the Diode NetBox plugin
1.17, Diode server and orb-agent (``netboxlabs/orb-agent`` with napalm-fe
installed). One run created the device (type, manufacturer, serial), all
interfaces with type, speed, MTU, MAC address, description, LAG membership and
802.1Q mode / VLANs, the IP addresses on their interfaces, the VRFs, VLANs and
prefixes.


Known gotchas
_____________

* VRF names are stored in lower case (``ip vrf TEST`` becomes ``test``); the
  API's operations only accept the lower case name.
* API responses contain secrets (SNMP communities, encrypted account
  secrets); error bodies contain the decoded token (``debugLog``), which the
  driver never passes on.
* Values the switch does not report are ``-1`` / ``-1.0`` / ``""``, never
  guessed (NAPALM convention).
