"""The gateway's mark on a Slack thread it opened itself in the configured owner's DM.

A dashboard chat whose one link is a Slack thread is admitted as an owner-DM
conductor (``dashboard.session_control_parts.target_authorization``) only when that
thread is one the gateway itself created in the owner's 1:1 DM with the app: the
``slack.auto_link_sessions`` first-message hook or the Connect to Slack row posting
a NEW anchor to ``open_dm(owner_id)`` (``dashboard.chat_slack.link_slot_to_slack``).
That fact is recorded on the session's row in ``session_map.json`` as this mark.

The row is writable by in-sandbox code, so the mark is a MAC the gateway alone can
mint, under a purpose key derived from ``token_signing.key`` exactly as
:mod:`kiro_crew.mirror_admission` does: a planted or copied mark for another
session, another channel, another thread or another owner does not verify. It is
minted in ONE place, the fresh-anchor branch named above, and verified in one place,
the owner-DM clause. The map drops it whenever the link changes or is cleared
(``session_map_links``), so a relink, a link to an existing thread, a thread import,
a resume and a restored row never carry one. The residual is the one
:mod:`kiro_crew.mirror_admission` states for its own record: a mark copied while
the link stood can be written back by code that can write the map file.
"""

from __future__ import annotations

import hashlib
import hmac
import re

from kiro_crew.dashboard import token_secret
from kiro_crew.messaging.link import canonical_key

_MARK_KEY_DOMAIN = b"kiro-crew:slack-owner-dm-mark:key:v1\x00"
_MARK_MATERIAL_DOMAIN = "kiro-crew-slack-owner-dm-mark-v1"
_HEX_DIGEST = re.compile(r"[0-9a-f]{64}")


def _purpose_key() -> bytes:
    return hmac.new(token_secret._get_secret(), _MARK_KEY_DOMAIN, hashlib.sha256).digest()


def _material(session_key: str, channel_id: str, thread_ts: str, owner_id: str) -> bytes:
    parts = [
        _MARK_MATERIAL_DOMAIN,
        canonical_key(str(session_key or "")),
        str(channel_id or ""),
        str(thread_ts or ""),
        str(owner_id or ""),
    ]
    return "\0".join(parts).encode("utf-8", "surrogatepass")


def sign_owner_dm_mark(session_key: str, channel_id: str, thread_ts: str, owner_id: str) -> str:
    """The mark for a thread the gateway just posted in *owner_id*'s DM, hex-encoded."""
    if not (session_key and channel_id and thread_ts and owner_id):
        return ""
    return hmac.new(
        _purpose_key(), _material(session_key, channel_id, thread_ts, owner_id), hashlib.sha256
    ).hexdigest()


def verify_owner_dm_mark(
    session_key: str, channel_id: str, thread_ts: str, owner_id: str, recorded: object
) -> bool:
    """Whether *recorded* is this gateway's mark for exactly this session, thread and owner.

    Never raises: every shape a planted row can take is a refusal. Constant-time.
    """
    try:
        if not isinstance(recorded, str) or not _HEX_DIGEST.fullmatch(recorded):
            return False
        expected = sign_owner_dm_mark(session_key, channel_id, thread_ts, owner_id)
        return bool(expected) and hmac.compare_digest(expected, recorded)
    except Exception:
        return False
