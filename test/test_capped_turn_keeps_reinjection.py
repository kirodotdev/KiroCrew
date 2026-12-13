"""A channel turn cut at its token or step cap keeps the re-injected copy it carried.

The backend keeps a turn that stopped on ``max_tokens`` or ``max_turn_requests``: its
steps already ran, and only a cancelled turn is dropped from the transcript. So the
post-compaction context that turn carried is in the conversation, and re-arming the
mark would send the whole block again on the next turn. The dashboard already counts
those stops as landed for re-injection; every other turn loop must agree, while a
turn that did not land (cancelled, stalled, refused, errored, no completion) still
re-arms. The verdict is only the re-injection's: ``stop_reason_landed`` and the
parent-turn ledger note it gates are unchanged.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew.messaging import turn_bracket
from kiro_crew.messaging.turn_bracket import TurnBracket, stop_reason_landed
from kiro_crew.session import SessionManager
from kiro_crew.session_map import COMPACTED_FLAG

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

KEY = "weixin:agentA:direct:userA"
CAPPED = ["max_tokens", "max_turn_requests"]
KEPT = ["end_turn", "", *CAPPED]
NOT_KEPT = [None, "cancelled", "stale_recover", "error: tool stall", "refusal", "error: boom"]
SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
# Every turn loop outside the dashboard that settles the mark itself. The dashboard
# re-arms through ``prompt_assembly._copy_landed``; ``ChannelTurns`` settles through ``TurnBracket``.
DIRECT_LOOPS = [
    "slack/handler_runtime/turn.py",
    "slack/transport_dispatch.py",
    "telegram/dispatch/turn_engine.py",
    "slack/gateway_runtime/cron_turn.py",
    "slack/gateway_runtime/cron_turn_sequence.py",
    "slack/gateway_runtime/heartbeat_turns.py",
]


@pytest.mark.parametrize("reason", KEPT + NOT_KEPT)
def test_the_reinjection_verdict_adds_only_the_capped_stops(reason) -> None:
    assert turn_bracket.reinjection_landed(reason) is (reason in KEPT)
    # The success verdict every other settle reads is unchanged.
    assert stop_reason_landed(reason) is (reason in ("end_turn", ""))


@pytest.mark.parametrize("reason", KEPT + NOT_KEPT[1:])
def test_the_driver_verdict_needs_a_completion(reason) -> None:
    done = SimpleNamespace(completion_observed=True, last_stop_reason=reason)
    cut = SimpleNamespace(completion_observed=False, last_stop_reason=reason)
    assert turn_bracket.driver_reinjection_landed(done) is (reason in KEPT)
    assert turn_bracket.driver_reinjection_landed(cut) is False
    assert (
        turn_bracket.driver_reinjection_landed(object()) is False
    ), "a stand-in without the fields"


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", KEPT + NOT_KEPT)
async def test_a_bracketed_turn_rearms_only_when_its_copy_did_not_land(cfg, reason) -> None:
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    try:
        await mgr.get_or_create(KEY)
        mgr.release(KEY)
        mgr.mark_needs_reinjection(KEY)
        bracket = TurnBracket(mgr, MagicMock(), KEY)
        assert bracket.take_reinjection() is True

        bracket.landed(reason)
        bracket.settle()

        owed = reason not in KEPT
        assert mgr.consume_needs_reinjection(KEY) is owed
        # Fresh record, as a restart leaves it: the persisted copy agrees.
        mgr._sessions[KEY].compaction_mark_taken = False
        assert mgr._session_map.get_flag(KEY, COMPACTED_FLAG) is owed
    finally:
        await mgr.close_all()


@pytest.mark.parametrize("reason", CAPPED)
def test_a_capped_turn_still_does_not_note_the_parent_turn_landed(reason) -> None:
    sessions = MagicMock()
    bracket = TurnBracket(sessions, MagicMock(), KEY)

    assert bracket.landed(reason) is False
    bracket.settle()

    sessions.note_turn_landed.assert_not_called()
    sessions.mark_needs_reinjection.assert_not_called()


def _landed_args(path: Path) -> list[ast.expr]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        kw.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "rearm_reinjection"
        for kw in node.keywords
        if kw.arg == "landed"
    ]


def _assigned_from(path: Path, name: str) -> set[str]:
    """What every assignment to *name* reads: a called function's name, else the source."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    sources = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(getattr(t, "id", None) == name for t in targets):
            continue
        value = node.value
        if isinstance(value, ast.Constant) and value.value is False:
            continue  # the initializer
        func = value.func if isinstance(value, ast.Call) else None
        sources.add(getattr(func, "id", None) or getattr(func, "attr", None) or ast.unparse(value))
    return sources


@pytest.mark.parametrize("rel", DIRECT_LOOPS)
def test_every_direct_loop_rearms_on_the_reinjection_verdict(rel) -> None:
    path = SRC / rel
    args = _landed_args(path)
    assert args, f"{rel} no longer calls rearm_reinjection"
    allowed = {"reinjection_landed", "driver_reinjection_landed"}
    for arg in args:
        assert isinstance(arg, ast.Name), ast.unparse(arg)
        # Every write to it is the re-arm's verdict: none from stop_reason_landed.
        sources = _assigned_from(path, arg.id)
        assert (
            sources and sources <= allowed
        ), f"{rel}: rearm_reinjection(landed={arg.id}) is set from {sorted(sources)}"
