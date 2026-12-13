"""Compatibility alias for the Session-owned transcript repair."""
import sys
from ..session import tool_transcript_repair as _implementation

sys.modules[__name__] = _implementation
