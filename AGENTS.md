# Agent guide: napalm-fe

NAPALM community driver for Extreme Networks Fabric Engine (formerly VOSS).
Read `README.md` first for the user-facing behaviour.

## Branches

`main` is the core: two drivers with a shared base (`FEDriverBase`,
`base.py`), one per transport (structure like NAPALM's two drivers for one
OS; do not say so in code or docs):

- `fe` (`FEDriver`): getters from the switch's native OpenAPI - JSON from GET
  endpoints and the ping / traceroute operations.
- `fe_ssh` (`FESSHDriver`, package `napalm_fe_ssh` so that
  `get_network_driver("fe_ssh")` finds it): SSH (Netmiko `extreme_vsp`) and
  the CLI's `show` commands; the same getters, names and values as `fe`
  where the CLI has the data, plus counters, environment, BGP, NTP stats,
  `get_config` and `cli()` (the user's decision, 2026-11-27: SSH back as an
  alternative, "parity + CLI extras").
- Configuration management in both (`config.py`, mixin of `FEDriverBase`):
  merge, replace via `boot config choice` + reboot, rollback, commit
  confirm, all over SSH / SCP; `fe` opens SSH on first use (the user's
  decision, 2026-12-03: config management in `main`, the "API only" rule for
  `fe` dropped).

The former SSH driver and the CLI-operation variant (merge with real test
data) are in the history (`915a884`, `bf9d1a3`, `0a506f6`) and in
`archive/full`; `cli_parsers.py` reuses their parsers, `file_transfer.py`
and the config management code come from `archive/full`. The feature
branches below are the former SSH `main` plus one feature each; replace /
rollback / commit confirm / SCP are now in `main` (reworked around `boot
config choice`), templates and users are not.

| Branch | Feature |
|--------|---------|
| `feature/openapi` | merged into `main` (2026-11-26), then SSH removed |
| `feature/file-method` | `config_method="file"` (SCP upload + `source`), `ExtremeVspFileTransfer` for Netmiko |
| `feature/replace-rollback` | replace + `rollback()` (boot config + reboot, `allow_reboot`); needs the SCP upload, so it contains `feature/file-method` |
| `feature/commit-confirm` | `revert_in`, `confirm_commit`, `has_pending_commit` (`reset -in`, switch log) |
| `feature/templates` | `load_template`: `set_hostname`, NTP and SNMP templates |
| `feature/users` | `get_users`, `set_users` / `delete_users` (SSH; the OpenAPI variant via `configuration/accounts` is in `archive/full`) |
| `archive/full` | everything together (state of 2026-11-21) |

The findings below about these features (lab results, CLI and API
behaviour, safety rules) stay here so they are not lost.

## Layout

