"""NAPALM driver with the extra getters of NetBox discovery (orb-agent).

orb-agent's device-discovery calls ``get_interfaces_lag`` and
``get_interfaces_vlans`` when a driver has them. They are not part of
NAPALM's ``NetworkDriver`` (NAPALM's test suite rejects extra public
methods), so they live in this subclass, like orb-agent's own extensions of
the Cisco drivers. Use it as driver ``fe_discovery``.
"""

from typing import Dict

from napalm_fe import openapi_parsers
from napalm_fe.fe import FEDriver


class FEDiscoveryDriver(FEDriver):
    """``FEDriver`` plus the optional getters of NetBox discovery."""

    def get_interfaces_lag(self) -> Dict[str, str]:
        """Return ``{member port: "MLT-<id>"}`` from the operational MLT state."""
        return openapi_parsers.interfaces_lag(self._api_get("/v0/state/lag"))

    def get_interfaces_vlans(self) -> Dict[str, Dict]:
        """Return the 802.1Q mode of each port / MLT.

        ``{"1/5": {"mode": "access", "tagged": [], "untagged": 10}, "MLT-1":
        {"mode": "trunk", "tagged": [10, 20], "untagged": None}, "1/3":
        {"mode": "routed", ...}}``; members of an MLT are not listed (their
        VLANs are the MLT's).
        """
        return openapi_parsers.interfaces_vlans(
            self._api_get("/v0/configuration/vlan/interfaces"),
            self._api_get("/v0/configuration/vlan/ports"),
        )
