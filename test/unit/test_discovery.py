"""Tests for the NetBox discovery getters (orb-agent)."""

import json
import os

import pytest
from napalm import get_network_driver

from napalm_fe import FEDriver
from napalm_fe.openapi import OpenApiError

from .conftest import PatchedFEDriver
from .test_getters import DISCOVERY_GETTERS
from .test_schema import _errors, _response

MOCKED_DATA = os.path.join(os.path.dirname(__file__), "mocked_data")


def test_driver_name():
    """orb-agent names the platform after the driver: "FE <os_version>"."""
    assert get_network_driver("fe") is FEDriver


def _cases(getter):
    path = os.path.join(MOCKED_DATA, f"test_{getter}")
    return [(getter, case) for case in sorted(os.listdir(path))]


@pytest.mark.parametrize(
    ("getter", "case"), [c for getter in DISCOVERY_GETTERS for c in _cases(getter)]
)
def test_discovery_getters(getter, case):
    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = f"test_{getter}"
    driver.api.current_test_case = case
    # through JSON, as the files are: get_modules has the member id None as a key
    result = json.loads(json.dumps(getattr(driver, getter)()))
    with open(os.path.join(MOCKED_DATA, f"test_{getter}", case, "expected_result.json")) as fh:
        assert result == json.load(fh)


# The option cvid_vlans: the C-VIDs of switched UNIs as VLANs. fe2 of the lab
# with switched UNIs (2026-12-21): C-VID 500 on 1/11 and 501 on 1/12 in I-SID
# 20500, 600 on 1/12 and untagged 1/13 in 20501, 700 on MLT 3 in 20700, a
# transparent UNI on 1/14. "_conflicts" also has C-VID 10 (the ID of a VLAN of
# the switch) on 1/17 in 20500 and C-VID 500 on 1/17 in 20501 (C-VID 500 in
# two I-SIDs): these endpoints stay attached by their interface.
CVID_CASES = [
    ("get_vlans", "fabric_engine_9.4_lab_fe2_uni"),
    ("get_interfaces_vlans", "fabric_engine_9.4_lab_fe2_uni"),
    ("get_l2vpns", "fabric_engine_9.4_lab_fe2_uni"),
    ("get_l2vpns", "fabric_engine_9.4_lab_fe2_uni_conflicts"),
    # "_vlan": the switch also has VLAN 501 "kunde-a" in I-SID 20500
    # (vlan i-sid 501 20500), so C-VID 501 is that VLAN, with its name
    ("get_vlans", "fabric_engine_9.4_lab_fe2_uni_vlan"),
    ("get_interfaces_vlans", "fabric_engine_9.4_lab_fe2_uni_vlan"),
    ("get_l2vpns", "fabric_engine_9.4_lab_fe2_uni_vlan"),
]


def _cvid_driver(getter, case):
    driver = PatchedFEDriver("h", "u", "p", optional_args={"cvid_vlans": True})
    driver.api.current_test = f"test_{getter}"
    driver.api.current_test_case = case
    return driver


@pytest.mark.parametrize(("getter", "case"), CVID_CASES)
def test_cvid_vlans(getter, case):
    result = json.loads(json.dumps(getattr(_cvid_driver(getter, case), getter)()))
    with open(os.path.join(MOCKED_DATA, f"test_{getter}", case, "expected_cvid_vlans.json")) as fh:
        assert result == json.load(fh)


def test_cvid_vlans_agree_in_the_three_getters():
    """What NetBox needs: every VLAN an L2VPN or a port names is a VLAN of
    get_vlans, with that port as its member."""
    case = "fabric_engine_9.4_lab_fe2_uni"
    vlans = _cvid_driver("get_vlans", case).get_vlans()
    ports = _cvid_driver("get_interfaces_vlans", case).get_interfaces_vlans()
    l2vpns = _cvid_driver("get_l2vpns", case).get_l2vpns()
    assert vlans["501"] == {"name": "cust-a-501", "interfaces": ["1/12"]}
    assert ports["1/12"] == {"mode": "trunk", "tagged": [501, 600], "untagged": None}
    assert (l2vpns["20500"]["vlans"], l2vpns["20500"]["interfaces"]) == ([500, 501], [])
    # untagged traffic and a transparent UNI have no C-VID
    assert (l2vpns["20501"]["vlans"], l2vpns["20501"]["interfaces"]) == ([600], ["1/13"])
    assert (l2vpns["20600"]["vlans"], l2vpns["20600"]["interfaces"]) == ([], ["1/14"])
    for l2vpn in l2vpns.values():
        assert all(str(vid) in vlans for vid in l2vpn["vlans"])
    for name, port in ports.items():
        assert all(name in vlans[str(vid)]["interfaces"] for vid in port["tagged"] if vid >= 500)
    # a VLAN belongs to one L2VPN
    terminated = [vid for l2vpn in l2vpns.values() for vid in l2vpn["vlans"]]
    assert len(terminated) == len(set(terminated))


