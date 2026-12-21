"""Whether a sign-in link a dashboard session lent has been opened yet.

The one fact the Connect-your-phone dialog needs to take its code off screen.
It is derived from what the link-to-cookie exchange already records, so this
module stores nothing and has no state to keep in step with the exchange.
"""

from __future__ import annotations

import json

from kiro_crew.dashboard import token_auth_tokens as _tokens


def _signed_claims(token: str) -> dict[str, object] | None:
    """The claims of *token* when this gateway signed it, else ``None``."""
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    try:
        payload = _tokens._b64url_decode(parts[0])
    except Exception:
        return None
    if not _tokens._ct_eq(parts[1], _tokens._sign(payload)):
        return None
    try:
        data = json.loads(payload)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def link_redeemed(link_token: str, session_token: str) -> bool | None:
    """Whether the sign-in link *link_token* has been used, for the family that lent it.

    *session_token* is the caller's own credential, the one the token middleware
    validated for this request. The answer is ``None`` unless this gateway signed
    *link_token*, it is a sign-in link (a session, refresh, app or connector
    credential is not one), and its nearest ancestor is the caller's credential
    family: the lineage ``_caller_bounds`` stamps on a link a session lends. A
    session opened from the link has the link's own nonce as its family, so the
    device that used it gets ``None`` too. A caller with no session token of its
    own (it lent no link with a lineage) always gets ``None``.

    ``True`` means the link's nonce is on the revoked-nonce store. The exchange
    puts it there the first time the link is opened, in any browser; a logout
    that presents the link itself as the session cookie puts it there as well.
    Nothing about the device is stored there, so nothing about it is returned.
    A dict lookup in memory, so the event loop may call it.
    """
    caller = _signed_claims(session_token)
    family = _tokens.token_family(caller) if caller is not None else ""
    if not family:
        return None
    link = _signed_claims(link_token)
    if link is None or link.get("aud") == _tokens.CONNECTOR_AUDIENCE:
        return None
    # A sign-in link carries no ``kind``; a session and a refresh token each do.
    if link.get("kind") or link.get("app"):
        return None
    nonce = link.get("nonce")
    if not isinstance(nonce, str) or not nonce:
        return None
    lender = _tokens.token_ancestors(link).split(",", 1)[0]
    if not lender or not _tokens._ct_eq(lender, family):
        return None
    return _tokens._get_revoked_store().is_revoked(nonce)
