"""A restart card whose press wrote the settings but no restart followed says so.

``learn-cron-dashboard.md``, "The restart card". The press's restart step is answered
200 before the restart runs, so a refusal after that (another restart's claim, the
target, the admission's drain or fence, an app update still applying, an error) reaches
no request. The card then reads "didn't restart" with the reason (``result.restart``)
and each asking chat gets one ``card_result`` turn that says so, naming the card. A
refusal met while the press is still saving the card is told once the card is applied,
and the next boot does the same for an applied restart card that never heard back.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import change_cards_helpers
import pytest
import test_restart_card
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from change_cards_helpers import SLOT, _app
from guide_route_helpers import in_dashboard_turn
from test_chat_trust_restart_notice import home  # noqa: F401
from test_restart_card import (
    NOTE,
    OTHER,
    OTHER_PATH,
    RESTART_PATH,
    _ask,
    _boot,
    _BootState,
    _press,
)

from kiro_crew import restart_pending
from kiro_crew.dashboard import card_continuation, mate_user_actions, pending_restart
from kiro_crew.dashboard.change_cards import STATUS_APPLIED, STATUS_APPLYING, CardStore
from kiro_crew.dashboard.chat_utils_injected_rows import CARD_IDS_META_KEY, CARD_RESULT_KIND
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import updates
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.restart_admission import REASON_DRAIN, REASON_FENCE, RestartAdmission
from kiro_crew.testing.wait import await_until

world = change_cards_helpers.world
restart_world = test_restart_card.restart_world
turns = test_restart_card.turns

OVERLAP = "Restart postponed: a worktree is being removed."
NO_TARGET = "Kiro Crew cannot find the program to restart."
APP_UPDATE = "Restart postponed so an app update is not left half installed."


def _restarting(state: Any) -> bool:
    """Whether the restart task has taken the process-wide claim: the refusals below
    apply only there, after the press's 200."""
    return state._gateway_restart_in_progress is True


def _overlap(state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        restart_pending,
        "refusal",
        lambda: ("worktree_removal", OVERLAP) if _restarting(state) else None,
    )


