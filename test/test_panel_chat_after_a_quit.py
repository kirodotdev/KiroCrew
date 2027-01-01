"""An Ask Kiro Crew chat in Approve for me goes on in it after the app's Quit.

Each test runs the boot's own restore over the record that the stop left.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_chat_trust_restart_notice import KEY, _boot, _new_process, home  # noqa: F401
from test_modes_while_chats_come_back import _client

from kiro_crew import approval_mode_policy, kept_grants
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.dashboard import (
    approve_for_me,
    chat_default_mode,
    chat_handlers,
    chat_persistence,
    chat_trust_restart,
    deny_override,
    late_press,
    mode_scope,
)
from kiro_crew.dashboard.chat_handlers import apply_approval_mode
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers import core

pytestmark = pytest.mark.asyncio


def _configure(home: Path, text: str = "", **sections: Any) -> None:  # noqa: F811
    stored = {"agent": {"acp_backend": ACP_BACKEND_KAS}, **sections}
    (home / "config.json").write_text(text or json.dumps(stored), encoding="utf-8")
    _invalidate_config_cache()


@pytest.fixture(autouse=True)
def _panel(home: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The owner's ask on a gateway where the panel may hold each mode."""
    _configure(home)
    _floor_monkeypatch.setattr(chat_default_mode, "panel_may_hold", lambda _request, _mode: True)
    _floor_monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: True
    )
    _floor_monkeypatch.setattr(approve_for_me, "offered_on", lambda _slot: True)


async def _panel_chat(home: Path, mode: str = "approve_for_me") -> Any:  # noqa: F811
    """A gateway whose one open chat the panel just made on *mode*."""
    state = await _boot(home)
    slot = state.get_slot(KEY)
    slot._panel_mode = ""  # as the route that makes it does
    if mode != "normal":
        chat_default_mode.seed_panel_chat(state, None, slot, mode, order=late_press.arrive())
    assert _mode(state) == mode
    return state


def _pick(state: Any, mode: str) -> None:
    """A mode picked in the chat, in the step that writes it."""
    slot, keys = state.get_slot(KEY), approve_for_me.approve_for_me_keys(state)
    keys.discard(effective_session_key(slot))
    slot._trust, slot._trust_reads = mode == "trust", mode == "trust_reads"
    if mode == "approve_for_me":
        keys.add(effective_session_key(slot))
        mode_scope.note_panel_pick(state, slot, mode)


def _mode(state: Any) -> str:
    return chat_trust_restart._recorded_mode(state, state.get_slot(KEY)) or "normal"


async def _quit(state: Any, *, stopping: bool = False, starting: bool = False) -> None:
    """The app's Quit, as the gateway hears of it."""
    state.ready = not starting
    event = asyncio.Event()
    if stopping:
        event.set()
    app = web.Application()
    app["state"], app["local_secret"] = state, "s3cret"
    app.router.add_post("/api/shutdown", core.api_shutdown)
    with patch("kiro_crew.shutdown_event", event), patch.object(core, "_sel", MagicMock()):
        async with TestClient(TestServer(app)) as client:
            answer = await client.post(
                "/api/shutdown", json={"user_stop": True}, headers={"X-Local-Secret": "s3cret"}
            )
            assert answer.status == 200


async def _stop(state: Any, via: str = "desktop") -> None:
    """The process goes; *via* names the stop the person chose, ``""`` a restart."""
    if via:
        assert kept_grants.mark_user_stop(via)
    if via == "desktop":
        await _quit(state)
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, state)


def _row(mode: str) -> dict[str, Any]:
    return {"computer_use": {"desktop_agent": {"start_mode": mode}}}


