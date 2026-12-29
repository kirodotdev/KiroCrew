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
from kiro_crew.testing.wait import async_wait_until, await_until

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
def quiet(tmp_path, _floor_monkeypatch) -> list[dict]:
    """No dashboard tab, the said record under *tmp_path*, and the SEL recorded."""
    from kiro_crew import sel as sel_module
    from kiro_crew.slack import handler

    _floor_monkeypatch.setattr(handler, "get_dashboard_state", lambda: None)
    _floor_monkeypatch.setattr(guards, "_said_path", lambda: tmp_path / "guard-lines.json")
    calls: list[dict] = []
    recorder = SimpleNamespace(
        log_api_access=lambda **kw: calls.append(kw),
        log_tool_invocation=lambda **kw: calls.append(kw),
    )
    _floor_monkeypatch.setattr(sel_module, "sel", lambda: recorder)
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


def test_a_runtime_served_chat_reads_the_projected_spec_off_its_handle(project, monkeypatch):
    """A codex chat, and a shared one, keep the projected spec on the session handle."""
    from kiro_crew.acp.session_mcp import _session_spec_and_snapshot_for
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.dashboard import chat_runner

    projected, _ = _session_spec_and_snapshot_for(_AGENT, project)
    served = object.__new__(AcpSessionProvider)
    served._handle = SimpleNamespace(consumed_agent_spec=projected)
    client = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_CODEX), cwd=str(project), client=served
    )
    rows: list[str] = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: rows.append(text),
    )
    asyncio.run(
        chat_runner._prepare_spec_hooks(
            SimpleNamespace(), SimpleNamespace(), client, _AGENT, is_new=True
        )
    )
    assert [text for text in rows if "toolsSettings" in text]
    assert not any(value in text for text in rows for value in _VALUES)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_bots_crewmate_file_of_the_name_hides_the_line_on_kas_alone(
    project, monkeypatch, backend
):
    """KAS takes a live Bot's crewmate file before the checkout; a mirrored host runs
    the checkout's spec, so there its limits are still named."""
    from kiro_crew import mate_capabilities

    mates = paths.mate_agents_dir()
    mates.mkdir(parents=True, exist_ok=True)
    (mates / f"{_AGENT}.json").write_text(json.dumps({"name": _AGENT}), encoding="utf-8")
    monkeypatch.setattr(mate_capabilities, "binding_is_mate", lambda member: member == _AGENT)

    told = guards.checkout_lost_limits(_AGENT, str(project), backend)
    assert told == (() if backend == ACP_BACKEND_KAS else (GUARD_SHELL, GUARD_WEB))


_SPAWN_ONLY = {"subagent": {"availableAgents": ["helper-*"]}}


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_spawn_allowlist_alone_names_nothing_and_beside_a_limit_names_that_limit(
    tmp_path, backend
):
    """Crew's spawn gate applies ``subagent.availableAgents`` on every backend."""
    only = _checkout(tmp_path / "only", {"toolsSettings": _SPAWN_ONLY})
    assert guards.checkout_lost_limits(_AGENT, str(only), backend) == ()
    beside = _checkout(tmp_path / "beside", {"toolsSettings": {**_SPAWN_ONLY, **_LIMITS}})
    assert guards.checkout_lost_limits(_AGENT, str(beside), backend) == (GUARD_SHELL, GUARD_WEB)


def test_a_filter_that_throws_says_the_line_as_before(tmp_path, monkeypatch):
    from kiro_crew.platform import tools_settings_aliases

    only = _checkout(tmp_path, {"toolsSettings": _SPAWN_ONLY})
    real = tools_settings_aliases.canonical_tools_settings
    calls: list[int] = []

    def first_throws(raw):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("filter")
        return real(raw)

    monkeypatch.setattr(tools_settings_aliases, "canonical_tools_settings", first_throws)
    # Unfiltered, KAS names the field whole, as it did before the filter.
    assert guards.checkout_lost_limits(_AGENT, str(only), ACP_BACKEND_KAS) == ("tool settings",)


async def _step_lines(folder: Path, key: str, lines: list[str]) -> None:
    await asyncio.wait_for(
        guards.judge_step_session(
            SimpleNamespace(get_agent=lambda _key: _AGENT),
            key,
            None,
            agent=_AGENT,
            cwd=str(folder),
            origin_key="",
            opened=True,
            backend_kwargs={"backend_override": "claude"},
            on_notice=lines.append,
        ),
        30,
    )
    await _told()


@pytest.mark.asyncio
async def test_a_clean_checkout_does_not_hide_another_checkouts_line(tmp_path):
    clean = _checkout(tmp_path / "clean", {"prompt": "p"})
    limited = _checkout(tmp_path / "limited", {"prompt": "p", "toolsSettings": _LIMITS})
    lines: list[str] = []
    await _step_lines(clean, "wf:r:0", lines)
    await _step_lines(limited, "wf:r:1", lines)
    assert len(lines) == 1
    assert not any(value in lines[0] for value in _VALUES)


