"""Compatibility alias for Crew-owned projection of Saved Agent metadata."""
import sys
from .host import agent_projection as _implementation

sys.modules[__name__] = _implementation
