"""The security-modes v2 routes and branches the behaviour tests do not reach.

The owners: ``dashboard/mode_scope.py`` (the owner gate, All chats, the YOLO
scope, a chat's own YOLO pick, Approve for me's switch-on, the banner's
dismiss), ``dashboard/chat_default_mode.py`` (a new chat started on Approve for
me), ``slack/channel_yolo.py`` and ``slack/handler_runtime/commands_yolo.py``
(Slack's ``/yolo`` and ``!yolo``), and ``dashboard/yolo_migration.py`` (the old
YOLO moved to Trust on all chats). Every collaborator outside the module under
test is a double; nothing reaches a network or a real gateway.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from slack_handler_coverage_helpers import (  # noqa: F401 -- fixtures are requested by name
    _clean_handler_state,
    _texts,
    owner_fixture,
    sessions_fixture,
    slack_fixture,
)
from test_chat_yolo import SESSION, _slot, home  # noqa: F401 -- home is a fixture

from kiro_crew import approval_mode_policy, kept_grants
from kiro_crew import safety_override as so
from kiro_crew.dashboard import (
    chat_default_mode,
    chat_handlers,
    chat_yolo,
    mode_scope,
    yolo_migration,
)
from kiro_crew.slack import channel_yolo
from kiro_crew.slack import handler as h


def _body(resp: web.Response) -> dict:
    return json.loads(resp.text)


class _Req(dict):
    """An aiohttp request double: its mapping, its headers and its app."""

    def __init__(self, state=None, body=None, headers=None, **flags):
        super().__init__(**flags)
        self.headers = headers or {}
        self.app = {"state": state}
        self.body = body


class TestTheOwnerGate:
    @pytest.mark.parametrize("shape", ["app", "internal", "secret", "pane", "not_owner"])
    def test_every_caller_but_the_owner_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, shape: str
    ) -> None:
        from kiro_crew.dashboard import instance_pane_marker
        from kiro_crew.dashboard.handlers import source_providers

        monkeypatch.setattr(
            source_providers, "is_host_owner_dashboard_request", lambda _r: shape != "not_owner"
        )
        monkeypatch.setattr(instance_pane_marker, "relayed_by_pane", lambda _r: shape == "pane")
        flags = {"app": "an-app"} if shape == "app" else {}
        if shape == "internal":
            flags["internal_auth"] = True
        headers = {"X-Internal-Secret": "x"} if shape == "secret" else {}
        resp = mode_scope._owner_only(_Req(headers=headers, **flags), "the_code")
        assert resp is not None and resp.status == 403
        assert _body(resp)["code"] == "the_code"

    def test_the_owners_own_dashboard_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew.dashboard import instance_pane_marker
        from kiro_crew.dashboard.handlers import source_providers

        monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: True)
        monkeypatch.setattr(instance_pane_marker, "relayed_by_pane", lambda _r: False)
        assert mode_scope._owner_only(_Req(), "the_code") is None


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The owner's request, read as its body; the rest is set per test."""

    async def _read(request):
        return request.body, None

    monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
    monkeypatch.setattr(chat_handlers, "read_bounded_json", _read)
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_OFF)
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
    seen = SimpleNamespace(defaults=[], applied=[])

    async def _write_default(mode, audit=None, **_kw):
        seen.defaults.append(mode)
        if audit is not None:
            audit()  # the press's record, made by the writer once the file is replaced
        return True

    async def _apply(state, mode, pressed=None, pressed_seen=None, *, plan=None, **_kw):
        # The press reads its chats, with their pick counts, before it saves.
        seen.applied.append((mode, pressed, plan))
        return 2

    monkeypatch.setattr(mode_scope, "_write_default", _write_default)
    monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
    import kiro_crew.sel as sel_module

    monkeypatch.setattr(sel_module, "sel", MagicMock())
    return seen


