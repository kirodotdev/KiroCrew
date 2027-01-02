"""Tests for the authenticated onboarding import API."""

from __future__ import annotations

import asyncio
import importlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from config_pending_helpers import dashboard_refusal_layer, make_config_json_pending

from kiro_crew.dashboard import handlers
from kiro_crew.onboarding_sources import gemini as gemini_source


class _AuditLog:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_api_access(self, **event: Any) -> None:
        self.events.append(event)


# Keep apply_import's MCP sidecar lock off the real ~/.kiro/settings (see the
# shared fixture in test/conftest.py).
pytestmark = pytest.mark.usefixtures("isolate_mcp_host_paths")


def _handler_module():
    return importlib.import_module("kiro_crew.dashboard.handlers.onboarding_import")


def _make_app(
    module, state: object | None = None, *, owner_id: str | None = "owner"
) -> web.Application:
    @web.middleware
    async def test_auth(request: web.Request, handler):
        caller = request.headers.get("X-Test-User")
        if caller:
            request["user"] = caller
        request["app"] = request.headers.get("X-Test-App", "")
        return await handler(request)

    app = web.Application(middlewares=[test_auth])
    resolved_state = state if state is not None else SimpleNamespace()
    # The handler tests exercise their own subject through the owner gate, so a
    # fixture caller of "owner" is paired with the matching configured owner
    # (the dashboard_owner_helpers.as_owner pattern, inline).
    if owner_id is not None:
        resolved_state.owner_id = owner_id
    app["state"] = resolved_state
    app.router.add_get("/api/onboarding/import/scan", module.api_onboarding_import_scan)
    app.router.add_post("/api/onboarding/import/apply", module.api_onboarding_import_apply)
    app.router.add_put("/api/onboarding/import/state", module.api_onboarding_import_state)
    return app


def test_handlers_package_exports_onboarding_import_endpoints() -> None:
    assert handlers.api_onboarding_import_scan is not None
    assert handlers.api_onboarding_import_apply is not None
    assert handlers.api_onboarding_import_state is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/onboarding/import/scan"),
        ("post", "/api/onboarding/import/apply"),
        ("put", "/api/onboarding/import/state"),
    ],
)
async def test_all_onboarding_import_endpoints_require_authentication(
    monkeypatch, method: str, path: str
) -> None:
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await getattr(client, method)(path, json={})
        response_body = await response.json()

    assert response.status == 401
    assert response_body == {"error": "authentication required", "code": "auth_required"}
    assert audit.events[-1]["outcome"] == "denied"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/onboarding/import/scan"),
        ("post", "/api/onboarding/import/apply"),
        ("put", "/api/onboarding/import/state"),
    ],
)
async def test_all_onboarding_import_endpoints_refuse_non_owner(
    monkeypatch, method: str, path: str
) -> None:
    """A non-owner dashboard subject is refused on every onboarding import route."""
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)
    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(
            preview_import=lambda *args, **kwargs: {"sources": []},
            apply_import=lambda *args, **kwargs: {},
        ),
    )

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await getattr(client, method)(
            path, json={}, headers={"X-Test-User": "someone-else"}
        )
        response_body = await response.json()

    assert response.status == 403
    assert response_body["code"] == "owner_only"


@pytest.mark.asyncio
async def test_scan_refuses_a_non_owner_subject_when_no_owner_is_configured(
    monkeypatch,
) -> None:
    """Pre-owner, only the signed local bootstrap subject passes the gate."""
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)
    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(preview_import=lambda *args, **kwargs: {"sources": []}),
    )

    async with TestClient(TestServer(_make_app(module, owner_id=None))) as client:
        response = await client.get(
            "/api/onboarding/import/scan", headers={"X-Test-User": "slack:U123"}
        )
        response_body = await response.json()

    assert response.status == 403
    assert response_body["code"] == "owner_only"


@pytest.mark.asyncio
async def test_scan_allows_the_pre_owner_local_bootstrap_subject(monkeypatch) -> None:
    """The local bootstrap subject that runs the real onboarding flow passes."""
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)
    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(preview_import=lambda *args, **kwargs: {"sources": []}),
    )

    async with TestClient(TestServer(_make_app(module, owner_id=None))) as client:
        response = await client.get(
            "/api/onboarding/import/scan", headers={"X-Test-User": "local-app"}
        )

    assert response.status == 200


