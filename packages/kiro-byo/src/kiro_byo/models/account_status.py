"""Compatibility alias; implementation belongs to accounts.service."""
import sys
from ..accounts import service as _implementation
sys.modules[__name__] = _implementation
