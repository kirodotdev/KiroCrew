"""Compatibility alias; implementation belongs to accounts.resolver."""
import sys
from ..accounts import resolver as _implementation
sys.modules[__name__] = _implementation
