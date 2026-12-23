"""NAPALM's getter suite through the real HTTPS session.

``test_getters.py`` replaces the API session by a fake. Here the driver is
the real one: it logs in to a local HTTPS server that answers every request
with the recorded response of the test case (``mocked_data``), in the form
the switch sends it (Fabric Engine 9.4): the token, JSON with a ``Date``
header, the 404 of an unknown URL, the CLI operation's reply.

The server also is the check that the getters only read: it accepts GET
requests, the token request, the ping / traceroute operations and ``show`` /
``more`` commands through the CLI operation, and refuses everything else.
"""

import http.server
import json
import ssl
import threading

import pytest
import requests
from napalm.base.test import conftest as napalm_conftest
from napalm.base.test.double import BaseTestDouble
from napalm.base.test.getters import BaseTestGetters

from napalm_fe.fe import FEDriver
from napalm_fe.openapi import OpenApiError

from .conftest import self_signed_certificate

BASE = "/rest/openapi"
TOKEN = "replay-token"
TOKEN_PATH = "/v0/operation/auth-token/:generate"
CLI_PATH = "/v0/operation/system/cli"
# operations that change nothing on the switch
READ_OPERATIONS = ("/v0/operation/system/ping/", "/v0/operation/system/traceroute/")
READ_COMMANDS = ("show ", "more ")

# the server's certificate is self-signed and the driver's own filter for it
# is reset by pytest before every test
pytestmark = pytest.mark.filterwarnings("ignore:Unverified HTTPS request")

# Real replies of Fabric Engine 9.4 ("debugLog" removed)
NOT_FOUND = {
    "detail": "The requested URL was not found on the server. If you entered the URL "
    "manually please check your spelling and try again.",
    "status": 404,
    "title": "Not Found",
    "type": "about:blank",
}


class Recording(BaseTestDouble):
    """The test case NAPALM's suite is at, and what the server was asked."""

    def __init__(self):
        super().__init__()
        self.requests = []
        self.refused = []

    def file(self, name, suffix):
        return self.find_file(self.sanitize_text(name) + suffix)


def _handler(recording):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _reply(self, status, body, date=None):
            data = json.dumps(body).encode()
            self.send_response_only(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if date:
                self.send_header("Date", date)
            self.end_headers()
            self.wfile.write(data)

        def _refuse(self, what):
            recording.refused.append(what)
            self._reply(403, {"errorCode": 403, "errorMessage": f"not a read request: {what}"})

        def _path(self):
            """The path below ``/rest/openapi``, ``None`` after an error reply."""
            if not self.path.startswith(BASE):
                self._reply(404, NOT_FOUND)
                return None
            path = self.path[len(BASE) :]
            if path != TOKEN_PATH and self.headers.get("X-Auth-Token") != TOKEN:
                self._reply(401, {"errorCode": 401, "errorMessage": "Invalid token"})
                return None
            recording.requests.append(f"{self.command} {path}")
            return path

        def do_GET(self):
            path = self._path()
            if path is None:
                return
            try:
                body = recording.read_json_file(recording.file(path, ".json"))
            except OSError:
                # not captured for this case: an endpoint the release does not have
                self._reply(404, NOT_FOUND)
                return
            try:
                date = recording.read_txt_file(recording.file(path, ".date")).strip()
            except OSError:
                date = None
            self._reply(200, body, date)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            path = self._path()
            if path is None:
                return
            if path == TOKEN_PATH:
                self._reply(200, {"token": TOKEN, "ttl": 86400})
            elif path.split("?")[0] == CLI_PATH:
                self._cli(body)
            elif path.startswith(READ_OPERATIONS):
                self._reply(200, recording.read_json_file(recording.file(path, ".json")))
            else:
                self._refuse(f"POST {path}")

        def _cli(self, commands):
            written = [c for c in commands if not c.startswith(READ_COMMANDS)]
            if written:
                self._refuse(f"CLI {written}")
                return
            data = [
                {
                    "cliInput": command,
                    "cliOutput": recording.read_txt_file(recording.file(command, ".txt")),
                    "statusCode": 200,
                }
                for command in commands
            ]
            metadata = {"failed": 0, "skipped": 0, "succeeded": len(data)}
            self._reply(207, {"data": data, "metadata": metadata})

        def _other(self):
            self._refuse(f"{self.command} {self.path}")

        do_PUT = do_PATCH = do_DELETE = _other

        def log_message(self, *args):
            pass

    return Handler


@pytest.fixture(scope="class")
def replay_device(request, tmp_path_factory):
    """The real driver, connected to a server that replays ``mocked_data``."""
    if not napalm_conftest.NAPALM_TEST_MOCK:
        pytest.skip("replays recorded responses; not for a live run")
    cert_file, key_file = self_signed_certificate(tmp_path_factory.mktemp("replay"), "localhost")
    recording = Recording()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler(recording))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    device = FEDriver(
        "127.0.0.1", "rwa", "secret", timeout=10, optional_args={"port": server.server_address[1]}
    )
    device.replay = recording
    device.patched_attrs = ["replay"]
    device.open()
    request.cls.device = device
    request.cls.recording = recording
    yield device
    device.close()
    server.shutdown()
    server.server_close()


@pytest.mark.usefixtures("replay_device")
class TestGetterOverHttps(BaseTestGetters):
    """Every getter test case of ``mocked_data`` through the HTTPS session."""

    # checked in test_getters.py; it needs no connection
    test_method_signatures = None

    def test_get_ntp_peers(self):
        """No request: Fabric Engine has NTP servers only."""
        assert self.device.get_ntp_peers() == {}

    @pytest.fixture(autouse=True)
    def _only_read_requests(self):
        yield
        refused, self.recording.refused[:] = list(self.recording.refused), []
        assert not refused, f"the getter sent requests that are not read-only: {refused}"


@pytest.mark.usefixtures("replay_device")
class TestReplayServer:
    """The server refuses what is not a read request (so the suite above
    would fail for a getter that writes)."""

    def test_token_is_required(self):
        url = f"https://127.0.0.1:{self.device.port}{BASE}/v0/state/system"
        assert requests.get(url, verify=False, timeout=10).status_code == 401

    @pytest.mark.parametrize("command", ["save config", "configure terminal", "reset -y"])
    def test_a_command_that_writes_is_refused(self, command):
        with pytest.raises(OpenApiError) as error:
            self.device.cli([command])
        assert error.value.status == 403
        assert self.recording.refused.pop() == f"CLI ['{command}']"

    def test_an_operation_that_writes_is_refused(self):
        with pytest.raises(OpenApiError) as error:
            self.device.api.post("/v0/operation/system/reboot/:schedule", {})
        assert error.value.status == 403
        assert self.recording.refused.pop() == "POST /v0/operation/system/reboot/:schedule"
