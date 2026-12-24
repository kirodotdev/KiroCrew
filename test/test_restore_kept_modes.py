"""A chat the boot restore lists is already in its kept approval mode.

Each case stops the real restore at its last chat, so the chats before it are listed and
usable while the boot still runs, and looks at them, or uses them, right there.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runner_coverage_helpers import (
    _answer_card,
    _complete,
    _drive,
    _permission,
    _runner_state,
    _set_stream,
)
from chat_test_helpers import _make_state
from open_slots_persistence_helpers import _seed_session

from kiro_crew import kept_grants
from kiro_crew.dashboard import chat_persistence, chat_trust_restart, chat_yolo, mode_scope
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import token_secret
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_api import resume
from kiro_crew.dashboard.chat_handlers import ResumeRefusal
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.testing.wait import async_wait_until

EARLY, LATE = "chat-1-early", "chat-2-late"
CFG = SimpleNamespace(
    dashboard=SimpleNamespace(
        restore_window_minutes=30,
        restore_sessions=True,
        idle_slot_sweep_days=0,
        surface_channel_sessions=False,
    )
)


@pytest.fixture
def boot(tmp_path, monkeypatch):
    """``boot({chat: kept mode})``: a boot held before it reads its last chat."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(srv.cautious_boot, "pause_before", AsyncMock(return_value=None))
    monkeypatch.setattr(kept_grants, "boot_verdict", lambda: kept_grants.VERDICT_KEPT)
    seed = _make_state(tmp_path / "sessions")
    for key in (EARLY, LATE):
        _seed_session(seed, key)
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": [EARLY, LATE], "focus": EARLY, "ts": 0.0}), encoding="utf-8"
    )
    go = threading.Event()
    real = chat_persistence._prefetch_open_slot_inputs

    def _read(log, history_key, **kwargs):
        if history_key == _history_key_for(LATE):
            assert go.wait(60)
        return real(log, history_key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _read)

    @contextlib.asynccontextmanager
    async def _boot(kept: dict[str, str], *, sessions: dict[str, str] | None = None):
        chats = [
            {
                "key": key,
                "mode": mode,
                "session": (sessions or {}).get(key, _history_key_for(key)),
                "keep": True,
                "owner_set": mode == "trust",
                "own_pick": True,
            }
            for key, mode in kept.items()
        ]
        kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", {"chats": chats})
        state, client = _runner_state(tmp_path)
        state.conversation_log = seed.conversation_log
        state.sessions.get_provider = MagicMock(return_value=None)
        state.begin_slot_list_rebuild()
        chat_trust_restart.expect_record(state)
        restore = asyncio.create_task(srv._restore_dashboard_sessions(state, CFG))
        try:
            await async_wait_until(lambda: EARLY in state._slots or restore.done())
            assert LATE not in state._slots and not restore.done()

            async def _finish() -> None:
                go.set()
                await restore

            yield SimpleNamespace(state=state, client=client, finish=_finish)
        finally:
            go.set()
            await asyncio.gather(restore, return_exceptions=True)
            kept_grants._reset_for_tests()
            chat_trust_restart._reset_for_tests()

    return _boot


def _mode(state, key: str) -> str:
    slot = state._slots[key]
    if mode_scope._session_of(slot) in approve_for_me_keys(state):
        return "approve_for_me"
    return chat_trust_restart._held_mode(slot) or "normal"


async def _cards_of_a_tool_call(run, key: str) -> int:
    """Run one turn whose tool needs approval; answer how many cards it drew."""
    slot = run.state._slots[key]
    _set_stream(run.client, [_permission(), _complete()])
    run.state.push_slots_update = MagicMock(side_effect=lambda: _answer_card(slot, "approved"))
    await _drive(run.state, slot)
    run.client.approve_tool.assert_awaited_once_with("req-cov-1")
    return sum(1 for row in slot.messages if row.get("role") == "permission")