@pytest.mark.asyncio
async def test_scan_runs_preview_off_event_loop_and_returns_result(monkeypatch) -> None:
    module = _handler_module()
    audit = _AuditLog()
    event_loop_thread = threading.get_ident()
    preview_threads: list[int] = []

    def preview_import(source_ids=None):
        preview_threads.append(threading.get_ident())
        return {
            "sources": [
                {
                    "id": "claude_code",
                    "name": "Claude Code",
                    "root": "/Users/alice/.claude",
                    "categories": [
                        {
                            "id": "skills",
                            "label": "Skills",
                            "count": 2,
                            "selected": True,
                        }
                    ],
                }
            ],
            "source_ids": source_ids,
            "off_thread": threading.get_ident() != event_loop_thread,
            "selection": [{"source_id": "claude_code", "category_id": "skills"}],
            "skipped": [
                {
                    "source_id": "claude_code",
                    "category_id": "settings",
                    "reason": "credential_bearing_setting",
                }
            ],
        }

    monkeypatch.setattr(module, "_backend", lambda: SimpleNamespace(preview_import=preview_import))
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get(
            "/api/onboarding/import/scan",
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 200
    assert response_body == {
        "sources": [
            {
                "id": "claude_code",
                "name": "Claude Code",
                "detected": True,
                "categories": [
                    {
                        "id": "skills",
                        "label": "Skills",
                        "count": 2,
                        "description": "User-authored skills and supporting files",
                    }
                ],
            }
        ],
        "skipped": [
            {
                "source": "Claude Code",
                "category": "Settings",
                "reason": "credential_bearing_setting",
            }
        ],
        "merge_only": True,
    }
    assert "/Users/alice" not in str(response_body)
    assert len(preview_threads) == 1
    assert preview_threads[0] != event_loop_thread
    assert audit.events[-1] == {
        "caller": "owner",
        "operation": "onboarding.import.scan",
        "outcome": "completed",
        "source": "dashboard",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"sources": "claude_code"},
        {"sources": []},
        {"sources": [{"id": "", "categories": ["skills"]}]},
        {"sources": [{"id": "claude_code", "categories": "skills"}]},
        {"sources": [{"id": "claude_code", "categories": []}]},
        {"sources": [{"id": "unknown", "categories": ["skills"]}]},
        {"sources": [{"id": "claude_code", "categories": ["unknown"]}]},
    ],
)
async def test_apply_rejects_invalid_plan_with_generic_400(monkeypatch, body: object) -> None:
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json=body,
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 400
    assert response_body == {"error": "invalid request", "code": "invalid_request"}
    assert audit.events[-1]["outcome"] == "failed"
    assert audit.events[-1]["error"] == "invalid_request"


@pytest.mark.asyncio
async def test_apply_rejects_malformed_json(monkeypatch) -> None:
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            data="{",
            headers={
                "Content-Type": "application/json",
                "X-Test-User": "owner",
            },
        )
        response_body = await response.json()

    assert response.status == 400
    assert response_body == {"error": "invalid request", "code": "invalid_request"}
    assert audit.events[-1]["error"] == "invalid_request"


@pytest.mark.asyncio
async def test_apply_runs_off_thread_with_state_dependencies(monkeypatch) -> None:
    module = _handler_module()
    audit = _AuditLog()
    event_loop_thread = threading.get_ident()
    cron_service = object()
    vector_memory = object()
    lesson_store = object()
    state = SimpleNamespace(
        crons=cron_service,
        lessons=lesson_store,
        context_builder=SimpleNamespace(memory=SimpleNamespace(vector_store=vector_memory)),
    )
    request_body = {
        "sources": [
            {"id": "claude_code", "categories": ["skills", "memories"]},
        ]
    }
    fresh_plan = {
        "sources": [
            {
                "id": "claude_code",
                "categories": [
                    {"id": "skills", "selected": True},
                    {"id": "memories", "selected": True},
                    {"id": "workspaces", "selected": True},
                ],
            }
        ],
        "selection": [
            {"source_id": "claude_code", "category_id": "skills"},
            {"source_id": "claude_code", "category_id": "memories"},
            {"source_id": "claude_code", "category_id": "workspaces"},
        ],
    }
    preview_calls: list[list[str] | None] = []
    received: dict[str, object] = {}

    def preview_import(source_ids=None):
        preview_calls.append(source_ids)
        return fresh_plan

    def apply_import(
        received_plan,
        cron_service=None,
        vector_store=None,
        lesson_store=None,
        conflict_strategy="skip",
    ):
        received.update(
            {
                "selection": received_plan["selection"],
                "category_selections": [
                    category["selected"] for category in received_plan["sources"][0]["categories"]
                ],
                "has_cron_service": cron_service is state.crons,
                "has_vector_store": vector_store is state.context_builder.memory.vector_store,
                "has_lesson_store": lesson_store is state.lessons,
                "conflict_strategy": conflict_strategy,
                "off_thread": threading.get_ident() != event_loop_thread,
            }
        )
        return {
            "imported": {"skills": 2, "memories": 1},
            "imported_count": 3,
            "already_imported": 1,
            "conflicts": [{"reason": "destination_conflict"}],
            "skipped": [{"reason": "write_failed"}],
            "secret_count": 2,
            "item_outcomes": [
                {
                    "source_id": "claude_code",
                    "category_id": "skills",
                    "item_hash": "a" * 64,
                    "outcome": "accepted",
                },
                {
                    "source_id": "claude_code",
                    "category_id": "skills",
                    "item_hash": "b" * 64,
                    "outcome": "deduplicated",
                },
                {
                    "source_id": "claude_code",
                    "category_id": "instructions",
                    "item_hash": "c" * 64,
                    "outcome": "accepted",
                },
                {
                    "source_id": "codex",
                    "category_id": "instructions",
                    "item_hash": "d" * 64,
                    "outcome": "rejected",
                },
            ],
        }

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(preview_import=preview_import, apply_import=apply_import),
    )
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module, state))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json=request_body,
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 200
    assert response_body == {
        "ok": True,
        "conflict_strategy": "skip",
        "summary": {
            "imported": 3,
            "deduplicated": 1,
            "skipped": 4,
            "conflicts": 1,
            # The stub's conflict carries no ``resolvable`` flag, so it counts as
            # unresolvable — the UI must not offer a retry that cannot help.
            "resolvable_conflicts": 0,
        },
        "came_over": {"skills": 1, "instructions": ["claude_code"]},
    }
    assert received == {
        "selection": [
            {"source_id": "claude_code", "category_id": "skills"},
            {"source_id": "claude_code", "category_id": "memories"},
        ],
        "category_selections": [True, True, False],
        "has_cron_service": True,
        "has_vector_store": True,
        "has_lesson_store": True,
        # Absent from the request body -> the safe default, never a silent
        # promotion to a destructive strategy.
        "conflict_strategy": "skip",
        "off_thread": True,
    }
    assert preview_calls == [["claude_code"]]
    item_events = [
        event for event in audit.events if event["operation"] == "onboarding.import.item"
    ]
    assert [event["outcome"] for event in item_events] == [
        "accepted",
        "deduplicated",
        "accepted",
        "rejected",
    ]
    assert item_events[0]["resources"] == f"claude_code:skills:{'a' * 64}"
    assert audit.events[-1]["outcome"] == "completed"


