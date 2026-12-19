"""The unresolved-ref guard judges the refs of the array a selection narrowed.

A server the session's ``mcp_servers`` selection withheld is not missing, so the
session-start guard (``mcp_ref_guard.warn_unresolved_server_refs``, at both call
sites) never reports it; a server that is declared, not withheld and not sent still
is. The selection is read in the off-loop hop that composes the array, under the
same key, and handed to the guard, which reads nothing itself. With the Runtime
Fabric off a record carries no selection, so the guard judges the disk spec as on
main.
"""

from __future__ import annotations

import inspect
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import worker_mcp_selection
from kiro_crew.acp import mcp_array_fabric, runtime_session_setup, session_mcp
from kiro_crew.acp.client import AcpClient
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, bind_session_execution

_CORE = {"command": "/opt/kirocrew", "args": ["mcp-core"]}
_CRON = {"command": "/opt/kirocrew", "args": ["mcp-cron"]}
_GUIDE = {"command": "/opt/kirocrew", "args": ["mcp-guide"]}
_TOOLS = ["@kirocrew-core", "@kirocrew-cron", "@kirocrew-guide", "@ghost"]
_NARROWED = "dashboard:narrowed-worker"
_PLAIN = "dashboard:plain-chat"


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    """A kirocrew spec declaring core, cron and guide, and naming a ``@ghost`` too."""
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", d)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    entries = {"kirocrew-core": _CORE, "kirocrew-cron": _CRON, "kirocrew-guide": _GUIDE}
    monkeypatch.setattr(
        session_mcp, "managed_mcp_spec_entry", lambda name: dict(entries.get(name) or {}) or None
    )
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    servers = {name: dict(entry) for name, entry in entries.items()}
    (d / "kirocrew.json").write_text(
        json.dumps({"name": "kirocrew", "mcpServers": servers, "tools": _TOOLS}), encoding="utf-8"
    )
    return d


def _bind(key: str, selection: Any) -> None:
    record = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "kirocrew", mcp_selection=selection
    )
    bind_session_execution(key, record)


def _client(tmp_path, backend: str, key: str) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=backend, session_key=key)
    client._write_settings_seed()
    client._mcp_ref_spec = client._read_mcp_ref_spec()
    return client


def _compose(client: AcpClient) -> list[dict[str, Any]]:
    """The array the client's session/new site builds, then the guard over it."""
    wire = list(client._harness_session_mcp_servers())
    client._begin_session_report(wire)
    client._guard_unresolved_mcp_refs(wire)
    return wire


def _guard(client: AcpClient, wire: list[dict[str, Any]]) -> tuple[str, ...]:
    client._begin_session_report(wire)
    client._guard_unresolved_mcp_refs(wire)
    return client.mcp_session_report().unresolved_refs


@pytest.fixture
def fabric(runtime_fabric_on):
    return None


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE])
def test_a_withheld_server_is_not_reported_and_a_lost_one_is(
    fabric, tmp_path, agents_dir, backend
) -> None:
    _bind(_NARROWED, ())
    client = _client(tmp_path, backend, _NARROWED)
    names = {e["name"] for e in _compose(client)}
    assert "kirocrew-cron" not in names and "kirocrew-guide" not in names
    report = client.mcp_session_report()
    # Withheld by the selection: not missing. Declared nowhere: still reported.
    assert report.unresolved_refs == ("@ghost",)
    assert "kirocrew-cron" not in report.problem_summary(include_reasons=False)
    # The dashboard's session-start notice reads the same bucket.
    from kiro_crew.dashboard.chat_turn import mcp_session

    assert mcp_session._unresolved_control_plane(client) == []


def test_a_named_list_child_on_claude_is_not_told_not_configured(
    fabric, tmp_path, agents_dir
) -> None:
    """The bucket a sub-agent's first prompt prints (``problem_summary``) names no
    withheld server as "not configured"."""
    key = "dashboard:named-child"
    _bind(key, ("kirocrew-guide",))
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, key)
    _compose(client)
    summary = client.mcp_session_report().problem_summary(include_reasons=False)
    # Only the truly unresolved ref is named; the withheld cron is not "not configured".
    assert "kirocrew-cron" not in summary and "@ghost" in summary