def test_cvid_uses_the_name_of_the_switch_vlan():
    case = "fabric_engine_9.4_lab_fe2_uni_vlan"
    vlans = _cvid_driver("get_vlans", case).get_vlans()
    # the VLAN of the I-SID keeps its name; a C-VID without a VLAN gets one
    assert vlans["501"]["name"] == "kunde-a"
    assert vlans["500"] == {"name": "cust-a-500", "interfaces": ["1/11"]}
    assert _cvid_driver("get_l2vpns", case).get_l2vpns()["20500"]["vlans"] == [501, 500]


def test_l2vpn_vlan_names():
    """The option l2vpn_vlan_names: an I-SID is named like its VLAN."""
    case = "fabric_engine_9.4_lab_fe2_uni_vlan"
    driver = PatchedFEDriver(
        "h", "u", "p", optional_args={"cvid_vlans": True, "l2vpn_vlan_names": True}
    )
    driver.api.current_test = "test_get_l2vpns"
    driver.api.current_test_case = case
    l2vpns = driver.get_l2vpns()
    with open(os.path.join(MOCKED_DATA, "test_get_l2vpns", case, "expected_vlan_names.json")) as fh:
        assert json.loads(json.dumps(l2vpns)) == json.load(fh)
    names = {isid: l2vpn["name"] for isid, l2vpn in l2vpns.items()}
    assert (names["10010"], names["20500"]) == ("users", "kunde-a")
    # no VLAN: the I-SID's own name
    assert (names["20501"], names["20600"]) == ("cust-b", "cust-c-transparent")
    # without the option the names are the I-SIDs'
    default = _cvid_driver("get_l2vpns", case).get_l2vpns()
    assert (default["10010"]["name"], default["20500"]["name"]) == ("ISID-10010", "cust-a")


def test_cvid_vlans_is_off_by_default():
    case = "fabric_engine_9.4_lab_fe2_uni"
    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = "test_get_vlans"
    driver.api.current_test_case = case
    assert "500" not in driver.get_vlans()
    assert "/v0/configuration/spbm/l2/isid" not in driver.api.requests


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
    assert "10" in vlans
    assert all(isinstance(vid, str) for vid in vlans)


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


# state/transceiver/{port} of a 9.4.2 switch with transceivers (the lab VM has
# none): an optical module with diagnostics (its port 1:55), a direct attach
# cable without (1:56), an empty port (1:52). Serial numbers replaced. The same
# responses with that switch's ports are the case fabric_engine_9.4.2
# of test_get_optics; here they answer for the lab's two transceiver ports,
# next to its power supplies.
TRANSCEIVER_OPTICAL = {
    "ddi": {
        "bias": {
            "highAlarmThreshold": 50.0,
            "highWarningThreshold": 40.0,
            "lowAlarmThreshold": 1.0,
            "lowWarningThreshold": 2.0,
            "status": "NORMAL",
            "value": 6.594,
        },
        "rxPower": {
            "highAlarmThreshold": 1.0,
            "highWarningThreshold": 0.0,
            "lowAlarmThreshold": -13.1,
            "lowWarningThreshold": -12.1,
            "status": "LOW_ALARM",
            "value": -38.2,
        },
        "temperature": {
            "highAlarmThreshold": 90.0,
            "highWarningThreshold": 85.0,
            "lowAlarmThreshold": -10.0,
            "lowWarningThreshold": -5.0,
            "status": "NORMAL",
            "value": 31.414,
        },
        "txPower": {
            "highAlarmThreshold": 1.0,
            "highWarningThreshold": 0.0,
            "lowAlarmThreshold": -9.3,
            "lowWarningThreshold": -8.3,
            "status": "NORMAL",
            "value": -3.6,
        },
        "voltage": {
            "highAlarmThreshold": 3.6,
            "highWarningThreshold": 3.5,
            "lowAlarmThreshold": 3.0,
            "lowWarningThreshold": 3.05,
            "status": "NORMAL",
            "value": 3.263,
        },
    },
    "partNumber": "P.8596.02",
    "populated": True,
    "transceiverCableLength": "NOT_APPLICABLE",
    "transceiverSpeed": "10G",
    "transceiverType": "SR",
    "vendorDate": "08/18/23",
    "vendorName": "FLEXOPTIX",
    "vendorRev": "A",
    "vendorSn": "SN0000001",
    "wavelength": 850.0,
}
TRANSCEIVER_CABLE = {
    "partNumber": "EXTREME SFP+ 1M",
    "populated": True,
    "transceiverCableLength": "NOT_AVAILABLE",
    "transceiverSpeed": "10G",
    "transceiverType": "DAC",
    "vendorDate": "05/09/25",
    "vendorName": "Extreme",
    "vendorRev": "1.0",
    "vendorSn": "SN0000002-B",
    "wavelength": 0.0,
}
TRANSCEIVER_EMPTY = {"populated": False}
TRANSCEIVERS = {
    "/v0/state/transceiver/1:25": TRANSCEIVER_OPTICAL,
    "/v0/state/transceiver/1:26": TRANSCEIVER_CABLE,
}


