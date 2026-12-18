"""``ctx.workflows`` (seam level 35): an app runs the Dynamic Workflows it ships, as itself.

What is pinned, per ruling D13 B ("a dedicated seam; the routes keep refusing apps; only
declared workflows; run as the app through the same approval, admission and SEL; only its
own runs; shown at install"): the seam exists only for a manifest with a
``permissions.workflows`` list; each id is a staged explicit-only grant entry, shown at the
trust prompt, disclosed before a store install, printed in the install summary, held on the
app page and held to the wheel copy at adoption; every start re-reads the declaration, the
owner's sealed enable and the approved set, runs only the script the app's own tree ships,
under Shared Crew admission and with the app on the run's execution context; status, result
and cancel answer only for a run that context names as this app's; every refusal writes one
denial row; a step of the app's run is judged under the app and holds none of Kiro Crew's
own tools.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import app_workflows as catalog
from kiro_crew.apps import host_exec_grants, manager
from kiro_crew.apps import workflows_sdk as wf_sdk
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.apps.point_grants import (
    explicit_only_grant_families,
    grant_source,
    point_grant_families,
)
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "research-app"
OTHER = "other-app"
WORKFLOW = "research"
SECOND = "summarize"
SOURCE = 'META = {"name": "research"}\n\n\nasync def workflow(ctx):\n    return {"ok": True}\n'
_TOKEN = github_classic(seed=33)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch, tmp_path) -> dict[str, Any]:
    """The app declares the workflows and ships them; the owner enabled and approved them."""
    state: dict[str, Any] = {"declared": [WORKFLOW, SECOND], "enabled": True, "approved": None}
    root = tmp_path / "apps" / APP
    (root / catalog.WORKFLOWS_DIR).mkdir(parents=True)
    # Bytes, so a Windows text write does not turn the script's newlines into CRLF.
    (root / catalog.WORKFLOWS_DIR / f"{WORKFLOW}.py").write_bytes(SOURCE.encode("utf-8"))
    (root / catalog.WORKFLOWS_DIR / f"{SECOND}.py").write_bytes(SOURCE.encode("utf-8"))
    state["root"] = root

    def _manifest(name: str) -> AppManifest | None:
        if name != APP:
            return None
        return AppManifest.from_dict(
            {"name": APP, "version": "1.0.0", "permissions": {"workflows": state["declared"]}}
        )

    def _staged(name: str, family: str, read_declared: Any) -> list[str]:
        assert family == catalog.GRANT_FAMILY
        declared = list(read_declared() or [])
        approved = state["approved"]
        return declared if approved is None else [e for e in declared if e in approved]

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(manager, "staged_app_grants", _staged)
    monkeypatch.setattr(manager, "app_dir", lambda name: tmp_path / "apps" / name)
    monkeypatch.setattr("kiro_crew.apps.execution.shipped_builtin_app_root", lambda name: None)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: state["enabled"])
    return state


def _execution(app: Any) -> ExecutionContext:
    return ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew", app=app)


class _Service:
    """A workflow service double: records starts and cancels, answers snapshots."""

    def __init__(self) -> None:
        self.starts: list[tuple[str, dict[str, Any]]] = []
        self.cancelled: list[str] = []
        self.handles: dict[str, Any] = {}
        self.answer: dict[str, Any] = {"run_id": "wf_000007"}
        self.registry = SimpleNamespace(get=self.handles.get)

    async def start(self, source: str, **kwargs: Any) -> dict[str, Any]:
        self.starts.append((source, kwargs))
        return dict(self.answer)

    def own(self, run_id: str, app: Any, author: Any = None) -> None:
        """A run whose execution context names *app*, authored as the seam authors it."""
        if author is None:
            author = f"app:{app}" if app else ""
        self.handles[run_id] = SimpleNamespace(execution_context=_execution(app), author=author)

    def status(self, run_id: str) -> dict[str, Any]:
        return {"run_id": run_id, "status": "running", "error": _TOKEN}

    def result(self, run_id: str) -> dict[str, Any]:
        return {"run_id": run_id, "status": "finished", "events": [], "result": {_TOKEN: 1}}

    async def cancel(self, run_id: str) -> bool:
        self.cancelled.append(run_id)
        return True


class _Admission:
    def __init__(self, *, rejected: bool = False) -> None:
        self.rejected = rejected
        self.reason = SimpleNamespace(value="crew_active_limit") if rejected else None
        self.work = None
        self.attached: list[tuple[str, tuple[str, ...]]] = []
        self.abandoned = 0

    async def attach_child(self, execution_id: str, *, also: tuple[str, ...] = ()) -> None:
        self.attached.append((execution_id, also))

    async def abandon(self) -> None:
        self.abandoned += 1


@pytest.fixture()
def admission(monkeypatch) -> dict[str, Any]:
    box: dict[str, Any] = {"admission": _Admission(), "calls": []}

    async def _admit(service: Any, app: str) -> _Admission:
        box["calls"].append((service, app))
        return box["admission"]

    monkeypatch.setattr("kiro_crew.shared_crew.admission_entry.admit_app_workflow_run", _admit)
    return box


def _sdk(service: Any = None, app: str = APP) -> wf_sdk.AppWorkflowsSDK:
    host = {"state": SimpleNamespace(workflow_service=service)}
    return wf_sdk.AppWorkflowsSDK(app, host)


def _denials(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(r["operation"], r["error"]) for r in rows if r["outcome"] == "denied"]


# ── the declaration ────────────────────────────────────────────────────────


def test_a_declaration_keeps_valid_ids_once_in_order() -> None:
    declared = catalog.declared_workflows(
        [WORKFLOW, "Bad", "-x", "a" * 65, "con", 3, "../x", WORKFLOW, SECOND]
    )
    assert declared == [WORKFLOW, SECOND]
    assert catalog.declared_workflows("research") == []
    assert catalog.declared_workflows(None) == []
    many = [f"w{n}" for n in range(catalog.MAX_DECLARED + 5)]
    assert catalog.declared_workflows(many) == many[: catalog.MAX_DECLARED]


def test_the_manifest_round_trips_the_declaration() -> None:
    manifest = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"workflows": [WORKFLOW, "BAD"]}}
    )
    assert manifest.permissions.workflows == [WORKFLOW]
    assert manifest.permissions.to_dict()["workflows"] == [WORKFLOW]


def test_the_workflows_are_a_staged_explicit_grant_family() -> None:
    assert catalog.GRANT_FAMILY in point_grant_families()
    assert catalog.GRANT_FAMILY in explicit_only_grant_families()
    source = grant_source({"permissions": {"workflows": [WORKFLOW, "Nope"]}})
    assert source is not None and source[catalog.GRANT_FAMILY] == [WORKFLOW]


def test_a_set_stored_before_the_key_approves_no_workflow() -> None:
    from kiro_crew.apps.manager_records import _parse_approved_grants

    assert _parse_approved_grants({"api": [], "events": []})[catalog.GRANT_FAMILY] == []


def test_an_update_that_adds_a_workflow_holds_it_for_the_owner() -> None:
    from kiro_crew.apps.manager_records import (
        _approved_grants_after_manifest_change,
        _parse_approved_grants,
    )

    def manifest(ids: list[str]) -> AppManifest:
        return AppManifest.from_dict(
            {"name": APP, "version": "1.0.0", "permissions": {"workflows": ids}}
        )

    stored = _parse_approved_grants({"api": [], "events": [], "workflows": [WORKFLOW]})
    approved = _approved_grants_after_manifest_change(
        existing_approved=stored,
        old_permissions=grant_source(manifest([WORKFLOW])),
        new_permissions=grant_source(manifest([WORKFLOW, SECOND])),
    )
    assert approved[catalog.GRANT_FAMILY] == [WORKFLOW]


# ── shown at install, held on the page ─────────────────────────────────────


def test_the_trust_surfaces_name_the_workflows() -> None:
    disclosed = _disclosed_permissions_manifest(
        {"permissions": {"workflows": [WORKFLOW, "Not An Id"]}}
    )
    assert disclosed == {"permissions": {"workflows": [WORKFLOW]}}
    summary = format_permissions_summary(
        AppManifest.from_dict(
            {"name": APP, "version": "1.0.0", "permissions": {"workflows": [WORKFLOW]}}
        )
    )
    assert "Workflows:" in summary and WORKFLOW in summary


def test_the_app_row_splits_approved_and_held_workflows(granted) -> None:
    granted["approved"] = [WORKFLOW]
    row = catalog.workflows_grant_row(APP, {"permissions": {"workflows": [WORKFLOW, SECOND]}})
    assert row == {"workflowsGrant": {"approved": [WORKFLOW], "staged": [SECOND]}}
    assert catalog.workflows_grant_row(APP, {"permissions": {}}) == {}


# ── adoption (E9) ──────────────────────────────────────────────────────────


def _manifest(ids: list[str]) -> AppManifest:
    return AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"workflows": ids}}
    )


def test_an_adopted_copy_declares_only_the_wheel_copys_workflows() -> None:
    wheel = _manifest([WORKFLOW])
    baseline = GrantBaseline(
        permissions=wheel.permissions, grants=grant_source(wheel), approved=None
    )
    assert widening_refusal(_manifest([WORKFLOW]), baseline) is None
    assert widening_refusal(_manifest([WORKFLOW, SECOND]), baseline) == "permission_widening"
    bare = AppManifest.from_dict({"name": APP, "version": "1.0.0"})
    none = GrantBaseline(permissions=bare.permissions, grants=grant_source(bare), approved=None)
    assert widening_refusal(_manifest([WORKFLOW]), none) == "permission_widening"


def test_equal_declarations_adopt_over_a_set_stored_before_the_family() -> None:
    """A record whose approved set predates the key still adopts the same declaration."""
    from kiro_crew.apps.manager_records import _parse_approved_grants

    wheel = _manifest([WORKFLOW])
    stored = _parse_approved_grants({"api": [], "events": []})
    baseline = GrantBaseline(
        permissions=wheel.permissions, grants=grant_source(wheel), approved=stored
    )
    assert widening_refusal(_manifest([WORKFLOW]), baseline) is None


# ── the context ────────────────────────────────────────────────────────────


def test_the_context_offers_it_only_for_a_declared_list(tmp_path) -> None:
    host = {"state": SimpleNamespace(workflow_service=None)}

    def ctx(permissions: dict[str, Any], turn_host: Any = host) -> Any:
        return build_app_context(APP, tmp_path, permissions=permissions, turn_host=turn_host)

    assert ctx({}).workflows is None
    assert ctx({"workflows": "research"}).workflows is None
    assert ctx({"workflows": [WORKFLOW]}, turn_host=None).workflows is None
    sdk = ctx({"workflows": [WORKFLOW]}).workflows
    assert isinstance(sdk, wf_sdk.AppWorkflowsSDK) and sdk.app_name == APP
    # The hook contexts hand the approved list, empty while every id waits for the owner.
    assert isinstance(ctx({"workflows": []}).workflows, wf_sdk.AppWorkflowsSDK)


def test_the_listing_answers_the_approved_ids_now(granted) -> None:
    granted["approved"] = [SECOND]
    assert _run(_sdk().workflows()) == (SECOND,)
    granted["enabled"] = False
    assert _run(_sdk().workflows()) == ()


# ── a start ────────────────────────────────────────────────────────────────


def test_a_declared_approved_workflow_runs_as_the_app(granted, admission, rows) -> None:
    service = _Service()
    out = _run(_sdk(service).run(WORKFLOW, args={"question": "q"}, name="campaign-1"))
    assert out.ok and out.run_id == "wf_000007" and out.workflow == WORKFLOW
    [(source, kwargs)] = service.starts
    assert source == SOURCE
    assert kwargs["args"] == {"question": "q"} and kwargs["name"] == "campaign-1"
    assert kwargs["author"] == f"app:{APP}"
    assert kwargs["execution_context"].app == APP
    assert admission["calls"] == [(service, APP)]
    assert admission["admission"].attached == [
        ("wf_000007", catalog.step_session_keys("wf_000007"))
    ]
    assert _denials(rows) == []
    [allowed] = [r for r in rows if r["outcome"] == "allowed"]
    assert allowed["caller"] == f"app:{APP}" and allowed["source"] == "app_context"
    assert "run=wf_000007" in allowed["resources"] and "question" not in allowed["resources"]


@pytest.mark.parametrize(
    ("workflow", "kwargs"),
    [
        ("Research", {}),
        ("../research", {}),
        (7, {}),
        (WORKFLOW, {"args": ["not", "an", "object"]}),
        (WORKFLOW, {"args": {"x": {1, 2}}}),
        (WORKFLOW, {"args": {"x": float("nan")}}),
        (WORKFLOW, {"args": {"x": "y" * (wf_sdk.MAX_ARGS_BYTES + 1)}}),
        (WORKFLOW, {"name": "x" * (wf_sdk.MAX_NAME_CHARS + 1)}),
        (WORKFLOW, {"name": "line\nbreak"}),
    ],
)
def test_a_malformed_call_is_refused_before_any_read(
    granted, admission, rows, workflow, kwargs
) -> None:
    service = _Service()
    out = _run(_sdk(service).run(workflow, **kwargs))
    assert out.refused == wf_sdk.INVALID_ARGUMENTS
    assert service.starts == [] and admission["calls"] == []
    assert _denials(rows) == [("app_workflow_run", wf_sdk.INVALID_ARGUMENTS)]


def test_an_undeclared_workflow_is_refused(granted, admission, rows) -> None:
    service = _Service()
    out = _run(_sdk(service).run("undeclared"))
    assert out.refused == wf_sdk.NOT_DECLARED
    granted["declared"] = []
    assert _run(_sdk(service).run(WORKFLOW)).refused == wf_sdk.NOT_DECLARED
    assert service.starts == []
    assert _denials(rows) == [("app_workflow_run", wf_sdk.NOT_DECLARED)] * 2


def test_a_disabled_app_or_an_unreadable_grant_runs_nothing(
    granted, admission, rows, monkeypatch
) -> None:
    service = _Service()
    granted["enabled"] = False
    assert _run(_sdk(service).run(WORKFLOW)).refused == wf_sdk.NOT_ENABLED

    def _broken(name: str) -> None:
        raise OSError("unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _broken)
    granted["enabled"] = True
    assert _run(_sdk(service).run(WORKFLOW)).refused == wf_sdk.NOT_ENABLED
    assert service.starts == []
    assert _denials(rows) == [("app_workflow_run", wf_sdk.NOT_ENABLED)] * 2


def test_an_added_workflow_waits_for_the_owner(granted, admission, rows) -> None:
    service = _Service()
    granted["approved"] = [WORKFLOW]
    held = _run(_sdk(service).run(SECOND))
    assert (held.refused, held.workflow) == (wf_sdk.NOT_APPROVED, SECOND)
    assert service.starts == []
    assert _run(_sdk(service).run(WORKFLOW)).ok
    granted["approved"] = [WORKFLOW, SECOND]
    assert _run(_sdk(service).run(SECOND)).ok
    assert _denials(rows) == [("app_workflow_run", wf_sdk.NOT_APPROVED)]


def test_only_the_script_the_apps_tree_ships_runs(granted, admission, rows) -> None:
    service = _Service()
    (granted["root"] / catalog.WORKFLOWS_DIR / f"{SECOND}.py").unlink()
    assert _run(_sdk(service).run(SECOND)).refused == wf_sdk.WORKFLOW_UNAVAILABLE
    assert service.starts == []
    assert _denials(rows) == [("app_workflow_run", wf_sdk.WORKFLOW_UNAVAILABLE)]


def test_a_script_reached_through_a_link_is_refused(granted, admission, rows, tmp_path) -> None:
    # The app's workflows folder is a link (a junction on Windows) to a folder outside
    # its tree, so the script opens fine but its real path leaves the tree.
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / f"{SECOND}.py").write_bytes(SOURCE.encode("utf-8"))
    workflows = granted["root"] / catalog.WORKFLOWS_DIR
    for script in workflows.iterdir():
        script.unlink()
    workflows.rmdir()
    make_dir_link(workflows, outside)
    service = _Service()
    assert _run(_sdk(service).run(SECOND)).refused == wf_sdk.WORKFLOW_UNAVAILABLE
    assert service.starts == []
    assert _denials(rows) == [("app_workflow_run", wf_sdk.WORKFLOW_UNAVAILABLE)]


def test_no_service_and_a_refused_admission_start_nothing(granted, admission, rows) -> None:
    assert _run(_sdk(None).run(WORKFLOW)).refused == wf_sdk.SERVICE_UNAVAILABLE
    service = _Service()
    admission["admission"] = _Admission(rejected=True)
    out = _run(_sdk(service).run(WORKFLOW))
    assert (out.refused, out.error) == (wf_sdk.ADMISSION_REFUSED, "crew_active_limit")
    assert service.starts == []
    assert _denials(rows) == [
        ("app_workflow_run", wf_sdk.SERVICE_UNAVAILABLE),
        ("app_workflow_run", wf_sdk.ADMISSION_REFUSED),
    ]


def test_a_start_the_service_refuses_gives_its_slot_back(granted, admission, rows) -> None:
    service = _Service()
    service.answer = {"error": f"line 1: bad script {_TOKEN}"}
    out = _run(_sdk(service).run(WORKFLOW))
    assert out.refused == wf_sdk.START_FAILED and "bad script" in out.error
    assert _TOKEN not in out.error
    assert admission["admission"].abandoned == 1 and admission["admission"].attached == []
    assert _denials(rows) == [("app_workflow_run", wf_sdk.START_FAILED)]


def test_a_start_that_raises_gives_its_slot_back(granted, admission, rows) -> None:
    service = _Service()

    async def _raise(source: str, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("boom")

    service.start = _raise  # type: ignore[method-assign]
    assert _run(_sdk(service).run(WORKFLOW)).refused == wf_sdk.START_FAILED
    assert admission["admission"].abandoned == 1


def test_the_admission_charges_the_apps_own_principal(monkeypatch) -> None:
    from kiro_crew.shared_crew import admission_entry
    from kiro_crew.shared_crew import admission_gate as gate
    from kiro_crew.shared_crew.admission import OperationKind
    from kiro_crew.shared_crew.contracts import Principal

    admitted: list[dict[str, Any]] = []
    registered: list[Any] = []

    class _Gate:
        enabled = True

        def register_probe(self, operation: Any, probe: Any) -> None:
            registered.append(operation)

        def register_cancel(self, operation: Any, hook: Any) -> None:
            registered.append(operation)

        async def admit(self, **kwargs: Any) -> Any:
            admitted.append(kwargs)
            return SimpleNamespace(admitted=False, replayed=False, work=None)

    service = _Gate()

    async def _current() -> Any:
        return service

    monkeypatch.setattr(gate, "installed_service", lambda: service)
    monkeypatch.setattr(gate, "current_service", _current)
    _run(admission_entry.admit_app_workflow_run(_Service(), APP))
    [call] = admitted
    assert call["budget_key"] == Principal.system(f"app:{APP}").id
    assert call["session_key"] == f"app:{APP}"
    assert call["operation"] == OperationKind.WORKFLOW and call["allow_queue"] is False
    assert registered == [OperationKind.WORKFLOW, OperationKind.WORKFLOW]


# ── own runs only ──────────────────────────────────────────────────────────


def test_the_app_reads_and_cancels_its_own_run(rows) -> None:
    service = _Service()
    service.own("wf_000001", APP)
    status = _run(_sdk(service).status("wf_000001"))
    assert status.ok and status.snapshot["status"] == "running"
    assert _TOKEN not in json.dumps(status.snapshot)
    result = _run(_sdk(service).result("wf_000001"))
    assert result.ok and _TOKEN not in json.dumps(result.snapshot)
    result.snapshot["status"] = "edited"
    assert service.result("wf_000001")["status"] == "finished"
    cancel = _run(_sdk(service).cancel("wf_000001"))
    assert cancel.ok and cancel.cancelled and service.cancelled == ["wf_000001"]
    assert _denials(rows) == []
    [allowed] = [r for r in rows if r["outcome"] == "allowed"]
    assert allowed["operation"] == "app_workflow_cancel"


@pytest.mark.parametrize(
    ("owner", "code"),
    [
        (OTHER, wf_sdk.NOT_OWN_RUN),
        ("", wf_sdk.NOT_OWN_RUN),
    ],
)
def test_another_apps_run_and_a_persons_run_are_refused(rows, owner, code) -> None:
    service = _Service()
    service.own("wf_000002", owner)
    for operation in ("status", "result", "cancel"):
        out = _run(getattr(_sdk(service), operation)("wf_000002"))
        assert (out.refused, out.snapshot) == (code, None)
    assert service.cancelled == []
    assert _denials(rows) == [
        ("app_workflow_status", code),
        ("app_workflow_result", code),
        ("app_workflow_cancel", code),
    ]


def test_a_persons_rerun_of_the_apps_run_is_not_the_apps(rows) -> None:
    """A rerun keeps the app's execution context and governance, but the person is its author."""
    service = _Service()
    service.own("wf_000005", APP, author="")
    service.own("wf_000006", APP, author="dashboard:chat-1")
    for run_id in ("wf_000005", "wf_000006"):
        assert _run(_sdk(service).cancel(run_id)).refused == wf_sdk.NOT_OWN_RUN
        assert _run(_sdk(service).status(run_id)).refused == wf_sdk.NOT_OWN_RUN
    assert service.cancelled == []
    assert catalog.step_session_app(service, "wf:wf_000005:0") == APP