@pytest.mark.parametrize("by", ["the panel", "hand"])
@pytest.mark.parametrize(
    "now",
    [
        {},
        _row("trust_reads"),
        _row("normal"),
        {"dashboard": {"default_approval_mode": "trust_reads"}},
        {"dashboard": {"default_approval_mode": "normal_all_chats"}},
    ],
)
async def test_approve_for_me_goes_on_whatever_new_chats_start_on(
    home: Path, by: str, now: dict[str, Any]  # noqa: F811
) -> None:
    state = await _panel_chat(home, "approve_for_me" if by == "the panel" else "normal")
    if by == "hand":
        _pick(state, "approve_for_me")
        await mode_scope.after_pick(
            state, state.get_slot(KEY), owner_set=True, mode="approve_for_me"
        )
    await _stop(state)
    _configure(home, **now)
    assert _mode(await _boot(home)) == "approve_for_me"


@pytest.mark.parametrize("by", ["the panel", "hand"])
async def test_reads_ends_with_the_quit_and_not_with_an_update(
    home: Path, monkeypatch: pytest.MonkeyPatch, by: str  # noqa: F811
) -> None:
    state = await _panel_chat(home, "trust_reads" if by == "the panel" else "approve_for_me")
    if by == "hand":
        _pick(state, "trust_reads")
        await mode_scope.after_pick(state, state.get_slot(KEY), owner_set=True, mode="trust_reads")
    await _stop(state, "")
    state = await _boot(home)
    assert _mode(state) == "trust_reads"
    await _stop(state)
    said: list[tuple[str, ...]] = []
    monkeypatch.setattr(chat_trust_restart, "_audit", lambda *line: said.append(line))
    state = await _boot(home)
    assert (_mode(state), state.get_slot(KEY)._panel_mode) == ("normal", "")
    assert said == [("mode_change:normal", "disabled", f"{KEY}, cleared_by_user_stop")]


@pytest.mark.parametrize("via", ["desktop", ""])
@pytest.mark.parametrize("why", ["", "policy", "engine", "profile"])
async def test_what_ends_it_after_an_update_ends_it_after_the_quit(
    home: Path, monkeypatch: pytest.MonkeyPatch, why: str, via: str  # noqa: F811
) -> None:
    """Whether it answers a call, which is asked at each one."""
    await _stop(await _panel_chat(home), via)
    if why == "policy":
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _mode: False)
        monkeypatch.setattr(approve_for_me, "session_mode_permitted", lambda _mode: False)
    elif why == "engine":
        monkeypatch.setattr(
            "kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: False
        )
    elif why == "profile":
        monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: True)
    state = await _boot(home)
    session = effective_session_key(state.get_slot(KEY))
    assert approve_for_me.reads_on(state, session) is (not why)


def _hold_off(monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    if why == "engine":
        name = "kiro_crew.agent_sdk.kas_approve_for_me.engine_supported"
        monkeypatch.setattr(name, lambda: False)
    else:
        monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: True)


