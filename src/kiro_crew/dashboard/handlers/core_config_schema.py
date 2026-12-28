"""The editable config paths and their rules, at their dashboard import path.

The table lives in :mod:`kiro_crew.config_editable_rules`, outside this package, so
``kirocrew config set`` reads it without loading the dashboard handlers. This path
names the SAME module object rather than a copy, so a caller that patches a rule
here changes the one table every consumer reads.
"""

import sys

from kiro_crew import config_editable_rules as _rules

sys.modules[__name__] = _rules