@pytest.mark.asyncio
async def test_apply_rebuilds_agent_config_after_mcp_import(monkeypatch) -> None:
    module = _handler_module()
    rebuild_threads: list[int] = []
    event_loop_thread = threading.get_ident()

    def preview_import(source_ids=None):
        return {
            "sources": [
                {
                    "id": "codex",
                    "categories": [{"id": "mcp_servers", "selected": True}],
                }
            ],
            "selection": [{"source_id": "codex", "category_id": "mcp_servers"}],
        }

    def apply_import(plan, **kwargs):
        return {
            "imported": {"mcp_servers": 1},
            "imported_count": 1,
            "already_imported": 0,
        }

    def rebuild_agent_config() -> None:
        rebuild_threads.append(threading.get_ident())

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(preview_import=preview_import, apply_import=apply_import),
    )
    monkeypatch.setattr(module, "_rebuild_agent_config", rebuild_agent_config)
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={"sources": [{"id": "codex", "categories": ["mcp_servers"]}]},
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert len(rebuild_threads) == 1
    assert rebuild_threads[0] != event_loop_thread


@pytest.mark.asyncio
async def test_apply_serializes_shared_config_mutations(monkeypatch) -> None:
    module = _handler_module()
    active = 0
    max_active = 0
    activity_lock = threading.Lock()

    def preview_import(source_ids=None):
        return {
            "sources": [
                {
                    "id": "codex",
                    "categories": [{"id": "settings", "selected": True}],
                }
            ],
            "selection": [{"source_id": "codex", "category_id": "settings"}],
        }

    def apply_import(plan, **kwargs):
        nonlocal active, max_active
        with activity_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with activity_lock:
            active -= 1
        return {"imported_count": 0, "already_imported": 0}

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(preview_import=preview_import, apply_import=apply_import),
    )
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    request_body = {"sources": [{"id": "codex", "categories": ["settings"]}]}

    async with TestClient(TestServer(_make_app(module))) as client:
        responses = await asyncio.gather(
            client.post(
                "/api/onboarding/import/apply",
                json=request_body,
                headers={"X-Test-User": "owner"},
            ),
            client.post(
                "/api/onboarding/import/apply",
                json=request_body,
                headers={"X-Test-User": "owner"},
            ),
        )

    assert [response.status for response in responses] == [200, 200]
    assert max_active == 1


