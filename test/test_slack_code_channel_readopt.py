"""A code channel Slack refused, unbound and then adopted again, publishes again.

The real routing, command sync and workspace service over their JSON stores; Slack,
the dashboard and the session are the fakes of ``slack_code_channel_surface_helpers``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from slack_code_channel_surface_helpers import (  # noqa: F401 - fixture by name
    CH,
    _bind,
    _calls,
    env_fixture,
)
from slack_code_channels_helpers import OWNER

from kiro_crew.slack.code_channels import commands, notices, routing, store, surface, tabs
from kiro_crew.slack.code_channels.binding import SessionSpec
from kiro_crew.slack.code_channels.board import model
from kiro_crew.slack.code_channels.models import CodeChannelApiError
from kiro_crew.slack.code_channels.store import Binding
from kiro_crew.slack.code_channels.surface_store import SurfaceStore
from kiro_crew.slack.code_channels.surface_store import set_store as set_surface_store
from kiro_crew.slack.code_channels.surface_store import store as surface_store
from kiro_crew.slack.code_channels.workspace import core, service
from kiro_crew.slack.code_channels.workspace.store import WorkspaceStore
from kiro_crew.testing.wait import default_timeout

SET_COMMANDS = "agents.conversations.setCommands"
SET_VIEW = "agents.conversations.setView"
REFUSED = "not_authorized"


class BarClient:
    """The workspace's Slack client: records each bar, or refuses it with *error*."""

    def __init__(self) -> None:
        self.error = ""
        self.bars: list[Any] = []

    async def set_context_bar(self, _channel: str, items: Any) -> None:
        self.bars.append(items)
        if self.error:
            raise CodeChannelApiError("agents.conversations.setProperties", self.error)


