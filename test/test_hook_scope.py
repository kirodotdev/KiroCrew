"""A Hooks-page hook scoped to one bot or one folder fires there and nowhere else.

The scope is one decision per session (:func:`kiro_crew.hook_scope.scope_of`): the
bot the session belongs to and its chat's project. The matrix below asks every
event path the same question for every kind of caller, so no path can drift to a
rule of its own.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import hook_scope
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.hooks import (
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_SESSION_LANE_CHANGED,
    HOOK_EVENT_STOP,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHook,
    ScriptHookStore,
)
from kiro_crew.members_parts import member_sessions

_BOT_ID = "m-0001"
_OTHER_ID = "m-0002"
#: The bot's own chat (its pinned thread).
_BOT_CHAT = "dashboard:bot-chat"
#: A worker the gateway recorded for the bot.
_WORKER = "dashboard:chat-11-1700000000"
#: A worker recorded for the other bot.
_OTHER_WORKER = "dashboard:chat-12-1700000001"
#: A task the bot's worker started under another agent: admitted as the bot.
_DELEGATE = "subagent:delegate-1"
#: A sub-agent the bot's chat started, and one that sub-agent started.
_SUB = "sa-1"
_NESTED_SUB = "sa-2"
#: A chat linked to a channel thread runs its turns under the channel's key.
_CHANNEL = "slack:C1:1700.1"
#: An ordinary chat of no bot, with a project elsewhere.
_PLAIN = "dashboard:plain"
#: A bot's cron job.
_CRON = "cron:job-1"


@dataclass(frozen=True)
class Caller:
    """One kind of caller: how the event paths name it, and the expected answer."""

    name: str
    #: What ``ScriptHookStore.fire`` is handed for this caller.
    fire: dict[str, str] = field(default_factory=dict)
    in_bot: bool = False
    in_folder: bool = False

    @property
    def key(self) -> str:
        return hook_scope.scope_key(**self.fire)


CALLERS = [
    Caller("bot chat", {"session_key": _BOT_CHAT}, in_bot=True, in_folder=True),
    Caller("worker", {"session_key": _WORKER}, in_bot=True),
    Caller("delegate", {"session_key": _DELEGATE}, in_bot=True),
    Caller(
        "subagent",
        {"subagent_id": _SUB, "parent_session_key": _BOT_CHAT},
        in_bot=True,
        in_folder=True,
    ),
    Caller(
        "nested subagent",
        {"subagent_id": _NESTED_SUB, "parent_session_key": f"subagent:{_SUB}"},
        in_bot=True,
        in_folder=True,
    ),
    # A continued run fires under its conversation's key, not its new run id.
    Caller(
        "continued subagent",
        {"session_key": f"subagent:{_SUB}", "subagent_id": "sa-3", "parent_session_key": _PLAIN},
        in_bot=True,
        in_folder=True,
    ),
    # A task step runs under its own step key; the runner recorded the chat that
    # started the run, and the step takes that chat's bot and project.
    Caller("task step", {"parent_session_key": "taskrunner:r1:task1"}, in_bot=True, in_folder=True),
    # A sub-agent whose live record was evicted: its persisted state names its parent.
    Caller(
        "evicted subagent",
        {"subagent_id": "sa-gone", "parent_session_key": _BOT_CHAT},
        in_bot=True,
        in_folder=True,
    ),
    # A cron turn: its bot from its execution record, and no chat project.
    Caller("cron", {"session_key": _CRON}, in_bot=True),
    Caller("channel-linked", {"session_key": _CHANNEL}, in_folder=True),
    Caller("other bot's worker", {"session_key": _OTHER_WORKER}),
    Caller("plain", {"session_key": _PLAIN}),
    Caller("unknown", {}),
]


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Two bots, the callers above, and the dashboard's real project lookup."""
    from kiro_crew import context as ctx
    from kiro_crew import crewmate_harness, execution_context
    from kiro_crew.dashboard.handlers._shared_workspace import install_hook_scope_projects

    cfg = SimpleNamespace(
        agents={
            "ray": SimpleNamespace(member_id=_BOT_ID),
            "other": SimpleNamespace(member_id=_OTHER_ID),
        }
    )
    monkeypatch.setattr(ctx.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_SLOTS", set())
    monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_MEMBERS", {})
    member_sessions.note_crewmate_worker_session(_WORKER, _BOT_ID)
    member_sessions.note_crewmate_worker_session(_OTHER_WORKER, _OTHER_ID)
    real_crewmate = crewmate_harness.crewmate_for_session
    monkeypatch.setattr(
        crewmate_harness,
        "crewmate_for_session",
        lambda c, sk: "ray" if sk == _BOT_CHAT else real_crewmate(c, sk),
    )
    # A sub-agent and a delegate carry the execution record they were admitted with.
    admitted = {
        _DELEGATE: _BOT_ID,
        f"subagent:{_SUB}": _BOT_ID,
        f"subagent:{_NESTED_SUB}": _BOT_ID,
        _CRON: _BOT_ID,
    }
    monkeypatch.setattr(
        execution_context,
        "read_session_execution",
        lambda sk, **_k: SimpleNamespace(member_id=admitted[sk]) if sk in admitted else None,
    )
    # Resolved, as the store saves a folder and as scope_of returns a project.
    guarded = Path(os.path.realpath(tmp_path)) / "repo"
    (guarded / "src").mkdir(parents=True)
    elsewhere = Path(os.path.realpath(tmp_path)) / "elsewhere"
    elsewhere.mkdir()
    slots = {
        "bot-chat": SimpleNamespace(
            key="bot-chat", linked_session_key="", project=str(guarded / "src")
        ),
        "chat-7": SimpleNamespace(key="chat-7", linked_session_key=_CHANNEL, project=str(guarded)),
        "plain": SimpleNamespace(key="plain", linked_session_key="", project=str(elsewhere)),
    }
    agents = {
        _SUB: SimpleNamespace(parent_session_key=_BOT_CHAT),
        _NESTED_SUB: SimpleNamespace(parent_session_key=f"subagent:{_SUB}"),
    }
    from kiro_crew import subagent_persistence

    persisted = {"sa-gone": {"parent_session": _BOT_CHAT}}
    monkeypatch.setattr(subagent_persistence, "read_state", lambda aid: persisted.get(aid))
    install_hook_scope_projects(
        SimpleNamespace(
            _slots=slots,
            subagents=SimpleNamespace(_agents=agents),
            task_runner=SimpleNamespace(
                _runs={"r1": _task_run("r1", str(guarded / "src"))},
                _run_session_keys={"r1": _BOT_CHAT},
            ),
        )
    )
    monkeypatch.setattr(hook_scope, "_LOGGED_MISSES", set())
    monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    return SimpleNamespace(cfg=cfg, guarded=guarded, elsewhere=elsewhere)


def _task_run(task_id: str, folder: str):
    """A task run that started in *folder*, with one step."""
    from kiro_crew.task_models import Project, Task

    run = Project(spec_path="", spec_content="", task_id=task_id, origin_project=folder)
    run.tasks = [Task(index=1, title="t", description="")]
    return run


def _hook(event: str = HOOK_EVENT_PRE_TOOL_USE, **scope: str) -> ScriptHook:
    return ScriptHook(id="h1", name="guard", event=event, command="true", **scope)


def _store_with(tmp_path: Path, event: str, scope: dict[str, str]) -> ScriptHookStore:
    store = ScriptHookStore(tmp_path / "store")
    store.create({"name": "guard", "event": event, "command": "true", **scope})
    return store


async def _fires(tmp_path, monkeypatch, event: str, caller: Caller, scope) -> bool:
    store = _store_with(tmp_path, event, scope)
    return bool(await store.fire(event, "ctx", tool_name="execute_bash", **caller.fire))


async def _pre(tmp_path, monkeypatch, caller, scope) -> bool:
    return await _fires(tmp_path, monkeypatch, HOOK_EVENT_PRE_TOOL_USE, caller, scope)


async def _post(tmp_path, monkeypatch, caller, scope) -> bool:
    return await _fires(tmp_path, monkeypatch, HOOK_EVENT_POST_TOOL_USE, caller, scope)


async def _prompt(tmp_path, monkeypatch, caller, scope) -> bool:
    return await _fires(tmp_path, monkeypatch, HOOK_EVENT_USER_PROMPT_SUBMIT, caller, scope)


async def _stop_presence(tmp_path, monkeypatch, caller, scope) -> bool:
    from kiro_crew.dashboard.chat_turn.turn_ending import _stop_hook_configured

    store = _store_with(tmp_path, HOOK_EVENT_STOP, scope)
    turn = SimpleNamespace(
        state=SimpleNamespace(_hook_store=store), _spec_hooks=[], session_key=caller.key
    )
    return await _stop_hook_configured(turn)


async def _lane(tmp_path, monkeypatch, caller, scope) -> bool:
    from kiro_crew import hooks as hooks_mod

    store = _store_with(tmp_path, HOOK_EVENT_SESSION_LANE_CHANGED, scope)
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", store)
    (hook,) = store.list_all()
    payload = {"hook_event_name": hook.event}
    if caller.key:
        payload["session_key"] = caller.key
    await hooks_mod._run_one_lane_hook(hook, "added:done;", payload)
    return hook.run_count > 0


async def _kas_list(tmp_path, monkeypatch, caller, scope) -> bool:
    from kiro_crew.acp import kas_wire

    store = _store_with(tmp_path, HOOK_EVENT_PRE_TOOL_USE, scope)
    monkeypatch.setattr(kas_wire.hooks_mod, "get_global_hook_store", lambda: store)
    return bool(kas_wire.crew_hooks(caller.key))


async def _kas_execute(tmp_path, monkeypatch, caller, scope) -> bool:
    """The execute path reads the scope again, whatever was listed before."""
    from kiro_crew.acp import kas_wire

    store = _store_with(tmp_path, HOOK_EVENT_PRE_TOOL_USE, scope)
    monkeypatch.setattr(kas_wire.hooks_mod, "get_global_hook_store", lambda: store)
    (hook,) = store.list_all()
    normalized = kas_wire.normalize_script_hook(hook)
    listed = kas_wire.ListedHookStore()
    listed.record(caller.key, [normalized])
    try:
        kas_wire._resolve_listed_hook(caller.key, normalized.id, listed)
    except kas_wire.HookExecuteRefused:
        return False
    return True


async def _kas_withhold(tmp_path, monkeypatch, caller, scope) -> bool:
    from kiro_crew.acp import kas_agents

    store = _store_with(tmp_path, HOOK_EVENT_PRE_TOOL_USE, {**scope, "matcher": "execute_bash"})
    monkeypatch.setattr(kas_agents, "get_global_hook_store", lambda: store)
    monkeypatch.setattr(kas_agents, "user_hook_files", lambda: [])
    return "execute_bash" in kas_agents.pre_tool_hook_matchers("a", {}, session_key=caller.key)


async def _slash_hooks(tmp_path, monkeypatch, caller, scope) -> bool:
    from kiro_crew.dashboard import kas_local_commands

    store = _store_with(tmp_path, HOOK_EVENT_PRE_TOOL_USE, scope)
    monkeypatch.setattr(kas_local_commands, "_inspect_live_provider", AsyncMock(return_value=None))
    state = SimpleNamespace(_hook_store=store)
    text, _ = await kas_local_commands._inspect_hooks_text(
        state, SimpleNamespace(agent=""), caller.key
    )
    return "`guard`" in text


EVENTS = {
    "PreToolUse": _pre,
    "PostToolUse": _post,
    "UserPromptSubmit": _prompt,
    "Stop presence": _stop_presence,
    "SessionLaneChanged": _lane,
    "KAS list": _kas_list,
    "KAS execute": _kas_execute,
    "KAS withhold": _kas_withhold,
    "/hooks": _slash_hooks,
}


@pytest.mark.parametrize("caller", CALLERS, ids=lambda c: c.name)
@pytest.mark.parametrize("event", list(EVENTS), ids=str)
@pytest.mark.parametrize("kind", ["unscoped", "bot", "folder", "other bot", "bot or folder"])
def test_every_event_path_reads_the_same_scope(world, tmp_path, monkeypatch, caller, event, kind):
    scope = {
        "unscoped": {},
        "bot": {"scope_bot": _BOT_ID},
        "folder": {"scope_folder": str(world.guarded)},
        "other bot": {"scope_bot": _OTHER_ID},
        "bot or folder": {"scope_bot": _BOT_ID, "scope_folder": str(world.guarded)},
    }[kind]
    expected = {
        "unscoped": True,
        "bot": caller.in_bot,
        "folder": caller.in_folder,
        "other bot": caller.name == "other bot's worker",
        "bot or folder": caller.in_bot or caller.in_folder,
    }[kind]
    if event == "KAS withhold" and not caller.key:
        # A runtime with no session yet withholds for every scoped hook: the gate
        # then decides from the session that claims it.
        expected = True
    if event in ("KAS execute",) and not caller.key:
        # Nothing is listed for no session, so nothing runs.
        expected = False
    got = asyncio.run(EVENTS[event](tmp_path, monkeypatch, caller, scope))
    assert got is expected


class TestDecision:
    def test_an_unnamed_caller_is_a_logged_miss_not_a_fire(self, world, caplog):
        caplog.set_level(logging.INFO, logger=hook_scope.logger.name)
        assert not hook_scope.hook_in_scope(_hook(scope_bot=_BOT_ID), session_key="")
        assert not hook_scope.hook_in_scope(_hook(scope_bot=_BOT_ID), session_key=None)
        assert "could not be named" in caplog.text

    def test_a_config_that_cannot_be_read_is_a_miss(self, world, monkeypatch):
        from kiro_crew import context as ctx

        def _broken(cls):
            raise OSError("unreadable")

        monkeypatch.setattr(ctx.KiroCrewConfig, "load", classmethod(_broken))
        assert not hook_scope.hook_in_scope(_hook(scope_bot=_BOT_ID), session_key=_WORKER)

    def test_a_failed_bot_lookup_withholds_auto_approval_but_never_fires(
        self, world, tmp_path, monkeypatch
    ):
        from kiro_crew import context as ctx

        def _broken(cls):
            raise OSError("unreadable")

        monkeypatch.setattr(ctx.KiroCrewConfig, "load", classmethod(_broken))
        other = Caller("other bot's worker", {"session_key": _OTHER_WORKER})
        assert hook_scope.gating_scope_of(_OTHER_WORKER) is None
        # The call asks rather than being auto-approved past a hook nobody could scope.
        assert asyncio.run(_kas_withhold(tmp_path, monkeypatch, other, {"scope_bot": _BOT_ID}))
        # Firing keeps the logged miss: one bot's hook never runs in another's chat.
        assert not hook_scope.hook_in_scope(_hook(scope_bot=_BOT_ID), session_key=_OTHER_WORKER)

    def test_a_failed_project_lookup_withholds_auto_approval_but_never_fires(
        self, world, tmp_path, monkeypatch
    ):
        def _broken(_key):
            raise OSError("unreadable")

        monkeypatch.setattr(hook_scope, "_project_resolver", _broken)
        scope = {"scope_folder": str(world.guarded)}
        plain = Caller("plain chat", {"session_key": _PLAIN})
        assert asyncio.run(_kas_withhold(tmp_path, monkeypatch, plain, scope))
        assert not hook_scope.hook_in_scope(_hook(**scope), session_key=_BOT_CHAT)

    @pytest.mark.parametrize("scope", ["folder", "bot"])
    @pytest.mark.parametrize(
        "step_key", ["wf:wr1:0", "wf-pool:wr1:0", "wf-unpooled:wr1:0", "wf-worker:wr1:0", "review"]
    )
    def test_a_workflow_step_withholds_what_its_chats_scoped_hook_covers(
        self, world, tmp_path, monkeypatch, scope, step_key
    ):
        """A step's session is projected before any of its hooks fire, so its worker
        key alone (or a named ``session=`` step's bare name) named no folder and no
        bot: the engine approved a call the chat's scoped hook covers past that hook."""
        from kiro_crew.workflows import shared_nodes

        hook = {"folder": {"scope_folder": str(world.guarded)}, "bot": {"scope_bot": _BOT_ID}}
        step = Caller("workflow step", {"session_key": step_key})
        assert not asyncio.run(_kas_withhold(tmp_path, monkeypatch, step, hook[scope]))
        shared_nodes.note_origin(step_key, _BOT_CHAT)
        assert asyncio.run(_kas_withhold(tmp_path, monkeypatch, step, hook[scope]))
        assert hook_scope.gating_scope_of(step_key) == hook_scope.gating_scope_of(_BOT_CHAT)
        # Once the step lets the session go, its key is judged by itself again.
        shared_nodes.drop_origin(step_key, _BOT_CHAT)
        assert not asyncio.run(_kas_withhold(tmp_path, monkeypatch, step, hook[scope]))

    def test_a_plain_chat_and_an_unrecorded_key_are_judged_as_before(
        self, world, tmp_path, monkeypatch
    ):
        scope = {"scope_folder": str(world.guarded)}
        plain = Caller("plain chat", {"session_key": _PLAIN})
        assert not asyncio.run(_kas_withhold(tmp_path, monkeypatch, plain, scope))
        assert hook_scope.gating_scope_of(_PLAIN) == hook_scope.scope_of(_PLAIN)
        assert hook_scope.gating_scope_of(_BOT_CHAT) == hook_scope.scope_of(_BOT_CHAT)

    def test_a_deleted_bot_matches_nothing(self, world):
        del world.cfg.agents["ray"]
        assert not hook_scope.hook_in_scope(_hook(scope_bot=_BOT_ID), session_key=_WORKER)
        assert not hook_scope.hook_in_scope(_hook(scope_bot=_BOT_ID), session_key=_DELEGATE)

    def test_a_crew_record_with_no_member_id_falls_back_to_the_execution_record(
        self, world, monkeypatch
    ):
        from kiro_crew import crewmate_harness

        world.cfg.agents["blank"] = SimpleNamespace(member_id="")
        monkeypatch.setattr(crewmate_harness, "crewmate_for_session", lambda c, sk: "blank")
        assert hook_scope.hook_in_scope(_hook(scope_bot=_BOT_ID), session_key=_DELEGATE)

    @pytest.mark.parametrize("insensitive", [True, False])
    def test_folder_case_follows_the_systems_volumes(self, world, monkeypatch, insensitive):
        """macOS and Windows volumes ignore case by default; other systems do not."""
        monkeypatch.setattr(hook_scope, "_CASE_INSENSITIVE_FS", insensitive)
        hook = _hook(scope_folder=os.path.join(os.sep, "Users", "alice", "work", "repo"))
        project = os.path.join(os.sep, "Users", "alice", "Work", "Repo", "src")
        assert hook_scope.in_scope(hook, ("", project), _PLAIN) is insensitive

    @pytest.mark.parametrize(
        ("folder", "project"),
        [
            ("C:\\Work\\Repo", "\\\\?\\C:\\Work\\Repo"),
            ("\\\\?\\C:\\Work\\Repo", "C:\\Work\\Repo"),
            ("\\\\host\\share\\repo", "\\\\?\\UNC\\host\\share\\repo"),
        ],
    )
    def test_the_extended_length_prefix_is_the_same_folder(self, world, folder, project):
        """``realpath`` can return ``\\\\?\\C:\\...`` for a project the dashboard accepted."""
        hook = _hook(scope_folder=folder)
        assert hook_scope.in_scope(hook, ("", project), _PLAIN)

    def test_a_sibling_folder_with_the_same_prefix_is_outside(self, world, tmp_path):
        sibling = tmp_path / "repo-other"
        sibling.mkdir()
        assert not hook_scope.in_scope(
            _hook(scope_folder=str(world.guarded)), ("", str(sibling)), _PLAIN
        )

    def test_a_folder_stored_through_a_link_is_the_same_tree(self, world, tmp_path):
        from kiro_crew.testing.links import make_dir_link

        link = tmp_path / "alias"
        make_dir_link(link, world.guarded)
        # The store saves the folder resolved, so the link names the same tree.
        hook = _hook(scope_folder=hook_scope.normalize_folder(str(link)))
        assert hook_scope.in_scope(hook, ("", str(world.guarded / "src")), _PLAIN)

    def test_the_folder_comparison_reads_no_file_system(self, world, monkeypatch):
        """``in_scope`` runs on the event loop: only ``scope_of`` may resolve paths."""

        def _no_walk(*_a, **_k):
            raise AssertionError("in_scope walked the file system")

        monkeypatch.setattr(hook_scope.os.path, "realpath", _no_walk)
        hook = _hook(scope_folder=str(world.guarded))
        assert hook_scope.in_scope(hook, ("", str(world.guarded / "src")), _PLAIN)
        assert not hook_scope.in_scope(hook, ("", str(world.elsewhere)), _PLAIN)

    def test_a_sub_agent_chain_that_never_reaches_a_chat_has_no_project(self, world, monkeypatch):
        from kiro_crew.dashboard.handlers import _shared_workspace

        loop = {
            "a": SimpleNamespace(parent_session_key="subagent:b"),
            "b": SimpleNamespace(parent_session_key="subagent:a"),
        }
        state = SimpleNamespace(_slots={}, subagents=SimpleNamespace(_agents=loop))
        assert _shared_workspace._root_chat_key(state, "subagent:a") == ""

    @pytest.mark.parametrize(
        "key",
        [
            "taskrunner:deploy:staging",
            "taskrunner:deploy:staging:task3",
            "taskrunner:deploy:staging:runtime",
            "taskrunner:deploy:staging:review",
            "taskrunner:deploy:staging:decompose",
            "taskrunner:run:deploy:staging",
        ],
    )
    def test_a_task_id_with_a_colon_still_finds_the_chat_that_started_it(self, key):
        """A spec named ``deploy:staging.md`` keeps the colon in its task id."""
        from kiro_crew.dashboard.handlers import _shared_workspace
        from kiro_crew.task_models import Project, Task

        run = Project(spec_path="", spec_content="", task_id="deploy:staging")
        run.tasks = [Task(index=3, title="t", description="")]
        runner = SimpleNamespace(
            _runs={"deploy:staging": run}, _run_session_keys={"deploy:staging": "dashboard:origin"}
        )
        state = SimpleNamespace(_slots={}, task_runner=runner)
        assert _shared_workspace._root_chat_key(state, key) == "dashboard:origin"

    @pytest.mark.parametrize(
        "scope",
        [
            {"scope_bot": _BOT_ID},
            {"scope_folder": "/nonexistent/guarded"},
            {"scope_bot": _OTHER_ID, "scope_folder": "/"},
            {"scope_bot": "\x00unreadable"},
            {"scope_folder": "\x00unreadable"},
        ],
    )
    def test_a_scope_only_ever_narrows_where_a_hook_fires(self, world, scope):
        for caller in CALLERS:
            if hook_scope.hook_in_scope(_hook(**scope), session_key=caller.key):
                assert hook_scope.hook_in_scope(_hook(), session_key=caller.key)


class TestStore:
    def test_scope_round_trips_and_an_edit_keeps_it(self, tmp_path):
        store = ScriptHookStore(tmp_path)
        folder = tmp_path / "repo"
        folder.mkdir()
        hook = store.create(
            {
                "name": "guard",
                "event": HOOK_EVENT_PRE_TOOL_USE,
                "command": "true",
                "scope_bot": _BOT_ID,
                "scope_folder": f"{folder}/../repo",
            }
        )
        assert hook.scope_folder == os.path.realpath(folder)
        store.update(hook.id, {"name": "renamed"})
        reloaded = ScriptHookStore(tmp_path).get(hook.id)
        assert (reloaded.scope_bot, reloaded.scope_folder) == (_BOT_ID, os.path.realpath(folder))
        store.update(hook.id, {"scope_bot": "", "scope_folder": ""})
        assert not hook_scope.is_scoped(ScriptHookStore(tmp_path).get(hook.id))

    @pytest.mark.parametrize(
        "scope",
        [{"scope_bot": "not an id"}, {"scope_folder": "relative/dir"}, {"scope_bot": 7}],
    )
    def test_a_malformed_scope_is_refused(self, tmp_path, scope):
        with pytest.raises(ValueError):
            ScriptHookStore(tmp_path).create(
                {"name": "g", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "true", **scope}
            )

    def test_a_hand_edited_scope_that_is_not_a_string_fires_nowhere(self, world):
        hook = ScriptHook.from_dict(
            {"id": "h", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "true", "scope_bot": 7}
        )
        assert hook_scope.is_scoped(hook)
        assert not hook_scope.hook_in_scope(hook, session_key=_WORKER)


def test_folder_paths_compare_resolved(tmp_path: Path):
    assert hook_scope.normalize_folder(f"{tmp_path}/a/../b") == os.path.realpath(tmp_path / "b")


def test_a_chat_linked_to_a_channel_reads_its_own_slots_project(tmp_path: Path):
    """A channel-linked slot runs its turns on the channel's key, not its slot key."""
    from kiro_crew.dashboard.handlers._shared_workspace import install_hook_scope_projects

    linked = SimpleNamespace(key="chat-7", linked_session_key=_CHANNEL, project=str(tmp_path))
    other = SimpleNamespace(key="chat-8", linked_session_key="", project="/elsewhere")
    state = SimpleNamespace(_slots={"chat-7": linked, "chat-8": other})
    install_hook_scope_projects(state)
    assert hook_scope._project_for(_CHANNEL) == str(tmp_path)
    assert hook_scope._project_for("dashboard:chat-8") == str(Path("/elsewhere"))
    assert hook_scope._project_for("slack:C1:9999.9") == ""


def test_an_acp_client_names_the_same_session_on_post_as_on_pre(monkeypatch):
    """An app or pool client's PostToolUse fire carries the key its PreToolUse does."""
    from kiro_crew.acp import client as acp_client
    from kiro_crew.acp import client_tool_events
    from kiro_crew.acp.client import AcpClient

    seen: list[dict] = []

    class _Store:
        async def fire(self, event, *args, **kwargs):
            seen.append(kwargs)
            return []

    monkeypatch.setattr(acp_client, "get_global_hook_store", lambda: _Store())
    client = AcpClient(session_key="app:sage-1", audit_source="app")
    event = SimpleNamespace(tool_call_id="t1", tool_output="done")
    asyncio.run(client_tool_events._maybe_fire_post_tool_hooks(client, event))
    assert seen and seen[0]["session_key"] == "app:sage-1"


class TestTheBotLookupReusesTheConfig:
    """Once a scoped hook exists every tool call names its caller's bot. The config is
    rebuilt for that only when its files change; the session's records are read each time."""

    @pytest.fixture
    def home(self, monkeypatch, tmp_path):
        from kiro_crew import execution_context
        from kiro_crew.config import load_memo, paths

        home = tmp_path / "data-home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
        monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_SLOTS", set())
        monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_MEMBERS", {})
        records: dict[str, str] = {}
        monkeypatch.setattr(
            execution_context,
            "read_session_execution",
            lambda sk, **_k: SimpleNamespace(member_id=records[sk]) if sk in records else None,
        )
        load_memo.forget()
        yield SimpleNamespace(path=home, records=records)
        load_memo.forget()

    @staticmethod
    def _write_bots(home: Path, **bots: str) -> None:
        from kiro_crew.config.loader import KiroCrewConfig

        agents = {name: {"member_id": member_id} for name, member_id in bots.items()}
        staged = home / "config.json.tmp"
        staged.write_text(json.dumps({"agents": agents}))
        replace_with_retry(staged, home / "config.json")
        # The first load may write normalized fields back, which is a change to the
        # file; from then on the file is what the lookup sees on every fire.
        KiroCrewConfig.load()
        KiroCrewConfig.load()

    @staticmethod
    def _count_rebuilds(monkeypatch) -> list[int]:
        """Count full config rebuilds, leaving the real ``load`` bound (the memo only
        answers for the real loader; a replaced one is called every time)."""
        from kiro_crew.config.loader import KiroCrewConfig

        rebuilds: list[int] = []
        real = KiroCrewConfig._load_resolved.__func__

        def counting(cls):
            rebuilds.append(1)
            return real(cls)

        monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
        return rebuilds

    def test_an_unchanged_config_is_rebuilt_once_and_an_edit_is_seen(self, home, monkeypatch):
        self._write_bots(home.path, ray=_BOT_ID)
        member_sessions.note_crewmate_worker_session(_WORKER, _BOT_ID)
        hook = _hook(scope_bot=_BOT_ID)
        rebuilds = self._count_rebuilds(monkeypatch)
        assert [hook_scope.hook_in_scope(hook, session_key=_WORKER) for _ in range(5)] == [True] * 5
        assert len(rebuilds) == 1
        # The bot now has another id: the next fire rebuilds the config and misses.
        self._write_bots(home.path, ray=_OTHER_ID)
        rebuilds.clear()
        assert not hook_scope.hook_in_scope(hook, session_key=_WORKER)
        assert len(rebuilds) == 1

    def test_a_record_written_after_the_first_lookup_is_still_seen(self, home, monkeypatch):
        self._write_bots(home.path, ray=_BOT_ID)
        hook = _hook(scope_bot=_BOT_ID)
        rebuilds = self._count_rebuilds(monkeypatch)
        assert not hook_scope.hook_in_scope(hook, session_key=_DELEGATE)
        assert not hook_scope.hook_in_scope(hook, session_key=_WORKER)
        home.records[_DELEGATE] = _BOT_ID
        member_sessions.note_crewmate_worker_session(_WORKER, _BOT_ID)
        assert hook_scope.hook_in_scope(hook, session_key=_DELEGATE)
        assert hook_scope.hook_in_scope(hook, session_key=_WORKER)
        assert len(rebuilds) == 1
