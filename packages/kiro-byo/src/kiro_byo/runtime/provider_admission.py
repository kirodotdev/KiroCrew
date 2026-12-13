"""Compatibility alias for the Provider-owned admission implementation."""
import sys
from ..providers import admission as _implementation

sys.modules[__name__] = _implementation