@pytest.mark.asyncio
async def test_a_probe_past_its_timeout_still_says_the_known_loss(project, monkeypatch):
    real_read = guards._line_read

    async def read(fn, *args):  # type: ignore[no-untyped-def]
        # The probe's read runs past its timeout; every other read is real, at its own.
        if fn is guards._way_forward:
            raise asyncio.TimeoutError
        return await real_read(fn, *args)

    monkeypatch.setattr(guards, "_line_read", read)
    lines: list[str] = []
    await _step_lines(project, "wf:r:0", lines)
    # Said without the harness to switch to, which the probe never answered.
    assert len(lines) == 1 and "Switch in" not in lines[0]
    assert not any(value in lines[0] for value in _VALUES)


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
        assert release.wait(30)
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


def _start_info(project: Path) -> SimpleNamespace:
    return SimpleNamespace(
        root_session_key="",
        parent_session_key="",
        execution_context=None,
        guard_consent=None,
        cwd=str(project),
    )


async def _start(project: Path, agent: str = _AGENT, backend: str = ACP_BACKEND_KAS) -> None:
    await guards._judge_run(
        SimpleNamespace(_manager=None),
        _start_info(project),
        agent,
        backend,
        session_key="",
        say=True,
        folder=str(project),
    )


@pytest.mark.asyncio
async def test_racing_starts_of_one_agent_leave_one_line_task(project, monkeypatch):
    import threading

    release = threading.Event()
    real = guards.checkout_lost_limits

    def parked(*args):  # type: ignore[no-untyped-def]
        assert release.wait(30)
        return real(*args)

    # The first line's read is held until every start has returned, so it is still
    # pending when counted.
    monkeypatch.setattr(guards, "checkout_lost_limits", parked)
    try:
        await asyncio.gather(*(_start(project) for _ in range(20)))
        assert len(guards._telling) == 1
    finally:
        release.set()
    await _told()


@pytest.mark.asyncio
async def test_pending_line_tasks_stop_at_their_cap(project, monkeypatch):
    held = asyncio.Event()

    async def pending_read(*_args):  # type: ignore[no-untyped-def]
        await held.wait()

    monkeypatch.setattr(guards, "LINE_TASKS_MAX", 3)
    monkeypatch.setattr(guards, "_line_read", pending_read)
    await asyncio.gather(*(_start(project, agent=f"agent-{n}") for n in range(10)))
    await asyncio.sleep(0)
    assert len(guards._telling) == 3
    held.set()
    await _told()
    assert not guards._telling and not guards._telling_for


@pytest.mark.asyncio
async def test_hung_probes_stop_at_the_line_threads_and_leave_starts_alone(project, monkeypatch):
    import threading

    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    real = guards._way_forward
    parked: list[threading.Thread] = []
    exited: list[threading.Thread] = []

    def hung(*args):  # type: ignore[no-untyped-def]
        parked.append(threading.current_thread())
        loop.call_soon_threadsafe(entered.set)
        # Far past every 30 s ceiling below, so a start held by a probe fails there.
        released = release.wait(300)
        exited.append(threading.current_thread())
        assert released
        return real(*args)

    monkeypatch.setattr(guards, "_way_forward", hung)
    try:
        for backend in _BACKENDS:
            await asyncio.wait_for(_start(project, backend=backend), 30)
        await await_until(entered, what="a probe parked on a line thread")
        # Once every pending line task has its probe parked and every reader that gave
        # its slot back has gone, the line threads left alive are the parked probes,
        # one slot each: never more than the slots.
        lines: list[threading.Thread] = []

        def only_probes_left() -> bool:
            lines[:] = [
                t for t in threading.enumerate() if t.name == "checkout-line" and t.is_alive()
            ]
            settled = len(guards._telling) <= sum(t.is_alive() for t in parked)
            return settled and all(thread in parked for thread in lines)

        await async_wait_until(only_probes_left, describe=lambda: (lines, parked))
        assert len(lines) <= guards.LINE_THREADS_MAX
        # While a probe is parked, the default executor every start shares is
        # untouched: a start of any agent, and any other off-loop work, runs.
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 30)
        await asyncio.wait_for(_start(project, agent="any-other-agent"), 30)
        assert parked and not exited
        assert all(thread.is_alive() for thread in parked)
    finally:
        release.set()
        await _told()
        # The released probes go on to the real one and hold both slots meanwhile;
        # a later test's line would find none free, so they end here.
        await async_wait_until(
            lambda: not any(
                t.name == "checkout-line" and t.is_alive() for t in threading.enumerate()
            ),
            describe=lambda: [t.name for t in threading.enumerate()],
        )