def _transceiver_driver(replies):
    """The lab's ports (1:25 and 1:26 take a transceiver) with other
    answers of ``state/transceiver/{port}``."""
    driver = PatchedFEDriver("h", "u", "p")
    driver.api.current_test = "test_get_modules"
    driver.api.current_test_case = "fabric_engine_9.4_lab"
    files = driver.api.get

    def get(path):
        if path not in replies:
            return files(path)
        if isinstance(replies[path], Exception):
            raise replies[path]
        return replies[path]

    driver.api.get = get
    return driver


@pytest.mark.parametrize("name", ["TRANSCEIVER_OPTICAL", "TRANSCEIVER_CABLE", "TRANSCEIVER_EMPTY"])
def test_transceiver_responses_are_valid(name):
    """The responses above against the switch's schema, like the JSON files."""
    assert _errors(globals()[name], _response("/v0/state/transceiver/1:25")[1]) == []


def test_optics():
    """Only the module with diagnostics; the API has no avg / min / max."""

    def state(value):
        return {"instant": value, "avg": -1.0, "min": -1.0, "max": -1.0}

    assert _transceiver_driver(TRANSCEIVERS).get_optics() == {
        "1/25": {
            "physical_channels": {
                "channel": [
                    {
                        "index": 0,
                        "state": {
                            "input_power": state(-38.2),
                            "output_power": state(-3.6),
                            "laser_bias_current": state(6.594),
                        },
                    }
                ]
            }
        }
    }


def test_modules_with_transceivers():
    bays = _transceiver_driver(TRANSCEIVERS).get_modules()["members"][None]["bays"]
    assert [bay["name"] for bay in bays] == ["Ps#1", "Ps#2", "1/25", "1/26"]
    assert bays[2:] == [
        {
            "name": "1/25",
            "position": "1/25",
            "module": {
                "model": "P.8596.02",
                "serial": "SN0000001",
                "type": "transceiver",
                "description": "FLEXOPTIX 10G SR",
                "airflow": "",
                "sub_bays": [],
            },
        },
        {
            "name": "1/26",
            "position": "1/26",
            "module": {
                "model": "EXTREME SFP+ 1M",
                "serial": "SN0000002-B",
                "type": "transceiver",
                "description": "Extreme 10G DAC",
                "airflow": "",
                "sub_bays": [],
            },
        },
    ]


def test_ports_without_a_transceiver_are_left_out():
    """An empty port, a port the switch refuses (422) and an endpoint the
    release does not have (404) are no transceivers; other errors are raised."""

    def error(status, message):
        return OpenApiError("GET", "/v0/state/transceiver/1:26", status, status, message)

    for reply in (
        TRANSCEIVER_EMPTY,
        error(422, "Port 1:26 is not a transceiver port"),
        error(404, ""),
    ):
        driver = _transceiver_driver(
            {"/v0/state/transceiver/1:25": TRANSCEIVER_OPTICAL, "/v0/state/transceiver/1:26": reply}
        )
        assert list(driver.get_optics()) == ["1/25"]
        assert len(driver.get_modules()["members"][None]["bays"]) == 3
    driver = _transceiver_driver({"/v0/state/transceiver/1:25": error(500, "")})
    with pytest.raises(OpenApiError):
        driver.get_optics()
