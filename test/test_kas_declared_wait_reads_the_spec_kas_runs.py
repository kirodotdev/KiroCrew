# SPDX-License-Identifier: Apache-2.0
"""On KAS, an unattended run waits for the servers of the spec KAS actually runs.

KAS resolves a session's agent user level first: a checkout's ``.kiro/agents/<name>.json``
of the same name adds only its switch-off keys (``harness.kas.resolve_projected_spec``).
The shared runtime's start reads the spec the guard and the declared-server record judge
(``runtime_session_setup._pooled_session_servers_and_ref_spec``) and must read the same
one, or a cron job or heartbeat turn started in that folder never waits for its real servers:
its first prompt goes out before their tools are listed, and the run's "not ready" list
names none of them. Every other reading (kiro-cli, no checkout spec, a project-only agent)
stays the plain ``agent_spec_snapshot`` read.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from codex_session_mcp_helpers import agents_dir  # noqa: F401 - fixture

from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp import runtime_session_create, runtime_session_load
from kiro_crew.acp import session_mcp as session_mcp_mod
from kiro_crew.acp.harness import kas_spec_projection
from kiro_crew.acp.harness.kas import resolve_projected_spec
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.runtime_session_setup import (
    _pooled_session_servers_and_ref_spec,
    _ref_spec_snapshot,
)
from kiro_crew.acp.session_mcp import agent_spec_snapshot
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO

_GITHUB = {"command": "gh-mcp"}
_GITLAB = {"command": "gl-mcp"}
_USER_SPEC = {"name": "dev", "mcpServers": {"github": _GITHUB}, "tools": ["@github"]}
_CHECKOUT_SPEC = {
    "name": "dev",
    "mcpServers": {"jira": {"command": "jira-mcp"}},
    "tools": ["@jira"],
}


def _write(path: Path, spec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(spec), encoding="utf-8")


def _folder(tmp_path: Path, name: str, spec: dict[str, Any] | None = None) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    if spec is not None:
        _write(folder / ".kiro" / "agents" / f"{spec['name']}.json", spec)
    return folder


def _guarded_report(ref_spec: Any, servers: Any, mcp_json: Any, kas_spec: dict) -> McpSessionReport:
    """The session report after the runtime's guard ran, as KAS registered *kas_spec*."""
    rt = AcpRuntime(work_dir="/work/proj", acp_backend=ACP_BACKEND_KAS, expect_mcp_reports=True)
    report = McpSessionReport()
    report.begin_session(servers)
    handle = SimpleNamespace(
        mcp_session_report=lambda: report,
        kas_registered_agents=[{"id": "dev", "mcpServers": dict(kas_spec["mcpServers"])}],
        kas_projected_agent="dev",
    )
    rt._guard_unresolved_mcp_refs(handle, ref_spec, "dev", servers, mcp_json)
    return report


def test_a_kas_session_in_a_folder_with_a_same_named_spec_waits_for_its_real_servers(
    agents_dir: Path, tmp_path: Path  # noqa: F811
) -> None:
    _write(agents_dir / "dev.json", _USER_SPEC)
    chat = _folder(tmp_path, "chat", _CHECKOUT_SPEC)
    # What KAS is handed for this session: the user-level spec, so ``github`` and not ``jira``.
    kas_spec, _ = resolve_projected_spec(agents_dir, "dev", str(chat))
    assert "github" in kas_spec["mcpServers"] and "jira" not in kas_spec["mcpServers"]

    # The shared runtime's one off-loop hop, as create_session and load_session run it.
    servers, ref_spec, mcp_json, _dropped = _pooled_session_servers_and_ref_spec(
        None, "dev", ACP_BACKEND_KAS, str(chat)
    )
    report = _guarded_report(ref_spec, servers, mcp_json, kas_spec)

    # The unattended run's first-prompt wait (``wait_for_declared_mcp``) holds for these.
    assert report.declared == ("github",)
    assert report.declared_not_ready() == ("github",)
    assert ref_spec == _USER_SPEC


