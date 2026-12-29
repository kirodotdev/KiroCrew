"""Refusal contract for the portability export/import/preview API.

Every non-2xx body carries a machine-readable ``code`` (see
``test/test_error_code_contract.py``). These tests drive the real handlers
through an aiohttp ``TestServer`` rather than calling them directly, so the
multipart and auth paths are the ones a client actually hits.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import random
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.testing.wait import async_wait_until, await_until


class _AuditLog:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_api_access(self, **event: Any) -> None:
        self.events.append(event)


def _handler_module():
    return importlib.import_module("kiro_crew.dashboard.handlers.portability")


class _OwnerState:
    """The one gateway-state field the shared owner gate reads."""

    owner_id = "owner"


def _make_app(module) -> web.Application:
    @web.middleware
    async def test_auth(request: web.Request, handler):
        caller = request.headers.get("X-Test-User")
        if caller:
            request["user"] = caller
            # An empty app id is how the real middleware marks a dashboard
            # subject; the owner gate refuses any other value.
            request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[test_auth])
    app["state"] = _OwnerState()
    app.router.add_get("/api/portability/export", module.api_portability_export)
    app.router.add_post("/api/portability/import", module.api_portability_import)
    app.router.add_post("/api/portability/preview", module.api_portability_preview)
    return app


def _zip_upload(field: str = "file") -> FormData:
    data = FormData()
    data.add_field(field, b"PK\x03\x04not-a-real-zip", filename="export.zip")
    return data


class _FakePlan:
    """Stand-in for portability.ExportPlan: the handler reads these attributes to
    build the response head (filename, both advisory headers) before streaming."""

    def __init__(
        self,
        *,
        created_at: str = "2026-01-01T00:00:00Z",
        include_sessions: bool = False,
        memory_only: bool = False,
        include_agent_templates: bool = False,
        bundled_templates: list[str] | None = None,
        agent_templates_past_cap: int = 0,
        sessions_skipped: int = 0,
    ) -> None:
        self.prefix = "kirocrew-export-20260101T000000Z"
        self.created_at = created_at
        self.include_sessions = include_sessions
        self.memory_only = memory_only
        self.include_agent_templates = include_agent_templates
        self.bundled_templates = bundled_templates or []
        self.agent_templates_past_cap = agent_templates_past_cap
        self.session_plan = ([], 0, 0, sessions_skipped) if include_sessions else None
        self.sessions_skipped = sessions_skipped


def _patch_streaming_export(
    monkeypatch,
    module,
    *,
    plan: _FakePlan,
    manifest: dict | None = None,
    body: bytes = b"PK",
    unbundled=([], 0),
) -> list[dict]:
    """Point the handler's streaming seam at a fake plan + builder; capture plan kwargs.

    Returns the list the fake ``plan_export`` appends its call-kwargs to, so a test
    can assert what the handler asked the planner for.
    """
    seen_kwargs: list[dict] = []

    def _plan_export(**kwargs):
        seen_kwargs.append(kwargs)
        return plan

    def _stream(write, p):
        if body:
            write(body)
        return manifest if manifest is not None else {"created_at": p.created_at, "contents": {}}

    monkeypatch.setattr(module, "plan_export", _plan_export)
    monkeypatch.setattr(module, "stream_export_zip", _stream)
    monkeypatch.setattr(module, "unbundled_agent_templates", lambda *a, **k: unbundled)
    return seen_kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/portability/export"),
        ("post", "/api/portability/import"),
        ("post", "/api/portability/preview"),
    ],
)
async def test_every_endpoint_denies_anonymously_with_auth_required(method: str, path: str) -> None:
    module = _handler_module()
    async with TestClient(TestServer(_make_app(module))) as client:
        response = await getattr(client, method)(path)
        body = await response.json()

    assert response.status == 401
    assert body["code"] == "auth_required"
    assert body["error"] == "authentication required"


@pytest.mark.asyncio
async def test_export_failure_is_coded_and_stays_opaque(monkeypatch) -> None:
    """The 500 prose is deliberately generic; the code says which operation."""
    module = _handler_module()
    audit = _AuditLog()
    private_detail = "/Users/alice/.kiro/crew/secrets.json"

    def fail(**_kwargs):
        raise RuntimeError(private_detail)

    # Fail in the stat-only pre-pass, before any byte is sent: still a coded 500.
    monkeypatch.setattr(module, "plan_export", fail)
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        body = await response.json()

    assert response.status == 500
    assert body["code"] == "export_failed"
    assert body["error"] == "Export failed"
    assert private_detail not in str(body)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", False),
        ("?include_sessions=true", True),
        ("?include_sessions=1", True),
        ("?include_sessions=no", False),
    ],
)
async def test_export_includes_chats_only_when_the_request_asks(
    monkeypatch, query, expected
) -> None:
    module = _handler_module()
    seen = _patch_streaming_export(monkeypatch, module, plan=_FakePlan(include_sessions=expected))
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get(
            f"/api/portability/export{query}", headers={"X-Test-User": "owner"}
        )

    assert response.status == 200
    assert [kw.get("include_sessions") for kw in seen] == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "plan_skipped", "contents", "header", "audit"),
    [
        ("?include_sessions=true", 3, {"session_count": 2, "sessions_skipped_size": 3}, "3", 3),
        ("?include_sessions=true", 0, {"session_count": 2}, "0", 0),
        # A hostile value in the plan cannot break the header line out.
        ("?include_sessions=true", "9\r\nX-Injected: 1", {}, "0", 0),
        ("?include_sessions=true", -1, {}, "0", 0),
        ("", 0, {}, None, None),
    ],
)
async def test_export_reports_chats_left_out_for_size(
    monkeypatch, query, plan_skipped, contents, header, audit
) -> None:
    """The count rides a bare-integer header (from the pre-pass plan) and the audit
    line (from the streamed manifest), only for a chat export."""
    module = _handler_module()
    log = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: log)
    _patch_streaming_export(
        monkeypatch,
        module,
        plan=_FakePlan(include_sessions="include_sessions" in query, sessions_skipped=plan_skipped),
        manifest={"created_at": "t", "contents": contents},
    )

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get(
            f"/api/portability/export{query}", headers={"X-Test-User": "owner"}
        )
        # The "ok" audit line is written after the whole body has streamed, so the
        # body must be drained before it exists -- unlike the old synchronous handler.
        await response.read()

    assert response.status == 200
    assert response.headers.get(module.SESSIONS_SKIPPED_SIZE_HEADER) == header
    assert "X-Injected" not in response.headers
    (event,) = [e for e in log.events if e.get("outcome") == "ok"]
    if audit is None:
        assert "sessions_skipped_size" not in event["resources"]
    else:
        assert f",sessions_skipped_size={audit}" in event["resources"]


@pytest.mark.asyncio
@pytest.mark.parametrize("compressible", [False, True])
async def test_export_names_the_upload_limit_its_archive_is_held_to(
    monkeypatch, tmp_path, compressible
) -> None:
    """The export states the largest archive the import takes, so the card can warn
    when the download is bigger. Both homes hold the same bytes on disk, more than
    the limit; only the archive, whose size is known once it is written, tells them
    apart."""
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    limit = 64 * 1024
    monkeypatch.setattr(module, "_MAX_IMPORT_BYTES", limit)
    size = 96 * 1024
    data = b"0123456789abcdef" * (size // 16) if compressible else random.Random(0).randbytes(size)
    mc = tmp_path / "home"
    (mc / "workspace").mkdir(parents=True)
    (mc / "config.json").write_text("{}")
    (mc / "workspace" / "media.bin").write_bytes(data)
    monkeypatch.setenv("KIROCREW_HOME", str(mc))

    async with TestClient(TestServer(_make_app(module))) as client:
        export = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        archive = await export.read()
        upload = FormData()
        upload.add_field("file", archive, filename="export.zip")
        preview = await client.post(
            "/api/portability/preview", data=upload, headers={"X-Test-User": "owner"}
        )

    assert export.status == 200
    assert export.headers.get("X-Kirocrew-Import-Max-Bytes") == str(limit)
    assert (len(archive) > limit) is not compressible
    assert preview.status == (200 if compressible else 413)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("templates", "header"),
    [
        ((["a", "b\nX-Injected: 1"], 0), '["a", "b\\nX-Injected: 1"]'),
        ((["a"], 3), '["a", "+3"]'),
        (([], 0), None),
    ],
)
async def test_export_names_the_unbundled_templates_in_a_header(
    monkeypatch, tmp_path, templates, header
) -> None:
    """The body is the archive, so the warning rides a header -- JSON-escaped --
    with the agents folder it tells the user to copy them from beside it: the
    folder this install reads, which ``KIRO_HOME`` moves from ``~/.kiro/agents``."""
    folder = Path("/srv/kirö-home/agents")
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    # raising=False, so a handler that reads no kiro_agents_dir fails an assertion, not the patch.
    monkeypatch.setattr(module, "kiro_agents_dir", lambda: folder, raising=False)
    # Outside home on every platform, so the header carries the path in full.
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "elsewhere"))
    _patch_streaming_export(monkeypatch, module, plan=_FakePlan(), unbundled=templates)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})

    assert response.status == 200
    assert response.headers.get(module.UNBUNDLED_TEMPLATES_HEADER) == header
    assert "X-Injected" not in response.headers
    if header is None:
        assert "X-Kirocrew-Agents-Folder" not in response.headers
    else:
        # json.dumps escapes to ASCII, so the non-ASCII folder cannot break the header line.
        assert response.headers.get("X-Kirocrew-Agents-Folder") == json.dumps(str(folder))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["", "merge_all", "REPLACE", "delete"])
async def test_an_unrecognized_import_mode_is_coded(mode: str) -> None:
    module = _handler_module()
    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            f"/api/portability/import?mode={mode}",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "invalid_import_mode"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/portability/import", "/api/portability/preview"])
async def test_an_upload_without_the_file_part_is_coded(path: str) -> None:
    module = _handler_module()
    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            path, data=_zip_upload(field="archive"), headers={"X-Test-User": "owner"}
        )
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "file_field_required"


@pytest.mark.asyncio
async def test_a_rejected_archive_keeps_the_validator_detail(monkeypatch) -> None:
    """The 400's prose is the validator's own finding, not boilerplate.

    It is the whole value of the message, so the code is added ALONGSIDE it —
    this refusal is why the frontend keeps rendering 4xx prose and only prefers
    its localized fallback on a coded 5xx.
    """
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(
        module, "validate_import_zip", lambda p: (False, "manifest.json is missing", {})
    )

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "import_archive_invalid"
    assert body["error"] == "manifest.json is missing"
    assert body["ok"] is False


@pytest.mark.asyncio
async def test_import_failure_is_coded(monkeypatch) -> None:
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(module, "validate_import_zip", lambda p: (True, "", {}))

    def fail(*args: Any, **kwargs: Any):
        raise RuntimeError("boom")

    monkeypatch.setattr(module, "apply_import_zip", fail)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 500
    assert body["code"] == "import_failed"
    assert "boom" not in str(body)


@pytest.mark.asyncio
async def test_preview_failure_is_coded(monkeypatch) -> None:
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    def fail(*args: Any, **kwargs: Any):
        raise RuntimeError("boom")

    monkeypatch.setattr(module, "validate_import_zip", fail)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/preview",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 500
    assert body["code"] == "preview_failed"
    assert "boom" not in str(body)


@pytest.mark.asyncio
async def test_a_backup_finder_zipped_again_imports_after_its_preview(
    tmp_path, monkeypatch
) -> None:
    """What the preview accepts the import applies, macOS Finder's ``__MACOSX/`` included.

    Finder's Compress adds ``__MACOSX/<top>/._<file>`` for each file's extended
    attributes, beside the archive's own top directory.
    """
    from kiro_crew import portability

    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    target = tmp_path / "target_mc"
    target.mkdir()
    monkeypatch.setattr(portability, "config_dir", lambda: target)
    monkeypatch.setenv("KIROCREW_HOME", str(target))
    top = "kirocrew-export-20261123T120000Z"
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{top}/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("__MACOSX/", b"")
        zf.writestr(f"__MACOSX/{top}/", b"")
        zf.writestr(f"__MACOSX/{top}/._MANIFEST.json", b"\x00\x05\x16\x07\x00\x02\x00\x00")

    def upload() -> FormData:
        data = FormData()
        data.add_field("file", archive.getvalue(), filename="Archive.zip")
        return data

    owner = {"X-Test-User": "owner"}
    async with TestClient(TestServer(_make_app(module))) as client:
        preview = await client.post("/api/portability/preview", data=upload(), headers=owner)
        preview_body = await preview.json()
        imported = await client.post(
            "/api/portability/import?mode=merge", data=upload(), headers=owner
        )
        import_body = await imported.json()

    assert (preview.status, preview_body["ok"]) == (200, True)
    assert (imported.status, import_body["ok"], import_body.get("code")) == (200, True, None)
    assert not (target / "__MACOSX").exists()


@pytest.mark.asyncio
async def test_every_refusal_carries_a_code(monkeypatch) -> None:
    """Per-file ratchet: no refusal path may regress to prose-only."""
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module))) as client:
        collected = [
            await client.get("/api/portability/export"),
            await client.post(
                "/api/portability/import?mode=nope",
                data=_zip_upload(),
                headers={"X-Test-User": "owner"},
            ),
            await client.post(
                "/api/portability/preview",
                data=_zip_upload(field="archive"),
                headers={"X-Test-User": "owner"},
            ),
        ]
        for response in collected:
            body = await response.json()
            assert response.status >= 400, body
            assert isinstance(body.get("code"), str) and body["code"], body
            assert isinstance(body.get("error"), str) and body["error"], body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "memory_only", "sessions"),
    [
        ("?components=memory", True, False),
        ("?components=memory&include_sessions=true", True, False),
        ("?include_sessions=true", False, True),
        ("", False, False),
    ],
)
async def test_export_memory_only_when_asked(monkeypatch, query, memory_only, sessions) -> None:
    module = _handler_module()
    plan = _FakePlan(memory_only=memory_only, include_sessions=sessions)
    seen = _patch_streaming_export(monkeypatch, module, plan=plan)
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get(
            f"/api/portability/export{query}", headers={"X-Test-User": "owner"}
        )

    assert response.status == 200
    (kw,) = seen
    assert (kw.get("memory_only"), kw.get("include_sessions")) == (memory_only, sessions)
    assert ("memory-export" in response.headers["Content-Disposition"]) is memory_only


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "templates"),
    [
        ("", False),
        ("?include_agent_templates=true", True),
        ("?include_agent_templates=1", True),
        ("?include_agent_templates=no", False),
        ("?components=memory&include_agent_templates=true", False),
    ],
)
async def test_export_carries_agent_templates_only_when_asked(
    monkeypatch, query, templates
) -> None:
    module = _handler_module()
    memory_only = "components=memory" in query
    plan = _FakePlan(
        include_agent_templates=templates,
        memory_only=memory_only,
        bundled_templates=["carried"] if templates else [],
    )
    seen = _patch_streaming_export(monkeypatch, module, plan=plan)
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    def unbundled(bundled=()):
        names = [n for n in ["carried", "left"] if n not in set(bundled)]
        return names, 0

    monkeypatch.setattr(module, "unbundled_agent_templates", unbundled)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get(
            f"/api/portability/export{query}", headers={"X-Test-User": "owner"}
        )

    assert response.status == 200
    assert [kw.get("include_agent_templates") for kw in seen] == [templates]
    if memory_only:
        assert module.UNBUNDLED_TEMPLATES_HEADER not in response.headers
    else:
        warned = json.loads(response.headers[module.UNBUNDLED_TEMPLATES_HEADER])
        assert warned == (["left"] if templates else ["carried", "left"])


@pytest.mark.asyncio
async def test_export_counts_templates_past_the_cap_in_the_warning(monkeypatch) -> None:
    module = _handler_module()
    plan = _FakePlan(
        include_agent_templates=True,
        bundled_templates=["carried"],
        agent_templates_past_cap=2,
    )
    _patch_streaming_export(monkeypatch, module, plan=plan, unbundled=([], 0))
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get(
            "/api/portability/export?include_agent_templates=true",
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert json.loads(response.headers[module.UNBUNDLED_TEMPLATES_HEADER]) == ["+2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("picked", ["../escape", "a/b", ".hidden", ",".join(["t"] * 201)])
async def test_import_refuses_a_bad_agent_template_pick(picked: str) -> None:
    module = _handler_module()
    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import",
            params={"agent_templates": picked},
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "invalid_agent_templates"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/portability/export", "/api/portability/import"])
async def test_an_unknown_component_is_coded(path: str) -> None:
    module = _handler_module()
    async with TestClient(TestServer(_make_app(module))) as client:
        method = client.get if path.endswith("export") else client.post
        kwargs = {} if path.endswith("export") else {"data": _zip_upload()}
        response = await method(
            f"{path}?components=config", headers={"X-Test-User": "owner"}, **kwargs
        )
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "invalid_components"


@pytest.mark.asyncio
async def test_memory_only_import_is_merge_only() -> None:
    module = _handler_module()
    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import?mode=replace&components=memory",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "memory_only_merge_only"


@pytest.mark.asyncio
async def test_a_memory_bundle_refuses_replace(monkeypatch) -> None:
    """Replace from a memory bundle would reset everything it does not carry."""
    module = _handler_module()
    applied: list[Any] = []
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(
        module,
        "validate_import_zip",
        lambda p: (True, "", {"version": 2, "components": ["memory"]}),
    )
    monkeypatch.setattr(module, "apply_import_zip", lambda *a, **k: applied.append(a))

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import?mode=replace",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "memory_only_merge_only"
    assert applied == []


@pytest.mark.asyncio
async def test_import_names_the_agents_folder_the_missing_templates_belong_in(
    monkeypatch, tmp_path
) -> None:
    """The card tells the user to copy a missing template into this folder, the
    one this install reads, which ``KIRO_HOME`` moves from ``~/.kiro/agents``."""
    folder = Path("/srv/kiro-home/agents")
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(module, "validate_import_zip", lambda p: (True, "", {"version": 2}))
    # raising=False, so a handler that reads no kiro_agents_dir fails an assertion, not the patch.
    monkeypatch.setattr(module, "kiro_agents_dir", lambda: folder, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "elsewhere"))
    monkeypatch.setattr(
        module,
        "apply_import_zip",
        lambda *a, **k: {
            "items": [],
            "missing_agent_templates": [{"crew": "triage", "kiro_agent": "local-only"}],
        },
    )

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import?mode=merge",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 200, body
    assert body.get("agents_folder") == str(folder)


@pytest.mark.asyncio
async def test_memory_only_import_passes_the_flag(monkeypatch) -> None:
    module = _handler_module()
    seen: list[bool] = []
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(module, "validate_import_zip", lambda p: (True, "", {"version": 2}))

    def apply(zip_path, mode, *, channel_settings=None, memory_only=False, **_kw):
        seen.append(memory_only)
        return {"items": [], "components": ["memory"]}

    monkeypatch.setattr(module, "apply_import_zip", apply)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import?mode=merge&components=memory",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert seen == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("mode=replace", False),
        ("mode=replace&include_settings=0", False),
        ("mode=replace&include_settings=true", False),
        ("mode=replace&include_settings=1", True),
        ("mode=merge&include_settings=1", False),
    ],
)
async def test_only_an_explicit_pick_under_replace_reaches_the_import(
    monkeypatch, query, expected
) -> None:
    """An absent or other value keeps this install's config.json, config.local.json, hooks.json."""
    module = _handler_module()
    seen: list[bool] = []
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(module, "validate_import_zip", lambda p: (True, "", {"version": 2}))

    def apply(zip_path, mode, *, include_settings=False, **_kw):
        seen.append(include_settings)
        return {"items": []}

    monkeypatch.setattr(module, "apply_import_zip", apply)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            f"/api/portability/import?{query}",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert seen == [expected]


