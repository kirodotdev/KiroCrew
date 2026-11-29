"""People, transcript rows and the Crew mode for the Shared Crew speaker tests."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.shared_crew import access, people
from kiro_crew.shared_crew.contracts import (
    MESSAGE_AUTHOR_META_KEY,
    Principal,
    Provenance,
)
from kiro_crew.shared_crew.identity import local_operator_principal, tailnet_principal

MOLLY = tailnet_principal(
    "molly@example.com", "m", Provenance.TAILSCALE_SERVE, display_name="Molly"
)
BOB = tailnet_principal("bob@example.com", "b", Provenance.TAILSCALE_SERVE, display_name="Bob")
#: The owner under a token subject that is always theirs (``owner.LOCAL_BOOTSTRAP_SUBJECTS``).
OWNER = local_operator_principal("local-app")


def row(
    text: str,
    author: Principal | None = None,
    role: str = "user",
    *,
    typed: bool | None = None,
) -> dict[str, Any]:
    """One stored transcript row, stamped the way the server stamps it.

    *author* is the person the server named on the message. *typed* marks a turn a
    person sent (``meta.human``); it defaults to whether the row has an author, so
    ``row("hi", BOB)`` is Bob's typed turn and ``row("a wake")`` is an automated one.
    """
    out: dict[str, Any] = {"role": role, "content": text, "ts": "2026-01-02T03:04:05"}
    meta: dict[str, Any] = {}
    if author is not None:
        meta[MESSAGE_AUTHOR_META_KEY] = author.to_public_dict()
    if author is not None if typed is None else typed:
        meta[HUMAN_TURN_META_KEY] = True
    if meta:
        out["meta"] = meta
    return out


def use_crew(
    monkeypatch: Any,
    *,
    seen: Iterable[Principal] = (),
) -> None:
    """Set what ``crew_is_shared`` reads; the defaults are a Crew one person uses."""
    monkeypatch.setattr(access, "setup_paths_dict", lambda: {})
    registry = people.ObservedPeople()
    for principal in seen:
        registry.observe(principal)
    monkeypatch.setattr(people, "_REGISTRY", registry)
