"""Amazon Nova Sonic as core's own duplex voice provider: start, refusals, a turn, a stop, the end.

The service is a fake one behind the provider's one seam, ``_Stream``. It takes the events the
provider sends and answers with the events recorded from the real one. The signed stream itself
is checked against the classes of ``amazon-transcribe`` where they are installed.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Optional

import pytest
import pytest_asyncio

from kiro_crew import aws_consent, duplex_nova, speech_providers
from kiro_crew.dashboard import duplex_voice
from kiro_crew.platform.interfaces import (
    DUPLEX_ACCOUNT_WAITS,
    DUPLEX_NO_ANSWER,
    DUPLEX_NO_PERMISSION,
    DUPLEX_NOT_READY,
    DUPLEX_TOO_MANY,
    Ended,
    Speech,
    SpeechEnd,
    Transcript,
    UtteranceEnd,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

Patch = pytest.MonkeyPatch
VOICE = aws_consent.SERVICE_BEDROCK_VOICE
ACCOUNT = "123456789012"
PCM = b"\x01\x00" * 240


class _Service:
    """The provider's stream, with the model's side in the test's hands."""

    def __init__(self) -> None:
        self.region = ""
        self.keys: Any = None
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.answer: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.answer.set_result("")
        self.closed = 0
        self.broken = False

    def __call__(self, region: str, keys: Any) -> "_Service":
        self.region, self.keys = region, keys
        return self

    async def connect(self) -> None: ...

    async def send(self, event: dict[str, Any]) -> None:
        if self.broken:
            raise OSError("closed")
        ((kind, body),) = event.items()
        self.sent.append((kind, body))

    async def accepted(self) -> None:
        if word := await self.answer:
            raise duplex_nova.Refused(word)

    async def receive(self) -> AsyncIterator[dict[str, Any]]:
        while (event := await self.queue.get()) is not None:
            if isinstance(event, Exception):
                raise event
            yield event

    async def close(self) -> None:
        self.closed += 1

    # What the model sends, in the order and the shape measured on the real one.

    def tell(self, kind: str, **body: Any) -> None:
        self.queue.put_nowait({kind: body})

    def part(self, part: str, role: str, kind: str, stage: str = "") -> None:
        more = {"additionalModelFields": json.dumps({"generationStage": stage})} if stage else {}
        self.tell("contentStart", contentId=part, role=role, type=kind, **more)

    def hears(self, words: str) -> None:
        self.tell("userSpeechStart")
        self.tell("userSpeechEnd")
        self.part("u", "USER", "TEXT", "FINAL")
        self.tell("textOutput", contentId="u", content=words)
        self.tell("contentEnd", contentId="u", type="TEXT", stopReason="PARTIAL_TURN")
        self.tell("toolUse", toolUseId="t1", content=json.dumps({"request": words}))

    def reads(self, words: str, *, pieces: int = 2, stop: str = "END_TURN") -> None:
        self.part("s", "ASSISTANT", "TEXT", "SPECULATIVE")
        self.tell("textOutput", contentId="s", content=words)
        self.tell("contentEnd", contentId="s", type="TEXT", stopReason="PARTIAL_TURN")
        self.part("a", "ASSISTANT", "AUDIO")
        for _ in range(pieces):
            self.tell("audioOutput", contentId="a", content=base64.b64encode(PCM).decode())
        self.tell("contentEnd", contentId="a", type="AUDIO", stopReason=stop)
        self.part("f", "ASSISTANT", "TEXT", "FINAL")
        self.tell("textOutput", contentId="f", content=words)

    def asked(self, kind: str) -> list[dict[str, Any]]:
        return [body for name, body in self.sent if name == kind]


@pytest.fixture(autouse=True)
def _own_consent_file(tmp_path: Path, _floor_monkeypatch: Patch) -> None:
    _floor_monkeypatch.setattr(aws_consent, "aws_consent_path", lambda: tmp_path / "consent.json")


@pytest_asyncio.fixture
async def service(monkeypatch: Patch) -> _Service:
    fake = _Service()
    monkeypatch.setattr(duplex_nova, "_Stream", fake)
    return fake


def _confirmed(profile: str = "voice", region: str = "us-west-2") -> None:
    aws_consent.record_grant(
        VOICE, profile=profile, region=region, account=ACCOUNT, arn="arn", granted_at="now"
    )