@pytest.mark.asyncio
async def test_a_validated_memory_manifest_scopes_the_import(monkeypatch) -> None:
    """Without ?components the validated declaration alone turns the filter on."""
    module = _handler_module()
    seen: list[bool] = []
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(
        module,
        "validate_import_zip",
        lambda p: (True, "", {"version": 2, "components": ["memory"]}),
    )

    def apply(zip_path, mode, *, channel_settings=None, memory_only=False, **_kw):
        seen.append(memory_only)
        return {"items": []}

    monkeypatch.setattr(module, "apply_import_zip", apply)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import?mode=merge",
            data=_zip_upload(),
            headers={"X-Test-User": "owner"},
        )

    assert response.status == 200
    assert seen == [True]


@pytest.mark.asyncio
async def test_a_memory_export_names_no_unbundled_templates(monkeypatch) -> None:
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    _patch_streaming_export(monkeypatch, module, plan=_FakePlan(), unbundled=(["reviewer"], 0))

    async with TestClient(TestServer(_make_app(module))) as client:
        memory = await client.get(
            "/api/portability/export?components=memory", headers={"X-Test-User": "owner"}
        )
        whole = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})

    assert module.UNBUNDLED_TEMPLATES_HEADER not in memory.headers
    assert whole.headers.get(module.UNBUNDLED_TEMPLATES_HEADER) == '["reviewer"]'


