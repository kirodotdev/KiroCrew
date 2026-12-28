"""The model-pin entitlement checks, at their dashboard import path.

They live in :mod:`kiro_crew.config_model_pins`, outside this package, so the
editable-config table that names their validator loads without the dashboard
handlers. This path names the SAME module object rather than a copy, so a caller
that patches a check here changes the one every consumer calls.
"""

import sys

from kiro_crew import config_model_pins as _pins

sys.modules[__name__] = _pins
