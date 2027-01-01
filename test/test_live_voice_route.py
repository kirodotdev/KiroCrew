"""The live voice on its route: off for everyone, on for the owner who chose it, and nobody else."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_duplex_voice import (  # noqa: F401
    CHOICE,
    SOCKET,
    VOICE,
    _Acme,
    _closed,
    _frame,
    _Gw,
    _Session,
    gateway,
    provider,
)

from kiro_crew import aws_consent, duplex_nova, speech_providers
from kiro_crew.computer_use.desktop_agent import voice_choice
from kiro_crew.config import loader_locations
from kiro_crew.dashboard import duplex_voice, live_voice, live_voice_hands
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.dashboard.handlers import desktop_agent_voice as mod
from kiro_crew.dashboard.live_voice_fields import Change, Field
from kiro_crew.platform.interfaces import Transcript
from kiro_crew.platform.interfaces_conversation import ConversationSetup, Speaking
from kiro_crew.testing.wait import async_wait_until

TALK = f"{SOCKET}?provider=acme-live&converse=1"


REAL_FACTS = panel.read_facts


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


async def _talk(gw: _Gw, *, resumes: bool = False) -> Any:
    ws = await gw.client.ws_connect(TALK)
    ready = await _frame(ws)
    says = {"type": "ready", "converses": True, "resumes": resumes, "max_duration_ms": 3_600_000}
    assert ready == says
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
async def test_the_panel_knows_that_it_was_chosen(
    gateway: _Gw, talker: _Acme  # noqa: F811
) -> None:
    for converse in (True, False):
        voice_choice.choose(talker.name, converse=converse)
        facts = REAL_FACTS()
        assert (facts.duplex_voice, facts.voice_converses) == (talker.name, converse)
    talker.converses = False  # type: ignore[attr-defined]
    voice_choice.choose(talker.name, converse=True)
    assert not REAL_FACTS().voice_converses, "this edition's provider can not"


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
    second = await _talk(gateway, resumes=True)
    assert talker.setups[-1].history[0] == ("user", "my name is Ada")  # type: ignore[attr-defined]
    talker.sessions[-1].push(Transcript("and I live here", True))
    await _frame(second)
    third = await _talk(gateway, resumes=True)
    said = talker.setups[-1].history  # type: ignore[attr-defined]
    theirs = [text for who, text in said if who == "user"]
    assert theirs == ["my name is Ada", "and I live here"], "also what had no answer yet"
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
    ready = await _frame(ws)
    assert (ready["type"], ready["resumes"]) == ("ready", False)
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
    states: list[dict[str, Any]] = []

    async def push() -> int:
        states.append(await agent.payload())
        return 1

    monkeypatch.setattr(agent, "push", push)
    before = agent.voice_forgotten
    await ws.close()
    await async_wait_until(lambda: bool(states))
    assert agent not in mod._memories
    assert states[0]["voice_forgotten"] == before + 1, "the panel forgets it too"


@pytest.fixture
def confirm(gateway: _Gw, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:  # noqa: F811
    """The owner confirms the AWS account of a profile for core's own provider, in some window."""

    async def probe(profile: str, _region: str, **_more: Any) -> aws_consent.Identity:
        return aws_consent.Identity(ok=True, account=profile)

    async def press(account: str) -> None:
        body = {"service": aws_consent.SERVICE_BEDROCK_VOICE, "expectedAccount": account}
        for side in ("expected", "target"):
            body |= {f"{side}Profile": account, f"{side}Region": "us-east-1"}
        answer = await gateway.client.post("/consent", json=body)
        assert answer.status == 200, await answer.text()

    monkeypatch.setattr(aws_consent, "aws_consent_path", lambda: tmp_path / "consent.json")
    monkeypatch.setattr(aws_consent, "probe_identity", probe)
    return press


@pytest.fixture
def core(talker: _Acme, monkeypatch: pytest.MonkeyPatch) -> _Acme:  # noqa: F811
    """Core's own provider, which runs in the owner's AWS account, and the owner's choice."""
    monkeypatch.setattr(speech_providers, "DUPLEX_BUILTIN", talker.name)
    monkeypatch.setattr(_Session, "only_under", lambda *_: None, raising=False)
    monkeypatch.setattr(_Session, "still_confirmed", lambda _: True, raising=False)
    voice_choice.choose(talker.name, converse=True)
    return talker


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [TALK, VOICE], ids=["the voice that talks", "dictation"])
async def test_a_press_under_one_aws_account_starts_nothing_under_the_next(
    gateway: _Gw, core: _Acme, confirm: Any, url: str  # noqa: F811
) -> None:
    """One window's press waits for the microphone while another window confirms another account."""
    agent: Any = panel.desktop_agent_for(gateway.client.app)
    await confirm("111111111111")
    seen = (await agent.payload())["voice_consent"]
    await confirm("222222222222")
    late = await gateway.client.ws_connect(f"{url}&consent={seen}")
    assert (await _frame(late))["code"] == duplex_voice.CODE_REVOKED and await _closed(late)
    assert not core.sessions, "nobody heard anything"
    now = (await agent.payload())["voice_consent"]
    ws = await gateway.client.ws_connect(f"{url}&consent={now}")
    assert (await _frame(ws))["type"] == "ready"
    await ws.close()