def _install_app_record(
    mc,
    app_id: str,
    *,
    origin: str,
    display_name: str | None = None,
    manifest: str | None = None,
    enabled: bool = True,
    source: str | None = None,
    source_url: str = "",
) -> None:
    """An app folder as an install leaves it: ``installed.json``, and ``app.json``
    when *display_name* or a raw *manifest* text is given."""
    entry = mc / "apps" / app_id
    entry.mkdir(parents=True)
    record = {
        "name": app_id,
        "version": "1.0.0",
        "origin": origin,
        "source": origin if source is None else source,
        "sourceUrl": source_url,
        "enabled": enabled,
    }
    (entry / "installed.json").write_text(json.dumps(record), encoding="utf-8")
    if display_name is not None:
        manifest = json.dumps({"name": app_id, "displayName": display_name, "version": "1.0.0"})
    if manifest is not None:
        (entry / "app.json").write_text(manifest, encoding="utf-8")


async def _export_headers(monkeypatch, module, mc, query: str = "") -> dict[str, str]:
    monkeypatch.setenv("KIROCREW_HOME", str(mc))
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    _patch_streaming_export(monkeypatch, module, plan=_FakePlan())
    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get(
            f"/api/portability/export{query}", headers={"X-Test-User": "owner"}
        )
        assert response.status == 200
        return dict(response.headers)


