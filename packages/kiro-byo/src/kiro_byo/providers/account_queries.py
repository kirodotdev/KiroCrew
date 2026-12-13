"""Compatibility alias; implementation belongs to accounts.queries."""
import sys
from ..accounts import queries as _implementation
sys.modules[__name__] = _implementation
