# Contributing

Bug reports, test data from other Fabric Engine releases or hardware, and
pull requests are welcome.

## Reporting a problem

Open an issue with:

- the Fabric Engine release (`show software`) and the driver version,
- the getter and what it returned or raised,
- the API response or CLI output the getter reads. `docs/fe.rst` lists the
  endpoints and commands per getter.

Remove anything sensitive first: hostnames, domain names, IP addresses,
serial numbers, SNMP communities, user names, password hashes and tokens.
API error bodies contain a `debugLog` with the decoded token: delete it.

## Development

```bash
uv sync --locked --all-extras
uv run pytest --cov              # coverage must stay at 85 % or more
uv run ruff check . && uv run ruff format --check .
uv run mypy src
```

All four have to pass; CI runs them on Python 3.10 - 3.15 and once with the
lowest supported versions of the dependencies. After a change of the
dependencies in `pyproject.toml` run `uv lock` and commit `uv.lock`.

`uv.lock` holds the exact versions CI installs; it is not part of the
package. Nothing refreshes it automatically: run `uv lock --upgrade` now and
then, check that everything passes and commit it.

## Rules for changes

- The driver only reads. It sends GET requests, the token request, the ping
  and traceroute operations and `show` commands; the tests in
  `test/unit/test_replay.py` fail for anything else.
- A getter reads the API's GET endpoints where they have the data. What the
  API has no endpoint for is a `show` command with a parser in
  `cli_parsers.py`.
- Every change of a converter or parser needs real output of a switch that
  covers it, as a test case in `test/unit/mocked_data/` or inline in a unit
  test. Trimming is fine, inventing content is not. Anonymise it as
  described above, consistently across the files of a case (addresses from
  192.0.2.0/24 and 198.51.100.0/24, names under example.com).
- A value the switch does not report is `-1`, `-1.0` or `""`, never a guess.
- Getters return NAPALM's formats; NAPALM's own test suite checks them
  (`test/unit/test_getters.py`).
- Code is typed (`mypy --strict`) and formatted with ruff.
- Keep `docs/fe.rst`, `README.md` and `CHANGELOG.md` in step with the code.

## Test data

A test case is a directory `test/unit/mocked_data/test_<getter>/<case>/`
with the raw response of every request (`/v0/state/system` ->
`_v0_state_system.json`), the text of every command (`show ntp statistics`
-> `show_ntp_statistics.txt`) and `expected_result.json`. Name the case
after the software release. Check every value of the expected result against
the raw data by hand; if one is wrong, fix the converter, not the file.

## Releases

The maintainer tags `v<version>`; the release workflow runs CI, builds and
publishes to PyPI.