class TestAllChats:
    @pytest.mark.asyncio
    async def test_a_press_saves_the_mode_and_applies_it(self, route: SimpleNamespace) -> None:
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a})
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "trust", "slot": a.key}))
        assert resp.status == 200 and _body(resp) == {
            "ok": True,
            "mode": "trust",
            "applied": 2,
            "later": 0,
            "saved": True,
        }
        assert route.defaults == ["trust"]
        assert [(m, p) for m, p, _plan in route.applied] == [("trust", a)]
        assert isinstance(route.applied[0][2], list)

    @pytest.mark.asyncio
    async def test_off_saves_all_chats_off_and_changes_no_chat(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.sel as sel_module
        from kiro_crew.dashboard import yolo_migration

        cancelled: list[bool] = []
        monkeypatch.setattr(
            yolo_migration, "cancel", lambda *_a, **_k: cancelled.append(True) or True
        )
        # Off needs no mode the policy permits: it widens nothing.
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: False)
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a})
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "off", "slot": a.key}))
        assert resp.status == 200 and _body(resp) == {
            "ok": True,
            "mode": "off",
            "applied": 0,
            "later": 0,
            "saved": True,
        }
        assert route.defaults == ["off"]
        assert route.applied == []
        assert cancelled == [True]
        audit = sel_module.sel().log_api_access.call_args.kwargs
        assert audit["operation"] == "all_chats_mode:off" and audit["outcome"] == "disabled"

    @pytest.mark.asyncio
    async def test_off_is_refused_while_the_old_yolo_move_drop_is_not_saved(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import yolo_migration

        # A restart would turn All chats back on as Trust after this Off: nothing is written.
        monkeypatch.setattr(yolo_migration, "cancel", lambda *_a, **_k: False)
        resp = await mode_scope.api_all_chats_mode(
            _Req(SimpleNamespace(_slots={}), {"mode": "off"})
        )
        assert resp.status == 503 and _body(resp)["code"] == mode_scope.NOT_SAVED_CODE
        assert route.defaults == [] and route.applied == []

    @pytest.mark.asyncio
    async def test_off_is_locked_while_yolo_is_on_for_the_gateway(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
        resp = await mode_scope.api_all_chats_mode(
            _Req(SimpleNamespace(_slots={}), {"mode": "off"})
        )
        assert resp.status == 409 and _body(resp)["code"] == "gateway_yolo_on"
        assert route.defaults == []

    @pytest.mark.asyncio
    async def test_an_unknown_mode_is_refused(self, route: SimpleNamespace) -> None:
        state = SimpleNamespace(_slots={})
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "yolo"}))
        assert resp.status == 400 and _body(resp)["code"] == "unknown_approval_mode"
        assert route.defaults == []

    @pytest.mark.asyncio
    async def test_a_mode_the_policy_denies_is_refused(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: False)
        resp = await mode_scope.api_all_chats_mode(
            _Req(SimpleNamespace(_slots={}), {"mode": "trust"})
        )
        assert resp.status == 403 and _body(resp)["code"] == "mode_disabled_by_policy"

    @pytest.mark.asyncio
    async def test_the_pill_is_locked_while_yolo_is_on_for_the_gateway(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
        resp = await mode_scope.api_all_chats_mode(
            _Req(SimpleNamespace(_slots={}), {"mode": "normal"})
        )
        assert resp.status == 409 and _body(resp)["code"] == "gateway_yolo_on"

    @pytest.mark.asyncio
    async def test_a_failed_save_applies_nothing(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _broken(_mode):
            raise OSError("disk full")

        monkeypatch.setattr(mode_scope, "_write_default", _broken)
        resp = await mode_scope.api_all_chats_mode(
            _Req(SimpleNamespace(_slots={}), {"mode": "normal"})
        )
        assert resp.status == 500 and _body(resp)["code"] == "all_chats_write_failed"
        assert route.applied == []


class TestTheAllChatsDefaultIsDurable:
    @pytest.mark.asyncio
    async def test_the_default_is_synced_before_the_press_goes_on(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """GPT F4 on eb2663d1: the file and its directory are synced."""
        from kiro_crew import atomic_write
        from kiro_crew.config import loader

        calls: list[object] = []
        monkeypatch.setattr(
            loader, "update_config_locked", lambda **kw: calls.append(("write", kw.get("fsync")))
        )
        monkeypatch.setattr(atomic_write, "fsync_dir", lambda path, **_k: calls.append(path))
        target = tmp_path / "elsewhere"
        target.mkdir()
        (target / "config.json").write_text("{}", encoding="utf-8")
        (tmp_path / "config.json").symlink_to(target / "config.json")
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        await mode_scope._write_default("trust")
        # The directory the locked writer replaced the file in: the link's target.
        assert calls == [("write", True), target]


class TestANormalPressReadsBackAsOn:
    @pytest.mark.asyncio
    async def test_a_normal_press_is_lit_and_a_legacy_normal_is_off(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.sections_dashboard import all_chats_choice

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        # Every config a full save wrote before this change holds the old default.
        (tmp_path / "config.json").write_text(
            json.dumps({"dashboard": {"default_approval_mode": "normal"}}), encoding="utf-8"
        )
        assert all_chats_choice(KiroCrewConfig.load().dashboard.default_approval_mode) == "off"
        await mode_scope._write_default("normal")
        assert all_chats_choice(KiroCrewConfig.load().dashboard.default_approval_mode) == "normal"


class TestARefusedDirectorySyncIsNotAFailedSave:
    """GPT F3 on 4d310845: a change already in force is never answered as failed."""

    @pytest.mark.asyncio
    async def test_the_all_chats_default_says_not_saved_and_goes_on(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _landed_unsynced(mode, audit=None, **_kw):
            route.defaults.append(mode)
            if audit is not None:
                audit()
            return False

        monkeypatch.setattr(mode_scope, "_write_default", _landed_unsynced)
        notes: list[str] = []
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a}, notify=lambda _k, _t, body: notes.append(body))
        resp = await mode_scope.api_all_chats_mode(_Req(state, {"mode": "normal", "slot": a.key}))
        assert resp.status == 200 and _body(resp)["saved"] is False
        assert route.defaults == ["normal"] and route.applied
        assert notes == [kept_grants.NOT_SAVED]

    @pytest.mark.asyncio
    async def test_write_default_answers_false_on_a_refused_sync(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import atomic_write
        from kiro_crew.config import loader

        monkeypatch.setattr(loader, "update_config_locked", lambda **_kw: None)

        def _refused(_path, **_k):
            raise OSError("sync refused")

        monkeypatch.setattr(atomic_write, "fsync_dir", _refused)
        assert await mode_scope._write_default("trust") is False


class TestTheYoloScope:
    @pytest.mark.asyncio
    async def test_an_unknown_scope_is_refused(self, route: SimpleNamespace) -> None:
        resp = await mode_scope.api_yolo_scope(_Req(SimpleNamespace(), {"scope": "all"}))
        assert resp.status == 400 and _body(resp)["code"] == "unknown_yolo_scope"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("code", "status"), [("mode_disabled_by_policy", 403), ("activation_refused", 503)]
    )
    async def test_a_refused_move_names_its_cause(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, code: str, status: int
    ) -> None:
        monkeypatch.setattr(mode_scope, "set_yolo_scope", AsyncMock(return_value=code))
        resp = await mode_scope.api_yolo_scope(_Req(SimpleNamespace(), {"scope": "gateway"}))
        assert resp.status == status and _body(resp)["code"] == code

    @pytest.mark.asyncio
    async def test_a_move_answers_the_scope_now(
        self, route: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mode_scope, "set_yolo_scope", AsyncMock(return_value=""))
        resp = await mode_scope.api_yolo_scope(_Req(SimpleNamespace(), {"scope": "off"}))
        assert resp.status == 200 and _body(resp) == {"ok": True, "scope": "off"}


@pytest.fixture
def scope_move(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    seen = SimpleNamespace(available=[], deactivated=[], finished=0, applied=[])
    grant = SimpleNamespace(has_grant=lambda: True, deactivate=seen.deactivated.append)
    monkeypatch.setattr(so, "safety_override", lambda: grant)
    monkeypatch.setattr(so, "yolo_policy_permits", lambda: True)
    seen.saved = True

    def _set_available(on, *, reason, saved=None):
        seen.available.append((on, reason))
        if saved is not None and not seen.saved:
            saved.ok = False
        return True

    monkeypatch.setattr(chat_yolo, "set_available", _set_available)

    async def _finish(_state):
        seen.finished += 1

    monkeypatch.setattr(chat_handlers, "finish_approval_change", _finish)
    seen.status = 200

    async def _apply(_state, **kwargs):
        seen.applied.append(kwargs["mode"])
        return web.json_response({}, status=seen.status)

    monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
    return seen


class TestMovingTheYoloScope:
    @pytest.mark.asyncio
    async def test_the_policy_refuses_any_scope_but_off(
        self, scope_move: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: False)
        assert await mode_scope.set_yolo_scope(SimpleNamespace(), "chat") == (
            "mode_disabled_by_policy"
        )
        assert scope_move.available == []

    @pytest.mark.asyncio
    async def test_gateway_arms_the_grant_then_ends_every_chats_own(
        self, scope_move: SimpleNamespace
    ) -> None:
        assert await mode_scope.set_yolo_scope(SimpleNamespace(), "gateway") == ""
        assert scope_move.applied == ["yolo"]
        assert scope_move.available == [(False, "scope_gateway")]
        assert scope_move.finished == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "code"), [(403, "mode_disabled_by_policy"), (503, "activation_refused")]
    )
    async def test_a_refused_gateway_arm_leaves_the_chats_alone(
        self, scope_move: SimpleNamespace, status: int, code: str
    ) -> None:
        scope_move.status = status
        assert await mode_scope.set_yolo_scope(SimpleNamespace(), "gateway") == code
        assert scope_move.available == [] and scope_move.finished == 0

    @pytest.mark.asyncio
    async def test_a_scope_the_disk_did_not_keep_raises_the_not_saved_notice(
        self, scope_move: SimpleNamespace
    ) -> None:
        scope_move.saved = False
        notes: list[str] = []
        state = SimpleNamespace(notify=lambda _kind, _title, body: notes.append(body))
        assert await mode_scope.set_yolo_scope(state, "chat") == ""
        assert notes == [kept_grants.NOT_SAVED]

    @pytest.mark.asyncio
    async def test_a_pick_whose_yolo_record_the_disk_did_not_keep_says_so(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart

        monkeypatch.setattr(chat_trust_restart, "record_acknowledged", lambda _s: True)
        notes: list[str] = []
        state = SimpleNamespace(notify=lambda _kind, _title, body: notes.append(body))
        await mode_scope.record_or_notify(state)
        assert notes == []
        await mode_scope.record_or_notify(state, False)
        assert notes == [kept_grants.NOT_SAVED]

    def test_a_failed_record_write_is_reported_as_not_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        chat_yolo.restore_at_boot()
        real_write = kept_grants.commit_then_publish
        disk_ok = [False]

        def _write(*args, **kwargs):
            return real_write(*args, **kwargs) if disk_ok[0] else False

        monkeypatch.setattr(kept_grants, "commit_then_publish", _write)
        # Saved before it is published: a write the disk refused leaves it off.
        assert chat_yolo.set_available(True) is False
        assert chat_yolo.scope() != chat_yolo.SCOPE_CHAT
        disk_ok[0] = True
        chat_yolo.set_available(True)
        assert chat_yolo.last_write_saved() is True
        assert chat_yolo.scope() == chat_yolo.SCOPE_CHAT

    @pytest.mark.asyncio
    async def test_a_refused_per_chat_write_answers_a_refusal(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        chat_yolo.restore_at_boot()
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        from kiro_crew.dashboard import chat_handlers

        monkeypatch.setattr(chat_handlers, "finish_approval_change", AsyncMock())
        state = SimpleNamespace(notify=lambda *_a: None, push_slots_update=lambda: None)
        assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_CHAT) == "activation_refused"
        assert chat_yolo.scope() == chat_yolo.SCOPE_OFF

    @pytest.mark.asyncio
    async def test_a_refused_per_chat_save_still_ends_the_whole_gateway_grant(
        self, scope_move: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The grant ends before the Per chat save, so a save the disk refuses
        # leaves YOLO off, never on the wider Whole gateway.
        monkeypatch.setattr(chat_yolo, "set_available", lambda _on, **_kw: False)
        assert await mode_scope.set_yolo_scope(SimpleNamespace(), "chat") == "activation_refused"
        assert scope_move.deactivated == ["dashboard"] and scope_move.finished == 1

    def test_an_off_while_per_chat_is_being_saved_wins(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        chat_yolo.restore_at_boot()
        real_write = kept_grants.commit_then_publish

        def _write_then_off(*args, **kwargs):
            chat_yolo.set_available(False)  # the owner's Off lands mid-write
            return real_write(*args, **kwargs)

        monkeypatch.setattr(kept_grants, "commit_then_publish", _write_then_off)
        assert chat_yolo.set_available(True) is False
        assert chat_yolo.scope() == chat_yolo.SCOPE_OFF

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("scope", "on"), [("off", False), ("chat", True)])
    async def test_off_and_per_chat_end_the_gateway_grant(
        self, scope_move: SimpleNamespace, scope: str, on: bool
    ) -> None:
        assert await mode_scope.set_yolo_scope(SimpleNamespace(), scope) == ""
        assert scope_move.deactivated == ["dashboard"]
        assert scope_move.available == [(on, f"scope_{scope}")]
        assert scope_move.finished == 1


@pytest.fixture
def chat_pick(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from kiro_crew.dashboard import child_deny_override, deny_override, kas_workflow_triggers

    seen = SimpleNamespace(swept=[], rechecked=[], finished=0)
    monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
    monkeypatch.setattr(chat_yolo, "arm", lambda *_a, **_k: True)
    monkeypatch.setattr(chat_yolo, "live", lambda _s: True)  # the grant the arm made
    monkeypatch.setattr(chat_handlers, "end_approve_for_me", AsyncMock())
    monkeypatch.setattr(
        chat_handlers, "_sweep_pending_approvals", lambda _st, s, *_a: seen.swept.append(s.key)
    )

    async def _finish(_state):
        seen.finished += 1

    async def _recheck(swept):
        seen.rechecked.append(set(swept))

    monkeypatch.setattr(chat_handlers, "finish_approval_change", _finish)
    monkeypatch.setattr(child_deny_override, "sweep_yolo_override_cards", lambda *_a, **_k: 0)
    monkeypatch.setattr(mode_scope, "sweep_subagent_approvals", lambda *_a, **_k: 0)
    monkeypatch.setattr(kas_workflow_triggers, "recheck_step_approvals", _recheck)
    from kiro_crew.dashboard import chat_trust_restart

    monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
    return seen


class TestAChatsOwnYoloPick:
    @pytest.mark.asyncio
    async def test_only_the_owner_turns_it_on(self, chat_pick: SimpleNamespace) -> None:
        resp = await mode_scope.chat_yolo_pick(
            SimpleNamespace(_slots={}), _slot(SESSION), owner_set=False, audit_caller=str
        )
        assert resp.status == 403 and _body(resp)["code"] == "chat_yolo_owner_only"

    @pytest.mark.asyncio
    async def test_a_chat_the_owner_does_not_drive_here_is_refused(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import deny_override

        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: False)
        resp = await mode_scope.chat_yolo_pick(
            SimpleNamespace(_slots={}), _slot(SESSION), owner_set=True, audit_caller=str
        )
        assert resp.status == 409 and _body(resp)["code"] == "chat_yolo_not_offered"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("permits", "status", "code"),
        [(False, 403, "mode_disabled_by_policy"), (True, 503, "chat_yolo_refused")],
    )
    async def test_a_refused_arm_names_its_cause(
        self,
        chat_pick: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
        permits: bool,
        status: int,
        code: str,
    ) -> None:
        monkeypatch.setattr(chat_yolo, "arm", lambda *_a, **_k: False)
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: permits)
        resp = await mode_scope.chat_yolo_pick(
            SimpleNamespace(_slots={}), _slot(SESSION), owner_set=True, audit_caller=str
        )
        assert resp.status == status and _body(resp)["code"] == code

    @pytest.mark.asyncio
    async def test_an_arm_answers_the_chats_own_waiting_cards(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a})
        recorded = AsyncMock()
        monkeypatch.setattr(mode_scope, "record_or_notify", recorded)
        resp = await mode_scope.chat_yolo_pick(state, a, owner_set=True, audit_caller=str)
        assert resp.status == 200 and _body(resp)["scope"] == chat_yolo.SCOPE_CHAT
        assert a._mode_own_pick is True
        # The own-pick mark is written before the answer.
        recorded.assert_awaited_once_with(state, True)
        assert chat_pick.swept == [a.key] and chat_pick.rechecked == [{a.key}]
        assert chat_pick.finished == 1

    @pytest.mark.asyncio
    async def test_the_owners_yolo_pick_clears_the_chats_job_wake_mark(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _slot(SESSION, _wake_foreign_wrote=True, _others_wrote=True)
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())
        resp = await mode_scope.chat_yolo_pick(
            SimpleNamespace(_slots={a.key: a}), a, owner_set=True, audit_caller=str
        )
        assert resp.status == 200
        assert a._wake_foreign_wrote is False and a._others_wrote is True

    @pytest.mark.asyncio
    async def test_a_foreign_write_while_the_yolo_pick_runs_keeps_the_mark(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.deny_override import mark_wake_foreign

        a = _slot(SESSION, _wake_foreign_wrote=True)
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())

        def _arm_then_a_third_chat_steers(*_a, **_k):
            mark_wake_foreign(a)
            return True

        monkeypatch.setattr(chat_yolo, "arm", _arm_then_a_third_chat_steers)
        resp = await mode_scope.chat_yolo_pick(
            SimpleNamespace(_slots={a.key: a}), a, owner_set=True, audit_caller=str
        )
        assert resp.status == 200 and a._wake_foreign_wrote is True

    @pytest.mark.asyncio
    async def test_a_yolo_a_newer_pick_ended_answers_no_waiting_card(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a})

        async def _newer_normal(_state, _sharing, _caller=""):
            # A Normal pick in this chat finishes while this arm awaits.
            monkeypatch.setattr(chat_yolo, "live", lambda _s: False)

        monkeypatch.setattr(chat_handlers, "end_approve_for_me", _newer_normal)
        resp = await mode_scope.chat_yolo_pick(state, a, owner_set=True, audit_caller=str)
        assert resp.status == 409 and _body(resp)["code"] == "chat_yolo_superseded"
        assert chat_pick.swept == [] and chat_pick.finished == 0

    @pytest.mark.asyncio
    async def test_the_mode_route_hands_yolo_here_only_while_it_is_per_chat(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state = SimpleNamespace(_slots={})
        assert (
            await mode_scope.before_pick(state, "trust", None, owner_set=True, audit_caller=str)
            is None
        )
        # Whole gateway: the pick goes on to the gateway write.
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
        assert (
            await mode_scope.before_pick(state, "yolo", None, owner_set=True, audit_caller=str)
            is None
        )
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_CHAT)
        resp = await mode_scope.before_pick(state, "yolo", None, owner_set=True, audit_caller=str)
        assert resp is not None and _body(resp)["code"] == "slot_required"

    @pytest.mark.asyncio
    async def test_a_pick_that_finds_yolo_turned_off_meanwhile_is_refused_not_gateway_wide(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The route's check saw Per chat; Settings Off landed before this reread.
        a = _slot(SESSION)
        refusals: list[tuple] = []
        monkeypatch.setattr(chat_yolo, "audit_off_refusal", lambda *a, **k: refusals.append(a))
        monkeypatch.setattr(chat_yolo, "_policy_permits", lambda: True)
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_OFF)
        resp = await mode_scope.before_pick(
            SimpleNamespace(_slots={a.key: a}), "yolo", a, owner_set=True, audit_caller=str
        )
        assert resp is not None and resp.status == 409
        assert _body(resp)["code"] == chat_yolo.YOLO_OFF_CODE
        assert [r[1] for r in refusals] == ["mode_change:yolo"]

    @pytest.mark.asyncio
    async def test_a_pick_that_finds_the_policy_masking_yolo_gets_the_policy_refusal(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A policy deny (or a verdict still resolving) reads as Off: it must not
        # reach the gateway arm, which could commit once the policy permits again.
        a = _slot(SESSION)
        denied: list[dict] = []

        def _deny(**kw):
            denied.append(kw)
            return web.json_response({"code": "mode_disabled_by_policy"}, status=403)

        monkeypatch.setattr(chat_handlers, "_deny_approval_mode", _deny)
        monkeypatch.setattr(chat_yolo, "_policy_permits", lambda: False)
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_OFF)
        resp = await mode_scope.before_pick(
            SimpleNamespace(_slots={a.key: a}), "yolo", a, owner_set=True, audit_caller=str
        )
        assert resp is not None and resp.status == 403
        assert [d["operation"] for d in denied] == ["mode_change:yolo"]

    def test_the_refusal_audits_name_their_source_and_reason(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rows: list[dict] = []
        monkeypatch.setattr(
            so, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
        )
        chat_yolo.audit_off_refusal("U1", "slack.yolo_mode", "yolo_on", source="slack")
        chat_yolo.audit_policy_refusal("dashboard:a", "mode_change:yolo", "a")
        assert [(r["source"], r["outcome"], r["error"]) for r in rows] == [
            ("slack", "denied", chat_yolo.YOLO_OFF_CODE),
            ("dashboard", "approval_mode_denied_by_policy", "mode_disabled_by_policy"),
        ]
        # A failed write never raises: the refusal still stands.
        monkeypatch.setattr(so, "sel", lambda: (_ for _ in ()).throw(OSError("disk")))
        chat_yolo.audit_off_refusal("U1", "slack.yolo_mode", "yolo_on", source="slack")

    @pytest.mark.asyncio
    async def test_the_pick_reads_the_scope_on_the_loop(
        self, chat_pick: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A lapsed timed grant's expiry callback runs where the read runs, and it
        # stops background jobs through the running loop.
        import threading

        readers: list[int] = []

        def _scope() -> str:
            readers.append(threading.get_ident())
            return chat_yolo.SCOPE_GATEWAY

        monkeypatch.setattr(chat_yolo, "scope", _scope)
        state = SimpleNamespace(_slots={})
        assert (
            await mode_scope.before_pick(state, "yolo", None, owner_set=True, audit_caller=str)
            is None
        )
        assert readers == [threading.get_ident()]

    def test_a_yolo_pick_is_refused_only_while_yolo_is_off_in_settings(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(chat_yolo, "_policy_permits", lambda: True)
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_OFF)
        assert chat_yolo.pick_refused_off() is True
        # A policy deny of yolo also reads as Off: it keeps its own 403.
        monkeypatch.setattr(chat_yolo, "_policy_permits", lambda: False)
        assert chat_yolo.pick_refused_off() is False
        monkeypatch.setattr(chat_yolo, "_policy_permits", lambda: True)
        for on in (chat_yolo.SCOPE_GATEWAY, chat_yolo.SCOPE_CHAT):
            monkeypatch.setattr(chat_yolo, "scope", lambda on=on: on)
            assert chat_yolo.pick_refused_off() is False

    @pytest.mark.asyncio
    async def test_a_pick_for_every_chat_ends_every_chats_own_yolo(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ended: list[str] = []

        def _end_all(*, reason: str, saved: chat_yolo.Saved) -> int:
            ended.append(reason)
            saved.ok = False  # the disk refused this end's write
            return 0

        monkeypatch.setattr(chat_yolo, "end_all", _end_all)
        recorded = AsyncMock()
        monkeypatch.setattr(mode_scope, "record_or_notify", recorded)
        state = SimpleNamespace()
        assert await mode_scope.after_pick(state, None, owner_set=True) is None
        assert ended == ["picked"]
        # The end is on disk, or said not to be, before the answer.
        recorded.assert_awaited_once_with(state, False)


class TestAPickForEveryChatSupersedesTheOldYoloMove:
    @pytest.mark.asyncio
    async def test_the_move_is_cancelled_before_the_pick_writes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """GPT r84: cancelled first, so a move already running finishes under it."""
        order: list[str] = []

        async def _cancel(_state):
            order.append("cancel")

        async def _save(*_a, **_k):
            order.append("save")
            return True

        monkeypatch.setattr(mode_scope, "cancel_old_yolo_move", _cancel)
        monkeypatch.setattr(mode_scope, "save_widening", _save)
        state = SimpleNamespace(_slots={})
        assert (
            await mode_scope.before_pick(
                state, "normal", None, owner_set=True, audit_caller=lambda c: c
            )
            is None
        )
        assert order == ["cancel", "save"]


class TestTheMigrationBanner:
    @pytest.mark.asyncio
    async def test_dismiss_closes_it_for_the_owner(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dismissed: list[int] = []
        pushed: list[int] = []
        monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
        monkeypatch.setattr(yolo_migration, "dismiss", lambda: dismissed.append(1) or True)
        state = SimpleNamespace(push_slots_update=lambda: pushed.append(1))
        resp = await mode_scope.api_yolo_migration_notice_dismiss(_Req(state))
        assert resp.status == 200 and dismissed == [1] and pushed == [1]


@pytest.fixture
def afm(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Approve for me's collaborators, each answering yes unless a test says no."""
    from kiro_crew.agent_sdk import kas_approve_for_me
    from kiro_crew.dashboard import approve_for_me

    seen = SimpleNamespace(
        keys=set(), offered=True, binds=False, busy=False, restarted=True, backend=None
    )
    seen.backend = next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))
    monkeypatch.setattr(approve_for_me, "offered_on", lambda _s: seen.offered)
    monkeypatch.setattr(approve_for_me, "approve_for_me_permitted", lambda: True)
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: seen.binds)
    monkeypatch.setattr(approve_for_me, "approve_for_me_keys", lambda _st: seen.keys)
    monkeypatch.setattr(kas_approve_for_me, "engine_supported", lambda: True)

    async def _backend(_slot):
        return seen.backend

    async def _restart(*_a):
        return seen.restarted

    monkeypatch.setattr(chat_handlers, "_configured_backend_for_slot", _backend)
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *_a: seen.busy)
    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", _restart)
    seen.state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _k: None))
    return seen


