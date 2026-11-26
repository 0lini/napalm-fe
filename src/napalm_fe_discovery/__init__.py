"""Driver ``fe_discovery``: ``napalm.get_network_driver("fe_discovery")``.

NAPALM loads community drivers from the module ``napalm_<name>`` and takes
its first ``NetworkDriver`` subclass, so only the discovery driver is
imported here.
"""

from napalm_fe.discovery import FEDiscoveryDriver

__all__ = ("FEDiscoveryDriver",)
