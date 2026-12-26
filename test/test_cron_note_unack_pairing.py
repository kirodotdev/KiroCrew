"""Unacking a cron note takes back only the acked item its cron ack added.

``POST /api/crons/<id>/ack`` appends the note's summary to the job's
``acked_items`` (what the next run is told not to repeat) and marks the note
read. ``POST /api/notifications/unack`` removed the job's newest item for ANY
cron note, on every call: a note read from the bell added nothing, so its
unack deleted an acknowledgement recorded elsewhere (Slack), and a repeated
unack emptied the list.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from handlers_messaging_coverage_helpers import _payload, _Req, _run, _state

import kiro_crew.dashboard.handlers.messaging as messaging
from kiro_crew.cron import CronService, CronStoreBusy
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.dashboard.cron_note_ack import (
    CRON_ACK_ITEM_KEY,
    cron_item_pending,
    mark_cron_item_recorded,
    recorded_cron_item,
)
from kiro_crew.dashboard.handlers.cron import api_cron_ack
from kiro_crew.notifications.bus import NotificationBus, NotificationPayload
from kiro_crew.testing.wait import async_wait_until, await_until


def _cron_note(**extra: Any) -> dict[str, Any]:
    return {"ts": "1", "kind": "cron", "job_id": "j1", **extra}


def _record(ack_id: str = "a1", **extra: Any) -> dict[str, Any]:
    return {CRON_ACK_ITEM_KEY: {"job_id": "j1", "ack_id": ack_id, **extra}}


def _unack(state: Any) -> dict[str, Any]:
    return _payload(_run(messaging.api_notification_unack, _Req(state, {"ts": "1"})))


def _unack_state(note: dict[str, Any], unack: AsyncMock | None = None) -> Any:
    state = _state(
        _notification_log=[note],
        unack_notification=AsyncMock(return_value=True),
        _rewrite_notifications_async=AsyncMock(return_value=True),
    )
    state.crons.unack_job_async = unack or AsyncMock(return_value=True)
    # A real state holds no lock table until the first transition makes one;
    # the mock would otherwise hand back an attribute of its own.
    state._cron_note_ack_locks = None
    return state


def test_unacking_a_note_read_from_the_bell_leaves_the_job_items_alone() -> None:
    state = _unack_state(_cron_note(acked=True))
    assert _unack(state)["ok"] is True
    state.crons.unack_job_async.assert_not_awaited()


def test_the_unack_names_the_exact_entry_and_runs_once() -> None:
    note = _cron_note(acked=True, **_record())
    state = _unack_state(note)
    assert _unack(state)["ok"] is True
    assert CRON_ACK_ITEM_KEY not in note
    _unack(state)
    _unack(state)
    state.crons.unack_job_async.assert_awaited_once_with("j1", "a1")


@pytest.mark.parametrize("error", [CronStoreBusy("busy"), PermissionError("in use")], ids=repr)
def test_a_store_that_cannot_be_written_keeps_the_record_for_the_next_unack(error) -> None:
    note = _cron_note(acked=True, **_record())
    state = _unack_state(note, AsyncMock(side_effect=error))
    on_disk: list[Any] = []

    async def _saved(_ts: str) -> bool:
        on_disk.append(dict(note[CRON_ACK_ITEM_KEY]))
        return True

    state.unack_notification = AsyncMock(side_effect=_saved)
    assert _unack(state)["ok"] is True
    assert recorded_cron_item(state, "1") == ("j1", "a1")
    # The note's own write carried it, as pending, so a restart loses nothing either.
    assert on_disk == [_record(pending="unack")[CRON_ACK_ITEM_KEY]]
    state._rewrite_notifications_async.assert_not_awaited()

    state.crons.unack_job_async = AsyncMock(return_value=True)
    _unack(state)
    state.crons.unack_job_async.assert_awaited_once_with("j1", "a1")
    assert CRON_ACK_ITEM_KEY not in note
    state._rewrite_notifications_async.assert_awaited_once()


@pytest.mark.parametrize(
    "before",
    [_record(), _record(pending="ack"), _record(pending="unack")],
    ids=["none", "ack", "unack"],
)
def test_an_unack_that_cannot_be_saved_keeps_the_entry_and_its_record(before) -> None:
    note = _cron_note(acked=True, **before)
    state = _unack_state(note)
    state.unack_notification = AsyncMock(return_value=False)
    assert _unack(state)["code"] == "persist_failed"
    state.crons.unack_job_async.assert_not_awaited()
    assert note == _cron_note(acked=True, **before)


def test_a_record_naming_another_job_is_not_honoured() -> None:
    state = _state(
        _notification_log=[_cron_note(**{CRON_ACK_ITEM_KEY: {"job_id": "other", "ack_id": "a1"}})]
    )
    assert recorded_cron_item(state, "1") is None


def test_a_record_of_the_wrong_shape_is_not_honoured() -> None:
    shapes = ("j1", ["j1", "x"], {"job_id": "j1"}, {"job_id": "j1", "ack_id": 3})
    for record in (*shapes, {"job_id": "j1", "ack_id": ""}, {"job_id": "j1", "item": "x"}):
        state = _state(_notification_log=[_cron_note(**{CRON_ACK_ITEM_KEY: record})])
        assert recorded_cron_item(state, "1") is None


def test_the_record_is_not_set_for_a_note_of_another_job() -> None:
    note = _cron_note()
    state = _state(_notification_log=[note])
    assert mark_cron_item_recorded(state, "1", "other", "a1", pending="") is False
    assert CRON_ACK_ITEM_KEY not in note


def test_a_pushed_note_starts_with_no_record() -> None:
    notes: list[dict[str, Any]] = []
    NotificationBus(sink=notes.append).push(
        NotificationPayload(
            source="system",
            channel="system.cron",
            title="Run",
            body="",
            meta={"job_id": "j1", CRON_ACK_ITEM_KEY: {"job_id": "j1", "ack_id": "x"}},
        )
    )
    assert CRON_ACK_ITEM_KEY not in notes[0]


# -- the store removes the entry its ack added, by id ----------------------------- #


def _items(svc: CronService, job_id: str) -> list[str]:
    return [j.acked_items for j in svc._jobs if j.id == job_id][0]


def test_the_store_removes_the_named_entry_and_keeps_a_later_one(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    svc.ack_job(job.id, "from the dashboard", "dash-1")
    svc.ack_job(job.id, "from slack")

    assert svc.unack_job(job.id, "dash-1") is True
    assert svc.unack_job(job.id, "dash-1") is False
    assert _items(CronService(base_dir=tmp_path), job.id) == ["from slack"]


def test_the_store_keeps_one_entry_per_id(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    assert svc.ack_job(job.id, "seen", "dash-1") is True
    assert svc.ack_job(job.id, "seen", "dash-1") is True
    assert _items(svc, job.id) == ["seen"]
    # Taken back, the same id adds its entry again.
    svc.unack_job(job.id, "dash-1")
    assert svc.ack_job(job.id, "seen", "dash-1") is True
    assert _items(CronService(base_dir=tmp_path), job.id) == ["seen"]


def test_an_entry_aged_out_does_not_take_a_later_equal_summary(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    svc.ack_job(job.id, "no new items", "old")
    for n in range(20):
        svc.ack_job(job.id, f"run {n}", f"r{n}")
    svc.ack_job(job.id, "no new items", "new")

    assert svc.unack_job(job.id, "old") is False
    assert _items(svc, job.id)[-1] == "no new items"
    assert svc.unack_job(job.id, "new") is True
    assert "no new items" not in _items(CronService(base_dir=tmp_path), job.id)


def test_ids_that_do_not_line_up_name_no_entry(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    svc.ack_job(job.id, "first", "a1")
    svc.ack_job(job.id, "second", "a2")
    held = [j for j in svc._jobs if j.id == job.id][0]
    held.acked_items.append("added by a writer that kept no id")

    assert svc.unack_job(job.id, "a2") is False
    assert len(_items(svc, job.id)) == 3


def test_items_changed_without_the_ids_leave_the_ids_naming_no_entry(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    for n in range(20):
        svc.ack_job(job.id, f"run {n}", f"r{n}")
    held = [j for j in svc._jobs if j.id == job.id][0]
    # What an older build does: append and trim the items, keep the ids as is.
    held.acked_items = [*held.acked_items, "from an older gateway"][-20:]
    svc._save()

    reloaded = CronService(base_dir=tmp_path)
    assert reloaded.unack_job(job.id, "r1") is False
    assert _items(reloaded, job.id)[0] == "run 1"


def test_a_summary_ending_in_half_an_emoji_acks_and_unacks(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    # What `body.slice(0, 200)` leaves when character 200 starts an emoji.
    cut = "x" * 199 + "\ud83d"

    assert svc.ack_job(job.id, cut, "a1") is True
    reloaded = CronService(base_dir=tmp_path)
    assert reloaded.unack_job(job.id, "a1") is True
    assert _items(CronService(base_dir=tmp_path), job.id) == []


@pytest.mark.xfail(strict=True, reason="equal summaries keep the digest matching")
def test_an_older_rewrite_of_identical_summaries_invalidates_the_ids(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    for n in range(20):
        svc.ack_job(job.id, "no new items", f"r{n}")
    held = [j for j in svc._jobs if j.id == job.id][0]
    held.acked_items = [*held.acked_items, "no new items"][-20:]
    svc._save()

    reloaded = CronService(base_dir=tmp_path)
    reloaded.unack_job(job.id, "r0")
    assert len(_items(reloaded, job.id)) == 20


@pytest.mark.parametrize("stored", [None, "a1", [1, 2], {"a": 1}, ["a1", None]])
def test_malformed_stored_ids_load_as_none_and_the_store_still_saves(tmp_path, stored) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    svc.ack_job(job.id, "seen", "a1")
    path = tmp_path / _CRONS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["jobs"][0]["acked_item_ids"] = stored
    path.write_text(json.dumps(doc), encoding="utf-8")

    reloaded = CronService(base_dir=tmp_path)
    assert [j.acked_item_ids for j in reloaded._jobs] == [[]]
    assert reloaded.unack_job(job.id, "a1") is False
    assert reloaded.ack_job(job.id, "seen again", "a2") is True
    assert _items(CronService(base_dir=tmp_path), job.id) == ["seen", "seen again"]


def test_the_store_still_removes_the_newest_without_an_id(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    svc.ack_job(job.id, "first")
    svc.ack_job(job.id, "second")

    assert svc.unack_job(job.id) is True
    assert _items(svc, job.id) == ["first"]


# -- the cron ack route ----------------------------------------------------------- #

_TS = "2026-05-13T00:00:00Z"


def _cron_app(
    note: dict[str, Any], ack: Any, notes: list[dict[str, Any]] | None = None
) -> web.Application:
    log = [note] if notes is None else notes

    def reads(acked: bool) -> AsyncMock:
        def mark(ts: str) -> bool:
            return any(n["ts"] == ts and not n.update(acked=acked) for n in log)

        return AsyncMock(side_effect=mark)

    app = web.Application()
    app["state"] = SimpleNamespace(
        crons=SimpleNamespace(ack_job_async=ack),
        push_refresh=MagicMock(),
        ack_notification=reads(True),
        unack_notification=reads(False),
        _rewrite_notifications_async=AsyncMock(return_value=True),
        _notification_log=log,
    )
    app.router.add_route("*", "/api/crons/{job_id}/ack", api_cron_ack)
    return as_owner(app)


@pytest.mark.asyncio
async def test_the_cron_ack_route_records_the_entry_id_and_no_summary_text() -> None:
    note = _cron_note(ts=_TS)
    ack = AsyncMock(return_value=True)
    app = _cron_app(note, ack)

    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/crons/j1/ack", json={"summary": "token sk-live-123", "ts": _TS}
        )

    assert response.status == 200
    record = note[CRON_ACK_ITEM_KEY]
    assert set(record) == {"job_id", "ack_id"} and record["job_id"] == "j1"
    ack.assert_awaited_once_with("j1", "token sk-live-123", record["ack_id"], pending=ANY)
    assert "sk-live-123" not in json.dumps(note)


async def _press(
    app: web.Application, job_id: str = "j1", ts: str = _TS, summary: str = "seen"
) -> tuple[int, dict[str, Any]]:
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            f"/api/crons/{job_id}/ack", json={"summary": summary, "ts": ts}
        )
        text = await response.text()
        return response.status, json.loads(text) if text.startswith("{") else {}


@pytest.mark.asyncio
async def test_a_cron_ack_saves_a_pending_record_then_the_job_then_the_read_mark() -> None:
    note = _cron_note(ts=_TS, acked=False)
    steps: list[tuple[str, bool, str]] = []

    def step(name: str, answer: bool = True) -> AsyncMock:
        def seen(*_args: Any, **_kwargs: Any) -> bool:
            if name == "read":
                note["acked"] = True
            steps.append((name, note["acked"], note[CRON_ACK_ITEM_KEY].get("pending", "")))
            return answer

        return AsyncMock(side_effect=seen)

    app = _cron_app(note, step("job"))
    app["state"]._rewrite_notifications_async = step("record")
    app["state"].ack_notification = step("read")

    assert await _press(app) == (200, {"ok": True})

    # Stopped after any of these, the note says "Acknowledged" only once the job holds it.
    assert steps == [("record", False, "ack"), ("job", False, "ack"), ("read", True, "")]


@pytest.mark.asyncio
async def test_a_cron_ack_whose_record_cannot_be_saved_leaves_the_job_alone() -> None:
    note = _cron_note(ts=_TS)
    ack = AsyncMock(return_value=True)
    app = _cron_app(note, ack)
    app["state"]._rewrite_notifications_async = AsyncMock(return_value=False)

    status, body = await _press(app)

    assert (status, body["code"]) == (500, "persist_failed")
    ack.assert_not_awaited()
    app["state"].ack_notification.assert_not_awaited()
    assert note == _cron_note(ts=_TS)


@pytest.mark.asyncio
@pytest.mark.parametrize("acked", [False, True], ids=["unread", "read"])
@pytest.mark.parametrize("before", [{}, _record("a1", pending="ack")], ids=["new", "pending"])
@pytest.mark.parametrize(
    "job, status, code",
    [
        ({"return_value": False}, 200, "job_not_found"),
        ({"side_effect": CronStoreBusy("busy")}, 409, None),
        ({"side_effect": OSError("disk")}, 500, None),
    ],
    ids=["gone", "busy", "unwritable"],
)
async def test_a_cron_ack_the_job_refuses_leaves_the_note_as_it_was_for_a_retry(
    job, status, code, before, acked
) -> None:
    note = _cron_note(ts=_TS, acked=acked, **before)
    app = _cron_app(note, AsyncMock(**job))
    state = app["state"]

    answered, body = await _press(app)

    assert answered == status
    if code:
        assert body["code"] == code
    state.ack_notification.assert_not_awaited()
    assert note["acked"] is acked and cron_item_pending(state, _TS)

    # The retry sends the same id, so an entry a failed write did save is not doubled.
    first = note[CRON_ACK_ITEM_KEY]["ack_id"]
    app = _cron_app(note, AsyncMock(return_value=True))
    assert await _press(app) == (200, {"ok": True})
    assert app["state"].crons.ack_job_async.await_args.args[2] == first
    assert note["acked"] is True and not cron_item_pending(app["state"], _TS)


@pytest.mark.asyncio
async def test_a_settled_cron_ack_sent_again_does_not_touch_the_job(tmp_path) -> None:
    # Its entry aged out of the job's last 20, so adding it again would push out a newer one.
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    note = _cron_note(ts=_TS, job_id=job.id)
    ack = AsyncMock(side_effect=svc.ack_job)
    app = _cron_app(note, ack)
    assert await _press(app, job.id) == (200, {"ok": True})
    for n in range(20):
        svc.ack_job(job.id, f"run {n}", f"r{n}")

    app = _cron_app(note, ack)
    assert await _press(app, job.id) == (200, {"ok": True})

    ack.assert_awaited_once()
    assert _items(CronService(base_dir=tmp_path), job.id) == [f"run {n}" for n in range(20)]


@pytest.mark.asyncio
async def test_a_read_mark_that_could_not_be_saved_is_all_the_next_press_saves() -> None:
    note = _cron_note(ts=_TS, acked=False)
    ack = AsyncMock(return_value=True)
    app = _cron_app(note, ack)
    app["state"].ack_notification = AsyncMock(return_value=False)
    status, body = await _press(app)
    # "Acknowledged" would be false: the note stays unread, here and on every other device.
    assert (status, body["code"]) == (500, "persist_failed")
    assert note["acked"] is False

    app = _cron_app(note, ack)
    assert await _press(app) == (200, {"ok": True})
    ack.assert_awaited_once()
    assert note["acked"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("newer", [0, 1, 20], ids=["next", "newer", "aged-out"])
async def test_an_ack_cut_short_after_the_job_saved_it_is_added_once(
    tmp_path, newer, monkeypatch
) -> None:
    monkeypatch.setattr("kiro_crew.notifications.inbox.enabled", lambda: True)
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    notes = [_cron_note(ts=str(n), job_id=job.id) for n in range(newer)]
    note = _cron_note(ts=_TS, job_id=job.id)
    notes.append(note)
    app = _cron_app(note, svc.ack_job_async, notes=notes)
    app["state"].ack_notification = AsyncMock(side_effect=OSError("the gateway stopped"))
    assert (await _press(app, job.id))[0] == 500
    # What the disk held then: the entry on the job, and the note not saved as settled.
    note[CRON_ACK_ITEM_KEY]["pending"] = "ack"

    svc = CronService(base_dir=tmp_path)
    app = _cron_app(note, svc.ack_job_async, notes=notes)
    for n in range(newer):
        assert await _press(app, job.id, ts=str(n), summary=f"run {n}") == (200, {"ok": True})
    before = _items(CronService(base_dir=tmp_path), job.id)
    assert await _press(app, job.id) == (200, {"ok": True})

    assert _items(CronService(base_dir=tmp_path), job.id) == before
    assert before == (["seen"] + [f"run {n}" for n in range(newer)])[-20:]
    assert not cron_item_pending(app["state"], _TS)

    # Settled, its receipt goes with the next ack: the job keeps no history of them.
    notes.append(_cron_note(ts="last", job_id=job.id))
    assert await _press(app, job.id, ts="last") == (200, {"ok": True})
    (saved,) = CronService(base_dir=tmp_path).list_jobs()
    assert saved.ack_receipts == [notes[-1][CRON_ACK_ITEM_KEY]["ack_id"]]


@pytest.mark.asyncio
async def test_with_the_setting_off_the_job_keeps_no_receipt(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    app = _cron_app(_cron_note(ts=_TS, job_id=job.id), svc.ack_job_async)
    assert await _press(app, job.id) == (200, {"ok": True})
    assert _items(CronService(base_dir=tmp_path), job.id) == ["seen"]
    assert "ack_receipts" not in (tmp_path / _CRONS_FILE).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_receipt_stays_until_the_read_mark_is_saved(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.notifications.inbox.enabled", lambda: True)
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    record = {CRON_ACK_ITEM_KEY: {"job_id": job.id, "ack_id": "a2", "pending": "ack"}}
    first = _cron_note(ts=_TS, job_id=job.id, acked=False)
    retried = _cron_note(ts="2", job_id=job.id, acked=False, **record)
    app = _cron_app(first, svc.ack_job_async, notes=[first, retried])
    # The job took the first ack, and its note is settled in memory but not on disk.
    app["state"].ack_notification = AsyncMock(return_value=False)
    assert (await _press(app, job.id))[0] == 500

    assert (await _press(app, job.id, ts="2"))[0] == 500

    (saved,) = CronService(base_dir=tmp_path).list_jobs()
    assert saved.ack_receipts == [first[CRON_ACK_ITEM_KEY]["ack_id"], "a2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [True, False], ids=["still-held", "taken-back"])
async def test_an_ack_after_an_unack_cut_short_is_a_new_one(tmp_path, held) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="digest", message="m", every_secs=3600)
    if held:
        svc.ack_job(job.id, "seen", "a1", pending=lambda _id: True)
    for n in range(3):
        svc.ack_job(job.id, f"run {n}", f"r{n}")
    note = _cron_note(ts=_TS, job_id=job.id)
    note[CRON_ACK_ITEM_KEY] = {"job_id": job.id, "ack_id": "a1", "pending": "unack"}
    app = _cron_app(note, svc.ack_job_async)
    app["state"].crons.unack_job_async = svc.unack_job_async

    assert await _press(app, job.id) == (200, {"ok": True})

    items = ["run 0", "run 1", "run 2", "seen"]
    assert _items(CronService(base_dir=tmp_path), job.id) == items
    assert recorded_cron_item(app["state"], _TS) != (job.id, "a1")


@pytest.mark.asyncio
async def test_an_ack_that_cannot_finish_the_unack_first_is_refused() -> None:
    note = _cron_note(ts=_TS, acked=False, **_record(pending="unack"))
    ack = AsyncMock(return_value=True)
    app = _cron_app(note, ack)
    app["state"].crons.unack_job_async = AsyncMock(side_effect=CronStoreBusy("busy"))

    assert (await _press(app))[0] == 409

    ack.assert_not_awaited()
    assert note == _cron_note(ts=_TS, acked=False, **_record(pending="unack"))


def test_an_unack_with_a_non_string_ts_answers_as_before() -> None:
    state = _unack_state(_cron_note(acked=True, **_record()))
    result = _payload(_run(messaging.api_notification_unack, _Req(state, {"ts": ["1"]})))
    assert result == {"ok": True}
    state.crons.unack_job_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cron_ack_with_a_non_string_ts_answers_as_before() -> None:
    note = _cron_note(ts=_TS)
    ack = AsyncMock(return_value=True)
    app = _cron_app(note, ack)

    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/crons/j1/ack", json={"summary": "seen", "ts": [_TS]})

    assert response.status == 200
    assert CRON_ACK_ITEM_KEY not in note


@pytest.mark.asyncio
async def test_overlapping_cron_acks_add_one_entry() -> None:
    note = _cron_note(ts=_TS)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_ack(*_args: Any, **_kwargs: Any) -> bool:
        entered.set()
        await await_until(release, what="the test releasing the first store write")
        return True

    ack = AsyncMock(side_effect=slow_ack)
    app = _cron_app(note, ack)
    state = app["state"]
    body = {"summary": "seen", "ts": _TS}

    async with TestClient(TestServer(app)) as client:
        first = asyncio.ensure_future(client.post("/api/crons/j1/ack", json=body))
        await await_until(entered, what="the first ack reaching the store")
        second = asyncio.ensure_future(client.post("/api/crons/j1/ack", json=body))
        # Hold the first store write until the second request waits on the note.
        await async_wait_until(
            lambda: state._cron_note_ack_locks[_TS][1] == 2,
            describe=lambda: state._cron_note_ack_locks,
        )
        release.set()
        responses = await await_until(asyncio.gather(first, second), what="both acks")

    assert [r.status for r in responses] == [200, 200]
    ack.assert_awaited_once()
    assert state._cron_note_ack_locks == {}
