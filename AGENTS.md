# Agent guide: napalm-fe

NAPALM community driver for Extreme Networks Fabric Engine (formerly VOSS).
Read `README.md` first for the user-facing behaviour and `docs/fe.rst` for
the caveats and the data source of every getter. This file holds what is not in those: how to work on the
code, the safety rules, and what was found out about the switch.

## State (2026-12-14)

`main` has one driver, `fe` (`FEDriver`; do not compare it with other NAPALM
drivers in code or docs):

- Getters from the switch's native OpenAPI - JSON from GET endpoints, the
  ping / traceroute operations and, for what the API has no endpoint for,
  `show` commands through its CLI operation (the user's decision,
  2026-12-06: do not wait for an endpoint).
- `cli_getters.py` (`CliGetters`, mixin): the getters that only exist as CLI
  text - counters, CPU / memory / temperature, BGP, NTP stats, `get_config`,
  `cli()` - sent through the API's CLI operation.
- No configuration management and no SSH: the driver only reads and
  depends on neither Netmiko nor scp.
- No `get_l2vpns`: removed on 2026-12-23 "for now" (the user's decision; it
  needs an agent change that is not upstream), with the option
  `l2vpn_vlan_names`. Its last state is commit `1b34b5f` in `main`'s history (getter,
  converter, test data, docs). The option `cvid_vlans` stays for `get_vlans`
  and `get_interfaces_vlans`. What this file says about `get_l2vpns` below
  describes that commit. Do not bring it back unasked.

The user's decisions behind this: API only for the getters - the SSH driver
`fe_ssh` (in the tree from 2026-11-27) was removed on 2026-12-07 (last
commit with it: `57ee679`; its CLI parsers and `test/ssh` are there).
Configuration management over SSH (in `main` from 2026-12-03: merge, replace
through `boot config choice` + reboot, rollback, commit confirm) was removed
on 2026-12-14 "for now": NetBox discovery does not need it. It is kept in
the history: commit `087bd60` (`config.py`, `file_transfer.py`, the merge
diff and log parsers of `cli_parsers.py`, `test_config.py`,
`test_file_transfer.py`, its docs). Do not bring either back unasked.

Tested live on Fabric Engine 9.4.0.0 (two GNS3 VMs, 2026-12-05 - 07):
NAPALM's getter suite on both switches, ping / traceroute, connecting by
name (and, with the code of commit `087bd60`, eleven configuration
management scenarios with reboots). Not tested: hardware, other releases
with the current code, enhanced secure mode.

### Branches

| Branch | What |
|--------|------|
| `main` | the driver |
| `archive/full` | everything of the first SSH driver together (2026-11-21): the configuration templates for `load_template` (`set_hostname`, NTP, SNMP) and `set_users` / `delete_users`, neither ported; it is an ancestor of `main` |

