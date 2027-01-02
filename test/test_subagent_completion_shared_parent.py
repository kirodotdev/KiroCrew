"""A completion that starts a group's session anew builds it as the group's channel does.

A Webex space, a Feishu group and the owner's side of a WhatsApp group are one session
for every member, and a channel guest's session answers someone who is not the owner
(``is_shared_session_key``). Their channel builds every turn with ``minimal_context``.
``_inject_subagent_into_channel_parent`` runs a turn on such a session without its
channel's dispatcher. When its claim starts the session anew, the turn it builds is the
session's start, so it is built minimal too: the owner's skills index, workspace block and
steering stay out of a conversation that others read.

A live session's build, and every build for a parent that only the owner reads, carries
the keywords it always carried.

Each test drives the real route with ``run_in_embed_pool`` swapped for a recorder. Two
render the recorded call through a real builder whose owner keeps one skill. The last
ones pin which key decides, and the note a retry is sent after a timed-out attempt.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.slack.gateway as gw
from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT
from kiro_crew.messaging.link import CHAT_TYPE_FORUM, build_dm_session_key
from kiro_crew.skills import SkillsLoader
from kiro_crew.subagent import SubagentInfo

pytestmark = pytest.mark.usefixtures("close_skills_loaders")

_ANNOUNCE = "[Subagent completion event] child-1 finished: looked up the visit."
#: The owner's skill; its description in a prompt means the skills index was sent.
_SKILL = "Owner keeps visit notes here."
#: Ceiling for a wait that only fails on a hang, so a regression fails by name.
_HANG_CEILING_S = 30

#: Conversations that others read: the channel builds each of their turns minimal.
_SHARED = {
    "a Webex space": build_dm_session_key(
        "webex", "kirocrew", "space:R1", chat_type=CHAT_TYPE_FORUM
    ),
    "a Feishu group": build_dm_session_key("feishu", "kirocrew", "oc_1", chat_type=CHAT_TYPE_FORUM),
    "a WhatsApp group": build_dm_session_key(
        "whatsapp", "kirocrew", "1203630@g.us", chat_type=CHAT_TYPE_FORUM
    ),
    "a WeCom guest": build_dm_session_key("wecom", TOOLLESS_TURN_AGENT, "visitor"),
}
#: Conversations only the owner reads, or whose channel carries the owner's context.
_OWNERS = {
    "a Webex direct message": build_dm_session_key("webex", "kirocrew", "joe@example.com"),
    "a Feishu direct message": build_dm_session_key("feishu", "kirocrew", "ou_1"),
    "a Telegram forum topic": build_dm_session_key(
        "telegram", "kirocrew", "-100123:7", chat_type=CHAT_TYPE_FORUM
    ),
    "a Discord thread": build_dm_session_key("discord", "kirocrew", "T1", chat_type="group"),
    "a Slack thread": "slack:1700000000.000100",
    "a dashboard chat": "dashboard:chat-1-1700000000",
}
#: The claim's ``(is_new, resumed)``.
_STARTED_ANEW = {"fresh": (True, False), "resumed": (True, True)}
_LIVE = (False, False)


class _Recorder:
    """Stands in for ``run_in_embed_pool``: keeps each ``build_message`` call."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def __call__(self, _fn: Any, *args: Any, **kwargs: Any) -> tuple[str, None]:
        self.calls.append((args, kwargs))
        return "MSG", None


def _gateway(claim: tuple[bool, bool]) -> Any:
    gateway = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(MagicMock(), *claim))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.cancel_current = AsyncMock()
    sessions._session_map = None
    gateway.sessions = sessions
    # A namespace, not a mock: the store resolver reads attributes a mock would
    # invent. ``build_message`` itself is reached through the recorder.
    gateway.ctx_builder = SimpleNamespace(hooks=object(), build_message=None)
    gateway.conv_log = None
    gateway.dashboard_state = None
    gateway.slack = None
    gateway._owner_id = ""
    gateway.subagent_mgr = MagicMock()
    gateway.subagent_mgr.running = []
    gateway._channel_reply_link = MagicMock(return_value=None)
    gateway._deliver_channel_reply = AsyncMock()
    gateway._inject_with_retry = AsyncMock(return_value="reply")
    return gateway


def _result(key: str) -> SubagentInfo:
    info = SubagentInfo(id="child-1", task="look up the visit", parent_session_key=key)
    info.result = "done"
    info.done = True
    return info


async def _build_call(
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    claim: tuple[bool, bool],
    *,
    record_key: str | None = None,
) -> tuple[tuple[Any, ...], dict[str, Any], Any]:
    """The ``build_message`` call the route makes for *key* on *claim*, and the gateway.

    *record_key* is the parent the result's own record names, when it is another one.
    """
    recorder = _Recorder()
    monkeypatch.setattr(gw, "run_in_embed_pool", recorder)
    gateway = _gateway(claim)
    info = _result(record_key or key)
    with patch("kiro_crew.slack.gateway._MAX_INJECT_ATTEMPTS", 1):
        await asyncio.wait_for(
            gateway._inject_subagent_into_channel_parent(
                info, announce=_ANNOUNCE, body="b", title="t", parent_key=key, carried=(info.id,)
            ),
            _HANG_CEILING_S,
        )
    assert len(recorder.calls) == 1, "the route builds the completion's turn once"
    args, kwargs = recorder.calls[0]
    assert args == (_ANNOUNCE, claim[0], key)
    return args, kwargs, gateway