@pytest.mark.parametrize("why", ["profile", "engine"])
@pytest.mark.parametrize("since", ["the start", "while it ran"])
async def test_what_held_it_off_at_a_quit_or_a_start_ended_it(
    home: Path, monkeypatch: pytest.MonkeyPatch, why: str, since: str  # noqa: F811
) -> None:
    """Gone again, it does not bring the mode back without a new pick."""
    await _stop(await _panel_chat(home))
    with monkeypatch.context() as meanwhile:
        if since == "the start":
            _hold_off(meanwhile, why)
        state = await _boot(home)
        assert _mode(state) == ("normal" if since == "the start" else "approve_for_me")
        _hold_off(meanwhile, why)
        await _stop(state)
    state = await _boot(home)
    assert (_mode(state), state.get_slot(KEY)._panel_mode) == ("normal", "")
    _pick(state, "approve_for_me")
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_a_press_while_a_start_asks_what_holds_it_off_decides(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await _stop(await _panel_chat(home))
    ask = mode_scope.approve_for_me_applies

    async def _and_a_press(state: Any, slot: Any) -> bool:
        chat_trust_restart.narrow_kept(state, "normal", lambda _entry: True)
        return await ask(state, slot)

    monkeypatch.setattr(mode_scope, "approve_for_me_applies", _and_a_press)
    assert _mode(await _boot(home)) == "normal"


@pytest.mark.parametrize("via", ["cli", "ctrl_c", "a Quit whose mark was cut short"])
async def test_any_other_stop_the_person_chose_ends_it(home: Path, via: str) -> None:  # noqa: F811
    cut_short = "Quit" in via
    await _stop(await _panel_chat(home), "desktop" if cut_short else via)
    if cut_short:
        mark = kept_grants.kept_dir() / kept_grants.USER_STOP_FILE
        mark.write_text(mark.read_text(encoding="utf-8")[:20], encoding="utf-8")
    assert _mode(await _boot(home)) == "normal"


async def test_it_goes_on_after_each_quit_and_after_a_restart_between(
    home: Path,  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    for via in ("desktop", "", "desktop", "desktop"):
        await _stop(state, via)
        state = await _boot(home)
        assert _mode(state) == "approve_for_me"


@pytest.mark.parametrize("how", ["normal", "trust", "the same mode, all chats"])
async def test_a_mode_set_by_hand_ends_as_in_any_other_chat(
    home: Path, how: str  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    if how in ("normal", "trust"):
        chat_trust_restart.note_mode_pick(state, state.get_slot(KEY), how)
        _pick(state, how)
    mode_scope.note_own_pick(state, state.get_slot(KEY), "all chats" not in how)
    await _stop(state)
    assert _mode(await _boot(home)) == "normal"


@pytest.mark.parametrize(
    ("chat", "picked", "after"),
    [
        ("panel", ("approve_for_me",), "approve_for_me"),
        ("panel", ("normal", "approve_for_me"), "approve_for_me"),
        ("panel", ("trust_reads", "approve_for_me"), "approve_for_me"),
        ("panel", ("approve_for_me", "normal"), "normal"),
        ("one whose transcript names the panel", ("approve_for_me",), "normal"),
    ],
)
async def test_approve_for_me_picked_in_the_panels_chat_goes_on_as_the_given_one(
    home: Path, chat: str, picked: tuple[str, ...], after: str  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    if chat != "panel":
        state.get_slot(KEY)._origin, state.get_slot(KEY)._panel_mode = "desktop_agent", None
    for mode in picked:
        _pick(state, mode)
        await mode_scope.after_pick(state, state.get_slot(KEY), owner_set=True, mode=mode)
        assert _mode(state) == mode
        # A restart keeps whose chat it is, and what the pick was.
        await _stop(state, "")
        state = await _boot(home)
    await _stop(state)
    assert _mode(await _boot(home)) == after


@pytest.mark.parametrize("stops", [("cli",), ("ctrl_c", "", "desktop")])
async def test_a_pick_in_the_panels_chat_goes_on_also_after_a_stop_that_ended_its_mode(
    home: Path, stops: tuple[str, ...]  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    for via in stops:
        await _stop(state, via)
        state = await _boot(home)
        slot = state.get_slot(KEY)
        assert (_mode(state), slot._mode_own_pick) == ("normal", False)
    _pick(state, "approve_for_me")
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


@pytest.mark.parametrize("why", ["policy", "all chats", "policy, and a crash before it was back"])
async def test_a_panels_chat_that_came_back_without_its_mode_is_still_the_panels(
    home: Path, monkeypatch: pytest.MonkeyPatch, why: str  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    await _stop(state, "")
    if "crash" in why:
        _new_process()
        state = _make_state(home / "sessions")
        chat_trust_restart.arm(state)
        chat_trust_restart.end_in_missing_chats(state, frozenset({"approve_for_me"}))
        assert chat_trust_restart.record_acknowledged(state)
    with monkeypatch.context() as meanwhile:
        if why == "policy":
            meanwhile.setattr(
                "kiro_crew.approval_mode_policy.session_mode_permitted",
                lambda mode: mode != "approve_for_me",
            )
        elif why == "all chats":
            take = chat_trust_restart.arm

            def _and_a_press(state: Any) -> Any:
                held = take(state)
                chat_trust_restart.narrow_kept(state, "normal", lambda _entry: True)
                return held

            meanwhile.setattr(chat_trust_restart, "arm", _and_a_press)
        state = await _boot(home)
        assert _mode(state) == "normal"
    assert state.get_slot(KEY)._panel_mode == ""
    _pick(state, "approve_for_me")
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_a_refused_all_chats_press_leaves_a_chat_that_came_back_meanwhile_its_mode(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await _stop(await _panel_chat(home), "")
    _new_process()
    state = _make_state(home / "sessions")
    held = chat_trust_restart.arm(state)

    async def _refused(*_args: Any, **_kwargs: Any) -> bool:
        state.get_or_create_slot(KEY)
        await chat_trust_restart.restore_chat(state, held, KEY)
        assert _mode(state) == "normal"
        raise OSError("read-only")

    monkeypatch.setattr(mode_scope, "_write_default", _refused)
    answer = await mode_scope._take_press(
        state, "normal", {}, late_press.arrive(), mode_scope._Press()
    )
    assert answer.status == 500
    await chat_trust_restart.restore_or_report(state, held)
    assert _mode(state) == "approve_for_me"


@pytest.mark.parametrize("ends", ["during the start", "after it"])
async def test_a_panels_chat_that_could_not_be_read_at_the_start_is_still_the_panels(
    home: Path, ends: str  # noqa: F811
) -> None:
    """Also when a policy ended its mode before it is opened."""
    await _stop(await _panel_chat(home), "")
    _new_process()
    state = _make_state(home / "sessions")
    held = chat_trust_restart.arm(state)
    state.unrestored_slot_keys = {KEY}
    if ends == "during the start":
        chat_trust_restart.end_in_missing_chats(state, frozenset({"approve_for_me"}))
    await chat_trust_restart.restore_or_report(state, held)
    if ends == "after it":
        chat_trust_restart.end_in_missing_chats(state, frozenset({"approve_for_me"}))
    slot = state.get_or_create_slot(KEY)
    await chat_trust_restart.chat_opened_late(state, KEY)
    assert (_mode(state), slot._panel_mode) == ("normal", "")


@pytest.mark.parametrize("on", ["the given mode", "the same mode, all chats", "normal"])
async def test_approve_for_me_picked_in_the_page_goes_on_also_where_the_chat_is_on_it_already(
    home: Path, monkeypatch: pytest.MonkeyPatch, on: str  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    slot = state.get_slot(KEY)
    if on == "normal":
        approve_for_me.approve_for_me_keys(state).discard(effective_session_key(slot))
    if on != "the given mode":
        mode_scope.note_own_pick(state, slot, False)
    monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
    async with _client(state) as client:
        path = f"/api/chat/slots/{KEY}/approve-for-me"
        answer = await client.post(path, json={"enabled": True})
        assert answer.status == 200, await answer.text()
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_a_pick_of_the_mode_it_is_on_that_could_not_be_saved_changes_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    slot = state.get_slot(KEY)
    mode_scope.note_own_pick(state, slot, False)
    monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
    monkeypatch.setattr(chat_trust_restart, "propose", lambda *_a, **_k: None)
    async with _client(state) as client:
        answer = await client.post(f"/api/chat/slots/{KEY}/approve-for-me", json={"enabled": True})
        assert answer.status == mode_scope.not_saved_response().status
    assert (_mode(state), slot._panel_mode, slot._mode_own_pick) == ("approve_for_me", "", False)


@pytest.mark.parametrize(
    ("meanwhile", "answered"),
    [
        ("their access ended", (403, "")),
        ("it ended for every chat", (409, "pick_superseded")),
        ("a newer pick began", (409, "pick_superseded")),
    ],
)
async def test_a_pick_of_the_mode_it_is_on_that_something_overtook_is_refused(
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
    answered: tuple[int, str],
) -> None:
    """While it is saved. No file is removed on the loop, and the other chats stay on record."""
    state = await _panel_chat(home)
    slot = state.get_slot(KEY)
    mode_scope.note_own_pick(state, slot, False)
    state.get_or_create_slot("another")._trust = True
    chat_trust_restart.start_prompt_writer(state)
    # The crash right after the answer: no write that was only scheduled runs.
    monkeypatch.setattr(chat_trust_restart, "_launch_prompt_write", lambda _target: None)
    monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
    monkeypatch.setattr(chat_handlers, "_shared_crew_teammate", lambda _request: True)
    admitted = [True]
    monkeypatch.setattr(deny_override, "teammate_still_acting", lambda *_a, **_k: admitted[0])
    save, remove = chat_trust_restart.propose, kept_grants.remove_record
    removed_on: list[bool] = []

    def _saved(*args: Any, **kwargs: Any) -> Any:
        release = save(*args, **kwargs)
        if meanwhile == "their access ended":
            admitted[0] = False
        elif meanwhile == "a newer pick began":
            mode_scope.begin_pick(state, slot, own=True)
        else:
            approve_for_me.approve_for_me_keys(state).discard(effective_session_key(slot))
        return release

    def _removed(*args: Any, **kwargs: Any) -> bool:
        removed_on.append(threading.current_thread() is threading.main_thread())
        return remove(*args, **kwargs)

    monkeypatch.setattr(chat_trust_restart, "propose", _saved)
    monkeypatch.setattr(kept_grants, "remove_record", _removed)
    async with _client(state) as client:
        answer = await client.post(f"/api/chat/slots/{KEY}/approve-for-me", json={"enabled": True})
        status, code = answer.status, (await answer.json()).get("code", "")
    assert status == answered[0] and answered[1] in code
    assert slot._panel_mode == "" and not any(removed_on)
    if meanwhile != "a newer pick began":  # which writes the record itself
        body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats")
        assert body is not None and "another" in [chat["key"] for chat in body["chats"]]
        assert not any(chat.get("panel") for chat in body["chats"])


@pytest.mark.parametrize("picked", ["trust_reads", "yolo"])
async def test_a_mode_picked_for_every_chat_ends_it(home: Path, picked: str) -> None:  # noqa: F811
    state = await _panel_chat(home)
    answer = await apply_approval_mode(
        state,
        mode=picked,
        slot=None,
        slot_key=None,
        request_app="",
        cron_creator="",
        audit_caller=str,
        owner_set=True,
    )
    assert answer.status == 200
    await _stop(state)
    assert _mode(await _boot(home)) == "normal"


@pytest.mark.parametrize("then", ["a stop", "one that found nothing to stop", "another Quit"])
async def test_a_stop_after_the_quit_ends_it(home: Path, then: str) -> None:  # noqa: F811
    await _stop(await _panel_chat(home))

    def _stops() -> None:
        raise SystemExit(1 if "nothing" in then else 0)

    if then == "another Quit":  # the app marks it, and the gateway is told of the first alone
        again = {"version": 1, "via": "desktop", "at": 1.0}
        mark = kept_grants.kept_dir() / kept_grants.USER_STOP_FILE
        mark.write_text(json.dumps(again), encoding="utf-8")
    else:
        with pytest.raises(SystemExit):
            kept_grants.run_user_stop(_stops, via="cli")
    assert _mode(await _boot(home)) == "normal"


@pytest.mark.parametrize(("via", "after"), [("desktop", "approve_for_me"), ("cli", "normal")])
async def test_a_start_that_is_cut_short_leaves_the_stop_to_the_next_one(
    home: Path, monkeypatch: pytest.MonkeyPatch, via: str, after: str  # noqa: F811
) -> None:
    await _stop(await _panel_chat(home), via)
    _new_process()
    with monkeypatch.context() as cut, pytest.raises(SystemExit):
        cut.setattr(kept_grants, "read_record", MagicMock(side_effect=SystemExit))
        kept_grants.boot_verdict()
    assert _mode(await _boot(home)) == after
    assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
    assert not list(kept_grants.kept_dir().glob("user-stop*"))


@pytest.mark.parametrize(
    "heard",
    [
        "never",
        "while it started",
        "while its chats came back",
        "while it stopped",
        "after a stop it was asked for",
        "beside a cli stop",
        "without a mark of the app's",
    ],
)
async def test_a_quit_the_gateway_did_not_hear_of_first_ends_it(
    home: Path, heard: str  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    if "without" not in heard:
        assert kept_grants.mark_user_stop("cli" if "cli" in heard else "desktop")
    if heard != "never":
        state._shutdown_accepted = "asked" in heard
        state._chat_trust_restored = "chats" not in heard
        await _quit(state, stopping="stopped" in heard, starting="started" in heard)
    await _stop(state, "")
    assert _mode(await _boot(home)) == "normal"
    assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP


async def test_what_is_saved_between_the_quit_and_the_exit_changes_nothing(
    home: Path,  # noqa: F811
) -> None:
    state = await _panel_chat(home)
    assert kept_grants.mark_user_stop("desktop")
    await _quit(state)
    state.get_or_create_slot("another")._trust = True
    await _stop(state, "")
    state = await _boot(home)
    assert _mode(state) == "approve_for_me"
    assert [entry.key for entry in chat_trust_restart._held_now(state)] == [KEY]


async def test_a_stop_during_the_start_that_could_not_be_put_back_ends_it_at_the_next_one(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await _stop(await _panel_chat(home))
    move, mark = os.replace, kept_grants.USER_STOP_FILE

    def _move(source: Any, target: Any) -> None:
        names = (Path(source).name, Path(target).name)
        if names == (mark, f"{mark}.read"):
            assert kept_grants.mark_user_stop("cli")
        elif names == (f"{mark}.read", mark):
            raise PermissionError(13, "in use")
        move(source, target)

    with monkeypatch.context() as meanwhile:
        meanwhile.setattr(os, "replace", _move)
        state = await _boot(home)
        assert _mode(state) == "approve_for_me"
    await _stop(state, "")
    assert _mode(await _boot(home)) == "normal"
    assert not list(kept_grants.kept_dir().glob("user-stop*"))


async def test_a_cli_stop_during_the_start_after_a_quit_ends_it_at_the_next_one(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await _stop(await _panel_chat(home))
    read = kept_grants.read_record

    def _and_a_cli_stop(name: str, kind: str) -> Any:
        assert kept_grants.mark_user_stop("cli")
        return read(name, kind)

    with monkeypatch.context() as meanwhile:
        meanwhile.setattr(kept_grants, "read_record", _and_a_cli_stop)
        assert _mode(await _boot(home)) == "approve_for_me"
    assert _mode(await _boot(home)) == "normal"


async def test_a_pick_a_newer_one_overtook_decides_nothing(home: Path) -> None:  # noqa: F811
    state = await _panel_chat(home)
    older = mode_scope.Pick(lambda: None, lambda: False, 1)
    await mode_scope.after_pick(
        state, state.get_slot(KEY), owner_set=True, pick=older, mode="normal"
    )
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_a_press_of_somebody_whose_access_ended_leaves_it_as_it_was(
    home: Path,  # noqa: F811
) -> None:
    await _stop(await _panel_chat(home), "")
    _new_process()
    state = _make_state(home / "sessions")
    chat_trust_restart.arm(state)
    late = late_press.begin(state, "approve_for_me", still=lambda: False)
    await late_press.in_force(state, late)
    assert [entry.panel for entry in chat_trust_restart.pending(state)] == [True]


async def test_only_the_mode_goes_on(home: Path) -> None:  # noqa: F811
    entry = chat_trust_restart.HeldMode(
        KEY, "approve_for_me", "one", keep=True, wake_clean=True, panel=True, from_panel=True
    )
    (left,) = chat_trust_restart._going_on((entry,), app_quit=True)
    assert left == replace(entry, wake_clean=False)


async def test_a_pick_that_only_began_is_not_on_record(home: Path) -> None:  # noqa: F811
    state = await _panel_chat(home)
    mode_scope.begin_pick(state, state.get_slot(KEY), own=True)
    (entry,) = chat_trust_restart._held_now(state)
    assert (entry.own_pick, entry.panel) == (True, True)


@pytest.mark.parametrize("comes_back", [False, True])
@pytest.mark.parametrize("saved", [False, True])
async def test_an_all_chats_press_sets_a_chat_that_was_not_back_by_hand_once_it_is_saved(
    home: Path, monkeypatch: pytest.MonkeyPatch, saved: bool, comes_back: bool  # noqa: F811
) -> None:
    """Here the press is of the mode it has. It may come back while the press is being saved."""
    await _stop(await _panel_chat(home), "")
    _new_process()
    state = _make_state(home / "sessions")
    held = chat_trust_restart.arm(state)

    async def _save(*_args: Any, **_kwargs: Any) -> bool:
        if comes_back:
            state.get_or_create_slot(KEY)
            await chat_trust_restart.restore_chat(state, held, KEY)
            assert _mode(state) == "approve_for_me"
        if not saved:
            raise OSError("read-only")
        return True

    monkeypatch.setattr(mode_scope, "_write_default", _save)
    answer = await mode_scope._take_press(
        state, "approve_for_me", {}, late_press.arrive(), mode_scope._Press()
    )
    assert answer.status == (200 if saved else 500)
    entries = chat_trust_restart._held_now(state) or chat_trust_restart.pending(state)
    assert [(entry.mode, entry.panel) for entry in entries] == [("approve_for_me", not saved)]


@pytest.mark.parametrize("pressed", ["approve_for_me", "normal"])
async def test_an_all_chats_press_that_failed_is_off_the_record_when_it_is_answered(
    home: Path, monkeypatch: pytest.MonkeyPatch, pressed: str  # noqa: F811
) -> None:
    """The process is gone right after the answer; for Normal, before the chat is back."""
    state = await _panel_chat(home)
    if pressed == "normal":
        await _stop(state, "")
        _new_process()
        state = _make_state(home / "sessions")
        chat_trust_restart.arm(state)

    async def _refused(*_args: Any, **_kwargs: Any) -> bool:
        raise OSError("read-only")

    with monkeypatch.context() as meanwhile:
        meanwhile.setattr(mode_scope, "_write_default", _refused)
        answer = await mode_scope._take_press(
            state, pressed, {}, late_press.arrive(), mode_scope._Press()
        )
    assert answer.status == 500
    state = await _boot(home)
    assert _mode(state) == "approve_for_me"
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_reads_that_a_refused_all_chats_press_left_is_not_the_mode_it_was_given(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The chat came back while the press was being saved."""
    await _stop(await _panel_chat(home), "")
    _new_process()
    state = _make_state(home / "sessions")
    held = chat_trust_restart.arm(state)

    async def _refused(*_args: Any, **_kwargs: Any) -> bool:
        state.get_or_create_slot(KEY)
        await chat_trust_restart.restore_chat(state, held, KEY)
        raise OSError("read-only")

    monkeypatch.setattr(mode_scope, "_write_default", _refused)
    answer = await mode_scope._take_press(
        state, "trust_reads", {}, late_press.arrive(), mode_scope._Press()
    )
    assert (answer.status, _mode(state)) == (500, "trust_reads")
    assert not any(entry.panel for entry in chat_trust_restart._held_now(state))


async def test_a_crash_right_after_it_was_made_does_not_make_it_a_pick(
    home: Path,  # noqa: F811
) -> None:
    """The record that is saved before the chat exists says already whose mode it is."""
    state = await _boot(home)
    slot = state.get_slot(KEY)
    release = await asyncio.to_thread(
        lambda: chat_trust_restart.propose(
            state, [slot], "approve_for_me", owner_set=True, own_pick=False, to_come=True
        )
    )
    assert release is not None
    state = await _boot(home)
    assert _mode(state) == "approve_for_me"
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_a_crash_right_after_approve_for_me_was_picked_keeps_that_it_goes_on(
    home: Path,  # noqa: F811
) -> None:
    """The record that is saved before the pick takes effect says already that it goes on."""
    state = await _panel_chat(home)
    slot = state.get_slot(KEY)
    approve_for_me.approve_for_me_keys(state).discard(effective_session_key(slot))
    await mode_scope.after_pick(state, slot, owner_set=True, mode="normal")
    release = await asyncio.to_thread(
        lambda: chat_trust_restart.propose(state, [slot], "approve_for_me", owner_set=True)
    )
    assert release is not None
    state = await _boot(home)
    assert _mode(state) == "approve_for_me"
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_a_pick_that_was_refused_leaves_it_as_it_was(home: Path) -> None:  # noqa: F811
    """Saved first, then something else fails: the pick never took effect."""
    state = await _panel_chat(home)
    slot = state.get_slot(KEY)
    release = await asyncio.to_thread(
        lambda: chat_trust_restart.propose(state, [slot], "trust", owner_set=True)
    )
    assert release is not None
    release()
    await _stop(state)
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_a_crash_in_the_first_start_after_the_quit_keeps_it(home: Path) -> None:  # noqa: F811
    await _stop(await _panel_chat(home))
    _new_process()
    chat_trust_restart.arm(_make_state(home / "sessions"))  # and the process is gone
    assert _mode(await _boot(home)) == "approve_for_me"


async def test_nothing_goes_on_that_could_not_be_saved_again(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await _stop(await _panel_chat(home))
    with monkeypatch.context() as meanwhile:
        meanwhile.setattr(chat_trust_restart, "record", lambda _state: False)
        state = await _boot(home)
    assert (_mode(state), state.get_slot(KEY)._panel_mode) == ("normal", "")


async def test_a_refused_pick_of_the_mode_it_is_on_is_off_the_record_at_once(
    home: Path,  # noqa: F811
) -> None:
    """Saved first, then refused: a crash does not make it the mode that goes on."""
    state = await _panel_chat(home)
    slot = state.get_slot(KEY)
    mode_scope.note_own_pick(state, slot, False)
    chat_trust_restart.start_prompt_writer(state)
    release = await asyncio.to_thread(
        lambda: chat_trust_restart.propose(state, [slot], "approve_for_me", owner_set=True)
    )
    assert release is not None
    body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats")
    assert body is not None and [chat.get("panel") for chat in body["chats"]] == [True]
    release()
    assert kept_grants.read_record(kept_grants.CHATS_RECORD, "chats") is None


async def test_a_mode_given_to_a_panels_chat_on_normal_leaves_the_other_chats_on_record(
    home: Path,  # noqa: F811
) -> None:
    """Its entry says only whose chat it is, so nothing narrows when it goes."""
    state = await _panel_chat(home, "normal")
    state.get_or_create_slot("another")._trust = True
    chat_trust_restart.start_prompt_writer(state)
    assert await asyncio.to_thread(chat_trust_restart.record_acknowledged, state)
    state.get_slot(KEY)._trust = True
    body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats")
    assert body is not None and "another" in [chat["key"] for chat in body["chats"]]


async def test_normal_picked_in_a_panels_chat_on_normal_leaves_the_chats_still_to_come_on_record(
    home: Path,  # noqa: F811
) -> None:
    state = await _panel_chat(home, "normal")
    state.get_or_create_slot("another")._trust = True
    await _stop(state, "")
    _new_process()
    state = _make_state(home / "sessions")
    held = chat_trust_restart.arm(state)
    slot = state.get_or_create_slot(KEY)
    await chat_trust_restart.restore_chat(state, held, KEY)
    assert slot._panel_mode == ""
    chat_trust_restart.note_mode_pick(state, slot, "normal")
    body = kept_grants.read_record(kept_grants.CHATS_RECORD, "chats")
    assert body is not None and "another" in [chat["key"] for chat in body["chats"]]


async def test_a_chat_the_panel_did_not_make_ends_with_the_quit(home: Path) -> None:  # noqa: F811
    state = await _boot(home)
    slot = state.get_slot(KEY)
    approve_for_me.approve_for_me_keys(state).add(effective_session_key(slot))
    # Its entry says nothing of a panel: a record that is too long cannot be read back.
    body = chat_trust_restart._chats_body(chat_trust_restart._held_now(state))
    assert body is not None and not any("panel" in name for name in body["chats"][0])
    await _stop(state)
    assert _mode(await _boot(home)) == "normal"
