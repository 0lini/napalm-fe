"""Check the test data and the converters against the switch's API schema.

``test/unit/openapi/schema.yaml`` is a trimmed copy of the schema the switch
serves (Fabric Engine 9.4.0.0). Two checks per JSON file in ``mocked_data``:

* the file is a valid response of its path (types, enums, required fields),
  so test data cannot drift from the API when it is trimmed or anonymised
* the getter only reads fields the schema knows, so a misspelt or invented
  field name in a converter fails here and not on a switch
"""

import json
import os
import re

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


def _response_schema(item, method):
    content = item.get(method, {}).get("responses", {}).get("200", {}).get("content", {})
    return content.get("application/json", {}).get("schema")


# (regular expression of the file name, path, response schema); a ``{port}``
# in the path is any text, and a query may follow the path
RESPONSES = [
    (
        re.compile(
            "".join(
                "[A-Za-z0-9_]+?" if part.startswith("{") else re.escape(_sanitize(part))
                for part in re.split(r"(\{[^}]+\})", path)
            )
            + r"(?:_.*)?"
        ),
        path,
        _response_schema(item, method),
    )
    for path, item in sorted(SCHEMA["paths"].items(), key=lambda entry: -len(entry[0]))
    for method in ("get", "post")
    if _response_schema(item, method)
]


def _response(name):
    """``(path, schema)`` of a file name (without ``.json``) or request path."""
    name = _sanitize(name)
    for _pattern, path, schema in RESPONSES:
        if _sanitize(path) == name:
            return path, schema
    for pattern, path, schema in RESPONSES:
        if pattern.fullmatch(name):
            return path, schema
    return None


# Arguments NAPALM's getter suite uses for the tests that take some
GETTER_ARGS = {
    "test_ping": ("ping", {"destination": "8.8.8.8"}),
    "test_traceroute": ("traceroute", {"destination": "8.8.8.8"}),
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
                if name.endswith(".json") and not name.startswith("expected_"):
                    yield test, case, name[: -len(".json")]


def _cases():
    return sorted({(test, case) for test, case, _ in _json_files()})


def _resolve(schema):
    while "$ref" in schema:
        node = SCHEMA
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        schema = node
    return schema


TYPES = {
    "string": lambda value: isinstance(value, str),
    "boolean": lambda value: isinstance(value, bool),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
}


def _errors(value, schema, where=""):
    """Why ``value`` is not valid for ``schema``; an empty list if it is.

    A small validator for the keywords the switch's schema uses: ``type``,
    ``enum``, ``required``, ``properties``, ``items``, the limits of numbers
    and strings, ``$ref`` and ``allOf`` / ``anyOf`` / ``oneOf`` (``oneOf`` is
    checked like ``anyOf``: valid for at least one). ``format`` is not checked.
    """
    schema = _resolve(schema)
    if value is None and schema.get("nullable"):
        return []
    errors = []
    kind = schema.get("type")
    if kind in TYPES and not TYPES[kind](value):
        return [f"{where}: {value!r} is not of type {kind}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{where}: {value!r} is less than {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{where}: {value!r} is more than {schema['maximum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{where}: {value!r} is shorter than {schema['minLength']}")
        if len(value) > schema.get("maxLength", len(value)):
            errors.append(f"{where}: {value!r} is longer than {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{where}: {value!r} does not match {schema['pattern']!r}")
    if isinstance(value, dict):
        errors += [
            f"{where}: {name!r} is missing"
            for name in schema.get("required", [])
            if name not in value
        ]
        for name, part in schema.get("properties", {}).items():
            if name in value:
                errors += _errors(value[name], part, f"{where}/{name}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            errors += _errors(item, schema["items"], f"{where}/{index}")
    for part in schema.get("allOf", []):
        errors += _errors(value, part, where)
    for keyword in ("anyOf", "oneOf"):
        if keyword in schema:
            attempts = [_errors(value, part, where) for part in schema[keyword]]
            if all(attempts):
                errors.append(
                    f"{where}: {value!r} is not valid for any schema of {keyword}"
                    f" ({'; '.join(attempt[0] for attempt in attempts)})"
                )
    return errors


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
    missing = sorted({name for _, _, name in _json_files() if _response(name) is None})
    assert not missing, f"no path in test/unit/openapi/schema.yaml for {missing}"


@pytest.mark.parametrize(("test", "case", "name"), list(_json_files()))
def test_test_data_is_a_valid_response(test, case, name):
    path, schema = _response(name)
    with open(os.path.join(MOCKED_DATA, test, case, name + ".json")) as handle:
        data = json.load(handle)
    errors = [error[:300] for error in _errors(data, schema)]
    assert not errors, f"{name} is not a valid response of {path}:\n" + "\n".join(errors)


@pytest.mark.parametrize(("test", "case"), _cases())
def test_getter_reads_only_fields_of_the_schema(test, case):
    method, kwargs = GETTER_ARGS.get(test, (test[len("test_") :], {}))
    driver = PatchedFEDriver("host", "user", "pass")
    driver.api.current_test = test
    driver.api.current_test_case = case
    original = driver.api.get
    unknown = set()

    def get(path):
        return _spy(original(path), _response(path)[1], path, unknown)

    driver.api.get = get
    try:
        if method not in ("ping", "traceroute"):
            getattr(driver, method)()  # without arguments: every entry is converted
        if kwargs:
            getattr(driver, method)(**kwargs)
    except OSError:
        pytest.skip("the case has no data for a request without arguments")
    assert not unknown, f"{method} reads fields the schema does not have: {sorted(unknown)}"


def test_spy_reports_unknown_fields():
    """The check above works: a field the schema lacks is reported."""
    _, schema = _response("/v0/configuration/accounts")
    unknown = set()
    accounts = _spy([{"username": "rwa", "level": "ADMIN"}], schema, "accounts", unknown)
    assert accounts[0].get("username") == "rwa"
    assert accounts[0]["level"] == "ADMIN"
    assert not unknown
    assert accounts[0].get("userName") is None
    assert accounts[0].get("secret", {}).get("value", "") == ""
    assert unknown == {"accounts[].userName"}


def test_validator_reports_invalid_values():
    """The validity check works: wrong types, values and missing fields."""
    schema = {
        "type": "object",
        "required": ["id"],
        "properties": {
            "id": {"type": "integer", "minimum": 1, "maximum": 4094},
            "name": {"type": "string", "maxLength": 4, "pattern": "^[a-z]+$"},
            "state": {"enum": ["UP", "DOWN"]},
            "ports": {"type": "array", "items": {"type": "string"}},
            "address": {"anyOf": [{"type": "integer"}, {"type": "string", "minLength": 3}]},
            "note": {"type": "string", "nullable": True},
        },
    }
    valid = {
        "id": 10,
        "name": "abc",
        "state": "UP",
        "ports": ["1:1"],
        "address": "abc",
        "note": None,
    }
    assert _errors(valid, schema) == []
    invalid = {
        "id": 5000,
        "name": "ABCDE",
        "state": "up",
        "ports": ["1:1", 2],
        "address": "ab",
    }
    assert [error.split(":")[0] for error in _errors(invalid, schema)] == [
        "/id",
        "/name",
        "/name",
        "/state",
        "/ports/1",
        "/address",
    ]
    assert _errors({}, schema) == [": 'id' is missing"]
    assert _errors({"id": True}, schema) == ["/id: True is not of type integer"]
    assert _errors([], schema) == [": [] is not of type object"]
