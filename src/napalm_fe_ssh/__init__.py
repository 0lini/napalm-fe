"""NAPALM driver ``fe_ssh``: Extreme Networks Fabric Engine over SSH.

``get_network_driver("fe_ssh")`` imports this module; the driver lives in
``napalm_fe.fe_ssh``. Only the driver class is imported here: NAPALM takes
the first ``NetworkDriver`` subclass it finds in the module.
"""

from napalm_fe.fe_ssh import FESSHDriver

__all__ = ("FESSHDriver",)