def test_a_truly_lost_kept_server_is_still_reported(fabric, tmp_path, agents_dir) -> None:
    _bind(_NARROWED, ("kirocrew-guide",))
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, _NARROWED)
    wire = [e for e in client._harness_session_mcp_servers() if e["name"] != "kirocrew-guide"]
    assert _guard(client, wire) == ("@ghost", "@kirocrew-guide")


def test_the_scope_is_written_on_every_compose_both_orders(fabric, tmp_path, agents_dir) -> None:
    """One client composed for a narrowed session and then a plain one (and back) judges
    each with its own scope: the plain session's missing cron is reported."""
    _bind(_NARROWED, ())
    _bind(_PLAIN, None)
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, _NARROWED)
    _compose(client)
    client._session_key = _PLAIN
    wire = client._resolve_session_mcp_servers()
    assert client._mcp_ref_scope == (None, False)
    no_cron = [e for e in wire if e["name"] != "kirocrew-cron"]
    assert "@kirocrew-cron" in _guard(client, no_cron)
    client._session_key = _NARROWED
    wire = client._resolve_session_mcp_servers()
    assert client._mcp_ref_scope == ((), False)
    assert _guard(client, wire) == ("@ghost",)


def test_with_no_hop_the_guard_judges_the_disk_spec(fabric, tmp_path, agents_dir) -> None:
    """A client that never composed (a caller-supplied array, a test double) has no
    scope, so the guard reports every unsent ref: it fails toward reporting."""
    _bind(_NARROWED, ())
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, _NARROWED)
    refs = _guard(client, [{"name": "kirocrew-core"}])
    assert refs == ("@ghost", "@kirocrew-cron", "@kirocrew-guide")


def test_the_guard_reads_no_record_and_survives_a_raising_narrowing(
    fabric, tmp_path, agents_dir, monkeypatch
) -> None:
    _bind(_NARROWED, ())
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, _NARROWED)
    wire = list(client._harness_session_mcp_servers())
    reads: list[Any] = []
    from kiro_crew import execution_context, worker_mcp_selection

    monkeypatch.setattr(mcp_array_fabric, "guard_scope", lambda *a: reads.append(a))
    monkeypatch.setattr(worker_mcp_selection, "session_scope", lambda *a: reads.append(a))
    monkeypatch.setattr(
        execution_context, "read_session_execution", lambda *a, **k: reads.append(a)
    )
    assert _guard(client, wire) == ("@ghost",)
    assert reads == []

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("narrowing exploded")

    monkeypatch.setattr(mcp_array_fabric, "narrowed_spec", _boom)
    assert _guard(client, wire) == ()  # the guard is silent; the session goes on


def test_the_scope_changes_nothing_but_the_guard(fabric, tmp_path, agents_dir, monkeypatch) -> None:
    """The array is byte-equal whatever scope the hop stores for the guard."""
    _bind(_NARROWED, ())
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, _NARROWED)
    first = json.dumps(client._resolve_session_mcp_servers(), sort_keys=True)
    monkeypatch.setattr(mcp_array_fabric, "guard_scope", lambda _k: (("other",), True))
    second = json.dumps(client._resolve_session_mcp_servers(), sort_keys=True)
    assert first == second and client._mcp_ref_scope == (("other",), True)


def test_off_the_guard_judges_the_disk_spec_as_on_main(tmp_path, agents_dir, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _bind(_NARROWED, ())
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, _NARROWED)
    _compose(client)
    assert client._mcp_ref_scope == (None, False)
    assert client.mcp_session_report().unresolved_refs == ("@ghost",)


# ── the shared runtime ────────────────────────────────────────────────


