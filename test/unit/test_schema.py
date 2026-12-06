"""Check the test data and the converters against the switch's API schema.

``test/unit/openapi/schema.yaml`` is a trimmed copy of the schema the switch
serves (Fabric Engine 9.4.0.0). Two checks per JSON file in ``mocked_data``:

* the file is a valid response of its path (types, enums, required fields),
  so a hand-written ``synthetic`` case cannot drift from the API
* the getter only reads fields the schema knows, so a misspelt or invented
  field name in a converter fails here and not on a switch
"""

import json
import os
import re

import jsonschema
import pytest
import yaml

from .conftest import PatchedFEDriver

HERE = os.path.dirname(__file__)
MOCKED_DATA = os.path.join(HERE, "mocked_data")

with open(os.path.join(HERE, "openapi", "schema.yaml")) as handle:
    SCHEMA = yaml.safe_load(handle)


def _sanitize(text):
    """Like NAPALM's ``sanitize_text``: the file name of a path."""
    return re.sub(r"[^a-zA-Z0-9]", "_", text)


RESPONSES = {
    _sanitize(path) + ".json": (
        path,
        item["get"]["responses"]["200"]["content"]["application/json"]["schema"],
    )
    for path, item in SCHEMA["paths"].items()
    if "application/json"
    in item.get("get", {}).get("responses", {}).get("200", {}).get("content", {})
}

# Arguments NAPALM's getter suite uses for the tests that take some
GETTER_ARGS = {
    "test_get_arp_table_with_vrf": ("get_arp_table", {"vrf": "TEST"}),
    "test_get_route_to": ("get_route_to", {"destination": "1.0.4.0/24", "protocol": "bgp"}),
    "test_get_route_to_longer": (
        "get_route_to",
        {"destination": "1.0.4.0/24", "protocol": "bgp", "longer": True},
    ),
}


def _json_files():
    for test in sorted(os.listdir(MOCKED_DATA)):
        for case in sorted(os.listdir(os.path.join(MOCKED_DATA, test))):
            for name in sorted(os.listdir(os.path.join(MOCKED_DATA, test, case))):
                if name.endswith(".json") and name != "expected_result.json":
                    yield test, case, name


def _cases():
    return sorted({(test, case) for test, case, _ in _json_files()})


def _resolve(schema):
    while "$ref" in schema:
        node = SCHEMA
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        schema = node
    return schema


def _properties(schema):
    """The properties an object of ``schema`` may have (through ``$ref``,
    ``allOf``, ``anyOf`` and ``oneOf``); ``None`` if any name is allowed."""
    schema = _resolve(schema)
    properties = dict(schema.get("properties", {}))
    open_ended = schema.get("additionalProperties") not in (None, False)
    for keyword in ("allOf", "anyOf", "oneOf"):
        for part in schema.get(keyword, []):
            part_properties = _properties(part)
            if part_properties is None:
                open_ended = True
            else:
                properties.update(part_properties)
    return None if open_ended else properties


def _items(schema):
    schema = _resolve(schema)
    for keyword in ("allOf", "anyOf", "oneOf"):
        for part in schema.get(keyword, []):
            if "items" in _resolve(part):
                return _resolve(part)["items"]
    return schema.get("items", {})


class _SpyDict(dict):
    """A response object that notes every field read that its schema lacks."""

    def __init__(self, data, schema, where, unknown):
        super().__init__(data)
        self._properties = _properties(schema)
        self._where = where
        self._unknown = unknown

    def _wrapped(self, key, value):
        if self._properties is None:
            return value
        if key not in self._properties:
            self._unknown.add(f"{self._where}.{key}")
            return value
        return _spy(value, self._properties[key], f"{self._where}.{key}", self._unknown)

    def __getitem__(self, key):
        return self._wrapped(key, super().__getitem__(key))

    def get(self, key, default=None):
        if self._properties is not None and key not in self._properties:
            self._unknown.add(f"{self._where}.{key}")
        return self._wrapped(key, super().__getitem__(key)) if key in self else default


def _spy(value, schema, where, unknown):
    if isinstance(value, dict):
        return _SpyDict(value, schema, where, unknown)
    if isinstance(value, list):
        return [_spy(item, _items(schema), f"{where}[]", unknown) for item in value]
    return value


def test_every_json_file_has_a_schema():
    """A new endpoint also needs its part of the schema in ``openapi/schema.yaml``."""
    missing = sorted({name for _, _, name in _json_files()} - set(RESPONSES))
    assert not missing, f"no path in test/unit/openapi/schema.yaml for {missing}"


@pytest.mark.parametrize("test, case, name", list(_json_files()))
def test_test_data_is_a_valid_response(test, case, name):
    path, schema = RESPONSES[name]
    with open(os.path.join(MOCKED_DATA, test, case, name)) as handle:
        data = json.load(handle)
    validator = jsonschema.Draft4Validator({**schema, "components": SCHEMA["components"]})
    errors = sorted(
        f"{'/'.join(str(p) for p in error.absolute_path)}: {error.message[:200]}"
        for error in validator.iter_errors(data)
    )
    assert not errors, f"{name} is not a valid response of {path}:\n" + "\n".join(errors)


@pytest.mark.parametrize("test, case", _cases())
def test_getter_reads_only_fields_of_the_schema(test, case):
    method, kwargs = GETTER_ARGS.get(test, (test[len("test_") :], {}))
    driver = PatchedFEDriver("host", "user", "pass")
    driver.api.current_test = test
    driver.api.current_test_case = case
    original = driver.api.get
    unknown = set()

    def get(path, params=None):
        return _spy(original(path, params), RESPONSES[_sanitize(path) + ".json"][1], path, unknown)

    driver.api.get = get
    getattr(driver, method)()  # without arguments: every entry is converted
    if kwargs:
        getattr(driver, method)(**kwargs)
    assert not unknown, f"{method} reads fields the schema does not have: {sorted(unknown)}"


def test_spy_reports_unknown_fields():
    """The check above works: a field the schema lacks is reported."""
    _, schema = RESPONSES["_v0_configuration_accounts.json"]
    unknown = set()
    accounts = _spy([{"username": "rwa", "level": "ADMIN"}], schema, "accounts", unknown)
    assert accounts[0].get("username") == "rwa" and accounts[0]["level"] == "ADMIN"
    assert not unknown
    assert accounts[0].get("userName") is None
    assert accounts[0].get("secret", {}).get("value", "") == ""
    assert unknown == {"accounts[].userName"}