def _no_target(state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def target(resolver=None, *, probe=False, policy_only=False):
        refused = ("no_target", NO_TARGET) if _restarting(state) else None
        return None, sys.executable, refused

    monkeypatch.setattr(updates, "_resolve_restart_target", target)


def _admission(reason: str):
    def arrange(state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        state._restart_admission = lambda *, force: RestartAdmission(False, reason)

    return arrange


def _app_update(state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def settle(_deadline: float) -> bool:
        return False

    loop = SimpleNamespace(
        settle_for_restart=settle,
        RESTART_REFUSED_DETAIL=APP_UPDATE,
        release_restart_hold=lambda: None,
        reset_for_tests=lambda: None,  # the per-test reset finds it loaded
    )
    monkeypatch.setitem(sys.modules, "kiro_crew.apps.auto_update", loop)


def _error(state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def admit(*, force: bool) -> RestartAdmission:
        raise RuntimeError("the admission gate broke")

    state._restart_admission = admit


BRANCHES = {
    "another-restart-claim": (_overlap, OVERLAP),
    "no-target": (_no_target, NO_TARGET),
    "drain": (_admission(REASON_DRAIN), RestartAdmission(False, REASON_DRAIN).detail()),
    "fence": (_admission(REASON_FENCE), RestartAdmission(False, REASON_FENCE).detail()),
    "app-update": (_app_update, APP_UPDATE),
    "error": (_error, "Restart failed — check logs"),
}


async def _client(w: Any, store: CardStore, arrange, monkeypatch) -> TestClient:
    """The route world, whose ``POST /api/restart`` is the real one up to its refusal."""
    app = _app(w, store)
    state = app["state"]
    state._gateway_restart_in_progress = False
    state._gateway_restart_refusal = None
    state._gateway_restart_task = None
    state._background_tasks = set()
    state.push_update_progress = Mock()
    state._slots[OTHER] = in_dashboard_turn(_ChatSlot(OTHER))

    async def target(resolver=None, *, probe=False, policy_only=False):
        return None, sys.executable, None

    monkeypatch.setattr(updates, "_resolve_restart_target", target)
    monkeypatch.delitem(sys.modules, "kiro_crew.apps.auto_update", raising=False)
    arrange(state, monkeypatch)

    async def restart(request: web.Request) -> web.Response:
        return await updates._start_gateway_restart(request.app["state"], force=True)

    app.router.add_post("/api/restart", restart)
    w.app_state = state
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def _pressed_and_refused(w: Any, store: CardStore, arrange, monkeypatch) -> tuple[dict, list]:
    """Chat 1 asks, chat 2 joins, chat 2 presses; the restart refuses after the 200."""

    async def main():
        c = await _client(w, store, arrange, monkeypatch)
        try:
            await _ask(c)
            card = await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note="Run the tests.")
            statuses = await _press(c, card)
            # The restart task, and the watch the press started on it.
            for _ in range(3):
                pending = [*routes._BACKGROUND, *w.app_state._background_tasks]
                if not pending:
                    break
                await await_until(asyncio.gather(*pending), what="the restart task and its watch")
            return card, statuses
        finally:
            await c.close()

    return asyncio.run(main())


@pytest.mark.parametrize("branch", list(BRANCHES))
def test_a_restart_refused_after_the_press_reads_didnt_restart_and_tells_each_chat(
    restart_world, tmp_path, turns, monkeypatch, branch
):
    arrange, reason = BRANCHES[branch]
    store = CardStore(tmp_path / "c.json")

    card, statuses = _pressed_and_refused(restart_world, store, arrange, monkeypatch)

    assert all(s < 300 for s in statuses), statuses
    assert restart_world.app_state._gateway_restart_refusal == reason
    why = pending_restart._sentence(reason)
    rec = store.get(card["id"])
    assert rec["status"] == STATUS_APPLIED
    assert rec["result"]["restart"] == {"restarted": False, "reason": why}
    assert store.public(rec)["result"]["restart"]["reason"] == why
    text = pending_restart.NOT_RESTARTED_PROMPT.format(reason=why)
    assert sorted(turns) == [
        (key, text, CARD_RESULT_KIND, {CARD_IDS_META_KEY: [card["id"]]}) for key in (SLOT, OTHER)
    ]
    assert pending_restart.pressed(restart_world.app_state) is None, "nothing left to keep"


def test_a_refusal_met_while_the_press_saves_the_card_is_told_once_it_is_applied(
    restart_world, tmp_path, turns
):
    """The restart refused before the press's own save moved the card to applied."""
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _ask(c)
        return await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note="")

    card = test_restart_card._run(restart_world, store, body)
    state = _BootState(store, SLOT, OTHER)
    rec = store.get(card["id"])
    rec["status"] = STATUS_APPLYING

    async def go():
        await pending_restart.not_restarted(state, card["id"], OVERLAP)
        early = (dict(rec.get("result") or {}), list(turns))
        rec["status"] = STATUS_APPLIED
        card_continuation.after_outcome(state, store.public(rec), mate_user_actions.CARD_APPLIED)
        await await_until(asyncio.gather(*list(routes._BACKGROUND)), what="the continuation")
        card_continuation.after_outcome(state, store.public(rec), mate_user_actions.CARD_APPLIED)
        await await_until(asyncio.gather(*list(routes._BACKGROUND)), what="the continuation")
        return early

    early = asyncio.run(go())

    assert early == ({}, []), "nothing is told while the card is still being applied"
    why = pending_restart._sentence(OVERLAP)
    assert rec["result"]["restart"] == {"restarted": False, "reason": why}
    assert sorted(t[0] for t in turns) == sorted([SLOT, OTHER]), "once each, not again"


def test_a_refusal_met_while_the_press_saves_a_card_only_bot_threads_asked_for_is_told(
    restart_world, tmp_path, turns, monkeypatch
):
    """Every asking chat is a Bot's thread: the refusal is settled all the same, so the
    card does not read Restarting for good, and each thread takes one turn for the one
    press, the refusal's, with no ``[User action]`` turn of the press beside it."""
    from kiro_crew.dashboard import mate_thread_wakes

    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _ask(c)
        return await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note="")

    card = test_restart_card._run(restart_world, store, body)
    state = _BootState(store, SLOT, OTHER)
    rec = store.get(card["id"])
    rec["status"] = STATUS_APPLYING
    noted: list[tuple[str, str]] = []
    monkeypatch.setattr(mate_thread_wakes, "is_crewmate_thread", lambda _slot: True)
    monkeypatch.setattr(
        mate_user_actions,
        "note_card",
        lambda _state, c, outcome, *, own_wake=False: noted.append((c["slot_key"], outcome)),
    )

    async def go():
        await pending_restart.not_restarted(state, card["id"], OVERLAP)
        rec["status"] = STATUS_APPLIED
        card_continuation.after_outcome(state, store.public(rec), mate_user_actions.CARD_APPLIED)
        await await_until(asyncio.gather(*list(routes._BACKGROUND)), what="the continuation")

    asyncio.run(go())

    why = pending_restart._sentence(OVERLAP)
    assert rec["result"]["restart"] == {"restarted": False, "reason": why}
    assert noted == [], "the press queues no turn of its own in a Bot thread"
    text = pending_restart.NOT_RESTARTED_PROMPT.format(reason=why)
    assert sorted(t[:2] for t in turns) == sorted([(SLOT, text), (OTHER, text)]), "each Bot hears"


@pytest.mark.usefixtures("home")
def test_an_applied_restart_card_the_next_boot_finds_unanswered_reads_each_setting_back(
    restart_world, tmp_path, turns, monkeypatch
):
    """No record came back from the restart: it was never written, or a stop ended it.
    Kiro Crew did start again, so the card does not read "didn't restart": it says which
    settings read as set (``code`` ``restarted_later``) and how to apply the rest."""
    _store, card = test_restart_card._applied_card(restart_world, tmp_path)
    store = test_restart_card._reload_store(tmp_path)
    test_restart_card._loaded(monkeypatch, {RESTART_PATH: "ultra-brief", OTHER_PATH: "fancy"})

    asyncio.run(pending_restart.continue_after_restart(_boot(store, SLOT, OTHER), frozenset()))

    rec = store.get(card["id"])
    assert rec["result"]["restart"] == {
        "restarted": True,
        "code": pending_restart.LATER_CODE,
        "checks": [{"label": RESTART_PATH, "ok": True}, {"label": OTHER_PATH, "ok": False}],
    }
    texts = dict(t[:2] for t in turns)
    assert sorted(texts) == sorted([SLOT, OTHER])
    assert all(text.startswith(pending_restart.LATER_PROMPT) for text in texts.values())
    assert not any(NOTE in text for text in texts.values()), "a note needs a fresh record"


@pytest.mark.usefixtures("home")
def test_a_card_that_already_reads_restarted_is_left_as_it_is(restart_world, tmp_path, turns):
    _store, card = test_restart_card._applied_card(restart_world, tmp_path)
    store = test_restart_card._reload_store(tmp_path)
    store.add_result_data(card["id"], "restart", {"restarted": True, "checks": []})

    asyncio.run(pending_restart.continue_after_restart(_boot(store, SLOT, OTHER), frozenset()))

    assert store.get(card["id"])["result"]["restart"] == {"restarted": True, "checks": []}
    assert turns == []


@pytest.mark.parametrize(
    ("sentence", "clause"),
    [
        ("Cannot restart: invalid Python executable path", "Invalid Python executable path"),
        (
            "Cannot restart in place: this gateway still runs the worktree a restore left.",
            "This gateway still runs the worktree a restore left.",
        ),
        (OVERLAP, OVERLAP),
    ],
)
@pytest.mark.asyncio
async def test_the_card_says_it_cannot_restart_once(
    sentence: str, clause: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway's refusals open with their own "Cannot restart:", and the card puts
    its own "Can't restart here:" or "didn't restart:" before the reason."""

    async def refusal() -> tuple[str, str]:
        return ("restart_python_invalid", sentence)

    monkeypatch.setattr(pending_restart, "_restart_refusal", refusal)
    read = await pending_restart.snapshot({"changes": []}, state=SimpleNamespace(), app=None)
    assert read["restart"] == {"ok": False, "code": "restart_python_invalid", "sentence": clause}
    assert pending_restart._sentence(sentence) == f"{clause.rstrip('.')}."


@pytest.mark.asyncio
async def test_a_restart_that_did_not_run_lets_go_of_a_held_press(
    restart_world, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The press's own restart backed off for another route's, and that one was refused:
    a later restart (Settings' Restart, say) is no card's and keeps no yeses."""
    from kiro_crew.dashboard import kept_session_yeses

    state = _app(restart_world, CardStore(tmp_path / "c.json"))["state"]
    state._gateway_restart_in_progress = False
    state.push_update_progress = Mock()
    setattr(state, pending_restart._PRESSED_ATTR, ("card-1", {SLOT: ""}))
    _overlap(state, monkeypatch)

    assert await updates._restart_gateway(state, force=True) is False

    assert pending_restart.pressed(state) is None
    assert kept_session_yeses.keeps_yeses(state) is False