@pytest.mark.asyncio
async def test_apply_uses_none_for_unavailable_state_dependencies(monkeypatch) -> None:
    module = _handler_module()
    received: dict[str, object] = {}

    def apply_import(
        plan,
        cron_service=None,
        vector_store=None,
        lesson_store=None,
        conflict_strategy="skip",
    ):
        received.update(
            {
                "plan": plan,
                "cron_service": cron_service,
                "vector_store": vector_store,
                "lesson_store": lesson_store,
                "conflict_strategy": conflict_strategy,
            }
        )
        return {"ok": True}

    def preview_import(source_ids=None):
        return {
            "sources": [
                {
                    "id": "codex",
                    "categories": [{"id": "settings", "selected": True}],
                }
            ],
            "selection": [{"source_id": "codex", "category_id": "settings"}],
        }

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(preview_import=preview_import, apply_import=apply_import),
    )
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    request_body = {"sources": [{"id": "codex", "categories": ["settings"]}]}

    async with TestClient(TestServer(_make_app(module, SimpleNamespace()))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json=request_body,
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert received == {
        "plan": {
            "sources": [
                {
                    "id": "codex",
                    "categories": [{"id": "settings", "selected": True}],
                }
            ],
            "selection": [{"source_id": "codex", "category_id": "settings"}],
        },
        "cron_service": None,
        "vector_store": None,
        "lesson_store": None,
        "conflict_strategy": "skip",
    }


@pytest.mark.asyncio
async def test_state_persists_import_onboarded(monkeypatch, tmp_path) -> None:
    module = _handler_module()
    audit = _AuditLog()
    saved = tmp_path / "saved.txt"

    def _fake_update_config_locked(*args, **kwargs):
        # The handler persists via a delta mutate through update_config_locked
        # Apply it to an empty document and record what it wrote.
        doc = kwargs["mutate"]({})
        saved.write_text(str(doc["dashboard"]["import_onboarded"]), encoding="utf-8")
        return doc

    monkeypatch.setattr(module, "update_config_locked", _fake_update_config_locked)
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.put(
            "/api/onboarding/import/state",
            json={"completed": True},
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 200
    assert response_body == {"ok": True}
    assert saved.read_text(encoding="utf-8") == "True"
    assert audit.events[-1]["outcome"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, [], {"completed": 1}, {"completed": "true"}])
async def test_state_rejects_invalid_completed_boolean(monkeypatch, body: object) -> None:
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.put(
            "/api/onboarding/import/state",
            json=body,
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 400
    assert response_body == {"error": "invalid request", "code": "invalid_request"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/onboarding/import/scan"),
        ("post", "/api/onboarding/import/apply"),
    ],
)
async def test_import_failures_do_not_expose_private_details(
    monkeypatch, method: str, path: str
) -> None:
    module = _handler_module()
    audit = _AuditLog()
    private_detail = "/Users/alice/.claude/private-token"

    def fail(*args, **kwargs):
        raise RuntimeError(private_detail)

    backend = SimpleNamespace(preview_import=fail, apply_import=fail)
    monkeypatch.setattr(module, "_backend", lambda: backend)
    monkeypatch.setattr(module, "_sel", lambda: audit)
    kwargs: dict[str, object] = {"headers": {"X-Test-User": "owner"}}
    if method == "post":
        kwargs["json"] = {"sources": [{"id": "claude_code", "categories": ["skills"]}]}

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await getattr(client, method)(path, **kwargs)
        response_body = await response.json()

    assert response.status == 500
    assert private_detail not in str(response_body)
    assert private_detail not in str(audit.events)
    assert audit.events[-1]["outcome"] == "failed"


@pytest.mark.asyncio
async def test_state_failure_is_generic_and_credential_free(monkeypatch) -> None:
    module = _handler_module()
    audit = _AuditLog()
    private_detail = "/Users/alice/.kiro/crew/config.json"

    def fail_write(*args, **kwargs):
        raise OSError(private_detail)

    monkeypatch.setattr(module, "update_config_locked", fail_write)
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.put(
            "/api/onboarding/import/state",
            json={"completed": True},
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 500
    assert response_body == {"error": "request failed", "code": "state_failed"}
    assert private_detail not in str(audit.events)
    assert audit.events[-1]["outcome"] == "failed"


@pytest.mark.asyncio
async def test_state_names_an_unreadable_config(monkeypatch, tmp_path) -> None:
    """A config.json the gateway cannot parse is the one failure the user can fix.

    It is also self-perpetuating: the loader reads the same unparseable file as
    defaults, so ``import_onboarded`` comes back false and first run reopens on
    every load, while the fail-closed write behind every exit refuses. The
    response has to say which of those it is, or the UI can only print a
    generic retry message for a failure no retry clears.
    """
    module = _handler_module()
    audit = _AuditLog()
    config = tmp_path / "config.json"
    # Cut off mid-document, as a torn hand edit leaves it: unreadable, not
    # empty, so the fail-closed write must refuse rather than replace it.
    original = b'{"dashboard": {"import_onboarded": fal'
    config.write_bytes(original)
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: config)
    monkeypatch.setattr(module, "_sel", lambda: audit)
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    rung: list[bool] = []

    async def _ring(_state: object) -> bool:
        rung.append(_get_config_lock().locked())
        return True

    monkeypatch.setattr("kiro_crew.notifications.config_syntax_note.ring_for_refused_save", _ring)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.put(
            "/api/onboarding/import/state",
            json={"completed": True},
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 500
    assert response_body == {"error": "request failed", "code": "config_unreadable"}
    # The page links the config.json note: rung once, after the lock is released.
    assert rung == [False]
    assert audit.events[-1]["error"] == "config_unreadable"
    # Fail closed: the unreadable file is left exactly as it was.
    assert config.read_bytes() == original
    assert str(tmp_path) not in str(response_body)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "strategy",
    ["obliterate", "SKIP", "", 1, True],
    ids=["unknown", "wrong-case", "empty", "int", "bool"],
)
async def test_apply_rejects_an_unrecognized_conflict_strategy(monkeypatch, strategy) -> None:
    """A present-but-unknown strategy is a 400, never a silent downgrade.

    Quietly treating ``overwrite`` typo'd as ``obliterate`` like ``skip`` would
    report success while replacing nothing, so the client would believe a
    destructive request had been honoured.
    """
    module = _handler_module()
    audit = _AuditLog()
    called: list[object] = []

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(
            preview_import=lambda source_ids=None: called.append(source_ids),
            apply_import=lambda *a, **k: called.append(k),
        ),
    )
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module, SimpleNamespace()))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={
                "sources": [{"id": "codex", "categories": ["settings"]}],
                "conflict_strategy": strategy,
            },
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 400
    assert body == {"error": "invalid request", "code": "invalid_request"}
    # Nothing was applied.
    assert called == []
    assert audit.events[-1]["error"] == "invalid_request"


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["skip", "rename", "overwrite"])
async def test_apply_forwards_each_recognized_strategy(monkeypatch, strategy) -> None:
    module = _handler_module()
    received: dict[str, object] = {}

    def apply_import(plan, **kwargs):
        received.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(
            preview_import=lambda source_ids=None: {
                "sources": [{"id": "codex", "categories": [{"id": "settings", "selected": True}]}],
                "selection": [{"source_id": "codex", "category_id": "settings"}],
            },
            apply_import=apply_import,
        ),
    )
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module, SimpleNamespace()))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={
                "sources": [{"id": "codex", "categories": ["settings"]}],
                "conflict_strategy": strategy,
            },
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert received["conflict_strategy"] == strategy


