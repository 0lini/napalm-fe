"""Run the standard NAPALM getter test-suite against mocked device output."""

import pytest
from napalm.base import NetworkDriver
from napalm.base.test.getters import BaseTestGetters

from napalm_fe import FEDriver

# Public methods NetBox discovery (orb-agent) calls besides NAPALM's
DISCOVERY_GETTERS = (
    "get_interfaces_lag",
    "get_interfaces_vlans",
    "get_modules",
    "get_chassis_members",
)


@pytest.mark.usefixtures("set_device_parameters")
class TestGetter(BaseTestGetters):
    """Test get_* methods."""

    def test_method_signatures(self, monkeypatch):
        """NAPALM's check, with the NetBox discovery getters as known methods."""
        for name in DISCOVERY_GETTERS:
            monkeypatch.setattr(NetworkDriver, name, getattr(FEDriver, name), raising=False)
        super().test_method_signatures()

    def test_get_ntp_peers(self):
        """Fabric Engine has NTP servers only (NAPALM's test wants a peer)."""
        assert self.device.get_ntp_peers() == {}