def test_a_run_whose_owner_cannot_be_read_is_refused(rows) -> None:
    service = _Service()
    service.handles["wf_000003"] = SimpleNamespace(execution_context=SimpleNamespace(app=None))
    service.handles["wf_000004"] = SimpleNamespace(execution_context=None)
    service.handles["wf_000007"] = SimpleNamespace(execution_context=_execution(APP), author=None)

    def _broken(run_id: str) -> Any:
        raise RuntimeError("registry unreadable")

    broken = _Service()
    broken.registry = SimpleNamespace(get=_broken)
    assert _run(_sdk(service).cancel("wf_000003")).refused == wf_sdk.OWNERSHIP_UNKNOWN
    assert _run(_sdk(service).cancel("wf_000004")).refused == wf_sdk.NOT_OWN_RUN
    assert _run(_sdk(service).cancel("wf_000007")).refused == wf_sdk.OWNERSHIP_UNKNOWN
    assert _run(_sdk(broken).status("wf_000003")).refused == wf_sdk.OWNERSHIP_UNKNOWN
    assert service.cancelled == [] and broken.cancelled == []
    assert len(_denials(rows)) == 4


def test_an_unknown_or_malformed_run_id_is_refused(rows) -> None:
    service = _Service()
    assert _run(_sdk(service).status("wf_009999")).refused == wf_sdk.RUN_NOT_FOUND
    assert _run(_sdk(service).status("../x")).refused == wf_sdk.INVALID_ARGUMENTS
    assert _run(_sdk(service).cancel(5)).refused == wf_sdk.INVALID_ARGUMENTS  # type: ignore[arg-type]
    assert _run(_sdk(None).status("wf_000001")).refused == wf_sdk.SERVICE_UNAVAILABLE
    assert len(_denials(rows)) == 4


