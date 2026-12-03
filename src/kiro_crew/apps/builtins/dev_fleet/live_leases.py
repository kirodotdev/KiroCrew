"""Dev Fleet's import path for :mod:`kiro_crew.gateway_cutover.leases`: the gateway-held removal leases and checkout start reservations.

The code moved into core with the cutover. This path names the SAME module object rather
than a copy, so a caller that imports or patches it here reaches the one module the
gateway's cutover runs, and a patch through ``live`` (the Dev Fleet facade, whose owner
this module is) lands where the code reads it.
"""

import sys

from kiro_crew.gateway_cutover import leases as _moved

sys.modules[__name__] = _moved