class TestApproveForMeOn:
    @pytest.mark.asyncio
    async def test_it_turns_on_where_it_can_run(self, afm: SimpleNamespace) -> None:
        a = _slot(SESSION)
        assert await mode_scope.approve_for_me_on(afm.state, a) is True
        assert afm.keys == {SESSION}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("blocker", ["offered", "binds", "backend", "still", "busy"])
    async def test_each_blocker_leaves_it_off(self, afm: SimpleNamespace, blocker: str) -> None:
        if blocker == "offered":
            afm.offered = False
        elif blocker == "binds":
            afm.binds = True
        elif blocker == "backend":
            afm.backend = "not-a-backend"
        elif blocker == "busy":
            afm.busy = True
        still = (lambda: False) if blocker == "still" else None
        assert await mode_scope.approve_for_me_on(afm.state, _slot(SESSION), still) is False
        assert afm.keys == set()

    @pytest.mark.asyncio
    async def test_a_session_already_on_stays_on(self, afm: SimpleNamespace) -> None:
        afm.keys.add(SESSION)
        afm.restarted = False
        assert await mode_scope.approve_for_me_on(afm.state, _slot(SESSION)) is True

    @pytest.mark.asyncio
    async def test_a_failed_restart_takes_the_key_back(self, afm: SimpleNamespace) -> None:
        afm.restarted = False
        assert await mode_scope.approve_for_me_on(afm.state, _slot(SESSION)) is False
        assert afm.keys == set()


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A plain chat the owner's own browser just created."""
    from kiro_crew.dashboard import crewmate_approval, instance_pane_marker

    seen = SimpleNamespace(relayed=False, crewmate="", afm=[], seeded=[])
    monkeypatch.setattr(chat_default_mode, "_owner_browser_request", lambda _r: True)
    monkeypatch.setattr(instance_pane_marker, "relayed_by_pane", lambda _r: seen.relayed)
    monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda *_a: seen.crewmate)
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)

    async def _on(_state, slot, *_a):
        seen.afm.append(slot.key)
        return True

    monkeypatch.setattr(mode_scope, "approve_for_me_on", _on)

    async def _eligible(_state, _slot):
        return True

    monkeypatch.setattr(mode_scope, "approve_for_me_eligible", _eligible)
    return seen