@pytest.mark.asyncio
async def test_apply_response_never_leaks_restore_or_rename_paths(monkeypatch) -> None:
    """Restore paths are filesystem details and must not cross into the browser."""
    module = _handler_module()
    secret_path = "/Users/alice/private/.kiro/crew/imports/replaced/20260728T000000Z"

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(
            preview_import=lambda source_ids=None: {
                "sources": [{"id": "codex", "categories": [{"id": "skills", "selected": True}]}],
                "selection": [{"source_id": "codex", "category_id": "skills"}],
            },
            apply_import=lambda plan, **kwargs: {
                "imported": {"skills": 1},
                "imported_count": 1,
                "already_imported": 0,
                "conflicts": [],
                "skipped": [],
                "secret_count": 0,
                "conflict_strategy": "overwrite",
                "item_outcomes": [
                    {
                        "source_id": "codex",
                        "category_id": "skills",
                        "item_hash": "a" * 64,
                        "outcome": "accepted",
                        "renamed_to": "review-codex",
                        "restored_to": secret_path,
                    }
                ],
            },
        ),
    )
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module, SimpleNamespace()))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={
                "sources": [{"id": "codex", "categories": ["skills"]}],
                "conflict_strategy": "overwrite",
            },
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 200
    serialized = json.dumps(body)
    assert secret_path not in serialized
    assert "review-codex" not in serialized
    # The strategy that ran IS reported, so the UI can state what happened.
    assert body["conflict_strategy"] == "overwrite"


@pytest.mark.asyncio
async def test_apply_omitting_the_strategy_means_skip(monkeypatch) -> None:
    """An old client that never sends the field keeps the safe behaviour."""
    module = _handler_module()
    received: dict[str, object] = {}

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(
            preview_import=lambda source_ids=None: {
                "sources": [{"id": "codex", "categories": [{"id": "settings", "selected": True}]}],
                "selection": [{"source_id": "codex", "category_id": "settings"}],
            },
            apply_import=lambda plan, **kwargs: received.update(kwargs) or {"ok": True},
        ),
    )
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module, SimpleNamespace()))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={"sources": [{"id": "codex", "categories": ["settings"]}]},
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 200
    assert received["conflict_strategy"] == "skip"
    assert body["conflict_strategy"] == "skip"


@pytest.mark.asyncio
async def test_scan_never_writes(monkeypatch, tmp_path) -> None:
    """The dry run is hard: previewing must not open a destination for writing."""
    module = _handler_module()
    import kiro_crew.onboarding_import as backend

    monkeypatch.setattr(module, "_backend", lambda: backend)
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    home = tmp_path / "home"
    skill = home / ".codex" / "skills" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Review\n", encoding="utf-8")
    destination = tmp_path / "destination"
    destination.mkdir()

    def refuse_write(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("preview wrote to a destination")

    # The ``_write_json`` patch reaches the ledger, the JSON restore copies and
    # ``mcp.json``, all through the apply owner's single binding, which the facade
    # forwards it to. Refusing ``apply_import`` is what keeps every other writer out.
    monkeypatch.setattr(backend, "_write_json", refuse_write)
    monkeypatch.setattr(backend, "apply_import", refuse_write)

    async with TestClient(TestServer(_make_app(module, SimpleNamespace()))) as client:
        response = await client.get(
            "/api/onboarding/import/scan",
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert list(destination.iterdir()) == []


@pytest.mark.asyncio
async def test_apply_rejects_an_explicit_null_conflict_strategy(monkeypatch) -> None:
    """A PRESENT null is malformed; only an ABSENT key means the safe default.

    Silently defaulting `"conflict_strategy": null` contradicts the documented
    contract and would tell a client its request was understood.
    """
    module = _handler_module()
    audit = _AuditLog()
    called: list[object] = []

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(
            preview_import=lambda source_ids=None: called.append(source_ids),
            apply_import=lambda *a, **k: called.append(k),
        ),
    )
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module, SimpleNamespace()))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={
                "sources": [{"id": "codex", "categories": ["settings"]}],
                "conflict_strategy": None,
            },
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 400
    assert body == {"error": "invalid request", "code": "invalid_request"}
    assert called == []


