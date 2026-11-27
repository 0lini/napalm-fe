"""Test fixtures for the NAPALM getter tests of the SSH driver (mocked device)."""

import pytest
from napalm.base.test import conftest as parent_conftest
from napalm.base.test.double import BaseTestDouble

from napalm_fe import fe_ssh


@pytest.fixture(scope="class")
def set_device_parameters(request):
    """Set up the class."""

    def fin():
        request.cls.device.close()

    request.addfinalizer(fin)

    request.cls.driver = fe_ssh.FESSHDriver
    request.cls.patched_driver = PatchedFESSHDriver
    request.cls.vendor = "fe_ssh"
    parent_conftest.set_device_parameters(request)


def pytest_generate_tests(metafunc):
    """Generate test cases dynamically (one per directory in mocked_data)."""
    parent_conftest.pytest_generate_tests(metafunc, __file__)


class PatchedFESSHDriver(fe_ssh.FESSHDriver):
    """Driver whose Netmiko session is replaced by a fake."""

    def __init__(self, hostname, username, password, timeout=60, optional_args=None):
        super().__init__(hostname, username, password, timeout, optional_args)
        self.patched_attrs = ["device"]
        self.device = FakeSSHDevice()

    def open(self):
        pass

    def close(self):
        pass


class FakeTransport:
    def is_active(self):
        return True


class FakeConnection:
    transport = FakeTransport()


class FakeSSHDevice(BaseTestDouble):
    """Netmiko session replacement: a command returns the text file of the
    command (``show ip arp`` -> ``show_ip_arp.txt``: every character that is
    not a letter or digit replaced by ``_``)."""

    remote_conn = FakeConnection()

    def __init__(self):
        super().__init__()
        self.commands = []

    def send_command(self, command, **kwargs):
        self.commands.append(command)
        return self.read_txt_file(self.find_file(self.sanitize_text(command) + ".txt"))

    def write_channel(self, data):
        pass
