"""What every part of a runner shares: the error a runner call raises and its detail text.

Contract: ``docs/system-specs/modules/kirocrew-server.md`` section 4.
"""

from __future__ import annotations

#: The longest detail a runner reports or the server keeps for one piece of work.
DETAIL_MAX_CHARS = 300


class SandboxError(Exception):
    """A runner call that failed; the message is safe to show and never holds a secret."""


def short_detail(text: object) -> str:
    """``text`` as one printable line of at most :data:`DETAIL_MAX_CHARS` characters."""
    flat = " ".join(str(text).split())
    flat = "".join(c for c in flat if c.isprintable())
    if len(flat) > DETAIL_MAX_CHARS:
        flat = flat[: DETAIL_MAX_CHARS - 1] + "…"
    return flat
