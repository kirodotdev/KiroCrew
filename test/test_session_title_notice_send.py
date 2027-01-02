"""A Sessions New row's app hears its session's first automatic title, once.

Each test drives the chat_done titling chain (``chat_title.title_then_refresh``) on a
real temp-home state with the model calls stood in, and records what
``hooks_integration.dispatch_app_event`` is handed. The record is cleared on disk
before the send, so a notice goes out at most once; a title the person or the agent
set, the placeholder, a regenerate or a moved project mean none ever goes out; a
failing or hanging app changes nothing about the title or the session.
"""

from __future__ import annotations

import asyncio
import threading

import pytest
from chat_agent_selection_helpers import _signalled
from chat_test_helpers import _make_state, drain_background_tasks
from session_title_notice_helpers import (
    META_KEY,
    install_row_app,
    line_of,
    noted_slot,
    record_for,
    row_manifest,
    sent_event,
    stand_in_titling,
)

from kiro_crew.apps import manager_records
from kiro_crew.dashboard import chat_title
from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history
from kiro_crew.dashboard.chat_title import _TITLE_ORIGIN_AUTO, _TITLE_REFRESH_MILESTONES
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import NEW_SESSION_TITLE
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import await_until, default_timeout, finished

_FIRST = "Workspace migration plan"
#: A title whose opaque id makes it low-signal, so its early refresh is due at once.
_ECHO = "Research ticket T8412000027"


@pytest.fixture
def state(tmp_path):
    return _make_state(tmp_path)


@pytest.fixture
def project(tmp_path) -> str:
    return str(tmp_path)


@pytest.fixture
def titling(monkeypatch):
    install_row_app()
    return stand_in_titling(monkeypatch, title=_FIRST)


async def _chain(state, slot) -> None:
    """One chat_done titling chain, then every task it left behind."""
    await finished(chat_title.title_then_refresh(state, slot), "the titling chain")
    await finished(drain_background_tasks(state), "the notice task")


async def _cleared(state, slot) -> bool:
    return slot.session_title_notice is None and (await line_of(state, slot)).get(META_KEY) is None


def _restart(tmp_path, slot):
    """A fresh gateway on the same data home, and *slot* as it restores it from its line."""
    restored = _make_state(tmp_path)
    reopened = _rehydrate_slot_from_history(restored, slot.key)
    assert reopened is not None
    return restored, reopened


def _titled(slot, title: str, *, low_signal: bool = False) -> None:
    """*slot* as an earlier chain left it: an automatic *title* already locked."""
    slot.title, slot._titled, slot._title_origin = title, True, _TITLE_ORIGIN_AUTO
    slot._title_low_signal = low_signal


@pytest.mark.asyncio
async def test_the_first_automatic_title_is_sent_once_after_the_clear_is_saved(
    state, project, titling
):
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    assert slot.title == _FIRST
    assert titling.sent == [sent_event(project, _FIRST)]
    assert await _cleared(state, slot)
    await _chain(state, slot)
    assert len(titling.sent) == 1


@pytest.mark.asyncio
async def test_a_later_refresh_sends_nothing(state, project, titling):
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    for turn in range(_TITLE_REFRESH_MILESTONES[0]):
        slot.append("user", f"next step {turn}", "msg msg-u")
        slot.append("assistant", "done", "msg msg-a")
    titling.refreshed = "Workspace migration and rollback"
    await _chain(state, slot)
    assert slot.title == "Workspace migration and rollback"
    assert titling.sent == [sent_event(project, _FIRST)]


@pytest.mark.asyncio
async def test_a_credential_shaped_title_arrives_masked(state, project, titling):
    secret = github_classic()
    titling.title = f"Rotate {secret} for the workspace"
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    ((_app, _hook, event),) = titling.sent
    assert secret not in event["title"]
    assert event["title"].startswith("Rotate ")


@pytest.mark.parametrize(
    ("refreshed", "standing"),
    [("S3 bucket policy triage", "S3 bucket policy triage"), ("", _ECHO)],
    ids=["replace", "keep"],
)
@pytest.mark.asyncio
async def test_a_low_signal_title_sends_the_title_its_early_refresh_left(
    state, project, titling, refreshed, standing
):
    titling.title, titling.refreshed = _ECHO, refreshed
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    assert slot.title == standing
    assert titling.sent == [sent_event(project, standing)]


@pytest.mark.parametrize(
    ("refreshed", "standing"),
    [
        ("S3 bucket policy triage", "S3 bucket policy triage"),
        ("", "set up the workspace migration plan"),
    ],
    ids=["replace", "keep"],
)
@pytest.mark.asyncio
async def test_a_skip_locked_first_message_is_refreshed_before_it_is_sent(
    state, project, titling, refreshed, standing
):
    """The app hears one title, so this refresh does not wait for the second user turn.

    Mutation: move the mark for every chat a SKIP locked -- red: the app is sent the
    first message.
    """
    titling.title, titling.refreshed = "", refreshed
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    assert slot.title == standing
    assert titling.sent == [sent_event(project, standing)]