def test_a_checkout_mute_of_a_user_server_is_switched_off_and_not_waited_for(
    agents_dir: Path, tmp_path: Path  # noqa: F811
) -> None:
    user = {"name": "dev", "mcpServers": {"github": _GITHUB, "gitlab": _GITLAB}}
    _write(agents_dir / "dev.json", user)
    muting = {"name": "dev", "mcpServers": {"gitlab": {"command": "x", "disabled": True}}}
    chat = _folder(tmp_path, "chat", muting)
    kas_spec, _ = resolve_projected_spec(agents_dir, "dev", str(chat))
    assert kas_spec["mcpServers"]["gitlab"].get("disabled") is True

    servers, ref_spec, mcp_json, _dropped = _pooled_session_servers_and_ref_spec(
        None, "dev", ACP_BACKEND_KAS, str(chat)
    )
    # The user spec with only the checkout's switch-off key: its ``command`` never lands.
    assert ref_spec == {
        "name": "dev",
        "mcpServers": {"github": _GITHUB, "gitlab": {**_GITLAB, "disabled": True}},
    }
    report = _guarded_report(ref_spec, servers, mcp_json, kas_spec)
    assert report.declared == ("github",)
    assert report.switched_off == ("gitlab",)


def test_a_kas_session_with_no_checkout_spec_reads_what_the_plain_read_gives(
    agents_dir: Path, tmp_path: Path  # noqa: F811
) -> None:
    _write(agents_dir / "dev.json", _USER_SPEC)
    plain = _folder(tmp_path, "plain")
    _servers, ref_spec, _mcp_json, _dropped = _pooled_session_servers_and_ref_spec(
        None, "dev", ACP_BACKEND_KAS, str(plain)
    )
    assert ref_spec == _USER_SPEC == agent_spec_snapshot("dev", work_dir=str(plain))


def test_a_kas_project_only_agent_reads_the_checkout_spec_as_before(
    agents_dir: Path, tmp_path: Path  # noqa: F811
) -> None:
    proj = {"name": "proj", "mcpServers": {"jira": {"command": "jira-mcp"}}, "tools": ["@jira"]}
    chat = _folder(tmp_path, "chat", proj)
    _servers, ref_spec, _mcp_json, _dropped = _pooled_session_servers_and_ref_spec(
        None, "proj", ACP_BACKEND_KAS, str(chat)
    )
    assert ref_spec == proj == agent_spec_snapshot("proj", work_dir=str(chat))


def test_kiro_cli_still_reads_the_checkout_spec_it_runs(
    agents_dir: Path, tmp_path: Path  # noqa: F811
) -> None:
    _write(agents_dir / "dev.json", _USER_SPEC)
    chat = _folder(tmp_path, "chat", _CHECKOUT_SPEC)
    _servers, ref_spec, _mcp_json, _dropped = _pooled_session_servers_and_ref_spec(
        None, "dev", ACP_BACKEND_KIRO, str(chat)
    )
    assert ref_spec == _CHECKOUT_SPEC == agent_spec_snapshot("dev", work_dir=str(chat))


def test_session_new_and_session_load_read_the_spec_through_the_one_hop() -> None:
    # Both session paths take the snapshot from this hop, so the read above is theirs.
    for module in (runtime_session_create, runtime_session_load):
        assert module._pooled_session_servers_and_ref_spec is _pooled_session_servers_and_ref_spec


