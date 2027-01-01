"""Change cards: the guarded Undo of a schedule edit, a denied rule, a trust grant, a
saved workflow and a script hook.

Each Undo reverses only what the card's apply left. The post-apply read records a
fingerprint (a schedule's revision, the rule, grant, workflow or hook), the card's
Undo step arms it, and the real route compares it under the lock it writes under:
another tab's edit made since, even inside the window between the Undo's pre-check
and its write, is refused with ``changed_since_apply`` and kept.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from change_cards_helpers import SK, SLOT, FakeState, _card_headers, _fake_auth

from kiro_crew import change_card_catalog as catalog
from kiro_crew import change_card_undo_plans
from kiro_crew.cron import CronPendingMismatch, CronService
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard import guarded_undo_readers
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import change_cards_step_keys as step_keys
from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard
from kiro_crew.hooks import ScriptHookStore
from kiro_crew.workflows import library as workflow_library
from kiro_crew.workflows.library import WorkflowDefinitionLibrary
from kiro_crew.workflows.service import WorkflowService

SOURCE_V1 = (
    'META = {"name": "investigate", "description": "Find the cause"}\n'
    "async def workflow(ctx):\n"
    "    ctx.log('hi')\n"
    "    return 1\n"
)
SOURCE_V2 = SOURCE_V1.replace("ctx.log('hi')", "ctx.log('revision two')")
HOOK_FIELDS = {
    "name": "No git checkout",
    "event": "PreToolUse",
    "matcher": "execute_bash",
    "command": "grep -q 'git checkout' && exit 2 || exit 0",
}


@pytest.fixture(autouse=True)
def _quiet_records(tmp_path, _floor_monkeypatch):
    """Keep the audit, the memory line and the shipped built-in workflows out of the run."""

    class _Null:
        def log_api_access(self, **_kw):
            return None

    class _Mem:
        def append_history(self, entry: str) -> None:
            return None

    from kiro_crew import context
    from kiro_crew.dashboard import handlers as handlers_pkg
    from kiro_crew.dashboard.handlers import security, workflows

    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    _floor_monkeypatch.setattr(routes, "sel", lambda: _Null())
    _floor_monkeypatch.setattr(security, "_sel", lambda: _Null())
    _floor_monkeypatch.setattr(workflows, "_sel", lambda: _Null())
    _floor_monkeypatch.setattr(handlers_pkg, "sel", lambda: _Null())
    _floor_monkeypatch.setattr(
        context.ContextBuilder, "get_memory_for", staticmethod(lambda *a, **k: _Mem())
    )
    _floor_monkeypatch.setattr(workflow_library, "BUILTIN_WORKFLOWS_DIR", tmp_path / "no-builtins")


class _State(FakeState):
    """The slice of ``DashboardState`` the card routes and the guarded routes read."""

    def __init__(self, store: CardStore, **extra: Any) -> None:
        super().__init__(store)
        self.conversation_log = None
        self.push_slots_update = mock.MagicMock()
        self._hook_store = None
        for key, value in extra.items():
            setattr(self, key, value)

    def push_refresh(self, kind: str) -> None:
        self.frames.append(("refresh", {"kind": kind}))


class _NoSessions:
    """The workflow service under test never opens a session."""


def _app(state: _State) -> web.Application:
    from kiro_crew.dashboard.handlers import hooks_scripts, security, workflows
    from kiro_crew.dashboard.handlers.cron import api_cron_update

    app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
    app["state"] = state
    routes.register_change_card_routes(app)
    app.router.add_patch("/api/crons/{job_id}", api_cron_update)
    app.router.add_post("/api/security/denied-commands/user", security.api_denied_command_user_add)
    app.router.add_delete(
        "/api/security/denied-commands/user/{id}", security.api_denied_command_user_delete
    )
    app.router.add_post("/api/security/trusted-apps/{name}", security.api_trusted_app_grant)
    app.router.add_delete("/api/security/trusted-apps/{name}", security.api_trusted_app_revoke)
    app.router.add_delete(
        "/api/workflows/definitions/{workflow_ref}", workflows.api_workflow_definition_remove
    )
    app.router.add_delete("/api/hooks/{hook_id}", hooks_scripts.api_hook_detail)
    return app


def _applied(
    store: CardStore,
    kind: str,
    raw: dict[str, Any],
    before: dict[str, Any],
    evidence: dict[str, Any],
    state: _State,
) -> dict[str, Any]:
    """An applied card, recorded as ``_complete`` leaves it, from the real post-apply read."""
    p = catalog.validate_params(kind, raw)
    preview = catalog.build_preview(kind, p, before, {})
    assert "undo_unavailable_reason" not in preview
    rec = store.propose(
        slot_key=SLOT,
        session_key=SK,
        kind=kind,
        params=p,
        reason="you asked for it",
        preview=preview,
        before=before,
        context={},
    )
    store.begin_step(rec, revision=rec["revision"], op="apply", index=0)
    store.record_success(rec, op="apply", index=0, evidence=evidence)
    after = asyncio.run(cards.read_state(kind, p, rec["evidence"], state=state, app=None))
    undo, reason = catalog.build_undo(
        kind, p, before, rec["evidence"], 1, {"rule_id": after.get("id")}
    )
    assert undo is not None, reason
    assert cards.after_shows_the_write(kind, p, after, rec["evidence"]), after
    store.complete_apply(rec, after=after, undo=undo, undo_reason=reason)
    return store.public(rec)


def _undo(state: _State, card: dict[str, Any], edit=None) -> tuple[int, dict[str, Any]]:
    """Press Undo; *edit*, when given, is awaited in the flush between pre-check and write."""
    store = state._change_card_store
    real_flush = store.flush
    ran = {"edit": edit is None}

    async def flush_then_edit(*a, **k):
        out = await real_flush(*a, **k)
        if not ran["edit"]:
            ran["edit"] = True
            await edit()
        return out

    (undo_step,) = card["plan"]["undo"]

    async def main():
        async with TestClient(TestServer(_app(state))) as client:
            with mock.patch.object(store, "flush", flush_then_edit):
                resp = await client.request(
                    undo_step["method"],
                    undo_step["path"],
                    json=undo_step.get("body"),
                    headers=_card_headers(card, op="undo", step=0),
                )
                data = await resp.json()
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return resp.status, data

    status, data = asyncio.run(main())
    assert ran["edit"], "the racing edit must have run in the flush window"
    return status, data


# ── the plans ──


_KINDS = [
    (
        "schedule.update",
        {"id": "j1", "fields": {"message": "new text"}},
        {"exists": True, "fields": {"message": "old text"}},
        {},
        {},
        ("PATCH", "/api/crons/j1"),
    ),
    (
        "denied_command",
        {"action": "add", "pattern": "curl evil.example", "note": "n"},
        {"exists": False},
        {},
        {"rule_id": "r1"},
        ("DELETE", "/api/security/denied-commands/user/r1"),
    ),
    (
        "trust.app",
        {"name": "radar"},
        {"trusted": False},
        {},
        {},
        ("DELETE", "/api/security/trusted-apps/radar"),
    ),
    (
        "workflow.save",
        {"source": SOURCE_V1, "name": "Investigate", "slug": "investigate"},
        {"slug": "investigate", "slug_taken": False},
        {"id": "wfd_1"},
        {},
        ("DELETE", "/api/workflows/definitions/wfd_1?expected_id=wfd_1"),
    ),
]


@pytest.mark.parametrize(("kind", "raw", "before", "evidence", "context", "want"), _KINDS)
def test_each_guarded_kind_offers_an_undo_through_a_hooked_route(
    kind, raw, before, evidence, context, want
):
    p = catalog.validate_params(kind, raw)
    preview = catalog.build_preview(kind, p, before, {})
    assert "undo_unavailable_reason" not in preview
    assert not catalog.offers_no_undo(kind, p)
    plan, reason = catalog.build_undo(kind, p, before, [evidence], 1, context)
    assert reason is None and plan is not None
    (undo_step,) = plan
    assert (undo_step["method"], undo_step["path"]) == want
    assert catalog.step_names_hooked_route(undo_step["method"], undo_step["path"].split("?")[0])


def test_a_hook_cards_undo_deletes_the_hook_the_create_returned():
    created = {"id": "x1", "name": "n"}
    evidence = catalog.extract_evidence("hook.create", "apply", 0, {"ok": True, "hook": created})
    assert evidence == {"id": "x1"}
    plan, reason = catalog.build_undo("hook.create", {}, {}, [evidence], 1)
    assert reason is None and plan == [{"method": "DELETE", "path": "/api/hooks/x1", "body": None}]


def test_a_saved_workflows_id_is_the_evidence_its_undo_removes():
    reply = {"ok": True, "definition": {"id": "wfd_1", "revision": 1, "source": SOURCE_V1}}
    assert catalog.extract_evidence("workflow.save", "apply", 0, reply) == {"id": "wfd_1"}
    assert catalog.extract_evidence("workflow.save", "apply", 0, {"ok": True}) == {}


@pytest.mark.parametrize(
    ("kind", "raw", "context"),
    [
        ("workflow.save", {"source": SOURCE_V1, "name": "Investigate"}, {}),
        ("hook.create", {}, {}),
        ("denied_command", {"action": "add", "pattern": "x", "note": ""}, {}),
    ],
)
def test_an_undo_without_the_made_id_is_withheld(kind, raw, context):
    p = catalog.validate_params(kind, raw) if raw else raw
    plan, reason = change_card_undo_plans.build_undo(kind, p, {}, [{}], context)
    assert plan is None and reason == "identity_unknown"


def test_the_two_new_undo_routes_are_hooked_but_write_no_memory_line():
    for route in (
        ("DELETE", "/api/workflows/definitions/{workflow_ref}"),
        ("DELETE", "/api/hooks/{hook_id}"),
    ):
        assert route in catalog.HOOKED_ROUTES
        assert route not in catalog.MEMORY_ROUTES


# ── the reads ──


@pytest.mark.parametrize(
    ("kind", "params", "present"),
    [
        ("trust.app", {"name": "radar"}, {"trusted": True}),
        ("denied_command", {"action": "add"}, {"exists": True}),
        ("workflow.save", {}, {"exists": True}),
        ("hook.create", {}, {"exists": True}),
    ],
)
def test_an_after_read_without_a_fingerprint_offers_no_undo(kind, params, present):
    assert cards.after_shows_the_write(kind, params, {**present, "fingerprint": "f"}, [{}])
    assert not cards.after_shows_the_write(kind, params, present, [{}])
    assert not cards.after_shows_the_write(kind, params, {"fingerprint": "f"}, [{}])


def test_a_denied_rule_reads_the_same_from_the_store_and_the_snapshot():
    from kiro_crew.dashboard.handlers.security import build_denied_commands_snapshot

    stored = {"id": "u1", "pattern": "curl evil.example", "enabled": "false"}
    home = Path(os.environ["KIROCREW_HOME"])
    (home / "denied_commands.json").write_text(json.dumps({"user_added": [stored]}))
    (row,) = build_denied_commands_snapshot()["user_added"]
    assert undo_guard.denied_rule_fingerprint(stored) == undo_guard.denied_rule_fingerprint(row)
    edited = {**stored, "note": "kept by another tab"}
    assert undo_guard.denied_rule_fingerprint(edited) != undo_guard.denied_rule_fingerprint(row)
    state = guarded_undo_readers.denied_rule_state([row], "curl evil.example")
    assert state["exists"] and state["id"] == "u1" and state["fingerprint"]


def test_a_hook_cards_preview_ignores_the_label_but_its_undo_compares_the_hook():
    label_then, label_now = {"bot_name": "Ray Bot"}, {"bot_name": "Ray"}
    assert cards.comparable_state("hook.create", label_then) is None
    assert not cards.undo_snapshot_changed("hook.create", label_now, label_then)
    made = {"exists": True, "id": "x1", "fingerprint": "a"}
    assert cards.undo_snapshot_changed("hook.create", {**made, "fingerprint": "b"}, made)
    assert cards.undo_snapshot_changed("hook.create", {"exists": False, "id": "x1"}, made)
    assert not cards.undo_snapshot_changed("hook.create", dict(made), made)


def test_a_hook_fingerprint_ignores_its_run_record():
    store = ScriptHookStore(Path(os.environ["KIROCREW_HOME"]))
    hook = store.create(dict(HOOK_FIELDS))
    before = undo_guard.hook_fingerprint(hook)
    hook.run_count, hook.last_status, hook.last_run = 3, "ok", 12.0
    assert undo_guard.hook_fingerprint(hook) == before
    store.update(hook.id, {"command": "exit 0"})
    assert undo_guard.hook_fingerprint(store.get(hook.id)) != before


# ── the stores' compare-and-set ──


def test_a_cron_update_pinned_to_a_revision_refuses_a_job_changed_since(tmp_path):
    service = CronService(base_dir=tmp_path / "crons")
    job = service.add_job("daily", "run", cron_expr="0 9 * * *")
    revision = cards.cron_job_revision(job)
    service.update_job(job.id, name="renamed by another tab")
    with pytest.raises(CronPendingMismatch):
        service.update_job(
            job.id,
            message="restored",
            expect_revision=revision,
            revision_of=cards.cron_job_revision,
        )
    assert service.get_job(job.id).message == "run"
    fresh = cards.cron_job_revision(service.get_job(job.id))
    service.update_job(
        job.id, message="restored", expect_revision=fresh, revision_of=cards.cron_job_revision
    )
    assert service.get_job(job.id).message == "restored"


def test_a_guarded_hook_delete_keeps_a_hook_that_no_longer_holds(tmp_path):
    store = ScriptHookStore(tmp_path)
    hook = store.create(dict(HOOK_FIELDS))
    assert store.delete(hook.id, still=lambda h: False) is None
    assert store.get(hook.id) is not None
    assert store.delete(hook.id, still=lambda h: True) is True
    assert store.get(hook.id) is None
    assert store.delete(hook.id, still=lambda h: True) is False


# ── the arming ──


@pytest.mark.parametrize(
    ("kind", "params", "plan_step", "key", "after"),
    [
        (
            "schedule.update",
            {"id": "j1"},
            {"method": "PATCH", "path": "/api/crons/j1"},
            routes.REQ_CARD_UNDO_CRON_EXPECT,
            {"revision": "r1"},
        ),
        (
            "denied_command",
            {"action": "add"},
            {"method": "DELETE", "path": "/api/security/denied-commands/user/u1"},
            undo_guard.REQ_CARD_UNDO_FINGERPRINT,
            {"fingerprint": "f1"},
        ),
        (
            "trust.app",
            {"name": "radar"},
            {"method": "DELETE", "path": "/api/security/trusted-apps/radar"},
            undo_guard.REQ_CARD_UNDO_FINGERPRINT,
            {"fingerprint": "f1"},
        ),
        (
            "workflow.save",
            {},
            {"method": "DELETE", "path": "/api/workflows/definitions/wfd_1"},
            undo_guard.REQ_CARD_UNDO_FINGERPRINT,
            {"fingerprint": "f1"},
        ),
        (
            "hook.create",
            {},
            {"method": "DELETE", "path": "/api/hooks/x1"},
            undo_guard.REQ_CARD_UNDO_FINGERPRINT,
            {"fingerprint": "f1"},
        ),
    ],
)
def test_an_undo_step_arms_what_the_apply_recorded_and_fails_closed_without_it(
    kind, params, plan_step, key, after
):
    (value,) = after.values()
    for recorded, armed in ((after, value), ({}, None)):
        request: dict[str, Any] = {}
        rec = {"id": "c1", "kind": kind, "params": params, "after": recorded}
        step_keys._arm_card_undo_cron_guard(request, rec, catalog.OP_UNDO, plan_step)
        if armed is None:
            assert request[key] not in ("", None) and request[key] != value
        else:
            assert request[key] == armed
    # The apply of the same route arms nothing.
    request = {}
    rec = {"id": "c1", "kind": kind, "params": params, "after": after}
    step_keys._arm_card_undo_cron_guard(request, rec, catalog.OP_APPLY, plan_step)
    assert key not in request


# ── end to end: the real routes behind the card's Undo ──


def _schedule_card(tmp_path):
    service = CronService(base_dir=tmp_path / "crons")
    job = service.add_job("daily", "run", cron_expr="0 9 * * *")
    store = CardStore(tmp_path / "c.json")
    state = _State(store, crons=service)
    raw = {"id": job.id, "fields": {"message": "new text"}}
    before = asyncio.run(cards.read_state("schedule.update", raw, [], state=state, app=None))
    service.update_job(job.id, message="new text")  # the card's apply
    return service, state, _applied(store, "schedule.update", raw, before, {}, state)


@pytest.mark.parametrize("field", ["message", "name"])
def test_a_schedule_update_over_an_empty_message_or_name_offers_no_undo(tmp_path, field):
    # The update route reads an empty name or message as "leave it", so an Undo that
    # sent the empty value back would leave the new one in place and say it undid it.
    p = catalog.validate_params("schedule.update", {"id": "j1", "fields": {field: "new"}})
    plan, reason = catalog.build_undo(
        "schedule.update", p, {"exists": True, "fields": {field: ""}}, [{}], 1
    )
    assert (plan, reason) == (None, "identity_unknown")
    # A value that was there is written back.
    plan, reason = catalog.build_undo(
        "schedule.update", p, {"exists": True, "fields": {field: "old"}}, [{}], 1
    )
    assert reason is None and plan[0]["body"] == {field: "old"}
    # And the route does leave an empty one alone: the reason there is no Undo.
    service = CronService(base_dir=tmp_path / "crons")
    job = service.add_job("daily", "run", cron_expr="0 9 * * *")
    service.update_job(job.id, **{field: ""})
    assert (service.get_job(job.id).name, service.get_job(job.id).message) == ("daily", "run")


def test_undo_restores_a_schedule_update(tmp_path):
    service, state, card = _schedule_card(tmp_path)
    job_id = card["params"]["id"]
    status, data = _undo(state, card)
    assert status == 200, data
    assert service.get_job(job_id).message == "run"


def test_undo_refuses_when_the_schedule_changed_since_the_apply(tmp_path):
    service, state, card = _schedule_card(tmp_path)
    job_id = card["params"]["id"]

    async def rename():
        service.update_job(job_id, name="renamed by another tab")

    status, data = _undo(state, card, rename)
    assert status == 409 and data["code"] == "changed_since_apply", data
    survivor = service.get_job(job_id)
    assert (survivor.name, survivor.message) == ("renamed by another tab", "new text")


def _denied_card(tmp_path):
    from kiro_crew.dashboard.handlers import security

    store = CardStore(tmp_path / "c.json")
    state = _State(store)
    raw = {"action": "add", "pattern": "curl evil.example", "note": "n"}
    before = asyncio.run(cards.read_state("denied_command", raw, [], state=state, app=None))

    async def add():
        def mutate(denied: dict) -> None:
            denied.setdefault("user_added", []).append(
                {"id": "u1", "pattern": raw["pattern"], "note": raw["note"], "enabled": True}
            )

        await security._write_denied_state(mutate)

    asyncio.run(add())  # the card's apply
    return state, _applied(store, "denied_command", raw, before, {}, state)


def _user_rules() -> list[dict[str, Any]]:
    from kiro_crew.dashboard.handlers.security import build_denied_commands_snapshot

    return build_denied_commands_snapshot()["user_added"]


def test_undo_restores_a_denied_rule_add(tmp_path):
    state, card = _denied_card(tmp_path)
    status, data = _undo(state, card)
    assert status == 200, data
    assert _user_rules() == []


def test_undo_refuses_when_the_denied_rule_changed_since_the_apply(tmp_path):
    from kiro_crew.dashboard.handlers import security

    state, card = _denied_card(tmp_path)

    async def edit_note():
        def mutate(denied: dict) -> None:
            denied["user_added"][0]["note"] = "kept by another tab"

        await security._write_denied_state(mutate)

    status, data = _undo(state, card, edit_note)
    assert status == 409 and data["code"] == "changed_since_apply", data
    assert [r["note"] for r in _user_rules()] == ["kept by another tab"]


def _trust_card(tmp_path):
    from trusted_apps_api_helpers import _install

    _install(tmp_path, "radar")
    store = CardStore(tmp_path / "c.json")
    state = _State(store)
    raw = {"name": "radar"}
    before = asyncio.run(cards.read_state("trust.app", raw, [], state=state, app=None))

    async def grant():
        async with TestClient(TestServer(_app(state))) as client:
            r = await client.post(
                "/api/security/trusted-apps/radar", headers={"X-Test-Auth": "owner"}
            )
            assert r.status == 200, await r.text()

    asyncio.run(grant())  # the card's apply
    return state, _applied(store, "trust.app", raw, before, {}, state)


def _trusted() -> list[str]:
    from kiro_crew.dashboard.handlers.security import build_trusted_apps_snapshot

    return build_trusted_apps_snapshot()["apps"]


def test_undo_restores_a_trust_grant(tmp_path):
    state, card = _trust_card(tmp_path)
    assert _trusted() == ["radar"]
    status, data = _undo(state, card)
    assert status == 200, data
    assert _trusted() == []


def test_undo_refuses_when_the_trust_grant_changed_since_the_apply(tmp_path):
    from kiro_crew.config.loader import config_path

    state, card = _trust_card(tmp_path)

    async def rebind():
        # The grant revoked and made again for other code: a repository binding now.
        raw = json.loads(config_path().read_text())
        raw["agent"]["apps_trusted_repositories"] = {"radar": "someone/else"}
        config_path().write_text(json.dumps(raw))

    status, data = _undo(state, card, rebind)
    assert status == 409 and data["code"] == "changed_since_apply", data
    assert "radar" in json.loads(config_path().read_text())["agent"]["apps_trusted"]


def _workflow_card(tmp_path):
    svc = WorkflowService(
        sessions=_NoSessions(),
        persist=False,
        definition_library=WorkflowDefinitionLibrary(tmp_path / "lib"),
    )
    store = CardStore(tmp_path / "c.json")
    state = _State(store, workflow_service=svc)
    raw = {"source": SOURCE_V1, "name": "Investigate", "slug": "investigate"}
    before = asyncio.run(cards.read_state("workflow.save", raw, [], state=state, app=None))
    saved = svc.save_definition(SOURCE_V1, name="Investigate", slug="investigate", exact_slug=True)
    evidence = catalog.extract_evidence("workflow.save", "apply", 0, saved)
    card = _applied(store, "workflow.save", raw, before, evidence, state)
    return svc, state, card, evidence["id"]


def test_undo_restores_a_workflow_save(tmp_path):
    svc, state, card, workflow_id = _workflow_card(tmp_path)
    status, data = _undo(state, card)
    assert status == 200, data
    assert svc.get_definition(workflow_id) is None


def test_undo_refuses_when_the_workflow_changed_since_the_apply(tmp_path):
    svc, state, card, workflow_id = _workflow_card(tmp_path)

    async def save_again():
        out = svc.update_definition(workflow_id, source=SOURCE_V2, expected_revision=1)
        assert out["ok"], out

    status, data = _undo(state, card, save_again)
    assert status == 409 and data["code"] == "changed_since_apply", data
    assert svc.get_definition(workflow_id)["revision"] == 2


def _hook_card(tmp_path):
    store = CardStore(tmp_path / "c.json")
    hooks = ScriptHookStore(tmp_path / "hooks")
    state = _State(store, _hook_store=hooks)
    raw = {
        "name": "No git checkout",
        "does": "Stops git checkout in the repository",
        "matcher": "execute_bash",
        "command": HOOK_FIELDS["command"],
        "offer_bot": "",
        "offer_folder": "",
        "scope_bot": "",
        "scope_folder": "",
    }
    p = catalog.validate_params("hook.create", raw)
    before = {"bot_name": None}
    hook = hooks.create(dict(HOOK_FIELDS))  # the card's apply
    evidence = catalog.extract_evidence(
        "hook.create", "apply", 0, {"ok": True, "hook": hook.to_dict()}
    )
    return hooks, state, _applied(store, "hook.create", p, before, evidence, state), hook.id


def test_undo_restores_a_hook_create(tmp_path):
    hooks, state, card, _hook_id = _hook_card(tmp_path)
    status, data = _undo(state, card)
    assert status == 200, data
    assert hooks.list_all() == []


def test_undo_refuses_when_the_hook_changed_since_the_apply(tmp_path):
    hooks, state, card, hook_id = _hook_card(tmp_path)

    async def edit():
        hooks.update(hook_id, {"command": "exit 0"})

    status, data = _undo(state, card, edit)
    assert status == 409 and data["code"] == "changed_since_apply", data
    assert hooks.get(hook_id).command == "exit 0"


# ── a card stored by a build that offered these kinds no Undo ──


_HOOK_RAW = {
    "name": "No git checkout",
    "does": "Stops git checkout in the repository",
    "matcher": "execute_bash",
    "command": HOOK_FIELDS["command"],
    "offer_bot": "",
    "offer_folder": "",
    "scope_bot": "",
    "scope_folder": "",
}


@pytest.mark.parametrize(
    ("kind", "raw", "before"),
    [(k, raw, before) for k, raw, before, *_rest in _KINDS]
    + [("hook.create", _HOOK_RAW, {"bot_name": None})],
)
@pytest.mark.parametrize("status", ["pending", "failed", "cancelled", "expired"])
def test_a_pending_card_the_older_build_stored_without_an_undo_survives_a_reload(
    kind, raw, before, status
):
    p = catalog.validate_params(kind, raw)
    preview = catalog.build_preview(kind, p, before, {})
    # The older build marked these kinds "no Undo" at preview.
    preview["undo_unavailable_reason"] = "no_identity_check"
    rec = CardStore(None).propose(
        slot_key=SLOT,
        session_key=SK,
        kind=kind,
        params=p,
        reason="you asked for it",
        preview=preview,
        before=before,
        context={},
    )
    stored = json.loads(json.dumps({**rec, "status": status}))
    loaded = cards.rebuild_record(stored)
    assert loaded is not None, "an upgrade must not drop a card still awaiting its press"
    # It now carries this build's reason: none, so the press arms a guarded Undo.
    assert loaded.get("undo_unavailable_reason") is None
    # Another stored reason is still a mismatch, and drops the record.
    assert cards.rebuild_record({**stored, "undo_unavailable_reason": "identity_unknown"}) is None


@pytest.mark.parametrize("status", ["pending", "applied"])
def test_a_trust_card_stored_before_its_snapshot_named_the_repository_survives_a_reload(status):
    # The older build's snapshot held only ``trusted``; its card sent the repository its
    # parameters named, and a reload keeps that card and that repository.
    repository = "https://github.com/acme/notes-pad"
    p = catalog.validate_params("trust.app", {"name": "notes-pad", "repository": repository})
    preview = catalog.build_preview(
        "trust.app", p, {"trusted": False, "known": True, "repository": repository}, {}
    )
    rec = CardStore(None).propose(
        slot_key=SLOT,
        session_key=SK,
        kind="trust.app",
        params=p,
        reason="you asked for it",
        preview=preview,
        before={"trusted": False},
        context={},
    )
    stored = json.loads(json.dumps({**rec, "status": status}))
    loaded = cards.rebuild_record(stored)
    assert loaded is not None, "an upgrade must not drop a trust card it stored"
    assert {"field": "app_trust", "label": "Code from", "after": repository} in loaded["changes"]
    # Its press is rebuilt from the stored snapshot, and sends that repository.
    plan = catalog.build_preview("trust.app", p, loaded["before"], {})["apply"]
    assert plan[0]["body"] == {"repository": repository}


def test_moving_a_denied_rule_to_another_stop_or_letting_apps_run_a_workflow_is_an_edit():
    from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard

    rule = {"id": "u1", "pattern": "wipefs", "note": "", "enabled": True}
    assert undo_guard.denied_rule_fingerprint(rule) == undo_guard.denied_rule_fingerprint(rule, "")
    assert undo_guard.denied_rule_fingerprint(rule, "trust") != undo_guard.denied_rule_fingerprint(
        rule, "yolo"
    )
    saved = {"id": "w1", "revision": 2, "content_hash": "h"}
    allowed = {**saved, "apps_allowed_revision": 2}
    assert undo_guard.workflow_fingerprint(saved) == undo_guard.workflow_fingerprint(
        {**saved, "apps_allowed_revision": 0}
    )
    assert undo_guard.workflow_fingerprint(saved) != undo_guard.workflow_fingerprint(allowed)