@pytest.mark.asyncio
@pytest.mark.parametrize("kept, cards", [("trust", 0), ("normal", 1), (None, 1), ("unknown", 1)])
async def test_a_chat_opened_in_the_middle_of_the_restore_runs_in_its_kept_mode(
    boot, kept, cards
) -> None:
    async with boot({EARLY: kept} if kept else {}) as run:
        assert await _cards_of_a_tool_call(run, EARLY) == cards


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "trust_reads", "approve_for_me"])
async def test_a_listed_chat_is_in_its_kept_mode(boot, mode) -> None:
    async with boot({EARLY: mode, LATE: mode}) as run:
        assert _mode(run.state, EARLY) == mode
        await run.finish()
        assert _mode(run.state, EARLY) == _mode(run.state, LATE) == mode


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", [False, True])
@pytest.mark.parametrize("how", ["delivery", "reopen"])
async def test_a_chat_built_by_something_else_meanwhile_comes_in_its_kept_mode(
    boot, press, monkeypatch, how, pressed
) -> None:
    async with boot({LATE: "trust"}) as run:
        if pressed:
            await press(run.state, "trust_reads")
        if how == "delivery":
            await chat_persistence.rehydrate_slot_from_history_async(run.state, LATE)
        else:
            await resume.resume_slot_from_history(
                run.state, name=LATE, history_key=_history_key_for(LATE)
            )
        # Never in the mode the press replaced; the press reaches it with the restore.
        assert _mode(run.state, LATE) == ("normal" if pressed else "trust")
        await run.finish()
        assert _mode(run.state, LATE) == ("trust_reads" if pressed else "trust")


@pytest.mark.asyncio
async def test_a_reopened_channel_chat_keeps_its_mode_under_its_channel_link(boot) -> None:
    """The record names the channel session, which the reopen links after it builds the chat."""
    linked = "slack:1700000000.000100"
    async with boot({LATE: "trust"}, sessions={LATE: linked}) as run:
        await asyncio.to_thread(
            run.state.conversation_log.update_metadata,
            _history_key_for(LATE),
            {"linked_session_key": linked},
        )
        outcome = await resume.resume_slot_from_history(
            run.state, name=LATE, history_key=_history_key_for(LATE)
        )
        assert outcome.slot is not None and outcome.slot.linked_session_key == linked
        assert _mode(run.state, LATE) == "trust"


@pytest.mark.asyncio
async def test_a_refused_reopen_leaves_the_kept_mode_for_the_restore(boot) -> None:
    async def _refuse(_slot):
        return ResumeRefusal("no", "resume_conflict", 409)

    async with boot({LATE: "trust"}) as run:
        outcome = await resume.resume_slot_from_history(
            run.state, name=LATE, history_key=_history_key_for(LATE), containment=_refuse
        )
        assert outcome.refusal is not None and LATE not in run.state._slots
        await run.finish()
        assert _mode(run.state, LATE) == "trust"


@pytest.mark.asyncio
async def test_a_reopen_still_in_flight_when_the_restore_ends_keeps_its_mode(
    boot, monkeypatch
) -> None:
    ending, entered, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real = chat_trust_restart._restore

    async def _restore(state, held):
        ending.set()
        return await real(state, held)

    async def _hold(_slot):
        entered.set()
        await release.wait()

    monkeypatch.setattr(chat_trust_restart, "_restore", _restore)
    async with boot({LATE: "trust"}) as run:
        reopen = asyncio.create_task(
            resume.resume_slot_from_history(
                run.state, name=LATE, history_key=_history_key_for(LATE), containment=_hold
            )
        )
        await entered.wait()
        finishing = asyncio.create_task(run.finish())
        await ending.wait()
        release.set()
        assert (await reopen).refusal is None
        await finishing
        assert _mode(run.state, LATE) == "trust"