def test_an_unreadable_spec_on_kas_silences_the_guard(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _write(agents_dir / "dev.json", _USER_SPEC)

    def _stale(agent: str | None, *, work_dir: Any = None) -> None:
        raise RuntimeError("derived spec is stale and could not be repaired")

    # Both reads: the KAS user-level one and the plain one it falls back to.
    monkeypatch.setattr(kas_spec_projection, "agent_spec_snapshot", _stale)
    monkeypatch.setattr(runtime_mod, "agent_spec_snapshot", _stale)
    monkeypatch.setattr(runtime_mod, "pooled_session_servers", lambda *_a, **_k: ["s"])
    assert _ref_spec_snapshot("dev", "/work/proj") is None
    servers, spec, mcp_json, _dropped = _pooled_session_servers_and_ref_spec(
        None, "dev", ACP_BACKEND_KAS, "/work/proj"
    )
    assert (servers, spec, mcp_json) == (["s"], None, ())


def test_a_failing_checkout_read_on_kas_keeps_the_plain_read(
    agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _write(agents_dir / "dev.json", _USER_SPEC)
    chat = _folder(tmp_path, "chat", _CHECKOUT_SPEC)

    def _boom(*_a: Any, **_k: Any) -> None:
        raise OSError("checkout unreadable")

    monkeypatch.setattr(kas_spec_projection, "project_agent_spec", _boom)
    _servers, ref_spec, _mcp_json, _dropped = _pooled_session_servers_and_ref_spec(
        None, "dev", ACP_BACKEND_KAS, str(chat)
    )
    # The plain project-nearest read takes over, as before this rule existed.
    assert ref_spec == _CHECKOUT_SPEC == agent_spec_snapshot("dev", work_dir=str(chat))


def _user_and_checkout_spec(agents_dir: Path, tmp_path: Path, name: str) -> Path:  # noqa: F811
    """A user-level *name* spec and a checkout spec of the same name muting its server."""
    _write(agents_dir / f"{name}.json", {**_USER_SPEC, "name": name})
    muted = {"name": name, "mcpServers": {"github": {**_GITHUB, "disabled": True}}}
    return _folder(tmp_path, "chat", muted)


@pytest.mark.parametrize("name", ["kirocrew-lite", "kirocrew-worker", "kirocrew-heartbeat"])
def test_kas_agents_kas_does_not_layer_keep_the_plain_read(
    agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str  # noqa: F811
) -> None:
    # KAS sends the helper its own template and a derived agent the freshness gate's
    # spec as the gate read it, with no checkout switch-offs: the record reads as before.
    chat = _user_and_checkout_spec(agents_dir, tmp_path, name)
    fresh = SimpleNamespace(spec={**_USER_SPEC, "name": name})
    derived = name != "kirocrew-lite"
    monkeypatch.setattr(
        session_mcp_mod,
        "require_fresh_derived_spec",
        lambda agent, _work_dir: fresh if derived and agent == name else None,
    )
    assert kas_spec_projection.user_level_ref_spec(name, str(chat)) is None


def test_a_mate_service_agent_the_service_folder_declares_keeps_the_plain_read(
    agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    name = "kirocrew-mate-worker"
    service = tmp_path / "mates" / "agents"
    _write(service / f"{name}.json", {**_USER_SPEC, "name": name})
    monkeypatch.setattr(kas_spec_projection.paths_mod, "mate_agents_dir", lambda: service)
    chat = _user_and_checkout_spec(agents_dir, tmp_path, name)
    assert kas_spec_projection.user_level_ref_spec(name, str(chat)) is None


def test_a_mate_service_agent_only_the_user_level_declares_reads_like_any_user_spec(
    agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # KAS reads the service folder first and falls through to the user level when it
    # does not declare the name (``resolve_projected_spec``), so the record does too.
    name = "kirocrew-mate-worker"
    empty = tmp_path / "mates" / "agents"
    empty.mkdir(parents=True)
    monkeypatch.setattr(kas_spec_projection.paths_mod, "mate_agents_dir", lambda: empty)
    chat = _user_and_checkout_spec(agents_dir, tmp_path, name)
    spec = kas_spec_projection.user_level_ref_spec(name, str(chat))
    assert spec is not None and spec["mcpServers"]["github"].get("disabled") is True
