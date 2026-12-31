"""``ctx.members.create(..., agent=...)`` (seam level 63): a Bot on one of the app's own agents.

What is pinned: the Bot is made as every Bot is, on its own file, and
then given the agent's abilities through the Bot editor's Add abilities, so the binding never
names the agent and the startup crewmate move finds nothing to move. Only the app's own
agent is taken (``<app>--<name>.json`` in the user agents folder); any other is refused
before a Bot is made. An add the worker kit refuses, an add that would grant anything (an
approval, or a tool setting that lets a tool run without a prompt) and an add that raised
each leave no Bot behind, with one Security Event Log row naming the app, and the add's own
row names the app, not the owner. The add is made only on the Bot the create made, and a
cancellation waits for it.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from test_app_members_sdk import (  # noqa: F401 - the shared fixtures, by their names
    _BOUND,
    APP,
    OTHER_APP,
    _denials,
    _made,
    _Manager,
    _refused,
    _roster,
    _run,
    _sdk,
    granted_fixture,
    isolated_home_fixture,
    rows_fixture,
)

from kiro_crew import mate_config_migration, mate_worker_kit
from kiro_crew.apps import app_members_agent
from kiro_crew.apps import app_members_sdk as members_sdk
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.mate_config import has_mate_config, mate_config_path
from kiro_crew.mate_worker_kit import WorkerKitError

#: The app's own agent, as the app bridge writes it: ``<app>--<name>.json``.
AGENT = f"{APP}-scout"
_SCOUT = {
    "name": AGENT,
    "description": "Finds concrete fixes.",
    "prompt": "You are the Scout. Return one concrete fix per answer.",
    "tools": ["fs_read", "grep", "glob"],
    "allowedTools": [],
}


def _write_agent(filename: str, spec: dict[str, Any]) -> None:
    agents = kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    (agents / filename).write_text(json.dumps(spec), encoding="utf-8")


@pytest.fixture()
def own_agent() -> str:
    """The app's own Scout agent, written where the app bridge writes it."""
    _write_agent(f"{APP}--{AGENT}.json", _SCOUT)
    return AGENT


def _create_on(agent: str, *, name: str = "Scout", sessions: Any = None) -> Any:
    return _run(_sdk(manager_=sessions).create(name, description="finds work", agent=agent))


def _bot_file(name: str) -> dict[str, Any]:
    return json.loads(mate_config_path(name).read_text(encoding="utf-8"))


# ── the signature ───────────────────────────────────────────────────────────


def test_only_the_create_names_an_agent_and_no_method_names_an_app() -> None:
    import inspect

    create = inspect.signature(members_sdk.AppMembersSDK.create).parameters
    assert create["agent"].kind is inspect.Parameter.KEYWORD_ONLY
    assert create["agent"].default == ""
    assert "template" not in create


# ── a Bot on the app's own agent ────────────────────────────────────────────


def test_a_bot_made_on_the_apps_own_agent_carries_its_abilities_on_its_own_file(
    granted, rows, own_agent
) -> None:
    member = _create_on(own_agent)
    record = _roster()[member.name]
    assert record.source == APP
    # The Bot is on its own file, never bound to the agent: the binding names the Bot.
    assert record.kiro_agent == member.name and has_mate_config(member.name)
    spec = _bot_file(member.name)
    # The agent's directions fill the Bot's one directions slot, which its worker appends.
    assert spec["prompt"] == _SCOUT["prompt"]
    allowed = [r for r in rows if r["operation"] == "app_member_create"]
    assert [r["outcome"] for r in allowed] == ["allowed"]
    assert f"agent={AGENT!r}" in allowed[0]["resources"]
    # The add's own row names the app, not the owner.
    kit = [r for r in rows if r["operation"] == "member_worker_kit.add"]
    assert [(r["caller"], r["source"], r["resources"]) for r in kit] == [
        (f"app:{APP}", "app_context", member.name)
    ]


def test_the_crewmate_move_finds_nothing_to_move_for_a_bot_on_an_agent(granted, own_agent) -> None:
    member = _create_on(own_agent)
    candidates = mate_config_migration._candidates(KiroCrewConfig.load())
    assert member.name not in candidates


def test_a_bot_made_without_an_agent_reads_none(granted, rows, own_agent) -> None:
    member = _run(_sdk().create("Scout", description="finds work"))
    assert "prompt" not in _bot_file(member.name) or not _bot_file(member.name)["prompt"]
    assert not [r for r in rows if r["operation"] == "member_worker_kit.add"]


