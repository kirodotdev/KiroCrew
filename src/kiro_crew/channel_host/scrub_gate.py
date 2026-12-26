"""The text scrub a channel server asks of its posture gate process.

A channel server that cannot import ``kiro_crew`` (the Rust build of the Slack
server) sends a bot's tool arguments, as one ``{"args": {...}}`` line, to the
posture gate it already keeps running (``posture --serve``, see
``posture_gate.serve``). They come back scrubbed with
:func:`kiro_crew.security.exfil.redact_exfiltration_urls_then_credentials`, the
scrub the facade and the built-in channel posts use, so a bot that calls the
server without the facade is held to the same text rule, and the server runs no
second Python process for it.

The answer is ``{"ok": true, "args": {...}}`` with every string scrubbed, or
``{"ok": false}`` for a request it cannot read. The server sends nothing it got
no ``ok`` for.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.channel_host.facade_bridge import _scrub

#: The largest request line read; a longer one is refused, never cut.
MAX_REQUEST = 1024 * 1024


def answer(request: Any, size: int) -> dict[str, Any]:
    """The scrubbed ``args`` of one parsed *request* of *size* bytes, or a refusal."""
    from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials

    try:
        if size > MAX_REQUEST:
            raise ValueError("request too large")
        args = request.get("args") if isinstance(request, dict) else None
        if not isinstance(args, dict):
            raise ValueError("bad request")
        return {"ok": True, "args": _scrub(args, redact_exfiltration_urls_then_credentials)}
    except Exception:  # fail closed, whatever went wrong
        return {"ok": False}


def is_scrub_request(line: bytes) -> tuple[bool, Any]:
    """Whether *line* asks for a scrub (an object with ``args``), and what it parsed to."""
    if len(line) > MAX_REQUEST:
        return True, None  # refused by answer(); never parsed
    try:
        request = json.loads(line)
    except ValueError:
        return False, None
    return isinstance(request, dict) and "args" in request, request