def _runtime_guard(rt: Any, scope: Any) -> tuple[str, ...]:
    handle = MagicMock()
    report = handle.mcp_session_report.return_value
    report.crew_left_out = ()
    spec = {"name": "kirocrew", "tools": _TOOLS, "mcpServers": {"kirocrew-core": _CORE}}
    spec["mcpServers"].update({"kirocrew-cron": _CRON, "kirocrew-guide": _GUIDE})
    wire = [{"name": "kirocrew-core"}]
    rt._guard_unresolved_mcp_refs(handle, spec, "kirocrew", wire, (), scope)
    calls = report.record_unresolved_refs.call_args_list
    return tuple(calls[0].args[0]) if calls else ()


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
def test_two_sessions_on_one_shared_runtime_each_judged_by_their_own_scope(fabric, backend) -> None:
    from kiro_crew.acp.runtime import AcpRuntime

    rt = AcpRuntime(work_dir="/tmp", acp_backend=backend, expect_mcp_reports=False)
    narrowed, plain = ((), False), (None, False)
    for scope in (narrowed, plain, narrowed, plain):
        refs = _runtime_guard(rt, scope)
        expected = ["@ghost"] if scope is narrowed else ["@ghost", "@kirocrew-cron"]
        expected += [] if scope is narrowed else ["@kirocrew-guide"]
        assert list(refs) == expected
    # No hop: the default is no scope, so every unsent ref is reported.
    handle = MagicMock()
    handle.mcp_session_report.return_value.crew_left_out = ()
    rt._guard_unresolved_mcp_refs(handle, {"tools": ["@x"]}, "kirocrew", [])
    assert handle.mcp_session_report.return_value.record_unresolved_refs.call_count == 1


def test_the_runtime_scope_rides_the_call_from_the_hop(monkeypatch, runtime_fabric_on) -> None:
    """Read in the to_thread hop beside the projection, carried on ``_MirroredSessionMcp``
    to create and load, never stored on the runtime or the handle."""
    from kiro_crew.acp import runtime_session_create, runtime_session_load

    mirrored_src = inspect.getsource(runtime_session_setup._mirrored_session_mcp)
    hop = mirrored_src.split("def _project_all()", 1)[1].split("await asyncio.to_thread", 1)[0]
    assert "guard_scope(session_key)" in hop
    assert runtime_session_setup._MirroredSessionMcp._field_defaults["ref_scope"] == (None, False)
    create_src = inspect.getsource(runtime_session_create)
    load_src = inspect.getsource(runtime_session_load)
    assert create_src.count('scope=getattr(mirrored, "ref_scope", (None, False))') == 2
    assert 'getattr(mirrored, "ref_scope", (None, False))' in load_src
    for src in (create_src, load_src, mirrored_src):
        assert "self._mcp_ref_scope" not in src and "handle._mcp_ref_scope" not in src

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("narrowing exploded")

    from kiro_crew.acp.runtime import AcpRuntime

    monkeypatch.setattr(worker_mcp_selection, "narrowed_spec", _boom)
    rt = AcpRuntime(work_dir="/tmp", acp_backend=ACP_BACKEND_CLAUDE, expect_mcp_reports=False)
    assert _runtime_guard(rt, ((), False)) == ()  # silent, never raised


# ── the scope read itself: off it does not run, and it never raises out ──────


def _guard_scope_reads(monkeypatch) -> list[str]:
    """Calls of ``session_scope`` and ``read_session_execution`` made BY ``guard_scope``,
    the reader both sites call; the projection's own narrowing is not counted."""
    import sys

    from kiro_crew import execution_context, worker_mcp_selection

    reads: list[str] = []
    for module, name in (
        (worker_mcp_selection, "session_scope"),
        (execution_context, "read_session_execution"),
    ):
        real = getattr(module, name)

        def counted(*a: Any, _real: Any = real, _name: str = name, **k: Any) -> Any:
            if sys._getframe(1).f_code.co_name == "guard_scope":
                reads.append(_name)
            return _real(*a, **k)

        monkeypatch.setattr(module, name, counted)
    return reads


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
def test_off_the_scope_read_does_not_run(tmp_path, agents_dir, monkeypatch, backend) -> None:
    from kiro_crew import worker_mcp_selection

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _bind(_NARROWED, ())  # a record an on run wrote with a selection
    reads = _guard_scope_reads(monkeypatch)
    client = _client(tmp_path, backend, _NARROWED)
    client._resolve_session_mcp_servers()
    assert client._mcp_ref_scope == (None, False)
    # The runtime hop calls the same reader (pinned in the rides-the-call test).
    assert worker_mcp_selection.guard_scope(_NARROWED) == (None, False)
    assert reads == []