@pytest.fixture(autouse=True)
def account(_floor_monkeypatch: Patch) -> SimpleNamespace:
    """AWS as ``boto3`` answers: whose keys a profile holds. ``then`` runs before the answer."""
    seen = SimpleNamespace(is_=ACCOUNT, profiles=[], signed_with=[], then=lambda: None)

    class Session:
        def __init__(self, profile_name: str) -> None:  # never the ambient one
            seen.profiles.append(profile_name)

        def get_credentials(self) -> Any:
            keys = SimpleNamespace(access_key="AKIDEXAMPLE", secret_key="not-a-key", token="t")
            return SimpleNamespace(get_frozen_credentials=lambda: keys)

        def client(self, name: str, **config: Any) -> Any:
            assert name == "sts"
            seen.signed_with.append(config["aws_access_key_id"])
            return SimpleNamespace(get_caller_identity=self._who)

        def _who(self) -> dict[str, str]:
            seen.then()
            if not seen.is_:
                raise OSError("no answer")
            return {"Account": seen.is_}

    _floor_monkeypatch.setattr("kiro_crew.transcribe.boto3", SimpleNamespace(Session=Session))
    _floor_monkeypatch.setattr(aws_consent, "audit_decision", lambda *_a, **_k: None)
    return seen


@pytest_asyncio.fixture
async def session(service: _Service) -> AsyncIterator[duplex_nova.NovaSession]:
    _confirmed()
    opened = duplex_nova.PROVIDER.open_session(None)
    assert await opened.start() is None
    yield opened
    await opened.close()


async def _next(events: AsyncIterator[Any], count: int) -> list[Any]:
    async def take() -> list[Any]:
        return [await anext(events) for _ in range(count)]

    return await asyncio.wait_for(take(), FALLBACK_TIMEOUT_SECS)


async def _all(events: AsyncIterator[Any]) -> list[Any]:
    async def take() -> list[Any]:
        return [event async for event in events]

    return await asyncio.wait_for(take(), FALLBACK_TIMEOUT_SECS)


# ── the start ──


@pytest.mark.asyncio
async def test_it_opens_with_the_confirmed_profile_and_region(
    session: duplex_nova.NovaSession, service: _Service, account: SimpleNamespace
) -> None:
    assert account.profiles == ["voice"] and service.region == "us-west-2"
    # Taken once: the keys that were asked for their account are the ones that sign the stream.
    assert account.signed_with == [service.keys.access_key] == ["AKIDEXAMPLE"]
    kinds = [kind for kind, _ in service.sent if kind != "audioInput"]
    text = ["contentStart", "textInput", "contentEnd"]
    assert kinds == ["sessionStart", "promptStart", *text, "contentStart"]
    assert service.asked("audioInput"), "the service answers only once sound comes in"


@pytest.mark.parametrize("why", ["never confirmed", "no profile", "a region without the model"])
@pytest.mark.asyncio
async def test_without_a_usable_confirmation_nothing_is_opened(
    service: _Service, account: SimpleNamespace, why: str
) -> None:
    if why == "no profile":
        _confirmed(profile="")
    elif why == "a region without the model":
        _confirmed(region="us-west-1")
    assert await duplex_nova.PROVIDER.open_session(None).start() == DUPLEX_NOT_READY
    assert not service.region and account.profiles == []


@pytest.mark.parametrize("why", ["another", "no answer", "withdrawn", "replaced"])
@pytest.mark.asyncio
async def test_an_account_that_is_not_the_confirmed_one_is_a_refusal(
    service: _Service, account: SimpleNamespace, why: str
) -> None:
    _confirmed()
    if why == "another":
        account.is_ = "210987654321"
    elif why == "no answer":
        account.is_ = ""
    else:  # while AWS is asked
        account.then = (lambda: aws_consent.revoke(VOICE)) if why == "withdrawn" else _confirmed
    assert await duplex_nova.PROVIDER.open_session(None).start() == DUPLEX_NOT_READY
    assert not service.region
    # Only an account that is known to be another one takes the confirmation away.
    assert (aws_consent.read_grant(VOICE) is None) is (why in ("another", "withdrawn"))