# ── the steps of the app's run ─────────────────────────────────────────────


def test_a_step_of_an_apps_run_is_named_by_its_run() -> None:
    service = _Service()
    service.own("wf_000010", APP)
    service.own("wf_000011", "")
    assert catalog.step_session_app(service, "wf:wf_000010:0") == APP
    assert catalog.step_session_app(service, "wf-pool:wf_000010:1") == APP
    assert catalog.step_session_app(service, "wf-worker:wf_000010:ab") == APP
    assert catalog.step_session_app(service, "wf-unpooled:wf_000011:0") == ""
    assert catalog.step_session_app(service, "dashboard:chat-1") == ""
    assert catalog.step_session_app(service, "wf:") is None


def test_a_steps_own_internal_call_is_the_runs_app() -> None:
    """The auth middleware's caller app: a step key is its live run's app, past any tool."""
    from kiro_crew.dashboard.token_auth_callers import caller_record_is_missing, derive_caller_app

    service = _Service()
    service.own("wf_000030", APP)
    service.own("wf_000031", "")
    runs = service.registry
    for key in (
        "wf:wf_000030:0",
        "wf-pool:wf_000030:1",
        "wf-unpooled:wf_000030:0",
        "wf-worker:wf_000030:ab",
    ):
        assert derive_caller_app(None, key, workflow_runs=runs) == APP
        assert not caller_record_is_missing(key, workflow_runs=runs)
    # A step of a person's run is nobody's app, and is not refused.
    assert derive_caller_app(None, "wf:wf_000031:0", workflow_runs=runs) == ""
    assert not caller_record_is_missing("wf:wf_000031:0", workflow_runs=runs)
    # A surface with no workflow service has no registry to ask: nothing changes there.
    assert derive_caller_app(None, "wf:wf_000030:0") == ""
    assert not caller_record_is_missing("wf:wf_000030:0")
    assert not caller_record_is_missing("dashboard:chat-1", workflow_runs=runs)