def test_off_an_on_written_record_is_judged_on_the_disk_spec(
    tmp_path, agents_dir, monkeypatch
) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _bind(_NARROWED, ("kirocrew-guide",))
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, _NARROWED)
    _compose(client)
    assert client.mcp_session_report().unresolved_refs == ("@ghost",)
    assert _guard(client, [{"name": "kirocrew-core"}]) == (
        "@ghost",
        "@kirocrew-cron",
        "@kirocrew-guide",
    )


def test_a_raising_scope_read_leaves_the_array_and_judges_the_disk_spec(
    fabric, tmp_path, agents_dir, monkeypatch, caplog
) -> None:
    import logging
    import sys

    from kiro_crew import worker_mcp_selection

    _bind(_NARROWED, ())
    client = _client(tmp_path, ACP_BACKEND_CLAUDE, _NARROWED)
    before = json.dumps(client._resolve_session_mcp_servers(), sort_keys=True)
    real = worker_mcp_selection.session_scope

    def raising(*a: Any, **k: Any) -> Any:
        if sys._getframe(1).f_code.co_name == "guard_scope":
            raise RuntimeError("members lookup exploded")
        return real(*a, **k)

    monkeypatch.setattr(worker_mcp_selection, "session_scope", raising)
    with caplog.at_level(logging.WARNING, logger=worker_mcp_selection.__name__):
        wire = client._resolve_session_mcp_servers()
    assert json.dumps(wire, sort_keys=True) == before
    assert client._mcp_ref_scope == (None, False)
    lines = [r for r in caplog.records if "ref guard" in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelno == logging.WARNING
    # The disk spec, as before step 11: every withheld ref is reported, nothing raised.
    assert _guard(client, wire) == ("@ghost", "@kirocrew-cron", "@kirocrew-guide")


# ── with the fabric off no reader in worker_mcp_selection reads a record ─────────


def _record_reads_from_selection(monkeypatch) -> list[str]:
    """Calls of ``read_session_execution`` whose caller is worker_mcp_selection."""
    import sys

    from kiro_crew import execution_context

    reads: list[str] = []
    real = execution_context.read_session_execution

    def counted(*a: Any, **k: Any) -> Any:
        caller = sys._getframe(1)
        if caller.f_globals.get("__name__") == "kiro_crew.worker_mcp_selection":
            reads.append(caller.f_code.co_name)
        return real(*a, **k)

    monkeypatch.setattr(execution_context, "read_session_execution", counted)
    return reads


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
def test_off_no_compose_reads_the_record(tmp_path, agents_dir, monkeypatch, backend) -> None:
    """The client's mirrored compose, the runtime hop's projection (the same
    ``narrowed_for_session``) and a KAS session's ``mcp_scope`` (``session_scope``)."""
    from kiro_crew import worker_mcp_selection as sel

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _bind(_NARROWED, ())
    reads = _record_reads_from_selection(monkeypatch)
    client = _client(tmp_path, backend, _NARROWED)
    client._resolve_session_mcp_servers()
    spec = {"name": "kirocrew", "tools": _TOOLS, "mcpServers": {"kirocrew-core": _CORE}}
    assert sel.narrowed_for_session(spec, _NARROWED) is spec
    assert sel.session_scope(_NARROWED) == (None, False)
    assert reads == []


def test_off_every_reader_answers_as_before_for_an_on_written_record(monkeypatch) -> None:
    from kiro_crew import worker_mcp_selection as sel

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    record = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        "kirocrew",
        mcp_selection=("slack",),
        mcp_bare=True,
    )
    bind_session_execution(_NARROWED, record)
    reads = _record_reads_from_selection(monkeypatch)
    spec = {"name": "kirocrew", "tools": ["@slack"], "mcpServers": {"slack": {"command": "s"}}}
    assert sel.session_scope(_NARROWED) == (None, False)
    assert sel.starter_scope(_NARROWED) == (None, False)
    assert sel.guard_scope(_NARROWED) == (None, False)
    assert sel.narrowed_for_session(spec, _NARROWED) is spec
    assert sel.gate_refusal(_NARROWED, "slack") is None
    assert reads == []
