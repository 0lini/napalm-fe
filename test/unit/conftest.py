"""Test fixtures for the NAPALM getter tests (mocked device)."""

from email.utils import parsedate_to_datetime

import pytest
from napalm.base.test import conftest as parent_conftest
from napalm.base.test.double import BaseTestDouble

from napalm_fe import fe
from napalm_fe.openapi import OpenApiError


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


def self_signed_certificate(directory, name):
    """Write a self-signed certificate for ``name`` (valid for an hour) and its
    key into ``directory``; returns the two paths."""
    import datetime

    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = directory / "cert.pem", directory / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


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
    ``/v0/state/forwarding/mac-fdb`` -> ``_v0_state_forwarding_mac_fdb.json``.
    An optional
    ``<name>.date`` file holds the reply's ``Date`` header (the switch's
    time), which becomes ``last_date``. A request without a file is answered
    like an endpoint the release does not have (404).
    """

    token = "fake-token"

    def __init__(self):
        super().__init__()
        self.requests = []
        self.last_date = None

    def get(self, path):
        self.requests.append(path)
        name = self.sanitize_text(path)
        try:
            self.last_date = parsedate_to_datetime(
                self.read_txt_file(self.find_file(name + ".date")).strip()
            )
        except OSError:
            self.last_date = None
        try:
            return self.read_json_file(self.find_file(name + ".json"))
        except OSError:
            # not captured for this case: as an endpoint the switch does not have
            raise OpenApiError("GET", path, 404, 404, "no file for this request") from None

    def post(self, path, body, timeout=None):
        """POST an operation (ping / traceroute): the JSON file of the path."""
        self.requests.append(f"post: {path} {body}")
        return self.read_json_file(self.find_file(self.sanitize_text(path) + ".json"))

    def cli(self, commands, timeout=None):
        """The CLI operation: the text file of each command (``show sys-info``
        -> ``show_sys_info.txt``), as the operation returns it (no banner)."""
        self.requests.append(f"cli: {commands}")
        return [
            self.read_txt_file(self.find_file(self.sanitize_text(command) + ".txt"))
            for command in commands
        ]
