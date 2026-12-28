"""A completion the gateway injects into a channel or cron parent triggers no skill.

``_inject_subagent_into_channel_parent`` (a Slack, Telegram or Discord parent
with no dashboard tab) and ``_finish_subagent_cron_or_notify`` (a ``cron:``
parent) build the parent's turn from the completion announcement. That text
repeats the sub-agent's task and result: the parent's own work coming back, not
a person's request. The dashboard runner already passes ``""`` for a completion;
without it here, the matcher read the announcement like a message and injected
full skill bodies on every completion.

Each test drives the real route with ``run_in_embed_pool`` swapped for a
recorder, then renders the recorded call through a real builder with a skill
the announcement's words trigger, so the assertion is on the assembled prompt.

The channel route's turn also runs in the parent's thread, so it keeps that
thread's memory mode: a Temporary thread reads no memory (``blocks_reads``),
from the tracker or, after a restart, from the durable row alone. An Incognito
or ordinary thread still reads. The last test renders both answers through a
real builder holding a stored preference.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.slack.gateway as gw
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.messaging import privacy_mode
from kiro_crew.session_map import SessionMap
from kiro_crew.skills import SkillsLoader
from kiro_crew.subagent import SubagentInfo

pytestmark = pytest.mark.usefixtures("close_skills_loaders")

#: The skill body; its presence in the prompt means the skill was selected.
_BODY = "RELEASE CHECKLIST: tag, build, publish."
#: A trigger the announcement below carries.
_TRIGGER = "release checklist"
_ANNOUNCE = "[Subagent completion event] child-1 finished: ran the release checklist."
#: A stored preference; its presence in the prompt means memory was read.
_PREFERENCE = "Owner prefers terse release notes."
#: One channel parent per delivery path: Slack's own posting, the transport ladder.
_CHANNEL_KEYS = ["slack:1700000000.000100", "telegram:chat-1"]

#: Ceiling for a wait that only fails on a hang, so a regression fails by name.
_HANG_CEILING_S = 30


class _Recorder:
    """Stands in for ``run_in_embed_pool``: keeps the ``build_message`` call."""

    def __init__(self) -> None:
        self.args: tuple[Any, ...] = ()
        self.kwargs: dict[str, Any] = {}

    async def __call__(self, _fn: Any, *args: Any, **kwargs: Any) -> tuple[str, None]:
        self.args, self.kwargs = args, kwargs
        return "MSG", None


def _gateway() -> Any:
    gateway = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(MagicMock(), False, True))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.cancel_current = AsyncMock()
    gateway.sessions = sessions
    # A namespace, not a mock: the store resolver reads attributes a mock would
    # invent. ``build_message`` itself is reached through the recorder.
    gateway.ctx_builder = SimpleNamespace(hooks=object(), build_message=None)
    gateway.conv_log = None
    gateway.dashboard_state = None
    gateway.slack = None
    gateway._owner_id = ""
    gateway._cron_injecting = {}
    gateway.cron_svc = None
    gateway.subagent_mgr = MagicMock()
    gateway.subagent_mgr.running = []
    gateway.subagent_mgr.queued_count_for_async = AsyncMock(return_value=0)
    gateway._channel_reply_link = MagicMock(return_value=None)
    gateway._deliver_channel_reply = AsyncMock()
    gateway._inject_with_retry = AsyncMock(return_value="reply")
    return gateway


async def _route_call(
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    key: str = "telegram:chat-1",
    session_map: SessionMap | None = None,
) -> _Recorder:
    recorder = _Recorder()
    monkeypatch.setattr(gw, "run_in_embed_pool", recorder)
    gateway = _gateway()
    gateway.sessions._session_map = session_map
    key = "cron:job-1" if route == "cron" else key
    info = SubagentInfo(id="child-1", task="run the release", parent_session_key=key)
    info.result = "done"
    info.done = True
    if route == "cron":
        # A sibling still running keeps the route's after-injection session
        # reset out of this test.
        gateway.subagent_mgr.running = [
            SubagentInfo(id="child-2", task="more", parent_session_key=key)
        ]
        inject = gateway._finish_subagent_cron_or_notify
    else:
        inject = gateway._inject_subagent_into_channel_parent
    with patch("kiro_crew.slack.gateway._MAX_INJECT_ATTEMPTS", 1):
        await asyncio.wait_for(
            inject(
                info,
                announce=_ANNOUNCE,
                body="b",
                title="t",
                parent_key=key,
                carried=(info.id,),
            ),
            _HANG_CEILING_S,
        )
    assert recorder.args, "build_message was never reached"
    return recorder


def _builder(tmp_path: Path) -> ContextBuilder:
    skills = tmp_path / "skills"
    target = skills / "release"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text(
        f"---\nname: release\ndescription: Cut a release\ntriggers: {_TRIGGER}\n---\n{_BODY}\n",
        encoding="utf-8",
    )
    # The matcher is off at the shipped cap of 0; this case is about what it
    # matches once an operator turns it on.
    loader = SkillsLoader(
        skills_path=skills,
        install_builtins=False,
        config=KiroCrewConfig(skills=SkillsConfig(max_triggered=3)),
    )
    return ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"), skills=loader)


def _render(builder: ContextBuilder, text: str, trigger_text: str | None) -> str:
    rendered, _ = builder.build_message(text, False, None, skill_trigger_text=trigger_text)
    return rendered


def test_the_announcement_alone_would_trigger_the_skill(tmp_path):
    # The cases below are meaningful only while matching the announcement
    # itself selects the skill.
    assert _BODY in _render(_builder(tmp_path), _ANNOUNCE, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["channel", "cron"])
async def test_completion_injection_triggers_no_skill(monkeypatch, tmp_path, route):
    call = await _route_call(monkeypatch, route)
    assert call.args[0] == _ANNOUNCE
    assert call.kwargs.get("skill_trigger_text") == ""
    rendered = _render(_builder(tmp_path), call.args[0], call.kwargs.get("skill_trigger_text"))
    assert _BODY not in rendered


@pytest.fixture(name="trackers")
def trackers_fixture():
    """The privacy trackers are process globals: empty before and after."""
    privacy_mode.reset()
    yield
    privacy_mode.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _CHANNEL_KEYS)
async def test_completion_in_a_temporary_thread_blocks_memory_reads(monkeypatch, trackers, key):
    privacy_mode.mark_temporary(key)
    call = await _route_call(monkeypatch, "channel", key)
    assert call.args[2] == key
    assert call.kwargs.get("blocks_reads") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _CHANNEL_KEYS)
async def test_completion_after_a_restart_reads_the_durable_temporary_row(
    monkeypatch, tmp_path, trackers, key
):
    # The restart: the map row says Temporary and the trackers start empty.
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map._KIRO_SESSIONS_DIR", tmp_path / "kiro")
    session_map = SessionMap()
    session_map.set_flag(key, privacy_mode.MODE_TEMPORARY, True)
    flush = getattr(session_map, "_flush_task", None)
    if flush is not None:
        flush.cancel()
    session_map.flush()
    assert privacy_mode.is_temporary(key) is False, "premise: nothing restored it yet"

    call = await _route_call(monkeypatch, "channel", key, session_map)

    assert call.kwargs.get("blocks_reads") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _CHANNEL_KEYS)
async def test_completion_in_an_incognito_thread_still_reads_memory(monkeypatch, trackers, key):
    # Incognito refuses writes and keeps reads; only Temporary blocks them.
    privacy_mode.mark_incognito(key)
    call = await _route_call(monkeypatch, "channel", key)
    assert not call.kwargs.get("blocks_reads")


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _CHANNEL_KEYS)
async def test_completion_in_an_ordinary_thread_is_built_as_before(monkeypatch, trackers, key):
    call = await _route_call(monkeypatch, "channel", key)
    assert call.args[0] == _ANNOUNCE
    assert call.args[2] == key
    # Falsy is the builder's own default, so the prompt is the one built before.
    assert not call.kwargs.get("blocks_reads")
    assert sorted(set(call.kwargs) - {"blocks_reads"}) == [
        "context_provider",
        "memory_store",
        "provider_type",
        "resumed",
        "skill_trigger_text",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("temporary", [True, False])
async def test_a_temporary_completion_prompt_holds_no_stored_memory(
    monkeypatch, tmp_path, trackers, temporary
):
    key = _CHANNEL_KEYS[0]
    if temporary:
        privacy_mode.mark_temporary(key)
    call = await _route_call(monkeypatch, "channel", key)
    builder = _builder(tmp_path)
    builder.memory.init()
    builder.memory.write_preferences(_PREFERENCE)
    # A fresh parent session: the turn that would carry stored memory.
    rendered, _ = builder.build_message(call.args[0], True, None, **call.kwargs)
    assert (_PREFERENCE in rendered) is not temporary
