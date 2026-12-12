"""Run a test's shared users at the ``owner`` trust level (``slack.shared_access.trust``).

The tests that cover what a shared user may do under the owner's approval settings
(opening a code channel, a Conductor thread, a dashboard-linked thread) predate the
trust level and build their config by hand, so they name the level here instead.
"""

from __future__ import annotations

from typing import Any


def run_shared_users_at_owner_trust(monkeypatch: Any) -> None:
    """Make every shared user's trust level ``owner``."""
    from kiro_crew.slack import handler, transport_dispatch
    from kiro_crew.slack.handler_runtime import access

    def _owner(user_id: str) -> str | None:
        # ``owner`` for anyone but the owner: it changes nothing for a sender who is
        # not shared, and these tests stub the shared-user predicates in many ways.
        return None if not user_id or handler.is_owner(user_id) else "owner"

    monkeypatch.setattr(access, "shared_trust_of", _owner)
    monkeypatch.setattr(transport_dispatch, "shared_trust_of", _owner)