@pytest.mark.asyncio
async def test_a_newer_pick_in_a_late_chat_wins_over_the_press(boot, press) -> None:
    async with boot({LATE: "trust"}) as run:
        await press(run.state, "trust")
        slot = await chat_persistence.rehydrate_slot_from_history_async(run.state, LATE)
        chat_trust_restart.note_mode_pick(run.state, slot)
        await run.finish()
        assert _mode(run.state, LATE) == "normal"


@pytest.mark.asyncio
async def test_a_press_after_a_mode_for_every_chat_still_reaches_a_late_chat(boot, press) -> None:
    async with boot({LATE: "trust"}) as run:
        chat_trust_restart.note_mode_pick(run.state, None)
        await press(run.state, "trust_reads")
        await run.finish()
        assert _mode(run.state, LATE) == "trust_reads"


@pytest.mark.asyncio
async def test_a_record_somebody_changed_gives_no_mode(boot, tmp_path) -> None:
    kept = {EARLY: "trust_reads", LATE: "trust"}
    real = kept_grants.write_record

    def _changed(name, kind, body):
        real(name, kind, body)
        path = tmp_path / kept_grants.KEPT_GRANTS_LEAF / name
        path.write_text(path.read_text().replace("trust_reads", "trust"))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(kept_grants, "write_record", _changed)
        async with boot(kept) as run:
            assert _mode(run.state, EARLY) == "normal"
            await run.finish()
            assert _mode(run.state, LATE) == "normal"


@pytest.fixture
def press(monkeypatch):
    """An All chats press, with the settings file left alone."""
    monkeypatch.setattr(mode_scope, "_write_default", AsyncMock(return_value=True))
    monkeypatch.setattr("kiro_crew.dashboard.yolo_migration.cancel", lambda: True)
    monkeypatch.setattr(mode_scope, "approve_for_me_eligible", AsyncMock(return_value=True))

    async def _press(state, mode: str) -> None:
        answer = await mode_scope._press_all_chats(state, mode, None, None)
        assert answer.status == 200, answer.text

    return _press


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", ["trust", "trust_reads", "approve_for_me", "normal", None])
@pytest.mark.parametrize("mode", mode_scope.ALL_CHATS_MODES)
async def test_a_press_for_all_chats_holds_for_the_chat_that_comes_back_later(
    boot, press, mode, kept
) -> None:
    async with boot({LATE: kept} if kept else {}) as run:
        await press(run.state, mode)
        assert _mode(run.state, EARLY) == mode
        await run.finish()
        assert _mode(run.state, LATE) == mode


@pytest.mark.asyncio
async def test_a_late_chat_is_never_in_its_old_mode_after_the_press(
    boot, press, monkeypatch
) -> None:
    seen: list[str] = []
    real = mode_scope.reach_late_chats

    async def _reach(state) -> None:
        if LATE in state._slots:
            seen.append(_mode(state, LATE))
        await real(state)

    monkeypatch.setattr(mode_scope, "reach_late_chats", _reach)
    async with boot({LATE: "trust"}) as run:
        await press(run.state, "trust_reads")
        await run.finish()
        assert seen[0] == "normal"
        assert _mode(run.state, LATE) == "trust_reads"


@pytest.mark.asyncio
async def test_a_press_ends_the_own_yolo_of_a_chat_that_is_not_back(
    boot, press, monkeypatch
) -> None:
    ended: list[str] = []
    grants = [chat_yolo.ChatGrant(_history_key_for(k), k, 0.0, 0.0) for k in (EARLY, LATE)]
    monkeypatch.setattr(chat_yolo, "grants", lambda: grants)
    monkeypatch.setattr(chat_yolo, "end", lambda session, **_k: ended.append(session))
    async with boot({}) as run:
        await press(run.state, "normal")
        assert sorted(ended) == [_history_key_for(EARLY), _history_key_for(LATE)]


