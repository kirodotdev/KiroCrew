"""An admitted Shared Crew teammate's Crew-wide approval-mode writes.

The new-chat default (``PUT /api/dashboard/config``) and the All chats press
(``POST /api/chat/all-chats-mode``) are the machine owner's and an admitted teammate's:
the owner-only table has no row for them. Each write asks the teammate's admission
again under the config lock, the audit names them, and a drop of the old-YOLO move
whose default never landed is put back.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from teammate_caller import TEAMMATE_INVITE, enable_teammates, publish_teammate

from kiro_crew import kept_grants
from kiro_crew.dashboard import mode_scope, yolo_migration


class _Sel:
    def __init__(self) -> None:
        self.access: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []

    def log_api_access(self, **kw: Any) -> None:
        self.access.append(kw)

    def log_tool_invocation(self, **kw: Any) -> None:
        self.tools.append(kw)


@pytest.fixture
def sel(_floor_monkeypatch: pytest.MonkeyPatch) -> _Sel:
    import kiro_crew.sel as sel_mod

    recorder = _Sel()
    _floor_monkeypatch.setattr(sel_mod, "sel", lambda: recorder)
    return recorder


@pytest.fixture
def invites(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    """A live invite for the teammate ``publish_teammate`` names."""
    from kiro_crew.shared_crew import ssm_invites

    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {TEAMMATE_INVITE: {"secret_sha256": "x"}})
    return ssm_invites


@pytest.fixture
def config(tmp_path, monkeypatch) -> Any:
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    for target in (
        "kiro_crew.config.loader.config_path",
        "kiro_crew.config.loader_locations.config_path",
    ):
        monkeypatch.setattr(target, lambda: path)
    return path


@pytest.fixture
def pending_move(monkeypatch) -> None:
    """An old-YOLO move recorded and not run yet, on a disk that takes every write."""

    def commit(_rec, _kind, _body, **kw):
        kw["publish"]()
        return True

    monkeypatch.setattr(kept_grants, "boot_verdict", lambda: "")
    monkeypatch.setattr(kept_grants, "read_record", lambda *_a: {"apply": True, "notice": False})
    monkeypatch.setattr(kept_grants, "commit_then_publish", commit)
    for name, value in (("_cached", None), ("_pressed", False), ("_drop_unsaved", False)):
        monkeypatch.setattr(yolo_migration, name, value)


def _teammates_app(state: Any) -> web.Application:
    from kiro_crew.dashboard.handlers import files as files_mod

    @web.middleware
    async def _mw(request: web.Request, handler):
        publish_teammate(request)
        return await handler(request)

    app = web.Application(middlewares=[_mw])
    app["state"] = state
    app.router.add_put("/api/dashboard/config", files_mod.api_dashboard_config)
    app.router.add_post("/api/chat/all-chats-mode", mode_scope.api_all_chats_mode)
    return app


def _revoke_inside_the_config_lock(monkeypatch, invites) -> None:
    from kiro_crew.config import loader

    real = loader.update_config_locked

    def revoked_then_write(*args: Any, **kwargs: Any) -> Any:
        invites._cache.pop(TEAMMATE_INVITE, None)
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "update_config_locked", revoked_then_write)


async def _put_default(state: Any, mode: str) -> tuple[int, dict]:
    async with TestClient(TestServer(_teammates_app(state))) as client:
        resp = await client.put("/api/dashboard/config", json={"default_approval_mode": mode})
        return resp.status, await resp.json()


async def _press(state: Any, mode: str, monkeypatch) -> tuple[int, dict]:
    monkeypatch.setattr(mode_scope.chat_yolo, "scope", lambda: mode_scope.chat_yolo.SCOPE_OFF)
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *_a: False)
    async with TestClient(TestServer(_teammates_app(state))) as client:
        resp = await client.post("/api/chat/all-chats-mode", json={"mode": mode})
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_an_admitted_teammate_saves_the_new_chat_default_under_their_name(
    tmp_path, sel, invites, config
) -> None:
    state = _make_state(tmp_path)

    status, body = await _put_default(state, "trust")

    assert status == 200, body
    assert '"trust"' in config.read_text(encoding="utf-8")
    (audit,) = [a for a in sel.access if a["operation"] == "default_approval_mode:trust"]
    assert audit["caller"].startswith("dashboard:default_approval_mode:")
    assert audit["caller"] != "dashboard:default_approval_mode:teammate"


@pytest.mark.asyncio
async def test_a_teammates_save_revoked_at_the_write_changes_nothing_and_puts_the_move_back(
    tmp_path, monkeypatch, sel, invites, config, pending_move
) -> None:
    _revoke_inside_the_config_lock(monkeypatch, invites)
    state = _make_state(tmp_path)

    status, body = await _put_default(state, "trust")

    assert status == 403, body
    assert "default_approval_mode" not in config.read_text(encoding="utf-8")
    assert yolo_migration.pending() is True
    assert not [a for a in sel.access if str(a["operation"]).startswith("default_approval_mode")]


@pytest.mark.asyncio
async def test_a_removed_teammate_cannot_save_the_default_or_press(
    tmp_path, monkeypatch, sel, invites, config
) -> None:
    invites._cache.pop(TEAMMATE_INVITE)
    state = _make_state(tmp_path)

    assert (await _put_default(state, "trust"))[0] == 403
    assert (await _press(state, "trust", monkeypatch))[0] == 403
    assert "default_approval_mode" not in config.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_save_cancelled_while_its_worker_writes_still_lands_whole(
    tmp_path, monkeypatch, sel, invites, config, pending_move
) -> None:
    """Cancelled while the worker waits on the config file: the worker finishes, records
    the teammate's save, syncs the directory, the write is logged as landed, and the
    old-YOLO move stays dropped (the new default is newer)."""
    import threading

    from kiro_crew.config import loader
    from kiro_crew.dashboard.handlers import files as files_mod

    started, release, synced = threading.Event(), threading.Event(), []
    real = loader.update_config_locked

    def slow_write(*args: Any, **kwargs: Any) -> Any:
        started.set()
        if not release.wait(10):
            raise TimeoutError("the test never released the write")
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "update_config_locked", slow_write)
    monkeypatch.setattr(files_mod, "fsync_dir", lambda *_a, **_k: synced.append(True))

    async def cancelled_mid_write(request: web.Request) -> web.Response:
        task = asyncio.ensure_future(files_mod.api_dashboard_config(request))
        try:
            # The worker's entry, or the handler's own early answer, within 10 s.
            for _ in range(1000):
                if started.is_set() or task.done():
                    break
                await asyncio.sleep(0.01)
            assert started.is_set(), (await task) if task.done() else "the write never began"
            task.cancel()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        return web.json_response({"cancelled": True})

    app = _teammates_app(_make_state(tmp_path))
    app.router.add_put("/cancelled", cancelled_mid_write)
    async with TestClient(TestServer(app)) as client:
        resp = await client.put("/cancelled", json={"default_approval_mode": "trust"})
        assert (await resp.json()) == {"cancelled": True}

    assert '"trust"' in config.read_text(encoding="utf-8")
    assert synced == [True]
    assert [a for a in sel.access if a["operation"] == "default_approval_mode:trust"]
    (logged,) = [t for t in sel.tools if str(t.get("error", "")).startswith("request_cancelled")]
    assert (logged["outcome"], logged["error"]) == ("success", "request_cancelled")
    assert yolo_migration.pending() is False


@pytest.mark.asyncio
async def test_an_admitted_teammates_press_is_audited_under_their_name(
    tmp_path, monkeypatch, sel, invites, config
) -> None:
    state = _make_state(tmp_path)

    status, body = await _press(state, "off", monkeypatch)

    assert status == 200, body
    (audit,) = [a for a in sel.access if a["operation"] == "all_chats_mode:off"]
    assert audit["caller"].startswith("dashboard:all_chats:")
    assert audit["caller"] != "dashboard:all_chats"


@pytest.mark.asyncio
async def test_a_press_revoked_at_the_write_changes_nothing_and_puts_the_move_back(
    tmp_path, monkeypatch, sel, invites, config, pending_move
) -> None:
    _revoke_inside_the_config_lock(monkeypatch, invites)
    state = _make_state(tmp_path)

    status, body = await _press(state, "off", monkeypatch)

    assert status == 403, body
    assert "default_approval_mode" not in config.read_text(encoding="utf-8")
    assert yolo_migration.pending() is True
    assert not [a for a in sel.access if str(a["operation"]).startswith("all_chats_mode")]


def test_a_dropped_move_is_put_back_only_while_nothing_changed_since(pending_move) -> None:
    undo: list = []
    assert yolo_migration.cancel(undo) is True
    assert yolo_migration.pending() is False
    assert yolo_migration.restore(undo) is True
    assert yolo_migration.pending() is True

    undo = []
    assert yolo_migration.cancel(undo) is True
    assert yolo_migration.cancel() is True  # the owner's own press meanwhile
    assert yolo_migration.restore(undo) is None  # the newer change stands
    assert yolo_migration.pending() is False


def test_the_owner_only_table_still_has_no_row_for_either_write() -> None:
    """These rights rest on the table naming no row for them: a row added later would
    take them back without anyone noticing here."""
    from kiro_crew.shared_crew.teammate_rules import owner_rule_for, owner_rule_for_config_key

    assert owner_rule_for("POST", "/api/chat/all-chats-mode") is None
    assert owner_rule_for_config_key("dashboard.default_approval_mode") is None


@pytest.mark.asyncio
async def test_a_save_whose_drop_the_disk_refused_puts_the_move_back(
    tmp_path, monkeypatch, sel, invites, config, pending_move
) -> None:
    """A drop the disk refused may have half-landed: the save writes nothing and the
    move is written back, so a restart still runs it."""
    writes: list[bool] = []

    def commit(_rec, _kind, body, **kw):
        writes.append(body() is not None)
        if body() is None:
            return False  # the drop is refused
        kw["publish"]()
        return True

    monkeypatch.setattr(kept_grants, "commit_then_publish", commit)
    monkeypatch.setattr(kept_grants, "remove_record", lambda *_a: False)

    status, _ = await _put_default(_make_state(tmp_path), "trust")

    assert status == 503
    assert "default_approval_mode" not in config.read_text(encoding="utf-8")
    assert writes[-1] is True and yolo_migration.pending() is True


def test_a_boot_mark_a_drop_turned_away_is_recorded_when_that_write_never_lands(
    monkeypatch, pending_move
) -> None:
    """A drop marks the process pressed, so a boot mark meanwhile records nothing. When
    the write the drop was for never lands, the turned-away move is recorded then."""
    import kiro_crew.safety_override as so_mod

    audits: list[str] = []
    monkeypatch.setattr(kept_grants, "read_record", lambda *_a: {})
    monkeypatch.setattr(
        so_mod,
        "sel",
        lambda: type(
            "S", (), {"log_api_access": lambda _s, **kw: audits.append(kw["resources"])}
        )(),
    )
    undo: list = []
    assert yolo_migration.cancel(undo) is True
    assert yolo_migration.mark("boot") is False  # turned away while the drop stands
    assert yolo_migration.pending() is False

    assert yolo_migration.restore(undo) is True

    assert yolo_migration.pending() is True
    assert audits == ["migrated_to_trust_all_chats, source:boot"]


@pytest.mark.asyncio
async def test_a_press_keeps_the_fence_its_gate_read_when_access_ends_after_it(
    tmp_path, monkeypatch, sel, invites, config
) -> None:
    """The gate's admission read is the press's fence: a second read after the removal
    would answer None, the owner's no-fence, and the press would land."""
    reads: list[int] = []

    def admission_ended_after_the_gate(_request: Any) -> Any:
        reads.append(1)
        return (lambda: False) if len(reads) == 1 else None

    monkeypatch.setattr(mode_scope, "teammate_admission", admission_ended_after_the_gate)

    status, body = await _press(_make_state(tmp_path), "off", monkeypatch)

    assert status == 403, body
    assert body["code"] == "teammate_access_ended"
    assert "default_approval_mode" not in config.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_cancel_inside_the_put_back_still_releases_the_all_chats_lock(
    tmp_path, monkeypatch, sel, invites, config, pending_move
) -> None:
    """A save that never landed puts the move back under the All chats lock; a cancel
    landing in that put-back must not leave the lock held for every later press."""
    from kiro_crew.dashboard.handlers import files as files_mod

    _revoke_inside_the_config_lock(monkeypatch, invites)

    async def cancelled_restore(*_a: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(mode_scope, "_restore_move", cancelled_restore)
    state = _make_state(tmp_path)

    async def save_then_report(request: web.Request) -> web.Response:
        with pytest.raises(asyncio.CancelledError):
            await files_mod.api_dashboard_config(request)
        return web.json_response({"locked": mode_scope._all_chats_lock(state).locked()})

    app = _teammates_app(state)
    app.router.add_put("/save", save_then_report)
    async with TestClient(TestServer(app)) as client:
        resp = await client.put("/save", json={"default_approval_mode": "trust"})
        assert (await resp.json()) == {"locked": False}


# -- cancels, lost access and the audit at each step --------------------------------


@pytest.fixture
def stub_press(monkeypatch) -> Any:
    """A press whose writes are doubles: the default write asks the press's check."""
    from unittest.mock import AsyncMock

    from kiro_crew import approval_mode_policy
    from kiro_crew.dashboard import chat_handlers

    async def _read(request):
        return request.body, None

    monkeypatch.setattr(chat_handlers, "read_bounded_json", _read)
    monkeypatch.setattr(mode_scope.chat_yolo, "scope", lambda: mode_scope.chat_yolo.SCOPE_OFF)
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *_a: False)
    monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
    monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=0))
    monkeypatch.setattr(yolo_migration, "cancel", lambda *_a, **_k: True)
    gate, entered = asyncio.Event(), asyncio.Event()
    seen: dict[str, Any] = {"gate": gate, "entered": entered, "hold": False}

    async def _write_default(mode, **kw):
        entered.set()
        if seen["hold"]:
            await gate.wait()
        still = kw.get("still")
        return None if still is not None and not still() else True

    monkeypatch.setattr(mode_scope, "_write_default", _write_default)
    return seen