@pytest.mark.asyncio
async def test_apply_schedules_embedding_backfill_off_the_request(monkeypatch) -> None:
    """Import defers embedding, so the handler MUST run the sweep afterwards.

    Without this the deferred rows stay NULL until the next gateway boot —
    imported but invisible to vector search.
    """
    module = _handler_module()
    scheduled: list[object] = []
    store = SimpleNamespace(backfill_missing_embeddings=lambda: 0)

    def apply_import(plan, **kwargs):
        return {
            "imported": {"memories": 7},
            "imported_count": 7,
            "already_imported": 0,
            "embedding_backfill_pending": 7,
        }

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(
            preview_import=lambda source_ids=None: {
                "sources": [{"id": "codex", "categories": [{"id": "memories", "selected": True}]}],
                "selection": [{"source_id": "codex", "category_id": "memories"}],
            },
            apply_import=apply_import,
        ),
    )
    monkeypatch.setattr(module, "_schedule_embedding_backfill", scheduled.append)
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    state = SimpleNamespace(vector_memory=store)
    async with TestClient(TestServer(_make_app(module, state))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={"sources": [{"id": "codex", "categories": ["memories"]}]},
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 200
    assert scheduled == [store]
    # The counter is a backend-only signal — it must not leak to the browser.
    assert "embedding_backfill_pending" not in body
    assert "embedding_backfill_pending" not in body["summary"]


@pytest.mark.asyncio
async def test_apply_skips_backfill_when_nothing_was_deferred(monkeypatch) -> None:
    """No episodic writes (or apply owned its store and already swept) → no sweep."""
    module = _handler_module()
    scheduled: list[object] = []

    monkeypatch.setattr(
        module,
        "_backend",
        lambda: SimpleNamespace(
            preview_import=lambda source_ids=None: {
                "sources": [{"id": "codex", "categories": [{"id": "settings", "selected": True}]}],
                "selection": [{"source_id": "codex", "category_id": "settings"}],
            },
            apply_import=lambda plan, **kwargs: {
                "imported": {"settings": 1},
                "imported_count": 1,
                "already_imported": 0,
                "embedding_backfill_pending": 0,
            },
        ),
    )
    monkeypatch.setattr(module, "_schedule_embedding_backfill", scheduled.append)
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module, SimpleNamespace()))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={"sources": [{"id": "codex", "categories": ["settings"]}]},
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert scheduled == []


def test_backfill_embeddings_waits_for_the_model_before_sweeping(monkeypatch) -> None:
    """A still-warming model embeds zero rows, and nothing would re-schedule."""
    module = _handler_module()
    embeddings = importlib.import_module("kiro_crew.embeddings")
    swept: list[bool] = []

    monkeypatch.setattr(embeddings, "model_file_present", lambda: True)
    monkeypatch.setattr(
        embeddings,
        "get_shared_embedder",
        lambda: SimpleNamespace(wait_ready=lambda timeout=None: False, is_ready=lambda: False),
    )
    store = SimpleNamespace(backfill_missing_embeddings=lambda: swept.append(True) or 1)

    assert module._backfill_embeddings(store) == 0
    assert swept == []


def test_backfill_embeddings_skips_while_the_model_is_downloading(monkeypatch) -> None:
    module = _handler_module()
    embeddings = importlib.import_module("kiro_crew.embeddings")
    swept: list[bool] = []

    monkeypatch.setattr(embeddings, "model_file_present", lambda: False)
    store = SimpleNamespace(backfill_missing_embeddings=lambda: swept.append(True) or 1)

    assert module._backfill_embeddings(store) == 0
    assert swept == []


def test_backfill_embeddings_never_raises_into_the_apply_response(monkeypatch) -> None:
    """The memories ARE imported; a failed sweep must not fail the request."""
    module = _handler_module()
    embeddings = importlib.import_module("kiro_crew.embeddings")

    monkeypatch.setattr(embeddings, "model_file_present", lambda: True)
    monkeypatch.setattr(
        embeddings,
        "get_shared_embedder",
        lambda: SimpleNamespace(wait_ready=lambda timeout=None: True, is_ready=lambda: True),
    )

    def _boom() -> int:
        raise RuntimeError("model exploded")

    assert module._backfill_embeddings(SimpleNamespace(backfill_missing_embeddings=_boom)) == 0


def test_backfill_embeddings_sweeps_a_ready_model(monkeypatch) -> None:
    module = _handler_module()
    embeddings = importlib.import_module("kiro_crew.embeddings")

    monkeypatch.setattr(embeddings, "model_file_present", lambda: True)
    monkeypatch.setattr(
        embeddings,
        "get_shared_embedder",
        lambda: SimpleNamespace(wait_ready=lambda timeout=None: True, is_ready=lambda: True),
    )

    assert (
        module._backfill_embeddings(SimpleNamespace(backfill_missing_embeddings=lambda: 12)) == 12
    )


def test_the_two_source_id_patterns_cannot_drift() -> None:
    """The handler keeps its own copy of the source-id shape rule.

    That copy is deliberate — reaching through ``_backend()`` for request
    validation would make all 35 handler test doubles carry an engine attribute
    they do not otherwise need. But a second spelling of one rule is the exact
    drift this PR's registry exists to end, so the two are pinned equal here
    rather than trusted to stay in step.
    """
    module = _handler_module()
    backend = importlib.import_module("kiro_crew.onboarding_import")

    assert module._SOURCE_ID_SHAPE_RE.pattern == backend._SOURCE_ID_RE.pattern


