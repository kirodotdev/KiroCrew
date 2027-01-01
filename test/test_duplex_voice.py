"""The duplex voice seam: registry, owner's choice, the socket and its gate, the fall back.

A fake provider, told per sentence what to say, runs behind the real route.
"""

from __future__ import annotations

import asyncio
import base64
import gc
import json
import logging
import subprocess
import sys
import threading
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer
from teammate_caller import enable_teammates, publish_teammate

from kiro_crew import aws_consent, speech_providers
from kiro_crew.computer_use.desktop_agent import voice_choice
from kiro_crew.config import loader_locations
from kiro_crew.dashboard import duplex_voice
from kiro_crew.dashboard.handlers import aws_consent as consent
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.dashboard.handlers import desktop_agent_voice as mod
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.defaults import DefaultSpeechProviderRegistry
from kiro_crew.platform.interfaces import (
    Ended,
    ProviderStatus,
    Speech,
    SpeechEnd,
    Transcript,
    UtteranceEnd,
)
from kiro_crew.provider_checks import bounded
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

Patch = pytest.MonkeyPatch
OWNER = "owner-subject"
SOCKET = f"{panel.PATH}/voice"
VOICE = f"{SOCKET}?provider=acme-live"
CHOICE = f"{panel.PATH}/voice-provider"
PCM = b"\x01\x00" * 240
B64 = base64.b64encode(duplex_voice._wav(PCM, 24000)).decode()


async def _frame(ws: Any, *, sentences: bool = False) -> Any:
    """The next frame; the cleaned sentence each ``say`` is answered with only when asked."""
    while True:
        frame = await ws.receive_json(timeout=FALLBACK_TIMEOUT_SECS)
        if sentences or frame["type"] != "sentence":
            return frame


async def _closed(ws: Any) -> bool:
    return (await ws.receive(timeout=FALLBACK_TIMEOUT_SECS)).type == web.WSMsgType.CLOSE


async def _say(ws: Any, say_id: str, text: str) -> None:
    await ws.send_json({"type": "say", "id": say_id, "text": text})


class _Session:
    def __init__(self, provider: "_Acme") -> None:
        self.provider = provider
        self.audio: list[bytes] = []
        self.said: list[tuple[str, str]] = []
        self.interrupts = 0
        self.closed = 0
        self.queue: asyncio.Queue[Any] = asyncio.Queue()

    async def start(self) -> str | None:
        await self.provider.may_start.wait()
        return self.provider.problem

    async def send_audio(self, pcm: bytes) -> bool:
        self.audio.append(pcm)
        return self.provider.takes_audio

    async def say(self, say_id: str, text: str) -> None:
        self.said.append((say_id, text))
        reading = self.provider.readings.get(text, text)
        if reading is not None:
            self.speak(say_id, reading)
            self.push(SpeechEnd(say_id))

    async def interrupt(self) -> None:
        self.interrupts += 1

    def speak(self, say_id: str, text: str, pcm: bytes = PCM) -> None:
        self.push(Speech(say_id, text, pcm, 24000))

    def push(self, event: Any) -> None:
        self.queue.put_nowait(event)

    async def events(self) -> Any:
        while (event := await self.queue.get()) is not None:
            if isinstance(event, asyncio.CancelledError):
                raise event
            yield event

    async def end_audio(self) -> None:
        for event in self.provider.last_words:
            self.push(event)

    async def close(self) -> None:
        self.closed += 1
        await self.provider.may_close.wait()


class _Acme:
    name = "acme-live"
    label = "Acme Live"
    description = "Acme's cloud service. Sound is not kept after the conversation."
    ends_utterances = True
    computer_use_on = True

    def __init__(self) -> None:
        self.problem: str | None = None
        self.takes_audio = True
        #: What comes once the microphone ended; ``None`` in it ends the events.
        self.last_words: list[Any] = [None]
        self.may_start, self.may_close = asyncio.Event(), asyncio.Event()
        self.may_start.set()
        self.may_close.set()
        #: What it says for a sentence; ``None`` is silence. Missing reads it as written.
        self.readings: dict[str, str | None] = {}
        self.sessions: list[_Session] = []

    async def check(self, _config: Any) -> ProviderStatus:
        return ProviderStatus(True, label="Acme Live")

    def open_session(self, _config: Any) -> _Session:
        self.sessions.append(_Session(self))
        return self.sessions[-1]


class _Registry(DefaultSpeechProviderRegistry):
    def __init__(self, *providers: Any) -> None:
        self.providers = providers

    def duplex_providers(self) -> tuple[Any, ...]:
        return self.providers


class _Gw:
    """The routes on one app, with who calls them and what is audited."""

    def __init__(self) -> None:
        self.who = "owner"
        self.macos = True
        self.audits: list[tuple[str, str]] = []
        self.client: TestClient = None  # type: ignore[assignment]

    def app(self) -> web.Application:
        @web.middleware
        async def claims(request: web.Request, handler: Any) -> web.StreamResponse:
            if self.who == "teammate":
                publish_teammate(request)
            elif self.who != "anon":
                user = {"app": "app:x", "other": "slack:U0123"}.get(self.who, OWNER)
                request["app"], request["user"] = ("x" if self.who == "app" else ""), user
                request["is_dashboard_user"] = self.who != "app"
                request["internal_auth"] = self.who == "internal"
            return await handler(request)

        app = web.Application(middlewares=[claims])
        app["state"] = SimpleNamespace(owner_id=OWNER, _slots={})
        app["allowed_origins"] = {"http://crew.test"}
        app.router.add_get(SOCKET, mod.api_desktop_agent_voice)
        app.router.add_get(CHOICE, mod.api_voice_provider_get)
        app.router.add_put(CHOICE, mod.api_voice_provider_put)
        app.router.add_post("/consent", consent.api_aws_consent_post)
        panel.bind_desktop_agent(app, is_macos=lambda: self.macos)
        return app

    async def refusal(self, **headers: str) -> int:
        """The status the socket is refused with."""
        with pytest.raises(WSServerHandshakeError) as refused:
            await self.client.ws_connect(VOICE, headers=headers)
        return refused.value.status

    async def turned_away(self, name: str = "acme-live") -> str:
        """The code the page is told when the owner's grants do not hold."""
        ws = await self.client.ws_connect(f"{SOCKET}?provider={name}")
        code = (await _frame(ws))["code"]
        assert await _closed(ws) and self.audits[-1] == (panel.OP_VOICE, "denied")
        return code

    async def open(self) -> Any:
        ws = await self.client.ws_connect(VOICE)
        assert await _frame(ws) == {"type": "ready", "max_duration_ms": 300_000}
        return ws


@pytest.fixture
def provider(monkeypatch: Patch, tmp_path: Any) -> _Acme:
    acme = _Acme()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # Alone: core's own provider has its tests in ``test_duplex_nova.py``.
    monkeypatch.setattr(speech_providers, "duplex_providers", lambda: speech_providers._duplex)
    monkeypatch.setattr(speech_providers, "_duplex", (acme,))
    monkeypatch.setattr(panel, "preview_on", lambda _cfg=None: True)

    def facts() -> panel.Facts:
        name = getattr(panel.duplex_voice_picked(), "name", "")
        return panel.Facts(acme.computer_use_on, preview=panel.preview_on(), duplex_voice=name)

    monkeypatch.setattr(panel, "read_facts", facts)
    voice_choice.choose(acme.name)
    return acme


@pytest_asyncio.fixture
async def gateway(provider: _Acme, monkeypatch: Patch) -> Any:
    gw = _Gw()
    log = SimpleNamespace(
        log_api_access=lambda **kw: gw.audits.append((kw["operation"], kw["outcome"]))
    )
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: log)
    async with TestClient(TestServer(gw.app())) as client:
        gw.client = client
        yield gw