@pytest.mark.asyncio
@pytest.mark.parametrize("late", ["plain", "crewmate", "slack_thread"])
async def test_a_press_ends_only_the_yolo_it_would_end_in_an_open_chat(
    boot, press, monkeypatch, late
) -> None:
    session = _history_key_for(LATE)
    grants = [
        chat_yolo.ChatGrant(session, LATE, 0.0, 0.0),
        chat_yolo.ChatGrant(chat_yolo.slack_channel_key("C1"), "slack:C1", 0.0, 0.0),
        chat_yolo.ChatGrant(_history_key_for("chat-9-closed"), "chat-9-closed", 0.0, 0.0),
    ]
    ended: list[str] = []
    monkeypatch.setattr(chat_yolo, "grants", lambda: grants)
    monkeypatch.setattr(chat_yolo, "end", lambda key, **_k: ended.append(key))
    crewmate = SimpleNamespace(name="crewmate")
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key: crewmate if late == "crewmate" and key == session else None,
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.crewmate_approval.crewmate_name_for",
        lambda _config, execution: "mate" if execution is crewmate else "",
    )
    async with boot({}) as run:
        link = ("1.2", "C1") if late == "slack_thread" else (None, None)
        run.state.sessions.get_slack_link = lambda key: link if key == session else (None, None)
        await press(run.state, "normal")
        # As in an open chat: All chats leaves a crewmate's and a Slack thread's grant,
        # and never ends a Slack channel's or a closed chat's.
        assert [key for key in ended if key != _history_key_for(EARLY)] == (
            [session] if late == "plain" else []
        )


@pytest.mark.asyncio
async def test_a_press_keeps_a_newer_yolo_picked_while_it_reads_the_chats(
    boot, press, monkeypatch
) -> None:
    session = _history_key_for(LATE)
    held = {session: 1}

    def _end(key, *, after_pick=None, **_k) -> bool:
        # As ``chat_yolo.end`` reads it under its lock: a newer pick's grant stays.
        if key in held and (after_pick is None or held[key] <= after_pick):
            del held[key]
        return True

    def _picked_meanwhile(chats):
        held[session] = 2  # the owner picks YOLO in the chat while the press reads
        return {}

    monkeypatch.setattr(chat_yolo, "end", _end)
    monkeypatch.setattr(chat_trust_restart, "profile_modes_of", _picked_meanwhile)
    monkeypatch.setattr(
        chat_yolo, "grants", lambda: [chat_yolo.ChatGrant(session, LATE, 0, 0, pick=1)]
    )
    async with boot({}) as run:
        await press(run.state, "normal")
        assert held == {session: 2}


@pytest.mark.asyncio
async def test_a_press_the_disk_refuses_leaves_a_late_chat_its_kept_mode(
    boot, press, monkeypatch
) -> None:
    async with boot({LATE: "trust_reads"}) as run:
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock(side_effect=OSError("full")))
        answer = await mode_scope._press_all_chats(run.state, "normal", None, None)
        assert answer.status == 500
        await run.finish()
        assert _mode(run.state, LATE) == "trust_reads"


@pytest.mark.asyncio
async def test_a_chat_back_during_the_press_asks_when_its_new_mode_cannot_be_saved(
    boot, press, monkeypatch
) -> None:
    async with boot({LATE: "trust"}) as run:

        async def _back_meanwhile(*_a, **_k) -> bool:
            await chat_persistence.rehydrate_slot_from_history_async(run.state, LATE)
            assert _mode(run.state, LATE) == "trust"
            monkeypatch.setattr(chat_trust_restart, "propose", lambda *_a, **_k: None)
            return True

        monkeypatch.setattr(mode_scope, "_write_default", _back_meanwhile)
        await press(run.state, "trust_reads")
        assert _mode(run.state, LATE) == "normal"
        await run.finish()
        assert _mode(run.state, LATE) == "normal"