def test_a_step_whose_run_or_owner_is_unknown_is_refused_at_the_gate() -> None:
    """A running run is never evicted, so a step the registry cannot place is refused."""
    from kiro_crew.dashboard.token_auth_callers import caller_record_is_missing, derive_caller_app

    service = _Service()
    service.handles["wf_000032"] = SimpleNamespace(execution_context=SimpleNamespace(app=None))
    runs = service.registry
    # No such run, an owner that cannot be read, and a key that names no run.
    for key in ("wf:wf_000099:0", "wf:wf_000032:0", "wf:", "wf-pool:wf_000099"):
        assert derive_caller_app(None, key, workflow_runs=runs) == ""
        assert caller_record_is_missing(key, workflow_runs=runs)

    def _down(run_id: str) -> Any:
        raise RuntimeError("registry down")

    assert caller_record_is_missing("wf:wf_000030:0", workflow_runs=SimpleNamespace(get=_down))


def test_a_step_keys_owner_is_the_gateways_record_never_the_key() -> None:
    """The run id in a step key only looks a run up; what the key spells grants nothing."""
    from kiro_crew.dashboard.token_auth_callers import caller_record_is_missing, derive_caller_app

    service = _Service()
    service.own("wf_000036", APP)
    service.own("wf_000037", OTHER)
    runs = service.registry
    # A key that names an app, or a run id the gateway never started, is attributed to
    # no app and refused as a caller whose record is missing.
    for forged in (f"wf:{APP}:0", f"wf-pool:app:{APP}:0", "wf-worker:wf_000038:ab"):
        assert derive_caller_app(None, forged, workflow_runs=runs) == ""
        assert caller_record_is_missing(forged, workflow_runs=runs)
    # Another app's run is that app's, as the gateway recorded it: never this app's.
    assert derive_caller_app(None, "wf-pool:wf_000037:0", workflow_runs=runs) == OTHER
    assert derive_caller_app(None, "wf-pool:wf_000036:0", workflow_runs=runs) == APP


