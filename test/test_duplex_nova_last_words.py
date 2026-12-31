"""The one promise at the microphone's end, for Amazon Nova Sonic: no silent loss.

When a session ends, the words of every utterance were told, or the end says that words may be
missing. Checked over many conversations, in simulated time: the real session and core's real
drain, against a service that keeps the order of events measured on the real one, with any delay.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, AsyncIterator

from hypothesis import given, settings
from hypothesis import strategies as st

from kiro_crew import duplex_nova
from kiro_crew.dashboard import duplex_voice
from kiro_crew.platform.interfaces import Ended, Transcript

RATE = 16000
#: How the real service cuts turns, in seconds. A shorter pause never ends one, a longer always.
NEVER_CUTS, ALWAYS_CUTS = 0.45, 1.4


class _SimulatedTime(asyncio.SelectorEventLoop):
    """A loop whose clock jumps to the next thing due, so a conversation takes no time."""

    def __init__(self) -> None:
        super().__init__()
        self.now = 0.0
        look = self._selector.select  # type: ignore[attr-defined]

        def select(timeout: "float | None" = None) -> Any:
            assert timeout is not None, "nothing is due any more: the session hangs"
            self.now += timeout
            return look(0)

        self._selector.select = select  # type: ignore[attr-defined]

    def time(self) -> float:
        return self.now


@dataclass
class Talk:
    """One conversation. Times in seconds of the microphone's sound."""

    utterances: "list[tuple[float, float]]"  # the pause before, the length
    stop: float = 0.0  # after the last one
    batches: "list[int]" = field(default_factory=lambda: [512])  # samples
    joined: "list[bool]" = field(default_factory=lambda: [False] * 4)
    #: Per turn: whether the service finds no words in it, as in a noise.
    wordless: "list[bool]" = field(default_factory=lambda: [False] * 4)
    #: Per turn: its end (tool, reply, own words, or nothing), and whether the words come first.
    overs: "list[str]" = field(default_factory=lambda: ["tool"] * 4)
    words_first: "list[bool]" = field(default_factory=lambda: [False] * 4)
    parts: "list[int]" = field(default_factory=lambda: [1] * 4)
    delays: "list[float]" = field(default_factory=lambda: [0.0])  # one per event, in a ring
    replies: "list[float]" = field(default_factory=list)  # when a sentence of a reply is read
    #: Per text the session sends: whether a turn that is still open leaves it unread.
    unread: "list[bool]" = field(default_factory=lambda: [True])
    #: Per text the session sends: whether it is begun in the middle of speech that is reported yet
    #: to end. The real service was never seen to do it, and does not promise that it never does.
    amid: "list[bool]" = field(default_factory=lambda: [False])

    def spans(self) -> "list[tuple[float, float]]":
        at, out = 0.6, []
        for pause, length in self.utterances:
            out.append((at + pause, at + pause + length))
            at += pause + length
        return out

    def turns(self) -> "list[list[int]]":
        spans, out = self.spans(), [[0]]
        for one in range(1, len(spans)):
            pause = spans[one][0] - spans[one - 1][1]
            if pause < NEVER_CUTS or (pause < ALWAYS_CUTS and self.joined[one]):
                out[-1].append(one)
            else:
                out.append([one])
        return out


def _events(talk: Talk) -> "list[tuple[float, list[dict[str, Any]]]]":
    """What the service says and when, in the order it keeps."""
    spans, due = talk.spans(), []
    for number, turn in enumerate(talk.turns()):
        first, last = spans[turn[0]], spans[turn[-1]]
        over_at = last[1] + 0.55
        said = [f"<{one}>" for one in turn]
        cut = min(talk.parts[number], len(said))
        words = [" ".join(said[:cut]), *([" ".join(said[cut:])] if said[cut:] else [])]
        end = [{"userSpeechEnd": {}}]
        if talk.wordless[number]:
            due.append((min(first[0] + 0.3, over_at), [{"userSpeechStart": {}}]))
            due.append((over_at, end))
            continue
        last_words = _text("USER", "FINAL", words[-1])
        due.append((min(first[0] + 0.3, over_at), [{"userSpeechStart": {}}]))
        due += [(last[0] + 0.1, _text("USER", "FINAL", part)) for part in words[:-1]]
        due.append((over_at, last_words + end if talk.words_first[number] else end + last_words))
        how = talk.overs[number]
        if how == "tool":
            due.append((over_at + 0.4, [_tool(" ".join(said))]))
        elif how != "nothing":
            text = "A sentence of the reply." if how == "reply" else "Let me see."
            due.append((over_at + 0.4, _text("ASSISTANT", "SPECULATIVE", text)))
    due += [(at, _reading()) for at in talk.replies]
    out, now = [], 0.0
    for number, (at, events) in enumerate(sorted(due, key=lambda one: one[0])):
        now = max(now, at + talk.delays[number % len(talk.delays)])
        out.append((now, events))
    return out


def _tool(words: str) -> dict[str, Any]:
    return {"toolUse": {"toolUseId": "t", "content": json.dumps({"request": words})}}


def _text(role: str, stage: str, words: str) -> list[dict[str, Any]]:
    more = json.dumps({"generationStage": stage})
    start = {"contentId": "p", "role": role, "type": "TEXT", "additionalModelFields": more}
    return [
        {"contentStart": start},
        {"textOutput": {"contentId": "p", "content": words}},
        {"contentEnd": {"contentId": "p", "type": "TEXT"}},
    ]