@pytest.mark.asyncio
async def test_a_pick_in_one_late_chat_does_not_keep_the_press_from_another(
    boot, press, monkeypatch
) -> None:
    async with boot({}) as run:
        await press(run.state, "trust_reads")
        await chat_persistence.rehydrate_slot_from_history_async(run.state, LATE)
        other = run.state.get_or_create_slot("chat-3-other")
        chat_trust_restart.give_back(run.state, other)
        real = chat_trust_restart.propose

        def _picked_meanwhile(state, slots, *args, **kwargs):
            if other in slots:
                mode_scope.begin_pick(state, other, own=True)
            return real(state, slots, *args, **kwargs)

        monkeypatch.setattr(chat_trust_restart, "propose", _picked_meanwhile)
        await mode_scope.reach_late_chats(run.state)
        assert _mode(run.state, LATE) == "trust_reads"
        assert _mode(run.state, "chat-3-other") == "normal"


@pytest.mark.asyncio
async def test_a_chat_all_chats_leaves_alone_keeps_its_own_mode(boot, press, monkeypatch) -> None:
    """A crewmate's chat: its Profile decides, so a press reaches it neither now nor late."""
    crewmates = {EARLY: "normal", LATE: "normal"}
    monkeypatch.setattr(
        chat_trust_restart,
        "_profile_modes",
        lambda slots: {s.key: crewmates[s.key] for s in slots if s.key in crewmates},
    )
    async with boot({EARLY: "trust", LATE: "trust"}) as run:
        await press(run.state, "normal")
        await run.finish()
        assert _mode(run.state, EARLY) == _mode(run.state, LATE) == "trust"


