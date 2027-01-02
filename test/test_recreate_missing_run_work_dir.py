"""A session start re-creates a Crew-derived one-run cwd that was reclaimed.

A provider marks its one-run directory once, in ``start()``, and its shutdown
reclaim removes it. A runtime started or resumed again for that session after
the reclaim would hand the peer a deleted cwd, and Node's ``spawn`` reports a
missing cwd as ``spawn <command> ENOENT``: every managed MCP server would fail,
each naming a binary that exists. These tests pin the guard in front of
``session/new`` / ``session/load`` and the hint on the readiness failure.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew.acp import runtime_session_setup, session_handle_mcp
from kiro_crew.acp.session_handle_mcp import _missing_cwd_hint
from kiro_crew.session_work_dir import RUN_DIR_MARKER

RUN_DIR_NAME = "cron_ae54b0d8_4e105517"


@pytest.fixture
def workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(root))
    return root.resolve()


def test_missing_derived_run_dir_is_recreated_with_its_marker(workspace: Path) -> None:
    run_dir = workspace / RUN_DIR_NAME
    assert not run_dir.exists()

    runtime_session_setup._ensure_unbound_session_workspace(run_dir)

    assert run_dir.is_dir()
    # The same provenance the start path writes, so reclaim and sweep still apply.
    assert (run_dir / RUN_DIR_MARKER).is_file()


def test_missing_caller_cwd_is_never_created(workspace: Path) -> None:
    project = workspace / "my-project"

    runtime_session_setup._ensure_unbound_session_workspace(project)

    assert not project.exists()


def test_run_dir_shape_outside_the_workspace_root_is_never_created(
    workspace: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "other" / RUN_DIR_NAME
    elsewhere.parent.mkdir()

    runtime_session_setup._ensure_unbound_session_workspace(elsewhere)

    assert not elsewhere.exists()


def test_existing_cwd_is_left_as_it_is(workspace: Path) -> None:
    existing = workspace / "my-project"
    existing.mkdir()

    runtime_session_setup._ensure_unbound_session_workspace(existing)

    assert existing.is_dir()
    assert not (existing / RUN_DIR_MARKER).exists()


def test_empty_path_is_a_no_op() -> None:
    runtime_session_setup._ensure_unbound_session_workspace("")
    runtime_session_setup._ensure_unbound_session_workspace(None)


def test_unbound_session_work_dir_recreates_before_returning(workspace: Path) -> None:
    run_dir = workspace / RUN_DIR_NAME
    runtime = SimpleNamespace(_bound_workspace_fd=None, _work_dir=str(run_dir))

    resolved = asyncio.run(runtime_session_setup._session_work_dir(runtime))

    assert resolved == str(run_dir)
    assert run_dir.is_dir()


def test_unbound_session_work_dir_prefers_the_explicit_cwd(workspace: Path) -> None:
    explicit = workspace / "my-project"
    explicit.mkdir()
    runtime = SimpleNamespace(_bound_workspace_fd=None, _work_dir=str(workspace / RUN_DIR_NAME))

    resolved = asyncio.run(runtime_session_setup._session_work_dir(runtime, explicit))

    assert resolved == explicit
    assert not (workspace / RUN_DIR_NAME).exists()


SPAWN_FAILURE = "kirocrew-cron: failed (spawn /opt/bin/python3.12 ENOENT)"


def test_hint_names_a_missing_session_cwd(tmp_path: Path) -> None:
    gone = tmp_path / RUN_DIR_NAME
    handle = SimpleNamespace(_bound_cwd=str(gone))

    hint = _missing_cwd_hint(handle, SPAWN_FAILURE)

    assert str(gone) in hint
    assert "does not exist" in hint


def test_hint_is_empty_when_the_cwd_exists(tmp_path: Path) -> None:
    handle = SimpleNamespace(_bound_cwd=str(tmp_path))

    assert _missing_cwd_hint(handle, SPAWN_FAILURE) == ""


def test_hint_is_empty_for_a_failure_that_is_not_enoent(tmp_path: Path) -> None:
    handle = SimpleNamespace(_bound_cwd=str(tmp_path / "gone"))

    assert _missing_cwd_hint(handle, "kirocrew-cron: failed (timeout)") == ""


def test_hint_is_empty_without_a_bound_cwd() -> None:
    assert _missing_cwd_hint(SimpleNamespace(), SPAWN_FAILURE) == ""


@pytest.mark.asyncio
async def test_a_failed_start_names_the_missing_cwd(tmp_path: Path) -> None:
    from kiro_crew.acp.mcp_session_report import McpSessionReport
    from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
    from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage

    gone = tmp_path / RUN_DIR_NAME
    handle = bare_session_handle(runtime=None)
    handle._session_id = "sess-missing-cwd"
    handle._bound_cwd = str(gone)
    handle._mcp_report = McpSessionReport()
    handle._mcp_report.begin_session([])
    handle._queue = asyncio.Queue()
    handle._apply_init_notification = lambda *_a, **_k: None  # type: ignore[method-assign]
    entry = {
        "name": "kirocrew-cron",
        "status": "failed",
        "errorMessage": "spawn /opt/bin/python3.12 ENOENT",
        "_meta": {"kiro": {"resource": {"source": {"origin": "client"}}}},
    }
    handle._queue.put_nowait(
        JsonRpcMessage(
            method=METHOD_KAS_MCP_STATUS,
            params={"sessionId": "sess-missing-cwd", "servers": [entry]},
        )
    )

    with pytest.raises(AcpRuntimeError, match="KAS managed MCP initialization failed") as err:
        await handle.wait_mcp_ready(("kirocrew-cron",), 5.0)

    assert f"the session cwd {gone} does not exist" in str(err.value)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_joining_sessions_derived_folder_is_made(workspace: Path) -> None:
    """A cron joining a process founded in another folder gets its own folder made."""
    own = workspace / "cron_ae54b0d8"
    runtime = SimpleNamespace(_bound_workspace_fd=None, _work_dir=str(workspace / "founder"))

    resolved = asyncio.run(runtime_session_setup._session_work_dir(runtime, str(own)))

    assert resolved == str(own)
    assert own.is_dir()


def test_with_the_fabric_off_a_joining_sessions_folder_is_not_made(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off, as on main: the missing folder is not made and the path comes back unchanged."""
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    own = workspace / "cron_ae54b0d8"
    runtime = SimpleNamespace(_bound_workspace_fd=None, _work_dir=str(workspace / "founder"))

    resolved = asyncio.run(runtime_session_setup._session_work_dir(runtime, str(own)))

    assert resolved == str(own)
    assert not own.exists()


