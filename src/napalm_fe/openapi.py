"""HTTP session for the Fabric Engine OpenAPI.

The switch serves the API at ``https://<switch>:9443/rest/openapi`` once
``openapi local-mgmt enable`` is configured (Premier license). Requests carry
a token from ``POST /v0/operation/auth-token/:generate`` in the
``X-Auth-Token`` header; it is valid for 24 hours. The schema also has
``auth-token/:disable`` and ``:enable``, without a description; they may
switch token authentication off for the whole switch, so they are never
called.

Error bodies contain a ``debugLog`` with the decoded token (user, source
address, expiry); it is never passed on.
"""

import logging
import warnings
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Optional, Union

import requests
import urllib3
from napalm.base.exceptions import CommandErrorException, ConnectionException

logger = logging.getLogger(__name__)

BASE_PATH = "/rest/openapi"
TOKEN_PATH = "/v0/operation/auth-token/:generate"
DEFAULT_PORT = 9443

# Fields of an error body that are safe to show ("debugLog" is not)
ERROR_FIELDS = ("errorCode", "errorMessage", "resource", "status", "title", "detail")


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
        host = f"[{hostname}]" if ":" in hostname else hostname  # IPv6 address
        self.base_url = f"https://{host}:{port}{BASE_PATH}"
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
        self.session.headers["Accept"] = "application/json"
        try:
            self._login()
        except ConnectionException as exc:
            raise ConnectionException(
                f"{exc}. The OpenAPI needs Fabric Engine 9.3.1 or later, a Premier (or "
                "Pilot / Extreme Platform ONE) license and 'openapi local-mgmt enable' "
                "(application mode)"
            ) from exc

    def close(self) -> None:
        if self.session is not None:
            self.session.close()
        self.session = None
        self.token = None

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        if self.session is None:
            raise ConnectionException("OpenAPI session is not open, call open() first")
        logger.debug("%s %s%s", method, self.base_url, path)
        kwargs.setdefault("timeout", self.timeout)
        try:
            with warnings.catch_warnings():
                if not self.verify:
                    # self-signed certificate: no warning on every request (only
                    # for this session's requests, not process-wide)
                    warnings.simplefilter("ignore", urllib3.exceptions.InsecureRequestWarning)
                return self.session.request(method, self.base_url + path, **kwargs)
        except requests.RequestException as exc:
            raise ConnectionException(f"OpenAPI {method} {path} failed: {exc}") from exc

    def _login(self) -> None:
        self.token = None
        self.session.headers.pop("X-Auth-Token", None)  # type: ignore[union-attr]
        response = self._request(
            "POST", TOKEN_PATH, json={"username": self.username, "password": self.password}
        )
        if response.status_code != 200:
            raise ConnectionException(f"OpenAPI login failed: {self._error(response)}")
        token = response.json().get("token")
        if not token:
            raise ConnectionException("OpenAPI login failed: no token in the reply")
        self.token = token
        self.session.headers["X-Auth-Token"] = token  # type: ignore[union-attr]

    def _call(self, method: str, path: str, ok: tuple, **kwargs: Any) -> requests.Response:
        """Send a request; an expired token (401) is renewed once."""
        response = self._request(method, path, **kwargs)
        if response.status_code == 401:
            self._login()
            response = self._request(method, path, **kwargs)
        if response.status_code not in ok:
            raise CommandErrorException(f"OpenAPI {method} {path} failed: {self._error(response)}")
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

    @staticmethod
    def _date(response: requests.Response) -> Optional[datetime]:
        """The ``Date`` header (the API server runs on the switch, so it is the
        switch's clock)."""
        try:
            return parsedate_to_datetime(response.headers["Date"])
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def _error(response: requests.Response) -> str:
        """Status and the safe fields of an error body (never ``debugLog``)."""
        status = f"HTTP {response.status_code}"
        try:
            body = response.json()
        except ValueError:
            return status
        details = {k: body[k] for k in ERROR_FIELDS if k in body} if isinstance(body, dict) else {}
        return f"{status} {details}" if details else status
