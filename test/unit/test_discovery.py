"""Tests for the NetBox discovery getters (orb-agent)."""

import json
import os

import pytest
from napalm import get_network_driver

from napalm_fe import FEDriver

from .conftest import PatchedFEDriver
from .test_getters import DISCOVERY_GETTERS

MOCKED_DATA = os.path.join(os.path.dirname(__file__), "mocked_data")


def test_driver_name():
    """orb-agent names the platform after the driver: "FE <os_version>"."""
    assert get_network_driver("fe") is FEDriver


def _cases(getter):
    path = os.path.join(MOCKED_DATA, f"test_{getter}")
    return [(getter, case) for case in sorted(os.listdir(path))]


@pytest.mark.parametrize(
    "getter, case", [c for getter in DISCOVERY_GETTERS for c in _cases(getter)]
)
def test_discovery_getters(getter, case):
    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = f"test_{getter}"
    driver.api.current_test_case = case
    # through JSON, as the files are: get_modules has the member id None as a key
    result = json.loads(json.dumps(getattr(driver, getter)()))
    with open(os.path.join(MOCKED_DATA, f"test_{getter}", case, "expected_result.json")) as fh:
        assert result == json.load(fh)


def test_interfaces_vlans_shape():
    """The shape orb-agent's translator accepts."""
    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = "test_get_interfaces_vlans"
    driver.api.current_test_case = "fabric_engine_9.4_lab"
    for entry in driver.get_interfaces_vlans().values():
        assert entry["mode"] in ("access", "trunk", "trunk-all", "routed")
        assert all(1 <= v <= 4094 for v in entry["tagged"])
        assert entry["untagged"] is None or 1 <= entry["untagged"] <= 4094
        assert entry["untagged"] not in entry["tagged"]


def test_vlans_are_keyed_by_strings():
    """As NAPALM declares get_vlans (NAPALM's own test compares JSON, where
    an int key would pass as well)."""
    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = "test_get_vlans"
    driver.api.current_test_case = "fabric_engine_9.4_lab"
    vlans = driver.get_vlans()
    assert "10" in vlans and all(isinstance(vid, str) for vid in vlans)


def test_chassis_members_without_vist():
    """Real replies (9.4) of a switch without a vIST peer: no entry."""
    from napalm_fe import openapi_parsers

    peers = [
        {
            "chkptState": "DOWN",
            "localIdentifier": "0c88.f990.0084",
            "localVlanId": 0,
            "peerId": "Default",
            "peerIdentifier": "",
            "peerIpAddress": {"address": "0.0.0.0", "ipAddressType": "IPv4"},
            "smltSplitBeb": "PRIMARY",
        }
    ]
    assert openapi_parsers.vist(peers, {"cards": []}) is None
    driver = PatchedFEDriver("h", "u", "p")
    driver._vist = lambda: None
    assert driver.get_chassis_members() is None
