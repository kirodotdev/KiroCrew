"""All chats presses and the settings around them: what each one refuses, saves and answers.

The owners: ``dashboard/mode_scope.py`` (the All chats press), ``dashboard/yolo_migration.py``
(the old YOLO's move to Trust), ``dashboard/file_api/dashboard_config.py`` (the
Settings save of ``dashboard.default_approval_mode``) and ``config/validation.py``
(the load check of the stored value). Collaborators outside them are doubles.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_chat_yolo import SESSION, _slot, home  # noqa: F401 -- home is a fixture
from test_dashboard_files_coverage import (  # noqa: F401 -- fixtures are requested by name
    cfg_file,
    config_client_app,
    mock_sel,
)

from kiro_crew import approval_mode_policy, kept_grants
from kiro_crew.dashboard import chat_handlers, chat_yolo, mode_scope, yolo_migration


def _body(resp: web.Response) -> dict:
    return json.loads(resp.text)


class _Req(dict):
    def __init__(self, state, body):
        super().__init__()
        self.headers: dict = {}
        self.app = {"state": state}
        self.body = body


@pytest.fixture
def press(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The owner's All chats request, read as its body; writes and drops are recorded."""

    async def _read(request):
        return request.body, None

    monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
    monkeypatch.setattr(chat_handlers, "read_bounded_json", _read)
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_OFF)
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
    seen = SimpleNamespace(defaults=[], cancels=[], written=True)

    async def _write_default(mode, **kw):
        seen.defaults.append(mode)
        seen.expected = kw.get("expected")
        return seen.written

    monkeypatch.setattr(mode_scope, "_write_default", _write_default)
    monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=0))
    monkeypatch.setattr(
        yolo_migration, "cancel", lambda *_a, **_k: seen.cancels.append(True) or True
    )
    import kiro_crew.sel as sel_module

    monkeypatch.setattr(sel_module, "sel", MagicMock())
    return seen


class TestAnOverlayOwnsAllChats:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["off", "trust"])
    async def test_a_press_is_refused_before_anything_is_cancelled_or_written(
        self,
        press: SimpleNamespace,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        (tmp_path / "config.local.json").write_text(
            json.dumps({"dashboard": {"default_approval_mode": "normal_all_chats"}}),
            encoding="utf-8",
        )
        state = SimpleNamespace(_slots={})
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": mode}))
        assert resp.status == 409 and _body(resp)["code"] == "all_chats_overlay_owned"
        assert _body(resp)["error"]
        assert press.cancels == [] and press.defaults == []
        mode_scope.apply_all_chats.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("overlay", [{"default_approval_mode": "trust"}, {}])
    async def test_the_settings_read_says_whether_the_overlay_sets_the_default(
        self,
        config_client_app: web.Application,  # noqa: F811 -- the imported fixture
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        overlay: dict,
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        (tmp_path / "config.local.json").write_text(
            json.dumps({"dashboard": overlay}), encoding="utf-8"
        )
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.get("/api/dashboard/config")
            assert resp.status == 200
            assert (await resp.json())["default_approval_mode_pinned"] is bool(overlay)


class TestTheAnswerSaysWhetherTheDefaultIsSaved:
    @pytest.mark.asyncio
    async def test_an_off_whose_directory_sync_was_refused_says_not_saved(
        self, press: SimpleNamespace
    ) -> None:
        press.written = False
        notes: list[str] = []
        state = SimpleNamespace(_slots={}, notify=lambda _k, _t, body: notes.append(body))
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "off"}))
        assert resp.status == 200
        assert _body(resp) == {
            "ok": True,
            "mode": "off",
            "applied": 0,
            "later": 0,
            "saved": False,
        }
        assert notes == [kept_grants.NOT_SAVED]

    @pytest.mark.asyncio
    async def test_a_durable_mode_press_says_saved(self, press: SimpleNamespace) -> None:
        state = SimpleNamespace(_slots={})
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "normal"}))
        assert resp.status == 200 and _body(resp)["saved"] is True


class TestTheMoveRecordFallbackRemoval:
    def test_a_removal_whose_directory_sync_was_refused_stays_unsaved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        assert yolo_migration.mark("test") is True
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)

        def _refused(_directory, **_k):
            raise OSError("sync refused")

        monkeypatch.setattr(kept_grants, "_sync_dir", _refused)
        # The move ran; its "done" write fails and the fallback removes the record.
        assert yolo_migration._write(False, True) is False
        assert not (kept_grants.kept_dir() / yolo_migration.RECORD).exists()
        # The removal is not durable yet: a later cancel tries the drop again.
        assert yolo_migration.cancel() is False

    def test_a_synced_removal_counts_as_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        assert yolo_migration.mark("test") is True
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "_sync_dir", lambda *_a, **_k: None)
        assert yolo_migration._write(False, True) is False
        assert yolo_migration.cancel() is True