async def _said(ws: Any, say_id: str) -> tuple[list[str], str]:
    """The audio frames for *say_id* and how it ended. Nothing else may come."""
    audio: list[str] = []
    while True:
        frame = await _frame(ws)
        assert frame["id"] == say_id
        if frame["type"] == "said":
            return audio, frame["reason"]
        audio.append(frame["audio"])


def _write_stt(stt: dict[str, Any]) -> None:
    """The switch as the file has it now, whatever the running snapshot still says."""
    loader_locations.config_path().write_text(json.dumps({"stt": stt}), encoding="utf-8")


def _full(*_args: Any, **_kwargs: Any) -> None:
    raise OSError("disk full")


def _quiet_on_done() -> tuple[duplex_voice.Speaker, _Session, list[dict[str, Any]]]:
    """A speaker whose provider stays silent on "Done.", and the frames it sent."""
    sent: list[dict[str, Any]] = []

    async def send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    session = _Session(_Acme())
    session.provider.readings["Done."] = None
    return duplex_voice.Speaker(session, send), session, sent


async def _asked(ws: Any, session: _Session, *sentences: str) -> None:
    """Ask for each sentence, ids "a", "b" and on, of a provider that stays silent on the
    first, and wait until the frames were read."""
    session.provider.readings[sentences[0]] = None
    for say_id, text in zip("abc", sentences):
        await ws.send_json({"type": "say", "id": say_id, "text": text})
    await ws.send_bytes(PCM)
    await async_wait_until(lambda: session.audio, describe=lambda: "the PCM frame to arrive")


def test_a_gateway_loads_none_of_it_before_the_first_request() -> None:
    code = (
        "import sys, kiro_crew.dashboard.routes.system; print([m for m in sys.modules if "
        "m.endswith(('desktop_agent_voice', 'dashboard.duplex_voice', 'spoken_match'))])"
    )
    ran = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, check=True)
    assert ran.stdout.strip() == b"[]"


# ── who may open it ──


@pytest.mark.parametrize("who", ["anon", "app", "internal", "other", "teammate"])
@pytest.mark.asyncio
async def test_only_the_owner_opens_it_or_picks_the_provider(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch, who: str
) -> None:
    enable_teammates(monkeypatch)
    gateway.who = who
    assert await gateway.refusal() == 403
    assert (await gateway.client.get(CHOICE)).status == 403
    named = [name for name, _outcome in gateway.audits]
    if who in ("app", "internal"):  # the owner gate writes its own record of the others
        assert named == [panel.OP_VOICE, panel.OP_VOICE_PROVIDER_READ]
    assert (await gateway.client.put(CHOICE, json={"provider": ""})).status == 403
    assert voice_choice.read().name == provider.name
    assert provider.sessions == []


@pytest.mark.asyncio
async def test_another_origin_is_refused_and_the_dashboards_own_is_not(gateway: _Gw) -> None:
    assert await gateway.refusal(Origin="http://evil.test") == 403
    assert gateway.audits == [(panel.OP_VOICE, "denied")]
    ws = await gateway.client.ws_connect(VOICE, headers={"Origin": "http://crew.test"})
    assert (await _frame(ws))["type"] == "ready"
    await ws.close()


