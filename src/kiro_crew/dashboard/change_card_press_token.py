"""The press token: the credential a channel press of a change card carries.

The owner presses Apply, Decline or Undo on a change card a messaging channel shows.
Nothing in the gateway can run that press as a browser request, so the gateway sends
the one request a dashboard owner would send, ``POST
/v1/crew/owner/cards/{card_id}/decision`` (``crew_api_owner_cards``), to its own
loopback listener, carrying this token in :data:`PRESS_HEADER`. The token-auth arm
(:mod:`kiro_crew.dashboard.change_card_press_gate`) admits that request as the owner
only when the token is one this process handed out for exactly that request.

A token is a random nonce (:func:`mint`) that only this process's memory holds,
together with the one request it authorizes:

* the card id, its revision, the op, the step, the method, the path with its query,
  and a SHA-256 digest of the body, each compared with what the request carries
  (:func:`check`), and the owner's press it was minted for (``presser``), which the
  grant names;
* single use: the first check that reads it spends it, whatever that check answers;
* :data:`LIFETIME_SECS` long.

Nothing outside the gateway can make one, since no one else holds the nonce, and
nothing here is written to disk: a restart drops every unspent token, and a press
whose token was dropped is refused and pressed again.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

#: The request header the token travels in.
PRESS_HEADER = "X-Card-Press"
#: How long a minted token verifies.
LIFETIME_SECS = 60.0
#: Unspent tokens held at most; minting past it drops the oldest.
NONCES_MAX = 256

#: The clock tokens expire by (tests install their own on this binding).
clock: Callable[[], float] = time.time


@dataclass(frozen=True)
class PressGrant:
    """What one token allowed: the request it was minted for, and whose press it is."""

    card_id: str
    revision: int
    op: str
    step: int
    method: str
    path: str
    #: The owner's press, as its SEL caller names it (``slack:<user id>``).
    presser: str


@dataclass(frozen=True)
class _Minted:
    grant: PressGrant
    body_sha256: str
    expiry: float


#: ``nonce -> the request it was minted for`` of every token not yet spent.
_unspent: dict[str, _Minted] = {}


def reset() -> None:
    """Forget every unspent token (tests)."""
    _unspent.clear()


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _drop_expired(now: float) -> None:
    for nonce in [n for n, minted in _unspent.items() if minted.expiry <= now]:
        _unspent.pop(nonce, None)


def mint(
    card_id: str,
    revision: int,
    op: str,
    step: int,
    method: str,
    path: str,
    body: bytes,
    *,
    presser: str,
) -> str:
    """A token for the one request these fields describe, for the owner's *presser*."""
    now = clock()
    _drop_expired(now)
    while len(_unspent) >= NONCES_MAX:
        _unspent.pop(next(iter(_unspent)), None)
    nonce = secrets.token_urlsafe(32)
    grant = PressGrant(card_id, revision, op, step, method.upper(), path, presser)
    _unspent[nonce] = _Minted(grant, _digest(body), now + LIFETIME_SECS)
    return nonce


def check(
    token: str,
    *,
    card_id: str,
    revision: int,
    op: str,
    step: int,
    method: str,
    path: str,
    body: bytes,
) -> PressGrant | None:
    """The grant *token* gives the request these fields describe, or ``None``.

    Spends the token whatever the answer, so a token is read once.
    """
    minted = _unspent.pop(token, None) if isinstance(token, str) and token else None
    if minted is None or minted.expiry <= clock():
        return None
    grant = minted.grant
    asked = PressGrant(card_id, revision, op, step, method.upper(), path, grant.presser)
    if asked != grant or not hmac.compare_digest(minted.body_sha256, _digest(body)):
        return None
    return grant
