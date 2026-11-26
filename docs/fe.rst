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
``get_facts``                  ``v0/state/system``, ``v0/configuration/dns``,
                               ``v1/state/ports``
``get_environment``            CLI: ``show sys-info``, ``show khi performance cpu|memory``
``get_interfaces``             CLI: ``show interfaces gigabitEthernet``, ``show clock``
``get_interfaces_ip``          CLI: ``show ip interface vrfids 0-512``,
                               ``show ipv6 address interface``
``get_interfaces_counters``    CLI: ``show interfaces gigabitEthernet statistics|statistics
                               verbose|error``
``get_lldp_neighbors[_detail]`` ``v0/state/lldp``
``get_arp_table``              ``v0/state/forwarding/ip-arp`` (``v0/configuration/vrf``
                               to tell an unknown VRF from an empty one)
``get_mac_address_table``      ``v0/state/forwarding/mac-fdb``
``get_vlans``                  ``v0/configuration/vlan``, ``v1/state/vlan``
``get_ntp_servers``            ``v0/configuration/ntp``
``get_snmp_information``       ``v0/configuration/snmp``, ``v0/state/system``
``get_config``                 CLI: ``show running-config [verbose]``, ``more <startup file>``
``cli``                        any command; CLI errors are returned as output
============================== ==========================================================

``get_snmp_information`` returns the SNMPv1/v2c community strings: unlike
the CLI, the API shows them in plain text. ``get_vlans`` also lists the
internal VLANs ``show vlan basic`` hides (4092 ``Mgmt``, 4094 ``Null``).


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
