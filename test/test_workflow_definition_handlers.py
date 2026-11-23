"""HTTP management surface for reusable workflow definitions."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.dashboard.handlers.workflows as workflow_handlers
from kiro_crew.dashboard.change_cards_readers import WORKFLOW_DIFF_MAX
from kiro_crew.dashboard.handlers.workflows import (
    api_workflow_definition_get,
    api_workflow_definition_remove,
    api_workflow_definition_run,
    api_workflow_definition_update,
    api_workflow_definitions,
    api_workflow_definitions_create,
    api_workflow_run_promote,
    api_workflow_run_update_definition,
    api_workflow_run_update_preview,
)

pytestmark = pytest.mark.asyncio

_TARGET = {"id": "wfd_1", "slug": "demo", "name": "Demo", "revision": 2, "format": "python"}
_UPDATE_BODY = {"workflow": "demo", "expected_revision": 2, "expected_source_sha256": "sha-new"}


class FakeService:
    def __init__(self) -> None:
        self.saved = None
        self.updated = None
        self.removed = None
        self.started = None
        self.promoted = None
        self.run_updated = None
        self.previewed = None
        self.preview = {
            "ok": True,
            "target": None,
            "target_source": "",
            "run_source": "new\n",
            "run_source_sha256": "sha-new",
            "unchanged": False,
            "format_mismatch": False,
        }

    def list_definitions(self, search=""):
        return [{"id": "wfd_1", "slug": "debug", "search": search}]

    def get_definition(self, workflow_ref):
        if workflow_ref == "missing":
            return None
        return {"id": "wfd_1", "slug": workflow_ref, "source": "source"}

    def save_definition(self, source, **kwargs):
        self.saved = (source, kwargs)
        return {"ok": True, "definition": {"id": "wfd_1", "slug": "debug"}}

    def update_definition(self, workflow_id, **kwargs):
        self.updated = (workflow_id, kwargs)
        if kwargs["expected_revision"] == 1:
            return {"ok": False, "error": "stale", "conflict": True}
        return {"ok": True, "definition": {"id": workflow_id, "revision": 3}}

    async def start_definition(self, workflow_ref, **kwargs):
        self.started = (workflow_ref, kwargs)
        return {"run_id": "wf_1", "workflow_id": "wfd_1", "revision": 2}

    def remove_definition(self, workflow_ref, **kwargs):
        self.removed = (workflow_ref, kwargs)
        if workflow_ref == "missing":
            return {"ok": False, "error": "no such saved workflow", "not_found": True}
        return {
            "ok": True,
            "definition": {
                "id": "wfd_1",
                "slug": workflow_ref,
                "removed_at": "2026-10-11T00:00:00Z",
            },
        }

    async def promote_run_definition(self, run_id, **kwargs):
        self.promoted = (run_id, kwargs)
        return {"ok": True, "definition": {"id": "wfd_2", "slug": "promoted"}}

    async def update_run_definition(self, run_id, workflow_ref, **kwargs):
        self.run_updated = (run_id, workflow_ref, kwargs)
        return {"ok": True, "definition": {"id": "wfd_1", "revision": 3}}

    async def preview_run_definition_update(self, run_id, workflow_ref=""):
        self.previewed = (run_id, workflow_ref)
        return self.preview


def _app(service: FakeService, *, app_name: str | None = "") -> web.Application:
    @web.middleware
    async def authenticated_identity(request, handler):
        if app_name is not None:
            request["user"] = "test-user"
            request["app"] = app_name
            request["is_dashboard_user"] = app_name == ""
        return await handler(request)

    app = web.Application(middlewares=[authenticated_identity])
    # ``authenticated_identity`` above presents ``user="test-user"``; naming that
    # subject as the owner is what makes the dashboard-user rows model the owner's
    # own session rather than a non-owner the write routes now refuse. The
    # app-token rows are unaffected -- they are refused on their app claim.
    app["state"] = SimpleNamespace(workflow_service=service, owner_id="test-user")
    app.router.add_get("/api/workflows/definitions", api_workflow_definitions)
    app.router.add_post("/api/workflows/definitions", api_workflow_definitions_create)
    app.router.add_post(
        "/api/workflows/definitions/{workflow_ref}/run", api_workflow_definition_run
    )
    app.router.add_get("/api/workflows/definitions/{workflow_ref}", api_workflow_definition_get)
    app.router.add_patch(
        "/api/workflows/definitions/{workflow_ref}", api_workflow_definition_update
    )
    app.router.add_delete(
        "/api/workflows/definitions/{workflow_ref}", api_workflow_definition_remove
    )
    app.router.add_post("/api/workflows/runs/{run_id}/promote", api_workflow_run_promote)
    app.router.add_get(
        "/api/workflows/runs/{run_id}/update-definition", api_workflow_run_update_preview
    )
    app.router.add_post(
        "/api/workflows/runs/{run_id}/update-definition", api_workflow_run_update_definition
    )
    return app


async def test_definition_remove_tombstones_and_audits_the_stable_id(monkeypatch) -> None:
    service = FakeService()
    audit_calls: list[dict[str, object]] = []
    audit = SimpleNamespace(log_api_access=lambda **kwargs: audit_calls.append(kwargs))
    monkeypatch.setattr(workflow_handlers, "_sel", lambda: audit)

    async with TestClient(TestServer(_app(service))) as client:
        response = await client.delete("/api/workflows/definitions/debug")
        body = await response.json()

    assert response.status == 200
    assert body == {"ok": True, "id": "wfd_1", "removed_at": "2026-10-11T00:00:00Z"}
    assert service.removed == ("debug", {"expected_id": None})
    removals = [
        call
        for call in audit_calls
        if call["operation"] == "workflow_definition_remove" and call["outcome"] == "completed"
    ]
    assert len(removals) == 1
    assert removals[0]["resources"] == "workflow_definition:wfd_1"


async def test_definition_remove_passes_the_shown_id_and_maps_a_moved_ref_to_409(
    monkeypatch,
) -> None:
    service = FakeService()
    audit_calls: list[dict[str, object]] = []
    audit = SimpleNamespace(log_api_access=lambda **kwargs: audit_calls.append(kwargs))
    monkeypatch.setattr(workflow_handlers, "_sel", lambda: audit)

    async with TestClient(TestServer(_app(service))) as client:
        passed = await client.delete("/api/workflows/definitions/debug?expected_id=wfd_1")
        passed_through = service.removed

        def moved(workflow_ref, **kwargs):
            service.removed = (workflow_ref, kwargs)
            return {
                "ok": False,
                "error": "that name now reaches another workflow",
                "conflict": True,
            }

        service.remove_definition = moved
        refused = await client.delete("/api/workflows/definitions/debug?expected_id=wfd_9")
        refused_body = await refused.json()

    assert passed.status == 200
    assert passed_through == ("debug", {"expected_id": "wfd_1"})
    assert refused.status == 409
    assert refused_body["code"] == "workflow_definition_conflict"
    assert service.removed == ("debug", {"expected_id": "wfd_9"})
    completed = [call for call in audit_calls if call["outcome"] == "completed"]
    assert len(completed) == 1


async def test_definition_remove_unknown_or_already_removed_is_not_found(monkeypatch) -> None:
    service = FakeService()
    audit_calls: list[dict[str, object]] = []
    audit = SimpleNamespace(log_api_access=lambda **kwargs: audit_calls.append(kwargs))
    monkeypatch.setattr(workflow_handlers, "_sel", lambda: audit)

    async with TestClient(TestServer(_app(service))) as client:
        response = await client.delete("/api/workflows/definitions/missing")
        body = await response.json()

    assert response.status == 404
    assert body["code"] == "workflow_definition_not_found"
    assert not [call for call in audit_calls if call["outcome"] == "completed"]


async def test_definition_remove_write_failure_has_machine_readable_code() -> None:
    service = FakeService()

    def fail_remove(*args, **kwargs):
        raise OSError("full")

    service.remove_definition = fail_remove  # type: ignore[method-assign]
    async with TestClient(TestServer(_app(service))) as client:
        response = await client.delete("/api/workflows/definitions/debug")
        body = await response.json()

    assert response.status == 500
    assert body["code"] == "workflow_definition_write_failed"


async def test_definition_list_and_create_preserve_lineage() -> None:
    service = FakeService()
    async with TestClient(TestServer(_app(service))) as client:
        listed = await (await client.get("/api/workflows/definitions?q=debugging")).json()
        response = await client.post(
            "/api/workflows/definitions",
            json={
                "source": "source",
                "format": "task-plan",
                "name": "Debug",
                "derived_from": {"workflow_id": "wfd_parent", "revision": 4},
            },
        )
        created = await response.json()

    assert listed["definitions"][0]["search"] == "debugging"
    assert created["definition"]["slug"] == "debug"
    assert service.saved[1]["source_format"] == "task-plan"
    assert service.saved[1]["derived_from"] == {"workflow_id": "wfd_parent", "revision": 4}


async def test_definition_get_missing_has_machine_readable_code() -> None:
    async with TestClient(TestServer(_app(FakeService()))) as client:
        response = await client.get("/api/workflows/definitions/missing")
        body = await response.json()

    assert response.status == 404
    assert body["code"] == "workflow_definition_not_found"


async def test_definition_run_reports_executor_rejection_instead_of_not_found() -> None:
    service = FakeService()

    async def reject_start(_workflow_ref, **_kwargs):
        return {"error": "Too many concurrent tasks (3/3)."}

    service.start_definition = reject_start  # type: ignore[method-assign]
    async with TestClient(TestServer(_app(service))) as client:
        response = await client.post("/api/workflows/definitions/debug/run", json={})
        body = await response.json()

    assert response.status == 409
    assert body == {
        "error": "Too many concurrent tasks (3/3).",
        "code": "workflow_definition_start_rejected",
    }


async def test_definition_run_answers_app_disabled_like_the_task_runner_routes() -> None:
    service = FakeService()
    message = "Task Runner is disabled. Enable it in Library to start tasks."

    async def refuse_start(_workflow_ref, **_kwargs):
        return {"error": message, "app_disabled": True}

    service.start_definition = refuse_start  # type: ignore[method-assign]
    async with TestClient(TestServer(_app(service))) as client:
        response = await client.post("/api/workflows/definitions/debug/run", json={})
        body = await response.json()

    assert response.status == 409
    assert body == {"error": message, "code": "app_disabled"}


async def test_definition_update_passes_the_shown_id_and_refuses_a_malformed_one() -> None:
    service = FakeService()
    async with TestClient(TestServer(_app(service))) as client:
        updated = await client.patch(
            "/api/workflows/definitions/debug",
            json={"source": "changed", "expected_revision": 2, "expected_id": "wfd_1"},
        )
        passed_through = service.updated
        service.updated = None
        malformed = await client.patch(
            "/api/workflows/definitions/debug",
            json={"source": "changed", "expected_revision": 2, "expected_id": ""},
        )
        malformed_body = await malformed.json()

    assert updated.status == 200
    assert passed_through is not None and passed_through[1]["expected_id"] == "wfd_1"
    assert (malformed.status, malformed_body["code"]) == (400, "workflow_definition_invalid")
    assert service.updated is None


async def test_definition_update_returns_conflict_and_run_maps_input() -> None:
    service = FakeService()
    async with TestClient(TestServer(_app(service))) as client:
        conflict = await client.patch(
            "/api/workflows/definitions/wfd_1",
            json={"source": "changed", "expected_revision": 1},
        )
        conflict_body = await conflict.json()
        started = await client.post(
            "/api/workflows/definitions/debug/run",
            json={"input": "failing login", "args": {"level": "deep"}},
            headers={"X-Session-Key": "slot:main"},
        )

    assert conflict.status == 409
    assert conflict_body["code"] == "workflow_definition_conflict"
    assert started.status == 200
    assert service.started == (
        "debug",
        {
            "input_text": "failing login",
            "args": {"level": "deep"},
            "author": "slot:main",
            "session_key": "slot:main",
            "expected_store": None,
            "budget_total": None,
            "timeout_secs": None,
            "fallback_title": "",
            "fallback_folder_id": "",
        },
    )


@pytest.mark.parametrize("app_name", ["untrusted-app", None])
async def test_definition_mutations_require_dashboard_user_identity(
    app_name: str | None, monkeypatch
) -> None:
    service = FakeService()
    audit_calls: list[dict[str, object]] = []
    audit = SimpleNamespace(log_api_access=lambda **kwargs: audit_calls.append(kwargs))
    monkeypatch.setattr(workflow_handlers, "_sel", lambda: audit)

    async with TestClient(TestServer(_app(service, app_name=app_name))) as client:
        created = await client.post(
            "/api/workflows/definitions",
            json={"source": "source"},
        )
        updated = await client.patch(
            "/api/workflows/definitions/wfd_1",
            json={"source": "changed", "expected_revision": 2},
        )
        promoted = await client.post(
            "/api/workflows/runs/wf_1/promote",
            json={"name": "Promoted"},
        )
        removed = await client.delete("/api/workflows/definitions/wfd_1")

    assert created.status == 403
    assert updated.status == 403
    assert promoted.status == 403
    assert removed.status == 403
    assert service.saved is None
    assert service.updated is None
    assert service.promoted is None
    assert service.removed is None
    assert [call["operation"] for call in audit_calls] == [
        "workflow_definition_create",
        "workflow_definition_update",
        "workflow_definition_promote",
        "workflow_definition_remove",
    ]


async def test_successful_definition_authorization_is_audited(monkeypatch) -> None:
    service = FakeService()
    audit_calls: list[dict[str, object]] = []
    audit = SimpleNamespace(log_api_access=lambda **kwargs: audit_calls.append(kwargs))
    monkeypatch.setattr(workflow_handlers, "_sel", lambda: audit)

    async with TestClient(TestServer(_app(service))) as client:
        created = await client.post(
            "/api/workflows/definitions",
            json={"source": "source"},
        )
        updated = await client.patch(
            "/api/workflows/definitions/wfd_1",
            json={"source": "changed", "expected_revision": 2},
        )
        started = await client.post(
            "/api/workflows/definitions/debug/run",
            json={"input": "failing login"},
            headers={"X-Session-Key": "slot:main"},
        )
        promoted = await client.post(
            "/api/workflows/runs/wf_1/promote",
            json={
                "source": "display-safe source must be ignored",
                "name": "Promoted",
                "description": "From the completed run",
                "slug": "promoted",
            },
        )

    assert created.status == 201
    assert updated.status == 200
    assert started.status == 200
    assert promoted.status == 201
    assert service.promoted == (
        "wf_1",
        {
            "name": "Promoted",
            "description": "From the completed run",
            "slug": "promoted",
        },
    )
    assert [(call["operation"], call["outcome"]) for call in audit_calls] == [
        ("workflow_definition_create", "allowed"),
        ("workflow_definition_update", "allowed"),
        ("workflow_definition_run", "allowed"),
        ("workflow_definition_promote", "allowed"),
    ]


async def test_app_token_cannot_spoof_saved_run_session_identity(monkeypatch) -> None:
    service = FakeService()
    audit_calls: list[dict[str, object]] = []
    audit = SimpleNamespace(log_api_access=lambda **kwargs: audit_calls.append(kwargs))
    monkeypatch.setattr(workflow_handlers, "_sel", lambda: audit)

    async with TestClient(TestServer(_app(service, app_name="untrusted-app"))) as client:
        response = await client.post(
            "/api/workflows/definitions/debug/run",
            json={"input": "failing login"},
            headers={"X-Session-Key": "slot:victim"},
        )
        body = await response.json()

    assert response.status == 403
    assert body["code"] == "dashboard_user_required"
    assert service.started is None
    assert audit_calls[0]["operation"] == "workflow_definition_run"


async def test_an_app_owned_cron_is_refused_a_run_with_the_reason(monkeypatch) -> None:
    """A script cron an app registered carries its app's identity, so the run is refused
    and the 403 says why instead of only naming the dashboard user."""
    from kiro_crew.dashboard.handlers.workflows import api_workflow_run
    from kiro_crew.dashboard.token_auth_callers import derive_caller_app

    jobs = [SimpleNamespace(id="j1", created_by="app:visual-workflows")]
    cron_app = derive_caller_app(None, "cron:j1", jobs)
    assert cron_app == "visual-workflows"

    async def verified_cron_scope(request, operation, *, claimed_session=None):
        return None, None

    monkeypatch.setattr(workflow_handlers, "internal_memory_scope", verified_cron_scope)

    @web.middleware
    async def internal_cron_caller(request, handler):
        request["internal_auth"] = True
        request["app"] = cron_app
        request["is_dashboard_user"] = False
        return await handler(request)

    service = FakeService()
    app = web.Application(middlewares=[internal_cron_caller])
    app["state"] = SimpleNamespace(workflow_service=service, owner_id="test-user")
    app.router.add_post("/api/workflows/run", api_workflow_run)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/workflows/run",
            json={"source": "async def main(ctx):\n    return 1\n"},
            headers={"X-Session-Key": "cron:j1"},
        )
        body = await response.json()

    assert response.status == 403
    assert body == {
        "error": (
            "dashboard user required: an app, and any cron job or subagent an app owns, "
            "cannot use the workflow routes"
        ),
        "code": "dashboard_user_required",
    }
    assert service.started is None


async def test_definition_update_returns_not_found_separately_from_conflict() -> None:
    service = FakeService()
    service.update_definition = lambda workflow_id, **kwargs: {
        "ok": False,
        "error": "no such saved workflow",
        "not_found": True,
    }
    async with TestClient(TestServer(_app(service))) as client:
        response = await client.patch(
            "/api/workflows/definitions/wfd_missing",
            json={"source": "changed", "expected_revision": 1},
        )
        body = await response.json()

    assert response.status == 404
    assert body["code"] == "workflow_definition_not_found"


async def test_run_promotion_distinguishes_missing_from_unfinished() -> None:
    service = FakeService()
    outcomes = iter(
        [
            {"ok": False, "error": "missing", "not_found": True},
            {"ok": False, "error": "running", "not_finished": True},
            {"ok": False, "error": "restored", "source_not_original": True},
        ]
    )

    async def promote(*args, **kwargs):
        return next(outcomes)

    service.promote_run_definition = promote
    async with TestClient(TestServer(_app(service))) as client:
        missing = await client.post("/api/workflows/runs/wf_missing/promote", json={})
        missing_body = await missing.json()
        unfinished = await client.post("/api/workflows/runs/wf_running/promote", json={})
        unfinished_body = await unfinished.json()
        restored = await client.post("/api/workflows/runs/wf_restored/promote", json={})
        restored_body = await restored.json()

    assert missing.status == 404
    assert missing_body["code"] == "workflow_run_not_found"
    assert unfinished.status == 409
    assert unfinished_body["code"] == "workflow_run_not_finished"
    assert restored.status == 409
    assert restored_body["code"] == "workflow_run_source_not_original"


async def test_run_update_preview_returns_the_target_and_diff_never_a_source() -> None:
    service = FakeService()
    async with TestClient(TestServer(_app(service))) as client:
        empty = await (await client.get("/api/workflows/runs/wf_1/update-definition")).json()
        service.preview = {**service.preview, "target": _TARGET, "target_source": "old\n"}
        response = await client.get("/api/workflows/runs/wf_1/update-definition?workflow=demo")
        body = await response.json()

    assert empty == {
        "target": None,
        "diff": "",
        "unchanged": False,
        "format_mismatch": False,
        "run_source_sha256": "sha-new",
    }
    assert service.previewed == ("wf_1", "demo")
    assert response.status == 200
    # Neither source travels back: the diff is the dialog's only view of them.
    assert set(body) == {"target", "diff", "unchanged", "format_mismatch", "run_source_sha256"}
    assert body["target"] == _TARGET
    assert "-old" in body["diff"].split("\n")
    assert "+new" in body["diff"].split("\n")


async def test_run_update_preview_diff_is_not_capped_like_a_card() -> None:
    service = FakeService()
    run_source = "".join(f"step_{i} = {i}\n" for i in range(2000))
    service.preview = {
        **service.preview,
        "target": _TARGET,
        "target_source": "first = 0\n",
        "run_source": run_source,
    }
    async with TestClient(TestServer(_app(service))) as client:
        response = await client.get("/api/workflows/runs/wf_1/update-definition")
        body = await response.json()

    assert response.status == 200
    assert len(json.dumps(body["diff"])) > WORKFLOW_DIFF_MAX
    assert sum(line.startswith("+step_") for line in body["diff"].split("\n")) == 2000


async def test_run_update_maps_each_refusal_to_its_code() -> None:
    service = FakeService()
    refusals = [
        ({"not_found": True}, 404, "workflow_run_not_found"),
        ({"definition_not_found": True}, 404, "workflow_definition_not_found"),
        ({"already_saved": True}, 409, "workflow_run_already_saved"),
        ({"not_finished": True}, 409, "workflow_run_not_finished"),
        ({"source_not_original": True}, 409, "workflow_run_source_not_original"),
        ({"source_changed": True}, 409, "workflow_run_source_changed"),
        ({"conflict": True}, 409, "workflow_definition_conflict"),
        ({"builtin": True}, 409, "workflow_definition_builtin"),
        ({"unchanged": True}, 400, "workflow_definition_unchanged"),
        ({"format_mismatch": True}, 400, "workflow_definition_format_mismatch"),
        ({"errors": ["bad script"]}, 400, "workflow_definition_invalid"),
    ]
    outcomes = iter(refusals)

    async def refuse(*args, **kwargs):
        flags, _status, _code = next(outcomes)
        return {"ok": False, "error": "refused", **flags}

    service.update_run_definition = refuse
    seen = []
    async with TestClient(TestServer(_app(service))) as client:
        for _ in refusals:
            response = await client.post(
                "/api/workflows/runs/wf_1/update-definition", json=_UPDATE_BODY
            )
            seen.append((response.status, (await response.json())["code"]))

    assert seen == [(status, code) for _flags, status, code in refusals]


async def test_run_update_requires_a_workflow_a_revision_and_the_previewed_digest() -> None:
    service = FakeService()
    url = "/api/workflows/runs/wf_1/update-definition"
    async with TestClient(TestServer(_app(service))) as client:
        refused = []
        for missing, bad in (
            ("workflow", None),
            ("expected_revision", True),
            ("expected_source_sha256", ""),
            ("expected_id", 7),
        ):
            response = await client.post(url, json={**_UPDATE_BODY, missing: bad})
            refused.append((response.status, (await response.json())["code"]))
        updated = await client.post(
            url, json={**_UPDATE_BODY, "workflow": " demo ", "expected_id": "wfd_1"}
        )

    assert refused == [
        (400, "workflow_ref_required"),
        (400, "workflow_revision_required"),
        (400, "workflow_source_sha256_required"),
        (400, "workflow_expected_id_invalid"),
    ]
    assert updated.status == 200
    assert service.run_updated == (
        "wf_1",
        "demo",
        {"expected_revision": 2, "expected_source_sha256": "sha-new", "expected_id": "wfd_1"},
    )


@pytest.mark.parametrize("app_name", ["untrusted-app", None])
async def test_run_update_routes_require_dashboard_user_identity(
    app_name: str | None, monkeypatch
) -> None:
    service = FakeService()
    audit_calls: list[dict[str, object]] = []
    audit = SimpleNamespace(log_api_access=lambda **kwargs: audit_calls.append(kwargs))
    monkeypatch.setattr(workflow_handlers, "_sel", lambda: audit)

    async with TestClient(TestServer(_app(service, app_name=app_name))) as client:
        previewed = await client.get("/api/workflows/runs/wf_1/update-definition")
        updated = await client.post(
            "/api/workflows/runs/wf_1/update-definition",
            json={"workflow": "demo", "expected_revision": 2},
        )

    assert previewed.status == 403
    assert updated.status == 403
    assert service.previewed is None
    assert service.run_updated is None
    assert [call["operation"] for call in audit_calls] == [
        "workflow_definition_update_preview",
        "workflow_definition_update",
    ]


async def test_definition_create_rejects_non_object_json() -> None:
    async with TestClient(TestServer(_app(FakeService()))) as client:
        response = await client.post("/api/workflows/definitions", json=["source"])
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "body_not_object"


async def test_definition_create_write_failure_has_machine_readable_code() -> None:
    service = FakeService()

    def fail_save(*args, **kwargs):
        raise OSError("full")

    service.save_definition = fail_save
    async with TestClient(TestServer(_app(service))) as client:
        response = await client.post("/api/workflows/definitions", json={"source": "source"})
        body = await response.json()

    assert response.status == 500
    assert body["code"] == "workflow_definition_write_failed"


async def test_definition_disk_operations_are_offloaded_from_the_gateway_loop(
    monkeypatch,
) -> None:
    service = FakeService()
    calls: list[str] = []

    async def tracked_to_thread(fn, /, *args, **kwargs):
        calls.append(fn.__name__)
        return fn(*args, **kwargs)

    monkeypatch.setattr(workflow_handlers.asyncio, "to_thread", tracked_to_thread)
    async with TestClient(TestServer(_app(service))) as client:
        assert (await client.get("/api/workflows/definitions")).status == 200
        assert (
            await client.post("/api/workflows/definitions", json={"source": "source"})
        ).status == 201
        assert (await client.get("/api/workflows/definitions/debug")).status == 200
        assert (
            await client.patch(
                "/api/workflows/definitions/wfd_1",
                json={"source": "changed", "expected_revision": 2},
            )
        ).status == 200

    # The definition read paths serialize their response off-loop too
    # (_json_response_off_loop's worker), so each GET contributes two
    # to_thread hops: the disk read, then redact + json.dumps.
    assert calls == [
        "list_definitions",
        "_redact_and_serialize",
        "save_definition",
        "get_definition",
        "_redact_and_serialize",
        "update_definition",
    ]


async def test_definition_writes_to_a_builtin_answer_409_and_audit_nothing(monkeypatch) -> None:
    service = FakeService()
    audit_calls: list[dict[str, object]] = []
    audit = SimpleNamespace(log_api_access=lambda **kwargs: audit_calls.append(kwargs))
    monkeypatch.setattr(workflow_handlers, "_sel", lambda: audit)
    refusal = {
        "ok": False,
        "error": "'ci-red-triage' is a built-in workflow; save a copy under a new name",
        "builtin": True,
    }
    service.update_definition = lambda workflow_id, **kwargs: refusal
    service.remove_definition = lambda workflow_ref, **kwargs: refusal

    async with TestClient(TestServer(_app(service))) as client:
        patched = await client.patch(
            "/api/workflows/definitions/ci-red-triage",
            json={"source": "changed", "expected_revision": 1},
        )
        deleted = await client.delete("/api/workflows/definitions/ci-red-triage")
        bodies = [await patched.json(), await deleted.json()]

    assert [patched.status, deleted.status] == [409, 409]
    for body in bodies:
        assert body["code"] == "workflow_definition_builtin"
        assert "save a copy" in body["error"]
    assert not [call for call in audit_calls if call["outcome"] == "completed"]