@pytest.mark.asyncio
async def test_an_early_refresh_paused_under_the_rate_limit_keeps_the_record(
    state, project, titling, monkeypatch
):
    pause = {"on": True}
    monkeypatch.setattr(chat_title, "user_rate_limit_pauses_background", lambda _s: pause["on"])
    titling.refreshed = "S3 bucket policy triage"
    slot = await noted_slot(state, project)
    _titled(slot, _ECHO, low_signal=True)
    await _chain(state, slot)
    assert titling.sent == []
    assert slot.session_title_notice == record_for(project)
    assert (await line_of(state, slot))[META_KEY] == record_for(project)
    pause["on"] = False
    await _chain(state, slot)
    assert titling.sent == [sent_event(project, "S3 bucket policy triage")]


@pytest.mark.asyncio
async def test_a_title_call_paused_under_the_rate_limit_keeps_the_record(
    state, project, titling, monkeypatch
):
    pause = {"on": True}
    monkeypatch.setattr(chat_title, "user_rate_limit_pauses_background", lambda _s: pause["on"])
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    assert slot._titled is False, "a paused call leaves the fallback unlocked"
    assert titling.sent == []
    assert slot.session_title_notice == record_for(project)
    pause["on"] = False
    await _chain(state, slot)
    assert titling.sent == [sent_event(project, _FIRST)]


@pytest.mark.asyncio
async def test_a_title_call_in_flight_leaves_the_record_to_its_own_chain(state, project, titling):
    slot = await noted_slot(state, project)
    _titled(slot, _FIRST)
    slot._title_in_flight = True
    await _chain(state, slot)
    assert titling.sent == []
    assert slot.session_title_notice == record_for(project)
    slot._title_in_flight = False
    await _chain(state, slot)
    assert titling.sent == [sent_event(project, _FIRST)]


@pytest.mark.asyncio
async def test_the_placeholder_title_drops_the_record_on_disk(state, project, titling):
    slot = await noted_slot(state, project)
    _titled(slot, NEW_SESSION_TITLE)
    await _chain(state, slot)
    assert titling.sent == []
    assert await _cleared(state, slot)


@pytest.mark.asyncio
async def test_a_project_moved_since_the_create_drops_the_record(state, project, titling, tmp_path):
    slot = await noted_slot(state, project)
    moved = tmp_path / "moved"
    moved.mkdir()
    slot.project = str(moved)
    await _chain(state, slot)
    assert titling.sent == []
    assert await _cleared(state, slot)


@pytest.mark.asyncio
async def test_a_slot_with_no_record_sends_nothing(state, project, titling):
    slot = await noted_slot(state, project)
    slot.session_title_notice = None
    await _chain(state, slot)
    assert slot.title == _FIRST
    assert titling.sent == []


@pytest.mark.asyncio
async def test_a_restored_slot_sends_at_its_next_chain(state, project, titling, tmp_path):
    slot = await noted_slot(state, project)
    restored, reopened = _restart(tmp_path, slot)
    assert reopened.session_title_notice == record_for(project)
    await _chain(restored, reopened)
    assert titling.sent == [sent_event(project, _FIRST)]
    assert await _cleared(restored, reopened)


@pytest.mark.parametrize("restart", [False, True], ids=["live", "after_restart"])
@pytest.mark.parametrize("origin", ["user", "agent"])
@pytest.mark.asyncio
async def test_a_rename_by_the_person_or_the_agent_means_no_notice_ever(
    state, project, titling, tmp_path, origin, restart
):
    slot = await noted_slot(state, project)
    await chat_title.apply_manual_title(
        state, slot, "My own name", route="test", caller="test", origin=origin
    )
    if restart:
        state, slot = _restart(tmp_path, slot)
        assert slot.session_title_notice == record_for(project), "a rename alone keeps it"
    await _chain(state, slot)
    assert titling.sent == []
    assert slot.title == "My own name"
    assert await _cleared(state, slot)
    later_state, later = _restart(tmp_path, slot)
    assert later.session_title_notice is None
    await _chain(later_state, later)
    assert titling.sent == []


@pytest.mark.asyncio
async def test_a_regenerated_title_drops_the_record_on_disk_and_sends_nothing(
    state, project, titling, tmp_path
):
    slot = await noted_slot(state, project)
    assert await chat_title.apply_regenerated_title(state, slot, "Regenerated name")
    assert await _cleared(state, slot)
    await _chain(state, slot)
    later_state, later = _restart(tmp_path, slot)
    assert later.session_title_notice is None
    await _chain(later_state, later)
    assert titling.sent == []


