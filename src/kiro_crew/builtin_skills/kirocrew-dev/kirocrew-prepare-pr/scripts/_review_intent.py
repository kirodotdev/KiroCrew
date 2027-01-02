"""The change's intent (title and description) for a local review lane.

local_review.py re-exports ``collect_intent`` and ``frame_intent``, which stay its
import path. ``collect_intent`` takes that script's ``run``, so every command goes
through its vetted runner and a test that patches it reaches this code too.
"""

from __future__ import annotations

import json
import re
import secrets
from typing import Callable, Optional

_Run = Callable[..., "tuple[int, str, str]"]

# Functional mirror of the workflow's perl media filter. Media links are pure
# prompt-budget cost with no review signal; this is the one auxiliary transform
# whose implementation is ours rather than lifted, because a perl regex is not
# portable into Python verbatim. It carries no contract meaning.
_MEDIA_SUBS = (
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), "[image removed]"),
    (re.compile(r"<img\b[^>]*>", re.IGNORECASE), "[image removed]"),
    (re.compile(r"<video\b[^>]*>.*?</video>", re.IGNORECASE | re.DOTALL), "[video removed]"),
    (re.compile(r"<source\b[^>]*>", re.IGNORECASE), ""),
    (
        re.compile(r"^\s*https?://\S*user-attachments/\S+\s*$", re.IGNORECASE | re.MULTILINE),
        "[media removed]",
    ),
)


def collect_intent(run: _Run, worktree: str, no_description: str) -> tuple[str, str]:
    """Return (intent_text, source) - the PR's title/body, else the commit message."""
    rc, out, _ = run(["gh", "pr", "view", "--json", "title,body"], cwd=worktree)
    if rc == 0 and out.strip():
        try:
            payload = json.loads(out)
        except ValueError:
            payload = {}
        title = (payload.get("title") or "").strip()
        if title:
            # As CI's capture keeps it: leading bytes count toward its cap.
            body = payload.get("body") or no_description
            text = "Title: {}\n\nDescription:\n{}".format(title, body)
            return text.rstrip("\n"), "pull request"
    # Under log.showSignature a signed commit's verification lines print first.
    rc, out, _ = run(["git", "log", "-1", "--no-show-signature", "--pretty=%B"], cwd=worktree)
    message = out.strip()
    if not message:
        return "", "unavailable"
    lines = message.splitlines()
    body = "\n".join(lines[1:]).strip() or no_description
    return "Title: {}\n\nDescription:\n{}".format(lines[0].strip(), body), "commit message"


def frame_intent(
    intent: str, framing: str, unavailable: str, truncation_notice: Optional[str], cap: int
) -> str:
    """Wrap the intent in the workflow's own UNTRUSTED framing + nonce markers."""
    for pattern, replacement in _MEDIA_SUBS:
        intent = pattern.sub(replacement, intent)
    encoded = intent.encode("utf-8")
    truncated = len(encoded) > cap
    if truncated:
        intent = encoded[:cap].decode("utf-8", "ignore")
    nonce = secrets.token_hex(16)
    out = [framing, "PR_INTENT_BEGIN::{}".format(nonce)]
    if intent.strip():
        out.append(intent)
        if truncated and truncation_notice:
            out.append(truncation_notice)
    else:
        out.append(unavailable)
    out.append("PR_INTENT_END::{}".format(nonce))
    return "\n".join(out)