def test_a_joining_sessions_own_missing_project_is_not_made(workspace: Path, tmp_path) -> None:
    project = tmp_path / "gone" / "project"
    runtime = SimpleNamespace(_bound_workspace_fd=None, _work_dir=str(workspace / "founder"))

    asyncio.run(runtime_session_setup._session_work_dir(runtime, str(project)))

    assert not project.exists()


def test_a_spawn_ebadf_failure_gets_a_way_forward_and_others_do_not() -> None:
    from kiro_crew.acp.session_handle_mcp import _spawn_ebadf_hint

    assert _spawn_ebadf_hint("kirocrew-core: failed (spawn EBADF)", [])
    assert _spawn_ebadf_hint(SPAWN_FAILURE, []) == ""
    assert _spawn_ebadf_hint("kirocrew-core: failed (read EBADF)", []) == ""


CLOSED = "kirocrew-tools: failed (MCP error -32000: Connection closed)"


def test_a_refused_policy_file_is_named_when_crews_own_servers_do_not_start(monkeypatch) -> None:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.platform import governance

    monkeypatch.setattr(governance, "last_composed_ceiling", lambda: None)
    assert session_handle_mcp._policy_refusal_hint(CLOSED) == ""  # no policy file
    policy = config_dir() / "security_policy.json"
    policy.write_text("{ broken", encoding="utf-8")

    hint = session_handle_mcp._policy_refusal_hint(CLOSED)

    assert hint.startswith(". Kiro Crew's own tool servers do not start: ")
    assert "security_policy.json" in hint
    # Another server's failure is not the policy's doing.
    assert session_handle_mcp._policy_refusal_hint("github: failed (Connection closed)") == ""