@pytest.mark.asyncio
async def test_the_aws_keys_are_kept_until_the_last_conversation_ends(
    gateway: _Gw, core: _Acme  # noqa: F811
) -> None:
    """Also over the moment in which another window goes on with it."""
    kept: Any = SimpleNamespace(task=SimpleNamespace(done=lambda: True))
    first = await _talk(gateway)
    duplex_nova._SIGN_INS["voice"] = kept
    second = await _talk(gateway)
    assert (await _frame(first))["code"] == live_voice.CODE_MOVED and await _closed(first)
    await async_wait_until(lambda: len(mod._open) == 1)
    assert duplex_nova._SIGN_INS == {"voice": kept}
    await second.close()
    await async_wait_until(lambda: not mod._open)
    assert not duplex_nova._SIGN_INS


@pytest.mark.asyncio
async def test_a_press_starts_also_when_what_was_said_is_forgotten_before_it_does(
    gateway: _Gw, core: _Acme, confirm: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Its ten minutes end while the microphone opens. The account is the one it was."""
    await confirm("111111111111")
    agent: Any = panel.desktop_agent_for(gateway.client.app)
    before = await _talk(gateway)
    seen = await agent.payload()
    monkeypatch.setattr(mod, "KEEP_SECS", 0.0)
    await before.close()
    await async_wait_until(lambda: agent.voice_forgotten != seen["voice_forgotten"])
    ws = await gateway.client.ws_connect(f"{TALK}&consent={seen['voice_consent']}")
    ready = await _frame(ws)
    assert (ready["type"], ready["resumes"]) == ("ready", False)
    await ws.close()


@pytest.mark.asyncio
async def test_an_aws_confirmation_leaves_another_providers_conversation_alone(
    gateway: _Gw, talker: _Acme, confirm: Any  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True)
    ws = await _talk(gateway)
    agent: Any = panel.desktop_agent_for(gateway.client.app)
    before = agent.voice_forgotten
    await confirm("111111111111")
    assert agent.voice_forgotten == before and agent in mod._memories
    assert not any(ended.done() for ended in mod._open)
    await ws.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen", ["", "acme"], ids=["none", "another provider"])
async def test_an_aws_confirmation_changes_nothing_for_a_start_that_does_not_run_on_it(
    gateway: _Gw, talker: _Acme, confirm: Any, chosen: str  # noqa: F811
) -> None:
    """The panel ends a press that waits once the choice or this number changed meanwhile."""
    voice_choice.choose(talker.name if chosen else "", converse=True)
    agent: Any = panel.desktop_agent_for(gateway.client.app)
    before = await agent.payload()
    await confirm("111111111111")
    after = await agent.payload()
    assert after["duplex_voice"] == (talker.name if chosen else "")
    assert before["voice_consent"] == after["voice_consent"] == 0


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


# ── acting is a yes of its own ──


@pytest.mark.asyncio
async def test_a_yes_to_talking_is_no_yes_to_acting(
    gateway: _Gw, talker: _Acme  # noqa: F811
) -> None:
    for record, acts in (
        ({"converse": True}, False),
        ({"converse": True, "acts": True}, True),
        ({"converse": True}, False),
    ):
        put = await gateway.client.put(CHOICE, json={"provider": talker.name, **record})
        assert put.status == 200 and voice_choice.read().acts is acts
        assert (await (await gateway.client.get(CHOICE)).json())["acts"] is acts
        ws = await _talk(gateway)
        setup = getattr(talker, "setups")[-1]
        names = {tool.name for tool in setup.tools}
        assert ("press" in names) is acts and "create_task" in names
        assert ("You can not see or touch" in setup.instructions) is not acts
        await ws.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"acts": True}, {"converse": True, "acts": 1}])
async def test_acting_without_talking_or_by_another_word_is_refused(
    gateway: _Gw, talker: _Acme, body: Any  # noqa: F811
) -> None:
    put = await gateway.client.put(CHOICE, json={"provider": talker.name, **body})
    assert (put.status, (await put.json())["code"]) == (400, "invalid_acts")


@pytest.mark.asyncio
async def test_what_a_closed_conversation_read_goes_with_the_yes(
    gateway: _Gw, talker: _Acme  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True, acts=True)
    ws = await _talk(gateway)
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    (before,) = list(mod._memories.values())
    assert not before.watch.done(), "it can be gone on with for a while"
    before.memory.keep("user", "read me that letter")
    await gateway.client.put(CHOICE, json={"provider": talker.name, "converse": True})
    (after,) = list(mod._memories.values())
    assert after.memory.said == [], "it can hold words of the screen"
    assert after.memory.book is before.memory.book, "a stop for everything still finds its tasks"
    assert before.watch.cancelling() and not after.watch.done()
    await gateway.client.put(CHOICE, json={"provider": talker.name})
    assert not list(mod._memories.values())


@pytest.mark.asyncio
async def test_what_was_read_is_not_told_again_once_another_gateway_took_the_yes_back(
    gateway: _Gw, talker: _Acme  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True, acts=True)
    ws = await _talk(gateway)
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    (before,) = list(mod._memories.values())
    before.memory.keep("user", "read me that letter")
    voice_choice.choose(talker.name, converse=True)  # this gateway hears nothing of it
    ws = await _talk(gateway)
    (after,) = list(mod._memories.values())
    assert after.memory.said == [] and after.memory.book is before.memory.book
    await ws.close()


@pytest.mark.asyncio
async def test_what_it_replaced_can_come_back_on_another_socket_and_goes_with_the_yes(
    gateway: _Gw, talker: _Acme, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    made: "list[Any]" = []
    real = live_voice_hands.Hands
    monkeypatch.setattr(
        live_voice_hands, "Hands", lambda *args: made.append(real(*args)) or made[-1]
    )
    voice_choice.choose(talker.name, converse=True, acts=True)
    field = Field(None, "Plan", "text area", "Note", (1, 1), "", ())
    change = Change("Notes", field, ("", ""), "Monday", "Tuesday", "Monday")
    for acts in (True, True, False):
        voice_choice.choose(talker.name, converse=True, acts=acts)
        ws = await _talk(gateway)
        kept = made[-1]._changes
        if len(made) == 1:
            kept.keep(change)
        assert kept.last() == (change if acts else None)
        await ws.close()
        await async_wait_until(lambda: not mod._conversing)


@pytest.mark.asyncio
async def test_what_was_read_goes_also_when_the_yes_was_away_for_a_while(
    gateway: _Gw, talker: _Acme, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(mod, "KEEP_CHECK_SECS", 0.0)
    voice_choice.choose(talker.name, converse=True, acts=True)
    ws = await _talk(gateway)
    (before,) = list(mod._memories.values())
    before.memory.keep("user", "read me that letter")
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    voice_choice.choose(talker.name, converse=True)  # through another gateway
    await async_wait_until(lambda: before not in mod._memories.values())
    voice_choice.choose(talker.name, converse=True, acts=True)
    ws = await _talk(gateway)
    (after,) = list(mod._memories.values())
    assert after.memory.said == [] and after.memory.book is before.memory.book
    await ws.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("acts", [True, False])
async def test_an_open_conversation_ends_when_another_gateway_changed_the_yes_to_acting(
    gateway: _Gw, talker: _Acme, acts: bool  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True, acts=acts)
    ws = await _talk(gateway)
    (before,) = list(mod._memories.values())
    before.memory.keep("user", "read me that letter")
    voice_choice.choose(talker.name, converse=True, acts=not acts)  # it hears nothing of this
    assert (await _frame(ws))["code"] == "duplex_provider_changed"
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    (after,) = list(mod._memories.values())
    assert after.memory.said == [], "nothing that was read goes to another session"
    assert after.memory.book is before.memory.book, 'and "stop everything" still finds the work'


@pytest.mark.asyncio
async def test_the_next_conversation_has_the_tasks_of_the_one_a_new_choice_ended(
    gateway: _Gw, talker: _Acme  # noqa: F811
) -> None:
    voice_choice.choose(talker.name, converse=True)
    ws = await _talk(gateway)
    (before,) = list(mod._memories.values())
    acts = {"provider": talker.name, "converse": True, "acts": True}
    await gateway.client.put(CHOICE, json=acts)
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    ws = await _talk(gateway)
    (after,) = list(mod._memories.values())
    assert after is not before and after.memory.book is before.memory.book
    await gateway.client.put(CHOICE, json={"provider": ""})
    await ws.close()
    await async_wait_until(lambda: not mod._conversing)
    assert not list(mod._memories.values()), "a yes that went takes it all"


@pytest.mark.asyncio
@pytest.mark.parametrize("acts", [True, False])
async def test_another_choice_about_acting_ends_the_conversation(
    gateway: _Gw, talker: _Acme, acts: bool  # noqa: F811
) -> None:
    """Taken back it may act no more, and newly chosen it has no tools for that yet."""
    voice_choice.choose(talker.name, converse=True, acts=acts)
    ws = await _talk(gateway)
    record = {"provider": talker.name, "converse": True, "acts": not acts}
    await gateway.client.put(CHOICE, json=record)
    assert (await _frame(ws))["code"] == "duplex_provider_changed"
    await ws.close()
