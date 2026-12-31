"""The live voice on its route: off for everyone, on for the owner who chose it, and nobody else."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_duplex_voice import (  # noqa: F401
    CHOICE,
    SOCKET,
    _Acme,
    _frame,
    _Gw,
    _Session,
    gateway,
    provider,
)

from kiro_crew import speech_providers
from kiro_crew.computer_use.desktop_agent import voice_choice
from kiro_crew.config import loader_locations
from kiro_crew.dashboard import duplex_voice, live_voice
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.dashboard.handlers import desktop_agent_voice as mod
from kiro_crew.platform.interfaces import Transcript
from kiro_crew.platform.interfaces_conversation import ConversationSetup, Speaking
from kiro_crew.testing.wait import async_wait_until

TALK = f"{SOCKET}?provider=acme-live&converse=1"


class _Talks(_Session):
    """A session of a model that talks by itself."""

    async def tell(self, text: str) -> None: ...

    async def tool_results(self, results: Any) -> None: ...


@pytest.fixture
def talker(provider: _Acme) -> _Acme:  # noqa: F811
    """The edition's provider with a model that can converse, not yet chosen for that."""

    def open_conversation(setup: ConversationSetup) -> _Talks:
        provider.setups.append(setup)
        provider.sessions.append(_Talks(provider))
        return provider.sessions[-1]

    made: Any = provider
    made.converses, made.conversation_secs, made.setups = True, 480.0, []
    made.open_conversation = open_conversation
    return provider


async def _refused(gw: _Gw) -> str:
    ws = await gw.client.ws_connect(TALK)
    code = (await _frame(ws))["code"]
    await ws.close()
    return code


async def _talk(gw: _Gw) -> Any:
    ws = await gw.client.ws_connect(TALK)
    ready = await _frame(ws)
    assert ready == {"type": "ready", "converses": True, "max_duration_ms": 3_600_000}
    return ws


@pytest.mark.asyncio
async def test_it_is_off_until_the_owner_asks_for_it_by_name(
    gateway: _Gw, talker: _Acme  # noqa: F811
) -> None:
    """The provider is picked, as today's page picks it. No conversation opens over that."""
    assert await _refused(gateway) == duplex_voice.CODE_REVOKED
    assert not talker.sessions
    picked = await gateway.client.put(CHOICE, json={"provider": "acme-live"})
    assert picked.status == 200 and not voice_choice.read().converse
    assert await _refused(gateway) == duplex_voice.CODE_REVOKED
    standing = await (await gateway.client.get(CHOICE)).json()
    assert standing["converse"] is False and standing["providers"][0]["converses"] is True

    chosen = {"provider": "acme-live", "converse": True}
    assert (await gateway.client.put(CHOICE, json=chosen)).status == 200
    assert (await (await gateway.client.get(CHOICE)).json())["converse"] is True
    ws = await _talk(gateway)
    # Picked again without it, as the page does: it is off, and what is open ends.
    await gateway.client.put(CHOICE, json={"provider": "acme-live"})
    assert (await _frame(ws))["code"] == duplex_voice.CODE_REVOKED
    assert await _refused(gateway) == duplex_voice.CODE_REVOKED


@pytest.mark.asyncio
async def test_with_it_chosen_todays_page_is_served_as_before(
    gateway: _Gw, talker: _Acme  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True)
    ws = await gateway.open()
    assert type(talker.sessions[-1]) is _Session
    await ws.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("record", ['{"provider": "acme-live", "label": "", "converse": 1}'])
async def test_only_the_literal_yes_in_the_record_counts(
    gateway: _Gw, talker: _Acme, record: str  # noqa: F811
) -> None:
    loader_locations.duplex_voice_choice_path().write_text(record, encoding="utf-8")
    assert await _refused(gateway) == duplex_voice.CODE_REVOKED