@pytest.mark.asyncio
async def test_a_whole_install_export_names_every_app_but_an_off_built_in(
    monkeypatch, tmp_path
) -> None:
    """Every app that is on, and every app the person installed, is named as the Apps
    page shows it, a damaged manifest or record by its id. A built-in that is off,
    adopted onto its repository or not, arrives off on every install, so it is not."""
    module = _handler_module()
    adoption = importlib.import_module("kiro_crew.apps.builtin_adoption")
    pinned = sorted(adoption.adoption_pin_names())[0]
    mc = tmp_path / "home"
    _install_app_record(mc, "notes", origin="builtin", display_name="Notes Board")
    _install_app_record(mc, "quiet", origin="builtin", display_name="Quiet", enabled=False)
    _install_app_record(
        mc,
        pinned,
        origin="registry",
        source=f"registry:{pinned}",
        source_url=adoption.adoption_repository(pinned),
        display_name="Adopted",
        enabled=False,
    )
    _install_app_record(mc, "minimal-app", origin="local", display_name="Minimal App")
    _install_app_record(mc, "parked", origin="local", display_name="Parked", enabled=False)
    _install_app_record(mc, "broken", origin="registry", manifest="{not json")
    _install_app_record(mc, "deep", origin="local")
    (mc / "apps" / "deep" / "installed.json").write_text("[" * 100_000, encoding="utf-8")
    (mc / "apps" / "not-installed").mkdir()

    whole = await _export_headers(monkeypatch, module, mc)
    memory = await _export_headers(monkeypatch, module, mc, "?components=memory")
    # An uninstall that keeps the app's data leaves its folder without a record.
    for leftover in ("installed.json", "app.json"):
        (mc / "apps" / "parked" / leftover).unlink()
    (mc / "apps" / "parked" / "data").mkdir()
    after_uninstall = await _export_headers(monkeypatch, module, mc)

    assert json.loads(whole[module.UNBUNDLED_APPS_HEADER]) == [
        "broken",
        "deep",
        "Minimal App",
        "Notes Board",
        "Parked",
    ]
    assert module.UNBUNDLED_APPS_HEADER not in memory
    assert json.loads(after_uninstall[module.UNBUNDLED_APPS_HEADER]) == [
        "broken",
        "deep",
        "Minimal App",
        "Notes Board",
    ]