def _cfg(mode: str) -> SimpleNamespace:
    return SimpleNamespace(dashboard=SimpleNamespace(default_approval_mode=mode))


class TestANewChatStartsOnApproveForMe:
    @pytest.mark.asyncio
    async def test_the_stored_start_mode_turns_it_on(self, start: SimpleNamespace) -> None:
        a = _slot(SESSION)
        assert (
            await chat_default_mode.seed_new_chat(None, _Req(), a, _cfg("approve_for_me"), None)
            == ""
        )
        assert start.afm == [a.key]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("blocker", ["relayed", "crewmate"])
    async def test_a_relayed_pane_or_a_crewmate_chat_stays_normal(
        self, start: SimpleNamespace, blocker: str
    ) -> None:
        setattr(start, blocker, True if blocker == "relayed" else "mate")
        a = _slot(SESSION)
        assert (
            await chat_default_mode.seed_new_chat(None, _Req(), a, _cfg("approve_for_me"), None)
            == ""
        )
        assert start.afm == []

    @pytest.mark.asyncio
    async def test_a_policy_deny_is_reported(
        self, start: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: False)
        a = _slot(SESSION)
        assert (
            await chat_default_mode.seed_new_chat(None, _Req(), a, _cfg("approve_for_me"), None)
            == "policy"
        )
        assert start.afm == []

    @pytest.mark.asyncio
    async def test_a_failed_switch_on_leaves_the_create_standing(
        self, start: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mode_scope, "approve_for_me_on", AsyncMock(side_effect=RuntimeError))
        a = _slot(SESSION)
        assert (
            await chat_default_mode.seed_new_chat(None, _Req(), a, _cfg("approve_for_me"), None)
            == ""
        )

    @pytest.mark.asyncio
    async def test_a_trust_start_waits_for_a_pending_verdict_and_drops_a_closed_chat(
        self, start: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        resolved: list[int] = []
        monkeypatch.setattr(approval_mode_policy, "verdict_pending", lambda: True)
        monkeypatch.setattr(approval_mode_policy, "ensure_resolved", lambda: resolved.append(1))
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={})  # the chat closed while the verdict settled
        assert await chat_default_mode.seed_new_chat(state, _Req(), a, _cfg("trust"), None) == ""
        assert resolved == [1]

    @pytest.mark.asyncio
    async def test_a_failed_trust_seed_leaves_the_create_standing(
        self, start: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _broken():
            raise RuntimeError("policy read failed")

        monkeypatch.setattr(approval_mode_policy, "verdict_pending", _broken)
        a = _slot(SESSION)
        assert await chat_default_mode.seed_new_chat(None, _Req(), a, _cfg("trust"), None) == ""


@pytest.fixture
def channel(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    import kiro_crew.sel as sel_module

    seen = SimpleNamespace(armed=True, ended=[], live=False, audits=[], saved=True)

    def _wrote(saved=None, **_k) -> None:
        if saved is not None and not seen.saved:
            saved.ok = False

    monkeypatch.setattr(chat_yolo, "arm", lambda *_a, **k: _wrote(**k) or seen.armed)
    monkeypatch.setattr(chat_yolo, "end", lambda key, **k: _wrote(**k) or seen.ended.append(key))
    monkeypatch.setattr(chat_yolo, "live", lambda _k: seen.live)
    log = MagicMock()
    log.log_api_access.side_effect = lambda **kw: seen.audits.append(kw["resources"])
    monkeypatch.setattr(sel_module, "sel", lambda: log)
    seen.log = log
    return seen


class TestSlackYoloPerChannel:
    @pytest.mark.asyncio
    async def test_it_needs_a_channel(self, channel: SimpleNamespace) -> None:
        assert (await channel_yolo.run("on", "", "U1", "/yolo")).startswith("❌")
        assert channel.audits == []

    @pytest.mark.asyncio
    async def test_on_arms_this_channel_only(self, channel: SimpleNamespace) -> None:
        reply = await channel_yolo.run("on", "C1", "U1", "/yolo")
        assert "this channel only" in reply and "still refuse" in reply
        assert channel.audits == ["yolo_on, scope:chat, channel:C1"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("permits", "mark"), [(False, "🔒"), (True, "❌")])
    async def test_a_refused_arm_names_its_cause(
        self,
        channel: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
        permits: bool,
        mark: str,
    ) -> None:
        channel.armed = False
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: permits)
        assert (await channel_yolo.run("on", "C1", "U1", "/yolo")).startswith(mark)
        assert channel.audits == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("arg", ["on", "renew"])
    async def test_a_refused_arm_reply_names_no_cause_it_cannot_tell(
        self, channel: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, arg: str
    ) -> None:
        # ``arm`` answers False for a refused audit, a record the disk did not save
        # or a newer change, so the reply names none of them.
        channel.armed = False
        channel.live = True
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: True)
        reply = await channel_yolo.run(arg, "C1", "U1", "/yolo")
        assert reply.startswith("❌") and "try again" in reply.lower()
        assert "audit" not in reply and kept_grants.NOT_SAVED not in reply
        # A refused save of this arm that dropped the live grant's record says so.
        channel.saved = False
        assert kept_grants.NOT_SAVED in await channel_yolo.run(arg, "C1", "U1", "/yolo")

    @pytest.mark.asyncio
    async def test_off_ends_it_and_any_other_word_reports_it(
        self, channel: SimpleNamespace
    ) -> None:
        assert "OFF" in await channel_yolo.run("off", "C1", "U1", "/yolo")
        assert channel.ended == [chat_yolo.slack_channel_key("C1")]
        channel.live = True
        assert "*ON 🟢*" in await channel_yolo.run("", "C1", "U1", "!yolo")
        assert channel.audits[-1] == "yolo_status, scope:chat, channel:C1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("arg", ["on", "off"])
    async def test_a_change_the_disk_did_not_keep_says_so(
        self, channel: SimpleNamespace, arg: str
    ) -> None:
        channel.saved = False
        assert kept_grants.NOT_SAVED in await channel_yolo.run(arg, "C1", "U1", "/yolo")
        # A status read changes nothing, so it says nothing about the disk.
        assert kept_grants.NOT_SAVED not in await channel_yolo.run("", "C1", "U1", "/yolo")

    @pytest.mark.asyncio
    async def test_a_failed_audit_still_answers(self, channel: SimpleNamespace) -> None:
        channel.log.log_api_access.side_effect = RuntimeError("audit down")
        assert "OFF" in await channel_yolo.run("off", "C1", "U1", "/yolo")


