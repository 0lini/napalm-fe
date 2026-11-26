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

import ipaddress
import logging
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Optional, Union

import requests
import urllib3
from napalm.base.exceptions import CommandErrorException, ConnectionException

logger = logging.getLogger(__name__)

BASE_PATH = "/rest/openapi"
TOKEN_PATH = "/v0/operation/auth-token/:generate"
DEFAULT_PORT = 9443

# Fields of an error body that are safe to show ("debugLog" is not)
ERROR_FIELDS = ("errorCode", "errorMessage", "resource", "status", "title", "detail")


def _host(hostname: str) -> str:
    try:
        if ipaddress.ip_address(hostname).version == 6:
            return f"[{hostname}]"
    except ValueError:
        pass
    return hostname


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
        if not self.verify:
            # like NAPALM's NX-API client: no warning on every request
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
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

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        """GET ``path`` (below ``/rest/openapi``) and return the decoded JSON."""
        return self._call("GET", path, (200,), params=params).json()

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
        try:
            body = response.json()
        except ValueError:
            return f"HTTP {response.status_code}"
        if not isinstance(body, dict):
            return f"HTTP {response.status_code}"
        details = {k: body[k] for k in ERROR_FIELDS if k in body}
        status = f"HTTP {response.status_code}"
        return f"{status} {details}" if details else status
