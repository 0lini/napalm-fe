"""HTTP session for the Fabric Engine OpenAPI.

The switch serves the API at ``https://<switch>:9443/rest/openapi`` once
``openapi local-mgmt enable`` is configured (before Fabric Engine 9.4.2 that
needs a Premier license). Requests carry
a token from ``POST /v0/operation/auth-token/:generate`` in the
``X-Auth-Token`` header; it is valid for 24 hours. The schema also has
``auth-token/:disable`` and ``:enable``, without a description; they may
switch token authentication off for the whole switch, so they are never
called.

Error bodies contain a ``debugLog`` with the decoded token (user, source
address, expiry); it is never passed on.

Fabric Engine 9.3.2 and 9.4.0 abort the TLS handshake when the client sends
the SNI extension (Extreme's Ansible collection ``extreme.fe`` documents
this), and a client sends it whenever it connects by name. So the session
looks the name up and connects to the address; with ``verify`` the
certificate is still checked against the name.
"""

import ipaddress
import logging
import random
import re
import socket
import time
import warnings
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, List, Optional, Tuple, Union

import requests
import urllib3
from napalm.base.exceptions import CommandErrorException, ConnectionException
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

BASE_PATH = "/rest/openapi"
TOKEN_PATH = "/v0/operation/auth-token/:generate"
CLI_PATH = "/v0/operation/system/cli"
DEFAULT_PORT = 9443

# Seconds to wait for one of a name's addresses when choosing between them
ADDRESS_PROBE_TIMEOUT = 2.0
# TLS failures of the switch's server that go away when the request is sent
# again (Extreme's Ansible collection retries the same ones), and how often
TLS_RETRY_SIGNATURES = ("DECRYPTION_FAILED_OR_BAD_RECORD_MAC", "LENGTH_MISMATCH")
TLS_ATTEMPTS = 5
TLS_RETRY_DELAY = 2.0
# What the session does with a reply, by its HTTP status:
#
#   the request's "ok" statuses   the reply is returned
#   401  the token expired (24 hours, or the API restarted): a new token, the
#        request again - once; a login answered 401 is a wrong password
#   429  too many requests of this client address are on the way (9.4: three
#        at a time, "perClientMaxRequestCount" of state/capabilities/openapi;
#        "Client generic API limit reached", no Retry-After header). The
#        request was not carried out: again after a pause, until the
#        session's timeout is used up
#   any other status (400 a malformed request, 404 no such object, 422 a
#        refused value, 5xx)   OpenApiError with the status, the body's
#        errorCode and errorMessage; never repeated
EXPIRED_TOKEN = 401
BUSY = 429
# The pause before a 429 request is sent again grows from the first to the
# second value (seconds)
BUSY_DELAY = (0.25, 4.0)


