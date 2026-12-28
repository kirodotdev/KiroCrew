"""The error a name from a request raises when it cannot be one plain file name.

The code that joins a name onto a folder raises it, and the dashboard answers it
with a 400 (``dashboard/server_runtime/middleware_chain.py``, ``spa_fallback``).
"""

from __future__ import annotations


class InvalidNameError(ValueError):
    """A name holding a path separator, ``..`` or a NUL. Still a ``ValueError``."""

    code = "invalid_name"
