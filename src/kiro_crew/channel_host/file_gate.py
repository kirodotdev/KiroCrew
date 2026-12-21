"""``python -m kiro_crew.channel_host gate-file``: file_send's upload gate for a channel server.

A channel server imports nothing from ``kiro_crew`` (``channel-host.md``), yet a
file it posts to a chat app must pass the same judgment ``file_send`` does. So the
host hands each server this command (``CHANNEL_FILE_GATE``) and the server runs it
once per upload. It calls the one shared gate,
:func:`kiro_crew.dashboard.handlers.files._gate_upload_file` (containment to the
outbox or the workspace root, the descriptor-safe read, the binary MIME allowlist,
the credential content scans, SEL audit of each refusal), under its own
``tool_kind`` lane, and writes the bytes it checked. The server uploads those
bytes, never a second read of the path.

stdin: one JSON object ``{"path": <absolute path>, "filename": <name>, "bot": <bot>}``.
stdout: one JSON line, ``{"ok": true, "size": N, "path": <resolved>}`` followed by
exactly N bytes, or ``{"ok": false, "code": ..., "error": ...}``. Exit 0 either
way; any other exit means the gate could not run, and the server refuses.
"""

from __future__ import annotations

import json
import sys
from typing import Any, BinaryIO

from kiro_crew.bounded_read import bounded_read

#: SEL ``tool_kind`` of this leg, beside the ones file_send's other callers use.
TOOL_KIND = "channel_server"
#: Request size cap: a path, a name and a bot name.
_MAX_REQUEST = 16 * 1024


def gate(server: str, request: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
    """The gate's verdict as a header, and the checked bytes when it admits the file."""
    from kiro_crew.dashboard.handlers import files

    # Not narrowed here: the gate answers a non-string with its own refusal.
    path, filename = request.get("path", ""), request.get("filename", "")
    bot = request.get("bot", "")
    refused, resolved, raw = files._gate_upload_file(path, filename, tool_kind=TOOL_KIND)
    if refused is not None:
        body = json.loads(refused.body or b"{}")  # type: ignore[arg-type]
        return {"ok": False, "code": body.get("code", ""), "error": body.get("error", "")}, b""
    assert resolved is not None and raw is not None  # narrowed by the gate
    files._audit_file_send(
        leg=TOOL_KIND,
        outcome="approved",
        downstream=server,
        resources=f"bot={bot} file={resolved}",
    )
    return {"ok": True, "size": len(raw), "path": str(resolved)}, raw


def run(server: str, stdin: BinaryIO, stdout: BinaryIO) -> int:
    try:
        request = json.loads(bounded_read(stdin, _MAX_REQUEST + 1)[:_MAX_REQUEST] or b"{}")
    except ValueError:
        request = None
    if not isinstance(request, dict):
        header, raw = {
            "ok": False,
            "code": "bad_request",
            "error": "request must be a JSON object",
        }, b""
    else:
        header, raw = gate(server, request)
    stdout.write(json.dumps(header).encode() + b"\n" + raw)
    stdout.flush()
    return 0


def main(server: str) -> int:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.platform import boot_platform

    # The gate's redaction and audit read the platform context; a gateway whose
    # profile is not standalone refuses every call until it is composed.
    boot_platform(KiroCrewConfig.load())
    return run(server, sys.stdin.buffer, sys.stdout.buffer)
