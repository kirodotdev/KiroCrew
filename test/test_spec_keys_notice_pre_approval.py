"""The session-start notice for a spec's ``allowedPaths`` and ``allowedCommands`` lists.

Those lists only pre-approve: they never refused a call outside them. When a session
does not pre-approve from one (``acp.kas_agents.spec_keys_without_carrier`` names it),
the notice says what happens to a call inside it and which switch refuses the rest. A
read list has no such switch, and a list Crew's gate applies under its switch needs
nothing from the person, so neither gets a line; when nothing else is named, no
surface prints one: the dashboard chat, a cron run, a task step and ``kirocrew chat``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.config.paths as paths_mod
from kiro_crew import cli_chat_spec_hooks, task_executor
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks, spec_keys_notice
from kiro_crew.agent_sdk.tools_settings_reach import GATE_READ_MARK
from kiro_crew.context import ContextBuilder
from kiro_crew.cron_service.turn_hooks import CronTurnHooks
from kiro_crew.dashboard import chat_runner
from kiro_crew.hooks import TOOL_ALLOW, HookManager, ToolHookResult
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.providers.base import LLMEvent
from kiro_crew.task_models import Project, Task

READ = "toolsSettings.read.allowedPaths"
WRITE = "toolsSettings.write.allowedPaths"
FS_WRITE = "toolsSettings.fs_write.allowedPaths"
SHELL = "toolsSettings.shell.allowedCommands"
BASH = "toolsSettings.execute_bash.allowedCommands"
#: A key nothing carries, whose wording this change leaves alone.
OTHER = "toolAliases"

_B_BOT = (
    "Writes inside toolsSettings.write.allowedPaths go through this bot's approvals, like "
    "writes outside them. To refuse writes outside those paths, set "
    'toolsSettings.write.fallbackAction to "deny" in this bot\'s file.'
)
_C_BOT = (
    "Commands in toolsSettings.shell.allowedCommands go through this bot's approvals, like "
    "any other command. To refuse commands outside that list, set "
    "toolsSettings.shell.denyByDefault to true in this bot's file and keep the shell tool "
    "out of its allowedTools."
)
_E_OTHER = (
    "Agent ops sets toolAliases, which this backend does not receive, so they have no "
    "effect in this session."
)


def _notice_text(notice: str) -> str:
    """*notice* without its leading info glyph, which every non-empty one carries."""
    head, _, text = notice.partition(" ")
    assert head.startswith("ℹ"), notice
    return text


# ── each row of the copy table ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("agent", "keys", "expected"),
    [
        pytest.param(MATE_WORKER_AGENT, [READ], "", id="A-read-only"),
        pytest.param(MATE_WORKER_AGENT, [READ, WRITE], _B_BOT, id="A+B-the-reported-line"),
        pytest.param(
            "reviewer",
            [FS_WRITE],
            "Writes inside toolsSettings.fs_write.allowedPaths go through this session's "
            "approvals, like writes outside them. To refuse writes outside those paths, set "
            'toolsSettings.fs_write.fallbackAction to "deny" in agent reviewer\'s file.',
            id="B-user-agent",
        ),
        pytest.param(MATE_WORKER_AGENT, [SHELL], _C_BOT, id="C-bot"),
        pytest.param(
            "ops",
            [BASH, WRITE],
            "Writes inside toolsSettings.write.allowedPaths go through this session's "
            "approvals, like writes outside them. To refuse writes outside those paths, set "
            'toolsSettings.write.fallbackAction to "deny" in agent ops\'s file. '
            "Commands in toolsSettings.execute_bash.allowedCommands go through this "
            "session's approvals, like any other command. To refuse commands outside that "
            "list, set toolsSettings.execute_bash.denyByDefault to true in agent ops's file "
            "and keep the shell tool out of its allowedTools.",
            id="B+C-user-agent",
        ),
        pytest.param(MATE_WORKER_AGENT, [WRITE + GATE_READ_MARK], "", id="D-write"),
        pytest.param("ops", [SHELL + GATE_READ_MARK], "", id="D-shell"),
        pytest.param("ops", [OTHER], _E_OTHER, id="E-unchanged"),
        pytest.param("ops", [READ, OTHER], _E_OTHER, id="A-beside-E"),
        pytest.param("ops", [WRITE + GATE_READ_MARK, OTHER], _E_OTHER, id="D-beside-E"),
    ],
)
def test_each_case_gets_its_exact_line_or_none(agent: str, keys: list[str], expected: str) -> None:
    notice = spec_keys_notice(agent, keys)
    assert (notice and _notice_text(notice)) == expected


@pytest.mark.parametrize(
    ("key", "step"),
    [
        ("toolsSettings.fsWrite.allowedPaths", 'toolsSettings.fsWrite.fallbackAction to "deny"'),
        ("toolsSettings.executeBash.allowedCommands", "toolsSettings.executeBash.denyByDefault"),
        ("toolsSettings.execute_cmd.allowedCommands", "toolsSettings.execute_cmd.denyByDefault"),
        ("toolsSettings.fsRead.allowedPaths", None),
        ("toolsSettings.fs_read.allowedPaths", None),
        ("toolsSettings.glob.allowedPaths", None),
        ("toolsSettings.grep.allowedPaths", None),
    ],
)
def test_every_spelling_of_a_tool_gets_its_case(key: str, step: str | None) -> None:
    notice = spec_keys_notice("ops", [key])
    if step is None:
        assert notice == ""
    else:
        assert f"set {step}" in notice and f" {key} go through" in notice


def test_a_shell_grant_that_lifts_deny_by_default_is_named_in_the_step(monkeypatch) -> None:
    """With the kas_subagents preview off, a shell grant in allowedTools lifts an
    already-set denyByDefault, so the list is named; the step must name the grant."""
    from kiro_crew.acp import kas_agents, kas_shell_grant_lift

    monkeypatch.setattr(kas_shell_grant_lift, "shell_grant_lifts_deny_by_default", lambda: True)
    spec = {
        "name": "ops",
        "allowedTools": ["execute_bash"],
        "toolsSettings": {"execute_bash": {"denyByDefault": True, "allowedCommands": ["git .*"]}},
        "permissions": {"rules": [{"capability": "shell", "effect": "ask"}]},
    }
    lost = kas_agents.spec_keys_without_carrier(spec, translates_tools_settings=True)
    assert BASH in lost
    assert "keep the shell tool out of its allowedTools" in spec_keys_notice("ops", lost)


def test_no_line_says_a_list_was_dropped_or_has_no_effect() -> None:
    for keys in ([READ, WRITE], [SHELL], [FS_WRITE, BASH]):
        notice = spec_keys_notice(MATE_WORKER_AGENT, keys)
        assert "no effect" not in notice and "does not receive" not in notice
        assert MATE_WORKER_AGENT not in notice


# ── no caller prints an empty line ──────────────────────────────────────────

_SILENT = [
    pytest.param((READ,), id="A"),
    pytest.param((WRITE + GATE_READ_MARK,), id="D"),
]


@pytest.mark.parametrize("lost", _SILENT)
def test_kirocrew_chat_prints_nothing(lost, capsys) -> None:
    hooks = SimpleNamespace(spec=TurnSpecHooks([], None, False, False, lost))
    cli_chat_spec_hooks.print_session_notices(SimpleNamespace(), hooks, "a1")
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("stale", [False, True], ids=["alone", "beside-the-stale-line"])
@pytest.mark.parametrize("lost", _SILENT)
def test_a_cron_run_leads_with_nothing(lost, stale) -> None:
    turn = SimpleNamespace(spec=TurnSpecHooks([], "/w", False, True, lost))
    notices = CronTurnHooks(SimpleNamespace(), turn, "a1", fresh=False, stale=stale).notices()
    assert notices == notices.strip()
    assert ("none of the agent's hooks ran" in notices) is stale
    assert "allowedPaths" not in notices


class _Provider:
    async def stream(self, message: str):
        yield LLMEvent(kind="text_chunk", text="done")
        yield LLMEvent(kind="complete")

    def context_usage_pct(self) -> float:
        return 0.0


def _sessions(provider) -> MagicMock:
    s = MagicMock()
    s.get_or_create = AsyncMock(return_value=(provider, True, False))

    async def _open_task_session(_pk, session_key, *, agent=None, cwd=None, **_kw):
        return await s.get_or_create(session_key, agent=agent, cwd=cwd)

    s.open_task_session = _open_task_session
    s.release_subagent_runtime = AsyncMock()
    s.release = MagicMock()
    s.reset = AsyncMock()
    s.record_success = MagicMock()
    return s


@pytest.mark.parametrize(
    ("lost", "notified"),
    [
        pytest.param((READ,), False, id="A"),
        pytest.param((WRITE + GATE_READ_MARK,), False, id="D"),
        pytest.param((OTHER,), True, id="E"),
    ],
)
def test_a_task_step_sends_no_empty_note(lost, notified, monkeypatch, tmp_path) -> None:
    async def fake_turn_spec_hooks(provider, agent, **_kw):
        return TurnSpecHooks([], str(tmp_path), False, False, lost)

    monkeypatch.setattr(task_executor, "turn_spec_hooks", fake_turn_spec_hooks)
    run = Project(spec_path="t.md", spec_content="s", status="running", task_id="tid")
    task = Task(index=1, title="T", description="d")
    run.tasks = [task]
    ctx = MagicMock(spec=ContextBuilder)
    ctx.hooks = MagicMock(spec=HookManager)
    ctx.hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=TOOL_ALLOW))
    ctx.build_message = MagicMock(return_value=("prompt", None))
    on_notify = AsyncMock()
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg:
        cfg.return_value.agent.provider = "acp"
        asyncio.run(
            task_executor.execute_task(
                run=run,
                task=task,
                sessions=_sessions(_Provider()),
                ctx=ctx,
                agent="",
                on_tool_approval=None,
                auto_test=False,
                test_cmd=None,
                work_dir=tmp_path,
                on_notify=on_notify,
                session_key="k",
            )
        )
    titles = [c.args[0] for c in on_notify.await_args_list if c.args]
    assert any("agent settings not applied" in t for t in titles) is notified


# ── the dashboard chat, on KAS and on a backend not handed toolsSettings ────


@pytest.fixture
def agents_dir(tmp_path, monkeypatch) -> Path:
    spec_hooks._cache.clear()
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: d)
    yield d
    spec_hooks._cache.clear()


@pytest.fixture
def rows(monkeypatch) -> list:
    seen: list = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: seen.append(text),
    )
    return seen


def _start(agents_dir: Path, backend: str, settings: dict) -> None:
    spec = {"name": "a1", "prompt": "p", "toolsSettings": settings}
    (agents_dir / "a1.json").write_text(json.dumps(spec), encoding="utf-8")
    client = SimpleNamespace(capabilities=capabilities_for(backend), cwd="")
    asyncio.run(
        chat_runner._prepare_spec_hooks(
            SimpleNamespace(), SimpleNamespace(), client, "a1", is_new=True
        )
    )


#: A read list beside a read deny: the deny withholds the list's pre-approval (case A).
_READ_A = {"read": {"allowedPaths": ["/work/**"], "deniedPaths": ["/work/secret"]}}
#: A write list under its deny switch, beside a write deny (case D).
_WRITE_D = {
    "write": {"allowedPaths": ["/work/out/**"], "deniedPaths": ["/etc"], "fallbackAction": "deny"}
}


@pytest.mark.parametrize(
    ("settings", "named"), [(_READ_A, READ), (_WRITE_D, WRITE + GATE_READ_MARK)], ids=["A", "D"]
)
def test_a_kas_chat_shows_no_row_for_a_silent_list(agents_dir, rows, settings, named) -> None:
    from kiro_crew.acp import kas_agents

    # The session does name the list: only its notice line is gone.
    spec = {"name": "a1", "toolsSettings": settings}
    assert named in kas_agents.spec_keys_without_carrier(spec, translates_tools_settings=True)
    _start(agents_dir, ACP_BACKEND_KAS, settings)
    assert not any("allowedPaths" in text or not text.strip() for text in rows), rows


def test_a_claude_chat_shows_no_row_for_a_read_list(agents_dir, rows) -> None:
    shell = {"shell": {"denyByDefault": True, "allowedCommands": ["git status"]}}
    _start(agents_dir, ACP_BACKEND_CLAUDE, {**shell, "read": {"allowedPaths": ["/work/**"]}})
    assert not any("allowedPaths" in text or not text.strip() for text in rows), rows