class TestALegacyNormalLoadsQuietly:
    def test_a_stored_bare_normal_logs_no_enum_violation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        (tmp_path / "config.json").write_text(
            json.dumps({"dashboard": {"default_approval_mode": "normal"}}), encoding="utf-8"
        )
        with caplog.at_level(logging.WARNING):
            cfg = KiroCrewConfig.load()
        assert cfg.dashboard.default_approval_mode == "off"
        assert not [r for r in caplog.records if "default_approval_mode" in r.getMessage()]


class TestASettingsSaveOfTheDefaultDropsTheOldYoloMove:
    @pytest.mark.asyncio
    async def test_a_put_of_off_drops_a_pending_move(
        self, home: Path, config_client_app: web.Application  # noqa: F811
    ) -> None:
        assert yolo_migration.mark("test") is True
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json={"default_approval_mode": "off"})
            assert resp.status == 200
        assert yolo_migration.pending() is False
        state = SimpleNamespace(_slots={}, _chat_trust_restored=True)
        assert await yolo_migration.apply_pending(state) is False

    @pytest.mark.asyncio
    async def test_a_put_whose_drop_the_disk_refused_writes_nothing(
        self,
        home: Path,  # noqa: F811
        cfg_file: Path,  # noqa: F811
        config_client_app: web.Application,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(yolo_migration, "cancel", lambda *_a, **_k: False)
        async with TestClient(TestServer(config_client_app)) as client:
            resp = await client.put("/api/dashboard/config", json={"default_approval_mode": "off"})
            assert resp.status == 503
            assert (await resp.json())["code"] == mode_scope.NOT_SAVED_CODE
        saved = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert "default_approval_mode" not in (saved.get("dashboard") or {})


class TestAPressClaimDropsOffTheLoop:
    @pytest.mark.asyncio
    async def test_the_loop_runs_while_the_drop_waits_and_a_pick_meanwhile_wins(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart

        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a}, push_slots_update=lambda: None)
        released = threading.Event()
        waited: list[bool] = []
        drops: list[str] = []

        def _drop(_state, key, keep=(), still=None):
            drops.append(key)
            if still is not None:
                # The press's claim: held until the loop ran the pick below.
                waited.append(released.wait(timeout=5))

        written: list[str] = []

        async def _apply(state, *, mode, slot, **_kw):
            written.append(slot.key)
            return web.json_response({"ok": True})

        monkeypatch.setattr(chat_trust_restart, "drop_proposals", _drop)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)

        async def _pick_meanwhile() -> None:
            mode_scope.begin_pick(state, a)
            released.set()

        applied, _ = await asyncio.wait_for(
            asyncio.gather(
                mode_scope.apply_all_chats(state, "normal", plan=[(a, 0)]), _pick_meanwhile()
            ),
            timeout=30,
        )
        assert waited == [True]
        # The pick began while the drop waited: it is newer, so the press skips the chat.
        assert applied == 0 and written == []


class TestAPressFromAStalePicker:
    @pytest.mark.asyncio
    async def test_a_press_that_read_another_mode_applies_nothing(
        self, press: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mode_scope, "_all_chats_now", lambda: "trust")
        state = SimpleNamespace(_slots={})
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "off", "shown": "off"}))
        assert resp.status == 409
        assert _body(resp)["code"] == "all_chats_changed" and _body(resp)["mode"] == "trust"
        assert press.cancels == [] and press.defaults == []

    @pytest.mark.asyncio
    async def test_a_press_that_read_the_current_mode_goes_on(
        self, press: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mode_scope, "_all_chats_now", lambda: "trust")
        state = SimpleNamespace(_slots={})
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "off", "shown": "trust"}))
        assert resp.status == 200 and press.defaults == ["off"]


def test_a_claim_drop_that_no_longer_follows_keeps_newer_entries() -> None:
    from kiro_crew.dashboard import chat_trust_restart

    writer = chat_trust_restart._Writer()
    newer = object()
    slot = _slot(SESSION)
    writer.proposed[slot.key] = newer  # type: ignore[assignment]
    state = SimpleNamespace(_slots={slot.key: slot})
    setattr(state, chat_trust_restart._WRITER_ATTR, writer)
    session = mode_scope._session_of(slot)
    # Asked under the record lock: a press that has lost the chat to a newer pick drops nothing.
    chat_trust_restart.drop_proposals(state, session, still=lambda: False)
    assert writer.proposed == {slot.key: newer}
    chat_trust_restart.drop_proposals(state, session, still=lambda: True)
    assert writer.proposed == {}