@pytest.mark.asyncio
async def test_an_export_of_a_home_without_apps_names_none(monkeypatch, tmp_path) -> None:
    module = _handler_module()
    mc = tmp_path / "home"
    mc.mkdir()

    headers = await _export_headers(monkeypatch, module, mc)

    assert module.UNBUNDLED_APPS_HEADER not in headers
    assert not (mc / "apps").exists()


@pytest.mark.asyncio
async def test_the_app_notice_is_bounded_like_the_template_notice(monkeypatch, tmp_path) -> None:
    module = _handler_module()
    portability = importlib.import_module("kiro_crew.portability")
    mc = tmp_path / "home"
    total = portability.MAX_TEMPLATE_WARNINGS + 3
    for i in range(total):
        _install_app_record(mc, f"app-{i:02d}", origin="local")
    long_name = "A" * (portability.MAX_TEMPLATE_NAME_CHARS + 10)
    _install_app_record(mc, "long", origin="local", display_name=long_name)

    headers = await _export_headers(monkeypatch, module, mc)

    named = json.loads(headers[module.UNBUNDLED_APPS_HEADER])
    assert named[0] == "A" * (portability.MAX_TEMPLATE_NAME_CHARS - 1) + "\u2026"
    assert named[1:] == [f"app-{i:02d}" for i in range(19)] + ["+4"]


def test_the_import_names_the_apps_this_machine_has_not_set_up(monkeypatch, tmp_path) -> None:
    """The export records the apps its notice names; the import names each one this
    machine lacks, or has off though it was on there. One that was off there and is
    installed here is not named, and the import installs nothing."""
    portability = importlib.import_module("kiro_crew.portability")
    source, target = tmp_path / "source", tmp_path / "target"
    _install_app_record(source, "notes", origin="builtin", display_name="Notes Board")
    _install_app_record(source, "quiet", origin="builtin", display_name="Quiet", enabled=False)
    _install_app_record(source, "minimal-app", origin="local", display_name="Minimal App")
    _install_app_record(source, "parked", origin="local", display_name="Parked", enabled=False)
    _install_app_record(target, "notes", origin="builtin", display_name="Notes", enabled=False)
    _install_app_record(target, "parked", origin="local", display_name="Parked", enabled=False)
    monkeypatch.setenv("KIROCREW_HOME", str(source))
    archive, manifest = portability.create_export_zip()
    zip_path = tmp_path / "export.zip"
    zip_path.write_bytes(archive)
    monkeypatch.setenv("KIROCREW_HOME", str(target))

    summary = portability.apply_import_zip(zip_path, mode="merge")

    assert summary.get("missing_apps") == ["Minimal App", "Notes Board"]
    assert "missing_apps_more" not in summary
    assert manifest.get("unbundled_apps") == [
        {"id": "minimal-app", "name": "Minimal App", "enabled": True},
        {"id": "notes", "name": "Notes Board", "enabled": True},
        {"id": "parked", "name": "Parked", "enabled": False},
    ]
    assert sorted(entry.name for entry in (target / "apps").iterdir()) == ["notes", "parked"]