def test_the_middleware_asks_the_gateways_run_registry() -> None:
    from kiro_crew.dashboard import token_auth_callers as callers

    service = _Service()
    service.own("wf_000034", APP)
    state = SimpleNamespace(_slots={}, crons=None, subagents=None, workflow_service=service)

    def _request(key: str) -> Any:
        return SimpleNamespace(app={"state": state}, headers={"X-Session-Key": key})

    assert callers._derive_internal_caller_app(_request("wf-pool:wf_000034:0")) == APP
    assert not callers._internal_caller_record_missing(_request("wf-pool:wf_000034:0"))
    assert callers._internal_caller_record_missing(_request("wf-pool:wf_000035:0"))


def test_a_step_of_a_run_that_left_the_registry_reads_its_record(monkeypatch) -> None:
    import kiro_crew.workflow_memory as workflow_memory

    records = {
        "wf_000020": {"execution_context": {"app": APP}},
        "wf_000021": {"execution_context": {"app": ""}},
    }

    def _binding(run_id: str) -> Any:
        if run_id == "wf_000022":
            raise OSError("unreadable")
        return records.get(run_id)

    monkeypatch.setattr(workflow_memory, "read_binding", _binding)
    service = _Service()
    assert catalog.step_session_app(service, "wf:wf_000020:0") == APP
    assert catalog.step_session_app(service, "wf:wf_000021:0") == ""
    assert catalog.step_session_app(service, "wf:wf_000023:0") == ""
    assert catalog.step_session_app(service, "wf:wf_000022:0") is None


