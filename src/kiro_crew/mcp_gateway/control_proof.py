"""Proof that a ``claim`` or ``abort`` control frame came from outside every agent sandbox.

The gateway daemon's socket is open to every process of the user, so the socket gate
alone does not say who sent a frame. The owning gateway is recognised by its peer pid
(``daemon.control._owner_sender_refusal``). A local ``kirocrew chat``, ``kirocrew run``
or ``kirocrew eval`` is not the owner, yet it legitimately claims the runtimes it starts
and aborts their calls. What it has, and a process inside an agent sandbox does not, is
read access to the dashboard token-signing key (``token_signing.key``): every sandbox
tier masks that file (``sandbox_leaves._CREW_HIDDEN_LEAVES``, unreadable on Linux), and
only processes running as the user outside a sandbox can open it.

So a sender attaches :data:`PROOF_FIELD`, an HMAC over the rest of the frame keyed by a
subkey derived from that key, and the daemon accepts a ``claim`` or ``abort`` from a
non-owner only when the proof verifies. The raw key never leaves the file: the subkey is
one HMAC step under :data:`_SUBKEY_DOMAIN`, so this proof, the dashboard tokens and
every other use of the key are signed with different keys. Binding the whole frame means
a proof for one runtime or session cannot be moved onto another.

A process that cannot read the key (inside a sandbox, or a host whose key is missing or
unreadable) sends no proof; its frame is then judged by the owner check alone.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The frame key that carries the proof. Excluded from the signed message.
PROOF_FIELD = "control_proof"

_SUBKEY_DOMAIN = b"kirocrew/mcp-gateway/control-proof/v1"


def _root_key() -> Optional[bytes]:
    """The persisted token-signing key, or ``None`` when this process cannot read it."""
    try:
        from kiro_crew.dashboard.token_secret import get_persisted_secret

        return get_persisted_secret()
    except Exception:  # a masked, missing or unreadable key: no proof from here
        logger.debug("control proof unavailable: token-signing key not readable", exc_info=True)
        return None


def _message(frame: dict[str, Any]) -> bytes:
    body = {k: v for k, v in frame.items() if k != PROOF_FIELD}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _mac(root: bytes, frame: dict[str, Any]) -> str:
    subkey = hmac.new(root, _SUBKEY_DOMAIN, hashlib.sha256).digest()
    return hmac.new(subkey, _message(frame), hashlib.sha256).hexdigest()


def sign(frame: dict[str, Any]) -> dict[str, Any]:
    """Attach the proof to *frame* in place and return it; unchanged when no key is readable.

    Call it last, once the frame holds every field it is sent with. Reads a file on the
    first call in a process, so call it off the event loop.
    """
    root = _root_key()
    if root is not None:
        frame[PROOF_FIELD] = _mac(root, frame)
    return frame


def verify(frame: dict[str, Any]) -> bool:
    """True when *frame* carries a proof made with this data home's key over this frame."""
    proof = frame.get(PROOF_FIELD)
    if not isinstance(proof, str) or not proof:
        return False
    root = _root_key()
    if root is None:
        return False
    return hmac.compare_digest(proof, _mac(root, frame))