def test_handler_category_tables_match_the_backend() -> None:
    """The handler's category tables must track ``onboarding_import.CATEGORY_IDS``.

    ``_scan_response`` rejects a payload whose category id is not in the handler's
    own ``_CATEGORY_IDS`` and then indexes ``_CATEGORY_NAMES[category_id]``, so a
    category added to the backend but missed here does not degrade to "that
    category is hidden" — it raises and the endpoint 500s, breaking the import
    wizard for EVERY source. Pin both tables so the omission fails loudly in CI.

    The SOURCE tables are deliberately absent: the handler does not keep a copy
    of the source list to drift from. It derives ids from the engine's registry,
    which is what makes an edition-registered source reachable at all.
    """
    module = _handler_module()
    backend = importlib.import_module("kiro_crew.onboarding_import")

    assert module._CATEGORY_IDS == frozenset(backend.CATEGORY_IDS)
    assert set(module._CATEGORY_NAMES) >= frozenset(backend.CATEGORY_IDS) - {"instructions"}
    # Diagnostic-only categories never enter _CATEGORY_IDS (they are not
    # importable), but their ids DO reach the Review step's "Not imported"
    # rows, where a missing label silently falls back to "General". Pin every
    # category the unsupported-dirs table can emit to a real label.
    assert set(module._CATEGORY_NAMES) >= {
        category for _, category in gemini_source._GEMINI_UNSUPPORTED_DIRS
    }


def _mcp_description(count: int, enabled_count: object = None) -> str:
    """The MCP servers row description ``_scan_response`` projects for one category."""
    category: dict[str, Any] = {"id": "mcp_servers", "count": count}
    if enabled_count is not None:
        category["enabled_count"] = enabled_count
    plan = {
        "sources": [{"id": "synthetic", "name": "Synthetic Agent", "categories": [category]}],
        "skipped": [],
    }
    response = _handler_module()._scan_response(plan)
    return response["sources"][0]["categories"][0]["description"]


@pytest.mark.parametrize(
    ("count", "enabled_count", "description"),
    [
        (3, None, "Server definitions, imported disabled"),
        (3, 0, "Server definitions, imported disabled"),
        (
            3,
            1,
            "Server definitions; 1 was on in Synthetic Agent and will run,"
            " the rest arrive disabled",
        ),
        (
            3,
            2,
            "Server definitions; 2 were on in Synthetic Agent and will run,"
            " the rest arrive disabled",
        ),
        (3, 3, "Server definitions; all 3 were on in Synthetic Agent and will run"),
        (1, 1, "Server definitions; 1 was on in Synthetic Agent and will run"),
    ],
)
def test_mcp_description_says_how_many_servers_will_run(
    count: int, enabled_count: object, description: str
) -> None:
    assert _mcp_description(count, enabled_count) == description


def test_mcp_enabled_count_is_clamped_to_the_category_count() -> None:
    assert _mcp_description(2, 5) == (
        "Server definitions; all 2 were on in Synthetic Agent and will run"
    )


@pytest.mark.parametrize("enabled_count", [-1, "2", True, 1.5, [1]], ids=repr)
def test_malformed_mcp_enabled_count_keeps_the_plain_description(
    enabled_count: object,
) -> None:
    assert _mcp_description(3, enabled_count) == "Server definitions, imported disabled"


def test_enabled_count_on_another_category_does_not_change_its_description() -> None:
    plan = {
        "sources": [
            {
                "id": "synthetic",
                "name": "Synthetic Agent",
                "categories": [{"id": "skills", "count": 2, "enabled_count": 2}],
            }
        ],
        "skipped": [],
    }
    category = _handler_module()._scan_response(plan)["sources"][0]["categories"][0]
    assert category["description"] == "User-authored skills and supporting files"
    assert "enabled_count" not in category


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/onboarding/import/scan"),
        ("post", "/api/onboarding/import/apply"),
        ("put", "/api/onboarding/import/state"),
    ],
)
async def test_denial_code_is_the_wire_name_for_the_audited_identity(
    monkeypatch, method: str, path: str
) -> None:
    """The 401 body names the same failure the audit records.

    The audit taxonomy calls it ``authentication_required``; the wire
    vocabulary for that denial is ``auth_required`` (``handlers_cloud.py``).
    This pins the pair so neither can be renamed without the other being
    considered.
    """
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await getattr(client, method)(path, json={})
        response_body = await response.json()

    assert response.status == 401
    assert response_body["code"] == "auth_required"
    assert audit.events[-1]["error"] == "authentication_required"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "expected_code"),
    [
        ("get", "/api/onboarding/import/scan", "scan_failed"),
        ("post", "/api/onboarding/import/apply", "apply_failed"),
    ],
)
async def test_failure_code_equals_the_audited_error(
    monkeypatch, method: str, path: str, expected_code: str
) -> None:
    """A 500's ``code`` is the identity the audit already recorded.

    These two paths return the same opaque prose ("request failed") on purpose
    — the detail is private (see
    ``test_import_failures_do_not_expose_private_details``). Which operation
    failed is not private, and before this it was visible only in the audit log.
    """
    module = _handler_module()
    audit = _AuditLog()

    def fail(*args: Any, **kwargs: Any):
        raise RuntimeError("boom")

    backend = SimpleNamespace(preview_import=fail, apply_import=fail)
    monkeypatch.setattr(module, "_backend", lambda: backend)
    monkeypatch.setattr(module, "_sel", lambda: audit)
    kwargs: dict[str, object] = {"headers": {"X-Test-User": "owner"}}
    if method == "post":
        kwargs["json"] = {"sources": [{"id": "claude_code", "categories": ["skills"]}]}

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await getattr(client, method)(path, **kwargs)
        response_body = await response.json()

    assert response.status == 500
    assert response_body["code"] == expected_code
    assert audit.events[-1]["error"] == expected_code
    # The prose stays opaque: the code identifies the operation, not the cause.
    assert response_body["error"] == "request failed"
    assert "boom" not in str(response_body)