def test_withholding_answers_every_crew_server_whole() -> None:
    assert catalog.withhold_crew_servers() == {
        "include": {server: [] for server in KIROCREW_BIN_MCP_SERVERS}
    }


def _policy_state(service: Any, agent: str) -> Any:
    from unittest.mock import MagicMock

    state = MagicMock()
    state.get_slot = MagicMock(return_value=None)
    state.sessions = MagicMock()
    state.sessions.get_agent = MagicMock(return_value=agent)
    state.workflow_service = service
    return state


_WITHHELD = {"include": {server: [] for server in KIROCREW_BIN_MCP_SERVERS}}


def _policy_reply(
    monkeypatch, agents_dir: Path, service: Any, key: str, agent: str = "stepper"
) -> tuple[int, Any]:
    from unittest.mock import MagicMock

    from kiro_crew.dashboard.handlers import sessions as sessions_mod

    monkeypatch.setattr(sessions_mod, "kiro_agents_dir", lambda: agents_dir)
    monkeypatch.setattr(sessions_mod, "_sel", lambda: MagicMock())
    request = MagicMock()
    request.headers = {"X-Session-Key": key}
    request.query = {}
    request.app = {"state": _policy_state(service, agent)}
    response = _run(sessions_mod.api_session_tool_policy(request))
    return response.status, json.loads(response.body.decode("utf-8"))