@pytest.mark.parametrize("word", [DUPLEX_NO_PERMISSION, DUPLEX_NO_ANSWER])
@pytest.mark.asyncio
async def test_a_refusal_of_the_service_is_one_fixed_word(service: _Service, word: str) -> None:
    _confirmed()
    service.answer = asyncio.get_running_loop().create_future()
    service.answer.set_result(word)
    session = duplex_nova.PROVIDER.open_session(None)
    assert await session.start() == word
    await session.close()
    assert service.closed == 1


@pytest.mark.asyncio
async def test_a_service_that_never_answers_is_given_up(
    service: _Service, monkeypatch: Patch
) -> None:
    """A region without the model: it takes the sound and says nothing."""
    _confirmed()
    monkeypatch.setattr(duplex_nova, "_ACCEPT_SECS", 0)
    service.answer = asyncio.get_running_loop().create_future()
    assert await duplex_nova.PROVIDER.open_session(None).start() == DUPLEX_NO_ANSWER


@pytest.mark.asyncio
async def test_keys_that_come_too_slowly_do_not_blame_the_setup(
    service: _Service, account: SimpleNamespace, monkeypatch: Patch
) -> None:
    """A profile can get its keys from a program that takes seconds."""
    _confirmed()
    late = threading.Event()
    account.then = lambda: late.wait(FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(duplex_nova, "_ACCOUNT_SECS", 0)
    try:
        assert await duplex_nova.PROVIDER.open_session(None).start() == DUPLEX_NO_ANSWER
    finally:
        late.set()
    assert not service.region


@pytest.mark.asyncio
async def test_a_start_behind_an_account_that_does_not_answer_says_so_and_works_after_it(
    service: _Service, account: SimpleNamespace
) -> None:
    _confirmed()
    asked, done = threading.Event(), threading.Event()

    def waits() -> None:
        asked.set()
        done.wait(FALLBACK_TIMEOUT_SECS)

    account.then = waits
    before = duplex_nova.PROVIDER.open_session(None)
    first = asyncio.ensure_future(before.start())
    try:
        await async_wait_until(asked.is_set, describe=lambda: "AWS to be asked")
        duplex_nova._LOOKUPS["voice"].until = time.monotonic()  # that start has given up
        assert await duplex_nova.PROVIDER.open_session(None).start() == DUPLEX_ACCOUNT_WAITS
        assert account.profiles == ["voice"]
    finally:
        done.set()
        await first
    await before.close()
    lookup = duplex_nova._LOOKUPS["voice"]
    await async_wait_until(lambda: lookup.until is None, describe=lambda: "the lookup's end")
    session = duplex_nova.PROVIDER.open_session(None)
    assert await session.start() is None
    await session.close()


def test_a_profiles_program_that_hangs_is_not_run_twice(
    account: SimpleNamespace, monkeypatch: Patch
) -> None:
    _confirmed()
    waited: list[float] = []

    class Turn(threading.Condition):
        def wait(self, timeout: Optional[float] = None) -> bool:
            assert timeout is not None
            waited.append(timeout)
            lookup.until = time.monotonic()  # as if that time had passed
            return False

    lookup = duplex_nova._Lookup()
    lookup._turn = Turn()
    monkeypatch.setitem(duplex_nova._LOOKUPS, "voice", lookup)
    # The one before may take 100 s more and this start gives up after 50; and the other way round.
    for left, own, waits in ((100, 50, 1), (50, 100, 1), (0, 100, 0), (100, 0, 0)):
        waited.clear()
        lookup.until = time.monotonic() + left
        with pytest.raises(duplex_nova.Refused, match=DUPLEX_ACCOUNT_WAITS):
            duplex_nova._keys_in_turn(time.monotonic() + own, threading.Event())
        # Past either time it does not wait at all.
        assert len(waited) == waits and all(0 < wait <= 50 for wait in waited)
    assert account.profiles == []
    _confirmed(profile="works")  # another profile waits for none of that
    duplex_nova._keys_in_turn(time.monotonic() + 50, threading.Event())
    assert account.profiles == ["works"] and waited == []


@pytest.mark.asyncio
async def test_a_conversation_closed_while_it_waited_runs_no_program(
    service: _Service, account: SimpleNamespace, monkeypatch: Patch
) -> None:
    _confirmed()
    lookup = duplex_nova._Lookup()
    monkeypatch.setitem(duplex_nova._LOOKUPS, "voice", lookup)
    asked, done = threading.Event(), threading.Event()

    def waits() -> None:
        asked.set()
        done.wait(FALLBACK_TIMEOUT_SECS)

    account.then = waits
    before = duplex_nova.PROVIDER.open_session(None)
    first = asyncio.ensure_future(before.start())
    waited = threading.Event()
    take = lookup.take
    gone: list[bool] = []

    def taken(by: float) -> bool:
        waited.set()
        gone.append(take(by))
        return gone[-1]

    try:
        await async_wait_until(asked.is_set, describe=lambda: "AWS to be asked")
        lookup.take = taken  # type: ignore[method-assign]
        second = asyncio.ensure_future(duplex_nova.PROVIDER.open_session(None).start())
        await async_wait_until(waited.is_set, describe=lambda: "the second to wait")
        second.cancel()
        await asyncio.wait([second])
    finally:
        done.set()
        await first
    await before.close()
    await async_wait_until(
        lambda: gone == [True] and lookup.until is None, describe=lambda: "the second's turn"
    )
    assert account.profiles == ["voice"]


def test_a_start_that_gave_up_meanwhile_runs_no_program(account: SimpleNamespace) -> None:
    _confirmed()
    with pytest.raises(duplex_nova.Refused, match=DUPLEX_NO_ANSWER):
        duplex_nova._keys_in_turn(time.monotonic(), threading.Event())
    assert account.profiles == []
    assert duplex_nova._LOOKUPS["voice"].until is None


def test_a_start_that_waited_runs_nothing_for_a_confirmation_replaced_since(
    account: SimpleNamespace, monkeypatch: Patch
) -> None:
    _confirmed()

    class Turn(threading.Condition):
        def wait(self, timeout: Optional[float] = None) -> bool:
            _confirmed(profile="other")
            lookup.until = None  # the one before is through
            return True

    lookup = duplex_nova._Lookup()
    lookup._turn = Turn()
    lookup.until = time.monotonic() + 50
    monkeypatch.setitem(duplex_nova._LOOKUPS, "voice", lookup)
    with pytest.raises(duplex_nova.Refused, match=DUPLEX_NOT_READY):
        duplex_nova._keys_in_turn(time.monotonic() + 50, threading.Event())
    assert account.profiles == []
    assert lookup.until is None


def test_a_start_ends_before_the_seam_gives_it_up() -> None:
    assert duplex_nova._ACCOUNT_SECS < duplex_nova._ALL_SECS < duplex_voice.START_SECS
    assert duplex_voice.START_CODES == {
        DUPLEX_NOT_READY,
        DUPLEX_NO_ANSWER,
        DUPLEX_NO_PERMISSION,
        DUPLEX_ACCOUNT_WAITS,
        DUPLEX_TOO_MANY,
    }


# ── a session ──


@pytest.mark.asyncio
async def test_a_turn(session: duplex_nova.NovaSession, service: _Service) -> None:
    events = session.events()
    service.hears("how is it going")
    assert await _next(events, 2) == [Transcript("how is it going", True), UtteranceEnd()]
    coming = asyncio.ensure_future(_next(events, 3))
    await async_wait_until(lambda: session._tool, describe=lambda: "the model's tool call")
    await session.say("one", "It is done.")
    assert json.loads(service.asked("toolResult")[-1]["content"]) == {"say_exactly": "It is done."}
    service.reads("It is done.")
    assert await coming == [
        Speech("one", "It is done.", PCM, 24000),
        Speech("one", "", PCM, 24000),
        SpeechEnd("one", "done"),
    ]
    # The next sentence has no call to answer, so it is a message.
    await session.say("two", "文件已经保存了。")
    assert json.loads(service.asked("textInput")[-1]["content"]) == {
        "say_exactly": "文件已经保存了。"
    }
    service.reads("文件已经保存了。")
    first, *_ = await _next(events, 3)
    assert (first.say_id, first.text) == ("two", "文件已经保存了。")


@pytest.mark.asyncio
async def test_what_comes_late_never_counts_as_the_next_sentence(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    """The model has no word for a stop: it goes on with the old sentence for a while."""
    events = session.events()
    await session.say("old", "The first one.")
    await session.interrupt()
    service.reads("The first one.")
    assert {event.say_id for event in await _next(events, 2)} == {""}
    # Stopped before any of it came, and the next one is asked for: the words tell them apart.
    await session.say("late", "The second one.")
    await session.interrupt()
    await session.say("new", "The third one.")
    service.reads("The second one.", pieces=1)
    service.reads("The third one.", pieces=1)
    said = await _next(events, 3)
    assert [(event.say_id, getattr(event, "text", None)) for event in said] == [
        ("", "The second one."),
        ("new", "The third one."),
        ("new", None),
    ]


@pytest.mark.asyncio
async def test_the_same_words_asked_again_after_a_stop_are_not_taken_for_the_old_reading(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    """The sound that comes first is the stopped one's: it must not play or end the new one."""
    await session.say("old", "It is done.")
    await session.interrupt()
    await session.say("new", "It is done.")
    service.reads("It is done.", pieces=1)
    service.reads("It is done.", pieces=1)
    said = await _next(session.events(), 3)
    assert [event.say_id for event in said] == ["", "new", "new"]
    assert said[-1] == SpeechEnd("new", "done")


@pytest.mark.asyncio
async def test_a_reading_without_its_full_stop_is_still_that_sentence(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    """As core compares them, so a stopped one is not taken for the next, nor kept for later."""
    await session.say("old", "The file is saved.")
    await session.interrupt()
    await session.say("new", "It has 2 pages.")
    service.reads("The file is saved", pieces=1)
    service.reads("It has two pages", pieces=1)
    said = await _next(session.events(), 3)
    assert [event.say_id for event in said] == ["", "new", "new"]
    assert session._asked == []


@pytest.mark.asyncio
async def test_words_of_its_own_are_told_as_what_they_are(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    """Core compares them with the sentence, and plays none of it."""
    await session.say("one", "It is done.")
    service.reads("Sure, let me check that for you.", pieces=1)
    piece, _end = await _next(session.events(), 2)
    assert (piece.say_id, piece.text) == ("one", "Sure, let me check that for you.")


@pytest.mark.asyncio
async def test_our_own_message_taken_for_a_persons_is_asked_again(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    await session.say("one", "It is done.")
    service.tell(
        "toolUse", toolUseId="t9", content=json.dumps({"request": '{"say_exactly": "It is done."}'})
    )
    service.reads("It is done.", pieces=1)
    await _next(session.events(), 2)
    assert [body["content"] for body in service.asked("toolResult")] == [
        json.dumps({"say_exactly": "It is done."})
    ]


@pytest.mark.asyncio
async def test_a_person_who_says_the_tools_own_word_is_still_heard(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    await session.say("one", "It is done.")
    service.reads("It is done.", pieces=1)
    service.hears("what does say_exactly mean")
    events = await _next(session.events(), 4)
    assert events[2:] == [Transcript("what does say_exactly mean", True), UtteranceEnd()]
    assert service.asked("toolResult") == []


@pytest.mark.asyncio
async def test_a_stop_by_the_model_ends_that_sentence(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    await session.say("one", "It is done.")
    service.reads("It is done.", pieces=1, stop="INTERRUPTED")
    assert (await _next(session.events(), 2))[-1] == SpeechEnd("one", "interrupted")


@pytest.mark.asyncio
async def test_a_long_turn_comes_in_parts_and_ends_once(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    service.tell("userSpeechStart")
    for part in ("open the report", "and send it", "to Ana"):
        if part == "to Ana":  # the last part comes after the end of the speech
            service.tell("userSpeechEnd")
        service.part("u", "USER", "TEXT", "FINAL")
        service.tell("textOutput", contentId="u", content=part)
        service.tell("contentEnd", contentId="u", type="TEXT", stopReason="PARTIAL_TURN")
    service.tell("toolUse", toolUseId="t1", content='{"request": "open the report and send it"}')
    assert await _next(session.events(), 4) == [
        Transcript("open the report", True),
        Transcript("and send it", True),
        Transcript("to Ana", True),
        UtteranceEnd(),
    ]


@pytest.mark.asyncio
async def test_a_turn_over_a_reply_ends_when_the_model_goes_on_with_the_reply(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    """As the real one did: it calls no tool for "wait, stop", and reads the next sentence."""
    await session.say("next", "After that I will check the reviews.")
    await session.interrupt()
    service.tell("userSpeechStart")
    service.tell("userSpeechEnd")
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="wait stop")
    service.reads("After that I will check the reviews.", pieces=1)
    told = await _next(session.events(), 3)
    assert told[:2] == [Transcript("wait stop", True), UtteranceEnd()] and told[2].say_id == ""


@pytest.mark.asyncio
async def test_a_turn_the_model_leaves_ends_with_the_next_one(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="never mind")
    service.tell("userSpeechStart")
    assert await _next(session.events(), 2) == [Transcript("never mind", True), UtteranceEnd()]


# ── the end ──
# That no word is lost without a word is in ``test_duplex_nova_last_words.py``.


async def _last_texts(service: _Service, count: int) -> None:
    """Until the session has asked for its last text *count* times."""

    def asked() -> int:
        return sum(duplex_nova._LAST_TEXT in body["content"] for body in service.asked("textInput"))

    await async_wait_until(lambda: asked() == count, describe=lambda: f"{count}, got {asked()}")


@pytest.mark.asyncio
async def test_the_end_waits_until_the_last_text_is_read(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    """The service takes its input in order, so by then it has told all that was said before."""
    reading = asyncio.ensure_future(_all(session.events()))
    await session.end_audio()
    await _last_texts(service, 1)
    before = service.asked("audioInput")
    assert len(before) >= duplex_nova._LAST_QUIET_SECS / duplex_nova._FRAME_SECS
    service.reads("Let me see.", pieces=0)  # words of its own are not that text
    service.hears("one more thing")  # and a turn in between can leave it unread
    await _last_texts(service, 2)
    assert not reading.done()
    service.reads(duplex_nova._LAST_TEXT)
    told = await asyncio.wait_for(reading, FALLBACK_TIMEOUT_SECS)
    assert [one for one in told if not isinstance(one, Speech)] == [
        Transcript("one more thing", True),
        UtteranceEnd(),
    ]
    assert {one.say_id for one in told if isinstance(one, Speech)} <= {""}, "nobody hears it"


@pytest.mark.asyncio
async def test_the_last_text_waits_for_an_open_turn(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    reading = asyncio.ensure_future(_all(session.events()))
    service.tell("userSpeechStart")
    await async_wait_until(lambda: session._speaking, describe=lambda: "speech to be seen")
    before = len(service.asked("audioInput"))
    await session.end_audio()
    await async_wait_until(
        lambda: len(service.asked("audioInput")) - before >= 40, describe=lambda: "enough quiet"
    )
    await _last_texts(service, 0)
    service.hears("the last words")
    await _last_texts(service, 1)
    service.reads(duplex_nova._LAST_TEXT, pieces=0)
    assert await asyncio.wait_for(reading, FALLBACK_TIMEOUT_SECS) == [
        Transcript("the last words", True),
        UtteranceEnd(),
    ]


@pytest.mark.asyncio
async def test_who_speaks_on_while_the_model_reads_is_waited_for(
    session: duplex_nova.NovaSession, service: _Service, monkeypatch: Patch
) -> None:
    monkeypatch.setattr(duplex_nova, "_LAST_QUIET_SECS", 0)
    await session.say("one", "It is done.")
    service.tell("userSpeechStart")
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="open the report")
    service.reads("It is done.", pieces=1)
    events = session.events()
    first = await _next(events, 3)
    # An older sentence is no end of a turn: half a request would be sent on.
    assert [type(event) for event in first] == [Transcript, Speech, SpeechEnd]
    await session.end_audio()
    rest = asyncio.ensure_future(_next(events, 2))
    service.tell("userSpeechEnd")
    service.part("v", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="v", content="and send it")
    service.tell("toolUse", toolUseId="t1", content='{"request": "open the report and send it"}')
    assert await rest == [Transcript("and send it", True), UtteranceEnd()]
    await _last_texts(service, 1)
    service.reads(duplex_nova._LAST_TEXT, pieces=0)
    assert await _all(events) == []


@pytest.mark.asyncio
async def test_last_sound_that_is_not_taken_is_a_failure(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    """The page then says that the last words may be missing."""
    service.broken = True
    await session.end_audio()
    assert await _all(session.events()) == [Ended("failed")]


@pytest.mark.parametrize(
    ("last", "code"),
    [(None, "ended"), (duplex_nova.Refused(DUPLEX_NO_ANSWER), "failed")],
    ids=["the service hangs up", "its 8 minutes are over"],
)
@pytest.mark.asyncio
async def test_an_end_by_the_service_is_a_failure(
    session: duplex_nova.NovaSession, service: _Service, last: Any, code: str
) -> None:
    service.queue.put_nowait(last)
    assert await _all(session.events()) == [Ended(code)]


@pytest.mark.asyncio
async def test_a_closed_stream_takes_no_more_sound(
    session: duplex_nova.NovaSession, service: _Service
) -> None:
    assert await session.send_audio(PCM) is True
    service.broken = True
    assert await session.send_audio(PCM) is False
    await session.close()
    await session.close()
    assert service.closed == 1


@pytest.mark.asyncio
async def test_nothing_that_was_said_or_heard_is_logged(
    session: duplex_nova.NovaSession, service: _Service, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    service.hears("my secret plan")
    await session.say("one", "The secret answer.")
    service.queue.put_nowait(duplex_nova.Refused(DUPLEX_NO_ANSWER))
    await _all(session.events())
    await session.close()
    assert "secret" not in caplog.text


# ── the provider ──


def test_core_offers_it_before_an_editions_own(monkeypatch: Patch) -> None:
    acme = SimpleNamespace(name="acme-live")
    monkeypatch.setattr(speech_providers, "_duplex", (acme,))
    assert speech_providers.duplex_providers() == (duplex_nova.PROVIDER, acme)
    assert speech_providers.duplex_provider("amazon-nova-sonic") is duplex_nova.PROVIDER
    said = duplex_nova.PROVIDER.description
    assert len(said) <= speech_providers.MAX_DESCRIPTION_CHARS
    assert speech_providers.learn_more_url(duplex_nova.PROVIDER)
    # What a conversation sends too, in the 20 words that a line of Settings may have.
    assert "voice, chat names and replies go to Amazon Bedrock" in said and len(said.split()) <= 20


@pytest.mark.parametrize(
    ("libraries", "cli", "reason"),
    [(True, True, None), (False, True, "voice libraries"), (True, False, "AWS CLI")],
)
@pytest.mark.asyncio
async def test_the_row_says_what_this_computer_lacks(
    monkeypatch: Patch, libraries: bool, cli: bool, reason: "str | None"
) -> None:
    monkeypatch.setattr(
        "kiro_crew.transcribe._aws_availability", lambda: SimpleNamespace(ok=libraries)
    )
    monkeypatch.setattr(aws_consent, "_aws_cli_resolvable", lambda: cli)
    monkeypatch.setattr(duplex_nova, "_install_reason", lambda: "the voice libraries")
    status = await duplex_nova.PROVIDER.check(None)
    assert status.available is (reason is None) and status.label == "Amazon Nova Sonic"
    assert status.reason is None if reason is None else reason in (status.reason or "")


@pytest.mark.parametrize("pip", [True, False])
def test_the_row_gives_a_command_only_where_it_works(monkeypatch: Patch, pip: bool) -> None:
    monkeypatch.setattr(duplex_nova, "pip_install_channel_available", lambda: pip)
    monkeypatch.setattr(duplex_nova, "pip_install_command", lambda _extra: "/crew/python -m pip")
    reason = duplex_nova._install_reason()
    assert ("/crew/python -m pip" in reason) is pip and ("pip" in reason) is pip
    assert "amazon-transcribe" in reason or pip


@pytest.mark.parametrize("change", [lambda: aws_consent.revoke(VOICE), _confirmed])
@pytest.mark.asyncio
async def test_a_session_stands_on_the_very_confirmation_it_was_let_in_with(
    session: duplex_nova.NovaSession, change: Any
) -> None:
    assert session.still_confirmed()
    change()  # withdrawn, or the same account confirmed again: another record
    assert not session.still_confirmed()


# ── the signed stream ──


@pytest.mark.skipif(
    importlib.util.find_spec("amazon_transcribe") is None, reason="needs the voice-aws extra"
)
class TestTheSignedStream:
    """Over the real event classes, with the connection alone replaced."""

    @pytest.fixture
    def wire(self, monkeypatch: Patch) -> SimpleNamespace:
        from amazon_transcribe.httpsession import AwsCrtHttpSessionManager

        from kiro_crew import transcribe

        seen = SimpleNamespace(status=200, body=[], request=None, dialed=[])

        class Response:
            @property
            def status_code(self) -> Any:
                return _value(seen.status)

            @property
            def done(self) -> Any:
                return _value(True)

            async def consume_body(self) -> bytes:
                return b"".join(seen.body)

            def get_chunk(self) -> Any:
                return _value(seen.body.pop(0) if seen.body else b"")

        async def make_request(self: Any, url: str, **request: Any) -> Response:
            seen.request = {"url": url, **request}
            return Response()

        async def use_proxy(_manager: Any, endpoint: str) -> None:
            seen.dialed.append(endpoint)

        monkeypatch.setattr(transcribe, "use_proxy", use_proxy)
        monkeypatch.setattr(AwsCrtHttpSessionManager, "make_request", make_request)
        return seen

    @staticmethod
    def _stream() -> Any:
        keys = SimpleNamespace(access_key="AKIDEXAMPLE", secret_key="not-a-real-key", token="t")
        return duplex_nova._Stream("us-east-1", keys)

    @staticmethod
    def _frame(event: dict[str, Any], kind: str = "event") -> bytes:
        from amazon_transcribe.eventstream import EventStreamMessageSerializer

        inner = base64.b64encode(json.dumps({"event": event}).encode()).decode()
        headers = {":message-type": kind, ":event-type": "chunk"}
        payload = json.dumps({"bytes": inner}).encode()
        return EventStreamMessageSerializer().serialize(headers, payload)

    @pytest.mark.asyncio
    async def test_the_request_is_signed_and_its_events_come_back(
        self, wire: SimpleNamespace
    ) -> None:
        one, two = self._frame({"a": {}}), self._frame({"b": {"n": 1}})
        wire.body = [one + two[:9], two[9:]]
        stream = self._stream()
        await stream.connect()
        await stream.accepted()
        await stream.send({"sessionEnd": {}})
        assert [event async for event in stream.receive()] == [{"a": {}}, {"b": {"n": 1}}]
        host = "https://bedrock-runtime.us-east-1.amazonaws.com"
        assert wire.dialed == [host]
        assert wire.request["url"] == (
            f"{host}/model/amazon.nova-2-sonic-v1%3A0/invoke-with-bidirectional-stream"
        )
        headers = {name.lower(): value for name, value in wire.request["headers"]}
        assert headers["content-type"].endswith("amazon.eventstream")
        assert headers["x-amz-content-sha256"] == "STREAMING-AWS4-HMAC-SHA256-EVENTS"
        assert "/us-east-1/bedrock/aws4_request" in headers["authorization"]
        assert wire.request["body"]._more.is_set()  # `transcribe.waiting_body`
        sent = wire.request["body"].read()
        assert b":chunk-signature" in sent and b"not-a-real-key" not in sent
        await stream.close()
        await stream.close()

    @pytest.mark.parametrize(
        ("status", "body", "word"),
        [
            (403, b'{"Message": "arn x is not authorized: bedrock:InvokeModel"}', "permission"),
            (403, b'{"message": "The security token is expired"}', "answer"),
            (400, b'{"message": "The provided model identifier is invalid."}', "answer"),
            (429, b'{"message": "Too many requests"}', "too_many"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_refused_request_is_one_word(
        self, wire: SimpleNamespace, status: int, body: bytes, word: str
    ) -> None:
        wire.status, wire.body = status, [body]
        stream = self._stream()
        await stream.connect()
        with pytest.raises(duplex_nova.Refused) as refused:
            await stream.accepted()
        assert refused.value.args[0] in (f"duplex_no_{word}", f"duplex_{word}")

    @pytest.mark.asyncio
    async def test_an_error_event_ends_the_stream(self, wire: SimpleNamespace) -> None:
        wire.body = [self._frame({"a": {}}), self._frame({}, kind="exception")]
        stream = self._stream()
        await stream.connect()
        got = []
        with pytest.raises(duplex_nova.Refused):
            async for event in stream.receive():
                got.append(event)
        assert got == [{"a": {}}]


async def _value(value: Any) -> Any:
    return value