@pytest.mark.asyncio
@pytest.mark.parametrize(("pressed", "refused"), [(False, False), (True, False), (True, True)])
async def test_an_off_press_before_the_boot_reads_the_record_keeps_approve_for_me_off(
    tmp_path, monkeypatch, pressed, refused
) -> None:
    """A chat reopened before the boot read its kept modes is already off: the press
    answers ok, and the restore must not turn Approve for me back on after it."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import slot_effort

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(kept_grants, "boot_verdict", lambda: kept_grants.VERDICT_KEPT)
    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(
        slot_effort,
        "_configured_backend_for_slot",
        AsyncMock(return_value=next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))),
    )
    session = _history_key_for(EARLY)
    chat = {"key": EARLY, "mode": "approve_for_me", "session": session, "keep": True}
    kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", {"chats": [chat]})
    state = _make_state(tmp_path / "sessions")
    state.sessions.get_provider = MagicMock(return_value=None)
    chat_trust_restart.expect_record(state)
    state.get_or_create_slot(EARLY)
    app = web.Application()
    app["state"] = state
    app.router.add_post(
        "/api/chat/slots/{slot}/approve-for-me", slot_effort.api_chat_slot_approve_for_me
    )
    try:
        async with TestClient(TestServer(app)) as client:
            off = None
            if pressed:
                url = f"/api/chat/slots/{EARLY}/approve-for-me"
                off = asyncio.ensure_future(client.post(url, json={"enabled": False}))
                # Answered now, or held until the boot has read the record it overrides.
                await async_wait_until(
                    lambda: off.done() or chat_trust_restart._PICKS_ATTR in vars(state)
                )
            if refused:
                _refuse_record_delete(monkeypatch)
            held = await asyncio.to_thread(chat_trust_restart.arm, state)
            if off is not None:
                assert (await off).status == (503 if refused else 200)
            await chat_trust_restart.restore_or_report(state, held)
        assert (session in approve_for_me_keys(state)) is not pressed
        bodies = [n.get("body") for n in state._notification_log]
        assert (mode_scope.OLD_MODE_MAY_RETURN in bodies) is refused
    finally:
        kept_grants._reset_for_tests()
        chat_trust_restart._reset_for_tests()


def _refuse_record_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    """The disk refuses every delete of the chats record, as a read-only folder does."""
    real = Path.unlink

    def _unlink(path: Path, *args, **kwargs) -> None:
        if path.name == kept_grants.CHATS_RECORD:
            raise PermissionError("read-only record folder")
        real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _unlink)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pick", ["approve_for_me_off", "approve_for_me_on_to_off", "mode_route", "apply", "all_chats"]
)
async def test_a_pick_the_disk_refuses_with_no_record_read_says_so(
    tmp_path, monkeypatch, pick
) -> None:
    """A boot that never reads the record leaves no writer: the press itself must report."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard import state as state_module
    from kiro_crew.dashboard.chat_api import slot_approval, slot_effort

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(
        state_module, "_SLOT_LIST_PARTIAL_DEADLINE_S", 0.01
    )  # flake-ok: must expire
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(kept_grants, "boot_verdict", lambda: kept_grants.VERDICT_KEPT)
    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    chat = {
        "key": EARLY,
        "mode": "approve_for_me",
        "session": _history_key_for(EARLY),
        "keep": True,
    }
    kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", {"chats": [chat]})
    _refuse_record_delete(monkeypatch)
    state = _make_state(tmp_path / "sessions")
    state.sessions.get_provider = MagicMock(return_value=None)
    chat_trust_restart.expect_record(state)
    slot = state.get_or_create_slot(EARLY)
    app = web.Application()
    app["state"] = state
    app.router.add_post(
        "/api/chat/slots/{slot}/approve-for-me", slot_effort.api_chat_slot_approve_for_me
    )
    app.router.add_post("/api/chat/mode", slot_approval.api_chat_mode)
    if pick == "approve_for_me_on_to_off":
        approve_for_me_keys(state).add(_history_key_for(EARLY))
    try:
        if pick == "all_chats":
            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock(return_value=True))
            monkeypatch.setattr("kiro_crew.dashboard.yolo_migration.cancel", lambda: True)
            pressed = await mode_scope._press_all_chats(state, "normal", None, None)
            assert json.loads(pressed.text)["saved"] is False
        elif pick == "apply":
            answer = await slot_approval.apply_approval_mode(
                state,
                mode="normal",
                slot=slot,
                slot_key=slot.key,
                request_app="",
                cron_creator="",
                audit_caller=lambda label: label,
            )
            assert answer.status == 200
        else:
            url = f"/api/chat/slots/{EARLY}/approve-for-me"
            body: dict = {"enabled": False}
            if pick == "mode_route":
                url, body = "/api/chat/mode", {"mode": "normal", "slot": slot.key}
            async with TestClient(TestServer(app)) as client:
                answer = await client.post(url, json=body)
                assert answer.status == 503, await answer.text()
        assert mode_scope.OLD_MODE_MAY_RETURN in [n.get("body") for n in state._notification_log]
    finally:
        kept_grants._reset_for_tests()
        chat_trust_restart._reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("dead", [False, True])
async def test_an_all_chats_press_says_whether_the_old_modes_left_the_disk(
    boot, press, monkeypatch, dead
) -> None:
    async with boot({LATE: "trust"}) as run:
        if dead:
            monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
            monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        answer = await mode_scope._press_all_chats(run.state, "normal", None, None)
        assert json.loads(answer.text)["saved"] is not dead


