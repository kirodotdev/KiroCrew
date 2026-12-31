"""``python -m kiro_crew.channel_host posture --member NAME``: the policy's account ceiling.

A chat app's administrator may pin which accounts its channel may join, and which
conversations it may use (the ``allowed_channel_ids`` leaf): a
policy-only ``channels.posture.<member>.<leaf>`` allowlist (for one chat app, the
workspace or organization ids it may sign in to). A channel server learns which
account its token belongs to only once it signs in, and it imports nothing from
``kiro_crew``, so the host hands it this command, as it hands it the file gate.

Reads one JSON object from stdin, ``{"ids": {leaf: value, ...}}``, and writes one
line, ``{"ok": true}`` or ``{"ok": false, "leaf": ...}``; with ``--serve`` it answers
one request per line until stdin closes, and also answers ``{"args": {...}}`` with
Kiro Crew's text scrub (``scrub_gate``). Each pair is asked as
``governance_permits("channels", "<member>/<leaf>:<value>")``. An empty value can
satisfy no pinned allowlist, so it is probed with a value no real id equals: a
pinned leaf denies it. Any error answers ``ok: false``: a governance error must
not admit an account the ceiling would refuse. With no policy, every leaf
permits, so a standalone host is unaffected.
"""

from __future__ import annotations

import io
import json
import sys
from typing import Any, BinaryIO

from kiro_crew.bounded_read import bounded_read
from kiro_crew.channel_host.settings import valid_name

_MAX_REQUEST = 16 * 1024
#: The posture leaf that lists the conversations a channel may read and write.
CONVERSATION_LEAF = "allowed_channel_ids"
#: A value no real account id can equal, for probing whether a leaf is pinned.
_UNPINNED_PROBE = "\x00__unpinned_probe__"
#: The operation a posture decision's SEL record names, with the member after it.
AUDIT_TOOL = "channel_server.posture"


def check(member: str, ids: dict[str, Any]) -> tuple[bool, str]:
    """``(permitted, the first leaf refused)`` for *ids* under *member*'s posture."""
    from kiro_crew.platform.governance_profiles import vet_and_audit

    for leaf, value in ids.items():
        if not valid_name(str(leaf)) or not isinstance(value, str):
            return False, str(leaf)
        # fail_closed: an evaluation error refuses, as the other channels gates do;
        # without it the helper answers "no opinion", which permits. Each decision,
        # grant or refusal, gets its SEL record; the write never touches stdout.
        decision = vet_and_audit(
            "channels",
            f"{member}/{leaf}:{value or _UNPINNED_PROBE}",
            session_key="",
            tool_name=f"{AUDIT_TOOL}:{member}",
            fail_closed=True,
            log_warning=False,
        )
        if getattr(decision, "permitted", False) is not True:
            return False, str(leaf)
    return True, ""


def conversation_permitted(member: str, conversation: str) -> bool:
    """Whether the policy's posture lets *member*'s channel use *conversation*.

    Fails closed on any error, as the built-in channel's own conversation gate does.
    """
    try:
        return check(member, {CONVERSATION_LEAF: conversation})[0]
    except Exception:
        return False


def run(member: str, stdin: BinaryIO, stdout: BinaryIO, builtin: bool = False) -> int:
    """Answer one request. *builtin*: Kiro bot messaging's own server, which no
    ``channels`` rule governs, its posture included, so every leaf permits; the
    host sets it on that server's command alone, never by its name."""
    try:
        request = json.loads(bounded_read(stdin, _MAX_REQUEST + 1)[:_MAX_REQUEST] or b"{}")
        ids = request.get("ids") if isinstance(request, dict) else None
        if not valid_name(member) or not isinstance(ids, dict):
            raise ValueError("bad request")
        ok, leaf = (True, "") if builtin else check(member, ids)
    except Exception:  # fail closed, whatever went wrong
        ok, leaf = False, ""
    stdout.write(json.dumps({"ok": ok, "leaf": leaf}).encode("utf-8") + b"\n")
    stdout.flush()
    return 0


def serve(member: str, stdin: BinaryIO, stdout: BinaryIO, builtin: bool = False) -> int:
    """Answer one request per line until stdin closes, so a server asks per call.

    A server checks every conversation a bot names, and a fresh process per call
    would cost seconds of imports each time. A ``{"args": ...}`` line is a text
    scrub instead (``scrub_gate``), so a server that cannot import the scrub asks
    this same process and runs no second one.
    """
    from kiro_crew.channel_host import scrub_gate

    for line in stdin:
        scrub, request = scrub_gate.is_scrub_request(line)
        if scrub:
            stdout.write(json.dumps(scrub_gate.answer(request, len(line))).encode("utf-8") + b"\n")
            stdout.flush()
            continue
        run(member, io.BytesIO(line), stdout, builtin)
    return 0


def main(member: str, serve_lines: bool = False, builtin: bool = False) -> int:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.platform import boot_platform

    boot_platform(KiroCrewConfig.load())
    if serve_lines:
        return serve(member, sys.stdin.buffer, sys.stdout.buffer, builtin)
    return run(member, sys.stdin.buffer, sys.stdout.buffer, builtin)