@pytest.mark.asyncio
async def test_it_needs_macos_the_preview_computer_use_voice_input_and_a_choice(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    gateway.macos = False
    assert await gateway.refusal() == 404
    gateway.macos = True
    with monkeypatch.context() as m:
        m.setattr(panel, "preview_on", lambda _cfg=None: False)
        assert await gateway.turned_away() == duplex_voice.CODE_OFF
    agent = panel.desktop_agent_for(gateway.client.app)
    with monkeypatch.context() as m:
        m.setattr(agent, "read_facts", lambda: panel.Facts(computer_use_on=False))
        assert await gateway.turned_away() == duplex_voice.CODE_OFF
    for off in ({"enabled": False}, {"provider": "off"}):
        _write_stt(off)
        assert await gateway.turned_away() == duplex_voice.CODE_OFF
    loader_locations.config_path().unlink()
    # A conversation keeps the provider it opened with: another one is never put in its place.
    assert await gateway.turned_away("other-live") == duplex_voice.CODE_REVOKED
    assert await gateway.turned_away("") == duplex_voice.CODE_REVOKED
    voice_choice.choose("")
    assert await gateway.turned_away() == duplex_voice.CODE_REVOKED
    voice_choice.choose("gone-provider")
    assert await gateway.turned_away("gone-provider") == duplex_voice.CODE_REVOKED
    assert provider.sessions == []
    await async_wait_until(lambda: not mod._open, describe=lambda: "the refused ones to go")


@pytest.mark.asyncio
async def test_one_session_too_many_waits(gateway: _Gw) -> None:
    """A conversation and its reader, twice: a page that is loaded again."""
    all_open = [await gateway.open() for _ in range(4)]
    assert await gateway.refusal() == 503
    for ws in all_open:
        await ws.close()


# ── the owner's choice ──


@pytest.mark.asyncio
async def test_the_owner_picks_by_name_and_a_change_ends_the_open_session(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    body = await (await gateway.client.get(CHOICE)).json()
    assert body["chosen"] == provider.name
    assert [(p["name"], p["label"], p["available"]) for p in body["providers"]] == [
        (provider.name, "Acme Live", True)
    ]
    assert (await gateway.client.put(CHOICE, json={"provider": "nobody"})).status == 400
    # The record keeps the name on the button, which the provider's check gives here.
    monkeypatch.setattr(_Acme, "label", None)
    assert (await gateway.client.put(CHOICE, json={"provider": provider.name})).status == 200
    assert voice_choice.read().label == "Acme Live"
    agent = panel.desktop_agent_for(gateway.client.app)
    pushed: list[bool] = []
    monkeypatch.setattr(agent, "schedule_push", lambda: pushed.append(True))
    assert (await agent.payload())["duplex_voice"] == provider.name
    assert panel.duplex_voice_picked() is provider
    ws = await gateway.open()
    # The same one again changes nothing for the conversation.
    assert (await gateway.client.put(CHOICE, json={"provider": provider.name})).status == 200
    assert [ended.done() for ended in mod._open] == [False]
    assert (await (await gateway.client.put(CHOICE, json={"provider": ""})).json())["chosen"] == ""
    assert (await _frame(ws))["code"] == duplex_voice.CODE_REVOKED
    assert await _closed(ws)
    assert provider.sessions[0].closed == 1
    assert pushed == [True, True] and panel.duplex_voice_picked() is None


@pytest.mark.asyncio
async def test_turn_off_waits_for_no_answer_to_a_pick_it_overtook(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    """Nor does a pick commit once the preview went off while its provider was asked."""
    asked, answer, rows = asyncio.Event(), asyncio.Event(), mod._rows

    async def slow(providers: Any) -> Any:
        asked.set()
        await answer.wait()
        return await rows(providers)

    monkeypatch.setattr(mod, "_rows", slow)
    agent = panel.desktop_agent_for(gateway.client.app)
    pick = asyncio.ensure_future(gateway.client.put(CHOICE, json={"provider": provider.name}))
    await asyncio.wait_for(asked.wait(), FALLBACK_TIMEOUT_SECS)
    agent.voice_presses += 1
    asked.clear()
    answer.set()
    answer = asyncio.Event()
    await asyncio.wait_for(asked.wait(), FALLBACK_TIMEOUT_SECS)  # the overtaken pick's answer
    assert (await gateway.client.put(CHOICE, json={"provider": ""})).status == 200
    assert voice_choice.read().name == ""
    answer.set()
    assert (await pick).status == 200
    asked.clear()
    answer = asyncio.Event()
    pick = asyncio.ensure_future(gateway.client.put(CHOICE, json={"provider": provider.name}))
    await asyncio.wait_for(asked.wait(), FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(panel, "preview_on", lambda _cfg=None: False)
    answer.set()
    assert (await pick).status == 409 and voice_choice.read().name == ""


@pytest.mark.asyncio
async def test_with_the_preview_off_a_provider_can_be_dropped_but_not_picked(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    monkeypatch.setattr(panel, "preview_on", lambda _cfg=None: False)
    assert (await gateway.client.put(CHOICE, json={"provider": provider.name})).status == 409
    assert (await gateway.client.put(CHOICE, json={"provider": ""})).status == 200


@pytest.mark.parametrize(
    "gone",
    ["preview", "computer use, by policy", "voice input", "speech provider", "choice", "a check"],
)
@pytest.mark.asyncio
async def test_a_grant_that_goes_ends_the_open_session(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch, gone: str
) -> None:
    monkeypatch.setattr(mod, "CHECK_SECS", 0)
    ws = await gateway.open()
    if gone == "preview":
        monkeypatch.setattr(panel, "preview_on", lambda _cfg=None: False)
    elif gone == "choice":  # of another provider, in the record by hand
        other = _Acme()
        other.name = "other-live"
        monkeypatch.setattr(speech_providers, "_duplex", (provider, other))
        voice_choice.choose(other.name)
    elif gone == "voice input":
        _write_stt({"enabled": False})
    elif gone == "speech provider":
        _write_stt({"provider": "off"})
    elif gone == "a check":  # one that raises is a no
        agent = panel.desktop_agent_for(gateway.client.app)
        monkeypatch.setattr(agent, "read_facts", lambda: 1 / 0)
    else:
        provider.computer_use_on = False
    code = duplex_voice.CODE_REVOKED if gone == "choice" else duplex_voice.CODE_OFF
    assert (await _frame(ws))["code"] == code
    await ws.close()


@pytest.mark.asyncio
async def test_a_grant_that_goes_during_the_start_ends_it_before_ready(
    gateway: _Gw, provider: _Acme
) -> None:
    """The page keeps its microphone's audio until ``ready``, so none of it is lost."""
    provider.may_start.clear()
    ws = await gateway.client.ws_connect(VOICE)
    await async_wait_until(lambda: provider.sessions, describe=lambda: "the session to start")
    panel.computer_use_turned_off()
    assert (await _frame(ws))["code"] == duplex_voice.CODE_OFF
    assert await _closed(ws)
    assert provider.sessions[0].closed == 1


@pytest.mark.asyncio
async def test_a_page_that_goes_while_the_provider_starts_gives_its_slot_back(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    monkeypatch.setattr(duplex_voice, "START_SECS", 3600)  # flake-ok: it never gets there
    provider.may_start.clear()
    ws = await gateway.client.ws_connect(VOICE)
    await async_wait_until(lambda: provider.sessions, describe=lambda: "the session to start")
    await ws.close()
    assert ws.close_code == 1000  # answered, not given up on after the client's own wait
    await async_wait_until(lambda: not mod._open, describe=lambda: "the slot")
    assert provider.sessions[0].closed == 1


@pytest.mark.asyncio
async def test_the_gateway_stopping_while_the_last_words_settle_is_no_clean_close(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    settling, handler = asyncio.Event(), []
    opens = provider.open_session

    async def settles(_session: _Session) -> None:
        settling.set()
        await asyncio.Event().wait()

    def opened(config: Any) -> _Session:
        handler.append(asyncio.current_task())
        return opens(config)

    monkeypatch.setattr(_Session, "end_audio", settles)
    monkeypatch.setattr(provider, "open_session", opened)
    ws = await gateway.open()
    await ws.send_json({"type": "stop"})
    await asyncio.wait_for(settling.wait(), FALLBACK_TIMEOUT_SECS)
    handler[0].cancel()
    end = await ws.receive(timeout=FALLBACK_TIMEOUT_SECS)
    assert (end.type, end.data) == (web.WSMsgType.CLOSE, 1001)


@pytest.mark.asyncio
async def test_what_a_provider_raises_after_it_was_given_up_is_never_logged(
    monkeypatch: Patch,
) -> None:
    """The loop logs an exception nobody took, with its text: here what the person said."""
    logged: list[Any] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: logged.append(context))
    release, ended = asyncio.Event(), []

    async def late() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            ended.append(True)
            raise RuntimeError("they said hello") from None

    with pytest.raises(asyncio.TimeoutError):
        await bounded(late, 0.01)  # flake-ok: it never answers
    monkeypatch.setattr(duplex_voice, "CALL_SECS", 0)
    given_up = asyncio.ensure_future(late())
    await asyncio.sleep(0)
    await duplex_voice._settle([given_up])
    del given_up
    release.set()
    await async_wait_until(lambda: len(ended) == 2, describe=lambda: "both to raise")
    await asyncio.sleep(0)
    gc.collect()
    assert logged == []


@pytest.mark.asyncio
async def test_a_save_that_failed_ends_nothing(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    ws = await gateway.open()
    monkeypatch.setattr(voice_choice, "rewrite_in_place", _full)
    assert (await gateway.client.put(CHOICE, json={"provider": ""})).status == 500
    provider.sessions[0].push(Transcript("still here", True))
    assert (await _frame(ws))["text"] == "still here"
    await ws.close()


@pytest.mark.asyncio
async def test_the_owner_turning_computer_use_off_ends_it_at_once(gateway: _Gw) -> None:
    ws = await gateway.open()
    panel.computer_use_turned_off()
    assert (await _frame(ws))["code"] == duplex_voice.CODE_OFF
    await ws.close()


@pytest.mark.asyncio
async def test_a_picked_provider_this_edition_lacks_is_shown_and_can_be_removed(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    async def shown() -> tuple[str, str]:
        body = await (await gateway.client.get(CHOICE)).json()
        return body["chosen"], body["missing"]

    record = loader_locations.duplex_voice_choice_path()
    voice_choice.choose(provider.name, "Acme Live")
    before = record.read_bytes()
    with monkeypatch.context() as m:
        m.setattr(speech_providers, "_duplex", ())
        assert await shown() == ("", "Acme Live")
        assert (await panel.desktop_agent_for(gateway.client.app).payload())["duplex_voice"] == ""
        assert await gateway.turned_away() == duplex_voice.CODE_REVOKED
        assert (await gateway.client.put(CHOICE, json={"provider": provider.name})).status == 400
    # The owner's choice stands until the owner changes it.
    assert record.read_bytes() == before and await shown() == (provider.name, "")
    monkeypatch.setattr(speech_providers, "_duplex", ())
    assert (await gateway.client.put(CHOICE, json={"provider": ""})).status == 200
    assert await shown() == ("", "")


@pytest.mark.asyncio
async def test_the_answer_to_a_press_is_what_the_write_did_however_long_it_took(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    writes, go, rewrite = threading.Event(), threading.Event(), voice_choice.rewrite_in_place

    def slow(*args: Any, **kwargs: Any) -> None:
        writes.set()
        go.wait(FALLBACK_TIMEOUT_SECS)
        rewrite(*args, **kwargs)

    monkeypatch.setattr(mod, "ANSWER_SECS", 0)
    monkeypatch.setattr(voice_choice, "rewrite_in_place", slow)
    press = asyncio.ensure_future(gateway.client.put(CHOICE, json={"provider": ""}))
    await async_wait_until(writes.is_set, describe=lambda: "the write")
    assert gateway.audits == []
    go.set()
    assert (await press).status == 200
    assert gateway.audits == [(panel.OP_VOICE_PROVIDER, "ok")]


@pytest.mark.asyncio
async def test_a_press_that_waits_for_its_provider_never_undoes_a_later_one(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    asked, answers = asyncio.Event(), asyncio.Event()

    async def slow(_config: Any) -> ProviderStatus:
        asked.set()
        await answers.wait()
        return ProviderStatus(True)

    monkeypatch.setattr(provider, "check", slow)
    pick = asyncio.ensure_future(gateway.client.put(CHOICE, json={"provider": provider.name}))
    await asyncio.wait_for(asked.wait(), FALLBACK_TIMEOUT_SECS)
    # Off asks no provider, so it is done while the pick still waits.
    assert (await gateway.client.put(CHOICE, json={"provider": ""})).status == 200
    answers.set()
    answer = await pick
    assert (answer.status, (await answer.json())["chosen"]) == (200, "")
    assert voice_choice.read().name == ""
    assert gateway.audits == [(panel.OP_VOICE_PROVIDER, "ok"), (panel.OP_VOICE_PROVIDER, "denied")]


@pytest.mark.asyncio
async def test_a_press_that_waited_in_the_page_changes_no_newer_choice(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    put, pick = gateway.client.put, {"provider": provider.name}
    seen = (await (await gateway.client.get(CHOICE)).json())["presses"]
    off = await (await put(CHOICE, json={"provider": "", "over": seen - 5})).json()
    assert off == {"chosen": "", "presses": seen + 1}  # a Turn off is never refused
    late = await (await put(CHOICE, json={**pick, "over": seen})).json()
    assert (late["chosen"], "presses" in late, voice_choice.read().name) == ("", False, "")
    # Made over that one, it is the newest. With no `over` it is one of now.
    newest = await put(CHOICE, json={**pick, "over": seen + 1})
    assert (await newest.json())["presses"] == seen + 2
    assert (await (await put(CHOICE, json=pick)).json())["presses"] == seen + 3
    assert [op for _, op in gateway.audits] == ["ok", "denied", "ok", "ok"]
    for over in (True, "1", 1.5):
        assert (await put(CHOICE, json={**pick, "over": over})).status == 400

    # Nor does it take the turn of a newer one that still asks its provider.
    asked, answers = asyncio.Event(), asyncio.Event()

    async def slow(_config: Any) -> ProviderStatus:
        asked.set()
        await answers.wait()
        return ProviderStatus(True)

    assert (await put(CHOICE, json={"provider": ""})).status == 200
    monkeypatch.setattr(provider, "check", slow)
    newer = asyncio.ensure_future(put(CHOICE, json=pick))
    await asyncio.wait_for(asked.wait(), FALLBACK_TIMEOUT_SECS)
    older = asyncio.ensure_future(put(CHOICE, json={**pick, "over": seen + 4}))
    await async_wait_until(
        lambda: gateway.audits[-1] == (panel.OP_VOICE_PROVIDER, "denied"),
        describe=lambda: "the older one refused",
    )
    answers.set()
    assert ((await older).status, (await newer).status) == (200, 200)
    assert voice_choice.read().name == provider.name


@pytest.mark.parametrize("first", ["pick", "off"])
@pytest.mark.asyncio
async def test_the_later_of_two_presses_stands_while_the_first_still_writes(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch, first: str
) -> None:
    writes, go, choose = threading.Event(), threading.Event(), voice_choice.choose
    began: list[str] = []

    def held(name: str, label: str = "", **more: bool) -> None:
        began.append(name)
        if len(began) == 1:  # before it has the file, as a worker that got no turn yet
            writes.set()
            go.wait(FALLBACK_TIMEOUT_SECS)
        choose(name, label, **more)

    monkeypatch.setattr(voice_choice, "choose", held)
    names = [provider.name, ""] if first == "pick" else ["", provider.name]
    one = asyncio.ensure_future(gateway.client.put(CHOICE, json={"provider": names[0]}))
    await async_wait_until(writes.is_set, describe=lambda: "the first write")
    agent = panel.desktop_agent_for(gateway.client.app)
    seen = agent.voice_presses
    two = asyncio.ensure_future(gateway.client.put(CHOICE, json={"provider": names[1]}))
    await async_wait_until(lambda: agent.voice_presses > seen, describe=lambda: "the second press")
    for _ in range(20):
        await asyncio.sleep(0)
    go.set()
    assert ((await one).status, (await two).status) == (200, 200)
    assert began == names and voice_choice.read().name == names[1]


@pytest.mark.asyncio
async def test_a_close_the_page_never_answers_gives_the_slot_back(
    gateway: _Gw, monkeypatch: Patch
) -> None:
    async def never(*_args: Any, **_kwargs: Any) -> bool:
        await asyncio.Event().wait()
        return True

    ws = await gateway.open()
    monkeypatch.setattr(mod.LagTolerantWebSocketResponse, "close", never)
    monkeypatch.setattr(mod, "CALL_SECS", 0.05)  # flake-ok: the close never comes
    await ws.send_json({"type": "stop"})
    await async_wait_until(lambda: not mod._open, describe=lambda: "the slot")
    assert (await ws.receive(timeout=FALLBACK_TIMEOUT_SECS)).type != web.WSMsgType.TEXT


@pytest.mark.parametrize("asked", ["acme-live", "the-one-before"])
@pytest.mark.asyncio
async def test_a_grant_that_goes_during_the_handshake_starts_no_provider(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch, asked: str
) -> None:
    """Also for a provider that is not the choice now: with Computer Use off the page may
    not go on over speech-to-text either."""
    prepare = mod.LagTolerantWebSocketResponse.prepare

    async def late(self: Any, request: web.Request) -> Any:
        mod.end_open_sessions(duplex_voice.CODE_OFF)
        return await prepare(self, request)

    monkeypatch.setattr(mod.LagTolerantWebSocketResponse, "prepare", late)
    assert await gateway.turned_away(asked) == duplex_voice.CODE_OFF
    assert provider.sessions == []


@pytest.mark.asyncio
async def test_a_provider_that_can_not_open_a_session_is_told_and_audited(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    monkeypatch.setattr(provider, "open_session", lambda _stt: 1 / 0)
    ws = await gateway.client.ws_connect(VOICE)
    assert (await _frame(ws))["code"] == duplex_voice.CODE_FAILED
    assert await _closed(ws)
    assert gateway.audits == [(panel.OP_VOICE, "started"), (panel.OP_VOICE, "error")]


@pytest.mark.asyncio
async def test_a_check_that_hangs_is_a_no_and_so_is_a_watch_that_ends(
    gateway: _Gw, monkeypatch: Patch
) -> None:
    monkeypatch.setattr(mod, "CHECK_SECS", 0)
    ws, go = await gateway.open(), threading.Event()
    agent = panel.desktop_agent_for(gateway.client.app)
    with monkeypatch.context() as m:
        m.setattr(mod, "ANSWER_SECS", 0)
        m.setattr(agent, "read_facts", lambda: go.wait(FALLBACK_TIMEOUT_SECS))
        assert (await _frame(ws))["code"] == duplex_voice.CODE_OFF
        # At the handshake too, and nothing is read again before the page is told.
        m.setattr(mod.KiroCrewConfig, "load", lambda: go.wait(FALLBACK_TIMEOUT_SECS))
        assert await gateway.turned_away() == duplex_voice.CODE_OFF
        go.set()
    ws = await gateway.open()
    monkeypatch.setattr(mod, "_grant", lambda *_args: 1 / 0)
    assert (await _frame(ws))["code"] == duplex_voice.CODE_OFF
    await ws.close()


def test_a_read_waits_for_a_write_under_way(provider: _Acme, monkeypatch: Patch) -> None:
    """A write that fails puts the old record back; nobody may take the emptied file for it."""
    seen: list[str] = []
    reader = threading.Thread(target=lambda: seen.append(voice_choice.read().name))

    def emptied(path: Any, *_args: Any, **_kwargs: Any) -> None:
        record = path.read_bytes()
        path.write_bytes(b"")
        reader.start()
        reader.join(0.05)  # it waits for the lock, so it is still going  # flake-ok: no verdict
        path.write_bytes(record)
        raise OSError("disk full")

    monkeypatch.setattr(voice_choice, "rewrite_in_place", emptied)
    with pytest.raises(OSError):
        voice_choice.choose("")
    reader.join(FALLBACK_TIMEOUT_SECS)
    assert seen == [provider.name]


@pytest.mark.asyncio
async def test_a_provider_that_swallows_every_cancellation_gives_its_slot_back(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    done = asyncio.Event()

    async def stuck(*_args: Any) -> Any:
        while not done.is_set():
            try:
                await done.wait()
            except asyncio.CancelledError:
                pass

    monkeypatch.setattr(duplex_voice, "CALL_SECS", 0.01)  # flake-ok: every call here hangs
    for name in ("send_audio", "interrupt", "end_audio", "close"):
        monkeypatch.setattr(_Session, name, stuck)
    ws = await gateway.open()
    await ws.send_bytes(PCM)
    assert (await _frame(ws))["code"] == duplex_voice.CODE_FAILED
    await async_wait_until(lambda: not mod._open, describe=lambda: "the slot")
    assert await _closed(ws)
    done.set()


@pytest.mark.asyncio
async def test_a_withdrawal_stops_the_microphone_before_the_page_is_told() -> None:
    """The write can wait for the page; not one more sound reaches the provider meanwhile."""
    told, written = asyncio.Event(), asyncio.Event()

    class Page:
        closed = False

        async def receive(self) -> Any:  # before ``ready``: the page only waits
            await asyncio.Event().wait()

        def __aiter__(self) -> Any:
            return self

        async def __anext__(self) -> Any:
            await asyncio.sleep(0)
            return SimpleNamespace(type=web.WSMsgType.BINARY, data=PCM)

        async def send_json(self, frame: dict[str, Any]) -> None:
            if frame["type"] == "error":
                told.set()
                await written.wait()

    session, ended = _Session(_Acme()), asyncio.get_running_loop().create_future()
    run = asyncio.ensure_future(
        duplex_voice.run_session(
            Page(), session, ends_utterances=True, silence_ms=700, ended=ended  # type: ignore[arg-type]
        )
    )
    await async_wait_until(lambda: session.audio, describe=lambda: "the microphone")
    ended.set_result(duplex_voice.CODE_OFF)
    await asyncio.wait_for(told.wait(), FALLBACK_TIMEOUT_SECS)
    heard = len(session.audio)
    for _ in range(20):
        await asyncio.sleep(0)
    assert len(session.audio) == heard
    written.set()
    assert await run == "revoked"


NESTED = pytest.param("[" * 200_000, id="nested")


@pytest.mark.asyncio
async def test_a_choice_that_can_not_be_read_is_an_error_and_nothing_listens(
    gateway: _Gw,
) -> None:
    path = loader_locations.duplex_voice_choice_path()
    path.unlink()
    path.mkdir()
    assert await gateway.turned_away() == duplex_voice.CODE_OFF
    answer = await gateway.client.get(CHOICE)
    assert (answer.status, (await answer.json())["code"]) == (503, mod.ERR_UNREAD)


@pytest.mark.parametrize("raw", [None, "{}", "", "{", "[]", '{"provider": 1}', NESTED])
@pytest.mark.asyncio
async def test_no_record_or_a_damaged_one_is_no_choice(gateway: _Gw, raw: "str | None") -> None:
    path = loader_locations.duplex_voice_choice_path()
    path.unlink()
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    assert voice_choice.read() == voice_choice.Choice()
    assert await gateway.turned_away() == duplex_voice.CODE_REVOKED
    answer = await gateway.client.get(CHOICE)
    assert (answer.status, (await answer.json())["chosen"]) == (200, "")


def test_with_a_choice_nobody_can_read_the_state_lets_nothing_listen(monkeypatch: Patch) -> None:
    def unread() -> Any:
        raise PermissionError("not yours")

    monkeypatch.setattr(panel, "voice_input", lambda _cfg: True)
    assert panel.read_facts().voice_input is True
    monkeypatch.setattr(voice_choice, "read", unread)
    facts = panel.read_facts()
    assert (facts.duplex_voice, facts.voice_input) == ("", False)


def test_the_agent_can_not_write_the_choice() -> None:
    from kiro_crew import sandbox
    from kiro_crew.security.paths import is_sensitive_path

    leaf = "duplex_voice_choice.json"
    assert leaf in sandbox._CREW_READONLY_LEAVES
    assert leaf in sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES
    assert is_sensitive_path(f"~/.kiro/crew/{leaf}") is True


@pytest.mark.parametrize("names", [("off",), ("Acme",), ("a", "a"), ("",)])
def test_boot_refuses_a_bad_duplex_name(names: tuple[str, ...]) -> None:
    registry = _Registry(*(SimpleNamespace(name=n, description="Kept nowhere.") for n in names))
    with pytest.raises(PlatformCompositionError):
        speech_providers.validate_speech_registry(registry)


@pytest.mark.parametrize("said", [None, 5, "", " \n", "x" * 201])
def test_boot_refuses_a_provider_that_does_not_say_where_the_sound_goes(said: Any) -> None:
    with pytest.raises(PlatformCompositionError, match="description"):
        speech_providers.validate_speech_registry(
            _Registry(SimpleNamespace(name="acme", description=said))
        )
    speech_providers.validate_speech_registry(
        _Registry(SimpleNamespace(name="acme", description="x" * 200))
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://acme.example",
        "https://",
        "https://acme.example/a b",
        "javascript:alert(1)",
        "",
        5,
        "https://acme.example/" + "x" * 280,
        "https://acme.example:84443/voice",
        "https://acme.example:x/voice",
        "https://me:pw@acme.example/voice",
        "https://acme..example/voice",
        "https://-/voice",
        "https://1.2.3/voice",
        "https://acme.example\\voice",
        "HTTPS://acme.example/voice",
        "https://acm\u00e9.example/voice",
    ],
)
def test_boot_refuses_a_page_settings_may_not_link_to(url: Any) -> None:
    acme = SimpleNamespace(name="acme", description="Kept nowhere.", learn_more_url=url)
    with pytest.raises(PlatformCompositionError, match="learn_more_url"):
        speech_providers.validate_speech_registry(_Registry(acme))


@pytest.mark.asyncio
async def test_settings_gets_the_providers_page_or_none(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    async def page() -> str:
        (row,) = (await (await gateway.client.get(CHOICE)).json())["providers"]
        return row["learn_more_url"]

    assert await page() == ""
    url = "https://voice.acme-live.example:8443/voice?lang=en#kept"
    monkeypatch.setattr(provider, "learn_more_url", url, raising=False)
    speech_providers.validate_speech_registry(_Registry(provider))
    assert await page() == url


@pytest.mark.asyncio
async def test_settings_gets_the_providers_own_sentence_redacted_on_one_line(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    async def said() -> str:
        (row,) = (await (await gateway.client.get(CHOICE)).json())["providers"]
        return row["description"]

    assert await said() == "Acme's cloud service. Sound is not kept after the conversation."
    provider.description = f"Acme's\n cloud, {SAMPLE_SLACK_BOT_TOKEN}. " + "x" * 300
    text = await said()
    assert text.startswith("Acme's cloud, ") and len(text) == 200
    assert SAMPLE_SLACK_BOT_TOKEN not in text
    # Two words the pattern of an edition names, together only once on one line.
    monkeypatch.setattr(mod, "redact_via_context", lambda t: t.replace("Project Cedar", "[masked]"))
    provider.description = "Runs in Project\nCedar."
    assert await said() == "Runs in [masked]."


# ── a turn ──


@pytest.mark.asyncio
async def test_one_turn(gateway: _Gw, provider: _Acme) -> None:
    ws = await gateway.open()
    (session,) = provider.sessions
    await ws.send_bytes(PCM)
    session.push(Transcript("what is", False))
    session.push(Transcript("", False))
    session.push(Transcript(" what is left? ", True))
    session.push(UtteranceEnd())
    assert await _frame(ws) == {"type": "partial", "text": "what is"}
    assert await _frame(ws) == {"type": "partial", "text": ""}  # taken back
    assert await _frame(ws) == {"type": "final", "text": "what is left?"}
    assert await _frame(ws) == {"type": "endpoint", "complete": True}
    provider.readings["You have 2 tests left."] = "You have two tests left."
    await _say(ws, "a", "You have 2 tests left.")
    spoken = {"type": "speech", "id": "a", "audio": B64, "words": "You have two tests left."}
    assert await _frame(ws) == spoken
    assert await _said(ws, "a") == ([], "done")
    await ws.send_json({"type": "stop"})
    assert await _closed(ws)
    assert session.audio == [PCM] and session.closed == 1
    assert gateway.audits == [(panel.OP_VOICE, "started"), (panel.OP_VOICE, "ok")]


@pytest.mark.asyncio
async def test_core_ends_the_utterance_when_the_provider_does_not(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    provider.ends_utterances = False
    monkeypatch.setattr(duplex_voice._VadEndpointer, "_wait", lambda _self, _d: asyncio.sleep(0))
    ws = await gateway.open()
    provider.sessions[0].push(UtteranceEnd())
    provider.sessions[0].push(Transcript("stop it", True))
    assert (await _frame(ws))["type"] == "final"
    assert await _frame(ws) == {"type": "endpoint", "complete": True}
    await ws.close()


@pytest.mark.asyncio
async def test_secrets_are_redacted_both_ways(gateway: _Gw, provider: _Acme) -> None:
    ws = await gateway.open()
    provider.sessions[0].push(Transcript(f"key {SAMPLE_SLACK_BOT_TOKEN}", True))
    assert SAMPLE_SLACK_BOT_TOKEN not in (await _frame(ws))["text"]
    await ws.send_json({"type": "say", "id": "a", "text": f"It is {SAMPLE_SLACK_BOT_TOKEN}."})
    assert SAMPLE_SLACK_BOT_TOKEN not in (await _frame(ws, sentences=True))["text"]
    assert await _said(ws, "a") == ([], "fallback")
    assert provider.sessions[0].said == []
    await ws.close()


@pytest.mark.asyncio
async def test_the_editions_own_patterns_are_redacted_too(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    """After the markup is out as well: taking it out can join what the pattern looks for."""
    monkeypatch.setattr(
        duplex_voice, "redact_via_context", lambda text: text.replace("ACME-1", "[masked]")
    )
    ws = await gateway.open()
    provider.sessions[0].push(Transcript("use ACME-1", True))
    assert (await _frame(ws))["text"] == "use [masked]"
    await _say(ws, "a", "Use ACME**-1** now.")
    # The page gives text-to-speech this form too.
    assert await _frame(ws, sentences=True) == {
        "type": "sentence",
        "id": "a",
        "text": "Use [masked] now.",
    }
    # The mark has brackets, so text-to-speech reads the sentence.
    assert await _said(ws, "a") == ([], "fallback")
    assert provider.sessions[0].said == []
    await ws.close()


@pytest.mark.parametrize(
    ("last", "how"),
    [
        ([None], "ok"),
        ([Ended("done")], "ok"),
        ([Ended("gone")], "error"),
        ([asyncio.CancelledError()], "error"),
        ([], "error"),
        ([SimpleNamespace, None], "error"),
    ],
)
@pytest.mark.asyncio
async def test_a_stop_waits_for_the_last_words_and_says_when_they_may_be_missing(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch, last: list[Any], how: str
) -> None:
    if not last:  # they never end
        monkeypatch.setattr(duplex_voice, "DRAIN_SECS", 0.2)  # flake-ok: nothing else comes
    provider.last_words = [Transcript("the last words", True), *last]
    if last and last[0] is SimpleNamespace:
        monkeypatch.setattr(_Session, "end_audio", lambda self: 1 / 0)
        provider.last_words = []
    ws = await gateway.open()
    await ws.send_json({"type": "stop"})
    if provider.last_words:
        assert await _frame(ws) == {"type": "final", "text": "the last words"}
    if how == "error":
        assert (await _frame(ws))["code"] == duplex_voice.CODE_FAILED
    assert await _closed(ws)
    assert gateway.audits[-1] == (panel.OP_VOICE, how)


@pytest.mark.parametrize("finishes", [True, False])
@pytest.mark.asyncio
async def test_a_withdrawal_while_the_last_words_settle_is_told_and_audited_as_one(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch, finishes: bool
) -> None:
    """Also when the provider ends its events in the same moment, its call not back yet."""
    settling = asyncio.Event()

    async def settles(session: _Session) -> None:
        settling.set()
        if finishes:
            session.push(None)
        await asyncio.Event().wait()

    monkeypatch.setattr(_Session, "end_audio", settles)
    monkeypatch.setattr(duplex_voice, "CALL_SECS", FALLBACK_TIMEOUT_SECS)
    ws = await gateway.open()
    await ws.send_json({"type": "stop"})
    await asyncio.wait_for(settling.wait(), FALLBACK_TIMEOUT_SECS)
    panel.computer_use_turned_off()
    # Its own code: a failure would have the page leave the provider out from now on.
    assert (await _frame(ws))["code"] == duplex_voice.CODE_OFF
    assert await _closed(ws)
    assert gateway.audits[-1] == (panel.OP_VOICE, "revoked")


@pytest.mark.asyncio
async def test_the_page_hears_of_the_end_before_the_provider_is_closed(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    monkeypatch.setattr(duplex_voice, "CALL_SECS", FALLBACK_TIMEOUT_SECS)
    provider.may_close.clear()
    ws = await gateway.open()
    provider.sessions[0].push(Ended("gone"))
    assert (await _frame(ws))["code"] == duplex_voice.CODE_FAILED
    provider.may_close.set()
    assert await _closed(ws)


@pytest.mark.asyncio
async def test_markup_is_not_read(gateway: _Gw, provider: _Acme) -> None:
    ws = await gateway.open()
    await _say(ws, "a", "It is **done**.")
    assert await _said(ws, "a") == ([B64], "done")
    await _say(ws, "b", "[OPTIONS: Yes | No]")
    assert await _said(ws, "b") == ([], "done")
    # The page splits at the full stop, so the quote that closes it comes alone.
    await _say(ws, "c", "”")
    assert await _said(ws, "c") == ([], "done")
    # A sign, or plain quotes, can be the whole answer.
    for answer in ("%", '"""'):
        await _say(ws, "d", answer)
        assert await _said(ws, "d") == ([], "fallback")
    assert provider.sessions[0].said == [("a", "It is done.")]
    await ws.close()


# ── the two rules, and the fall back ──


@pytest.mark.asyncio
async def test_speech_nobody_asked_for_is_dropped_and_the_words_still_come(
    gateway: _Gw, provider: _Acme
) -> None:
    ws = await gateway.open()
    (session,) = provider.sessions
    session.speak("", "I do not have that information.")
    session.speak("other", "Sure!")
    session.push(SpeechEnd("other"))
    session.push(Transcript("what time is it", True))
    assert await _frame(ws) == {"type": "final", "text": "what time is it"}
    await ws.close()


@pytest.mark.asyncio
async def test_other_words_are_not_played_and_the_next_sentence_goes_on(
    gateway: _Gw, provider: _Acme
) -> None:
    ws = await gateway.open()
    provider.readings["I did not send it."] = "I did send it."
    await _say(ws, "a", "I did not send it.")
    await _say(ws, "b", "The draft is open.")
    assert await _said(ws, "a") == ([], "fallback")
    assert await _said(ws, "b") == ([B64], "done")
    assert provider.sessions[0].interrupts == 1
    await ws.close()


@pytest.mark.parametrize("sentence", ["Meet at 6:05.", "It costs $5.", "Open a/b.py.", "Run (it)."])
@pytest.mark.asyncio
async def test_a_sentence_no_reading_can_pass_is_never_asked_for(sentence: str) -> None:
    """Its fallback comes at once, also while the provider is busy with another one."""
    speaker, session, sent = _quiet_on_done()
    await speaker.say("a", "Done.")
    await speaker.say("b", sentence)
    assert sent[-1] == {"type": "said", "id": "b", "reason": "fallback"}
    await speaker.on_speech(Speech("a", "Done.", PCM, 24000))
    await speaker.on_end(SpeechEnd("a"))
    assert sent[-1] == {"type": "said", "id": "a", "reason": "done"}
    assert session.said == [("a", "Done.")] and session.interrupts == 0
    await speaker.aclose()


@pytest.mark.asyncio
async def test_a_silent_sentence_falls_back_and_its_late_audio_is_dropped(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    monkeypatch.setattr(duplex_voice, "FIRST_AUDIO_SECS", 0)
    ws = await gateway.open()
    provider.readings["构建已经通过。"] = None
    await _say(ws, "a", "构建已经通过。")
    assert await _said(ws, "a") == ([], "fallback")
    provider.sessions[0].speak("a", "构建已经通过。")
    monkeypatch.setattr(duplex_voice, "FIRST_AUDIO_SECS", FALLBACK_TIMEOUT_SECS)
    await _say(ws, "b", "Done.")
    assert await _said(ws, "b") == ([B64], "done")
    await ws.close()


@pytest.mark.asyncio
async def test_the_page_hears_of_a_silent_sentence_before_the_provider_has_stopped() -> None:
    """And the next sentence waits for that stop, so the stop never lands on it."""
    speaker, session, sent = _quiet_on_done()
    stopping, stopped = asyncio.Event(), asyncio.Event()

    async def slow() -> None:
        stopping.set()
        await stopped.wait()

    session.interrupt = slow  # type: ignore[method-assign]
    await speaker.say("a", "Done.")
    speaker._time_up()
    await asyncio.wait_for(stopping.wait(), FALLBACK_TIMEOUT_SECS)
    assert sent[-1] == {"type": "said", "id": "a", "reason": "fallback"}
    await speaker.say("b", "Ready.")
    assert session.said == [("a", "Done.")]
    stopped.set()
    await asyncio.gather(*speaker._tasks)
    assert session.said == [("a", "Done."), ("b", "Ready.")]
    await speaker.aclose()


@pytest.mark.asyncio
async def test_a_sentence_ended_with_no_audio_falls_back(gateway: _Gw, provider: _Acme) -> None:
    ws = await gateway.open()
    await _asked(ws, provider.sessions[0], "Done.")
    provider.sessions[0].push(SpeechEnd("a"))
    assert await _said(ws, "a") == ([], "fallback")
    await ws.close()


@pytest.mark.parametrize("more", ["Anything else?", ""])
@pytest.mark.asyncio
async def test_more_than_the_sentence_is_cut(gateway: _Gw, provider: _Acme, more: str) -> None:
    ws = await gateway.open()
    (session,) = provider.sessions
    await _asked(ws, session, "Done.")
    session.speak("a", "Done.")
    session.speak("a", more, PCM * 1300)  # 13 seconds
    # Not "done": a question in it was not heard to its end.
    assert await _said(ws, "a") == ([B64], "interrupted")
    session.provider.readings["Ready."] = None
    await _say(ws, "b", "Ready.")
    await async_wait_until(lambda: len(session.said) == 2, describe=lambda: "b to be asked for")
    session.speak("b", "Ready.", PCM * 1400)  # too long at once: nothing of it was heard
    assert await _said(ws, "b") == ([], "fallback")
    await async_wait_until(lambda: session.interrupts == 2, describe=lambda: "the second stop")
    await ws.close()


@pytest.mark.asyncio
async def test_a_piece_that_comes_right_at_the_deadline_is_too_late() -> None:
    """The deadline claims the sentence at once, before the step that says so has run."""
    speaker, _session, sent = _quiet_on_done()
    await speaker.say("a", "Done.")
    speaker._time_up()
    await speaker.on_speech(Speech("a", "Done.", PCM, 24000))
    await speaker.on_end(SpeechEnd("a"))
    await asyncio.gather(*speaker._tasks)
    assert [f.get("reason", f["type"]) for f in sent] == ["sentence", "fallback"]
    await speaker.aclose()


# ── a barge-in ──


@pytest.mark.asyncio
async def test_an_interrupt_stops_every_sentence_asked_for_so_far(
    gateway: _Gw, provider: _Acme
) -> None:
    ws = await gateway.open()
    (session,) = provider.sessions
    provider.readings.update({"One.": None, "Two.": None})
    await _say(ws, "a", "One.")
    await _say(ws, "b", "Two.")
    await ws.send_json({"type": "interrupt"})
    await _say(ws, "c", "Three.")
    assert await _said(ws, "c") == ([B64], "done")
    session.speak("a", "One.")
    session.push(Transcript("wait", False))
    assert await _frame(ws) == {"type": "partial", "text": "wait"}
    assert [say_id for say_id, _ in session.said] == ["a", "c"]
    assert session.interrupts == 1
    await ws.close()


@pytest.mark.asyncio
async def test_the_providers_own_stop_ends_that_sentence_alone(
    gateway: _Gw, provider: _Acme
) -> None:
    ws = await gateway.open()
    (session,) = provider.sessions
    await _asked(ws, session, "One.", "Two.")
    session.speak("a", "One.")
    session.push(SpeechEnd("a", "interrupted"))
    assert await _said(ws, "a") == ([B64], "interrupted")
    assert await _said(ws, "b") == ([B64], "done")
    assert session.interrupts == 0
    await ws.close()


# ── an error ──


async def _provider_ends(ws: Any, session: _Session) -> None:
    session.push(Ended("gone", "they said hello"))


async def _audio_refused(ws: Any, session: _Session) -> None:
    session.provider.takes_audio = False
    await ws.send_bytes(PCM)


async def _bad_audio(ws: Any, session: _Session) -> None:
    await _asked(ws, session, "Done.")
    session.speak("a", "Done.", b"\x00")


async def _stalled(ws: Any, session: _Session) -> None:
    await _asked(ws, session, "Done.")
    session.speak("a", "Done.")
    assert (await _frame(ws))["type"] == "speech"


@pytest.mark.parametrize("fail", [None, _provider_ends, _audio_refused, _bad_audio, _stalled])
@pytest.mark.asyncio
async def test_a_failure_ends_the_session_with_one_code_and_logs_no_words(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch, caplog: pytest.LogCaptureFixture, fail: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(duplex_voice, "STALL_SECS", 0)
    if fail is None:
        provider.problem = "they said hello"
        ws = await gateway.client.ws_connect(VOICE)
    else:
        ws = await gateway.open()
        await fail(ws, provider.sessions[0])
    frame = await _frame(ws)
    assert frame == {
        "type": "error",
        "code": duplex_voice.CODE_FAILED,
        "message": duplex_voice.CODE_FAILED,
    }
    assert await _closed(ws)
    assert provider.sessions[0].closed == 1
    assert gateway.audits[-1] == (panel.OP_VOICE, "error")
    assert "hello" not in caplog.text and "Done." not in caplog.text


@pytest.mark.asyncio
async def test_the_session_has_a_longest_time(
    gateway: _Gw, provider: _Acme, monkeypatch: Patch
) -> None:
    monkeypatch.setattr(duplex_voice, "MAX_SESSION_SECS", 0)
    ws = await gateway.client.ws_connect(VOICE)
    assert (await _frame(ws))["max_duration_ms"] == 0
    assert (await _frame(ws))["code"] == duplex_voice.CODE_CAP
    await ws.close()
    assert gateway.audits[-1] == (panel.OP_VOICE, "timeout")


@pytest.mark.parametrize(
    "frame",
    [
        "{",
        "[]",
        json.dumps({"type": "other"}),
        json.dumps({"type": "say", "id": "", "text": "x"}),
        json.dumps({"type": "say", "id": "a", "text": ""}),
        json.dumps({"type": "say", "id": "a", "text": "x" * 2001}),
        "x" * (duplex_voice.MAX_TEXT_FRAME_BYTES + 1),
        b"\x00",
    ],
)
@pytest.mark.asyncio
async def test_a_malformed_frame_ends_the_session(
    gateway: _Gw, provider: _Acme, frame: Any
) -> None:
    ws = await gateway.open()
    await (ws.send_bytes(frame) if isinstance(frame, bytes) else ws.send_str(frame))
    assert await _closed(ws)
    assert provider.sessions[0].said == [] and provider.sessions[0].closed == 1


@pytest.mark.parametrize("how", ["withdrawn", "confirmed again"])
@pytest.mark.asyncio
async def test_a_changed_aws_confirmation_ends_cores_own_provider_alone(
    monkeypatch: Patch, tmp_path: Any, how: str
) -> None:
    """The microphone goes to the account confirmed before, until the session ends."""

    async def probe(_profile: str, _region: str, **_more: Any) -> aws_consent.Identity:
        return aws_consent.Identity(ok=True, account="123456789012")

    monkeypatch.setattr(aws_consent, "aws_consent_path", lambda: tmp_path / "consent.json")
    monkeypatch.setattr(aws_consent, "probe_identity", probe)
    monkeypatch.setattr(consent, "is_owner_dashboard_request", lambda _request: True)
    body = {"service": aws_consent.SERVICE_BEDROCK_VOICE, "expectedAccount": "123456789012"}
    for side in ("expected", "target"):
        body |= {f"{side}Profile": "voice", f"{side}Region": "us-east-1"}
    app = web.Application()
    app.router.add_get("/consent", consent.api_aws_consent_get)
    app.router.add_post("/consent", consent.api_aws_consent_post)
    app.router.add_delete("/consent", consent.api_aws_consent_delete)
    loop = asyncio.get_running_loop()
    own, other = loop.create_future(), loop.create_future()
    monkeypatch.setattr(mod, "_open", {own: speech_providers.DUPLEX_BUILTIN, other: "acme-live"})
    async with TestClient(TestServer(app)) as client:
        # It needs the account's name, and a region that has the model.
        for bad in ({"targetProfile": ""}, {"targetRegion": "eu-west-1"}):
            assert (await client.post("/consent", json={**body, **bad})).status == 400
        assert not own.done()
        # With no profile named there is no account to show, so AWS is not asked for one.
        probe_was, asked = aws_consent.probe_identity, []
        monkeypatch.setattr(aws_consent, "probe_identity", lambda *a, **_k: asked.append(a))
        nothing = await client.get("/consent", params={"service": body["service"]})
        assert (await nothing.json())["identityResolved"] is False and asked == []
        monkeypatch.setattr(aws_consent, "probe_identity", probe_was)
        if how == "withdrawn":
            answer = await client.delete("/consent", params={"service": body["service"]})
        else:
            answer = await client.post("/consent", json=body)
        assert answer.status == 200, await answer.text()
    # The owner's own change: the page asks the same provider again the next time.
    assert own.done() and own.result() == duplex_voice.CODE_REVOKED and not other.done()


@pytest.mark.parametrize("waits", ["its target is read", "AWS answers"])
@pytest.mark.parametrize("then", ["another account", "withdrawn"])
@pytest.mark.asyncio
async def test_an_older_aws_confirmation_that_ends_last_brings_no_account_back(
    monkeypatch: Patch, tmp_path: Any, then: str, waits: str
) -> None:
    """The voice, and its bill, go to the account the person chose last."""
    answered, asked = asyncio.Event(), asyncio.Event()
    read_target = consent._effective_target

    async def wait(profile: str, here: str) -> None:
        if (profile, waits) == ("old", here):
            asked.set()
            await answered.wait()

    async def target(service: str, requested: Any = None) -> tuple[str, str]:
        found = await read_target(service, requested)
        await wait(found[0], "its target is read")
        return found

    async def probe(profile: str, _region: str, **_more: Any) -> aws_consent.Identity:
        await wait(profile, "AWS answers")
        return aws_consent.Identity(ok=True, account="123456789012")

    monkeypatch.setattr(consent, "_effective_target", target)
    monkeypatch.setattr(aws_consent, "aws_consent_path", lambda: tmp_path / "consent.json")
    monkeypatch.setattr(aws_consent, "probe_identity", probe)
    monkeypatch.setattr(consent, "is_owner_dashboard_request", lambda _request: True)
    voice = aws_consent.SERVICE_BEDROCK_VOICE

    def press(profile: str) -> dict[str, str]:
        body = {"service": voice, "expectedAccount": "123456789012"}
        for side in ("expected", "target"):
            body |= {f"{side}Profile": profile, f"{side}Region": "us-east-1"}
        return body

    app = web.Application()
    app.router.add_post("/consent", consent.api_aws_consent_post)
    app.router.add_delete("/consent", consent.api_aws_consent_delete)
    async with TestClient(TestServer(app)) as client:
        older = asyncio.ensure_future(client.post("/consent", json=press("old")))
        await await_until(asked, what="the older confirmation waits")
        if then == "withdrawn":
            newer = await client.delete("/consent", params={"service": voice})
        else:
            newer = await client.post("/consent", json=press("new"))
        assert newer.status == 200, await newer.text()
        answered.set()
        late = await await_until(older, what="the older confirmation's answer")
        assert (late.status, (await late.json())["code"]) == (409, "aws_consent_stale_confirmation")
    grant = aws_consent.read_grant(voice)
    assert (grant.profile if grant else "") == ("" if then == "withdrawn" else "new")


@pytest.mark.asyncio
async def test_a_confirmation_replaced_by_hand_ends_cores_own_session(
    provider: _Acme, monkeypatch: Patch
) -> None:
    """The watch compares the record with the one the session was let in with."""
    provider.name = speech_providers.DUPLEX_BUILTIN  # type: ignore[misc]
    voice_choice.choose(provider.name)
    _write_stt({"enabled": True})
    agent: Any = SimpleNamespace(read_facts=panel.read_facts)
    session = SimpleNamespace(still_confirmed=lambda: stands)
    ended: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    stands = True
    assert mod._withdrawn(agent, provider.name, [], session) == ""
    stands = False
    await mod._end_with_grants(agent, provider.name, ended, session)
    assert ended.result() == duplex_voice.CODE_REVOKED