@pytest.mark.asyncio
async def test_state_failure_code_equals_the_audited_error(monkeypatch) -> None:
    module = _handler_module()
    audit = _AuditLog()

    def fail_write(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(module, "update_config_locked", fail_write)
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.put(
            "/api/onboarding/import/state",
            json={"completed": True},
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 500
    assert response_body["code"] == "state_failed"
    assert audit.events[-1]["error"] == "state_failed"


@pytest.mark.asyncio
async def test_state_of_a_pending_config_json_answers_the_pending_code(monkeypatch) -> None:
    """config.json has a change pending owner review: the refusal is audited and
    reaches the dashboard chain, which answers 409 with the code the UI translates
    instead of the route's own 500."""
    from kiro_crew.config.loader import KiroCrewConfig

    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)
    KiroCrewConfig().save()
    make_config_json_pending(monkeypatch)
    app = _make_app(module)
    app.middlewares.insert(0, dashboard_refusal_layer())

    async with TestClient(TestServer(app)) as client:
        response = await client.put(
            "/api/onboarding/import/state",
            json={"completed": True},
            headers={"X-Test-User": "owner"},
        )
        response_body = await response.json()

    assert response.status == 409
    assert response_body["code"] == "file_pending_review"
    assert audit.events[-1]["error"] == "file_pending_review"


@pytest.mark.asyncio
async def test_every_refusal_carries_a_code(monkeypatch) -> None:
    """Per-file ratchet: no refusal path may regress to prose-only."""
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module))) as client:
        responses = [
            await client.get("/api/onboarding/import/scan"),
            await client.post(
                "/api/onboarding/import/apply",
                data="{",
                headers={"Content-Type": "application/json", "X-Test-User": "owner"},
            ),
            await client.put(
                "/api/onboarding/import/state",
                json={"completed": "yes"},
                headers={"X-Test-User": "owner"},
            ),
        ]
        for response in responses:
            body = await response.json()
            assert response.status >= 400, body
            assert isinstance(body.get("code"), str) and body["code"], body
            assert isinstance(body.get("error"), str) and body["error"], body


def _mcp_only_backend():
    def preview_import(source_ids=None):
        return {
            "sources": [
                {
                    "id": "codex",
                    "categories": [{"id": "mcp_servers", "selected": True}],
                }
            ],
            "selection": [{"source_id": "codex", "category_id": "mcp_servers"}],
        }

    def apply_import(plan, **kwargs):
        return {"imported": {"mcp_servers": 1}, "imported_count": 1, "already_imported": 0}

    return SimpleNamespace(preview_import=preview_import, apply_import=apply_import)


async def _apply_mcp_import(module) -> dict:
    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/onboarding/import/apply",
            json={"sources": [{"id": "codex", "categories": ["mcp_servers"]}]},
            headers={"X-Test-User": "owner"},
        )
        assert response.status == 200
        return await response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rebuild", "expected"),
    [
        pytest.param(
            lambda **kw: (kw["_wrote_out"].append(True), Path("/dev/null"))[1],
            True,
            id="wrote",
        ),
        # The shared-home guard refused: the path comes back and nothing is written.
        pytest.param(lambda **_: Path("/dev/null"), False, id="declined"),
    ],
)
async def test_apply_reports_whether_the_agent_spec_was_rewritten(
    monkeypatch, rebuild, expected
) -> None:
    import kiro_crew.agent as agent_mod

    module = _handler_module()
    monkeypatch.setattr(module, "_backend", _mcp_only_backend)
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)

    body = await _apply_mcp_import(module)

    assert body["summary"]["imported"] == 1
    assert body["agent_spec_rewritten"] is expected


@pytest.mark.asyncio
async def test_a_failed_rebuild_keeps_the_import_and_reports_it(monkeypatch) -> None:
    """The MCP entries already landed, so a rebuild error is a report, not a 500."""
    import kiro_crew.agent as agent_mod

    def boom(**_):
        raise RuntimeError("boom")

    module = _handler_module()
    monkeypatch.setattr(module, "_backend", _mcp_only_backend)
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(agent_mod, "rebuild_agent_config", boom)

    body = await _apply_mcp_import(module)

    assert body["agent_spec_rewritten"] is False