def _policy(monkeypatch, agents_dir: Path, service: Any, key: str, agent: str = "stepper") -> Any:
    return _policy_reply(monkeypatch, agents_dir, service, key, agent)[1]


def test_a_step_of_an_apps_run_holds_none_of_the_crew_servers(monkeypatch, tmp_path) -> None:
    (tmp_path / "stepper.json").write_text(
        json.dumps({"name": "stepper", "managedToolPolicy": {"exclude": ["shell"]}}),
        encoding="utf-8",
    )
    service = _Service()
    service.own("wf_000030", APP)
    service.own("wf_000031", "")
    assert _policy(monkeypatch, tmp_path, service, "wf:wf_000030:0") == _WITHHELD
    # A person's run keeps the spec's own policy.
    assert _policy(monkeypatch, tmp_path, service, "wf:wf_000031:0") == {"exclude": ["shell"]}


def test_a_step_that_names_no_agent_is_withheld_before_its_agent_is_resolved(
    monkeypatch, tmp_path
) -> None:
    """A step naming no agent records none, which would otherwise answer 404 and list all."""
    service = _Service()
    service.own("wf_000033", APP)
    service.own("wf_000034", "")
    assert _policy_reply(monkeypatch, tmp_path, service, "wf-pool:wf_000033:0", agent="") == (
        200,
        _WITHHELD,
    )
    status, _body = _policy_reply(monkeypatch, tmp_path, service, "wf-pool:wf_000034:0", agent="")
    assert status == 404


