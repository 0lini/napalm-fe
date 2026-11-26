"""Test fixtures for the NAPALM getter tests (mocked device)."""

from email.utils import parsedate_to_datetime
from urllib.parse import urlencode

import pytest
from napalm.base.test import conftest as parent_conftest
from napalm.base.test.double import BaseTestDouble

from napalm_fe import fe


@pytest.fixture(scope="class")
def set_device_parameters(request):
    """Set up the class."""

    def fin():
        request.cls.device.close()

    request.addfinalizer(fin)

    request.cls.driver = fe.FEDriver
    request.cls.patched_driver = PatchedFEDriver
    request.cls.vendor = "fe"
    parent_conftest.set_device_parameters(request)


def pytest_generate_tests(metafunc):
    """Generate test cases dynamically (one per directory in mocked_data)."""
    parent_conftest.pytest_generate_tests(metafunc, __file__)


class PatchedFEDriver(fe.FEDriver):
    """Driver whose API session is replaced by a fake."""

    def __init__(self, hostname, username, password, timeout=60, optional_args=None):
        super().__init__(hostname, username, password, timeout, optional_args)
        self.patched_attrs = ["api"]
        self.api = FakeOpenApiSession()

    def open(self):
        pass

    def close(self):
        pass


class FakeOpenApiSession(BaseTestDouble):
    """OpenApiSession replacement: GET returns the JSON file of the request.

    The file name is the path (and query) with every character that is not a
    letter or digit replaced by ``_``:
    ``/v0/state/forwarding/ip-arp?vr_name=TEST`` ->
    ``_v0_state_forwarding_ip_arp_vr_name_TEST.json``. An optional
    ``<name>.date`` file holds the reply's ``Date`` header (the switch's
    time), which becomes ``last_date``.
    """

    token = "fake-token"

    def __init__(self):
        super().__init__()
        self.requests = []
        self.last_date = None

    def get(self, path, params=None):
        request = path + ("?" + urlencode(params) if params else "")
        self.requests.append(request)
        name = self.sanitize_text(request)
        try:
            self.last_date = parsedate_to_datetime(
                self.read_txt_file(self.find_file(name + ".date")).strip()
            )
        except OSError:
            self.last_date = None
        return self.read_json_file(self.find_file(name + ".json"))

    def post(self, path, body, timeout=None):
        """POST an operation (ping / traceroute): the JSON file of the path."""
        self.requests.append(f"post: {path} {body}")
        return self.read_json_file(self.find_file(self.sanitize_text(path) + ".json"))