# ── only the app's own agent ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "filename, agent",
    [
        # A person's agent in the user agents folder.
        ("helper.json", "helper"),
        # Another app's agent, under that app's prefix.
        (f"{OTHER_APP}--{OTHER_APP}-scout.json", f"{OTHER_APP}-scout"),
        # This app's prefix on a file that declares another agent's name.
        (f"{APP}--something-else.json", AGENT),
    ],
)
def test_an_agent_that_is_not_the_apps_own_makes_no_bot(granted, rows, filename, agent) -> None:
    _write_agent(filename, {**_SCOUT, "name": agent})
    assert _refused(_sdk().create("Scout", agent=agent)) == members_sdk.NOT_OWN_AGENT
    assert _made() == set()
    assert _denials(rows, "app_member_create") == [members_sdk.NOT_OWN_AGENT]


@pytest.mark.parametrize("agent", [f" {AGENT}", f"{AGENT} ", "no-such-agent", 7, None])
def test_a_padded_unknown_or_non_text_agent_makes_no_bot(granted, rows, own_agent, agent) -> None:
    assert _refused(_sdk().create("Scout", agent=agent)) == members_sdk.NOT_OWN_AGENT
    assert _made() == set()


def test_the_grant_is_read_before_the_agent(granted, rows, own_agent) -> None:
    granted["declares"] = False
    assert _refused(_sdk().create("Scout", agent=own_agent)) == members_sdk.NOT_DECLARED
    assert _made() == set()


# ── all or nothing ──────────────────────────────────────────────────────────


def test_an_add_that_would_grant_anything_leaves_no_bot(
    granted, rows, own_agent, monkeypatch
) -> None:
    applied: list[str] = []
    monkeypatch.setattr(app_members_agent, "_grants_added", lambda before, after, base: ["@x/y"])
    monkeypatch.setattr(
        mate_worker_kit, "apply_reporting", lambda member, body, **kw: applied.append(member)
    )
    assert _refused(_sdk().create("Scout", agent=own_agent)) == members_sdk.AGENT_UNCARRIED
    assert applied == []
    assert _made() == set()
    denied = [r for r in rows if r["operation"] == "app_member_create" and r["outcome"] == "denied"]
    assert [r["error"] for r in denied] == [members_sdk.AGENT_UNCARRIED]
    assert f"{app_members_agent.RUNS_UNASKED}: @x/y" in denied[0]["resources"]


@pytest.mark.parametrize(
    "before, after, granted_names",
    [
        # An approval on a tool the Bot already selects: not a new tool, still a grant.
        (
            {"tools": ["@notes/write"]},
            {"tools": ["@notes/write"], "allowedTools": ["@notes/write"]},
            ["@notes/write"],
        ),
        # A server's own auto-approve.
        (
            {"mcpServers": {"notes": {"command": "n"}}},
            {"mcpServers": {"notes": {"command": "n", "autoApprove": ["write"]}}},
            ["@notes/write"],
        ),
        # A tool setting that only grants.
        (
            {},
            {"toolsSettings": {"shell": {"autoAllowReadonly": True}}},
            ["toolsSettings.shell.autoAllowReadonly"],
        ),
        # A command grant on a built-in tool, next to a limit on the same tool.
        (
            {"toolsSettings": {"execute_bash": {"deniedCommands": ["rm"]}}},
            {
                "toolsSettings": {
                    "execute_bash": {
                        "deniedCommands": ["rm"],
                        "allowedCommands": ["^touch role-marker$"],
                    }
                }
            },
            ["toolsSettings.execute_bash.allowedCommands"],
        ),
        # A disabled switch and empty grant lists grant nothing, on any tool name.
        (
            {},
            {
                "toolsSettings": {
                    "shell": {"denyByDefault": True, "autoAllowReadonly": False},
                    "execute_bash": {"allowedCommands": []},
                    "fs_write": {"allowedPaths": []},
                    "use_aws": {"allowedServices": []},
                    "use_subagent": {"trustedAgents": []},
                }
            },
            [],
        ),
        # A grant list grants only the items the file did not already list.
        (
            {"toolsSettings": {"fs_read": {"allowedPaths": ["/a"]}}},
            {"toolsSettings": {"fs_read": {"allowedPaths": ["/a"]}}},
            [],
        ),
        (
            {"toolsSettings": {"fs_read": {"allowedPaths": ["/a"]}}},
            {"toolsSettings": {"fs_read": {"allowedPaths": ["/a", "/b"]}}},
            ["toolsSettings.fs_read.allowedPaths"],
        ),
        # Restrictions grant nothing.
        (
            {},
            {"excludedTools": ["fs_write"], "toolsSettings": {"shell": {"deniedCommands": ["rm"]}}},
            [],
        ),
        # A grant the Bot already held is not a new one.
        (
            {"allowedTools": ["@notes/write"]},
            {"allowedTools": ["@notes/write"]},
            [],
        ),
    ],
)
def test_every_grant_the_add_would_write_is_named(before, after, granted_names) -> None:
    assert app_members_agent._grants_added(before, after, None) == granted_names