def test_the_import_reads_the_archive_app_list_as_untrusted(monkeypatch, tmp_path) -> None:
    """An id that is not an app name is skipped, a name is clipped, an unreadable
    record here counts as off, and an archive with no list names none."""
    portability = importlib.import_module("kiro_crew.portability")
    mc = tmp_path / "home"
    _install_app_record(mc, "here", origin="local")
    _install_app_record(mc, "deep", origin="local")
    (mc / "apps" / "deep" / "installed.json").write_text("[" * 100_000, encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(mc))
    long_name = "L" * (portability.MAX_TEMPLATE_NAME_CHARS + 5)
    rows = [
        {"id": "../escape", "name": "Escape", "enabled": True},
        {"id": "here", "name": "Here", "enabled": True},
        {"id": "deep", "name": "Deep", "enabled": True},
        {"id": "gone", "name": "", "enabled": "no"},
        {"id": "long", "name": long_name},
        "junk",
    ]

    assert portability.apps_not_set_up({"unbundled_apps": rows}) == (
        ["Deep", "gone", "L" * (portability.MAX_TEMPLATE_NAME_CHARS - 1) + "\u2026"],
        0,
        0,
    )
    assert portability.apps_not_set_up({"version": 3}) == ([], 0, 0)
    assert portability.apps_not_set_up(None) == ([], 0, 0)


def test_the_import_counts_the_apps_past_the_recorded_list(monkeypatch, tmp_path) -> None:
    """The export counts the apps past `MAX_RECORDED_APPS`, and the import counts them,
    with an archive list's own rows past the cap, as not checked here: never named and
    never folded into `missing_apps_more`."""
    portability = importlib.import_module("kiro_crew.portability")
    # Shared by the facade and its owner, so patched through the facade (the mirror).
    monkeypatch.setattr(portability, "MAX_RECORDED_APPS", 2)
    source, target = tmp_path / "source", tmp_path / "target"
    for app_id in ("app-a", "app-b", "app-c", "app-d", "app-e"):
        _install_app_record(source, app_id, origin="local")
    _install_app_record(target, "app-b", origin="local")
    monkeypatch.setenv("KIROCREW_HOME", str(source))
    archive, manifest = portability.create_export_zip()
    _, memory_manifest = portability.create_export_zip(memory_only=True)
    zip_path = tmp_path / "export.zip"
    zip_path.write_bytes(archive)
    monkeypatch.setenv("KIROCREW_HOME", str(target))

    summary = portability.apply_import_zip(zip_path, mode="merge")

    assert [app["id"] for app in manifest["unbundled_apps"]] == ["app-a", "app-b"]
    assert manifest.get("unbundled_apps_past_cap") == 3
    assert "unbundled_apps" not in memory_manifest
    assert "unbundled_apps_past_cap" not in memory_manifest
    assert summary.get("missing_apps") == ["app-a"]
    assert "missing_apps_more" not in summary
    assert summary.get("missing_apps_unlisted") == 3
    rows = [{"id": f"x-{i}", "name": f"X{i}", "enabled": True} for i in range(5)]
    listed = {"unbundled_apps": rows}
    assert portability.apps_not_set_up({**listed, "unbundled_apps_past_cap": 4}) == (
        ["X0", "X1"],
        0,
        7,
    )
    for bad in (True, -1, 0, 2.5, "9", None):
        assert portability.apps_not_set_up({**listed, "unbundled_apps_past_cap": bad}) == (
            ["X0", "X1"],
            0,
            3,
        )
    assert portability.apps_not_set_up({"unbundled_apps_past_cap": 9}) == ([], 0, 0)


# --- The export streams, so the first byte does not wait for the whole build ---


@pytest.mark.asyncio
async def test_export_head_arrives_before_the_build_finishes(monkeypatch) -> None:
    """The response head (first byte on the wire) must reach
    the client while the archive build is still running -- otherwise a proxy with a
    first-byte timeout closes a large export before it ever starts. The build is
    blocked here; the head must still arrive.
    """
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(module, "plan_export", lambda **_k: _FakePlan())
    monkeypatch.setattr(module, "unbundled_agent_templates", lambda *a, **k: ([], 0))

    build_started = threading.Event()
    release = threading.Event()

    def slow_stream(write, _plan):
        build_started.set()
        release.wait(timeout=30)
        write(b"PKdone")
        return {"created_at": "t", "contents": {}}

    monkeypatch.setattr(module, "stream_export_zip", slow_stream)

    async with TestClient(TestServer(_make_app(module))) as client:
        get_task = asyncio.ensure_future(
            client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        )
        # Wait on the signal the builder emits, not a fixed poll (testing rule D1).
        await async_wait_until(
            build_started.is_set, describe=lambda: "the build to start", off_loop=True
        )

        try:
            # The build is blocked; the head must still arrive. await_until fails by
            # name on a hang under its own lost-run bound rather than a tuned number.
            resp = await await_until(get_task, what="the response head")
            assert resp.status == 200
            assert "attachment" in resp.headers["Content-Disposition"]
        finally:
            release.set()
            resp = await await_until(get_task, what="the finished response")
            body = await resp.read()
            assert body == b"PKdone"