def test_a_step_whose_run_owner_cannot_be_read_is_withheld_too(monkeypatch, tmp_path) -> None:
    service = _Service()
    service.handles["wf_000032"] = SimpleNamespace(execution_context=SimpleNamespace(app=None))
    assert _policy(monkeypatch, tmp_path, service, "wf:wf_000032:0") == _WITHHELD


def test_a_step_is_judged_and_opened_under_the_runs_app(monkeypatch) -> None:
    import kiro_crew.workflows.agent_exec as agent_exec

    seen: list[dict[str, Any]] = []
    opened: list[dict[str, Any]] = []

    async def _stream(provider: Any, message: str, **kwargs: Any) -> str:
        seen.append(kwargs)
        return "done"

    async def _vet(**kwargs: Any) -> Any:
        return kwargs.get("cwd")

    class _Sessions:
        async def get_or_create(self, key: str, **kwargs: Any) -> Any:
            opened.append(kwargs)
            return SimpleNamespace(key=key), False, False

        def release(self, key: str, *, cleanup: bool = False) -> None:
            return None

    async def _no_config() -> Any:
        return None

    monkeypatch.setattr(agent_exec, "stream_and_collect", _stream)
    monkeypatch.setattr(agent_exec, "vet_step_spawn", _vet)
    monkeypatch.setattr(agent_exec, "persist_step_usage_row", lambda **kw: _no_config())
    monkeypatch.setattr("kiro_crew.workflows.shared_nodes._load_config", _no_config)
    monkeypatch.setattr(
        "kiro_crew.messaging.identity.publish_turn_identity", lambda *a, **k: _no_config()
    )
    for app in (APP, ""):
        fn = agent_exec.build_agent_fn(_Sessions(), run_id="wf_000040", app=app)
        assert _run(fn("work", {})) == "done"
    assert seen[0].get("app") == APP and "app" not in seen[1]
    assert opened[0].get("owning_app") == APP and "owning_app" not in opened[1]


def test_an_apps_step_never_lands_on_a_chats_process(monkeypatch) -> None:
    from kiro_crew.workflows import shared_nodes

    asked: list[str] = []

    def _host(*args: Any, **kwargs: Any) -> Any:
        asked.append("shared_host")
        return None

    async def _no_config() -> Any:
        return None

    class _Sessions:
        async def get_or_create(self, key: str, **kwargs: Any) -> Any:
            return SimpleNamespace(key=key, kwargs=kwargs), True, False

    monkeypatch.setattr(shared_nodes, "shared_host", _host)
    monkeypatch.setattr(shared_nodes, "_load_config", _no_config)
    provider, _new, _resumed = _run(
        shared_nodes.acquire_step_session(
            _Sessions(),
            "wf:wf_000050:0",
            parent_session_key="",
            agent=None,
            model=None,
            cwd=None,
            owning_app=APP,
        )
    )
    assert asked == [] and provider.kwargs["owning_app"] == APP


def test_the_pin_tool_holds_the_grant_and_the_seam_at_level_thirty_five(
    monkeypatch, tmp_path
) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    declared = repository_manifest(
        permissions={**repository_manifest()["permissions"], "workflows": [WORKFLOW]}
    )
    tree = write_tree(tmp_path / "declared", declared)
    assert tool._seam_level_uses(tree)["app.json permissions.workflows"] == 35
    empty = repository_manifest(
        permissions={**repository_manifest()["permissions"], "workflows": []}
    )
    assert "app.json permissions.workflows" not in tool._seam_level_uses(
        write_tree(tmp_path / "empty", empty)
    )
    source = "async def f(ctx):\n    return await ctx.workflows.run('research')\n"
    tree = write_tree(tmp_path / "seam", repository_manifest(), {"backend/hooks.py": source})
    assert tool._seam_level_uses(tree)["ctx.workflows"] == 35
