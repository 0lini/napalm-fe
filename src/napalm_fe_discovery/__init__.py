"""Driver ``fe_discovery``: ``fe`` plus the optional getters of NetBox discovery.

orb-agent's device-discovery calls ``get_interfaces_lag`` and
``get_interfaces_vlans`` when a driver has them. They are not part of
NAPALM's ``NetworkDriver`` (NAPALM's test suite rejects extra public
methods), so they are not on ``fe``. NAPALM loads ``get_network_driver("fe_discovery")``
from this module and takes its first ``NetworkDriver`` subclass, so only
this class may be defined or imported here.
"""

from typing import Dict

from napalm_fe import fe as _fe
from napalm_fe import openapi_parsers


class FEDiscoveryDriver(_fe.FEDriver):
    """``FEDriver`` plus ``get_interfaces_lag`` and ``get_interfaces_vlans``."""

    def get_interfaces_lag(self) -> Dict[str, str]:
        """Return ``{member port: "MLT-<id>"}`` from the operational MLT state."""
        return openapi_parsers.interfaces_lag(self._api_get("/v0/state/lag"))

    def get_interfaces_vlans(self) -> Dict[str, Dict]:
        """Return the 802.1Q mode of each port / MLT outside an MLT:
        ``{"1/5": {"mode": "access", "tagged": [], "untagged": 10}, ...}``."""
        return openapi_parsers.interfaces_vlans(
            self._api_get("/v0/configuration/vlan/interfaces"),
            self._api_get("/v0/configuration/vlan/ports"),
        )


__all__ = ("FEDiscoveryDriver",)