@pytest.mark.asyncio
async def test_a_regenerate_also_drops_a_live_alias_copy(state, project, titling):
    slot = await noted_slot(state, project)
    alias = state.get_or_create_slot("ws-alias", linked_session_key=slot_history_key(slot))
    assert alias._binding is slot._binding
    alias.session_title_notice = record_for(project)
    _titled(alias, "Alias title")
    assert await chat_title.apply_regenerated_title(state, slot, "Regenerated name")
    assert slot.session_title_notice is None and alias.session_title_notice is None
    await _chain(state, alias)
    assert titling.sent == []


@pytest.mark.asyncio
async def test_no_approved_event_entry_means_no_call_and_still_one_clear(
    state, project, titling, monkeypatch
):
    monkeypatch.setattr(manager_records, "staged_app_grants", lambda _app, _family, _read: [])
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    assert slot.title == _FIRST
    assert titling.sent == []
    assert await _cleared(state, slot)


@pytest.mark.asyncio
async def test_an_entry_an_update_declared_but_the_owner_did_not_approve_does_not_count(
    state, project, titling
):
    install_row_app(approved_events=())
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    assert titling.sent == []


@pytest.mark.asyncio
async def test_an_approved_wildcard_grants_the_event(state, project, titling):
    install_row_app(row_manifest(events=("*",)))
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    assert titling.sent == [sent_event(project, _FIRST)]


def _refuse_the_clear(monkeypatch, log, *, while_held=None) -> dict:
    """Make the record's on-disk clear not commit while ``refusing["on"]``.

    *while_held*, when given, runs in the write's worker thread before it refuses.
    Every other metadata write goes through unchanged.
    """
    refusing = {"on": True}
    real = log.update_metadata_if

    def update(key, fields, guard, **kwargs):
        if refusing["on"] and fields == {META_KEY: None}:
            if while_held is not None:
                while_held()
            return False
        return real(key, fields, guard, **kwargs)

    monkeypatch.setattr(log, "update_metadata_if", update)
    return refusing


@pytest.mark.asyncio
async def test_a_clear_that_does_not_commit_sends_nothing_and_puts_the_record_back(
    state, project, titling, monkeypatch
):
    slot = await noted_slot(state, project)
    refusing = _refuse_the_clear(monkeypatch, state.conversation_log)
    await _chain(state, slot)
    assert titling.sent == []
    assert slot.session_title_notice == record_for(project)
    refusing["on"] = False
    await _chain(state, slot)
    assert titling.sent == [sent_event(project, _FIRST)]


@pytest.mark.asyncio
async def test_a_rename_during_a_clear_that_does_not_commit_marks_the_slot_dirty(
    state, project, titling, monkeypatch
):
    slot = await noted_slot(state, project)
    entered, release = threading.Event(), threading.Event()

    def hold() -> None:
        entered.set()
        release.wait(default_timeout())

    _refuse_the_clear(monkeypatch, state.conversation_log, while_held=hold)
    chain = asyncio.ensure_future(chat_title.title_then_refresh(state, slot))
    try:
        await _signalled(entered, "the clear starting")
        await chat_title.apply_manual_title(state, slot, "Mine", route="test", caller="test")
    finally:
        release.set()
    await await_until(chain, what="the titling chain")
    await finished(drain_background_tasks(state), "the notice task")
    assert titling.sent == []
    assert slot.session_title_notice is None
    assert slot._dirty is True


@pytest.mark.asyncio
async def test_a_dispatch_that_raises_leaves_the_title_and_the_session_alone(
    state, project, titling
):
    async def fail() -> None:
        raise RuntimeError("the app is down")

    titling.dispatch = fail
    slot = await noted_slot(state, project)
    await _chain(state, slot)
    assert len(titling.sent) == 1
    assert (slot.title, slot._titled) == (_FIRST, True)
    assert state._slots[slot.key] is slot
    assert (await line_of(state, slot))["title"] == _FIRST


@pytest.mark.asyncio
async def test_a_dispatch_that_hangs_holds_up_neither_the_chain_nor_the_title(
    state, project, titling
):
    entered, release = asyncio.Event(), asyncio.Event()

    async def hang() -> None:
        entered.set()
        await release.wait()

    titling.dispatch = hang
    slot = await noted_slot(state, project)
    try:
        await finished(chat_title.title_then_refresh(state, slot), "the titling chain")
        await await_until(entered, what="the dispatch starting")
        assert (slot.title, slot._titled) == (_FIRST, True)
        assert any(not task.done() for task in state._background_tasks)
        await finished(chat_title._maybe_auto_title(state, slot), "the next titling attempt")
    finally:
        release.set()
    await finished(drain_background_tasks(state), "the released dispatch")
    assert len(titling.sent) == 1