@pytest.mark.asyncio
async def test_the_pressed_chats_pick_count_is_read_before_the_overlay_read(
    press: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.config.loader as loader

    slot = _slot(SESSION)
    state = SimpleNamespace(_slots={slot.key: slot})
    session = mode_scope._session_of(slot)

    def _overlay(*_key: str) -> bool:
        # A newer pick in the pressed chat while the press reads the overlay.
        gens = mode_scope._pick_gens(state)
        gens[session] = gens.get(session, 0) + 1
        return False

    seen: list[int | None] = []

    async def _press(_state, _mode, _pressed, pressed_seen, *_rest, arrived, **_order):
        assert arrived.get(session, 0) == pressed_seen
        seen.append(pressed_seen)
        return web.json_response({"ok": True})

    monkeypatch.setattr(loader, "overlay_pins", _overlay)
    monkeypatch.setattr(mode_scope, "_press_all_chats", _press)
    await mode_scope.api_all_chats_mode(_Req(state, {"mode": "trust", "slot": slot.key}))
    assert seen == [0]


@pytest.mark.asyncio
async def test_a_settings_save_after_the_check_refuses_the_press_at_the_write(
    press: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The press saw Trust, and a Settings save of Off lands before its write: the
    # write's own check under the config lock answers superseded.
    monkeypatch.setattr(mode_scope, "_all_chats_now", lambda: "trust")
    press.written = None
    state = SimpleNamespace(_slots={})
    resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "off", "shown": "trust"}))
    assert resp.status == 409 and _body(resp)["code"] == "all_chats_changed"
    assert press.expected == "trust"


@pytest.mark.parametrize(
    "stored, choice",
    [(None, "off"), ("normal", "off"), ("normal_all_chats", "normal"), ("trust", "trust")],
)
def test_the_write_check_reads_the_document_as_the_loader_does(stored, choice) -> None:
    data = {} if stored is None else {"dashboard": {"default_approval_mode": stored}}
    assert mode_scope._all_chats_in(data) == choice


@pytest.mark.asyncio
async def test_a_mode_press_changed_while_it_waited_saves_no_entry(
    press: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused before the save, so a crash before the answer has nothing to restore."""
    now = {"mode": "off"}
    saves: list[str] = []

    async def _plan(*_a, **_k):
        now["mode"] = "normal"  # another process wrote the default meanwhile
        return []

    async def _save(*_a, **_k):
        saves.append("saved")
        return True

    async def _record(_state, yolo_saved=True):
        pass

    monkeypatch.setattr(mode_scope, "_all_chats_now", lambda: now["mode"])
    monkeypatch.setattr(mode_scope, "all_chats_plan", _plan)
    monkeypatch.setattr(mode_scope, "save_widening", _save)
    monkeypatch.setattr(mode_scope, "record_or_notify", _record)
    state = SimpleNamespace(_slots={})
    resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "trust", "shown": "off"}))
    assert resp.status == 409
    assert (_body(resp)["code"], _body(resp)["mode"]) == ("all_chats_changed", "normal")
    assert saves == [] and press.defaults == []
    mode_scope.apply_all_chats.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_mode_press_superseded_at_the_write_drops_its_saved_entries(
    press: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    released: list[str] = []
    recorded: list[bool] = []

    async def _plan(*_a, **_k):
        return []

    async def _save(*_a, pick, **_k):
        pick._saved.append(lambda: released.append("released"))
        return True

    async def _record(_state, yolo_saved=True):
        recorded.append(bool(released))

    monkeypatch.setattr(mode_scope, "_all_chats_now", lambda: "off")
    monkeypatch.setattr(mode_scope, "all_chats_plan", _plan)
    monkeypatch.setattr(mode_scope, "save_widening", _save)
    monkeypatch.setattr(mode_scope, "record_or_notify", _record)
    press.written = None
    state = SimpleNamespace(_slots={})
    resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "trust", "shown": "off"}))
    assert resp.status == 409 and _body(resp)["code"] == "all_chats_changed"
    # The saved Trust entries are released and the record rewritten before the answer.
    assert released == ["released"] and recorded == [True]
    mode_scope.apply_all_chats.assert_not_awaited()