| Path | What |
|------|------|
| `src/napalm_fe/base.py` | `FEDriverBase`: getters both drivers share (facts' `interface_list`, LLDP summary, filters, `select_routes`) and the hooks the transports implement |
| `src/napalm_fe/fe.py` | `FEDriver` (`fe`, OpenAPI): connection and getters |
| `src/napalm_fe/openapi.py` | HTTPS session to the OpenAPI (token, GET, POST operations, `Date` header) |
| `src/napalm_fe/openapi_parsers.py` | Pure converters from API JSON to NAPALM structures |
| `src/napalm_fe/fe_ssh.py` | `FESSHDriver` (`fe_ssh`, SSH): connection, `_send_command` / `_show`, getters |
| `src/napalm_fe/cli_parsers.py` | Pure parsers of CLI output (also config diffs, log entries) |
| `src/napalm_fe/config.py` | `ConfigManagement`: CLI primitives (`_send_command`, `_show`, `_confirm`, `_send_config`) and merge / replace / rollback / commit confirm; hooks `_ssh`, `_ssh_open`, `_ssh_close`, `_after_reboot` |
| `src/napalm_fe/file_transfer.py` | `ExtremeVspFileTransfer` (Netmiko SCP class for Fabric Engine) |
| `src/napalm_fe_ssh/__init__.py` | Module `get_network_driver("fe_ssh")` imports; only imports `FESSHDriver` |
| `test/unit/mocked_data/<test>/<case>/` | `fe` test data: raw API response per request (`.json`, optional `.date` = the reply's `Date` header) + `expected_result.json` |
| `test/ssh/mocked_data/<test>/<case>/` | `fe_ssh` test data: raw output per command (`<command>.txt`, with the banner) + `expected_result.json` |
| `test/unit/openapi/` | Trimmed schema and the list of supported operations (9.4) |
| `test/<unit\|ssh>/test_getters.py` | NAPALM's getter test suite, run for every case in `mocked_data` |
| `test/<unit\|ssh>/test_*.py` | Unit tests for the transports, operations, discovery getters; `test/ssh/test_config.py` config management with a fake CLI session (state: boot config choice, files, log) |
| `docs/fe.rst` | User docs / caveats in the format of NAPALM's `docs/support/<driver>.rst` (keep in sync with the code) |

## Commands

```bash
pip install -e ".[dev]"
pytest --cov                     # must stay green, coverage >= 85 %
ruff check . && ruff format --check .
mypy src
```

Run all of them before every commit, and only commit when they pass
(use `set -o pipefail` if you pipe pytest output).

## Conventions

- `fe` getters: native API (GET endpoints). A getter whose data no GET
  endpoint has stays unimplemented in `fe` (the base class raises
  `NotImplementedError`; `fe_ssh` has it); the full 9.4 schema has been
  searched (2026-11-26: no counters, CPU, memory, temperature, BGP, NTP
  state, configuration text; telemetry only as push to the switch's own
  agent, `subscription/stats`).
- `fe_ssh` getters: `show` commands only (and `ping` / `traceroute`, `more`
  of the startup config). Configuration changes only in `config.py`. Same names and values as
  `fe` where the CLI has the same data; differences are listed in
  `docs/fe.rst` ("Differences from fe"). After a change, compare both
  drivers live on the lab switch (getter by getter).
- Structure: transport code in a few primitives (`fe`: `open`, `close`,
  `is_alive`, `_api_get`, `api.post`, through `_api`; `fe_ssh`: `open`,
  `close`, `is_alive`, `_send_command`, `_show`, through `_ssh`). Converters
  live in `openapi_parsers.py` / `cli_parsers.py` and return plain data;
  what both share (route selection, filters) in `base.py`.
- Every converter change needs a real API response / CLI output in
  `mocked_data/` (or inline in a unit test) that covers it; inventing
  content is not allowed (trimming is fine).
- Values the switch does not report are `-1` / `-1.0` / `""`, never guessed.
- The driver is standalone: do not refer to other NAPALM drivers ("like IOS",
  "like NX-OS", ...) in code, tests or docs; describe the behaviour itself.
- Do not name hardware models in code or docs; the driver targets the OS.
- Python 3.10+ (CI tests 3.10 - 3.15).

## Working with a test switch

1. **Capture** (read-only): for each getter, make the requests listed in
   `docs/fe.rst` and save the raw response into
   `test/unit/mocked_data/test_<getter>/<case>/<file>.json`. `<file>` is the
   path (with query) with every character that is not a letter or digit
   replaced by `_` (NAPALM's `sanitize_text`): `/v0/state/system` ->
   `_v0_state_system.json`. Remove `debugLog` from error bodies. In the
   local lab `capture.py` does this (see below). `fe_ssh`: the output of
   each command (as Netmiko returns it, with the banner) in
   `test/ssh/mocked_data/test_<getter>/<case>/<command>.txt` (`show ip arp`
   -> `show_ip_arp.txt`); in the local lab `capture_ssh.py`. Name the case
   after the software, not the hardware, e.g. `fabric_engine_9.4_lab`.

2. **Anonymise and review** before anything else: replace hostnames (own and
   LLDP neighbours), domain names, IP addresses (use 192.0.2.0/24,
   198.51.100.0/24, example.com), serial numbers, SNMP communities, account
   secrets and user names consistently across all files of the case. Never
   commit unreviewed output. Never commit credentials.

3. **Expected results**: write `expected_result.json` for each new case. It
   may be generated by calling the getter on the patched driver from
   `test/unit/conftest.py`, but then check every value against the raw
   response by hand. If a value is wrong, fix the converter, not the JSON.

4. **Live getter check**: run NAPALM's getter test suite against the switch:

   ```bash
   NAPALM_TEST_MOCK=0 NAPALM_HOSTNAME=<ip> NAPALM_USERNAME=<user> \
   NAPALM_PASSWORD=<pw> NAPALM_OPTIONAL_ARGS='{"port": 9443}' \
   pytest test/unit/test_getters.py       # fe; test/ssh/test_getters.py
                                          # with {"port": 22} for fe_ssh
   ```

   Getters that fail, or return empty results where the switch has data, are
   bugs. (Some tests require non-empty results, e.g. ARP; an empty table on the
   test switch is not a driver bug.)

### Safety rules for the switch

- Against a switch: only `GET` requests, the token request and the ping /
  traceroute operations (API), `show` / `ping` / `traceroute` / `more`
  (SSH), unless the user explicitly allows writing on a lab switch (lab setup
  itself uses the console and the CLI operation, see "Local lab"; the user
  allowed writing on the lab switches on 2026-11-27).
- Never send `ping ... -s` (continuous ping): it does not end, the Netmiko
  read times out (seen on 9.4, 2026-11-27; Ctrl-C ends it).
- Never call `auth-token/:disable` / `:enable` (they may switch token
  authentication off for the whole switch).
- Never send commands that ask for a password (`username <name> level <l>`,
  `cli password ...`) through the OpenAPI CLI operation: on 9.4 the main
  process `cbcp-main.x` crashed and the switch rebooted (core file in
  `/intflash/coreFiles/1/`, 2026-11-21). Accounts: `configuration/accounts`.
- CLI help (`?`) over SSH only in a session of its own (the user allowed it
  on 2026-11-27): write `<command> ?` without a newline, read, send Ctrl-U,
  disconnect. The line stays in the input buffer and a later newline runs
  it (9.4: `reset ?` became `reset` with its (y/n) question; the next
  command was taken as the answer). Never for commands that change
  something (`reset`, `boot`, `delete`, ...).
- Never save the configuration and never run `save config`, `boot`,
  `reset`, `delete`, `copy` or `source` by hand on a switch that is not a
  lab switch. Config management tests (they save, reboot, change the boot
  config choice) only on fe2 of the local lab, and restore it afterwards:
  delete `/intflash/config.cfg`, `napalm_rollback.cfg`,
  `napalm_candidate.cfg`, boot config choice back to `/intflash/config.cfg`,
  reboot into the factory state, console login (forced password change),
  `openapi local-mgmt enable`, `labcfg/fe2.cfg`, accounts (the steps of
  `lab_init.py` for one switch).

## Open items (verify on a real switch)

Confirmed on Fabric Engine 9.4: all getters except the ones below,
`dir /intflash -l` (size, full path, `<DIR>`; free space in its last line),
`file-checksum md5`,
`save config file`, `show running-config | include`, SCP,
`terminal more disable` (sent by Netmiko at login; accepted without output).

VOSS / Fabric Engine 8.x is end of life (8.10 is the last 8.x release) and is
not supported; do not add test cases for it. VOSS 8.10.1.0 (GNS3) passes the
getter suite and `TestFEDriver.py` over SSH, but only with paramiko
3.x: it only offers the host keys `ssh-rsa` / `ssh-dss`.

Version matrix (GNS3 VMs, 2026-11-20; lab nodes fe810 / fe91 / fe92 / fe931,
see `~/vms/gns3/versions_boot.sh` and `versions_data.sh`): 9.1.0.0, 9.2.0.0,
9.3.0.0, 9.3.1.0 and 9.4.0.0 pass NAPALM's getter suite (53) and
`TestFEDriver.py` (6) over SSH. OpenAPI: 9.1 / 9.2 have no
`openapi local-mgmt` command (`% Invalid input`), 9.3.0.0 refuses it (license
of the image), 9.3.1.0 and 9.4.0.0 pass the getter suite and the config tests
over `https`.

Confirmed on the Fabric Engine 9.3 VM (GNS3 image of Extreme, reports as
`5520-24T-FabricEngine`): NAPALM's getter suite (all 39 with the test data of
the `fabric_engine_9.3` cases; on a fresh VM ARP, VRF `TEST` and NTP are
empty) and `TestFEDriver.py` (all 6).
Findings there:

- `save config file <file>` to an existing file asks
  `File [<file>] already existing, overwrite (y/n) ?`; anything but `y` prints
  `Save config to file <file> Aborted.` Saving takes a few seconds on the VM
  (`Saving Configuration...` first); meanwhile `show running-config` answers
  `Another show or save in progress.  Please try the command later.`
- SCP uploads write the file completely but the switch closes the channel
  without the final acknowledgement (scp library: `No response from server`,
  OpenSSH `scp -O`: `lost connection`), also when overwriting.
- The `rwa` password change forced at the first login is lost on reboot
  unless the configuration is saved (VM: `rwa` / `rwa` again).

1. **`config_method="file"` end to end**: settled on 9.3 - `source
   <file>` and `source <file> stop` print nothing, also for a rejected line;
   `source <file> debug` echoes every line after a prompt and prints the
   error (`% Invalid input detected at '^' marker.`), then runs the remaining
   lines; options cannot be combined. Runs fine from privileged EXEC mode with
   the `config terminal` / `end` wrapper. Still to check: 9.4 and hardware.
   `show running-config` during a running save is not detected as an error
   yet (see above).
2. **Routed interfaces**: settled for VLAN interfaces on the 9.3 VM
   (`fabric_engine_9.3` cases: VLAN 10 with IPv4/IPv6 in the GlobalRouter,
   VLAN 20 in VRF `TEST`, hosts on 1/2 and 1/3). `show ipv6 address interface`
   names the interface `V-<vid>` in its `VID/BID/TID` column and prints
   addresses uncompressed (`2001:db8:10:0:0:0:0:1`); `show ip interface`
   lists the out-of-band port as `mgmt-oob` (VRF MgmtRouter). The switch
   stores VRF names in lower case (`ip vrf TEST` -> `ip vrf test`, tables
   titled `VRF test`); `show ip arp vrf TEST` still works. Still to check:
   brouter ports and tunnels (`B-` / `T-` in `VID/BID/TID`, IPv4 name of a
   brouter port), hardware.
3. **Other 9.x releases and VSP hardware**: check that `show sys-info`,
   `show interfaces gigabitEthernet` (the driver reads its Port Name and Port
   State tables, seen on 9.3 / 9.4), `statistics verbose`, `show vlan basic` and
   `show khi performance cpu/memory` still parse; multi-slot chassis output
   for `get_environment` (CPU per slot, memory summed).
4. **SNMP communities**: settled - Fabric Engine never displays community
   strings (not in the running config, masked in `show snmp-server community`,
   per the VOSS 9.2 user guide stored encrypted in `snmp_comm_moc.txt`), so
   `community` is always empty and `get_snmp_information` does not read the
   running config. The OpenAPI (`configuration/snmp`) does return them in
   plain text (9.4), see "OpenAPI transport".
5. **Replace / rollback** (reboot): prompts confirmed on 9.4 (`copy` to an
   existing file asks `File [...] already existing, overwrite (y/n) ?`; the
   driver uses `reset -y`). Confirmed on the 9.4 VM (https): `rollback()`
   rebooted into the copied `rollback_cfg`. Only on a lab switch with console access.
6. **Commit confirm** (`revert_in`): confirmed on 9.4: `reset -in` syntax
   (`d:hh:mm | hh:mm | mm`), its prompt (`Are you sure you want to perform a
   scheduled reset? (y/n) ?`) and `reset -cancel` without a scheduled reset
   (`Warning! No ongoing scheduled reset!`), successful `reset -in` (no output,
   only a log message) and `reset -cancel` (`Scheduled reset successfully
   canceled!`). No `show` command displays a scheduled reset, so
   `has_pending_commit()` reads the log (`show logging file event-code`,
   oldest entry first): pending if the newest `0x0003068e` (enabled) is newer
   than the newest `0x0003068f` (canceled) and `0x00034594` (System boot).
   The switch writes these entries a few seconds after the command (through
   the API the driver is faster than that), so after `reset -in` / `reset
   -cancel` the driver waits until the log shows the change (`_wait_for_log`,
   at most `LOG_DELAY` seconds); without it `has_pending_commit()` right after
   a commit / confirm reported the old state (seen on 9.4, 2026-11-21).
   Confirmed on the 9.4 VM: an expired `reset -in` reboots the switch, and the
   log afterwards holds only the new `System boot` entry (the VM starts with an
   empty log), so nothing is reported pending. Still to check: that an unsaved
   change is really gone after the revert reboot, and the log on hardware
   (does it keep entries across a reboot?).
7. **Log messages in the session**: settled - `logging screen` is a setting
   of the CLI login session, although it is
   entered in config mode. Verified on 9.1.0.0, 9.2.0.0, 9.3.0.0, 9.3.1.0 and
   9.4.0.0 (GNS3 VMs, three of them factory default; 2026-11-22), with the
   log entries of a second SSH login / logout as test messages
   (`show logging config` shows the session's own value):
   - serial console: `screen : on` by default, gets every message (also at
     the `Login:` prompt); after `no logging screen` none
   - SSH: every new session starts with `screen : off` and gets none; after
     `logging screen` in that session it gets them (whole lines between
     commands), other sessions still show `off`
   - not stored: `show running-config` / `verbose` do not change, so `save
     config` cannot keep it; after logout and login the console is back to
     `on`
   The driver never sends `logging screen`, so it never sees log messages;
   the former filter (`LOG_MESSAGE_RE`, with an exception for `show logging`)
   was removed. Earlier notes that messages appear in SSH sessions came from
   the serial console or a session that had enabled it. Still to check:
   hardware, Telnet sessions.
8. **Enhanced secure mode** (`boot config flags enhancedsecure-mode true`):
   prompt / login behaviour has not been tested.

Configuration templates (branch `feature/templates`; `src/napalm_fe/templates/*.j2`, `load_template()`),
verified on 9.4 for both transports (2026-11-21): `sys name X` sets the
system name, but the running config shows `prompt "X"` (also settable, `no
prompt` resets it), so `set_hostname` uses `prompt`; a changed prompt is
handled by `set_base_prompt()` after a commit. SNMPv1/v2c groups: `readgrp`
read-only, `v1v2grp` read-write; `snmp-server community <c> group <g> index
<i> secname <s>`; `no snmp-server community <community string>` (not the
index). Open: over `https`, `get_snmp_information` lists every community once
per context (`c`, `c::1`, `c::512` - VRF contexts), as the API returns it.

Users (branch `feature/users`; 2026-11-21, 9.4; `show cli username` also on 9.3): `show cli
username` lists all accounts (UserName, AccessLevel, State, Type; header
between two `===` rules); the API `configuration/accounts` the same plus the
encrypted secret and `removable`; the running config shows none. Six default
accounts (`ro`, `l1`, `l2`, `l3`, `rw`, `rwa`), up to seven more with
`username add <name> level <ro|rw|rwa> enable` (asks the password twice,
interactively). `username <name> level <l>` (without `add`) renames the
default account of that level after `Do you want to change username for the
default RO user ? (y/n) ?`. `no username <name> enable` disables, `no
username <name>` deletes after `The specified user name will be deleted!
Continue (y/n) ?`. No `-y` / password argument (command reference 8.10 -
9.2, Extreme KB 000081060); XIQ-SE's scripts answer the prompts in the CLI
session. So `set_users` / `delete_users` are not configuration lines:
`load_template` keeps them as `user_changes`, `commit_config` applies them -
ssh: `_apply_user_change_ssh` answers the prompts (the password is only sent
after `Enter password`), https: `POST configuration/accounts` (levels only
READ_ONLY / ADMIN_LIMITED / ADMIN: 422 otherwise; 422 if the user exists or
the password contains the name) and `DELETE configuration/accounts/{name}`
(422 for default accounts). Passwords change only with the old one: CLI `cli
password <user> <read-only|layer1|layer2|layer3|read-write|read-write-all>`
(asks old, new, new - also for rwa changing another user), API `PATCH
configuration/accounts/{name}` with `level`, `secret`, `oldSecret` (`level`
must be the current one: "Incorrect level for this username"). The schema's
`superUserName` / `superUserPassword` variant is refused with correct rwa
credentials ("Invalid username or password."), other spellings are not
accepted; maybe only for enhanced secure mode (not checked). `set_users` takes
`old_password` for that. Verified on 9.4 for both
transports. Still to check: whether new users survive a reboot without `save
config`.

Enhanced secure mode: `boot config flags enhancedsecure-mode non-jitc` asks
`Changing enhancedsecure-mode flag will result in deleting all sensitive
files, are you sure you want to continue? (y/n) ?` (9.4) before `save config`
and a reboot; then `admin` / `admin` with a forced complex password, roles
admin / privilege / operator / security / auditor, users with `password
create-user <role> <name>`. Not tested yet (lab node `fe94esm`).

Not implemented in `fe` (no data in the API's GET endpoints): interface
counters, BGP (3 getters), NTP stats, `get_config`, `cli()` (all in
`fe_ssh`). Not implemented in either: NTP peers (Fabric Engine has NTP
servers only), optics (no transceiver in the lab
VM to test `state/transceiver/{port}`), probes, firewall policies.
Implement only with real captures. What the Fabric Engine
9.4 VM cannot do (local lab, 2026-11-26), so it cannot provide test data:
no transceiver ports (`state/transceiver/1:1`: 422 "not a transceiver
port"); no IPv6 dataplane (no ping / ND answer, neither between the VMs nor
with a Linux host; only the switch's own `LOCAL` entries in `show ipv6
neighbor`); no LACP (no partner, neither between the VMs nor with Linux
bonding); the NTP client sends nothing (no packet on the data port or on
mgmt-oob, also after `no ntp` / `ntp` and without the cloud agent's server:
`show ntp statistics` stays `Unreachable`).

Findings (9.4 VM): the API's `operation/system/ping` times out with any
`timeoutInterval` (1, 10, 30: `{"isTimeout": true}` only), so the driver
does not send it; VRF names in the operations are case-sensitive (stored
lower case: `vrf: "TEST"` -> 422 "VRF does not exist"). Ping / traceroute
through the lab are flaky (~100 ms RTT, random timeouts): repeat a capture
until it has answers. No BGP endpoints in the API (CLI only); BGP neighbors
have no `description` (`% Invalid input`); after `redistribute direct
enable` routes are only injected after `ip bgp apply redistribute direct`.
Accounts: `POST configuration/accounts` ignores `enabled: false` (PATCH
`{"enabled": false}` alone works; with a secret: 422 "Cannot update user
password and user state at the same time"), some passwords give 422
without a message; accounts created later show the secret as `********`.

## SSH driver findings (9.4 lab, 2026-11-27)

- Netmiko does not enter privileged EXEC by itself; NAPALM's
  `_netmiko_open` does (`enable()`). In user EXEC `show interfaces
  gigabitEthernet`, `show lldp neighbor` etc. are `% Invalid input`.
- SSH sessions print the `Command Execution Time` banner before every
  command's output: `get_interfaces` takes the switch's clock from it
  (`last_flapped`); `get_config` removes it. Large tables start with
  `Please widen the terminal ...` (removed).
- `ping` accepts its options only in this order: `ping <dest> [datasize
  <28-9216>] [count <1-9999>] [-t <1-120>] [vrf <name>] [source <ip> |
  interface gigabitEthernet <port> | interface vlan <id>]` (`count 2
  datasize 100` and `source ... vrf ...` are `% Invalid input`); no TTL;
  `-s` is a continuous ping (never send it). One probe prints only `<host> is
  alive`; several print the answers and `N packets transmitted, M packets
  received`; no answer: `ping: timeout` / `no answer from <host>`; a VRF ping
  without answer adds `Please specify a sourceIp for a VRF ping!`; an
  unresolvable name `Unknown Destination: <name>`. IPv6 addresses are
  printed uncompressed.
- `traceroute <dest> [<size>] [-m <ttl>] [-p <port>] [-q <probes>] [-v]
  [-w <wait>] [vrf <name>] [source <ip>]` (in this order; `-q` after `-w` is
  invalid). Hops: ` 1  192.0.2.10  61.469 ms 81.231 ms 76.225 ms`, ` 1  * *
  *`.
- `show ip route vrfids 0-512` / `show ipv6 route vrfids 0-512`: one table
  per VRF (`IP Route - GlobalRouter`, `... - VRF test`); MgmtRouter's table
  is empty, its routes are in `show mgmt ip route` (interface `Mgmt-oob1`).
  INTER FACE: VLAN ID, port, `0` for a loopback's own route; TYPE `B` = best.
- `show ipv6 neighbor vrfids 0-512`: two lines per entry (address with a
  trailing `/`, then the MAC). `show ip arp vrf <unknown>`: `Error: The VRF
  Name entered does not correspond to any VRF`.
- `show vlan members` lists an MLT's member ports, not the MLT; the driver
  maps them through `show mlt`. `show mlt` has no members for an LACP MLT
  without active links (fe2 MLT 2).
- `show interfaces gigabitEthernet` has every port table (Port Interface,
  Port Name, Port State, Port Config L1 with the advertised speeds, Port
  Vlans, Brouter Port Ip, ...); `Port Vlans` is printed twice.
- The CLI has no MTU for VLAN interfaces (`show interfaces vlan` only has
  the IPv6 MTU and a reassembly size) and no speed of the management port.
- `show boot config choice` (2026-12-03): `choice primary config-file
  "/intflash/config.cfg"` and `choice primary backup-config-file "..."`
  (both `config.cfg` by default; set with `boot config choice primary
  config-file <path>` / `backup-config-file <path>`, files need not exist).
  The API has the names without path (`GET configuration/system/save-config`:
  `primary` / `backup`) but no file content. `more` of a missing file: `Can't
  open "<path>" 0x2 to read`. `get_config` reads the primary file and falls
  back to the backup file (lab test: primary `ahdhdbfi.cfg` missing, backup
  `aufbringen.cfg` saved; reset and deleted afterwards).
- Boot config choice tests (fe2, 9.4, 2026-12-03, with reboots; fe2 restored
  afterwards: choice back to `/intflash/config.cfg`, test files deleted,
  factory boot + lab config):
  1. `boot config choice primary config-file` / `backup-config-file`
     survive a reboot without `save config` (not in `show running-config`;
     stored apart from the config file).
  2. Missing primary file: the switch boots the backup file.
  3. Primary file with an invalid line (at the top or 1100 lines down,
     before `end`): the switch rejects the whole file and boots the backup
     file - nothing of the primary is applied (a VLAN and the prompt set in
     the primary before the bad line were absent). It checks the file before
     applying it (error 16 ms after `Loading configuration`).
  4. A choice changed after `reset -in` is scheduled applies when the
     timer fires.
  Log entries (`show logging file`, after `0x00034594` System boot):
  `0x00088512` `Loading configuration from <file>`, `0x00088517` `Error in
  configuration file <file>`, `0x00088511` `Loading backup configuration
  from <file>`, `0x00004596` `Booted with PRIMARY boot config source -
  <file>`, `0x00004640` `Booted with PRIMARY BACKUP boot config source -
  <file>`. With a saved config file the rwa password survives the reboot
  (console login with the lab password); after a factory boot the forced
  password change comes back. SCP upload of a modified config file (as in
  `feature/file-method`) works; the switch sends no final acknowledgement.
- Config management live test (fe2, 2026-12-03, all passed): merge through
  `fe` (SSH opened on demand; `compare_config` with the interface context),
  a merge line the switch rejects (`Error: The specified Vlan name has been
  used.` - lines before it stay applied), replace through `fe_ssh` (reboot,
  211 s in total), a candidate with an invalid line (`ReplaceConfigException`,
  switch on the configuration before the commit), `rollback()`, merge with
  `revert_in=60` not confirmed (the switch reverted), replace with
  `revert_in=300` + `confirm_commit()` through `fe` (the API answered again
  after the reboot). `save config file` to an existing file asks `File [...]
  already existing, overwrite (y/n) ?`; `reset -in` asks `Are you sure you
  want to perform a scheduled reset? (y/n) ?`; `reset -cancel`: `Scheduled
  reset successfully canceled!`. The VM's log only holds entries since the
  last boot; a factory boot logs no `Booted with ...` entry.
- Comparing both drivers on fe1 / fe2 found an `fe` bug: the API spells the
  LLDP capabilities `WLAN_AP` / `STATION_ONLY` (fixed). Remaining
  differences are documented in `docs/fe.rst`.

## Native API sources (2026-11-26)

- Full 9.4 schema (358 paths, 1640 schemas) searched: CPU, memory,
  temperature and Ethernet counters (`inOctets`, `inErrors`, ...) exist only
  as `*CallbackElement` schemas of the telemetry push: `PATCH
  /v0/subscription/stats` with a `callbackUrl`, the switch POSTs to it.
  The subscription is active by default and feeds the switch's own telegraf
  (`subscription/configuration` `accessToken: tlg_access_token`, the path
  to ExtremeCloud IQ) - not usable by a pull driver without changing the
  switch and running a receiver.
- `v1/state/ports` has `utilization` (min / max / avg percent), not
  counters; `v0/state/system/debug-stats` has only API / agent statistics.
- `last_flapped`: `state/link-flap-detect` has `lastLinkFlapTime` per port
  (Unix time; 0 = no link change since the boot, also for ports that came
  up at boot). The switch's time is the `Date` header of the API's replies
  (Werkzeug on the switch; matched the flap: flap 20:32:57, header
  20:33:25). The VM's clock differs from the host's, so never use local time.
- System MTU: `configuration/forwarding` `l2mtu` (one value for all ports,
  as `show interfaces` shows per port); VLAN interfaces `l3Mtu`.
- No MAC address for VLAN interfaces in the API (the CLI's `show vlan
  advance` has it; `mvpnIsid.macOffset` looks like base MAC + 0x100 + offset,
  not used: not documented). Loopbacks / `mgmt-oob` have no oper state.
- `configuration/mgmt-interface` (v0: the OOB port; v1: also the onboarding
  VLAN's management interface) lists the management port's link-local
  addresses (169.254.144.1/16, fe80::/10 - mask 10 as reported).

## Interface names and NetBox discovery (2026-11-26)

- Names are the CLI's, the same in every getter: ports `1/1`, MLTs `MLT-1`
  (as in the CLI's ARP / FDB tables), `Vlan10`, loopbacks `Clip1`,
  `mgmt-oob`. `get_interfaces` lists all of them; `get_facts` `interface_list` is its keys. A
  brouter port's IP (`Port1/3` in `show ip interface`) is reported on the
  port (`1/3`). MACs through `napalm.base.helpers.mac` (upper case).
- API naming of MLTs is inconsistent (9.4): `mac-fdb` and `vlan/*` use
  `interfaceType: LAG` + `interfaceName: "1"`, `ip-arp` puts the MLT *name*
  in `port` (`"to-fe2"`), mapped through `configuration/lag`. Brouter ports
  have an internal VLAN (`configuration/vlan`: `vlanType: BROUTER`, name
  `BP-1:3`), whose `LOCAL` ARP entry is reported on the port;
  `configuration/vlan/interfaces` says `isBrouter: false` for a brouter port,
  only `configuration/vlan/ports` has it right. An MLT has no admin state
  (`mlt 1 enable` creates it, `no mlt 1 enable` is invalid).
- NetBox discovery (orb-agent `device_discovery`, `netboxlabs/orb-agent`,
  `orb-discovery/device-discovery/`; its `custom_napalm/CLAUDE.md` documents
  the optional getters): required `get_facts`, `get_interfaces`,
  `get_interfaces_ip`, `get_vlans`, `get_config(sanitized=True)`; optional
  `get_interfaces_lag`, `get_interfaces_vlans`, `get_network_instances`
  (`discover_vrfs`), `get_interfaces_vlan_id` (not implemented: only for
  interfaces whose name does not carry the VLAN), `get_modules`,
  `get_chassis_members` (no stacking). The optional ones are on `FEDriver`
  itself (driver `fe`): orb-agent names the platform `<DRIVER> <os_version>`
  (`FE 9.4.0.0`; a separate driver `fe_discovery` gave `FE_DISCOVERY ...`);
  only the policy can change it (`defaults.device.platform: Fabric Engine`,
  docs/fe.rst; tested: platform "Fabric Engine", manufacturer Extreme
  Networks). Platform hierarchy (NetBox 4.3+ `parent`, Diode's Platform has
  `parent`, orb-agent sends only name + manufacturer): a parent `Fabric
  Engine` set by hand on `FE 9.4.0.0` survives later runs (tested
  2026-11-27); names are unique per manufacturer, not per parent.
  NAPALM's `test_method_signatures` rejects public methods `NetworkDriver`
  does not have, so `test_getters.py` adds exactly these two to the check. NetBox only links a LAG
  member to an aggregate of type `lag`; orb-agent's built-in patterns do not
  know `MLT-`, so users add `interface_patterns` (docs/fe.rst). 

## Local lab (this machine, 2026-11-26)

Rootless: distrobox `gns3lab` (Fedora 43, `/dev/kvm`) with gns3-server
3.0.6 (`--local`, admin/admin, API v3 on 127.0.0.1:3080), qemu and ubridge;
files in `~/vms/gns3`. Two Fabric Engine 9.4 VMs `fe1` / `fe2` (image
`FEGNS3.9.4.0.0.qcow2`, from the akamai link in the appliance file - it
answers 403 to curl, download in a browser). Mgmt of each VM is linked to a
Cloud UDP tunnel; `mgmt_gw.sh N` bridges it to a qemu user network (`qemu
-machine none` with two hubports, `restrict=on`): DHCP 10.0.2.15, OpenAPI on
127.0.0.1:944N, SSH on 220N (not used). Links: 1/1-1/2 static MLT 1, 1/3
brouter in VRF `TEST`, 1/4 auto-sense fabric (AUTO-MLT-512), 1/5 access, 1/6
trunk (configs in `labcfg/feN.cfg`). BGP: fe1 AS 65001 with fe2 (65002),
srv1 (65010) and 192.0.2.99 (never up); static routes on fe1; NTP server
192.0.2.10; accounts `netops` (rw) and `monitor` (ro, disabled) created
through the API by `lab_init.py`.

`srv1`: Alpine cloud image (`nocloud_alpine-3.22.4`, overlay disk resized to
2 GiB - the image's 200 MiB fill up during `apk add` and give I/O errors),
cloud-init seed `images/QEMU/srv1-seed.iso` from `srv1-seed/` (setup in
`/etc/local.d/lab.start`, runs on every boot; bump `instance-id` in
`meta-data` after changing it). eth0 -> fe1 1/9 (VLAN 10, 192.0.2.10,
chrony, lldpd, FRR AS 65010 announcing 1.0.4.0/24, 1.0.4.128/25 and
8.8.8.8/32 for NAPALM's route / ping tests), eth1+eth2 -> fe2 1/9-1/10 (LACP
bond, MLT 2), eth3 -> Cloud UDP -> `wan_gw.sh` (internet for apk, resolver
1.1.1.1: slirp's DNS proxy is flaky). Console: `srvcmd.py '<cmd>'` (busybox
ash waits for an answer to ESC[6n, so TERM=dumb); if the console shows
nothing, POST `/nodes/<id>/console/reset`. GNS3 3.0 forbids `-nic` in node
options and keeps a port "used" after a failed link deletion (then the
compute API with basic auth gns3/gns3lab: DELETE
`/v3/compute/projects/<p>/qemu/nodes/<n>/adapters/<a>/ports/0/nio`).

- `./lab_up.sh` starts server, gateways and nodes and runs `lab_init.py`
  (console: rwa/rwa + forced password change, `openapi local-mgmt enable`;
  then `labcfg/feN.cfg` through the API). The config is never saved, so
  run it after every start. Password in `credentials.txt` (not in git).
- `feapi.py N get <path>` / `cli "<cmd>"` / `config <file>` for manual
  requests; `capture.py N <case> [test ...]` runs the real driver and writes
  `mocked_data/<test>/<case>/` (requests + expected_result.json) - review
  every value afterwards (step 3 above). `capture_ssh.py N <case> [test
  ...]` does the same for `fe_ssh` (SSH on 127.0.0.1:220N) into
  `test/ssh/mocked_data/`.

## NetBox + Diode lab (this machine, 2026-11-27)

Rootless podman (`podman compose` with the docker-compose v5 binary in
`~/.docker/cli-plugins`), files in `~/vms/netbox` (mode 700; secrets there,
never in git):

- `diode/`: Diode quickstart (`quickstart.sh http://netbox:8080`),
  `docker-compose.override.yaml`: nginx only on 127.0.0.1:8080, nginx (alias
  `diode`) and the reconciler also on the podman network `netbox-lab`.
  OAuth clients in `oauth2/client/client-credentials.json` (`diode-ingest`
  for the agent, `netbox-to-diode` for the plugin).
- `netbox-docker/`: netbox-docker release (NetBox 4.7), image
  `netbox-diode:v4.7-5.1.2` (`Dockerfile-Plugins`: + Diode plugin 1.17),
  `configuration/plugins.py` (`diode_target_override:
  grpc://diode:80/diode`), NetBox on 127.0.0.1:8000, admin password in
  `~/vms/netbox/credentials.txt`, API token header in `api_auth.txt`
  (`POST /api/users/tokens/provision/`, v2 token).
- `orb/`: `Containerfile` (`netboxlabs/orb-agent` + the napalm-fe wheel),
  `agent.yaml` (policy `fabric_engine`, driver `fe`, fe1 on
  127.0.0.1:9441, no schedule = one run). Run with `podman run --net=host
  --oom-score-adj 100 -v $PWD:/opt/orb/:z -e DIODE_CLIENT_ID=diode-ingest -e
  DIODE_CLIENT_SECRET -e FE_PASSWORD orb-agent-fe run -c /opt/orb/agent.yaml`.
- Pitfalls: containers the podman API creates get `oom_score_adj` 200 and
  rootless podman then cannot `exec` into them (health checks fail:
  `write to /proc/self/oom_score_adj: Permission denied`), so every service
  has `oom_score_adj: 100` (0 is not passed on by compose). Mounted config
  files must be readable by the container user (`plugins.py` mode 600 ->
  NetBox fails with PermissionError). Postgres of Diode may miss its health
  check on the first start: run `podman compose up -d` again.
- Result: 59 entities per run; ports without link were typed `other` until
  `get_interfaces` reported their highest supported speed.

## OpenAPI (the transport of `fe`)

History (never released): `transport="openapi"` with `openapi_port` /
`verify`; then `https` as the default; back to `ssh` as the default on
2026-11-20 after the version matrix showed that OpenAPI only exists from
9.3.1 (with a Premier license); on 2026-11-26 the user decided to drop SSH:
OpenAPI only; on 2026-11-27 SSH came back as a second driver (`fe_ssh`). Without OpenAPI the login error says what is needed.

Verified on the Fabric Engine 9.4.0.0 VM (GNS3 image FEGNS3.9.4.0.0, OpenAPI
server 0.1.13.12, schema "Extreme NOS API" 0.2.0, OpenAPI 3.0.3):

- needs a Premier (or Pilot / Platform ONE) license; the 9.4 VM has one. The
  9.3.0.0 GNS3 image refuses it (`Software License Violation` in the log, the
  setting is not applied); 9.3.1.0 should work (Extreme community)
- enabled with `application` / `openapi local-mgmt enable`; the server then
  listens on TCP 9443, TLS 1.2, self-signed certificate. After enabling, it
  takes up to ~3 minutes until `show application openapi` shows
  `Server State Local Port : Enabled` (connection refused until then)
- token: `POST /rest/openapi/v0/operation/auth-token/:generate` with
  `{"username": ..., "password": ...}` -> `200 {"token": "...", "ttl": 86400}`;
  sent as header `X-Auth-Token` (the schema also allows a cookie
  `x-auth-token`). Valid 24 h unless the server restarts
  (`TTL(in seconds) : 86400` in `show application openapi`). What
  `.../auth-token/:disable` and `:enable` do is undocumented (see the
  design: not used). The schema declares HTTP basic auth as
  well, but the switch rejects it (401) - a token is required
- concurrency limits (`/v0/state/capabilities/openapi`): 7 requests at a time
  in total, 3 per client
- schema: `GET /rest/openapi/v0/state/openapi/schema` (YAML, 1.4 MB, 358
  paths); `/rest/openapi/openapi.json` exists but answers 404 "not available
  in this OS version". `GET /v0/state/capabilities/urls` lists what this
  switch supports (348 URLs, with request / response attribute types); the
  schema's extra paths (PoE, certificates) are missing on the VM
- trimmed copies in `test/unit/openapi/`: `schema.yaml` (the paths of the
  coverage map below and the components they use) and
  `supported_operations.txt` (method + path of every supported URL)
- errors: `{"errorCode": 404, "errorMessage": ..., "resource": ...,
  "debugLog": ...}` - `debugLog` contains the decoded token (user, source IP,
  expiry): never log or store error bodies unfiltered
- `configuration/snmp` returns the SNMPv1/v2c community strings in plain text
  (the CLI never shows them): API responses are secrets, anonymise them
- port names are `1:1` in the API (`localName` / CLI: `1/1`); speeds are
  strings (`"1000M"`, `"0M"`); `sysUpTime` is in 1/100 s
- CPU, memory, temperatures and interface counters are only in the telemetry
  the switch pushes (`subscription/stats`, `...CallbackElement` schemas), not
  in any GET endpoint
- `POST /v0/operation/system/cli` runs a list of CLI commands
  (`["show ...", ...]` -> `{"data": [{"cliInput", "cliOutput",
  "statusCode": 200|400|409}], "metadata": {"succeeded", "failed",
  "skipped"}}`, HTTP 200 or 207). Each request starts in privileged EXEC
  mode (`configure terminal` / `end` per request). Without
  `continue_on_failure` the commands after a failed one come back with
  `statusCode` 409 (skipped). Pipes (`| include`) are rejected (`% Invalid
  input`). `source <file> debug` stops at the first rejected line (over SSH
  it goes on). Errors may start with a BEL (`\x07Error: The specified VLAN
  ID is invalid or already in use`)
- `POST /v0/operation/system/config/:save` with `{}` (boot config) or
  `{"name": <path>}`: 204, overwrites an existing file without asking; 422
  with a message for a bad path
- the CLI operation confirms (y/n) questions itself: `copy` onto an existing
  file overwrites it and only echoes `File [...] already existing,` (an
  extra `y` command is `% Invalid input`), `delete` and `reset -in <time>`
  print nothing, `reset -cancel` prints `Scheduled reset successfully
  canceled!` / `Warning! No ongoing scheduled reset!`, `reset -y` reboots
  (the request may not return). Over SSH `copy` / `delete` ask and have no
  documented option to skip it (`copy ... -y` is accepted through the API)
- `POST /v0/operation/system/reboot/:schedule` `{"delay": <minutes>}` (not
  seconds: 300 logs "Unit will reset in 0 days 5 hours 0 minutes!"); only
  10 - 360 accepted (422 "Delay must be between 10 and 360."), although the
  schema allows up to 1728000; not used (`reset -in` through the CLI
  operation has the full range). Logs the same event codes as `reset -in`,
  a few seconds later. `:cancel` (no body) answers 204 also when nothing is
  scheduled and cancels a `reset -in` too
- `PATCH /v0/configuration/system/save-config` `{"primary": ..., "backup":
  ...}` sets the boot configuration files (not used); `state/system` has
  `isConfigDirty`. No generic file transfer: `image/:install` only installs
  images from a URL, `debug-info/:upload` only sends files away;
  `/v0|v1|v2/configuration` are GET only
- `operation/system/config/recovery` (`:timeout`, `:cancel`, `undo-list`)
  undoes changes made through the `configuration/*` endpoints, not CLI lines
- the full schema and captures are in the lab directory (`~/vms/gns3/openapi`)

Design and state (verified on the 9.4 VM, 2026-11-20):

- `openapi.py`: an HTTP session (`requests`) that gets the token on `open()`
  and renews it once on a 401; one request at a time (the switch allows 3
  per client). `close()` does not end the token: `auth-token/:disable` and
  `:enable` have no description and may switch token authentication off for
  the whole switch, so they are never called. Tokens and the `debugLog` of
  error bodies never reach logs or exceptions. `ssl_verify=False` mutes
  urllib3's InsecureRequestWarning for the session's own requests (not
  process-wide)
- getters read JSON only (GET endpoints listed in `docs/fe.rst`); ping /
  traceroute use the API's operations (`api.post`). Until 2026-11-26 the
  driver also ran CLI commands through `POST /v0/operation/system/cli`
  (counters, BGP, NTP stats, `get_config`, merge, `cli()`; in the history):
  it returns the CLI's text without the `Command Execution Time` banner,
  starts every request in privileged EXEC mode, rejects pipes, answers
  (y/n) questions itself, and without `continue_on_failure` skips the
  commands after a failed one (`statusCode` 409); any output containing
  "Error" counts as failed (`show sys-info`: "System Error Info")
- configuration over the API (live-tested on 9.4 with the former code):
  merge lines through the CLI operation, `save config` / `rollback_cfg`
  (`:save`), `source`, `copy`, `delete`, `reset -in` / `-cancel` / `-y`.
  `rollback()` over https rebooted into `rollback_cfg`
- no file transfer in the API
- tests: mocked JSON responses per getter in `mocked_data/<test>/<case>/`
  (real responses only, anonymised), `FakeOpenApiSession` in
  `conftest.py` (`<name>.date` files hold `Date` headers)

Coverage map (step 2; from the schema and real responses of the 9.4 VM -
LLDP and ARP were empty there, their field names are from the schema only):

| NAPALM method | OpenAPI (GET unless noted) | Not in the API (CLI) |
|---------------|----------------------------|----------------------|
| `get_facts` | `state/system` (`sysName`, `cards[].modelName` / `serialNumber` / `firmwareVersion`, `sysUpTime` / 100), `configuration/dns` (`domains`), `v1/state/ports` (`localName`) | - |
| `get_environment` | `state/system/fans` (`operStatus`), `state/system/power-supplies` (`operStatus`, `capacity`, `outputPower` - more than the CLI) | temperature, CPU, memory |
| `get_interfaces` | `v1/state/ports` (`operState`, `operSpeed`, `macAddress`), `configuration/ports` (`enabled`, `description`) | MTU, `last_flapped` |
| `get_interfaces_ip` | `configuration/vlan` (`addressList` per VLAN interface, `vrName`), `configuration/mgmt-interface`, `configuration/loopback` | - |
| `get_interfaces_counters` | - | all counters |
| `get_lldp_neighbors[_detail]` | `state/lldp` (`neighbors[]`: `portName`, `sysName`, `portId`, `portDesc`, `chassisId`, `sysDesc`, `sysCapSupported` / `sysCapEnabled`), `state/lldp/ports/{port}` | - |
| `get_arp_table` | `state/forwarding/ip-arp?vr_name=` (`arpList[]`, paginated `start` / `count`) | - |
| `get_mac_address_table` | `state/forwarding/mac-fdb` (`status`, `interfaceName`, `vlanId`) | - |
| `get_vlans` | `configuration/vlan` (`name`), `v1/state/vlan` (`memberInterfaces`) | - |
| `get_ntp_servers` | `configuration/ntp` (`vrBasedSettings[].servers`; also lists the server the cloud agent sets, which the running config does not show) | - |
| `get_snmp_information` | `configuration/snmp` (`contact`, `location`, `v1v2.access[]` with `community` and `accessView`) | - |
| `get_config` | - (`/v0/configuration` is JSON, not the CLI text NAPALM returns) | running / startup config |
| `cli` | POST `operation/system/cli` | - |
| config management | POST `operation/system/cli` (merge lines, `source`, `copy`, `delete`, `reset`), `operation/system/config/:save`; `configuration/*` PATCH / PUT exist, but no candidate / diff / commit and no file transfer | file upload (SCP) |
| new getters (not implemented today) | `state/forwarding/ipv6-nd` (`get_ipv6_neighbors_table`), `state/transceiver/{port}` (`get_optics`), `configuration/accounts` (`get_users`), `state/route` (`get_route_to`) | - |

Safety: against the switch only `GET` requests, the token request
(`auth-token/:generate`; never `:disable` / `:enable`, see the design) and -
for tests - `show` commands through POST `operation/system/cli`, unless
writing on a lab switch is allowed (then also see the safety rules above:
a saved configuration must be removed again, the lab expects none); never
store tokens or passwords in the repository.