@pytest.mark.asyncio
async def test_a_provider_an_edition_ships_today_is_never_asked(
    gateway: _Gw, provider: _Acme  # noqa: F811
) -> None:
    assert not speech_providers.converses(provider)
    refused = await gateway.client.put(CHOICE, json={"provider": "acme-live", "converse": True})
    assert (refused.status, (await refused.json())["code"]) == (400, "invalid_converse")
    voice_choice.choose(provider.name, converse=True)  # a record from another edition
    assert await _refused(gateway) == duplex_voice.CODE_REVOKED
    assert not provider.sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["anon", "app", "other", "teammate", "internal"])
async def test_nobody_but_the_owner_reaches_it(
    gateway: _Gw, talker: _Acme, who: str, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from aiohttp import WSServerHandshakeError
    from teammate_caller import enable_teammates

    if who == "teammate":
        enable_teammates(monkeypatch)
    voice_choice.choose(talker.name, converse=True)
    gateway.who = who
    with pytest.raises(WSServerHandshakeError) as refused:
        await gateway.client.ws_connect(TALK)
    assert refused.value.status in (401, 403, 404)
    body = {"provider": "acme-live", "converse": True}
    assert (await gateway.client.put(CHOICE, json=body)).status in (401, 403, 404)
    assert not talker.sessions


@pytest.mark.asyncio
async def test_a_tool_asks_for_the_grants_again(
    gateway: _Gw, talker: _Acme, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    desks: list[Any] = []
    real = live_voice.Conversation

    def keep(memory: Any, opener: Any, secs: float, desk: Any) -> Any:
        desks.append(desk)
        return real(memory, opener, secs, desk)

    monkeypatch.setattr(live_voice, "Conversation", keep)
    voice_choice.choose(talker.name, converse=True)
    ws = await _talk(gateway)
    (desk,) = desks
    assert await desk.admitted()
    talker.computer_use_on = False
    assert not await desk.admitted()
    talker.computer_use_on = True
    assert await desk.admitted()
    monkeypatch.setattr(mod, "CHECK_SECS", 0.0)
    monkeypatch.setattr(mod, "_signed_in", lambda _request: False)
    assert not await desk.admitted()
    assert (await _frame(ws))["code"] == duplex_voice.CODE_OFF, "signed out: it ends by itself"


def test_a_session_that_was_signed_out_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard import token_auth_tokens

    asked: list[tuple[str, bool]] = []

    def validate(token: str, *, use_session_exp: bool) -> tuple[bool, str, str]:
        asked.append((token, use_session_exp))
        return token == "live", "", ""

    monkeypatch.setattr(token_auth_tokens, "validate_token", validate)
    request: Any = {"auth_token": "live"}
    assert mod._signed_in(request)
    request["auth_token"] = "signed out"
    assert not mod._signed_in(request)
    assert mod._signed_in({"auth_token": ""})  # type: ignore[arg-type]
    assert asked == [("live", True), ("signed out", True)]


@pytest.mark.asyncio
async def test_a_second_socket_goes_on_with_the_conversation_and_ends_the_first(
    gateway: _Gw, talker: _Acme  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True)
    first = await _talk(gateway)
    talker.sessions[-1].push(Speaking(True))
    talker.sessions[-1].push(Transcript("my name is Ada", True))
    talker.sessions[-1].push(Speaking(False))
    assert (await _frame(first))["text"] == "my name is Ada"
    await first.close()
    await async_wait_until(lambda: not mod._conversing)
    second = await _talk(gateway)
    assert talker.setups[-1].history == (("user", "my name is Ada"),)  # type: ignore[attr-defined]
    talker.sessions[-1].push(Transcript("and I live here", True))
    await _frame(second)
    third = await _talk(gateway)
    said = talker.setups[-1].history  # type: ignore[attr-defined]
    assert said == (("user", "my name is Ada and I live here"),), "also what had no answer yet"
    assert (await _frame(second))["code"] == live_voice.CODE_MOVED
    await third.close()
    await async_wait_until(lambda: not mod._conversing)
    mod.end_open_sessions(duplex_voice.CODE_OFF)
    assert not mod._memories, "turned off: nothing of it is kept"


@pytest.mark.asyncio
async def test_another_service_gets_nothing_of_what_was_said_to_the_first(
    gateway: _Gw, talker: _Acme, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True)
    ws = await _talk(gateway)
    talker.sessions[-1].push(Transcript("my name is Ada", True))
    await _frame(ws)
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    talker.name = "acme-other"
    body = {"provider": "acme-other", "converse": True}
    assert (await gateway.client.put(CHOICE, json=body)).status == 200
    agent = panel.desktop_agent_for(gateway.client.app)
    assert agent not in mod._memories, "gone at once, also for a change back"
    ws = await gateway.client.ws_connect(TALK.replace("acme-live", "acme-other"))
    assert (await _frame(ws))["type"] == "ready"
    assert talker.setups[-1].history == ()  # type: ignore[attr-defined]
    await ws.close()


@pytest.mark.asyncio
async def test_what_was_said_is_forgotten_after_a_while(
    gateway: _Gw, talker: _Acme, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(mod, "KEEP_SECS", 0.0)
    voice_choice.choose(talker.name, converse=True)
    ws = await _talk(gateway)
    agent = panel.desktop_agent_for(gateway.client.app)
    assert agent in mod._memories
    await ws.close()
    await async_wait_until(lambda: agent not in mod._memories)


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["turned off", "another account"])
async def test_a_conversation_that_is_let_go_waits_for_nothing(
    gateway: _Gw, talker: _Acme, monkeypatch: pytest.MonkeyPatch, ends: str  # noqa: F811
) -> None:
    """What waits for the next socket holds the words too, so it ends with them."""
    monkeypatch.setattr(mod, "KEEP_CHECK_SECS", 0.0)
    voice_choice.choose(talker.name, converse=True)
    ws = await _talk(gateway)
    agent = panel.desktop_agent_for(gateway.client.app)
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    kept = mod._memories[agent]
    await async_wait_until(lambda: kept.watch is not None)
    watch: Any = kept.watch
    if ends == "turned off":
        mod.end_open_sessions(duplex_voice.CODE_OFF)
    else:  # as a confirmation that changed in the file, by a hand other than this gateway's

        async def consent() -> str:
            return "another"

        monkeypatch.setattr(mod, "_voice_consent", consent)
        monkeypatch.setattr(speech_providers, "DUPLEX_BUILTIN", talker.name)
    await async_wait_until(watch.done)
    assert agent not in mod._memories


@pytest.mark.asyncio
async def test_a_takeover_that_is_cut_short_holds_up_nobody(
    gateway: _Gw, talker: _Acme, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Its handler is cancelled while it waits for the socket before it to let go."""
    waiting: Any = asyncio.get_running_loop().create_future()
    ended: Any = asyncio.get_running_loop().create_future()
    mod._conversing[asyncio.get_running_loop().create_future()] = waiting
    agent = panel.desktop_agent_for(gateway.client.app)
    args: Any = (None, None, agent, talker.name, talker, ended)
    takeover = asyncio.ensure_future(mod._converse(*args))
    await async_wait_until(lambda: ended in mod._conversing)
    over = mod._conversing[ended]
    takeover.cancel()
    with pytest.raises(asyncio.CancelledError):
        await takeover
    assert ended not in mod._conversing and over.done()
    mod._conversing.clear()


@pytest.mark.asyncio
async def test_a_reconnect_that_is_broken_off_leaves_one_timer(
    gateway: _Gw, talker: _Acme, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True)
    ws = await _talk(gateway)
    agent = panel.desktop_agent_for(gateway.client.app)
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    kept = mod._memories[agent]
    await async_wait_until(lambda: kept.watch is not None)
    first: Any = kept.watch
    asked = asyncio.Event()

    async def slow() -> None:
        asked.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(mod, "_voice_consent", slow)
    monkeypatch.setattr(speech_providers, "DUPLEX_BUILTIN", talker.name)
    ended: Any = asyncio.get_running_loop().create_future()
    args: Any = (None, None, agent, talker.name, talker, ended)
    again = asyncio.ensure_future(mod._converse(*args))
    await async_wait_until(asked.is_set)
    again.cancel()
    with pytest.raises(asyncio.CancelledError):
        await again
    await async_wait_until(first.done)
    second: Any = kept.watch
    assert second is not first and not second.done() and mod._memories[agent] is kept
    mod._forget(agent, kept)