@pytest.fixture
def world(env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:  # noqa: F811
    """*env* with an installed workspace service and a (non-git) project folder."""
    project = tmp_path / "notes"
    project.mkdir()
    monkeypatch.setattr(service, "_gate_open", lambda: True)
    monkeypatch.setattr(routing, "_queue_seed_context", lambda _b, _f: True)

    async def spec(*_a: Any, **_k: Any) -> SessionSpec:
        return SessionSpec(folder_id="", agent="builder", model="", project_dir=str(project))

    monkeypatch.setattr(routing, "resolve_session_spec", spec)
    client = BarClient()

    def restart() -> Any:
        """New stores and a new service over the same files."""
        svc = service.WorkspaceService(
            lambda: client, store=WorkspaceStore(tmp_path / "workspaces.json")
        )
        monkeypatch.setattr(core, "_SERVICE", svc)
        set_surface_store(SurfaceStore(tmp_path / "surface.json"))
        return svc

    restart()
    return SimpleNamespace(env=env, client=client, project=str(project), restart=restart)


def _refuse(world: Any, code: str) -> None:
    world.client.error = code
    world.env.api.responses[SET_COMMANDS] = {"ok": not code, "error": code}


async def _say(env: Any, text: str, ts: str) -> None:
    """One message in the channel, through the inbound gate and the dispatch."""
    event = {"type": "message", "user": OWNER, "channel": CH, "ts": ts, "text": text, "team": "T1"}
    result = await routing.inbound_gate(
        env.orch, event, text=text, sender_id=OWNER, authorized=True, from_trusted_bot=False
    )
    if result.gate is routing.Gate.DIRECTED:
        await routing.dispatch(
            env.orch, result, event=event, clean_text=text, sender_id=OWNER, was_mention=False
        )


async def _publish(binding: Binding) -> None:
    await commands.sync_commands(binding)
    svc = core.service()
    assert svc is not None
    await svc.ensure(binding)


def _codes() -> tuple[str, str]:
    svc = core.service()
    assert svc is not None
    surface, record = surface_store().get(CH), svc.store.get("T1", CH)
    assert surface is not None and record is not None
    return surface.commands_off, record.slack_off


async def _unbind_and_adopt(env: Any) -> Binding:
    env.info(CH, bots=("UOTHERBOT",))
    await _say(env, "still there?", "301.0")
    assert env.store.was_revoked(CH)
    routing.recognition.clear_cache()
    env.info(CH)
    await _say(env, "you are back", "302.0")
    binding = env.store.get_binding(CH)
    assert binding is not None and not env.store.was_revoked(CH)
    return binding


@pytest.mark.parametrize("still_refused", [False, True])
def test_a_channel_adopted_again_asks_slack_once_more(world: Any, still_refused: bool) -> None:
    async def scenario() -> None:
        env = world.env
        first = _bind(env, slot="chat-9-1", project=world.project)
        await _publish(first)  # both landed, so their digests are stored
        _refuse(world, REFUSED)
        surface_store().update(CH, commands_digest="an older set")
        record = core.service().store.get("T1", CH)
        await core.service()._call("set_context_bar", record, [])
        core.service().store.put(record)
        await commands.sync_commands(first)
        assert _codes() == (REFUSED, REFUSED) and len(env.notified) == 1

        if not still_refused:
            _refuse(world, "")
        bars, sent = len(world.client.bars), len(_calls(env, SET_COMMANDS))
        again = await _unbind_and_adopt(env)
        assert again.session_key != first.session_key
        world.restart()
        await _publish(again)
        await _publish(again)  # a refusal is stored, a success is current: not asked twice
        assert len(world.client.bars) == bars + 1
        assert len(_calls(env, SET_COMMANDS)) == sent + 1
        assert _codes() == ((REFUSED, REFUSED) if still_refused else ("", ""))
        assert len(env.notified) == (2 if still_refused else 1)

    asyncio.run(scenario())


def test_a_replacement_session_keeps_the_refusal(world: Any) -> None:
    """Its channel was never unbound, so what Slack said about it still stands."""

    async def scenario() -> None:
        env = world.env
        _refuse(world, REFUSED)
        first = _bind(env, slot="chat-9-1", project=world.project)
        await _publish(first)
        env.state.linked.clear()  # the session was closed in the dashboard
        env.info(CH)
        await _say(env, "go on", "301.0")
        assert env.store.get_binding(CH).session_key != first.session_key
        assert _codes() == (REFUSED, REFUSED)

    asyncio.run(scenario())


def test_a_refresh_begun_before_the_adoption_brings_no_refusal_back(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        _refuse(world, REFUSED)
        first = _bind(world.env, project=world.project)
        await _publish(first)
        svc = core.service()

        async def adopted_meanwhile(_binding: Any) -> None:
            await commands.forget_refusals("T1", CH, required=True)

        monkeypatch.setattr(svc, "_board_for", adopted_meanwhile)
        await svc.refresh(first)
        assert _codes() == ("", "")

    asyncio.run(scenario())


def test_a_takedown_begun_before_the_adoption_brings_no_refusal_back(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        await _publish(_bind(world.env, project=world.project))
        svc = core.service()
        svc.store.put(dataclasses.replace(svc.store.get("T1", CH), diff_workers=True))

        async def refused_late(record: Any) -> bool:
            record.slack_off = REFUSED
            await commands.forget_refusals("T1", CH, required=True)
            return False

        monkeypatch.setattr(svc, "_clear_diff", refused_late)
        await svc._take_down_owed("T1", CH)
        assert _codes() == ("", "")

    asyncio.run(scenario())


def test_a_refusal_met_while_the_session_is_replaced_is_kept(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        first = _bind(world.env, project=world.project)
        svc = core.service()
        await svc.ensure(first, bar=False)
        _refuse(world, REFUSED)

        async def replaced_meanwhile(_binding: Any) -> None:
            await svc.ensure(dataclasses.replace(first, session_key="chat-9-2"), bar=False)

        monkeypatch.setattr(svc, "_board_for", replaced_meanwhile)
        await svc.refresh(first)
        record = svc.store.get("T1", CH)
        assert (record.session_key, record.slack_off) == ("chat-9-2", REFUSED)

    asyncio.run(scenario())


def test_a_refusal_answered_after_the_adoption_uses_up_no_notice(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        first = _bind(world.env, project=world.project)
        svc = core.service()
        await svc.ensure(first, bar=False)
        surface_store().update(CH, notices=(REFUSED,))

        async def refused_late(_channel: str, _items: Any) -> None:
            await commands.forget_refusals("T1", CH, required=True)
            raise CodeChannelApiError("agents.conversations.setProperties", REFUSED)

        monkeypatch.setattr(world.client, "set_context_bar", refused_late)
        await svc.refresh(first)
        assert _codes() == ("", "")
        assert world.env.notified == [] and surface_store().get(CH).notices == ()

    asyncio.run(scenario())


def test_a_refresh_begun_while_the_clear_waits_brings_no_refusal_back(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        _refuse(world, REFUSED)
        first = _bind(world.env, project=world.project)
        await _publish(first)
        svc = core.service()
        lock = svc._lock(f"T1:{CH}")
        await lock.acquire()
        adoption = asyncio.ensure_future(commands.forget_refusals("T1", CH, required=True))
        await asyncio.sleep(0)  # the adoption has begun, and its clear waits for the lock

        async def cleared_meanwhile(_binding: Any) -> None:
            lock.release()
            await asyncio.wait_for(adoption, timeout=default_timeout())

        monkeypatch.setattr(svc, "_board_for", cleared_meanwhile)
        await svc.refresh(first)
        assert _codes() == ("", "")

    asyncio.run(scenario())


def test_a_turns_bar_refused_during_the_adoption_uses_up_no_notice(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        first = _bind(world.env, project=world.project)
        svc = core.service()
        await svc.ensure(first, bar=False)
        surface_store().update(CH, notices=("not_agent_channel",))
        adoptions: list[Any] = []

        async def refused_late(_channel: str, _items: Any) -> None:
            adoption = commands.forget_refusals("T1", CH, required=True)
            adoptions.append(asyncio.ensure_future(adoption))
            await asyncio.sleep(0)  # the adoption has begun
            raise CodeChannelApiError("agents.conversations.setProperties", REFUSED)

        monkeypatch.setattr(world.client, "set_context_bar", refused_late)
        await svc._turn_bar(first)
        await asyncio.wait_for(asyncio.gather(*adoptions), timeout=default_timeout())
        assert len(adoptions) == 1 and _codes() == ("", "")
        assert surface_store().get(CH).notices == ()

    asyncio.run(scenario())


@pytest.mark.parametrize("late", [False, True])
def test_a_pr_tab_refused_before_the_adoption_is_asked_for_again(
    world: Any, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    """No watch tick sees the channel unbound; *late*: Slack answers after the adoption."""

    async def scenario() -> None:
        env = world.env
        tabs.reset_for_tests()
        binding = _bind(env, project=world.project)
        pr = [tabs.PrRef(12, "https://github.com/acme/app/pull/12", "open")]

        async def refused(*_a: Any, **_k: Any) -> None:
            if late:
                await commands.forget_refusals("T1", CH, required=True)
            raise CodeChannelApiError(SET_VIEW, "not_view_owner")

        with monkeypatch.context() as owned, surface.own_pass():
            owned.setattr(tabs.views, "write_view", refused)
            assert await tabs.sync_pr_tabs(binding, pr, own=12) == {}
        if not late:
            await commands.forget_refusals("T1", CH, required=True)
        env.api.responses[SET_VIEW] = {"ok": True, "view_id": "Vpr12"}
        with surface.own_pass():
            assert await tabs.sync_pr_tabs(binding, pr, own=12) == {12: "Vpr12"}

    asyncio.run(scenario())


@pytest.mark.parametrize("tab", ["pr", "workers links"])
def test_a_tab_answer_from_before_the_adoption_costs_the_new_binding_nothing(
    world: Any, monkeypatch: pytest.MonkeyPatch, tab: str
) -> None:
    async def scenario() -> None:
        tabs.reset_for_tests()
        monkeypatch.setattr(tabs, "_clock", lambda: 0.0)
        monkeypatch.setattr(tabs, "_may_write", _admitted)
        binding = _bind(world.env, project=world.project)
        pr = [tabs.PrRef(12, "https://github.com/acme/app/pull/12", "open")]
        row = model.WorkerRow(item_id="it_00000001", title="Fix login", state=model.WORKING)
        answers = ["pr_link_failed"] * 2 if tab == "pr" else ["invalid_blocks", ""]

        async def answered(*_a: Any, **_k: Any) -> None:
            if len(answers) == 2:
                await commands.forget_refusals("T1", CH, required=True)
            if code := answers.pop(0):
                raise CodeChannelApiError(SET_VIEW, code)

        monkeypatch.setattr(tabs.views, "write_view", answered)
        if tab == "pr":
            for _ in range(2):  # the old binding's pass, then the new one's
                with surface.own_pass():
                    await tabs.sync_pr_tabs(binding, pr, own=12)
            assert tabs._held(CH, "pr-12") == tabs._RETRY_FIRST_SECS
        else:
            with surface.own_pass():
                done = await tabs.publish_workers(
                    binding, model.BoardSnapshot(rows=(row,)), link_for=lambda _k: "", code=True
                )
            assert done == "written" and CH not in tabs._links_refused
        assert answers == []

    asyncio.run(scenario())


def test_an_adoption_is_remembered_only_by_the_passes_running(world: Any) -> None:
    async def scenario() -> None:
        before = set(surface._passes)
        with surface.own_pass():
            await commands.forget_refusals("T1", CH, required=True)
            assert surface.adopted_since_pass(CH) and not surface.adopted_since_pass("C0OTHER")
            with surface.own_pass():
                assert not surface.adopted_since_pass(CH)  # begun after the adoption
        # An executor thread holds the context it ran in (and so the pass) until it
        # takes its next item, which can be after the awaiting caller resumed.
        await asyncio.get_running_loop().shutdown_default_executor(timeout=default_timeout())
        gc.collect()
        assert set(surface._passes) <= before
        assert CH not in commands._locks and CH not in notices._locks

    asyncio.run(scenario())


async def _admitted(*_a: Any, **_k: Any) -> bool:
    return True


def _full(*_a: Any, **_k: Any) -> None:
    raise OSError("disk full")


_read_text = Path.read_text


def _views_unreadable(path: Path, *args: Any, **kwargs: Any) -> str:
    if path.name == "workspaces.json":
        raise PermissionError(str(path))
    return _read_text(path, *args, **kwargs)


@pytest.mark.parametrize("evicted", [False, True])
@pytest.mark.parametrize("failing", ["commands", "views", "views unreadable"])
def test_an_adoption_whose_reset_fails_waits_for_the_next_message(
    world: Any, monkeypatch: pytest.MonkeyPatch, failing: str, evicted: bool
) -> None:
    """Bound over a kept refusal, the channel would never have it cleared."""

    async def scenario() -> None:
        env = world.env
        _refuse(world, REFUSED)
        await _publish(_bind(env, slot="chat-9-1", project=world.project))
        _refuse(world, "")
        with monkeypatch.context() as full:
            if evicted:  # the bounded history drops this channel's revocation
                full.setattr(store, "MAX_REVOKED", 0)
            env.store.drop_binding(CH)
        env.info(CH)
        planned: list[Any] = []

        async def plan(_state: Any, spec: Any, **_k: Any) -> Any:
            planned.append(spec)
            return spec

        with monkeypatch.context() as broken:
            broken.setattr(core, "plan_session", plan)
            if failing == "commands":
                broken.setattr(surface_store(), "update", _full)
            elif failing == "views unreadable":
                broken.setattr(Path, "read_text", _views_unreadable)
            else:
                broken.setattr(core.service().store, "put", _full)
            await _say(env, "you are back", "302.0")
            assert env.store.get_binding(CH) is None
            assert env.store.was_revoked(CH) is not evicted
            # No worktree, folder or kickoff either, for a session that never opened.
            assert planned == [] and env.slack.blocks_posts == [] and env.routed == []
            assert [p[1] for p in env.slack.posts] == [routing.UNROUTED_TEXT]

        await _say(env, "try again", "303.0")
        binding = env.store.get_binding(CH)
        assert binding is not None and _codes() == ("", "")
        await _publish(binding)
        assert len(_calls(env, SET_COMMANDS)) == 2 and len(world.client.bars) == 2

    asyncio.run(scenario())


def test_an_unreadable_surface_store_does_not_stop_a_channel_we_just_opened(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(surface_store(), "get", _full)
        await routing._bind_channel(
            world.env.orch,
            channel=CH,
            team_id="T1",
            title="start",
            origin_channel_id="",
            origin_ts="",
            origin_thread_ts="",
            created_by_us=True,
        )
        assert world.env.store.get_binding(CH) is not None

    asyncio.run(scenario())