def _reading() -> list[dict[str, Any]]:
    return [
        *_text("ASSISTANT", "SPECULATIVE", "A sentence of the reply."),
        {"audioOutput": {"contentId": "a", "content": "AAAA"}},
        {"contentEnd": {"contentId": "a", "type": "AUDIO", "stopReason": "END_TURN"}},
        {"usageEvent": {}},
    ]


async def _hold(talk: Talk) -> "tuple[str, bool]":
    """Have the conversation. The words that were told, and whether the end was a clean one."""
    clock = asyncio.get_running_loop().time

    due, sent = _events(talk), [0]

    async def send(event: dict[str, Any]) -> None:
        """A text is read once all sound before it was dealt with: that order is what the session
        relies on. It can be left unread: while a turn is still to come, or the first time."""
        text = json.loads(event.get("textInput", {}).get("content", "{}")).get("say_exactly", "")
        if not text or session._quiet is None:
            return
        number, sent[0] = sent[0], sent[0] + 1
        ends = [at for at, (_, events) in enumerate(due) if "userSpeechEnd" in str(events)]
        if ends and talk.amid[number % len(talk.amid)]:
            due.insert(ends[0], (due[ends[0]][0], _text("ASSISTANT", "SPECULATIVE", text)))
            return
        coming = any("toolUse" in str(events) or "user" in str(events) for _, events in due)
        if (coming or number == 0) and talk.unread[number % len(talk.unread)]:
            return
        sound = [at for at, events in due if "USER" in str(events) or "userSpeech" in str(events)]
        at = max([clock(), *sound]) + 0.4 + talk.delays[number % len(talk.delays)]
        due.append((at, _text("ASSISTANT", "SPECULATIVE", text)))
        due.sort(key=lambda one: one[0])

    async def receive() -> AsyncIterator[dict[str, Any]]:
        while True:
            while due and due[0][0] <= clock():
                for event in due.pop(0)[1]:
                    yield event
            await asyncio.sleep(0.02)  # flake-ok: simulated time

    session: Any = duplex_nova.NovaSession()
    session._stream = SimpleNamespace(send=send, receive=receive)
    told: list[str] = []
    await session.say("one", "A sentence of the reply.")
    await session.interrupt()

    async def read() -> bool:
        async for event in session.events():
            if isinstance(event, Transcript):
                told.append(event.text)
            elif isinstance(event, Ended):
                return False
        return True

    relay = asyncio.ensure_future(read())
    end, at = talk.spans()[-1][1] + talk.stop, 0.0
    for size in itertools.cycle(talk.batches):  # what it holds is nothing to the session
        if at >= end:
            break
        at = min(end, at + size / RATE)
        await asyncio.sleep(max(0.0, at - clock()))
        await session.send_audio(bytes(2 * size))
    try:
        await duplex_voice._drain(session, SimpleNamespace(end=_nothing), relay)
        clean = True
    except duplex_voice.ProviderFailed:
        clean = False
    relay.cancel()
    session._quiet.cancel()
    await asyncio.wait([relay, session._quiet])
    return " ".join(told), clean


async def _nothing() -> None: ...


def check(talk: Talk) -> bool:
    """The promise. Answers whether the end was a clean one."""
    loop = _SimulatedTime()
    try:
        told, clean = loop.run_until_complete(_hold(talk))
        loop.run_until_complete(loop.shutdown_asyncgens())
    finally:
        loop.close()
    words = [
        one for number, turn in enumerate(talk.turns()) if not talk.wordless[number] for one in turn
    ]
    lost = [one for one in words if f"<{one}>" not in told]
    assert not (clean and lost), f"utterances {lost} are lost without a word"
    return clean


_delay = st.sampled_from([0.0, 0.0, 0.0, 0.1, 0.3, 0.6, 1.0, 1.6, 2.5, 4.0, 5.5, 8.0])
_four = lambda of: st.lists(of, min_size=4, max_size=4)  # noqa: E731
talks = st.builds(
    Talk,
    utterances=st.lists(
        st.tuples(st.floats(0.25, 3.0), st.floats(0.1, 1.5)), min_size=1, max_size=4
    ),
    stop=st.floats(0.0, 3.0),
    batches=st.lists(st.sampled_from([320, 512, 1600, 2048, 3200]), min_size=1, max_size=3),
    joined=_four(st.booleans()),
    wordless=_four(st.sampled_from([False, False, False, True])),
    overs=_four(st.sampled_from(["tool", "tool", "reply", "own words", "nothing"])),
    words_first=_four(st.booleans()),
    parts=_four(st.integers(1, 2)),
    delays=st.lists(_delay, min_size=1, max_size=8),
    replies=st.lists(st.floats(0.0, 12.0), max_size=2),
    unread=st.lists(st.booleans(), min_size=1, max_size=3),
    amid=st.lists(st.sampled_from([False, False, True]), min_size=1, max_size=3),
)


@settings(max_examples=150, derandomize=True, database=None, deadline=None)
@given(talks)
def test_no_word_is_lost_without_a_word(talk: Talk) -> None:
    check(talk)


@settings(max_examples=150, derandomize=True, database=None, deadline=None)
@given(talks, st.sampled_from([0.0, 0.1, 0.3]))
def test_a_service_that_answers_in_time_gets_no_warning(talk: Talk, late: float) -> None:
    """The promise would hold too if every end said that words may be missing. Pauses in a sentence,
    a noise, speech over a reply and a text that was left unread are no reason to."""
    talk.delays = [late]
    talk.overs = ["tool" if how == "nothing" else how for how in talk.overs]
    assert check(talk)