async def _bang(cmd, slack, sessions):
    return await h._handle_slash_command(cmd, slack, sessions, "C1", "t1", "msg1", "t1", "U1", None)


class TestBangYolo:
    @pytest.mark.asyncio
    async def test_per_chat_it_is_this_channels_own(
        self, slack, sessions, owner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple] = []

        async def _run(*args):
            calls.append(args)
            return "channel reply"

        monkeypatch.setattr(channel_yolo, "applies", lambda: True)
        monkeypatch.setattr(channel_yolo, "run", _run)
        assert await _bang("!yolo ON", slack, sessions) == ""
        assert calls == [("on", "C1", "U1", "!yolo")]
        assert "channel reply" in _texts(slack)

    @pytest.mark.asyncio
    async def test_on_is_refused_while_yolo_is_off_in_settings(
        self, slack, sessions, owner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A full gateway serves Settings > Security (``chat_yolo.settings_served``).
        monkeypatch.setattr(chat_yolo, "settings_served", lambda: True)
        refusals: list[tuple] = []
        monkeypatch.setattr(
            chat_yolo, "audit_off_refusal", lambda *a, **k: refusals.append((*a, k.get("source")))
        )
        await _bang("!yolo on", slack, sessions)
        assert chat_yolo.YOLO_OFF_REPLY in _texts(slack)
        assert so.safety_override().has_grant() is False
        assert refusals == [("U1", "slack.yolo_mode", "yolo_on", "slack")]

    @pytest.mark.asyncio
    async def test_on_on_a_slack_only_gateway_still_arms_the_gateway_grant(
        self, slack, sessions, owner
    ) -> None:
        # No dashboard boot, so no Settings to turn YOLO on in: ``on`` keeps arming.
        assert chat_yolo.settings_served() is False
        await _bang("!yolo on", slack, sessions)
        assert "enabled" in _texts(slack)
        assert so.safety_override().has_grant() is True

    @pytest.mark.asyncio
    async def test_on_that_reads_a_fresh_per_chat_scope_arms_only_this_channel(
        self, slack, sessions, owner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple] = []

        async def _run(*args):
            calls.append(args)
            return "channel reply"

        monkeypatch.setattr(channel_yolo, "applies", lambda: False)
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_CHAT)
        monkeypatch.setattr(channel_yolo, "run", _run)
        await _bang("!yolo on", slack, sessions)
        assert calls == [("on", "C1", "U1", "!yolo")]
        assert "channel reply" in _texts(slack)
        assert so.safety_override().has_grant() is False

    @pytest.mark.asyncio
    async def test_an_off_the_disk_did_not_confirm_says_so(
        self, slack, sessions, owner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # YOLO is on the whole gateway in Settings, so a pick may re-arm it.
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
        await _bang("!yolo on", slack, sessions)
        slack.actions.clear()
        monkeypatch.setattr(kept_grants, "settle", AsyncMock(return_value=False), raising=False)
        await _bang("!yolo off", slack, sessions)
        assert kept_grants.NOT_SAVED in _texts(slack)

    @pytest.mark.asyncio
    async def test_a_policy_refused_arm_names_the_policy(
        self, slack, sessions, owner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(so, "_yolo_policy_permitted", False)
        monkeypatch.setattr(so, "_yolo_policy_resolved", True)
        # A full gateway serves Settings > Security (``chat_yolo.settings_served``).
        monkeypatch.setattr(chat_yolo, "settings_served", lambda: True)
        audited: list[tuple] = []
        monkeypatch.setattr(
            chat_yolo,
            "audit_policy_refusal",
            lambda *a, **k: audited.append((*a, k.get("source"))),
        )
        await _bang("!yolo on", slack, sessions)
        assert "organization's policy" in _texts(slack)
        assert audited == [("U1", "slack.yolo_mode", "yolo_on", "slack")]
        assert so.safety_override().has_grant() is False

    @pytest.mark.asyncio
    async def test_a_refused_arm_names_no_cause(
        self, slack, sessions, owner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # YOLO is on the whole gateway in Settings, so a pick may re-arm it.
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
        monkeypatch.setattr(
            so.SafetyOverride, "activate", lambda _self, _src: SimpleNamespace(active=False)
        )
        await _bang("!yolo on", slack, sessions)
        assert so.ARM_REFUSED_TEXT in _texts(slack)


class TestTheOldYoloMove:
    @pytest.mark.asyncio
    async def test_it_waits_for_the_chats_and_for_a_recorded_move(
        self, home: Path  # noqa: F811
    ) -> None:
        state = SimpleNamespace(push_slots_update=lambda: None)
        assert await yolo_migration.apply_pending(state) is False
        state._chat_trust_restored = True
        assert await yolo_migration.apply_pending(state) is False

    @pytest.mark.asyncio
    async def test_a_recorded_move_puts_every_chat_on_trust_once(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        applied: list[str] = []
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())

        async def _apply(_state, mode, **_kw):
            # Held as a press holds it, so a press the owner makes meanwhile waits.
            assert mode_scope._all_chats_lock(_state).locked()
            applied.append(mode)
            return 1

        monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
        yolo_migration.mark("test")
        pushed: list[int] = []
        state = SimpleNamespace(
            _slots={}, _chat_trust_restored=True, push_slots_update=lambda: pushed.append(1)
        )
        assert await yolo_migration.apply_pending(state) is True
        assert applied == ["trust"] and pushed == [1]
        assert yolo_migration.pending() is False and yolo_migration.notice_pending() is True
        assert yolo_migration.notice_kept_normal() is False
        # Closing the banner after the move leaves nothing to keep.
        yolo_migration.dismiss()
        assert kept_grants.read_record(yolo_migration.RECORD, "yolo_migration") is None
        assert await yolo_migration.apply_pending(state) is False

    @pytest.mark.asyncio
    async def test_a_press_before_the_move_cancels_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        applied: list[str] = []

        async def _apply(_state, mode, *_a, **_kw):
            applied.append(mode)
            return 1

        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
        monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
        yolo_migration.mark("test")
        state = SimpleNamespace(_slots={}, push_slots_update=lambda: None)
        # The owner presses All chats Normal while the chats are still restoring.
        answer = await mode_scope._press_all_chats(state, "normal", None, None)
        assert answer.status == 200 and applied == ["normal"]
        state._chat_trust_restored = True
        assert await yolo_migration.apply_pending(state) is False
        assert applied == ["normal"]
        assert yolo_migration.pending() is False and yolo_migration.notice_pending() is False

    @pytest.mark.asyncio
    async def test_a_press_before_the_boot_marks_the_move_keeps_it_unmarked(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
        monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=0))
        state = SimpleNamespace(_slots={}, push_slots_update=lambda: None)
        await mode_scope._press_all_chats(state, "normal", None, None)
        yolo_migration.mark("test")  # the old record's restore, after the press
        assert yolo_migration.pending() is False and yolo_migration.notice_pending() is False

    def test_mark_checks_for_a_press_and_writes_in_one_lock_hold(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        import threading

        real = threading.Lock()
        holds: list[int] = []

        class _Counting:
            def __enter__(self):
                real.acquire()
                holds.append(1)

            def __exit__(self, *_exc):
                real.release()

        monkeypatch.setattr(yolo_migration, "_lock", _Counting())
        yolo_migration.mark("test")
        # One hold: a press cannot set the fence between the check and the write.
        assert holds == [1]

    @pytest.mark.asyncio
    async def test_a_dismiss_the_disk_refused_keeps_the_banner_and_says_so(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        yolo_migration.mark("test")
        yolo_migration._write(False, True)  # the move ran; the banner is owed
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
        request = SimpleNamespace(app={"state": SimpleNamespace(push_slots_update=lambda: None)})
        resp = await mode_scope.api_yolo_migration_notice_dismiss(request)
        assert resp.status == 500 and _body(resp)["code"] == "dismiss_not_saved"
        assert yolo_migration.notice_pending() is True  # closing it again retries

    @pytest.mark.asyncio
    async def test_an_off_from_any_surface_since_the_start_drops_the_move(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """Opus r85: a channel /yolo off (any deactivate) is newer than the old YOLO."""
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
        monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=1))
        yolo_migration.mark("test")
        so.safety_override().deactivate("slack")
        state = SimpleNamespace(
            _slots={},
            _chat_trust_restored=True,
            push_slots_update=lambda: None,
            notify=lambda *_a: None,
        )
        assert await yolo_migration.apply_pending(state) is False
        mode_scope.apply_all_chats.assert_not_awaited()
        assert yolo_migration.pending() is False and yolo_migration.notice_pending() is False

    @pytest.mark.asyncio
    async def test_an_off_while_the_default_waits_for_the_config_lock_writes_no_trust(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """GPT on 9f8a85ca: an Off after the move's last fence check, landing while its
        default write waits for the config lock, leaves no Trust default behind."""
        from kiro_crew.config import loader
        from kiro_crew.config.loader_locations import config_path

        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))
        monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=1))
        real_update = loader.update_config_locked

        def _off_lands_first(*args: Any, **kwargs: Any) -> Any:
            so.safety_override().deactivate("settings")
            return real_update(*args, **kwargs)

        monkeypatch.setattr(loader, "update_config_locked", _off_lands_first)
        yolo_migration.mark("test")
        state = SimpleNamespace(
            _slots={},
            _chat_trust_restored=True,
            push_slots_update=lambda: None,
            notify=lambda *_a: None,
        )
        assert await yolo_migration.apply_pending(state) is False
        saved = json.loads(config_path().read_text()) if config_path().exists() else {}
        assert saved.get("dashboard", {}).get("default_approval_mode") != "trust"
        mode_scope.apply_all_chats.assert_not_awaited()
        assert yolo_migration.pending() is False and yolo_migration.notice_pending() is False

    @pytest.mark.asyncio
    async def test_a_move_whose_trust_could_not_be_saved_first_stays_owed(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
        monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=1))
        monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=False))
        yolo_migration.mark("test")
        notes: list[tuple] = []
        state = SimpleNamespace(
            _slots={},
            _chat_trust_restored=True,
            push_slots_update=lambda: None,
            notify=lambda *a: notes.append(a),
        )
        assert await yolo_migration.apply_pending(state) is False
        mode_scope._write_default.assert_not_awaited()
        mode_scope.apply_all_chats.assert_not_awaited()
        assert yolo_migration.pending() is True
        assert notes and notes[0][2] == kept_grants.NOT_SAVED

    @pytest.mark.asyncio
    async def test_a_new_chat_that_cannot_hold_approve_for_me_saves_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_default_mode, crewmate_approval, instance_pane_marker

        monkeypatch.setattr(instance_pane_marker, "relayed_by_pane", lambda _r: False)
        monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda *_a: "")
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "approve_for_me_eligible", AsyncMock(return_value=False))
        monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))
        slot = _slot(SESSION)
        state = SimpleNamespace()
        assert await chat_default_mode._seed_approve_for_me(state, None, slot, None, None) == ""
        mode_scope.save_widening.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_new_chat_on_approve_for_me_is_saved_before_it_is_on(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_default_mode, crewmate_approval, instance_pane_marker

        monkeypatch.setattr(instance_pane_marker, "relayed_by_pane", lambda _r: False)
        monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda *_a: "")
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "approve_for_me_eligible", AsyncMock(return_value=True))
        monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=False))
        monkeypatch.setattr(mode_scope, "approve_for_me_on", AsyncMock(return_value=True))
        slot = _slot(SESSION)
        assert (
            await chat_default_mode._seed_approve_for_me(SimpleNamespace(), None, slot, None, None)
            == ""
        )
        mode_scope.save_widening.assert_awaited_once()
        mode_scope.approve_for_me_on.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_move_whose_done_record_the_disk_refused_says_not_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
        monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=1))
        yolo_migration.mark("test")
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
        notes: list[tuple] = []
        state = SimpleNamespace(
            _slots={},
            _chat_trust_restored=True,
            push_slots_update=lambda: None,
            notify=lambda *a: notes.append(a),
        )
        assert await yolo_migration.apply_pending(state) is True
        assert notes and notes[0][2] == kept_grants.NOT_SAVED
        # The move ran: this process never runs it again over a newer pick, and
        # its banner is still shown.
        assert yolo_migration.pending() is False and yolo_migration.notice_pending() is True
        assert await yolo_migration.apply_pending(state) is False
        assert mode_scope.apply_all_chats.await_count == 1

    @pytest.mark.asyncio
    async def test_a_press_whose_cancel_the_disk_refused_is_not_overwritten_by_the_move(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        applied: list[str] = []

        async def _apply(_state, mode, *_a, **_kw):
            applied.append(mode)
            return 1

        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
        monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
        yolo_migration.mark("test")
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        state = SimpleNamespace(_slots={}, push_slots_update=lambda: None, notify=lambda *_a: None)
        # The owner presses All chats Normal while the chats are still restoring.
        answer = await mode_scope._press_all_chats(state, "normal", None, None)
        assert answer.status == 503
        state._chat_trust_restored = True
        assert await yolo_migration.apply_pending(state) is False
        assert applied == []

    @pytest.mark.asyncio
    async def test_a_cancel_the_disk_refused_says_not_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
        monkeypatch.setattr(mode_scope, "apply_all_chats", AsyncMock(return_value=0))
        yolo_migration.mark("test")
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        notes: list[tuple] = []
        state = SimpleNamespace(
            _slots={}, push_slots_update=lambda: None, notify=lambda *a: notes.append(a)
        )
        # Refused like Off: a restart could move every chat to Trust over this press.
        answer = await mode_scope._press_all_chats(state, "normal", None, None)
        assert answer.status == 503 and _body(answer)["code"] == mode_scope.NOT_SAVED_CODE
        mode_scope._write_default.assert_not_awaited()
        mode_scope.apply_all_chats.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_off_after_a_refused_drop_retries_the_drop(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock(return_value=True))
        yolo_migration.mark("test")
        disk_ok = False
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: disk_ok)
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: disk_ok)
        state = SimpleNamespace(_slots={}, push_slots_update=lambda: None, notify=lambda *a: None)
        # The record may still name the move: a retried Off is refused until the drop holds.
        for _ in range(2):
            answer = await mode_scope._press_off(state, None)
            assert answer.status == 503
        mode_scope._write_default.assert_not_awaited()
        disk_ok = True
        answer = await mode_scope._press_off(state, None)
        assert answer.status == 200
        assert mode_scope._write_default.await_args.args == ("off",)

    @pytest.mark.asyncio
    async def test_an_off_after_boot_failed_to_drop_the_move_retries_the_drop(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock(return_value=True))
        yolo_migration.mark("test")
        disk_ok = False
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: disk_ok)
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: disk_ok)
        # Boot drops the move itself (a newer off-switch), and the disk refuses it.
        assert yolo_migration._write(False, False) is False
        state = SimpleNamespace(_slots={}, push_slots_update=lambda: None, notify=lambda *a: None)
        assert (await mode_scope._press_off(state, None)).status == 503
        disk_ok = True
        assert (await mode_scope._press_off(state, None)).status == 200

    @pytest.mark.asyncio
    async def test_a_declared_grant_this_start_armed_is_never_moved_to_trust(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        applied: list[str] = []
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())

        async def _apply(_state, mode):
            applied.append(mode)
            return 1

        monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
        yolo_migration.mark("test")
        assert so.safety_override().activate_declared("cli").active is True
        state = SimpleNamespace(
            _slots={}, _chat_trust_restored=True, push_slots_update=lambda: None
        )
        assert await yolo_migration.apply_pending(state) is False
        assert applied == [] and so.safety_override().has_grant() is True
        assert yolo_migration.pending() is False and yolo_migration.notice_pending() is False

    def test_an_old_record_under_a_declared_grant_marks_no_move(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew import kept_yolo

        assert so.safety_override().activate_declared("cli").active is True
        body = {"source": "dashboard", "permanent": True, "expires_at": 0, "activated_at": 1.0}
        assert kept_yolo._restore(body, 0) is None
        assert yolo_migration.pending() is False

    @pytest.mark.asyncio
    async def test_the_banner_says_normal_when_the_policy_keeps_trust_off(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        applied: list[str] = []

        async def _apply(_state, mode):
            applied.append(mode)
            return 1

        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: False)
        monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
        yolo_migration.mark("test")
        state = SimpleNamespace(
            _slots={}, _chat_trust_restored=True, push_slots_update=lambda: None
        )
        assert await yolo_migration.apply_pending(state) is True
        assert applied == [] and yolo_migration.pending() is False
        assert yolo_migration.notice_pending() is True
        assert yolo_migration.notice_kept_normal() is True
        # The next process reads the same banner back from the signed record (off the
        # loop: on it, a cold read waits for the boot's own read).
        yolo_migration._reset_for_tests()
        assert yolo_migration.notice_kept_normal() is False
        assert await asyncio.to_thread(yolo_migration.notice_kept_normal) is True

    @pytest.mark.asyncio
    async def test_the_banner_waits_for_the_moves_outcome_and_the_loop_never_waits(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        import threading

        yolo_migration.mark("test")
        assert yolo_migration.pending() is True
        assert yolo_migration.notice_pending() is False  # nothing moved yet
        # A record write holding the lock never makes the status read wait.
        held = threading.Event()
        release = threading.Event()

        def _hold() -> None:
            with yolo_migration._lock:
                held.set()
                assert release.wait(5)

        worker = threading.Thread(target=_hold)
        worker.start()
        try:
            assert held.wait(5)
            assert yolo_migration.notice_pending() is False
        finally:
            release.set()
            worker.join(5)
        assert not worker.is_alive()

    @pytest.mark.asyncio
    async def test_a_failing_move_reports_false(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock(side_effect=OSError))
        yolo_migration.mark("test")
        state = SimpleNamespace(
            _slots={}, _chat_trust_restored=True, push_slots_update=lambda: None
        )
        assert await yolo_migration.apply_pending(state) is False

    def test_a_failed_audit_of_the_mark_never_raises(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        def _broken():
            raise RuntimeError("audit down")

        monkeypatch.setattr(so, "sel", _broken)
        yolo_migration.mark("test")
        assert yolo_migration.pending() is True