Deleted on 2026-12-23 (the user's decision): the local branches
`feature/l2vpn` and `feature/config-ssh`. Both pointed at commits of
`main`'s history (`1b34b5f`, `087bd60`), so nothing is lost:
`git checkout <commit>` shows the code.

Deleted on 2026-12-14 (the user's decision, after a check for anything
useful): `feature/openapi`, `feature/file-method`,
`feature/replace-rollback`, `feature/commit-confirm`, `feature/templates`,
`feature/users` (slices of what `archive/full` holds in its later form) and
the merged `claude/*` branches of the cloud sessions. A local commit of one
of them that was never pushed (`a7aa60d`) had two fixes `main` lacked, now
ported: the password guard also refuses abbreviations (`usern add`, `cli
pass`; the CLI runs them), and a sanitized configuration keeps `lacp key
<id>`.

`origin/main` was at times an API-only line written in cloud sessions
without a switch; it was merged on 2026-12-05 and 12-06 keeping this tree,
with its fixes ported. Its plan for an API-only layout is `docs/DESIGN.md`
in commit `bc227b3`; it does not describe this tree.

## Layout

| Path | What |
|------|------|
| `src/napalm_fe/base.py` | `FEDriverBase`: what a getter makes of the data (facts' `interface_list`, LLDP summary, filters, route selection) and the hooks `fe.py` implements |
| `src/napalm_fe/fe.py` | `FEDriver` (`fe`): connection and getters |
| `src/napalm_fe/openapi.py` | HTTPS session to the OpenAPI (name lookup, token, GET, POST operations, `Date` header, TLS retry) |
| `src/napalm_fe/openapi_parsers.py` | Pure converters from API JSON to NAPALM structures |
| `src/napalm_fe/cli_getters.py` | `CliGetters` (mixin): the getters that read CLI text, `cli()`, `get_config` |
| `src/napalm_fe/cli_parsers.py` | Pure parsers of CLI output |
| `test/unit/` | `mocked_data/<test>/<case>/` holds the raw API response per request (`.json`, optional `.date` = the reply's `Date` header; a request without a file is answered 404), the CLI operation's text per command (`.txt`, no banner) + `expected_result.json`; `openapi/` a trimmed 9.4 schema and the list of supported operations; `test_schema.py` checks every JSON file against the schema and that a getter only reads fields the schema has; `test_replay.py` runs NAPALM's suite with the real driver and session against a local HTTPS server that replays `mocked_data` in the switch's wire format and answers 403 to anything that is not a read (GET, token, ping / traceroute, `show` / `more`) |
| `docs/fe.rst` | User docs in the format of NAPALM's `docs/support/<driver>.rst`; keep in sync with the code |

## Commands

```bash
pip install -e ".[dev]"
pytest --cov                     # must stay green, coverage >= 85 %
ruff check . && ruff format --check .
mypy src
```

CI installs the versions of `uv.lock` (`uv sync --locked --all-extras`, then
`uv run ...`; uv, lock file, `CONTRIBUTING.md` and `AUTHORS` since
2026-12-23, as NAPALM and the community drivers have them). After a change
of the dependencies in `pyproject.toml` run `uv lock` and commit the lock
file, otherwise `--locked` fails. The lock file is refreshed by hand
(`uv lock --upgrade`; the user's decision, 2026-12-23: no automatic
refresh by Renovate, as NAPALM does it; Renovate's config stays the
default). The workflows pin the uv version (`version:` of `setup-uv`,
which Renovate updates) and run twine from the lock file. One CI job tests the lowest supported
versions (`napalm==5.1.0`, `requests==2.28.0`): NAPALM 5.0.0 does not work
(its `models` has the name `BPGConfigGroupDict`, a typo fixed in 5.1.0, and
it needs `pkg_resources`).

Run all of them before every commit and only commit when they pass (use
`set -o pipefail` if you pipe pytest output).

## Conventions

- Getters read GET endpoints where the API has the data. What it has no
  endpoint for goes into `cli_getters.py`: a `show` command (sent through
  the API's CLI operation) and a parser in `cli_parsers.py`. A parser needs
  the command's real output first.
- No SSH in the driver.
- Transport code stays in a few primitives (`_api_get`, `api.post`, `_cli`).
  Converters return plain data and live in `openapi_parsers.py` /
  `cli_parsers.py`.
- Every converter change needs a real API response / CLI output that covers
  it, in `mocked_data/` or inline in a unit test. Inventing content is not
  allowed; trimming is fine.
- Values the switch does not report are `-1` / `-1.0` / `""`, never guessed.
- Do not refer to other NAPALM drivers and do not name hardware models in
  code, tests or docs; the driver targets the OS.
- Types: `mypy --strict` (set in `pyproject.toml`; only subclassing NAPALM's
  untyped classes is allowed), built-in generics and `X | None`, every
  `dict` / `list` with its arguments (`dict[str, Any]` for API JSON). Ruff
  rules `E, F, W, I, B, UP, SIM, RUF, C4, PT`. Coverage counts branches.
- Python 3.10+ (CI tests 3.10 - 3.15; checked locally in `python:<v>-slim`
  containers, 2026-12-06: tests and mypy pass on 3.10 - 3.15).

## Working with a test switch

1. **Capture** (read-only): save the raw response of each request of a
   getter into `test/unit/mocked_data/test_<getter>/<case>/<file>.json`;
   `<file>` is the path with every character that is not a letter or digit
   replaced by `_` (`/v0/state/system` -> `_v0_state_system.json`). Remove
   `debugLog` from error bodies. CLI getters: the text the CLI operation
   returns per command (`show ntp statistics` -> `show_ntp_statistics.txt`).
   Name the case after the software (`fabric_engine_9.4_lab`). In the local
   lab `capture.py` does this.
2. **Anonymise and review** before anything else: hostnames (own and LLDP
   neighbours), domain names, IP addresses (192.0.2.0/24, 198.51.100.0/24,
   example.com), serial numbers, SNMP communities, account secrets and user
   names, consistently across all files of the case. API responses contain
   secrets (`configuration/snmp` has the communities in plain text). Never
   commit unreviewed output or credentials.
3. **Expected results**: `expected_result.json` may be generated with the
   patched driver of `conftest.py`, but check every value against the raw
   response by hand. If a value is wrong, fix the converter, not the JSON.
4. **Live getter check**:

   ```bash
   NAPALM_TEST_MOCK=0 NAPALM_HOSTNAME=<ip> NAPALM_USERNAME=<user> \
   NAPALM_PASSWORD=<pw> NAPALM_OPTIONAL_ARGS='{"port": 9443}' \
   pytest test/unit/test_getters.py
   ```

   A getter that fails, or returns nothing where the switch has data, is a
   bug. Some tests need data on the switch (`get_route_to`: a BGP route
   `1.0.4.0/24`; ARP entries).

### Safety rules

- Against a switch: only GET requests, the token request and the ping /
  traceroute operations (API); `show` / `ping` / `traceroute` / `more`
  (SSH) - unless the user allows writing. The user allowed writing on the
  lab switches (2026-11-27).
- Never save the configuration and never run `save config`, `boot`, `reset`,
  `delete`, `copy` or `source` on a switch that is not a lab switch.
- Configuration management tests (commit `087bd60`; they save, reboot
  and change the boot config choice) only on fe2 of the local lab. Restore it afterwards: delete
  `/intflash/config.cfg`, `napalm_rollback.cfg` and `napalm_candidate.cfg`,
  check that the boot config choice is `/intflash/config.cfg`, `reset -y`
  into the factory state, then the steps of `lab_init.py` for that switch
  (console login with the forced password change, `openapi local-mgmt
  enable`, `labcfg/fe2.cfg`, accounts).
- Never send `ping ... -s` (continuous ping; Ctrl-C ends it).
- Never call `auth-token/:disable` / `:enable`: undocumented, they may switch
  token authentication off for the whole switch.
- Never send a command that asks for a password (`username ...`, `cli
  password ...`) through the API's CLI operation: on 9.4 the main process
  crashed and the switch rebooted. The driver does not use that operation;
  a merge refuses such lines.
- CLI help (`?`) over SSH only in a session of its own: write `<command> ?`
  without a newline, read, send Ctrl-U, disconnect. The line stays in the
  input buffer and a later newline runs it. Never for commands that change
  something.
- Never log or store API error bodies unfiltered: `debugLog` holds the
  decoded token. Tokens and passwords never go into the repository.

## What was found out about Fabric Engine

Fabric Engine 9.4.0.0 unless a release is named.

### OpenAPI

- Exists from 9.3.1 and needs a Premier (or Pilot / Platform ONE) license:
  9.1 / 9.2 have no `openapi` command, the 9.3.0.0 GNS3 image refuses it
  (`Software License Violation`). Enabled with `application` / `openapi
  local-mgmt enable`; it then takes up to ~3 minutes until TCP 9443 answers,
  also after every reboot. From 9.4.2 the API needs no license (the user's
  information, 2026-12-06; the lab runs 9.4.0.0).
- TLS 1.2 and 1.3. A handshake with SNI is ended by the switch (`EOF
  occurred in violation of protocol`; 9.3.2 too, per Extreme's Ansible
  collection), so the driver connects to the name's address. The API
  server has its own certificate, `/intflash/openapi/cert.pem` + `key.pem`,
  generated when the API is first enabled (subject `CommonNameOrHostname`,
  no subject alternative name): it cannot pass a name check, whatever
  `ssl_verify` is. It is not the switch's default TLS certificate (`show
  certificate cert-type default-tls-certificate`: `CN=*.extremenetworks.com`),
  the PKI commands (`certificate subject` / `generate-csr` / `install-file`)
  do not touch it, and `configuration/certificates/switch-cert/applications`
  answers 404 "The requested URL is not available in this OS version". Lab
  test of `ssl_verify` (2026-12-06, fe1, restored afterwards): the two files
  replaced by a certificate of a test CA (SAN `fe1.example.com`,
  `localhost`, `127.0.0.1`), API switched off and on - names and the address
  in the certificate verify (the connection still goes to the address,
  without SNI), another name and an unknown CA are refused. Python 3.13+
  verifies strictly: a certificate without an authority key identifier is
  refused ("Missing Authority Key Identifier").
- `no openapi local-mgmt enable` / `openapi local-mgmt enable` under a
  running session: `is_alive` is false and getters raise
  `OpenApiUnreachable` (a `ConnectionException`) while it is off; about 20 s
  after it is on again the same session works without `open()`.
- Extreme's collection retries the TLS record errors
  `DECRYPTION_FAILED_OR_BAD_RECORD_MAC` and `LENGTH_MISMATCH`; the driver
  does the same (not seen in the lab).
- `ssl_verify=False`: urllib3's `InsecureRequestWarning` is muted with a
  permanent filter for the switch's address only. Muting around each request
  (`warnings.catch_warnings`) is not thread-safe: with several sessions in
  threads (the discovery agent) the warning came through and the agent logged
  it at level ERROR (reproduced with four threads, 2026-12-05).
- Token: `POST /v0/operation/auth-token/:generate` with username and
  password -> `{"token", "ttl": 86400}`, sent as `X-Auth-Token`. Basic auth
  is in the schema but refused. A wrong password is 401 `Invalid username or
  password`.
- What `fe` does depends on the reply's HTTP status (`OpenApiSession._send`;
  every path checked live, 2026-12-06):
  - 401: the token expired - a new token, the request again, once. A login
    answered 401 is a wrong password (`ConnectionException`).
  - 429 `"Client generic API limit reached"` (no `Retry-After`): more than 3
    requests of this client address are on the way (`perClientMaxRequestCount`
    of `state/capabilities/openapi`; the client is the source address, not
    the token). The request was not carried out: it is sent again with
    growing pauses (0.25 s doubling to 4 s) until the session's timeout is
    used up. 20 parallel sessions and three parallel processes finished
    without an error. A fixed gate of three requests per process was tried
    and dropped: not faster (73 s against 72 s for 12 sessions) and blind to
    other processes.
  - anything else (400 malformed request, 404 no such object or no such
    endpoint, 422 refused value, 5xx): `OpenApiError` with `status`,
    `error_code` (the body's `errorCode`) and `message` (`errorMessage`);
    never repeated. Callers decide by the status: ping / traceroute return
    the switch's message as `error` for 400 / 404 / 422 and raise for the
    rest; `is_alive` is false only for a 401 that a new login did not cure;
    `_api_get(path, missing=...)` turns the 404 of an endpoint a release
    does not have into a default, for data a getter only adds
    (`link-flap-detect`, `capabilities/system/ports`, `state/route` in
    `get_interfaces`, `mlag/peers`).
  - Extreme's Ansible collection does the same in substance: every status
    of 400 or more is raised with the status as the error's code, 401 leads
    to a new login, 404 of an optional endpoint is "no data", only the two
    TLS record errors are retried, and a write whose answer is unknown is
    not sent again. It has no handling of 429.
- The `Date` header of a reply is the switch's clock (used for
  `last_flapped`; the VM's clock differs from the host's).
- Names: ports `1:1` (CLI `1/1`); speeds are strings (`"1000M"`);
  `sysUpTime` in 1/100 s. MLTs are `interfaceType: LAG` + `interfaceName:
  "1"` in `mac-fdb` and `vlan/*`, but `ip-arp` has the MLT's *name* in
  `port` (mapped through `configuration/lag`). A brouter port has an
  internal VLAN (`vlanType: BROUTER`); only `configuration/vlan/ports`
  marks it as brouter correctly. VRF names are stored in lower case and the
  operations only accept that spelling.
- No paging needed: `state/route` (3015 routes), `mac-fdb` (712) and
  `ip-arp` (232) came back complete and equal to the CLI without `start` /
  `count` (both parameters work).
- Not in any GET endpoint (full 9.4 schema searched; `fe` uses the CLI
  operation for these): interface counters,
  CPU, memory, temperature, BGP, NTP state, the configuration as text, MTU
  of a port (`configuration/forwarding` `l2mtu` is the system MTU), MAC
  addresses of VLAN interfaces. Counters and CPU exist only in the telemetry
  the switch pushes to its own agent (`subscription/stats`).
  `state/system/debug-stats` has API statistics only. `state/system/reboot`
  (read by Extreme's collection, which tolerates a 404) does not exist on
  9.4.0.0: not in the schema, not in `state/capabilities/urls`, 404. Only
  the operations `operation/system/reboot/:schedule` / `:cancel` exist, so
  a scheduled reset cannot be read. `state/system-services` exists (cloud
  connector, IQ agent, SSH / Telnet / FTP state); no getter needs it.
- `state/vlan` is the port view of a VLAN: one without active ports is
  `DOWN` even when it reaches the fabric through an I-SID and its IP
  interface is up (the vIST VLAN; `show ip interface`: OPER up). The API has
  no state of a VLAN's IP interface; `state/route` has an `ACTIVE` `DIRECT`
  route with the `vlanId` exactly when it is up (checked with a VLAN
  interface that was down: no route), so `get_interfaces` uses that.
- `state/link-flap-detect` `lastLinkFlapTime`: Unix time of a port's last
  link change, 0 if none since the boot.
- Ping operation `POST /v0/operation/system/ping/<IPv4|IPv6|hostname>/host/
  <host>/:transmit`: body `count`, `datasize` (28 - 9216, 422 otherwise),
  `timeoutInterval`, `vrf`, `sourceIpAddress`, `interface`
  (`{"interfaceType": "VLAN", "vlanId": 10}` or `"GIGABITETHERNET"` with
  `"port": "1:3"`). Without an answer the reply is only `{"isTimeout":
  true}`. Any other spelling of the host type is 400; a name the switch
  cannot resolve is 422 `Failed to resolve host`. An earlier note that
  `timeoutInterval` makes every ping time out was wrong (measured while the
  lab had the storm described below). Traceroute: same path with
  `traceroute`, body `TTL`, `waitTime`; it answers only when it is done,
  `3 * waitTime` seconds per hop without a reply (TTL 30: 180 s).
- The CLI operation (`POST /v0/operation/system/cli`, a list of commands):
  `fe` uses it for `show` commands and `cli()` (`OpenApiSession.cli`,
  `FEDriver._cli`). It returns the CLI's text without the banner, starts
  every request in privileged EXEC mode, rejects pipes, answers (y/n)
  questions itself and counts any output containing "Error" as failed
  (`statusCode`; the driver checks the text instead). Checked live
  (2026-12-06): counters, BGP, NTP statistics and both configurations equal
  what an SSH session shows, in 0.1 - 0.4 s each. It is sent once (no retry after a TLS
  failure), and `_cli` refuses commands that ask for a password, also
  abbreviated (`cli_getters.asks_for_password`). Also
  checked that day: both switches and a factory-default one (no BGP, no
  VLANs: every getter works), `more` of a saved
  startup configuration and `startup_config_file` (also a missing file),
  NAPALM's live suite (38 passed), a discovery run and the configuration
  capture.
- Accounts (`configuration/accounts`): six default accounts plus up to
  seven; secrets are returned encrypted (`********` for accounts created
  later). `POST` ignores `enabled: false` (a `PATCH` with only `enabled`
  works); levels `READ_ONLY` / `ADMIN_LIMITED` / `ADMIN`.

### CLI over SSH

- Netmiko does not enter privileged EXEC itself; NAPALM's `_netmiko_open`
  does. Every command's output starts with the `Command Execution Time`
  banner (the switch's clock; `get_config` removes it), large tables with
  `Please widen the terminal ...`.
- An SSH session gets no log messages (`logging screen` is a setting of the
  session, off by default over SSH, on at the console).
- `ping <dest> [datasize <28-9216>] [count <n>] [-t <1-120>] [vrf <name>]
  [source <ip> | interface gigabitEthernet <port> | interface vlan <id>]`,
  only in this order. One probe prints only `<host> is alive`. Refusals are
  not uniform: `Unknown Destination: <name>`, `Invalid Vlan Id.`, `Error: No
  IP address configured on outgoing interface`. `traceroute <dest> [-m
  <ttl>] [-w <wait>] [vrf <name>] [source <ip>]`.
- `show ip route vrfids 0-512` has one table per VRF; MgmtRouter's routes
  are in `show mgmt ip route`. `show ipv6 neighbor` prints two lines per
  entry and addresses uncompressed. `show vlan members` lists an MLT's
  ports, not the MLT (`show mlt` maps them; an LACP MLT without active links
  has no members there). `show interfaces gigabitEthernet` has every port
  table; `Port Vlans` is printed twice. The CLI has no MTU of VLAN
  interfaces and no speed of the management port.
- SNMP community strings are never displayed by the CLI.
- `show cli username` lists the accounts. Commands that change accounts ask
  for passwords interactively and have no non-interactive form.

### Configuration

What the configuration management of commit `087bd60` was built on.

- Fabric Engine cannot replace the running configuration. `boot config
  choice primary config-file` / `backup-config-file` (both
  `/intflash/config.cfg` by default) survive a reboot without `save config`.
  The switch checks the whole primary file before applying it: with a
  missing file or one invalid line it applies nothing of it and boots the
  backup file. Log (`show logging file event-code <code>`): `0x00034594`
  System boot, `0x00004596` Booted with PRIMARY, `0x00004640` Booted with
  PRIMARY BACKUP boot config source.
- `save config file <file>` to an existing file asks `overwrite (y/n) ?`; so
  do `copy` and `delete`. While a save runs, `show running-config` answers
  `Another show or save in progress`.
- `reset -in <d:hh:mm | hh:mm | mm>` asks `(y/n)`; `reset -cancel`. No
  `show` command displays a scheduled reset: `has_pending_commit()` reads
  the log (`0x0003068e` scheduled, `0x0003068f` cancelled, newer than the
  last boot). The switch writes these entries a few seconds late, so the
  driver waits for them (`_wait_for_log`). The VM's log only holds entries
  since the last boot.
- Some lines that are already configured are rejected when sent again (`ip
  vrf test vrfid 1`: `Error: VRF ID already exists`), so a merge sends only
  the lines that change something. `ip vrf <name>` is not a context (`router
  vrf <name>` is); `enable` is a real line in the `mgmt` contexts. A
  rejected merge line leaves the lines before it applied.
- SCP uploads work, but the switch closes the channel without the final
  acknowledgement; the driver checks size and MD5 (`file-checksum md5`)
  instead.
- A reboot takes about 3.5 minutes on the VM; the API answers a few minutes
  after SSH. With a saved configuration the changed `rwa` password survives
  a reboot; after a factory boot the forced password change comes back.
- `sys name X` shows up in the running config as `prompt "X"`.

### Interface names and NetBox discovery

- Names are the CLI's, the same in every getter: ports `1/1`, MLTs `MLT-1`,
  `Vlan10`, loopbacks `Clip1`, `mgmt-oob`; `get_interfaces` lists ports,
  MLTs, VLAN interfaces, loopbacks, then the management port. A brouter
  port's IP is reported on the port.
- orb-agent (`device_discovery`) needs `get_facts`, `get_interfaces`,
  `get_interfaces_ip`, `get_vlans` (it accepts string or int keys),
  `get_config` for the configuration capture, and uses the optional
  `get_interfaces_lag`, `get_interfaces_vlans`, `get_modules` and
  `get_network_instances` when a driver has them. NAPALM's
  `test_method_signatures` rejects public methods `NetworkDriver` does not
  have, so `test_getters.py` adds exactly the optional ones to the check
  (`DISCOVERY_GETTERS`).
- `get_modules` (2026-12-05): `{"members": {None: {"bays": [{"name",
  "position", "module": {"model", "serial", "type", "description",
  "sub_bays"}}], "interfaces_by_bay": {}}}}`, types `linecard`,
  `supervisor`, `fan`, `psu`, `transceiver`. Implemented for the power
  supplies (`Ps#<unit>`; the CLI's "Part Number" is the API's `modelName`;
  serial numbers are empty on the VM). Checked with the agent's own
  `translate_data` in the `orb-agent-fe-develop` image: 2 module bays + 2
  modules. Fan trays have no model in the API or the CLI (not emitted: the
  agent would create a module type "Unknown"). Not implemented for lack of
  real data: uplink modules (`state/system` `cards[].vims[]`: `type`,
  `partNumber`, `serialNumber`), transceivers (`state/transceiver/{port}`:
  `vendorName`, `partNumber`, `vendorSn`; the VM answers `populated: false`
  on 1:25 / 1:26), line cards of a multi-slot chassis. Transceivers
  (2026-12-07, `fe` only): one bay per populated port, named like the port,
  model `partNumber`, serial `vendorSn`, type `transceiver`,
  `interfaces_by_bay` `{bay: [port]}`. Run through the agent's translator
  with the 9.4.2 test data (2026-12-07): `discover_modules: linecards`
  drops transceivers, `full` gives the two modules and links interfaces
  1/55 and 1/56 to them. A built-in
  power supply (9.4.2 hardware, `unitType: FIXED`) has `--` as `modelName`,
  `serialNumber` and `revision`, a `partNumber` and no input / output
  fields (`powerMeasurementCapability: false`): `--` counts as not
  reported, so it gets no bay (`test_get_modules/fabric_engine_9.4.2`).
  What `show sys-info` prints for it is not known.
- `get_chassis_members` (2026-12-05, the user wants the vIST pair in
  discovery): the agent's own contract is a stack - two or more members
  behind one address; it renames the device to `<hostname>-<id>`, creates
  the other members without interfaces and needs every serial number. A
  vIST peer is a separate switch with its own discovery run, known only by
  address and IS-IS system ID. So the driver returns one member (the switch
  itself: `id` 1 = split-BEB primary, 2 = secondary) plus a `name` both
  peers compute alike (`vist-<system IDs ascending>`) and a `peer` block.
  The released agent ignores that (fewer than two members: single device).
  The agent change is on the local branch
  `feat/device-discovery-mlag-peer-chassis` of `~/vms/netbox/orb-agent-src`
  (one commit on `origin/develop`, not pushed; its 3110 tests pass): a named
  single member makes the device join the virtual chassis `name` at
  position `id`. End to end in the NetBox lab with the image
  `orb-agent-fe-vist` (two runs): one virtual chassis without a master,
  fe1 at position 2 and fe2 at 1, names and 66 interfaces unchanged, 4 PSU
  modules; the second run changed nothing. `state` is `chkptState` in the
  API and `IST STATUS` in the CLI - both `down` in the lab; that they also
  agree when the IST is up is not verified. More runs (2026-12-05): the
  released agent with the new driver ingests as before; after the
  vIST was removed on fe2 the driver returns `None` and NetBox keeps fe2
  in the virtual chassis (the agent does not clear a membership). Removing
  a vIST: `no router isis enable`, `no virtual-ist peer-ip`, `router isis`
  `no spbm 1 smlt-peer-system-id` (and the virtual B-MAC back to zero
  before IS-IS can be enabled again).
- Airflow (2026-12-07, the user wants it on the switch and on each
  module): the API has `airFlowDirection` per fan tray
  (`state/system/fans`) and per power supply (`FRONT_TO_BACK`,
  `BACK_TO_FRONT`, `LEFT_TO_RIGHT`, `RIGHT_TO_LEFT`, `UNKNOWN`); the CLI
  shows `F2B` / `B2F` in `show sys-info fan`. `get_modules` reports it in
  NetBox's values: `airflow` of the member = the fan trays' direction
  (`mixed` if they differ), `airflow` of a power supply module = its own;
  `""` if not reported and for transceivers. NAPALM's `get_environment`
  has no field for it. NetBox has airflow on device, device type and module
  type, not on a module. The agent needs a change: local branch
  `feat/device-discovery-airflow` of `~/vms/netbox/orb-agent-src` (one
  commit on `origin/develop`, not pushed; its tests pass) sets the device's
  airflow (standalone device, only with `discover_modules`) and the module
  type's; `lab/vist-airflow` merges it with the vIST branch for the image
  `orb-agent-fe-airflow`. End to end in the NetBox lab: fe1 / fe2
  `rear-to-front`, module type `XN-ACPWR-1100W-FB` `front-to-rear` - what
  the VM reports; whether hardware reports consistent values is open. The
  9.4.2 test case has no fan state (not captured): its device airflow is
  `""`; its built-in power supply reports `LEFT_TO_RIGHT`.
- L2 VSNs (2026-12-10, the user wants VLAN + I-SID in NetBox as L2VPN, and
  ports that are members of an I-SID without a VLAN terminated on the
  interface): `configuration/spbm/l2/isid` has `cvlan` (`isid`, `name`,
  `platformVlanId`), `suni` (`endpoints[]`: `cvid`, `portMembers`,
  `lagIds`; untagged traffic is `cvid: 4096`; an MLT endpoint has the MLT's
  ID in `lagIds` and no ports) and `tuni` (`portMembers`, `lagIds` on the
  I-SID itself); `.../isid/cvlan` etc. are the three parts alone.
  `origin`: only `["CONFIG"]` seen; the schema also has `DISCOVER-LOCAL`,
  `EAP-LOCAL`, `AUTO-SENSE`, ... - whether such dynamic I-SIDs should be
  imported is open, they are not filtered. Every switch has the onboarding
  I-SID 15999999 on VLAN 4048 and the S-UNI I-SID `FAN-ISID` 16777001
  without endpoints. `spbm/l3vsn/vrf` has the I-SID per VRF (only
  GlobalRouter with `isid: 0` seen; not read). `mvpnIsid` in
  `configuration/vlan` is the multicast VPN I-SID, not the VLAN's.
  CLI: `vlan i-sid <vlan> <isid>`; S-UNI: `flex-uni enable` on the port /
  `interface mlt`, then `i-sid <id> elan` + `c-vid <id> port <p>` / `c-vid
  <id> mlt <id>` / `untagged-traffic port <p>`; T-UNI: `i-sid <id>
  elan-transparent` + `port <p>` - the port must not have flex-uni (`Cannot
  config Switched UNI port in other mode`); `i-sid name <id> "<name>"`;
  `show i-sid` lists all. A flex-uni port is `TRUNK` without VLANs in
  `configuration/vlan/interfaces` (`get_interfaces_vlans`: `trunk`, no
  VLANs).
  `get_l2vpns` returns `{"<isid>": {"name", "type": "spb", "vlans": [vid],
  "interfaces": [port / MLT]}}`. The agent has no L2VPN code: local branch
  `feat/device-discovery-l2vpn` of `~/vms/netbox/orb-agent-src` (on
  `origin/develop`, not pushed; its tests pass) adds the option
  `discover_l2vpns` and emits `L2VPN` (no slug: NetBox's own stays) +
  `L2VPNTermination` on the VLAN and on each interface (NetBox: one
  termination per VLAN / interface, so an interface in two L2VPNs gets
  none). Diode matches an L2VPN by its unique name. Run through the agent's
  translator with real output: 26 L2VPNs + 26 VLAN terminations (the other
  lab's fe1), and fe2 with the UNI test below: 8 L2VPNs, 3 VLAN and 4
  interface terminations (`1/11`, `1/13`, `1/14`, `MLT-3`), `1/12` (C-VIDs
  in two I-SIDs) left out with a warning.
  End to end (2026-12-10, both lab switches, image `orb-agent-fe-l2vpn` =
  released agent + the branch's `device_discovery` + this driver, into the
  test NetBox below): 8 L2VPNs (`users` / `servers` once for both
  switches), 7 terminations - VLANs 10, 20, 4048 and fe2's `1/11`, `1/13`,
  `1/14`, `MLT-3`; the interface's `l2vpn_termination` is set; `FAN-ISID`
  has none; NetBox made the slugs. A second run: no L2VPN change. Open: a
  multi-site check (VLANs in per-site groups -> one termination each on
  the shared L2VPN), a renamed I-SID (a new L2VPN; the old one stays), the
  branch is not merged into a lab branch with vIST / airflow.
  The VLAN-only test case (`fabric_engine_9.4_vlans`) came from the lab of
  `~/extreme-fabric-tofu` (same GNS3 server, another project; fe1 / fe2 on
  OpenAPI 127.0.0.1:945N, SSH 221N, credentials in its
  `environments/lab/secrets.env`): it is not this repository's lab - GET
  requests only there, and the NetBox on 127.0.0.1:8000 is that project's
  source of truth while it runs (it defines L2VPNs of type SPB and pushes
  them to the switches).
- The agent names the platform `<DRIVER> <os_version>`; only the policy can
  change that (`docs/fe.rst`).

## Open items

1. Hardware and other 9.x releases with the current driver: `show
   sys-info`, `show interfaces gigabitEthernet`, `show khi performance`,
   multi-slot output of `get_environment`. (The first SSH driver passed the
   getter suite on 9.1.0.0 - 9.4.0.0 VMs in 2026-11.)
2. Transceivers: `fe` has `get_optics` and transceiver bays in
   `get_modules` (2026-12-07), written from three `state/transceiver/{port}`
   responses the user pasted from a 9.4.2 switch with transceivers (optical module
   with `ddi` on 1:55, direct attach cable without on 1:56, `{"populated":
   false}` on 1:52) and its `v1/state/ports` (trimmed, MAC addresses
   replaced; ports 1:49 - 1:51 are not in it: reserved for SPBM and not
   usable, the user's information):
   `test_get_optics/fabric_engine_9.4.2` and inline in
   `test/unit/test_discovery.py`. On 9.4.2 ports have
   `operDuplex: NONE` without link, `disabledReason` and
   `rateLimitDropCounter`, which 9.4.0.0's schema lacks (`NONE` was added
   to the trimmed schema with a comment). A port with a transceiver but
   without link has `transceiverType` set in `v1/state/ports` (`SR`), an
   empty one `NONE`. The ports
   asked are those with `connectorType: TRANSCEIVER` in `v1/state/ports`;
   others answer 422 "not a transceiver port". Open: a live run on such a
   switch, a multi-lane transceiver (`ddi.qsfpRx1-4` /
   `qsfpTx1-4`, not read), a run into NetBox with transceiver modules.
   What the 9.4 VM cannot provide besides: an IPv6 data
   plane (only the switch's own neighbor entries), LACP partners, NTP
   synchronisation. Implement and capture these only with real data.
3. Brouter ports and tunnels in `show ipv6 address interface` (`B-` / `T-`
   in its `VID/BID/TID` column).
4. Enhanced secure mode (`boot config flags enhancedsecure-mode`): other
   accounts and roles, login behaviour untested.
5. A supported way to give the OpenAPI a certificate with the switch's name
   (none on 9.4.0.0; see "OpenAPI").
6. A release that has `state/system/reboot` (9.4.0.0 has not): it could
   replace the log reading of `has_pending_commit()`.
7. L2VPNs: L3 VSN I-SIDs are not reported. A port with C-VIDs in several
   I-SIDs gets no interface termination in NetBox (one per interface);
   with the option `cvid_vlans` the C-VIDs are VLANs and terminate there.
8. Not implemented: probes (the API's `service-probe` is an on-demand
   check in a VLAN - DNS, gateway, script - without schedule or statistics)
   and firewall policies (filter ACLs only in the CLI, no zones; no core
   NAPALM driver has the getter). `get_ntp_peers` returns `{}` (2026-12-23,
   the user's decision: strict, as the drivers that tell peers from
   servers); configuration management, `set_users`
   and templates (branches above).

## Local lab (this machine)

Rootless: distrobox `gns3lab` with gns3-server 3.0.6 (API v3 on
127.0.0.1:3080), files in `~/vms/gns3`, credentials in `credentials.txt`
there (never in git).

- `./lab_up.sh` starts the server, gateways and nodes and runs
  `lab_init.py`. The switches never save their configuration, so run it
  after every start (about 10 minutes).
- `fe1` / `fe2`: Fabric Engine 9.4.0.0 VMs. OpenAPI on 127.0.0.1:944N, SSH
  on 220N. Links: 1/1-1/2 static MLT 1, 1/3 brouter in VRF `TEST`, 1/4
  auto-sense fabric, 1/5 access, 1/6 trunk (`labcfg/feN.cfg`). fe1 has BGP
  (AS 65001) with fe2, srv1 and 192.0.2.99 (never up) and static routes;
  accounts `netops` and `monitor` come from `lab_init.py`.
- `srv1`: Alpine VM on fe1 1/9 (VLAN 10, 192.0.2.10: chrony, lldpd, FRR AS
  65010 announcing 1.0.4.0/24, 1.0.4.128/25 and 8.8.8.8/32 for NAPALM's
  route and ping tests) and with an LACP bond on fe2 1/9-1/10. Setup in
  `/etc/local.d/lab.start` (source: `srv1-seed/user-data`; the seed ISO is
  only read again after `instance-id` in `meta-data` changes).
  `srvcmd.py '<cmd>'` runs a command on its console and expects a logged-in
  shell: after a boot log in as `alpine` first (password in the seed).
- `feapi.py N get <path>` / `cli "<cmd>"` / `config <file>` for manual
  requests (`config` stops at the first failed line); `capture.py N <case>
  [test ...]` writes `mocked_data` with the real
  driver - review every value afterwards.
- IPv6 multicast storm (2026-12-05 / 06): the VMs' data plane floods IPv6
  multicast frames (destination `33:33:...`: MLD, neighbor discovery, ping
  to `ff02::1`) without the loop prevention it applies to everything else.
  With two links between fe1 and fe2 such a frame circulates for ever
  (~5000 packets/s, both VMs at 120 % CPU, 110 ms RTT, packets to srv1
  lost, BGP flapping). Experiments: IPv4 broadcast, IPv4 multicast and
  unknown unicast do not loop; the switches' IPv6 settings (IPv6 on the
  VLAN, `ipv6 forwarding`) and the fabric link make no difference; one link
  between the switches: no storm; two plain trunk ports with spanning tree
  holding one in `Discarding`: storm over both links; static MLT: storm on
  one member link. Fix: a GNS3 packet filter on both fe1 - fe2 links
  (`PUT /projects/<p>/links/<id>` `{"filters": {"bpf": ["ether[0:2] ==
  0x3333"]}}`, stored in the project), so IPv6 multicast never crosses
  between the switches (the VM has no IPv6 data plane anyway). Diagnosis:
  `get_interfaces_counters` twice, a multicast rate on 1/1 or 1/2; shutting
  and enabling ports 1/1-1/2 on one switch removes a circulating frame.
- NetBox demo (2026-12-07): `~/vms/netbox/orb/agent-demo.yaml` is a policy
  for both switches with `discover_modules: full`; run it like
  `run_agent.sh` with the image `orb-agent-fe-airflow`.
- vIST test (2026-12-05, configured by hand on fe1 / fe2, not in `labcfg`,
  gone after a restart): VLAN 4000 with I-SID 1004000 and 10.99.0.1 / .2,
  `router isis`: `spbm 1 smlt-peer-system-id <peer's IS-IS system ID>` and
  `smlt-virtual-bmac` (IS-IS must be disabled for it), `virtual-ist peer-ip
  <ip> vlan 4000`, then `router isis enable` (it refuses while only one of
  peer system ID and peer IP is set). The split-BEB role is chosen by the
  switch. Result on the VM: IS-IS logs `SPBM smlt peer up`, but the IST
  stays down - traffic of the I-SID arrives in one direction only (fe2 to
  fe1), so the IST's TCP session cannot form. Real output for the *down*
  state exists: `show virtual-ist` (peer IP, VLAN, `IST STATUS down`,
  Master / Slave), `state/mlag/peers` (`localIpAddress`, `localVlanId`,
  `peerIdentifier`, `peerIpAddress`, `smltSplitBeb`, `chkptState: DOWN`),
  `configuration/mlag/peers` (`peerSysId`, `virtualBmac`, `vistVlanId`).
  Neither has the peer's serial number or model.
- `get_interfaces_lag` (2026-12-14): `state/lag` has no `memberPorts` for
  an LACP MLT without a partner (fe2's `srv1-bond`, 1/9-1/10: srv1's bond
  never comes up on the VM), `configuration/lag` has them. The getter read
  only the state, so NetBox got these ports without LAG and without VLANs
  (`get_interfaces_vlans` leaves MLT members out by the configuration). It
  now reads both. Found by capturing fe2 for the getters that only had an
  fe1 case (`fabric_engine_9.4_lab_fe2`, 23 tests, the lab's baseline
  configuration - `test_get_interfaces` / `test_get_l2vpns` of that name
  are older and have the UNI test).
- Option `cvid_vlans` (2026-12-21, the user's decision: their fabric keeps
  a C-VID to one I-SID everywhere): the C-VIDs of switched UNIs are
  reported as VLANs - `get_vlans` adds `<I-SID name>-<C-VID>` with the
  ports / MLTs, `get_interfaces_vlans` has them as tagged VLANs of the port,
  `get_l2vpns` has the C-VID in `vlans` and not the port in `interfaces`.
  Off by default: the switch has no such VLAN, and a C-VID is local to a
  port. Checked on fe2: the switch accepts C-VID 500 on 1/11 in one I-SID
  and on 1/17 in another, and a C-VID that is the ID of one of its VLANs
  (these endpoints stay in `interfaces`: `..._uni_conflicts`); it refuses a
  second C-VID of a port in the same I-SID (`Error: Switched UNI/Fabric
  Attach/EAPoL port cannot be configured for different c-vid for same I-SID
  or VNID`). A flex-uni port must not be auto-sense (`no auto-sense enable`
  first: `Manual configuration not allowed on Auto-Sense port`). End to end
  with the unchanged agent branch `feat/device-discovery-l2vpn` (image
  `orb-agent-fe-l2vpn`, test NetBox): VLANs 500 / 501 / 600 / 700 created
  and terminated on their L2VPNs, 1/12 tagged 501 + 600, 1/13 (untagged)
  and 1/14 (transparent) terminated as interfaces, no warning. Test data:
  `fabric_engine_9.4_lab_fe2_uni` with `expected_cvid_vlans.json` beside
  `expected_result.json` (`test_discovery.py`).
  The name of such a VLAN (the user, 2026-12-21: the VLAN name of the
  switches, for the I-SID as well): a switched-UNI I-SID can have a VLAN
  (`vlan i-sid 501 20500` on an `elan` I-SID: `platformVlanId` in the
  `suni` entry; the switch then lists the UNI ports as members of that
  VLAN itself). A C-VID equal to that VLAN is that VLAN, with its name;
  only a C-VID without a VLAN on the switch is named `<I-SID
  name>-<C-VID>`. Option `l2vpn_vlan_names`: `get_l2vpns` names an I-SID
  like its VLAN (`..._uni_vlan`: VLAN 501 `kunde-a`).
- Agent PR for L2VPNs (2026-12-21): `netboxlabs/orb-agent` #934 "feat(device-discovery):
  discover L2VPNs and their terminations", from the fork's
  `feat/device-discovery-l2vpn`, rebased on `develop` (the state before is
  the local branch `backup/l2vpn-before-rebase`); its tests, lint and title
  checks pass. The maintainers closed it the same week: they want an issue
  before a PR and are careful about new options. The user did not want
  this PR opened: never open, comment on or push anything upstream without
  showing the exact text and getting a yes for that action. The airflow and vIST branches are still local. A run with
  the rebased agent code and both driver options: 8 L2VPNs named like their
  VLANs (`users`, `servers`, `onboarding-vlan`), terminations as above.
- Both labs can run at once (2026-12-10). GNS3 gives console ports in the
  order nodes start, across projects: `lab_init.py` had 5000 / 5003 fixed
  and typed its logins into the other project's fe1 console (three failed
  logins there, nothing else). It now reads the ports from GNS3; never use
  a fixed console port.
- UNI test (2026-12-10, by hand on fe2, not in `labcfg`, gone after a
  restart): `vlan i-sid 10 10010`, `vlan i-sid 20 10020`; 1/11-1/13
  flex-uni, I-SID 20500 `cust-a` (c-vid 500 on 1/11, 501 on 1/12), 20501
  `cust-b` (c-vid 600 on 1/12, untagged on 1/13), 20600
  `cust-c-transparent` (T-UNI, 1/14), MLT 3 (1/15-1/16, flex-uni) with
  c-vid 700 in 20700 `cust-d`: `test_get_l2vpns/fabric_engine_9.4_lab_fe2`.
- `lab_init.py`'s console login can miss the `Login:` prompt of a switch
  that has just rebooted (it reads old console output); then log in on the
  console by hand, as its `console_setup` does.
- Ping and traceroute need a moment after a boot until ARP and BGP are up;
  `get_route_to` fails while the BGP session to srv1 is down.

Test NetBox (2026-12-10): `~/vms/netbox/l2vpn-test` is a copy of the
`netbox-docker` and `diode` directories with its own compose projects
(`podman compose -p nbt up -d` in `netbox-docker`, `podman compose up -d` in
`diode`: project `diodet`), its own network `nbt-lab` and ports (NetBox
127.0.0.1:8001, Diode 8091), empty database. Use it when the NetBox on
8000 is in use by another project (`~/extreme-fabric-tofu` keeps its
L2VPNs there and a discovery run of this lab would move their
terminations). Stopped after the test; the agent policy is
`orb/agent-demo.yaml` with the Diode port 8091 and `discover_l2vpns: true`.

NetBox + Diode lab: `~/vms/netbox` (rootless podman; NetBox 4.7 with the
Diode plugin on 127.0.0.1:8000, Diode on 8080, `orb/` with the agent image
and the policy for fe1). Every service needs `oom_score_adj: 100`, otherwise
rootless podman cannot `exec` into the containers; mounted config files
must be readable by the container user. A run gives 59 entities.