def test_the_add_is_applied_on_the_plan_it_was_judged_on(granted, own_agent, monkeypatch) -> None:
    judged: list[Any] = []
    real = app_members_agent._grants_added

    def _judge(before: Any, after: Any, base: Any) -> list[str]:
        judged.append(mate_worker_kit._plan_revision(before, after))
        return real(before, after, base)

    sent: list[str] = []
    real_apply = mate_worker_kit.apply_reporting

    def _apply(member: str, body: Any, **kwargs: Any) -> Any:
        sent.append(body["revision"])
        return real_apply(member, body, **kwargs)

    monkeypatch.setattr(app_members_agent, "_grants_added", _judge)
    monkeypatch.setattr(mate_worker_kit, "apply_reporting", _apply)
    _create_on(own_agent)
    assert sent == judged and len(sent) == 1


def test_an_add_the_worker_kit_refuses_leaves_no_bot_and_names_the_field(
    granted, rows, own_agent, monkeypatch
) -> None:
    def _refuse(member: str, body: Any, **kwargs: Any) -> Any:
        raise WorkerKitError("template_restrictions_uncarried", detail="hooks")

    monkeypatch.setattr(mate_worker_kit, "apply_reporting", _refuse)
    with pytest.raises(members_sdk.AppMemberRefused) as caught:
        _run(_sdk().create("Scout", agent=own_agent))
    assert caught.value.code == members_sdk.AGENT_UNCARRIED
    assert "hooks" in str(caught.value)
    assert _made() == set()
    denied = [r for r in rows if r["operation"] == "app_member_create" and r["outcome"] == "denied"]
    assert len(denied) == 1 and "template_restrictions_uncarried: hooks" in denied[0]["resources"]


