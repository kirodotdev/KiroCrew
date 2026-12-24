"""Who sent a Shared Crew teammate's turn, and whether that person is still admitted.

A teammate's turn in a session holds the owner's turn rights
(``deny_override.turn_is_owners``). The rights belong to an admitted person, so the
turn carries who sent it (:data:`Senders`: one key per person whose words it runs,
more than one after a merged queue drain or a teammate's steer) and every tool
call asks :func:`still_admitted` again. A turn that carries the teammate mark and
no sender gets no rights.

The question is answered from memory only, since it runs on every tool call:

* an SSM invite guest, by the invite store's in-memory copy
  (``ssm_invites.is_live``): a revoke deletes the invite there at once;
* a Tailscale person, by the live overlay's revoked logins
  (``tailnet_live_allowlist.revoked``): a revoke in Crew adds every login they
  came in under.

Neither path keeps a record of a person removed outside Crew (in the Tailscale
admin console, or a team Crew grant withdrawn at the Kiro relay), so such a
person stays admitted here until their turn ends, and a workflow run or sub-agent
their turn started keeps the chat's mode for its life. A relay teammate has no
in-memory record at all and is answered admitted, as the relay re-checks their
grant on every request it delivers.

shortcut: no record of a removal outside Crew, so work that outlives the turn keeps its
rights; upgrade when a provider can answer withdrawal from memory.
"""

from __future__ import annotations

import logging
from typing import Any

__all__ = ["NO_SENDER", "Senders", "merge", "sender_of", "still_admitted"]

logger = logging.getLogger(__name__)

#: The people whose words a teammate's turn runs, each ``<provider>:<subject>``.
Senders = tuple[str, ...]
NO_SENDER: Senders = ()


def sender_of(request: Any) -> Senders:
    """The teammate who sent *request*, or :data:`NO_SENDER` when it is no teammate's.

    Only a request ``teammate_access.teammate_passes_owner_gate`` admits. Never raises.
    """
    try:
        from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY
        from kiro_crew.shared_crew.teammate_access import teammate_passes_owner_gate

        if not teammate_passes_owner_gate(request):
            return NO_SENDER
        principal = getattr(request.get(ACTOR_REQUEST_KEY), "principal", None)
        provider = str(getattr(principal, "provider", "") or "")
        subject = str(getattr(principal, "subject", "") or "").strip()
        if not provider or not subject:
            return NO_SENDER
        return (f"{provider}:{subject}",)
    except Exception:  # noqa: BLE001 -- unreadable is no teammate's
        logger.warning("could not read who sent a teammate's request", exc_info=True)
        return NO_SENDER


def merge(*parts: object) -> Senders:
    """Every sender in *parts*, once each; anything not :data:`Senders` adds none."""
    keys: set[str] = set()
    for part in parts:
        if isinstance(part, tuple):
            keys.update(k for k in part if isinstance(k, str) and k)
    return tuple(sorted(keys))


def _admitted(key: str) -> bool:
    from kiro_crew.shared_crew.identity import PROVIDER_KIRO, PROVIDER_SSM, PROVIDER_TAILSCALE

    provider, _, subject = key.partition(":")
    if not subject:
        return False
    if provider == PROVIDER_SSM:
        from kiro_crew.shared_crew import ssm_invites

        return ssm_invites.is_live(subject)
    if provider == PROVIDER_TAILSCALE:
        from kiro_crew.dashboard import tailnet_live_allowlist

        return not tailnet_live_allowlist.revoked(subject)
    # shortcut: no in-memory record of a relay grant, so a relay teammate stays
    # admitted until the relay refuses them; upgrade when the relay client keeps one.
    return provider == PROVIDER_KIRO


def still_admitted(senders: object) -> bool:
    """Whether every person in *senders* is still admitted. False for none, or on error."""
    if not isinstance(senders, tuple) or not senders:
        return False
    try:
        return all(isinstance(k, str) and _admitted(k) for k in senders)
    except Exception:  # noqa: BLE001 -- an unanswerable check gives no rights
        logger.warning("could not check whether a teammate is still admitted", exc_info=True)
        return False