def _is_address(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return True


def _host(hostname: str) -> str:
    """``hostname`` as it is written in a URL (IPv6 addresses in brackets)."""
    if _is_address(hostname) and ipaddress.ip_address(hostname).version == 6:
        return f"[{hostname}]"
    return hostname


def resolve(hostname: str, port: int, timeout: float = ADDRESS_PROBE_TIMEOUT) -> str:
    """The address to connect to: ``hostname`` itself if it is one, otherwise
    the first of the name's addresses that accepts a connection to ``port``
    (a name may have an IPv6 and an IPv4 address and the switch only one of
    them), or its first address if none does."""
    if _is_address(hostname):
        return hostname
    try:
        info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ConnectionException(f"Cannot resolve {hostname}: {exc}") from exc
    addresses = list(dict.fromkeys(str(entry[4][0]) for entry in info))
    if len(addresses) > 1:
        for address in addresses:
            try:
                socket.create_connection((address, port), timeout=timeout).close()
            except OSError:
                continue
            return address
    return addresses[0]


class OpenApiError(CommandErrorException):
    """A request the switch answered with an error status.

    ``status`` is the HTTP status, ``error_code`` the ``errorCode`` of the
    reply's body (the status without one) and ``message`` the switch's
    ``errorMessage``; callers decide by these, not by the text.
    """

    def __init__(self, method: str, path: str, status: int, error_code: int, message: str):
        self.status = status
        self.error_code = error_code
        self.message = message
        text = f"OpenAPI {method} {path} failed: HTTP {status}"
        super().__init__(f"{text} {message}" if message else text)


class OpenApiUnreachable(ConnectionException):
    """A request the switch did not answer (refused, timed out, TLS)."""


class _NameCheckAdapter(HTTPAdapter):
    """Checks the certificate against ``hostname`` although the connection
    goes to its address."""

    def __init__(self, hostname: str) -> None:
        self.hostname = hostname
        super().__init__()

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs["assert_hostname"] = self.hostname
        super().init_poolmanager(*args, **kwargs)


class OpenApiSession:
    """Token-authenticated HTTPS session to the switch's OpenAPI."""

    def __init__(
        self,
        hostname: str,
        username: str,
        password: str,
        port: int = DEFAULT_PORT,
        verify: Union[bool, str] = False,
        timeout: int = 60,
    ) -> None:
        self.hostname = hostname
        self.port = port
        # with a name: set by open(), which connects to the name's address
        self.base_url = f"https://{_host(hostname)}:{port}{BASE_PATH}"
        self.username = username
        self.password = password
        self.verify = verify
        self.timeout = timeout
        self.session: Optional[requests.Session] = None
        self.token: Optional[str] = None
        # the switch's time, from the Date header of the last reply
        self.last_date: Optional[datetime] = None

    def open(self) -> None:
        self.session = requests.Session()
        self.session.verify = self.verify
        address = self.hostname
        if not _is_address(self.hostname):
            address = resolve(self.hostname, self.port)
            self.base_url = f"https://{_host(address)}:{self.port}{BASE_PATH}"
            if self.verify:
                self.session.mount("https://", _NameCheckAdapter(self.hostname))
        self.session.headers["Accept"] = "application/json"
        if not self.verify:
            self._mute_insecure_warning(address)
        try:
            self._login()
        except OpenApiUnreachable as exc:
            # not for a refused login (HTTP 401): the API is there
            raise ConnectionException(
                f"{exc}. The OpenAPI needs Fabric Engine 9.3.1 or later (a Premier, Pilot "
                "or Extreme Platform ONE license before 9.4.2) and 'openapi local-mgmt enable' "
                "(application mode)"
            ) from exc

    @staticmethod
    def _mute_insecure_warning(address: str) -> None:
        """No ``InsecureRequestWarning`` for requests to ``address`` (the
        certificate is self-signed and ``verify`` is off).

        A filter for this address only, added once and kept: requests of
        other code to other hosts still warn. Muting around each request
        (``warnings.catch_warnings``) is not thread-safe - with several
        sessions in threads the warning came through (seen under the NetBox
        discovery agent).
        """
        warnings.filterwarnings(
            "ignore",
            message=rf"Unverified HTTPS request is being made to host '{re.escape(address)}'",
            category=urllib3.exceptions.InsecureRequestWarning,
        )

    def close(self) -> None:
        if self.session is not None:
            self.session.close()
        self.session = None
        self.token = None

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        if self.session is None:
            raise ConnectionException("OpenAPI session is not open, call open() first")
        logger.debug("%s %s%s", method, self.base_url, path)
        kwargs = dict(kwargs)
        kwargs.setdefault("timeout", self.timeout)
        # a request that may change something is not sent a second time
        attempts = TLS_ATTEMPTS if kwargs.pop("resend", True) else 1
        # per request: with REQUESTS_CA_BUNDLE / CURL_CA_BUNDLE in the environment
        # requests ignores the session's "verify"
        kwargs.setdefault("verify", self.verify)
        for attempt in range(1, attempts + 1):
            try:
                return self.session.request(method, self.base_url + path, **kwargs)
            except requests.exceptions.SSLError as exc:
                retry = any(signature in str(exc) for signature in TLS_RETRY_SIGNATURES)
                if not retry or attempt == attempts:
                    raise OpenApiUnreachable(f"OpenAPI {method} {path} failed: {exc}") from exc
                logger.debug("%s %s: TLS error, attempt %d", method, path, attempt)
                time.sleep(TLS_RETRY_DELAY)
            except requests.RequestException as exc:
                raise OpenApiUnreachable(f"OpenAPI {method} {path} failed: {exc}") from exc
        raise AssertionError("unreachable")  # pragma: no cover

    def _login(self) -> None:
        self.token = None
        self.session.headers.pop("X-Auth-Token", None)  # type: ignore[union-attr]
        try:
            response = self._send(
                "POST",
                TOKEN_PATH,
                (200,),
                renew=False,
                json={"username": self.username, "password": self.password},
            )
        except OpenApiError as exc:
            # 401: wrong user name or password
            raise ConnectionException(
                f"OpenAPI login failed: HTTP {exc.status} {exc.message}".rstrip()
            ) from exc
        token = response.json().get("token")
        if not token:
            raise ConnectionException("OpenAPI login failed: no token in the reply")
        self.token = token
        self.session.headers["X-Auth-Token"] = token  # type: ignore[union-attr]

    def _send(
        self, method: str, path: str, ok: tuple, renew: bool, **kwargs: Any
    ) -> requests.Response:
        """Send a request and act on the reply's status (see the table at the
        top): renew the token on 401 (once, with ``renew``), wait and repeat
        on 429, raise ``OpenApiError`` for any other error status."""
        delay, longest = BUSY_DELAY
        deadline = time.monotonic() + self.timeout
        while True:
            response = self._request(method, path, **kwargs)
            status = response.status_code
            if status in ok:
                return response
            if status == EXPIRED_TOKEN and renew:
                renew = False
                self._login()
            elif status == BUSY and time.monotonic() + delay < deadline:
                logger.debug("%s %s: the switch is busy, again in %.2f s", method, path, delay)
                # not all waiting sessions at the same moment
                time.sleep(delay * random.uniform(0.5, 1.0))
                delay = min(delay * 2, longest)
            else:
                raise OpenApiError(method, path, status, *self._error(response))

    def _call(self, method: str, path: str, ok: tuple, **kwargs: Any) -> requests.Response:
        """Send a request with the token; see ``_send``."""
        response = self._send(method, path, ok, renew=True, **kwargs)
        self.last_date = self._date(response)
        return response

    def get(self, path: str) -> Any:
        """GET ``path`` (below ``/rest/openapi``) and return the decoded JSON."""
        return self._call("GET", path, (200,)).json()

    def post(self, path: str, body: Any, timeout: Optional[int] = None) -> Any:
        """POST JSON to ``path`` (an operation) and return the decoded reply."""
        response = self._call(
            "POST", path, (200, 201, 204), json=body, timeout=timeout or self.timeout
        )
        return response.json() if response.content else None

    def cli(self, commands: List[str], timeout: Optional[int] = None) -> List[str]:
        """Run CLI commands (``POST /v0/operation/system/cli``) and return
        the output of each.

        Every request starts in privileged EXEC mode and every command runs
        (``continue_on_failure``). The output is the CLI's text without the
        ``Command Execution Time`` banner; pipes (``| include``) are
        rejected. The reply's ``statusCode`` is not used: the switch counts
        any output containing "Error" as failed (``show sys-info`` prints
        ``System Error Info``), so the caller checks the text as it would
        check CLI output. The request is sent once, also after a TLS
        failure: a command may change something.
        """
        reply = self._call(
            "POST",
            CLI_PATH,
            (200, 207),
            params={"continue_on_failure": "true"},
            json=list(commands),
            timeout=timeout or self.timeout,
            resend=False,
        ).json()
        # errors come with "\r\n" (9.4: "^\r\n% Invalid input ..."), as over SSH: "\n"
        outputs = [e.get("cliOutput", "").replace("\r\n", "\n") for e in reply.get("data", [])]
        if len(outputs) != len(commands):
            raise CommandErrorException(
                f"OpenAPI CLI returned {len(outputs)} outputs for {len(commands)} commands"
            )
        return outputs

    @staticmethod
    def _date(response: requests.Response) -> Optional[datetime]:
        """The ``Date`` header (the API server runs on the switch, so it is the
        switch's clock)."""
        try:
            return parsedate_to_datetime(response.headers["Date"])
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def _error(response: requests.Response) -> Tuple[int, str]:
        """``(errorCode, message)`` of an error reply, from the safe fields of
        its body (never ``debugLog``, which holds the decoded token)."""
        try:
            body = response.json()
        except ValueError:
            return response.status_code, ""
        if isinstance(body, str):  # 429: "Client generic API limit reached"
            return response.status_code, body
        if not isinstance(body, dict):
            return response.status_code, ""
        code = body.get("errorCode")
        message = body.get("errorMessage") or body.get("detail") or body.get("title") or ""
        return (code if isinstance(code, int) else response.status_code), str(message)
