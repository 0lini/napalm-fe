"""Tests for the NetBox discovery driver (``fe_discovery``)."""

import json
import os

import pytest
from napalm import get_network_driver
from napalm.base import NetworkDriver

from napalm_fe import FEDriver
from napalm_fe.discovery import FEDiscoveryDriver

from .conftest import FakeOpenApiSession

MOCKED_DATA = os.path.join(os.path.dirname(__file__), "mocked_data")
DISCOVERY_GETTERS = ("get_interfaces_lag", "get_interfaces_vlans")


class PatchedDiscoveryDriver(FEDiscoveryDriver):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.api = FakeOpenApiSession()


def test_driver_names():
    assert get_network_driver("fe_discovery") is FEDiscoveryDriver
    assert get_network_driver("fe") is FEDriver


def test_fe_has_only_napalm_methods():
    """NAPALM's test suite rejects public methods NetworkDriver does not have,
    so the discovery getters are only on the subclass."""
    for name in DISCOVERY_GETTERS:
        assert not hasattr(FEDriver, name) and not hasattr(NetworkDriver, name)
        assert callable(getattr(FEDiscoveryDriver, name))


def _cases(getter):
    path = os.path.join(MOCKED_DATA, f"test_{getter}")
    return [(getter, case) for case in sorted(os.listdir(path))]


@pytest.mark.parametrize(
    "getter, case", [c for getter in DISCOVERY_GETTERS for c in _cases(getter)]
)
def test_discovery_getters(getter, case):
    driver = PatchedDiscoveryDriver("h", "u", "p")
    driver.api.current_test = f"test_{getter}"
    driver.api.current_test_case = case
    result = getattr(driver, getter)()
    with open(os.path.join(MOCKED_DATA, f"test_{getter}", case, "expected_result.json")) as fh:
        assert result == json.load(fh)


def test_interfaces_vlans_shape():
    """The shape orb-agent's translator accepts (custom_napalm/_vlan.py)."""
    driver = PatchedDiscoveryDriver("h", "u", "p")
    driver.api.current_test = "test_get_interfaces_vlans"
    driver.api.current_test_case = "fabric_engine_9.4_lab"
    for entry in driver.get_interfaces_vlans().values():
        assert entry["mode"] in ("access", "trunk", "trunk-all", "routed")
        assert all(1 <= v <= 4094 for v in entry["tagged"])
        assert entry["untagged"] is None or 1 <= entry["untagged"] <= 4094
        assert entry["untagged"] not in entry["tagged"]