def _builder(tmp_path) -> ContextBuilder:
    skill = tmp_path / "skills" / "visit-notes"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: visit-notes\ndescription: {_SKILL}\n---\nbody\n", encoding="utf-8"
    )
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


def _render(tmp_path, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    # The recorded provider is a mock; the builder takes none, as for a turn built
    # before a provider answers.
    rendered, _ = _builder(tmp_path).build_message(*args, **{**kwargs, "context_provider": None})
    return rendered


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", list(_STARTED_ANEW))
@pytest.mark.parametrize("parent", list(_SHARED))
async def test_a_shared_session_started_anew_is_built_minimal(monkeypatch, parent, claim):
    _, kwargs, gateway = await _build_call(monkeypatch, _SHARED[parent], _STARTED_ANEW[claim])
    assert kwargs.get("minimal_context") is True
    # The turn still runs, and its reply is still the route's to deliver.
    gateway._inject_with_retry.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", list(_SHARED))
async def test_a_live_shared_session_is_built_as_every_live_session(monkeypatch, parent):
    _, kwargs, _ = await _build_call(monkeypatch, _SHARED[parent], _LIVE)
    assert "minimal_context" not in kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", [*_STARTED_ANEW.values(), _LIVE], ids=[*_STARTED_ANEW, "live"])
@pytest.mark.parametrize("parent", list(_OWNERS))
async def test_a_parent_that_is_not_a_shared_session_keeps_its_build(monkeypatch, parent, claim):
    _, kwargs, _ = await _build_call(monkeypatch, _OWNERS[parent], claim)
    assert "minimal_context" not in kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", list(_SHARED))
async def test_the_owners_skills_stay_out_of_a_shared_session_started_anew(
    monkeypatch, tmp_path, parent
):
    args, kwargs, _ = await _build_call(monkeypatch, _SHARED[parent], _STARTED_ANEW["fresh"])
    prompt = _render(tmp_path, args, kwargs)
    assert _ANNOUNCE in prompt
    assert _SKILL not in prompt
    assert "[Skills:]" not in prompt and "[WORKSPACE IDENTITY]" not in prompt


@pytest.mark.asyncio
async def test_the_owners_own_conversation_started_anew_still_gets_the_skills(
    monkeypatch, tmp_path
):
    # The control: the same build for a parent only the owner reads carries the index.
    args, kwargs, _ = await _build_call(
        monkeypatch, _OWNERS["a Webex direct message"], _STARTED_ANEW["fresh"]
    )
    assert _SKILL in _render(tmp_path, args, kwargs)


@pytest.mark.asyncio
async def test_the_session_the_route_claims_decides_not_the_results_own_record(monkeypatch):
    # The turn runs on ``parent_key``'s session, whatever parent the record names.
    shared, owners = _SHARED["a Webex space"], _OWNERS["a Webex direct message"]
    _, kwargs, _ = await _build_call(monkeypatch, shared, _STARTED_ANEW["fresh"], record_key=owners)
    assert kwargs.get("minimal_context") is True
    _, kwargs, _ = await _build_call(monkeypatch, owners, _STARTED_ANEW["fresh"], record_key=shared)
    assert "minimal_context" not in kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "retry_claim", "keywords"),
    [
        pytest.param(_SHARED["a Webex space"], (True, False), [True] * 3, id="a Webex space"),
        pytest.param(_SHARED["a WeCom guest"], (True, False), [True] * 3, id="a WeCom guest"),
        pytest.param(
            _OWNERS["a Webex direct message"],
            (True, False),
            [None] * 3,
            id="a Webex direct message",
        ),
        pytest.param(
            _SHARED["a Webex space"],
            _LIVE,
            [True, None, None],
            id="a Webex space whose retry claims a live session",
        ),
    ],
)
async def test_the_note_after_a_timed_out_attempt_is_built_like_the_retrys_result(
    monkeypatch, key, retry_claim, keywords
):
    """A timed-out attempt whose prompt was written is followed by a short note to the same
    backend session. When the retry's claim is a new session too, its two builds, the result
    and the note, are that session's start as well. A retry that claims a live session
    builds both as every live session's turn."""
    recorder = _Recorder()
    monkeypatch.setattr(gw, "run_in_embed_pool", recorder)
    gateway = _gateway(_STARTED_ANEW["fresh"])
    backend = SimpleNamespace(prompts_written=0, session_id="sess-a")
    gateway.sessions.get_or_create = AsyncMock(
        side_effect=[(backend, True, False), (backend, *retry_claim)]
    )
    never = asyncio.Event()
    attempts = 0

    async def inject(_info: Any, client: Any, _msg: str, *_args: Any, **_kwargs: Any) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            # The prompt reached the backend; the patched injection timeout ends the wait.
            client.prompts_written += 1
            await never.wait()
        return "reply"

    gateway._inject_with_retry = inject
    with (
        patch("kiro_crew.slack.gateway._MAX_INJECT_ATTEMPTS", 2),
        patch("kiro_crew.slack.gateway.INJECTION_TIMEOUT", 0.05),
    ):
        await asyncio.wait_for(
            gateway._inject_subagent_into_channel_parent(
                _result(key),
                announce=_ANNOUNCE,
                body="b",
                title="t",
                parent_key=key,
                carried=("child-1",),
            ),
            _HANG_CEILING_S,
        )
    texts = [args[0] for args, _ in recorder.calls]
    assert [text == _ANNOUNCE for text in texts] == [True, True, False]
    assert "Continue from it" in texts[2]
    assert [kwargs.get("minimal_context") for _, kwargs in recorder.calls] == keywords