@pytest.mark.asyncio
async def test_a_delete_the_boot_later_made_good_fails_no_later_pick(tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard import state as state_module

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(
        state_module, "_SLOT_LIST_PARTIAL_DEADLINE_S", 0.01
    )  # flake-ok: must expire
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(kept_grants, "boot_verdict", lambda: kept_grants.VERDICT_KEPT)
    chat = {"key": EARLY, "mode": "trust", "session": _history_key_for(EARLY), "keep": True}
    kept_grants.write_record(kept_grants.CHATS_RECORD, "chats", {"chats": [chat]})
    state = _make_state(tmp_path / "sessions")
    chat_trust_restart.expect_record(state)
    try:
        with monkeypatch.context() as dead:
            dead.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
            chat_trust_restart.note_mode_pick(state, None, session=_history_key_for(EARLY))
            assert not await mode_scope.record_or_notify(state)
        await asyncio.to_thread(chat_trust_restart.arm, state)
        assert await mode_scope.record_or_notify(state)
    finally:
        kept_grants._reset_for_tests()
        chat_trust_restart._reset_for_tests()


@pytest.mark.asyncio
async def test_a_crash_after_a_press_brings_no_old_mode_back(boot, press, tmp_path) -> None:
    async with boot({LATE: "trust"}) as run:
        await press(run.state, "normal")
        body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") or {"chats": []}
        assert "trust" not in [chat["mode"] for chat in body["chats"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("left", [True, False])
@pytest.mark.parametrize("pick", ["mode_route", "approve_for_me_on", "all_chats", "all_chats_off"])
async def test_a_yolo_end_the_disk_refuses_is_answered_by_what_is_left(
    tmp_path, monkeypatch, pick, left
) -> None:
    """Not saved only while the old YOLO record is still on disk to bring a grant back."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import slot_approval, slot_effort

    real = kept_grants.commit_then_publish

    def _refuse_yolo(name, *args, **kwargs):
        return False if name == kept_grants.CHAT_YOLO_RECORD else real(name, *args, **kwargs)

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(kept_grants, "commit_then_publish", _refuse_yolo)
    monkeypatch.setattr(chat_yolo, "_remove_record_durably", lambda: not left)
    state = _make_state(tmp_path / "sessions")
    state.sessions.get_provider = MagicMock(return_value=None)
    state.get_or_create_slot(EARLY)
    try:
        if pick == "all_chats":
            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock(return_value=True))
            monkeypatch.setattr("kiro_crew.dashboard.yolo_migration.cancel", lambda: True)
            pressed = await mode_scope._press_all_chats(state, "normal", None, None)
            assert json.loads(pressed.text)["saved"] is not left
            return
        if pick == "all_chats_off":
            monkeypatch.setattr(mode_scope, "_write_default", AsyncMock(return_value=True))
            monkeypatch.setattr("kiro_crew.dashboard.yolo_migration.cancel", lambda: True)
            # An earlier end left the record behind.
            monkeypatch.setattr(chat_yolo, "revoked_record_left", lambda: left)
            off = await mode_scope._press_off(state, None)
            assert json.loads(off.text)["saved"] is not left
            return
        app = web.Application()
        app["state"] = state
        app.router.add_post("/api/chat/mode", slot_approval.api_chat_mode)
        app.router.add_post(
            "/api/chat/slots/{slot}/approve-for-me", slot_effort.api_chat_slot_approve_for_me
        )
        url, body = "/api/chat/mode", {"mode": "normal", "slot": EARLY}
        if pick == "approve_for_me_on":
            url, body = f"/api/chat/slots/{EARLY}/approve-for-me", {"enabled": True}
            monkeypatch.setattr(
                slot_effort, "_restart_for_approve_for_me", AsyncMock(return_value=True)
            )
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(url, json=body)
            answer = await resp.json()
            expected = (503, "mode_change_not_saved") if left else (200, None)
            assert (resp.status, answer.get("code")) == expected, answer
    finally:
        kept_grants._reset_for_tests()
        chat_yolo._reset_for_tests()
        chat_trust_restart._reset_for_tests()


@pytest.mark.parametrize("outcome", ["stale", "refused_kept", "refused_removed"])
def test_a_yolo_flush_after_boot_says_whether_the_old_record_stays(monkeypatch, outcome):
    result = kept_grants.STALE if outcome == "stale" else False
    monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *a, **k: result)
    monkeypatch.setattr(kept_grants, "remove_record", lambda name: outcome == "refused_removed")
    try:
        chat_yolo._store.armed = True
        assert chat_yolo._flush() is False
        assert chat_yolo.revoked_record_left() is (outcome != "refused_removed")
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *a, **k: True)
        assert chat_yolo._flush() is True
        assert not chat_yolo.revoked_record_left()
    finally:
        chat_yolo._reset_for_tests()
