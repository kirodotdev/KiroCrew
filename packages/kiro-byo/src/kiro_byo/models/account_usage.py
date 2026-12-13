"""Compatibility alias; implementation belongs to accounts.usage."""
import sys
from ..accounts import usage as _implementation
sys.modules[__name__] = _implementation