class _Req(dict):
    def __init__(self, state: Any, body: dict) -> None:
        super().__init__()
        self.headers: dict = {}
        self.app = {"state": state}
        self.body = body


@pytest.mark.asyncio
async def test_a_cancelled_press_still_reaches_its_chats(stub_press) -> None:
    """Cancelled while the default writes: the press finishes whole, chats included."""
    stub_press["hold"] = True
    state = type("S", (), {"_slots": {}})()
    task = asyncio.ensure_future(mode_scope.api_all_chats_mode(_Req(state, {"mode": "normal"})))
    # The press has begun: its default write is under way.
    await asyncio.wait_for(stub_press["entered"].wait(), timeout=10)
    task.cancel()
    stub_press["gate"].set()
    with pytest.raises(asyncio.CancelledError):
        await task
    mode_scope.apply_all_chats.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_press_refused_for_lost_access_stays_refused_when_they_are_back(
    monkeypatch, stub_press
) -> None:
    """The write's no is the answer: a re-admission before the press reads it neither
    turns the refusal into a commit nor sends the chats the press."""
    answers = iter([False, True, True, True])
    monkeypatch.setattr(mode_scope, "teammate_admission", lambda _r: lambda: next(answers))
    state = type("S", (), {"_slots": {}})()

    resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "off"}))

    assert resp.status == 403 and b"teammate_access_ended" in resp.body
    mode_scope.apply_all_chats.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_scoped_grant_clear_asks_the_fence_before_each_grant(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers as slot_approval  # its functions' globals

    ended: list[str] = []
    so = type("SO", (), {"deactivate_scope": lambda _s, scope: ended.append(scope)})()
    monkeypatch.setattr(slot_approval, "safety_override", lambda: so)
    monkeypatch.setattr(
        slot_approval, "sel", lambda: type("L", (), {"log_api_access": lambda *_a, **_k: None})()
    )
    slots = [type("Slot", (), {"_trust_scope": f"s{i}", "key": f"k{i}"})() for i in range(3)]
    answers = iter([True, False, True])

    await slot_approval._end_trust_scopes(slots, lambda label: label, lambda: next(answers))

    assert ended == ["s0"]


@pytest.mark.asyncio
async def test_a_save_cancelled_while_it_waits_behind_a_press_is_audited(
    tmp_path, sel, invites, config
) -> None:
    from kiro_crew.dashboard.handlers import files as files_mod

    state = _make_state(tmp_path)

    async def cancelled_in_the_queue(request: web.Request) -> web.Response:
        lock = mode_scope._all_chats_lock(state)
        async with lock:
            task = asyncio.ensure_future(files_mod.api_dashboard_config(request))
            for _ in range(1000):  # until the save waits in the lock's queue, within 10 s
                if lock._waiters or task.done():
                    break
                await asyncio.sleep(0.01)
            assert lock._waiters, "the save never queued behind the press"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        return web.json_response({"cancelled": True})

    app = _teammates_app(state)
    app.router.add_put("/queued", cancelled_in_the_queue)
    async with TestClient(TestServer(app)) as client:
        resp = await client.put("/queued", json={"default_approval_mode": "trust"})
        assert (await resp.json()) == {"cancelled": True}

    assert "default_approval_mode" not in config.read_text(encoding="utf-8")
    (row,) = [t for t in sel.tools if t.get("error") == "request_cancelled"]
    assert row["outcome"] == "failure"


@pytest.mark.asyncio
async def test_a_teammates_save_of_normal_is_audited_as_a_narrowing(
    tmp_path, sel, invites, config
) -> None:
    status, body = await _put_default(_make_state(tmp_path), "off")

    assert status == 200, body
    (audit,) = [a for a in sel.access if a["operation"] == "default_approval_mode:off"]
    assert audit["outcome"] == "disabled"


@pytest.mark.asyncio
async def test_a_move_put_back_after_the_boot_looked_still_runs_this_boot(
    monkeypatch, pending_move
) -> None:
    from unittest.mock import AsyncMock

    run = AsyncMock(return_value=True)
    monkeypatch.setattr(yolo_migration, "apply_pending", run)
    undo: list = []
    assert yolo_migration.cancel(undo) is True
    state = type("S", (), {"notify": lambda *_a: None})()

    await mode_scope._restore_move(state, undo)
    for _ in range(10):
        await asyncio.sleep(0)

    run.assert_awaited_once_with(state)
