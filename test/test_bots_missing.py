"""Bots that something else takes out of ``config.json`` ring once and can be put back.

What the gateway itself saves never rings, however many Bots it removes. The card in
Settings > Security is the machine owner's alone.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.config import bots_missing, config_history, config_put_back, live, owner_marks
from kiro_crew.config.loader import (
    ConfigWriteRefused,
    config_path,
    read_config_for_update,
    update_config_locked,
)
from kiro_crew.dashboard.handlers import bots_missing as routes
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.notifications import config_loss_notes
from kiro_crew.notifications.bus import NotificationBus

pytestmark = pytest.mark.asyncio

URL = "/api/security/bots-missing"


@pytest.fixture(autouse=True)
def quiet_sel():
    with patch("kiro_crew.dashboard.handlers.security._sel") as sel:
        sel.return_value = MagicMock()
        yield sel


def _settings(*names: str, **more: object) -> dict:
    rows = {name: {"kiro_agent": name, "member_id": f"id-{name}"} for name in names}
    return {"agents": rows, **more}


def _save(document: dict) -> None:
    """A save by the gateway."""
    update_config_locked(mutate=lambda _now: document, allow_bot_loss=True)


def _from_outside(document: dict | None) -> None:
    """What an editor or a script does: no lock, no writer of ours."""
    path = config_path()
    if document is None:
        path.unlink()
    else:
        path.write_text(json.dumps(document), encoding="utf-8")


def _watch() -> None:
    """One load by the config watcher."""
    live.ConfigWatch._load_with_doc()


def _begin(*names: str, **more: object) -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _save(_settings(*names, **more))
    bots_missing.started(config_path().read_bytes())


def _restart(monkeypatch) -> None:
    """Forget what the process remembers; the files stay."""
    for memory in (
        "_loss",
        "_unwritten",
        "_known",
        "_seen",
        "_kept",
        "_early",
        "_accepted",
        "_undo",
    ):
        monkeypatch.setattr(bots_missing, memory, None)
    monkeypatch.setattr(bots_missing, "_over", False)
    monkeypatch.setattr(bots_missing, "_saves", 0)


class _State:
    owner_id = ""
    context_builder = None

    def __init__(self, log: list[dict] | None = None) -> None:
        self._notification_log: list[dict] = log if log is not None else []
        self.notification_bus = NotificationBus(sink=self._notification_log.append)
        self.ws: list[tuple[str, dict]] = []

    async def _rewrite_notifications_async(self) -> None:
        pass

    async def ack_notification(self, ts: str, *, fields: dict | None = None) -> bool:
        for note in self._notification_log:
            if note.get("ts") == ts:
                note.update({**(fields or {}), "acked": True})
        return True

    def broadcast_ws_owners(self, msg_type: str, data: dict) -> None:
        self.ws.append((msg_type, data))


def _app(state: _State, *middlewares) -> web.Application:
    app = web.Application(middlewares=list(middlewares))
    app["state"] = state
    app.router.add_get(URL, routes.api_bots_missing)
    app.router.add_post(f"{URL}/put-back", routes.api_bots_missing_put_back)
    app.router.add_post(f"{URL}/undo", routes.api_bots_missing_undo)
    app.router.add_post(f"{URL}/keep", routes.api_bots_missing_keep)
    return as_owner(app)


async def _call(state: _State, verb: str, body: dict | None = None, **kwargs):
    async with TestClient(TestServer(_app(state))) as client:
        if verb == "get":
            resp = await client.get(URL, **kwargs)
        else:
            resp = await client.post(f"{URL}/{verb}", json=body, **kwargs)
        return resp.status, await resp.json()


# ── what is a loss ──


@pytest.mark.parametrize(
    "before,after,rings",
    [
        (("a",), (), True),
        (("a", "b"), ("a",), True),
        (("a", "b", "c"), ("a", "b"), False),
        (("a", "b", "c", "d"), ("a", "b"), True),
        (("a", "b"), ("b", "a", "c"), False),
    ],
)
async def test_half_of_the_bots_or_more_is_a_loss(before, after, rings) -> None:
    _begin(*before)
    _from_outside(_settings(*after))
    _watch()
    loss = bots_missing.loss()
    assert (loss is not None) is rings
    if loss:
        assert (loss.before, loss.now) == (len(before), len(after))


async def test_a_renamed_bot_is_not_missing() -> None:
    _begin("a")
    _from_outside({"agents": {"b": {"kiro_agent": "a", "member_id": "id-a"}}})
    _watch()
    assert bots_missing.loss() is None


async def test_one_bot_stands_for_one_other_only() -> None:
    _begin("a", "b")
    _from_outside({"agents": {"b": {"kiro_agent": "a", "member_id": "id-a"}}})
    _watch()
    loss = bots_missing.loss()
    assert loss is not None and (loss.before, loss.now) == (2, 1)


@pytest.mark.parametrize(
    "before,now,gone",
    [
        ({"a": "x", "b": "x"}, {"a": "x", "b": "x"}, set()),
        ({"a": "x", "b": "x"}, {"b": "x"}, {"a"}),
        ({"a": "x", "b": "x"}, {"c": "x", "d": "x"}, set()),
        ({"a": "x", "b": "x"}, {"c": "x"}, {"b"}),
        ({"a": "x", "b": "x"}, {"c": "x", "b": "y"}, set()),
        ({"a": "x", "b": "x"}, {"c": "x", "a": "y"}, set()),
        ({"a": "x", "b": ""}, {"b": "x"}, {"b"}),
        ({"a": "", "b": ""}, {"a": "x", "b": ""}, set()),
    ],
)
async def test_two_rows_with_one_member_id_are_two_bots(before, now, gone) -> None:
    assert bots_missing.missing(before, now) == gone


async def test_a_deleted_file_is_a_loss() -> None:
    _begin("a", "b")
    _from_outside(None)
    _watch()
    loss = bots_missing.loss()
    assert loss is not None and (loss.before, loss.now) == (2, 0)


async def test_a_file_that_does_not_parse_says_nothing() -> None:
    _begin("a", "b")
    config_path().write_text('{"agents": {', encoding="utf-8")
    _watch()
    assert bots_missing.loss() is None


@pytest.mark.parametrize("left", [(), ("a",)], ids=["all", "all but one"])
async def test_what_the_gateway_removes_itself_is_no_loss(left) -> None:
    _begin("a", "b", "c", "d")
    _save(_settings(*left))
    _watch()
    assert bots_missing.loss() is None


async def test_a_wipe_that_the_next_save_covers_is_still_found() -> None:
    """The watcher never saw the wiped file: a save landed on it first."""
    _begin("a", "b")
    _from_outside(_settings(note=1))
    update_config_locked(mutate=lambda now: {**now, **_settings("c")})
    loss = bots_missing.loss()
    assert loss is not None and (loss.before, loss.now) == (2, 0)


async def test_a_load_that_a_save_overtook_is_ignored() -> None:
    _begin("a", "b")
    old = config_path().read_bytes()
    mark = bots_missing.seen()
    _save(_settings())
    bots_missing.loaded(old, mark)
    _watch()
    assert bots_missing.loss() is None


async def test_a_refused_save_does_not_move_what_is_known() -> None:
    _begin("a", "b")
    with pytest.raises(ConfigWriteRefused):
        update_config_locked(mutate=lambda _now: _settings())
    _from_outside(_settings())
    _watch()
    assert bots_missing.loss() is not None


async def test_an_edit_while_the_gateway_was_down_is_found_at_the_start() -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _save(_settings("a", "b"))
    _from_outside(_settings())
    bots_missing.started(config_path().read_bytes())
    loss = bots_missing.loss()
    assert loss is not None and (loss.before, loss.now) == (2, 0)


async def test_a_save_at_the_start_does_not_cover_an_edit_made_while_it_was_down(
    monkeypatch,
) -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _save(_settings("a", "b"))
    _restart(monkeypatch)
    _from_outside(_settings())
    update_config_locked(mutate=lambda now: {**now, "upgraded": 1})
    bots_missing.started(config_path().read_bytes())
    loss = bots_missing.loss()
    assert loss is not None and (loss.before, loss.now) == (2, 0)


@pytest.mark.parametrize("readable", [False, True])
async def test_a_file_that_is_broken_at_the_start_is_compared_once_it_parses(
    monkeypatch, readable
) -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _save(_settings("a", "b"))
    _restart(monkeypatch)
    bots_missing.started(b'{"agents": {', readable=readable)
    assert bots_missing.loss() is None
    _from_outside(_settings())
    _watch()
    assert bots_missing.loss() is not None


async def test_a_process_that_does_not_watch_keeps_no_record() -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _save(_settings("a", "b"))
    _from_outside(_settings())
    update_config_locked(mutate=lambda now: {**now, "note": 1})
    assert bots_missing.loss() is None
    assert owner_marks.read(owner_marks.BOTS_MISSING) is None


async def test_a_replace_import_is_no_loss() -> None:
    _begin("a", "b")
    with bots_missing.owner_replaces():
        _from_outside(_settings("other"))
        _watch()
    _watch()
    assert bots_missing.loss() is None
    _from_outside(_settings())
    _watch()
    assert bots_missing.loss() is not None


async def test_a_replace_import_that_fails_forgets_nothing() -> None:
    _begin("a", "b")
    _from_outside(_settings("a"))
    _watch()
    loss = bots_missing.loss()
    assert loss is not None
    with pytest.raises(OSError):
        with bots_missing.owner_replaces():
            raise OSError("stores in use")
    assert bots_missing.loss() == loss
    bots_missing.answered(loss.at)
    _from_outside(_settings())
    _watch()
    assert bots_missing.loss() is not None


def _restore_by_command(tmp_path: Path, *names: str) -> None:
    """What ``kirocrew restore`` does to the settings, in a process that does not watch."""
    from kiro_crew import snapshot

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "config.json").write_text(json.dumps(_settings(*names)), encoding="utf-8")
    snapshot._do_replace(
        bundle, config_path().parent, ["config"], allow_unpinned=True, include_settings=True
    )


@pytest.mark.parametrize("upgraded", [False, True])
async def test_a_restore_by_command_is_no_loss_at_the_next_start(
    monkeypatch, tmp_path, upgraded
) -> None:
    _begin("a", "b", "c", "d")
    _restart(monkeypatch)
    _restore_by_command(tmp_path, "a")
    if upgraded:  # The start saves an upgrade of the older settings before it compares.
        update_config_locked(mutate=lambda now: {**now, "upgraded": 1})
    bots_missing.started(config_path().read_bytes())
    assert bots_missing.loss() is None
    # What something else takes out of the restored settings is still found.
    _from_outside(_settings())
    _watch()
    assert bots_missing.loss() is not None


async def test_what_another_program_takes_out_during_a_restore_is_a_loss(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew import snapshot

    mutate = snapshot._do_replace_mutations

    def and_a_sync(*args, **kwargs) -> None:
        mutate(*args, **kwargs)
        _from_outside(_settings("a"))

    _begin("z")
    _restart(monkeypatch)
    monkeypatch.setattr(snapshot, "_do_replace_mutations", and_a_sync)
    _restore_by_command(tmp_path, "a", "b", "c", "d")
    bots_missing.started(config_path().read_bytes())
    assert bots_missing.loss() is not None


async def test_a_restore_by_command_ends_a_loss_told_before_it(monkeypatch, tmp_path) -> None:
    _begin("a", "b")
    _from_outside(_settings())
    _watch()
    assert bots_missing.loss() is not None
    _restart(monkeypatch)
    _restore_by_command(tmp_path, "a")
    bots_missing.started(config_path().read_bytes())
    assert bots_missing.loss() is None
    assert owner_marks.read(owner_marks.BOTS_MISSING) is None


async def test_a_restore_that_keeps_the_settings_leaves_a_loss_open(monkeypatch, tmp_path) -> None:
    from kiro_crew import snapshot

    _begin("a", "b")
    _from_outside(_settings())
    _watch()
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "config.json").write_text(json.dumps(_settings("a")), encoding="utf-8")
    snapshot._do_replace(bundle, config_path().parent, ["config"], allow_unpinned=True)
    _restart(monkeypatch)
    bots_missing.started(config_path().read_bytes())
    assert bots_missing.loss() is not None


@pytest.mark.parametrize("fails", [False, True])
async def test_the_watcher_is_asked_to_look_again_after_an_import(monkeypatch, fails) -> None:
    from kiro_crew.config import live

    asked: list[int] = []
    monkeypatch.setattr(live, "reread_on_next_tick", lambda: asked.append(1))
    with contextlib.suppress(OSError):
        with bots_missing.owner_replaces():
            if fails:
                raise OSError("stores in use")
    assert asked == [1]


async def test_bots_the_owner_removes_before_the_watcher_runs_are_no_loss() -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _save(_settings("a", "b"))
    booted = config_path().read_bytes()
    update_config_locked(mutate=lambda _now: _settings("a"))
    bots_missing.started(booted)
    _watch()
    assert bots_missing.loss() is None
    _from_outside(_settings())
    _watch()
    assert bots_missing.loss() is not None


async def test_a_save_that_fails_after_a_loss_does_not_find_it_twice(monkeypatch) -> None:
    from kiro_crew.config import live, loader

    _begin("a", "b")
    _from_outside(_settings("c"))
    asked: list[int] = []
    monkeypatch.setattr(live, "reread_on_next_tick", lambda: asked.append(1))

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as disk:
        disk.setattr(loader, "atomic_write", full)
        with pytest.raises(OSError):
            update_config_locked(mutate=lambda now: {**now, "note": 1})
    loss = bots_missing.loss()
    assert loss is not None and asked == [1]
    _watch()
    again = bots_missing.loss()
    assert again is not None and again.at == loss.at


async def test_a_version_it_cannot_read_stops_neither_a_save_nor_the_watcher(monkeypatch) -> None:
    def deep(_document):
        raise RecursionError

    _begin("a", "b")
    monkeypatch.setattr(bots_missing, "holdings", deep)
    update_config_locked(mutate=lambda now: {**now, "note": 1})
    _watch()
    assert json.loads(config_path().read_bytes())["note"] == 1
    monkeypatch.setattr(bots_missing, "_known", None)
    bots_missing.started(config_path().read_bytes())


async def test_a_second_loss_goes_back_to_before_the_first(monkeypatch, manual_clock) -> None:
    manual_clock.install(monkeypatch, bots_missing, time=False, datetime=True)
    _begin("a", "b", "c", "d")
    _from_outside(_settings("a", "b"))
    _watch()
    first = bots_missing.loss()
    manual_clock.advance(1)
    _from_outside(_settings())
    _watch()
    second = bots_missing.loss()
    assert first and second and second.at != first.at
    assert (second.version, second.before, second.now) == (first.version, 4, 0)
    # What changed between the two is undone too, so the card must say so.
    assert second.now_version == first.now_version
    assert (await _call(_State(), "get"))[1]["loss"]["changed_since"] is True


# ── the note ──


def _notes(state: _State, title: str = "Bots are missing") -> list[dict]:
    return [note for note in state._notification_log if note["title"].startswith(title)]


async def _lose(state: _State, *names: str) -> None:
    _begin(*(names or ("Rosa", "b")), secret_key="s3cret")
    _from_outside(_settings())
    _watch()
    await config_loss_notes.publish_loss(state)


async def test_it_rings_once_and_holds_no_name_path_or_setting() -> None:
    state = _State()
    await _lose(state)
    await config_loss_notes.publish_loss(state)

    (note,) = _notes(state)
    assert "now have 0 Bots; before this change they had 2" in note["body"]
    assert note["url"] == config_loss_notes.CARD_URL
    assert state.ws == [(config_loss_notes.WS_EVENT, {"open": True})]
    text = json.dumps(note)
    for never in ("Rosa", "s3cret", str(config_path().parent), "config.json"):
        assert never not in text


async def test_a_deleted_note_does_not_ring_again() -> None:
    state = _State()
    await _lose(state)
    state._notification_log.clear()
    await config_loss_notes.publish_loss(state)
    assert state._notification_log == []


@pytest.mark.parametrize("read", [False, True], ids=["unread", "read"])
async def test_a_restart_keeps_the_card_and_does_not_ring_again(monkeypatch, read) -> None:
    before = _State()
    await _lose(before)
    before._notification_log[0]["acked"] = read
    found = bots_missing.loss()
    _restart(monkeypatch)

    after = _State(json.loads(json.dumps(before._notification_log)))
    bots_missing.started(config_path().read_bytes())
    await config_loss_notes.publish_loss(after)

    assert len(_notes(after)) == 1 and bots_missing.loss() == found


async def test_a_note_written_into_the_log_opens_no_card() -> None:
    """An agent can write the log; it must not choose which settings come back."""
    _begin("a", "b")
    forged = {"kind": "bots", "resolved": False, "version": "x", "before": 9, "now": 0}
    row = {"ts": "1", "title": "t", config_loss_notes.NOTE_KEY: {**forged, "at": "2026"}}
    await config_loss_notes.publish_loss(_State([row]))
    assert bots_missing.loss() is None


@pytest.mark.parametrize(
    "mark",
    ["{", "[]", '{"loss": 1}', '{"loss": {"version": "x"}}', '{"accepted": 3}'],
)
async def test_a_mark_that_makes_no_sense_counts_as_none(monkeypatch, mark) -> None:
    _begin("a", "b")
    _restart(monkeypatch)
    owner_marks.put(owner_marks.BOTS_MISSING, mark)
    bots_missing.started(config_path().read_bytes())
    assert bots_missing.loss() is None


async def test_a_deleted_file_the_owner_kept_does_not_ring_at_the_next_start(monkeypatch) -> None:
    """No kept version says "no file", so only the answer can tell it from a new loss."""
    state = _State()
    _begin("a", "b")
    _from_outside(None)
    _watch()
    loss = bots_missing.loss()
    assert loss is not None
    assert (await _call(state, "keep", {"at": loss.at}))[0] == 200
    _restart(monkeypatch)
    bots_missing.started(None)
    assert bots_missing.loss() is None

    _from_outside(_settings("c"))
    _watch()
    _from_outside(None)
    _watch()
    assert bots_missing.loss() is not None


@pytest.mark.parametrize("broken_first", [False, True])
@pytest.mark.parametrize("after", [None, _settings("c")], ids=["still gone", "a new Bot"])
async def test_a_kept_deletion_stays_kept_over_a_restart(monkeypatch, after, broken_first) -> None:
    """The newest kept version is from before the deletion: the Bots the owner let go."""
    state = _State()
    _begin("a", "b")
    _from_outside(None)
    _watch()
    loss = bots_missing.loss()
    assert loss is not None
    assert (await _call(state, "keep", {"at": loss.at}))[0] == 200
    _restart(monkeypatch)
    if broken_first:
        bots_missing.started(b"{")
    if after is not None:
        _from_outside(after)
    if broken_first:
        _watch()
    else:
        bots_missing.started(None if after is None else config_path().read_bytes())
    assert bots_missing.loss() is None


@pytest.mark.parametrize("broken_first", [False, True])
@pytest.mark.parametrize("saved_since", [True, False], ids=["other Bots since", "same Bots"])
@pytest.mark.parametrize("left", [(), ("a",)], ids=["no Bots", "one Bot"])
async def test_a_keep_counts_only_for_the_list_it_was_given_for(
    monkeypatch, left, saved_since, broken_first
) -> None:
    state = _State()
    _begin("a", "b")
    _from_outside(_settings(*left) if left else {})
    _watch()
    await _end(state, "keep")
    _restart(monkeypatch)
    if saved_since:
        _save(_settings("a", "c", "d"))  # The command line, while the gateway is down.
        _restart(monkeypatch)
    _from_outside(_settings(*left) if left else {})
    if broken_first:
        bots_missing.started(b"{")
        _watch()
    else:
        bots_missing.started(config_path().read_bytes())
    loss = bots_missing.loss()
    if saved_since:
        assert loss is not None and (loss.before, loss.now) == (3, len(left))
    else:
        assert loss is None and bots_missing._accepted is not None


def _lose_with_no_kept_copy_of_it(monkeypatch) -> None:
    """The newest kept version still has the Bots: the write of the next copy failed."""
    from kiro_crew.config import config_history_writes

    _begin("a", "b")
    _from_outside(_settings())
    with monkeypatch.context() as full:
        full.setattr(config_history_writes, "keep_loaded_config", lambda *_args: None)
        _watch()


async def test_an_open_loss_stays_open_until_its_bots_are_seen(monkeypatch) -> None:
    state = _State()
    _lose_with_no_kept_copy_of_it(monkeypatch)
    found = bots_missing.loss()
    assert found is not None
    _restart(monkeypatch)
    bots_missing.started(b"{")
    await config_loss_notes.publish_loss(state)
    assert bots_missing.loss() == found
    _from_outside(_settings("a", "b"))
    _watch()
    await config_loss_notes.publish_loss(state)
    assert bots_missing.loss() is None


async def test_a_told_loss_is_not_found_again_by_the_first_load_that_parses(monkeypatch) -> None:
    _lose_with_no_kept_copy_of_it(monkeypatch)
    found = bots_missing.loss()
    assert found is not None
    _restart(monkeypatch)
    bots_missing.started(b"{")
    _watch()
    assert bots_missing.loss() == found


async def test_new_bots_lost_while_down_ring_though_an_older_loss_is_open(
    monkeypatch, manual_clock
) -> None:
    manual_clock.install(monkeypatch, bots_missing, time=False, datetime=True)
    _begin("a", "b")
    _from_outside(None)
    _watch()
    first = bots_missing.loss()
    assert first is not None
    manual_clock.advance(1)
    _save(_settings("c", "d"))
    _restart(monkeypatch)
    _from_outside(_settings())
    bots_missing.started(config_path().read_bytes())
    second = bots_missing.loss()
    assert second is not None and second.at != first.at and second.version == first.version


async def test_a_kept_row_without_a_time_does_not_stop_the_rest() -> None:
    state = _State()
    await _lose(state)
    del state._notification_log[0]["ts"]
    _from_outside(_settings("Rosa", "b"))
    _watch()
    await config_loss_notes.publish_loss(state)
    assert state.ws[-1] == (config_loss_notes.WS_EVENT, {"open": False})


async def test_it_closes_when_the_bots_are_back() -> None:
    state = _State()
    await _lose(state)
    _from_outside(_settings("Rosa", "b"))
    _watch()
    await config_loss_notes.publish_loss(state)
    (note,) = _notes(state)
    assert note["acked"] and bots_missing.loss() is None
    assert state.ws[-1] == (config_loss_notes.WS_EVENT, {"open": False})


async def test_a_refused_save_of_any_process_rings_once() -> None:
    state = _State()
    _begin("a", "b")
    for _ in range(2):
        with pytest.raises(ConfigWriteRefused):
            update_config_locked(mutate=lambda _now: _settings())
        assert owner_marks.read(owner_marks.REFUSED_SAVE) == "bots"
        await config_loss_notes._publish_refusal(state)
        assert owner_marks.read(owner_marks.REFUSED_SAVE) is None
    (note,) = state._notification_log
    assert note["title"] == "A change that would remove all your Bots was stopped"


async def test_a_refused_loss_of_every_memory_store_says_so() -> None:
    state = _State()
    _begin("a", memory_stores={"work": {}})
    with pytest.raises(ConfigWriteRefused):
        update_config_locked(mutate=lambda _now: _settings("a"))
    await config_loss_notes._publish_refusal(state)
    (note,) = state._notification_log
    assert note["title"] == "A change that would remove all your memory stores was stopped"
    assert note["body"].startswith("Your memory stores and settings are as they were.")


def _sandbox(monkeypatch, mode: str, *, backend: str = "namespace", allowed: bool = False) -> None:
    from types import SimpleNamespace

    from kiro_crew import sandbox

    agent = SimpleNamespace(sandbox=mode, sandbox_allow_no_isolation=allowed)
    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace(agent=agent))
    monkeypatch.setattr(sandbox, "detect_backend", lambda _mode: backend)


async def test_a_sandbox_turned_off_is_told_once_each_time(monkeypatch) -> None:
    first = _State()
    _sandbox(monkeypatch, "off")
    await config_loss_notes._publish_sandbox(first)
    await config_loss_notes._publish_sandbox(first)
    assert [note["title"] for note in first._notification_log] == [
        "Agents can change your Kiro Crew settings"
    ]

    restarted = _State()
    await config_loss_notes._publish_sandbox(restarted)
    assert restarted._notification_log == []

    _sandbox(monkeypatch, "auto")
    await config_loss_notes._publish_sandbox(first)
    assert first._notification_log[0]["acked"]
    _sandbox(monkeypatch, "off")
    await config_loss_notes._publish_sandbox(first)
    assert len(first._notification_log) == 2


@pytest.mark.parametrize("why", [{"backend": "none"}, {"allowed": True}])
async def test_a_host_that_has_no_sandbox_is_not_told(monkeypatch, why) -> None:
    state = _State()
    _sandbox(monkeypatch, "off", **why)
    await config_loss_notes._publish_sandbox(state)
    assert state._notification_log == []


# ── the card ──


async def test_the_card_puts_the_earlier_settings_back() -> None:
    state = _State()
    assert await _call(state, "get") == (200, {"loss": None})
    await _lose(state)

    status, body = await _call(state, "get")
    card = body["loss"]
    assert status == 200 and (card["before"], card["now"], card["changed_since"]) == (2, 0, False)
    assert card["since"]

    status, body = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert (status, body) == (200, {"loss": None, "undo": True})
    assert set(read_config_for_update(config_path())["agents"]) == {"Rosa", "b"}
    assert _notes(state)[0]["acked"]
    _watch()
    assert bots_missing.loss() is None


async def test_a_put_back_can_be_undone_and_the_card_opens_again() -> None:
    state = _State()
    await _lose(state)
    update_config_locked(mutate=lambda now: {**now, "note": "later"})
    card = (await _call(state, "get"))[1]["loss"]
    assert card["can_undo"] is True
    await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    _watch()

    status, body = await _call(state, "undo", {"at": card["at"]})
    assert status == 200 and body["loss"]["at"] == card["at"]
    now = read_config_for_update(config_path())
    assert now["note"] == "later" and not now["agents"]
    _watch()
    await config_loss_notes.publish_loss(state)
    assert len(_notes(state)) == 1 and bots_missing.loss() is not None
    assert (await _call(state, "undo", {"at": card["at"]}))[1]["code"] == "not_open"


async def test_an_undo_over_newer_settings_is_refused() -> None:
    state = _State()
    await _lose(state)
    card = (await _call(state, "get"))[1]["loss"]
    await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    update_config_locked(mutate=lambda now: {**now, "note": "later"})
    was = config_path().read_bytes()
    status, body = await _call(state, "undo", {"at": card["at"]})
    assert (status, body["code"]) == (409, "settings_changed")
    assert config_path().read_bytes() == was and bots_missing.loss() is None


async def test_an_undo_works_when_the_writer_drops_a_retired_key(monkeypatch) -> None:
    """What is in effect after the put back is then not the kept version itself."""
    from kiro_crew.config import resolution

    state = _State()
    _begin("a", "b", retired=1)
    _from_outside(_settings())
    _watch()
    monkeypatch.setattr(
        resolution, "drop_retired_section_keys", lambda document: document.pop("retired", None)
    )
    card = (await _call(state, "get"))[1]["loss"]
    _, body = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert body["undo"] is True and "retired" not in read_config_for_update(config_path())
    assert (await _call(state, "undo", {"at": card["at"]}))[0] == 200


@pytest.mark.parametrize("how", ["no file", "no copy"])
async def test_no_undo_is_offered_for_settings_that_were_not_kept(monkeypatch, how) -> None:
    state = _State()
    _begin("a", "b")
    _from_outside(None if how == "no file" else _settings())
    _watch()
    card = (await _call(state, "get"))[1]["loss"]
    assert card["can_undo"] is (how == "no copy")
    if how == "no copy":
        loss, real = bots_missing.loss(), bots_missing.kept_version
        assert loss is not None
        monkeypatch.setattr(
            bots_missing, "kept_version", lambda v: real(v) if v == loss.version else None
        )
    status, body = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert (status, body["undo"]) == (200, False)
    assert (await _call(state, "undo", {"at": card["at"]}))[1]["code"] == "not_open"


async def test_a_loss_is_written_down_before_the_version_that_has_it_is_kept(monkeypatch) -> None:
    from kiro_crew.config import config_history_writes

    _begin("a", "b")
    _from_outside(_settings())

    def killed(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(config_history_writes, "keep_loaded_config", killed)
    with pytest.raises(KeyboardInterrupt):
        _watch()
    assert owner_marks.read(owner_marks.BOTS_MISSING) is not None


async def test_a_mark_in_a_folder_that_is_not_ours_is_no_mark_and_raises_nothing(
    monkeypatch,
) -> None:
    _begin("a", "b")
    assert owner_marks.put(owner_marks.REFUSED_SAVE, "bots")

    def not_ours() -> bool:
        raise OSError("not this account's own folder")

    with monkeypatch.context() as other:
        other.setattr(config_history, "_own_folder", not_ours)
        assert owner_marks.put(owner_marks.REFUSED_SAVE, "stores") is False
        assert owner_marks.read(owner_marks.REFUSED_SAVE) is None
        assert owner_marks.drop(owner_marks.REFUSED_SAVE) is False
    assert owner_marks.read(owner_marks.REFUSED_SAVE) == "bots"


@pytest.mark.parametrize("covered", [False, True], ids=["a load", "a save"])
async def test_a_loss_opens_only_once_it_is_written_down(monkeypatch, covered) -> None:
    state = _State()
    _begin("a", "b")
    before = config_history.digest(json.loads(config_path().read_bytes()))
    with monkeypatch.context() as full:
        full.setattr(owner_marks, "put", lambda *_args: False)
        _from_outside(_settings(note=1))
        if covered:
            update_config_locked(mutate=lambda now: {**now, "more": 1})
        _watch()
        await config_loss_notes.publish_loss(state)
        assert bots_missing.loss() is None and _notes(state) == []

    await config_loss_notes.publish_loss(state)
    loss = bots_missing.loss()
    assert loss is not None and (loss.version, loss.before) == (before, 2)
    assert len(_notes(state)) == 1
    _restart(monkeypatch)
    bots_missing.started(config_path().read_bytes())
    assert bots_missing.loss() == loss


async def test_an_undo_opens_the_loss_once_that_is_written_down(monkeypatch) -> None:
    state = _State()
    await _lose(state)
    found = bots_missing.loss()
    card = (await _call(state, "get"))[1]["loss"]
    assert (await _call(state, "put-back", {"at": card["at"], "over": card["over"]}))[0] == 200
    with monkeypatch.context() as full:
        full.setattr(owner_marks, "put", lambda *_args: False)
        assert (await _call(state, "undo", {"at": card["at"]}))[0] == 200
        assert bots_missing.loss() is None
    await config_loss_notes.publish_loss(state)
    assert bots_missing.loss() == found
    _restart(monkeypatch)
    bots_missing.started(config_path().read_bytes())
    assert bots_missing.loss() == found


async def _end(state: _State, way: str) -> None:
    """Answer or settle the open loss of Bots a and b, in one of the ways there are."""
    loss = bots_missing.loss()
    assert loss is not None
    if way in ("put back", "undo"):
        card = (await _call(state, "get"))[1]["loss"]
        body = {"at": card["at"], "over": card["over"]}
        assert (await _call(state, "put-back", body))[0] == 200
    elif way == "keep":
        await _call(state, "keep", {"at": loss.at})
    elif way == "import":
        with bots_missing.owner_replaces():
            _from_outside(_settings("other"))
        _watch()
    elif way == "restore":  # ``kirocrew config restore``: another process, which keeps its copy
        _from_outside(_settings("a", "b"))
        _watch()
    else:
        _save(_settings("a", "b"))


def _no_mark_changes(monkeypatch) -> None:
    monkeypatch.setattr(owner_marks, "put", lambda *_args: False)
    monkeypatch.setattr(owner_marks, "drop", lambda *_args: False)


ALL_WAYS = ["put back", "keep", "import", "restore", "the Bots are added again"]


@pytest.mark.parametrize("way", ALL_WAYS)
async def test_a_card_that_closed_stays_closed_over_a_restart(monkeypatch, way) -> None:
    state = _State()
    await _lose(state, "a", "b")
    await _end(state, way)
    await config_loss_notes.publish_loss(state)
    assert bots_missing.loss() is None
    _restart(monkeypatch)
    bots_missing.started(config_path().read_bytes())
    assert bots_missing.loss() is None


@pytest.mark.parametrize("restarts", [False, True])
@pytest.mark.parametrize("way", ALL_WAYS)
async def test_a_card_whose_record_stays_does_not_close_and_come_back(
    monkeypatch, way, restarts
) -> None:
    """Closed in memory alone, it would be gone now and there again after a restart."""
    state = _State()
    await _lose(state, "a", "b")
    found = bots_missing.loss()
    assert found is not None
    with monkeypatch.context() as stuck:
        _no_mark_changes(stuck)
        await _end(state, way)
        await config_loss_notes.publish_loss(state)
        still = bots_missing.loss()
        assert still is not None and still.at == found.at
    if restarts:
        _restart(monkeypatch)
        bots_missing.started(config_path().read_bytes())
        still = bots_missing.loss()
        assert still is not None and still.at == found.at
    await config_loss_notes.publish_loss(state)
    # A Keep was refused, so its card waits for the owner. So does the one an import left when
    # the gateway stopped first: its Bots are not back.
    waits = way == "keep" or (way == "import" and restarts)
    assert (bots_missing.loss() is not None) is waits
    if waits:
        assert (await _call(state, "keep", {"at": found.at}))[0] == 200
        assert bots_missing.loss() is None


async def test_a_new_loss_after_one_whose_record_stayed_is_its_own(monkeypatch) -> None:
    state = _State()
    await _lose(state, "a", "b")
    with monkeypatch.context() as stuck:
        _no_mark_changes(stuck)
        await _end(state, "import")
        _from_outside(_settings("other", "c"))
        _watch()
    before = config_history.digest(_settings("other", "c"))
    _from_outside(_settings())
    _watch()
    loss = bots_missing.loss()
    assert loss is not None and (loss.version, loss.before) == (before, 2)
    await config_loss_notes.publish_loss(state)
    assert bots_missing.loss() == loss


@pytest.mark.parametrize("restarts", [False, True])
async def test_a_kept_deletion_whose_record_stays_hides_no_later_loss(
    monkeypatch, restarts
) -> None:
    state = _State()
    _begin("a", "b")
    _from_outside(None)
    _watch()
    await _end(state, "keep")
    with monkeypatch.context() as stuck:
        _no_mark_changes(stuck)
        _save(_settings("c", "d"))
    if not restarts:
        await config_loss_notes.publish_loss(state)
        assert owner_marks.read(owner_marks.BOTS_MISSING) is None
    _restart(monkeypatch)
    _from_outside(_settings("c"))
    bots_missing.started(config_path().read_bytes())
    loss = bots_missing.loss()
    assert loss is not None and (loss.before, loss.now) == (2, 1)


async def test_the_card_counts_the_bots_there_are_now() -> None:
    state = _State()
    await _lose(state)
    _save(_settings("c"))
    assert (await _call(state, "get"))[1]["loss"]["now"] == 1


async def test_an_answer_that_cannot_be_written_down_leaves_the_card(monkeypatch) -> None:
    state = _State()
    await _lose(state)
    loss = bots_missing.loss()
    assert loss is not None
    monkeypatch.setattr(owner_marks, "put", lambda *_args: False)
    status, body = await _call(state, "keep", {"at": loss.at})
    assert (status, body["code"]) == (500, "write_failed") and bots_missing.loss() == loss


async def test_keep_answers_the_card_and_changes_nothing() -> None:
    state = _State()
    await _lose(state)
    was = config_path().read_bytes()
    card = (await _call(state, "get"))[1]["loss"]
    assert await _call(state, "keep", {"at": card["at"]}) == (200, {"loss": None})
    assert config_path().read_bytes() == was and _notes(state)[0]["acked"]


async def test_a_later_change_is_said_before_it_is_undone() -> None:
    state = _State()
    await _lose(state)
    card = (await _call(state, "get"))[1]["loss"]
    update_config_locked(mutate=lambda now: {**now, "note": "later"})
    was = config_path().read_bytes()

    status, body = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert (status, body["code"]) == (409, "settings_changed")
    assert config_path().read_bytes() == was

    card = (await _call(state, "get"))[1]["loss"]
    assert card["changed_since"] is True
    status, _ = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert status == 200
    assert "note" not in read_config_for_update(config_path())


@pytest.mark.parametrize("how", ["gone", "damaged"])
async def test_an_earlier_version_that_cannot_be_read_changes_nothing(how) -> None:
    state = _State()
    await _lose(state)
    card = (await _call(state, "get"))[1]["loss"]
    loss = bots_missing.loss()
    (copy,) = (c for c in config_history.copies() if loss and c.digest == loss.version)
    if how == "gone":
        copy.path.unlink()
    else:
        copy.path.write_text("{", encoding="utf-8")
    was = config_path().read_bytes()

    assert (await _call(state, "get"))[1]["loss"]["since"] is None
    status, body = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert (status, body["code"]) == (409, "version_gone")
    assert config_path().read_bytes() == was and bots_missing.loss() == loss


async def test_a_write_that_fails_says_so_and_leaves_the_card(monkeypatch) -> None:
    from kiro_crew.config import config_put_back

    state = _State()
    await _lose(state)
    card = (await _call(state, "get"))[1]["loss"]

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(config_put_back, "put_back", full)
    status, body = await _call(state, "put-back", {"at": card["at"], "over": card["over"]})
    assert (status, body["code"]) == (500, "write_failed")
    assert str(config_path()) not in body["error"] and bots_missing.loss() is not None


async def test_an_edit_that_waits_for_review_counts_as_a_later_change(monkeypatch) -> None:
    state = _State()
    await _lose(state)
    before = (await _call(state, "get"))[1]["loss"]
    assert before["changed_since"] is False
    held = [True]
    real = config_put_back.loosening_provenance.leaf_pending
    monkeypatch.setattr(
        config_put_back.loosening_provenance, "leaf_pending", lambda leaf: held[0] or real(leaf)
    )
    waits = (await _call(state, "get"))[1]["loss"]
    assert waits["changed_since"] is True and waits["can_undo"] is False
    # Another edit in its place is not the one the owner was shown. It is the same settings in
    # other bytes, so only the part of ``over`` that names the waiting edit tells them apart.
    same = json.loads(config_path().read_bytes())
    config_path().write_text(json.dumps(same, indent=1), encoding="utf-8")
    was = config_path().read_bytes()
    for shown in (before, waits):
        status, body = await _call(state, "put-back", {"at": shown["at"], "over": shown["over"]})
        assert (status, body["code"]) == (409, "settings_changed")
        assert config_path().read_bytes() == was


async def test_an_answered_or_unknown_loss_is_refused() -> None:
    state = _State()
    await _lose(state)
    for verb in ("put-back", "undo", "keep"):
        status, body = await _call(state, verb, {"at": "2001-01-01T00:00:00+00:00", "over": "x"})
        assert (status, body["code"]) == (409, "not_open")


# ── who may ask ──


@pytest.fixture
def teammate(monkeypatch) -> str:
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(
        teammate_access, "is_shared_crew_teammate", lambda r: r.get("user") == "U_TEAMMATE"
    )
    return "U_TEAMMATE"


@pytest.mark.parametrize("verb", ["get", "put-back", "undo", "keep"])
@pytest.mark.parametrize(
    "headers",
    [
        {"X-Test-App": "some-app"},
        {PANE_RELAY_MARKER: "1"},
        {"X-Test-App": "owner-remote:g1", "X-Test-User": "owner-remote:g1"},
        {"X-Test-User": "U_TEAMMATE"},
        {"X-Test-User": "U0NONOWNER"},
    ],
    ids=["app token", "another crew's relay", "remote owner credential", "teammate", "guest"],
)
async def test_only_the_owner_on_this_computer_gets_an_answer(teammate, verb, headers) -> None:
    state = _State()
    await _lose(state)
    was, loss = config_path().read_bytes(), bots_missing.loss()
    assert loss is not None
    body = {"at": loss.at, "over": loss.now_version}
    status, answer = await _call(state, verb, body, headers=headers)
    assert (status, answer["code"]) == (403, "owner_only")
    assert config_path().read_bytes() == was and bots_missing.loss() == loss


async def test_an_agents_own_call_is_refused() -> None:
    @web.middleware
    async def internal(request, handler):
        request["internal_auth"] = True
        request["user"] = "local-app"
        return await handler(request)

    state = _State()
    await _lose(state)
    app = web.Application(middlewares=[internal])
    app["state"] = state
    app.router.add_post(f"{URL}/keep", routes.api_bots_missing_keep)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"{URL}/keep", json={"at": "x"})
        assert resp.status == 403
    assert bots_missing.loss() is not None


async def test_the_writes_sit_behind_the_csrf_barrier_and_no_tool_names_them() -> None:
    from kiro_crew.dashboard.token_auth_paths import is_csrf_exempt

    for verb in ("put-back", "undo", "keep"):
        assert not is_csrf_exempt(f"{URL}/{verb}", "POST")
    src = Path(routes.__file__).resolve().parents[2]
    named = {
        file.relative_to(src).as_posix()
        for file in src.rglob("*.py")
        if "bots-missing" in file.read_text(encoding="utf-8", errors="replace")
    }
    assert named == {
        "dashboard/handlers/bots_missing.py",
        "dashboard/route_access.py",
        "dashboard/routes/system.py",
        "notifications/config_loss_notes.py",
        "shared_crew/teammate_rules.py",
    }


async def test_what_was_done_is_in_the_audit_log(quiet_sel) -> None:
    state = _State()
    await _lose(state)
    card = (await _call(state, "get"))[1]["loss"]
    await _call(state, "keep", {"at": card["at"]})
    text = str(quiet_sel.return_value.mock_calls)
    assert "security.bots_missing.keep" in text and "Rosa" not in text