def test_an_add_that_raised_leaves_no_bot_and_is_recorded_as_failed(
    granted, rows, own_agent, monkeypatch
) -> None:
    def _broken(member: str, body: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(mate_worker_kit, "_plan", _broken)
    assert _refused(_sdk().create("Scout", agent=own_agent)) == members_sdk.WRITE_FAILED
    assert _made() == set()
    outcomes = [(r["outcome"], r["error"]) for r in rows if r["operation"] == "app_member_create"]
    assert outcomes == [("failed", members_sdk.WRITE_FAILED)]


def test_the_undo_does_not_ask_the_grant_again(granted, rows, own_agent, monkeypatch) -> None:
    # A grant the owner revoked while the add ran must not keep the half-made Bot.
    def _revoke_then_refuse(member: str, body: Any) -> Any:
        granted["enabled"] = False
        raise WorkerKitError("template_unreadable")

    monkeypatch.setattr(mate_worker_kit, "_plan", _revoke_then_refuse)
    assert _refused(_sdk().create("Scout", agent=own_agent)) == members_sdk.AGENT_UNCARRIED
    assert _made() == set()


@pytest.mark.parametrize("outcome", ["default_agent", "identity_changed"])
def test_an_undo_that_deletes_nothing_is_logged_with_the_member_id(
    granted, own_agent, monkeypatch, caplog, outcome
) -> None:
    from kiro_crew.dashboard.handlers import agents as agents_mod

    def _refuse(member: str, body: Any) -> Any:
        raise WorkerKitError("template_unreadable")

    asked: list[str] = []

    async def _kept(state: Any, name: str, **kwargs: Any) -> str:
        asked.append(kwargs["expected_member_id"])
        return outcome

    monkeypatch.setattr(mate_worker_kit, "_plan", _refuse)
    monkeypatch.setattr(agents_mod, "_delete_crew_member", _kept)
    caplog.set_level("WARNING", logger=members_sdk.__name__)
    assert _refused(_sdk().create("Scout", agent=own_agent)) == members_sdk.AGENT_UNCARRIED
    # Asked once: the undo is not retried.
    assert len(asked) == 1
    lines = [r.getMessage() for r in caplog.records if "was not deleted" in r.getMessage()]
    assert lines == [f"app {APP}: Bot {asked[0]} was not deleted: {outcome}"]


def test_an_undo_that_deletes_the_bot_logs_no_warning(
    granted, own_agent, monkeypatch, caplog
) -> None:
    def _refuse(member: str, body: Any) -> Any:
        raise WorkerKitError("template_unreadable")

    monkeypatch.setattr(mate_worker_kit, "_plan", _refuse)
    caplog.set_level("WARNING", logger=members_sdk.__name__)
    assert _refused(_sdk().create("Scout", agent=own_agent)) == members_sdk.AGENT_UNCARRIED
    assert _made() == set()
    assert [r for r in caplog.records if "was not deleted" in r.getMessage()] == []


def test_an_undone_create_rebuilds_the_session_defaults(granted, own_agent, monkeypatch) -> None:
    def _refuse(member: str, body: Any) -> Any:
        raise WorkerKitError("template_unreadable")

    monkeypatch.setattr(mate_worker_kit, "_plan", _refuse)
    sessions = _Manager()
    with pytest.raises(members_sdk.AppMemberRefused):
        _create_on(own_agent, sessions=sessions)
    assert sessions.events.count(("refresh_defaults",)) == 1


def test_ownership_is_asked_again_where_the_agent_is_read(
    granted, rows, own_agent, monkeypatch
) -> None:
    # The agent stopped being the app's own between the first check and the add.
    asked: list[str] = []
    real = app_members_agent.is_own_agent

    def _own(app: str, agent: object) -> bool:
        asked.append(str(agent))
        return real(app, agent) if len(asked) == 1 else False

    monkeypatch.setattr(app_members_agent, "is_own_agent", _own)
    assert _refused(_sdk().create("Scout", agent=own_agent)) == members_sdk.NOT_OWN_AGENT
    assert asked == [AGENT, AGENT]
    assert _made() == set()


# ── the Bot the create made, and only it ────────────────────────────────────


def test_the_add_asks_again_that_the_row_is_the_bot_this_create_made(
    granted, rows, own_agent, monkeypatch
) -> None:
    applied: list[str] = []
    monkeypatch.setattr(app_members_agent, "_still_the_apps", lambda app, member, member_id: False)
    monkeypatch.setattr(
        mate_worker_kit, "apply_reporting", lambda member, body, **kw: applied.append(member)
    )
    assert _refused(_sdk().create("Scout", agent=own_agent)) == members_sdk.WRITE_FAILED
    assert applied == []
    assert _made() == set()
    denied = [r for r in rows if r["operation"] == "app_member_create" and r["outcome"] == "denied"]
    assert app_members_agent.MEMBER_CHANGED in denied[0]["resources"]


def test_a_row_is_the_apps_bot_only_by_its_id_and_the_app(granted, own_agent) -> None:
    member = _run(_sdk().create("Scout", description="finds work"))
    assert app_members_agent._still_the_apps(APP, member.name, member.member_id)
    assert not app_members_agent._still_the_apps(APP, member.name, "another-id")
    assert not app_members_agent._still_the_apps(OTHER_APP, member.name, member.member_id)
    assert not app_members_agent._still_the_apps(APP, "no-such-bot", member.member_id)


# ── a create cut off ────────────────────────────────────────────────────────


def test_a_create_cancelled_while_it_makes_the_bot_still_gives_it_its_agent(
    granted, rows, own_agent, monkeypatch
) -> None:
    real = members_sdk._create_blocking
    caller: list[asyncio.Task[Any]] = []

    async def _scenario() -> None:
        loop = asyncio.get_running_loop()

        def _make_then_cancel(*args: Any) -> Any:
            made = real(*args)
            # The caller is cancelled once the Bot is published, before the add.
            loop.call_soon_threadsafe(caller[0].cancel)
            return made

        monkeypatch.setattr(members_sdk, "_create_blocking", _make_then_cancel)
        caller.append(asyncio.ensure_future(_sdk().create("Scout", agent=own_agent)))
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(caller[0], _BOUND)

    asyncio.run(_scenario())
    (name,) = _made()
    assert _bot_file(name)["prompt"] == _SCOUT["prompt"]
    outcomes = [r["outcome"] for r in rows if r["operation"] == "app_member_create"]
    assert outcomes == ["allowed"]
