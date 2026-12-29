"""An agent only a checkout declares: its lost ``toolsSettings`` limits are said, never judged.

``subagent_backend_guards.checkout_lost_limits`` names the limits such an agent's
session runs without, for the line said once; ``lost_guards``, which the spawn hold,
the start refusals and the failover hop read, stays empty for it. The mirrored chat
notice (``spec_hooks.spec_tools_settings_unapplied``) reads the spec the session was
projected with.
No test asserts user-facing words beyond the absence of the checkout's values.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import subagent_backend_guards as guards
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.config import paths
from kiro_crew.subagent_backend_guards import GUARD_SHELL, GUARD_WEB

_AGENT = "checkout-limited"
_BACKENDS = (ACP_BACKEND_KAS, "claude", "goose", "opencode")
#: Values only the checkout wrote; no line may carry them.
_VALUES = ("example.test", "rm .*")
_LIMITS = {
    "web_fetch": {"blocked": ["example.test"]},
    "execute_bash": {"deniedCommands": ["rm .*"]},
}


async def _told() -> None:
    """Wait for the lines being worked out beside the starts."""
    await asyncio.wait_for(asyncio.gather(*guards._telling), 30)


def _checkout(root: Path, spec: dict) -> Path:
    agents = root / "project" / ".kiro" / "agents"
    agents.mkdir(parents=True)
    (agents / f"{_AGENT}.json").write_text(json.dumps({"name": _AGENT, **spec}), encoding="utf-8")
    return root / "project"


@pytest.fixture
def project(tmp_path) -> Path:
    return _checkout(tmp_path, {"prompt": "p", "toolsSettings": _LIMITS})


@pytest.fixture(autouse=True)
def quiet(tmp_path, monkeypatch) -> list[dict]:
    """No dashboard tab, the said record under *tmp_path*, and the SEL recorded."""
    from kiro_crew import sel as sel_module
    from kiro_crew.slack import handler

    monkeypatch.setattr(handler, "get_dashboard_state", lambda: None)
    monkeypatch.setattr(guards, "_said_path", lambda: tmp_path / "guard-lines.json")
    calls: list[dict] = []
    recorder = SimpleNamespace(
        log_api_access=lambda **kw: calls.append(kw),
        log_tool_invocation=lambda **kw: calls.append(kw),
    )
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)
    return calls


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_checkout_only_agents_limits_are_named_but_never_lost(project, backend):
    told = guards.checkout_lost_limits(_AGENT, str(project), backend)

    assert told == (GUARD_SHELL, GUARD_WEB)
    # What the hold, the refusals and the failover hop read is unchanged.
    assert guards.lost_guards(_AGENT, str(project), backend) == ()
    assert guards.start_guards(backend, str(project), agent=_AGENT)[1] == ()


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_user_level_agent_or_a_checkout_spec_without_limits_names_nothing(tmp_path, backend):
    bare = _checkout(tmp_path, {"prompt": "p"})
    assert guards.checkout_lost_limits(_AGENT, str(bare), backend) == ()
    # The user level declares the name: its spec is the one the session runs.
    user = paths.kiro_agents_dir()
    user.mkdir(parents=True, exist_ok=True)
    (user / f"{_AGENT}.json").write_text(json.dumps({"name": _AGENT}), encoding="utf-8")
    (bare / ".kiro" / "agents" / f"{_AGENT}.json").write_text(
        json.dumps({"name": _AGENT, "toolsSettings": _LIMITS}), encoding="utf-8"
    )
    assert guards.checkout_lost_limits(_AGENT, str(bare), backend) == ()


def test_the_failover_hop_keeps_every_member(project):
    info = SimpleNamespace(
        agent=_AGENT,
        execution_context=None,
        cwd=str(project),
        root_session_key="",
        parent_session_key="",
    )
    assert guards.failover_members(info, list(_BACKENDS)) == list(_BACKENDS)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_a_sub_agent_start_is_never_refused_and_the_line_is_said(project, quiet, backend):
    info = SimpleNamespace(
        root_session_key="",
        parent_session_key="",
        execution_context=None,
        guard_consent=None,
        cwd=str(project),
    )
    coord = SimpleNamespace(_manager=None)

    await guards._judge_run(
        coord, info, _AGENT, backend, session_key="", say=True, folder=str(project)
    )
    # The start returned before the line was worked out: it never waits for it.
    assert not getattr(info, "guard_note", "")
    await _told()

    note = getattr(info, "guard_note", "")
    assert note and not any(value in note for value in _VALUES)
    assert not [c for c in quiet if c.get("outcome") == "rejected_spawn"]


@pytest.mark.asyncio
async def test_a_workflow_step_runs_and_says_the_line_once(project):
    lines: list[str] = []
    sessions = SimpleNamespace(get_agent=lambda _key: _AGENT)
    for _ in range(2):
        await asyncio.wait_for(
            guards.judge_step_session(
                sessions,
                "wf:r:0",
                None,
                agent=_AGENT,
                cwd=str(project),
                origin_key="",
                opened=True,
                backend_kwargs={"backend_override": "claude"},
                on_notice=lines.append,
            ),
            30,
        )
        await _told()
    assert len(lines) == 1
    assert not any(value in lines[0] for value in _VALUES)


def test_the_mirrored_chat_notice_names_the_checkout_agents_limits(project, tmp_path):
    from kiro_crew.acp.session_mcp import _session_spec_and_snapshot_for
    from kiro_crew.agent_sdk.spec_hooks import spec_tools_settings_unapplied

    # The spec a mirrored session of this agent is projected with.
    projected, _ = _session_spec_and_snapshot_for(_AGENT, project)
    names = spec_tools_settings_unapplied(
        _AGENT, str(project), gate_allowlists=True, session_spec=projected
    )
    # What a user-level spec with the same limits gets named, key names only.
    user = paths.kiro_agents_dir()
    user.mkdir(parents=True, exist_ok=True)
    (user / "user-twin.json").write_text(
        json.dumps({"name": "user-twin", "toolsSettings": _LIMITS}), encoding="utf-8"
    )
    assert names and names == spec_tools_settings_unapplied("user-twin", None, gate_allowlists=True)
    assert not any(value in name for name in names for value in _VALUES)
    bare = _checkout(tmp_path / "other", {"prompt": "p"})
    bare_spec, _ = _session_spec_and_snapshot_for(_AGENT, bare)
    assert spec_tools_settings_unapplied(_AGENT, str(bare), session_spec=bare_spec) == []
    # With no projected spec to read, the notice reads as it always has.
    assert spec_tools_settings_unapplied(_AGENT, str(project)) == []


@pytest.mark.asyncio
async def test_two_racing_starts_say_the_line_once(project):
    lines: list[str] = []
    sessions = SimpleNamespace(get_agent=lambda _key: _AGENT)
    infos = [
        SimpleNamespace(
            root_session_key="",
            parent_session_key="",
            execution_context=None,
            guard_consent=None,
            cwd=str(project),
        )
        for _ in range(2)
    ]
    coord = SimpleNamespace(_manager=None)
    step = {
        "agent": _AGENT,
        "cwd": str(project),
        "origin_key": "",
        "opened": True,
        "backend_kwargs": {"backend_override": "claude"},
        "on_notice": lines.append,
    }
    await asyncio.wait_for(
        asyncio.gather(
            *(guards.judge_step_session(sessions, f"wf:r:{n}", None, **step) for n in range(2)),
            *(
                guards._judge_run(
                    coord,
                    info,
                    _AGENT,
                    ACP_BACKEND_KAS,
                    session_key="",
                    say=True,
                    folder=str(project),
                )
                for info in infos
            ),
        ),
        30,
    )
    await _told()
    # Both tasks of each pair passed the check before the lock; one of each writes.
    assert len(lines) == 1
    assert sum(bool(getattr(info, "guard_note", "")) for info in infos) == 1


@pytest.mark.asyncio
async def test_the_probe_runs_before_say_onces_lock(project, monkeypatch):
    """Another start's line does not wait on the checkout line's harness probe."""
    import threading

    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    real = guards._way_forward

    def held(*args):  # type: ignore[no-untyped-def]
        loop.call_soon_threadsafe(entered.set)
        release.wait(30)
        return real(*args)

    monkeypatch.setattr(guards, "_way_forward", held)
    info = SimpleNamespace(
        root_session_key="",
        parent_session_key="",
        execution_context=None,
        guard_consent=None,
        cwd=str(project),
    )
    await guards._judge_run(
        SimpleNamespace(_manager=None),
        info,
        _AGENT,
        ACP_BACKEND_KAS,
        session_key="",
        say=True,
        folder=str(project),
    )
    try:
        await asyncio.wait_for(entered.wait(), 30)
        # While the probe runs, say_once's lock is free for any other line.
        assert not guards._say_locks.setdefault(loop, asyncio.Lock()).locked()
    finally:
        release.set()
    await _told()
    assert getattr(info, "guard_note", "")