@pytest.mark.asyncio
async def test_export_streams_every_chunk_the_builder_writes(monkeypatch) -> None:
    """The body the client receives is exactly what the builder wrote, in order."""
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(module, "plan_export", lambda **_k: _FakePlan())
    monkeypatch.setattr(module, "unbundled_agent_templates", lambda *a, **k: ([], 0))

    chunks = [b"PK\x03\x04", b"a" * 1000, b"b" * 1000, b"PK\x05\x06tail"]

    def stream(write, _plan):
        for c in chunks:
            write(c)
        return {"created_at": "t", "contents": {}}

    monkeypatch.setattr(module, "stream_export_zip", stream)

    async with TestClient(TestServer(_make_app(module))) as client:
        resp = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        body = await resp.read()

    assert resp.status == 200
    assert body == b"".join(chunks)


@pytest.mark.asyncio
async def test_export_head_carries_security_headers(monkeypatch) -> None:
    """The streamed export flushes its own head on prepare() inside the handler,
    before no_cache_middleware runs, so the handler must apply the dashboard's
    cache-control and security headers itself. Assert the head carries no-store and
    nosniff -- without the handler-side call they would be absent on this response.
    The test app installs NO security middleware, so a present header proves the
    handler set it.
    """
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(module, "plan_export", lambda **_k: _FakePlan())
    monkeypatch.setattr(module, "unbundled_agent_templates", lambda *a, **k: ([], 0))

    def stream(write, _plan):
        write(b"PK\x03\x04done")
        return {"created_at": "t", "contents": {}}

    monkeypatch.setattr(module, "stream_export_zip", stream)

    async with TestClient(TestServer(_make_app(module))) as client:
        resp = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        await resp.read()

    assert resp.status == 200
    assert resp.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    # The export's own advisory headers survive the security pass (setdefault).
    assert "attachment" in resp.headers["Content-Disposition"]


@pytest.mark.asyncio
async def test_export_build_failure_after_headers_is_fail_safe(monkeypatch) -> None:
    """An error once streaming has begun cannot become an HTTP status. aiohttp's
    finish_response would call write_eof() on a returned StreamResponse and emit the
    chunked terminator -- making a half archive look complete. The handler must
    instead abort the transport so the client's body read FAILS (an incomplete-body
    error), never returns a short "complete" zip. SEL records an error, not an ok.
    """
    from aiohttp import ClientPayloadError

    module = _handler_module()
    log = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: log)
    monkeypatch.setattr(module, "plan_export", lambda **_k: _FakePlan())
    monkeypatch.setattr(module, "unbundled_agent_templates", lambda *a, **k: ([], 0))

    def stream(write, _plan):
        write(b"PKpartial-archive-bytes" * 100)  # enough to flush out the head + body
        raise RuntimeError("disk vanished mid-build")

    monkeypatch.setattr(module, "stream_export_zip", stream)

    async with TestClient(TestServer(_make_app(module))) as client:
        resp = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        # The head went out as 200 (it had to -- the error came after it).
        assert resp.status == 200
        # The aborted transport makes the body read raise, rather than returning a
        # clean (and misleadingly "complete") short archive.
        with pytest.raises(ClientPayloadError):
            await resp.read()

    # The failure is recorded, and no "ok" outcome was logged for this request.
    assert any(e.get("outcome") == "error" for e in log.events)
    assert not any(e.get("outcome") == "ok" for e in log.events)


def _home_with_one_chat(tmp_path):
    """A minimal crew home whose sessions/ holds one exportable persistent chat."""
    mc = tmp_path / ".kirocrew"
    (mc / "sessions").mkdir(parents=True)
    (mc / "config.json").write_text("{}")
    header = json.dumps({"_type": "metadata", "title": "chat", "memory_mode": "persistent"})
    row = json.dumps({"role": "user", "content": "hi", "ts": "2026-01-01T00:00:00"})
    (mc / "sessions" / "dashboard_kept.jsonl").write_text(header + "\n" + row + "\n")
    return mc


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["disconnect", "cancel"])
async def test_export_disconnect_releases_the_builder_and_its_lock(
    monkeypatch, tmp_path, how
) -> None:
    """When the client goes away mid-stream (hang up, or handler cancellation), the
    builder thread must not stay parked on backpressure holding a chat's history
    lock -- that would wedge every later write to that chat. After the client goes,
    the build thread exits and the lock is free: a fresh locked_stems acquires it.
    """
    from kiro_crew.history import ConversationLog

    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())
    monkeypatch.setattr(module, "plan_export", lambda **_k: _FakePlan())
    monkeypatch.setattr(module, "unbundled_agent_templates", lambda *a, **k: ([], 0))

    mc = _home_with_one_chat(tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(mc))
    sessions_dir = mc / "sessions"

    lock_held = threading.Event()
    build_done = threading.Event()

    def stream(write, _plan):
        # Hold the real per-chat lock, like _write_sessions does, then keep
        # handing chunks over. Once the client is gone the handler sets abort and
        # frees the backpressure slots, so the next write() raises _ExportAborted
        # out of here -- which must unwind this `with`, releasing the lock.
        log = ConversationLog(base_dir=sessions_dir)
        try:
            with log.locked_stems(["dashboard_kept"]):
                lock_held.set()
                while True:
                    write(b"x" * 2048)
        finally:
            build_done.set()
        return {"created_at": "t", "contents": {}}

    monkeypatch.setattr(module, "stream_export_zip", stream)

    async with TestClient(TestServer(_make_app(module))) as client:
        resp = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        assert resp.status == 200
        # Read one chunk so the build is underway and holding the lock.
        await resp.content.readany()
        assert lock_held.wait(timeout=5), "the build never acquired the chat lock"
        if how == "disconnect":
            resp.close()  # client hangs up
        else:
            # Cancel the handler's task the way a disconnect does under aiohttp.
            await client.close()

    # The builder thread must unwind (not stay parked on backpressure).
    assert build_done.wait(timeout=10), "the build thread did not exit after disconnect"

    # And its lock must be free: a fresh acquire succeeds promptly rather than
    # blocking on a parked holder.
    freed = threading.Event()

    def _try_lock():
        log = ConversationLog(base_dir=sessions_dir)
        with log.locked_stems(["dashboard_kept"]):
            freed.set()

    t = threading.Thread(target=_try_lock, daemon=True)
    t.start()
    t.join(timeout=10)
    assert freed.is_set(), "the chat lock was never released by the torn-down build"


