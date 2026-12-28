"""The Settings -> Advanced page's schema-derived rules, at their dashboard import path.

They live in :mod:`kiro_crew.config_all_settings`, outside this package, so
``kirocrew config set`` checks a number with no listed rule without loading the
dashboard handlers. This path names the SAME module object rather than a copy, so a
caller that patches a rule here changes the one every consumer reads.
"""

import sys

from kiro_crew import config_all_settings as _all_settings

sys.modules[__name__] = _all_settings
