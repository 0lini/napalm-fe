"""Tests for the NetBox discovery getters of the SSH driver (orb-agent)."""

import json
import os

import pytest
from napalm import get_network_driver

from napalm_fe.fe_ssh import FESSHDriver

from .conftest import PatchedFESSHDriver
from .test_getters import DISCOVERY_GETTERS

MOCKED_DATA = os.path.join(os.path.dirname(__file__), "mocked_data")


def test_driver_name():
    """get_network_driver("fe_ssh") imports napalm_fe_ssh."""
    assert get_network_driver("fe_ssh") is FESSHDriver


def _cases(getter):
    path = os.path.join(MOCKED_DATA, f"test_{getter}")
    return [(getter, case) for case in sorted(os.listdir(path))]


@pytest.mark.parametrize(
    "getter, case", [c for getter in DISCOVERY_GETTERS for c in _cases(getter)]
)
def test_discovery_getters(getter, case):
    driver = PatchedFESSHDriver("h", "u", "p")
    driver.device.current_test = f"test_{getter}"
    driver.device.current_test_case = case
    # through JSON, as the files are: get_modules has the member id None as a key
    result = json.loads(json.dumps(getattr(driver, getter)()))
    with open(os.path.join(MOCKED_DATA, f"test_{getter}", case, "expected_result.json")) as fh:
        assert result == json.load(fh)


def test_same_as_the_api():
    """The lab captures of both transports give the same NetBox data."""
    unit = os.path.join(os.path.dirname(__file__), "..", "unit", "mocked_data")
    for getter in DISCOVERY_GETTERS:
        for name in (MOCKED_DATA, unit):
            path = os.path.join(
                name, f"test_{getter}", "fabric_engine_9.4_lab", "expected_result.json"
            )
            with open(path) as fh:
                if name == MOCKED_DATA:
                    ssh = json.load(fh)
                else:
                    assert json.load(fh) == ssh, getter


def test_vlans_are_keyed_by_strings():
    """As NAPALM declares get_vlans, and as ``fe`` returns them."""
    driver = PatchedFESSHDriver("h", "u", "p")
    driver.device.current_test = "test_get_vlans"
    driver.device.current_test_case = "fabric_engine_9.4_lab"
    vlans = driver.get_vlans()
    assert "10" in vlans and all(isinstance(vid, str) for vid in vlans)


VIRTUAL_IST_NONE = """
====================================================================================================
                                    IST Info
====================================================================================================
PEER-IP              VLAN     ENABLE   IST
ADDRESS              ID       IST      STATUS
-----------------------------------------------------------------------------------------------------------

NEGOTIATED                                    MASTER/
DIALECT      IST STATE                        SLAVE
-----------------------------------------------------------------------------------------------------------
"""

ISIS_SPBM_SMLT_NONE = """
                                                  ISIS SPBM SMLT Info
SPBM       SMLT-SPLIT-BEB       SMLT-VIRTUAL-BMAC    SMLT-PEER-SYSTEM-ID  SMLT-PEER-NICK-NAME  SMLT-PEER-HOST-NAME
INSTANCE
1          primary              00:00:00:00:00:00                          N/A                 N/A
"""


def test_chassis_members_without_vist():
    """Real outputs (9.4) of a switch without a vIST peer: no entry."""
    from napalm_fe import cli_parsers

    assert cli_parsers.parse_virtual_ist(VIRTUAL_IST_NONE) == {}
    assert cli_parsers.parse_isis_spbm_smlt(ISIS_SPBM_SMLT_NONE) == {
        "split_beb": "primary",
        "peer_system_id": "",
    }
    driver = PatchedFESSHDriver("h", "u", "p")
    driver._show = lambda command: {
        "show virtual-ist": VIRTUAL_IST_NONE,
        "show isis spbm": ISIS_SPBM_SMLT_NONE,
    }[command]
    assert driver.get_chassis_members() is None