@pytest.mark.asyncio
async def test_export_stalled_client_tears_down_and_frees_the_lock(monkeypatch, tmp_path) -> None:
    """A client that reads the head and then STOPS reading leaves the socket open
    with a full send buffer, so ``resp.write()`` blocks indefinitely -- and the
    builder thread stays parked inside the per-chat history lock, wedging every
    later write to that chat. The handler bounds each write with
    ``_EXPORT_STREAM_WRITE_TIMEOUT_SECS``; when it expires it must tear the builder
    down (releasing the lock), abort the transport, and record an SEL error. A fresh
    ``locked_stems`` on the chat must then acquire the lock within a bound.
    """
    from kiro_crew.history import ConversationLog

    module = _handler_module()
    log = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: log)
    monkeypatch.setattr(module, "plan_export", lambda **_k: _FakePlan())
    monkeypatch.setattr(module, "unbundled_agent_templates", lambda *a, **k: ([], 0))
    # Trip the write deadline quickly, and keep the queue + pieces tiny so the
    # backpressure buffer and the socket buffer fill without needing a huge volume.
    monkeypatch.setattr(module, "_EXPORT_STREAM_WRITE_TIMEOUT_SECS", 0.2)
    monkeypatch.setattr(module, "_EXPORT_STREAM_QUEUE_DEPTH", 1)
    monkeypatch.setattr(module, "_EXPORT_STREAM_CHUNK_BYTES", 1024)

    mc = _home_with_one_chat(tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(mc))
    sessions_dir = mc / "sessions"

    lock_held = threading.Event()
    build_done = threading.Event()

    def stream(write, _plan):
        # Hold the real per-chat lock, then push chunks forever. Once the stalled
        # client trips the write timeout the handler sets abort and frees the
        # backpressure slots, so the next write() raises _ExportAborted out of here,
        # unwinding this `with` and releasing the lock.
        log_ = ConversationLog(base_dir=sessions_dir)
        try:
            with log_.locked_stems(["dashboard_kept"]):
                lock_held.set()
                while True:
                    write(b"x" * 4096)
        finally:
            build_done.set()
        return {"created_at": "t", "contents": {}}

    monkeypatch.setattr(module, "stream_export_zip", stream)

    async with TestClient(TestServer(_make_app(module))) as client:
        resp = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        # The head arrived; now stop reading entirely. The builder keeps producing,
        # the send buffer fills, and a resp.write() blocks past the deadline.
        assert resp.status == 200
        await async_wait_until(
            lock_held.is_set, describe=lambda: "the build to acquire the chat lock", off_loop=True
        )

        # The torn-down build thread must exit (not stay parked on backpressure).
        await async_wait_until(
            build_done.is_set,
            describe=lambda: "the build thread to exit after the stalled write",
            off_loop=True,
        )
        resp.close()

    # The lock must be free: a fresh acquire succeeds rather than blocking on a
    # parked holder.
    freed = threading.Event()

    def _try_lock():
        log_ = ConversationLog(base_dir=sessions_dir)
        with log_.locked_stems(["dashboard_kept"]):
            freed.set()

    threading.Thread(target=_try_lock, daemon=True).start()
    await async_wait_until(
        freed.is_set,
        describe=lambda: "the chat lock to be released after the stalled-client teardown",
        off_loop=True,
    )

    # The stall was recorded as an error, and no "ok" outcome was logged.
    assert any(
        e.get("outcome") == "error" and e.get("error") == "client stalled mid-stream"
        for e in log.events
    )
    assert not any(e.get("outcome") == "ok" for e in log.events)


def _manifest_upload(manifest: bytes) -> FormData:
    """A real zip whose one top-level manifest holds *manifest* verbatim."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("export/MANIFEST.json", manifest)
    data = FormData()
    data.add_field("file", buf.getvalue(), filename="export.zip")
    return data


#: Manifests that are not a JSON object: bad JSON, valid JSON of another type,
#: and bytes json cannot decode as text. Each is an invalid archive, never a 500.
_UNUSABLE_MANIFESTS = [
    b"{bad",
    b"[]",
    b"null",
    b'"export"',
    b"7",
    b"\xff\xfe\x00",
    pytest.param(b"[" * 100_000, id="nested-too-deep"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("manifest", _UNUSABLE_MANIFESTS)
async def test_an_unusable_manifest_is_a_400_on_import(monkeypatch, manifest: bytes) -> None:
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/import",
            data=_manifest_upload(manifest),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 400
    assert body["code"] == "import_archive_invalid"
    assert body["error"].startswith("Invalid manifest")
    assert [e["outcome"] for e in audit.events] == ["denied"]


@pytest.mark.asyncio
@pytest.mark.parametrize("manifest", _UNUSABLE_MANIFESTS)
async def test_an_unusable_manifest_is_refused_on_preview(monkeypatch, manifest: bytes) -> None:
    module = _handler_module()
    monkeypatch.setattr(module, "_sel", lambda: _AuditLog())

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.post(
            "/api/portability/preview",
            data=_manifest_upload(manifest),
            headers={"X-Test-User": "owner"},
        )
        body = await response.json()

    assert response.status == 200
    assert body["ok"] is False
    assert body["error"].startswith("Invalid manifest")
