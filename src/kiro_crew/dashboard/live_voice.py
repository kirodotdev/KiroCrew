"""A live voice that talks with the person by itself and hands work to Kiro Crew's agents.

One :class:`Conversation` drives one voice socket. The provider's model
(:class:`~kiro_crew.platform.interfaces_conversation.ConversationSession`) hears, answers and calls tools; this
module keeps what a model must not decide:

* **Who acts.** A tool that starts or changes work runs only in a turn the person's own speech
  opened. A turn that news opened tells the news and does nothing (:meth:`Conversation._answer`).
* **Stopping.** Fixed words stop at once, beside the model (``live_voice_words.stop_level``).
* **When news is told**: in a pause, never over the person, what waits for them first.
* **Renewal.** The service ends a session after some minutes. A new one gets what was said, and
  the sentence the person is in the middle of is played to it again from its start.

What was said, the tasks and news not told yet are :class:`Memory`. It outlives a session and a
socket, for the owner alone, in memory only. A lost connection ends the voice and leaves the work
of the tasks alone. The frames are in computer-use.md, "The live voice as a foreground agent".
No sound and no word is logged.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections import deque
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Awaitable, Callable, Final, Mapping

from aiohttp import WSMsgType, web

from kiro_crew.dashboard import duplex_voice as duplex
from kiro_crew.dashboard import live_voice_cards as cards
from kiro_crew.dashboard import live_voice_tasks as work
from kiro_crew.dashboard import live_voice_words as words
from kiro_crew.platform.context import redact_via_context
from kiro_crew.platform.interfaces import Ended, Transcript
from kiro_crew.platform.interfaces_conversation import (
    ConversationSession,
    ConversationSetup,
    OwnSpeech,
    OwnSpeechEnd,
    Speaking,
    ToolCall,
)
from kiro_crew.provider_checks import bounded
from kiro_crew.voice_reply import strip_markdown

logger = logging.getLogger(__name__)

#: The microphone stays open while work runs; the page ends it sooner by its own rules.
MAX_CONVERSATION_SECS: Final = 3600.0
#: Another socket of the owner took the conversation over.
CODE_MOVED: Final = "duplex_moved"

#: How long before the service's own end a new session is made: in a pause from the first on, and
#: at the second in any case.
RENEW_SECS, RENEW_NOW_SECS = 60.0, 15.0
#: Sessions lost in a row, none of which lasted :data:`STEADY_SECS`, before the voice gives up.
MAX_LOST, STEADY_SECS = 2, 30.0
#: What is played again before a sentence's first sound: the start is told late.
PRE_ROLL_SECS = 1.5
#: The longest sentence that is kept for that, far above what is said with no pause that ends it.
MAX_KEPT_SECS = 300.0
#: What stays of the sound when a sentence is whole: the next one can have begun.
AFTER_SENTENCE_SECS = 0.5
_BYTES_A_SEC = 32000

TICK_SECS = 0.1
LOOK_SECS = 1.0
#: Quiet after the last sound before news is told, and after the person's last words.
SETTLE_SECS, AFTER_WORDS_SECS = 0.6, 1.6
#: How long news that was given to the model may take to begin to sound.
BEGIN_SECS = 2.0
#: No answer and no call this long after the person: the model is asked once more.
NUDGE_SECS = 2.5
#: How long after words that met news their sound is kept.
MET_SECS = 6.0
#: How often news is given to a model that says nothing to it.
MAX_TELLS = 2
#: Speech with no words at all, as a cough: after this nothing is waited for.
NO_WORDS_SECS = 3.0
#: How long after the end of the sound the last words of a sentence can come.
LAST_WORDS_SECS = 0.3
#: How long the person may be silent after a yes before it counts: "yes" can go on with "but". It
#: starts when the end of speech is told, 0.6 s late or more, and a new start is told 0.5 s late at
#: most. So a pause of a second in the sentence is still a pause.
YES_SECS = 0.8
#: How long the page may take to say that it played the card's sentence to its end.
HEARD_SECS = 25.0
#: No word this long after the question: the person is told once how to answer.
HINT_SECS = 5.0
#: How long after the question, or the hint, a yes still means it. Later it can mean anything. 15 s,
#: and 1 s for the service to tell that the person began.
ANSWER_SECS = 16.0
#: How much louder a yes has to be than all that the microphone took while the question was read.
#: Else it can have begun over the question: the start of speech is told late, nobody knows by how
#: much. Of 142 short answers of people 139 were so much louder than their own room, and none
#: that began 0.2 s or more before the question's end was.
LOUDER = 5
#: ...and than what was there as the question ended, in its last pieces: that can be a soft start of
#: the answer. Not when it was no louder than twice the usual moment of the question's time, or than
#: :data:`HUSH`. It asks 12 to 16 of 568 tries with those 142 again, and 11 are without it.
LOUDER_THAN_END, END_PIECES, HUSH = 20, 2, 30.0
#: How long nothing else is told after a card was read, so that a yes can mean only that.
CARD_SECS = 8.0
#: About how long a text with no sound takes to be read, a character: Chinese, and any other.
READING_SECS, READING_LETTER_SECS = 0.2, 0.07

#: With no sound from the page this long, quiet goes to the model in its place. It takes a gap for
#: the middle of a sentence and answers only once it hears that the sentence is over.
SOUND_GAP_SECS = 0.5
_QUIET = bytes(int(TICK_SECS * _BYTES_A_SEC))

#: How long a page that says it plays is believed. It says so again with each sentence.
PAGE_PLAYS_SECS = 60.0

#: The calls of one turn. Past it the model goes round in circles.
MAX_CALLS = 10
#: Calls that come within this belong together and are answered together.
BATCH_SECS = 0.03
#: What the memory keeps: that many entries, each at most this long.
MAX_ENTRIES, MAX_ENTRY_CHARS = 40, 900

_NOT_ASKED: Final = {
    "error": "nobody asked for this: only the person's own words start or change work. Tell them "
    "what happened, and ask."
}
_TOO_LATE: Final = {"error": "the person stopped the work since. Do nothing"}
_AT_ONCE: Final = {
    "error": "news came at the same moment, so it is not clear who asked for this. Ask the person "
    "to say once more what they want done."
}
_SAID_MORE: Final = (
    "they said more after you called this. If they still want it, call it with all of it"
)
_HEARD_AGAIN: Final = {"error": "the sentence is played to another session, which does it"}
_ONLY_QUIET: Final = {"error": "the person only asked you to be quiet. The work goes on"}
_FOR_A_CARD: Final = {
    "error": "these words answered the permission that was read to them. Do nothing more"
}
_LEFT: Final = "The stop did not reach all: {} still works, or a part of it only the app can stop."
_WHICH: Final = {"error": "one task was cancelled by these words already. Do nothing more"}

Send = Callable[[dict[str, Any]], Awaitable[None]]
Open = Callable[[ConversationSetup], ConversationSession]


@dataclass
class Memory:
    """What a conversation keeps from one session, and one socket, to the next."""

    said: "list[tuple[str, str]]" = field(default_factory=list)
    book: work.Book = field(default_factory=work.Book)
    #: Not told yet: the newest of each task.
    news: "dict[str, work.News]" = field(default_factory=dict)

    def keep(self, who: str, text: str) -> None:
        """Add what the ``user`` or the ``assistant`` said, already redacted."""
        if self.said and self.said[-1][0] == who:
            # Again as one: a secret can come in two parts that say nothing alone.
            text = redact_via_context(f"{self.said.pop()[1]} {text}")
        self.said.append((who, text[-MAX_ENTRY_CHARS:]))
        del self.said[:-MAX_ENTRIES]

    def history(self) -> "tuple[tuple[str, str], ...]":
        """What was said, from the person's first words on."""
        start = next((n for n, (who, _) in enumerate(self.said) if who == "user"), len(self.said))
        return tuple(self.said[start:])


@dataclass
class Counts:
    """Numbers for the log line at the end, with no word of anybody."""

    sentences: int = 0
    #: Sentences that seem to say something is finished with nothing that says so.
    unfounded: int = 0
    calls: int = 0
    renewals: int = 0


@dataclass(eq=False)
class _Turn:
    """What one wish of the person, or one piece of news, leads to. A call belongs to the turn it
    came in, also when another began before it ran."""

    #: The person's words opened it, not news.
    persons: bool = False
    #: What they said in it.
    heard: str = ""
    #: The news that opened it, when they did not.
    news: "work.News | None" = None
    #: Nothing more of it is heard or shown: a stop, or "not for me".
    mute: bool = False
    #: Why it may do nothing: a stop word met more than one task or only asked for silence, or
    #: news was told in the moment the person began.
    refuses: "dict[str, Any] | None" = None
    #: What it did, how many calls it made, and whether anything was said in it.
    did: "set[str]" = field(default_factory=set)
    calls: int = 0
    answered: bool = False
    #: Something of it says that something is over.
    founded: bool = False
    #: What a stop word of it did. The model hears the same words and may ask for the same.
    halt: "dict[str, Any] | None" = None
    #: News, or a result for it, was given to the model and nothing came of that yet.
    owes: bool = False


@dataclass(frozen=True, eq=False)
class _Asked:
    """A call of the model, with where it came in: its turn, its session, the number of the
    sentence, and what had been heard of the turn by then."""

    call: ToolCall
    turn: _Turn
    session: "ConversationSession | None"
    sentence: int
    heard: str


def _loudness(pcm: bytes) -> float:
    """How far *pcm* is from silence, on the average."""
    samples = memoryview(pcm).cast("h")
    return sum(map(abs, samples)) / len(samples)


class _Microphone:
    """The sound of the sentence under way, and a little before it."""

    def __init__(self) -> None:
        self._parts: "deque[bytes]" = deque()
        self._size = 0
        #: A sentence is under way: nothing of it is let go.
        self.holds = False
        #: It is longer than what is kept: its start is known by its words alone.
        self.cut = False

    def add(self, pcm: bytes) -> None:
        if pcm:
            self._parts.append(pcm)
            self._size += len(pcm)
        limit = int((MAX_KEPT_SECS if self.holds else PRE_ROLL_SECS) * _BYTES_A_SEC)
        self.cut = self.holds and (self.cut or self._size > limit)
        while (over := self._size - limit) > 0:
            first = self._parts.popleft()
            self._size -= len(first)
            if len(first) > over:  # its newest part still has its place
                self._parts.appendleft(first[over:])
                self._size += len(first) - over

    def sentence_is_whole(self, keep: float = AFTER_SENTENCE_SECS) -> None:
        """Let go of it, but for its last moment."""
        self.holds = False
        while self._parts and self._size - len(self._parts[0]) >= keep * _BYTES_A_SEC:
            self._size -= len(self._parts.popleft())

    def parts(self, *, whole: bool) -> "list[bytes]":
        """All that is kept, or only its last moment."""
        last: "deque[bytes]" = deque()
        size = 0
        for pcm in reversed(self._parts):
            size += len(pcm)
            if not whole and size > PRE_ROLL_SECS * _BYTES_A_SEC:
                break
            last.appendleft(pcm)
        return list(last)


class Conversation:
    """The conversation of one socket. :meth:`run` until it ends; its answer says how."""

    def __init__(self, memory: Memory, open_session: Open, secs: float, desk: work.Desk) -> None:
        self._memory = memory
        self._open_session = open_session
        self._secs = secs
        self._desk = desk
        self._send: Send = self._nowhere
        self._session: "ConversationSession | None" = None
        self._admitted_with: "ConversationSession | None" = None
        self._opened_at = 0.0
        self._lost = 0
        #: The lost session was in the middle of a sentence.
        self._cut_off = False
        #: The number of the last sentence that is played to another session, and until when
        #: the sound of a replay is kept whole: that session can be lost too.
        self._replayed, self._replay_kept = -1, 0.0
        #: The one session that may act for that sentence.
        self._heir: "ConversationSession | None" = None
        self._closing: "set[asyncio.Task[None]]" = set()
        self._renewing: "asyncio.Task[None] | None" = None
        self._relay: "asyncio.Task[None] | None" = None
        self._mic = _Microphone()
        #: When the page's last sound came.
        self._sound_at = 0.0
        #: One writer of sound at a time, so a replay never mixes with the live sound.
        self._mic_turn = asyncio.Lock()
        self._calls: "asyncio.Queue[_Asked]"
        self._calls = asyncio.Queue()
        #: The last sentence that stopped work. What an earlier one still waits to do was asked for
        #: before that.
        self._sentence_of_stop = 0
        #: Calls not answered yet.
        self._open_calls = 0
        self.counts = Counts()
        #: Resolved with a code when the conversation can not go on.
        self.over: "asyncio.Future[str]" = asyncio.get_running_loop().create_future()

        # ── the turn ──
        self._now_in = _Turn()
        #: Its words stand in the memory, so the next ones open another.
        self._kept = True
        #: Of that, what was said before they last began to speak, and since.
        self._before, self._utterance = "", ""
        #: What the page shows of the turn before the sentence under way, once it shows words of that.
        self._shown_after: "str | None" = None
        self._sentences_begun = 0
        #: The turn of a call that comes after they began to speak and before a word of it.
        self._wordless: "_Turn | None" = None
        #: Whether what they said since was looked at for a stop word, one look at a time.
        self._heeded = True
        self._heeding = asyncio.Lock()
        #: What the model said meanwhile to words that look like a stop.
        self._held: "list[OwnSpeech | OwnSpeechEnd]" = []
        #: They began while the voice was heard.
        self._over_voice = False
        #: The person speaks now; when they last stopped; whether words of that are still to come.
        self._speaking, self._stopped_at, self._words_due = False, 0.0, False
        self._words_at = 0.0
        #: When an answer became due that did not come yet.
        self._due_at: "float | None" = None

        # ── its voice ──
        self._sentence = 0
        self._plays = False
        #: The card that was read out last, while a yes can still only mean that one.
        self._card: "work.News | None" = None
        self._card_until = 0.0
        #: Its sentence, by id, until the page says that all of it was played, and when that was.
        self._unplayed, self._played_at = "", 0.0
        #: How many sentences they had begun by then. A yes counts only when they began to speak
        #: once since: the words of a part can be lost.
        self._begun_before = 0
        #: How loud each piece of the microphone's sound was up to then, and the loudest since.
        self._loud_before: "list[float]" = []
        self._loud_since = 0.0
        #: The next piece was taken while the question was read, or as it ended.
        self._over_question = False
        #: All they said since, in however many turns, until they were silent for a moment.
        self._to_card = ""
        #: The card that they were told how to answer: once.
        self._hinted: "cards.Card | None" = None
        #: When all that was sent has been heard: a guess until the page tells, which alone knows
        #: how long a reading takes. And when told news should have begun.
        self._voice_until = self._begins_by = 0.0
        #: The states the model was told last, and the tasks the page was.
        self._noted = ""
        self._shown: "list[dict[str, str]]" = []

    # ── start and end ──

    def still_confirmed(self) -> bool:
        """BLOCKING. As the last session's own, where it has one."""
        asks = getattr(self._admitted_with, "still_confirmed", None)
        return asks() if callable(asks) else True

    @property
    def resumes(self) -> bool:
        """Whether it goes on from what was said over a socket before."""
        return bool(self._memory.said)

    async def start(self) -> "str | None":
        """``None``, or why the first session did not start."""
        session = self._new_session()
        self._session = session  # closed with the conversation, also when it does not start
        problem = await session.start()
        self._opened_at = self._now()
        return problem

    async def run(self, ws: web.WebSocketResponse) -> str:
        """Over the prepared *ws*, after :meth:`start`: the code it ended with, or ``""``."""
        self._send, self._sound_at = ws.send_json, self._now()
        assert self._session is not None
        self._listen(self._session)
        steps = (self._read(ws), self._work(), self._clock(), self._fill_gaps())
        tasks: "list[asyncio.Task[Any]]" = [asyncio.ensure_future(step) for step in steps]
        try:
            waiting: "set[asyncio.Future[Any]]" = {*tasks, self.over}
            done, _ = await asyncio.wait(
                waiting, timeout=MAX_CONVERSATION_SECS, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                return duplex.CODE_CAP
            if self.over in done:
                return self.over.result()
            for task in tasks:
                if task.done():
                    task.result()
            return ""
        finally:
            try:
                if not self._speaking:  # said, and the voice ended before it was acted on
                    await self._heed()
            finally:
                await duplex._settle(tasks)

    async def aclose(self) -> None:
        """End the sessions. The tasks go on. Safe to call twice."""
        self._card_again()  # nobody answered it: the next socket asks
        self._keep_turn()
        mine = [t for t in (self._relay, self._renewing) if t is not None]
        self._relay = self._renewing = None
        await duplex._settle(mine)
        if self._closing:  # each has a time limit of its own, and is let to its end
            await asyncio.wait(self._closing)
        session, self._session = self._session, None
        if session is not None:
            await _close(session)
        if self.counts.sentences:
            logger.info(
                "live voice ended: %d sentences, %d of a finish nothing told, %d calls, %d renewals",
                self.counts.sentences,
                self.counts.unfounded,
                self.counts.calls,
                self.counts.renewals,
            )

    @staticmethod
    async def _nowhere(_frame: dict[str, Any]) -> None: ...

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()

    # ── the page ──

    async def _read(self, ws: web.WebSocketResponse) -> None:
        """The page's frames until it stops or leaves. A malformed one ends the conversation."""
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                if len(msg.data) % 2:
                    return
                if msg.data:
                    self._sound_at = self._now()
                    self._weigh(msg.data)
                    await self.hear(msg.data)
                continue
            if msg.type != WSMsgType.TEXT or len(msg.data) > duplex.MAX_TEXT_FRAME_BYTES:
                return
            try:
                frame = json.loads(msg.data)
            except ValueError:
                return
            kind = frame.get("type") if isinstance(frame, dict) else None
            if kind == "playing" and isinstance(frame.get("on"), bool):
                self._voice_until = self._now() + (PAGE_PLAYS_SECS if frame["on"] else 0.0)
                continue
            if kind == "heard":
                self._was_heard(frame.get("id"))
                continue
            if kind != "interrupt":
                return
            self._card_unheard()
            # Always answered: until then the page plays nothing that was on its way to it.
            await self._cut(asked=True)
            self._now_in.mute = True

    def _weigh(self, pcm: bytes) -> None:
        """How loud it was while the question was read, and since. The page's own sound alone, in the
        order it was taken: on the same line the page says that the question was heard."""
        if self._card is None:
            return
        loud = _loudness(pcm)
        if self._over_question:
            self._loud_before.append(loud)
            self._over_question = bool(self._unplayed)
        # Up to the end of their answer: a knock after it says nothing about it.
        elif self._speaking or self._sentences_begun == self._begun_before:
            self._loud_since = max(self._loud_since, loud)

    def _began_after(self) -> bool:
        """Their answer has its start after the question's end, as far as its sound can tell."""
        before = self._loud_before or [0.0]
        end = max(before[-END_PIECES:])
        soft = end > max(HUSH, 2 * median(before)) and self._loud_since <= LOUDER_THAN_END * end
        return self._loud_since > LOUDER * max(before) and not soft

    async def hear(self, pcm: bytes) -> None:
        """A piece of the microphone's sound."""
        async with self._mic_turn:
            self._mic.add(pcm)
            session = self._session
            if session is not None and not await _hears(session, pcm):
                self._drop(session)

    # ── the sessions ──

    def _new_session(self) -> ConversationSession:
        """One that knows :meth:`_all_said`. The tasks come with the person's next words
        (:meth:`_note`): a name can be the title of a chat, and the instructions hold nothing
        that anybody else wrote."""
        setup = ConversationSetup(words.INSTRUCTIONS, work.TOOLS, self._all_said().history())
        return self._open_session(setup)

    def _all_said(self) -> Memory:
        """All that was said, but for a sentence under way: a new session hears that."""
        said = Memory(said=list(self._memory.said))
        before = self._unheard() and not self._mic.cut
        pending = "" if self._kept else self._before if before else self._now_in.heard
        if pending:
            said.keep("user", pending)
        return said

    def _listen(self, session: ConversationSession) -> None:
        self._session, self._opened_at = session, self._now()
        self._admitted_with, self._noted, self._now_in.owes = session, "[]", False
        self._relay = asyncio.ensure_future(self._events(session))

    async def _events(self, session: ConversationSession) -> None:
        try:
            async for event in session.events():
                if session is not self._session:
                    return
                if isinstance(event, Ended):
                    break
                await self._on(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("a live voice session failed (%s)", type(exc).__name__)
        self._drop(session)

    def _drop(self, session: ConversationSession) -> None:
        """*session* ended before its time: another one takes the conversation over, at most
        :data:`MAX_LOST` times in a row."""
        if session is not self._session:
            return
        self._session = None
        self._card_again()  # some of their answer may be lost with it
        self._lost = 1 + (self._lost if self._now() - self._opened_at < STEADY_SECS else 0)
        # Nobody listens now, so all sound is kept: what there is can be the start of a sentence
        # that was not told yet.
        self._cut_off = self._unheard()
        if self._cut_off:
            self._replayed, self._heir = self._sentences_begun, None
        self._mic.holds = True
        self._let_go(session)
        if self._renewing is not None and not self._renewing.done():
            return  # it is being replaced already
        if self._lost > MAX_LOST:
            self._end(duplex.CODE_FAILED)
            return
        self._renewing = asyncio.ensure_future(self._replace())

    def _start_over(self, session: ConversationSession) -> None:
        """News and the person's words met in *session*, and it asked for work: from whom, nobody
        can tell. So another session, which never saw the news, hears their sentence alone and
        acts by it. The news waits for the next pause."""
        self._now_in.mute, self._due_at = True, None
        self._before, self._kept = "", False  # all of the turn is in the sound
        if self._shown_after is not None:
            self._shown_after = ""
        self._split_turn()
        self._session, self._cut_off = None, True
        self._replayed, self._heir = self._sentences_begun, None
        self._let_go(session)
        self._renewing = asyncio.ensure_future(self._replace())

    def _met_news(self) -> bool:
        """The sound of this turn may be needed once more, for :meth:`_start_over`."""
        turn = self._now_in
        young = self._now() < self._words_at + MET_SECS
        return turn.persons and turn.news is not None and not turn.mute and young

    def _let_go(self, session: ConversationSession) -> None:
        closing = asyncio.ensure_future(_close(session))
        self._closing.add(closing)
        closing.add_done_callback(self._closing.discard)

    def _end(self, code: str) -> None:
        if not self.over.done():
            self.over.set_result(code)

    def _unheard(self) -> bool:
        """The person is in the middle of a sentence, or its words have not come yet."""
        due = self._words_due and self._now() - self._stopped_at < NO_WORDS_SECS
        return self._speaking or due

    def _quiet(self) -> bool:
        """Nobody speaks, nothing is being done and nothing is about to be said."""
        now = self._now()
        return not (
            self._unheard()
            or self._due_at is not None
            or self._open_calls
            or now < max(self._voice_until, self._begins_by) + SETTLE_SECS
            or now < max(self._words_at, self._stopped_at) + AFTER_WORDS_SECS
            or (self._card is not None and now < self._card_until)
        )

    async def _replace(self) -> None:
        """A new session in the place of the one that ends soon, or that is gone."""
        tries = 0
        session: "ConversationSession | None" = None
        try:
            while True:
                last = self._opened_at + self._secs - RENEW_NOW_SECS
                hard = last + RENEW_NOW_SECS / 2
                while self._session is not None and not self._quiet() and self._now() < last:
                    await asyncio.sleep(TICK_SECS)
                if not await self._desk.admitted():  # what was said goes to nobody else
                    self._end(duplex.CODE_REVOKED)
                    return
                given = self._all_said().said
                session = self._new_session()
                try:
                    problem = await bounded(session.start, duplex.START_SECS)
                except Exception as exc:
                    problem = duplex.DUPLEX_NO_ANSWER
                    logger.warning("a live voice session did not start (%s)", type(exc).__name__)
                # They talked while it started: it knows nothing of that, so once more.
                since = _added(given, self._all_said().said)
                if not problem and since and self._session is not None and self._now() < hard:
                    await _close(session)
                    continue
                if not problem and since:  # no time to start once more: before it hears the rest
                    note = f"[note] Said while you started: {json.dumps(since, ensure_ascii=False)}"
                    problem = "" if await _takes(session, note) else duplex.DUPLEX_NO_ANSWER
                if not problem and await self._switch(session) and self._session is session:
                    return
                problem = problem or duplex.DUPLEX_NO_ANSWER  # it was gone again at once
                await _close(session)
                tries += 1
                if self._session is not None and self._now() < hard:
                    await asyncio.sleep(RENEW_NOW_SECS / 3)
                    continue  # the old one still listens
                waits = (duplex.DUPLEX_NO_ANSWER, duplex.DUPLEX_TOO_MANY)
                if problem in waits and tries <= MAX_LOST:
                    await asyncio.sleep(tries)
                    continue  # the network may come back, or another session end
                self._end(problem if problem in duplex.START_CODES else duplex.CODE_FAILED)
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("a live voice session was not replaced (%s)", type(exc).__name__)
            self._end(duplex.CODE_FAILED)
        finally:
            if session is not None and session is not self._session:
                await _close(session)  # the conversation ended while it started

    async def _switch(self, session: ConversationSession) -> bool:
        """*session* takes the microphone. A sentence under way is played to it from its start;
        in a pause only what may be the start of one that nobody told yet. False, with nothing
        changed, when it does not take that sound."""
        async with self._mic_turn:
            old, relay = self._session, self._relay
            lost = old is None
            again = self._cut_off if lost else self._unheard()
            # From here on the new one does what the sentence asks for, and not both.
            before = self._replayed, self._heir
            self._replayed, self._heir = self._sentences_begun if again else -1, session
            for pcm in self._mic.parts(whole=again or lost):
                if not await _hears(session, pcm):
                    self._replayed, self._heir = before
                    return False
            if self._plays:  # the rest of that sentence does not come
                self._plays = False
                await self._said(duplex.SAID_INTERRUPTED)
            now = self._now()
            if again:
                if self._mic.cut:
                    self._before = "" if self._kept else self._now_in.heard
                elif self._shown_after is not None:
                    await self._send({"type": "again", "keep": self._shown_after})
                    self._shown_after = None
                self._split_turn()
                self._stopped_at = now
            # The words of a sentence played again are still to come.
            self._speaking, self._words_due, self._mic.holds = False, again, again or lost
            self._replay_kept = now + NO_WORDS_SECS
            self._listen(session)
            if old is not None:
                self._let_go(old)
            self.counts.renewals += 1
        if relay is not None and relay is not asyncio.current_task():
            await duplex._settle([relay])
        return True

    # ── what the model hears and says ──

    async def _on(self, event: Any) -> None:
        if isinstance(event, Speaking):
            await self._on_speaking(event.on)
        elif isinstance(event, Transcript):
            if event.final:
                await self._on_words(event.text)
        elif isinstance(event, ToolCall):
            turn = self._now_in
            if self._wordless is not None:
                # They speak again and no word of it came yet. What is called now follows from the
                # states told at that moment, or from a turn that they have just cut off.
                turn = self._wordless
            self._due_at, turn.owes = None, False
            turn.calls += 1
            if turn.calls > MAX_CALLS:  # no answer: the model goes round in circles
                self.counts.calls += 1
                self._desk.audit(event.name, "denied")
                return
            self._open_calls += 1
            asked = _Asked(event, turn, self._session, self._sentences_begun, turn.heard)
            self._calls.put_nowait(asked)
        elif isinstance(event, (OwnSpeech, OwnSpeechEnd)):
            if isinstance(event, OwnSpeech) and event.tool:
                self._desk.audit(event.tool, "ok")
            if self._held or self._undecided():
                self._held.append(event)  # what it says to a stop waits until that is done
            else:
                await self._on_its_voice(event)

    def _undecided(self) -> bool:
        """What they said may be a stop, or the answer to a card, and was not acted on yet."""
        if not self._heeded and words.stop_level(self._utterance):
            return True
        return self._answers_card()

    def _answers_card(self) -> bool:
        """What they said since the card was played is an answer to it, as far as it goes."""
        said = self._to_card
        return self._card is not None and bool(cards.verdict(said) or cards.is_unclear(said))

    async def _on_its_voice(self, event: "OwnSpeech | OwnSpeechEnd") -> None:
        if isinstance(event, OwnSpeech):
            await self._on_own_speech(event)
        else:
            if event.reason == duplex.SAID_INTERRUPTED:
                await self._cut()
            elif self._plays:
                self._plays = False
                await self._said(duplex.SAID_DONE)

    async def _on_speaking(self, on: bool) -> None:
        self._end_card()  # before this can hold it open
        self._speaking = on
        if not on:
            # Kept until its words came: they can come before this or after.
            self._stopped_at, self._words_due = self._now(), not self._utterance
            self._sound_is_done()
            return
        self._held.clear()  # they speak on before it was heard
        over_voice = self._is_heard()
        self._card_unheard()
        await self._cut()
        if self._utterance:
            await self._heed()  # the sentence before this one is whole, and may be a stop
        self._mic.holds = True
        self._over_voice, self._wordless = over_voice, _Turn(persons=True, refuses=_AT_ONCE)
        if self._now_in.mute:  # nothing of that turn comes any more, this one is another
            self._keep_turn()
        # A pause inside a sentence: the turn goes on until the model answers.
        self._before = "" if self._kept else self._now_in.heard
        self._utterance, self._heeded, self._shown_after = "", False, None
        self._sentences_begun += 1
        await self._note()

    async def _on_words(self, text: str) -> None:
        text = redact_via_context(text).strip()
        self._words_due = False
        if not text:
            self._sound_is_done()
            return
        self._utterance, self._wordless = f"{self._utterance} {text}".strip(), None
        self._shown_after = self._before
        shown, begins = self._now_in.heard, self._kept
        if begins:
            shown = ""
            beside, turn = self._news_beside(), _Turn(persons=True)
            if beside is not None:
                turn.news, turn.refuses, turn.founded = beside, _AT_ONCE, True
            self._now_in, self._kept = turn, False
        redacted = redact_via_context(f"{shown} {text}").strip()
        self._now_in.heard = redacted
        asked = self._card is not None and not self._unplayed
        if asked and self._sentences_begun > self._begun_before:
            self._to_card = f"{self._to_card} {text}".strip()
        self._due_at = self._words_at = self._now()
        self._sound_is_done()
        if redacted != f"{shown} {text}".strip():  # a secret in two parts: shown as a whole
            await self._send({"type": "again", "keep": ""})
            text = redacted
        await self._send({"type": "final", "text": text, "begins": begins})
        if words.stop_level(self._utterance):  # the voice at once: it can be the start of more
            await self._cut()

    def _sound_is_done(self) -> None:
        """Let go of the sentence's sound, once it is whole and its words came."""
        if not (self._speaking or self._words_due or self._met_news()):
            self._mic.sentence_is_whole()

    def _news_beside(self) -> "work.News | None":
        """The start of speech is told late, so news can go out while the person already speaks.
        The model then answers the news and their words in one, and what it calls may come from
        either. The same with the result of a call it made for news."""
        last = self._now_in
        return last.news if last.owes and not last.persons else None

    async def _note(self) -> None:
        """The tasks' states of now, given as the person begins to speak: the model hears it
        before their words and says nothing to it. Only ids and states, which are core's own
        words: a call that this led to could come after theirs, and a title can be anybody's."""
        rows = [{"id": row["id"], "state": row["state"]} for row in self._desk.states()]
        states = json.dumps(rows, ensure_ascii=False)
        if states == self._noted:
            return
        self._noted = states
        await self._tell(f"[note] Tasks now: {states}")

    async def _tell(self, text: str) -> None:
        session = self._session
        if session is not None and not await _takes(session, text):
            self._drop(session)

    def _keep_turn(self) -> None:
        """The person's words go into the memory once their turn is over."""
        if not self._kept:
            self._memory.keep("user", self._now_in.heard)
        self._kept = True

    def _split_turn(self) -> None:
        """Only what was said before the sentence under way goes into the memory."""
        if not self._kept and self._before:
            self._memory.keep("user", self._before)
        self._before, self._utterance, self._kept = "", "", True

    async def _on_own_speech(self, piece: OwnSpeech) -> None:
        if piece.text:
            await self._on_sentence(piece)
        if not piece.pcm16 or not self._plays:
            return
        pcm, rate = piece.pcm16, piece.sample_rate
        if rate not in duplex.SAMPLE_RATES or len(pcm) % 2 or len(pcm) > duplex.MAX_PIECE_BYTES:
            raise duplex.ProviderFailed("speech audio")
        self._voice_until = max(self._now(), self._voice_until) + len(pcm) / 2 / rate
        audio = base64.b64encode(duplex._wav(pcm, rate)).decode("ascii")
        await self._send({"type": "speech", "id": self._id(), "audio": audio})

    async def _on_sentence(self, piece: OwnSpeech) -> None:
        """A sentence is about to be heard. What it says of a finish is counted, not judged."""
        turn = self._now_in
        self._plays, self._due_at, turn.answered, turn.owes = False, None, True, False
        self._keep_turn()
        if self._utterance:
            async with self._heeding:  # a stop that is under way
                pass
        if turn.news is not None:
            if not (turn.persons or self._desk.stands(turn.news)):
                turn.mute = True  # a card that was clicked meanwhile
        if turn.mute:
            return
        text = redact_via_context(piece.text)
        self._card_again()  # from here on a yes could mean this
        if self._memory.said and self._memory.said[-1][0] == "assistant":
            both = f"{self._memory.said[-1][1]} {text}"
            if (redacted := redact_via_context(both)) != both:
                text = redacted  # a secret in two parts: shown as a whole, and not played
        self._sentence += 1
        self.counts.sentences += 1
        self.counts.unfounded += words.says_finished(text) and not self._knows_a_finish()
        # Sound can not be redacted, so words that were are shown and not played.
        self._plays = text == piece.text and piece.sample_rate > 0
        self._memory.keep("assistant", text)
        # What the page has read when there is no sound, or none that it can play. One that was
        # redacted is only shown.
        whole = text == piece.text
        spoken = redact_via_context(strip_markdown(text)).strip() if whole else ""
        if spoken and not piece.sample_rate:
            # The page reads it aloud, so "stop" over it means the voice too.
            self._voice_until = max(self._now(), self._voice_until) + _reading(text)
        await self._send(
            {
                "type": "reply",
                "id": self._id(),
                "text": text,
                "sound": self._plays,
                "spoken": spoken,
            }
        )
        if turn.news is not None and not (turn.persons and turn.news.waits):
            self._told(turn.news)  # one that waits for them is told by itself, not beside a reply

    async def _read_card(self, news: work.News, card: cards.Card) -> None:
        """Ask the person for the yes in the gateway's own sentence. It has no sound of the model,
        so the page's reader speaks it: they hear exactly what they answer."""
        question = card.text(news.task, self._in_chinese())
        # A plain sentence loses nothing on its way to the reader but the lines in its names.
        if duplex.as_read(question) != question.replace("_", " "):
            self._desk.only_click(news)  # its reader would leave words out
            return
        await self._ask_for(news, question)
        self._told(news)
        await self._tell(
            f"[note] The system just asked the person for a permission of {news.task}. A plain yes or "
            "no goes to the system and not to you. With a wish beside it, as in 'yes, but not that "
            f"part', it is for you and allows nothing: call send_message to {news.task} with the wish."
        )

    async def _ask_for(self, news: work.News, text: str) -> None:
        """Have *text* read out. An answer to the card of *news* counts from its end on."""
        await self._say(text, confirm=True)
        self._card, self._unplayed, self._to_card = news, self._id(), ""
        self._card_until = self._voice_until = self._now() + HEARD_SECS
        self._loud_before, self._loud_since, self._over_question = [], 0.0, True

    def _in_chinese(self) -> bool:
        last = next((text for who, text in reversed(self._memory.said) if who == "user"), "")
        return words.is_chinese(last)

    async def _say(self, text: str, *, confirm: bool = False) -> None:
        """A sentence of the gateway itself, for the page's reader. The model says nothing beside
        it, until the person speaks or there is other news. *confirm*: the page tells when all of
        it was heard."""
        self._keep_turn()
        self._now_in, self._due_at = _Turn(founded=True, answered=True, mute=True), None
        self._sentence += 1
        self._memory.keep("assistant", text)
        self._voice_until = max(self._now(), self._voice_until) + _reading(text)
        # ``spoken``: the page's reader speaks it, in whatever language.
        frame = {
            "type": "reply",
            "id": self._id(),
            "text": text,
            "sound": False,
            "spoken": duplex.as_read(text).strip(),
        }
        await self._send({**frame, "confirm": True} if confirm else frame)

    def _was_heard(self, sentence: object) -> None:
        """The page played a sentence of the gateway's own to its end. Only then can a yes mean
        the card: how long its reader takes is nothing to guess at."""
        if self._unplayed and sentence == self._unplayed and self._now() <= self._card_until:
            self._unplayed, self._voice_until, self._played_at = "", self._now(), self._now()
            self._card_until = self._now() + CARD_SECS
            self._begun_before = self._sentences_begun

    def _card_unheard(self) -> None:
        if self._unplayed:
            self._card_again()  # they did not hear all of it

    def _card_again(self) -> None:
        """The card was not heard whole, or something else was said since: it is read again in
        the next pause, and after :data:`MAX_TELLS` times it waits for a click."""
        news, self._card, self._unplayed = self._card, None, ""
        self._to_card = ""
        if news is not None and news.tries >= MAX_TELLS:
            self._desk.only_click(news)
        elif news is not None:
            self._memory.news.setdefault(news.task, news)

    def _end_card(self) -> None:
        """No reader, or no answer that began in time: the card waits for a click."""
        until = self._card_until if self._unplayed else self._played_at + ANSWER_SECS
        answers = self._to_card or self._unheard()
        if self._card is not None and self._now() > until and not answers:
            self._card.tries = MAX_TELLS
            self._card_again()

    async def _answer_card(self) -> None:
        """A plain yes or no, whole and with nothing beside it, answers the card read last. Any
        other words are the model's, also a yes with a condition, and the card is read again
        before a yes counts: "under no circumstances", a pause, "approve it" is one sentence."""
        turn, news, heard = self._now_in, self._card, self._to_card
        if news is None or self._unplayed or not self._is_over(YES_SECS):
            return
        if not heard:  # nothing came: the service often misses one short word
            if self._now() > self._played_at + HINT_SECS:
                await self._hint(news)
            return
        answers, said, self._to_card = self._answers_card(), cards.verdict(heard), ""
        parts = self._sentences_begun - self._begun_before
        if not answers:
            self._card_again()
            return
        turn.mute, turn.refuses, self._heeded = True, _FOR_A_CARD, True
        self._due_at = None
        self._keep_turn()
        # Not every part of what they say is written down, and one can be a "not".
        if cards.is_unclear(heard) or (said == cards.YES and parts > 1):
            if self._hinted == news.card:
                self._card_again()  # else the rest of this, after a pause, would be an answer
            else:
                await self._hint(news)
            return
        if said == cards.YES and not self._began_after():
            self._card_again()  # it can have begun before they had heard what it allows
            return
        number, chinese = news.task.rpartition(" ")[2], self._in_chinese()
        self._card = None
        done = await self._desk.answer_card(news, said == cards.YES)
        if not done:
            text = self._not_taken(news, chinese)
        elif said == cards.YES:
            text = f"好，任务{number}继续。" if chinese else f"Okay, task {number} goes on."
        else:
            text = (
                f"好，没有允许任务{number}。" if chinese else f"Okay, task {number} may not do it."
            )
        await self._receipt(turn, text)

    async def _hint(self, news: work.News) -> None:
        """Say once how to answer. The card stays open, and no yes counts before this was heard."""
        if self._hinted == news.card:
            return
        self._hinted = news.card
        if not self._desk.still_asks(news):
            self._card = None  # answered in the app meanwhile
            return
        await self._ask_for(news, cards.hint(self._in_chinese()))

    async def _receipt(self, turn: _Turn, text: str) -> None:
        """What became of their answer, unless they went on to something else meanwhile."""
        if turn is self._now_in and not self._unheard():
            await self._say(text)

    def _not_taken(self, news: work.News, chinese: bool) -> str:
        if self._desk.still_asks(news):
            self._desk.only_click(news)  # it would be refused again
            return (
                "这个要你在应用里点一下。" if chinese else "That one needs your click in the app."
            )
        return "这个许可已经不在了。" if chinese else "That permission is not open any more."

    def _knows_a_finish(self) -> bool:
        """This turn, or the states the model was given, tell of something that is over."""
        return self._now_in.founded or any(
            row["state"] == work.FINISHED for row in self._desk.states()
        )

    def _id(self) -> str:
        return str(self._sentence)

    async def _said(self, reason: str, **more: bool) -> None:
        await self._send({"type": "said", "id": self._id(), "reason": reason, **more})

    def _is_heard(self) -> bool:
        """Some of the voice is still to be heard."""
        return self._now() < self._voice_until

    async def _cut(self, *, asked: bool = False) -> None:
        """Stop the voice now. The page drops what it has not played. When it *asked*, it is told
        that this is the answer, also with nothing left."""
        if asked or self._is_heard() or self._plays:
            self._voice_until = self._now()
            self._plays = False
            await self._said(duplex.SAID_INTERRUPTED, **({"asked": True} if asked else {}))

    # ── the words that stop ──

    async def _heed(self) -> None:
        """Act on the stop word that the whole of the sentence is, once, without the model. Who
        comes meanwhile waits until that is done."""
        async with self._heeding:
            news = self._card
            if news is not None and self._answers_card():
                if self._desk.still_asks(news) or not words.stop_level(self._utterance):
                    return  # "do not do it" declines the card, and pauses no task
                self._card = None  # answered in the app meanwhile: they mean the work
            if not self._heeded and self._utterance:  # its words can be very late
                level = words.stop_level(self._utterance)
                self._heeded = bool(level)  # else more words can still make it one
                await self._stop_by(level)
                if level and not self._speaking:
                    self._mic.sentence_is_whole(keep=0.0)  # no other session hears it once more

    async def _stop_by(self, level: str) -> None:
        turn = self._now_in
        bare = level == words.VOICE and words.is_bare_stop(self._utterance)
        if bare and not self._over_voice:
            level = words.WAIT  # there is no voice to stop, so it means the work
        if not level:
            return
        if level == words.VOICE:
            turn.mute, turn.refuses, self._due_at = True, _ONLY_QUIET, None
            return
        self._sentence_of_stop = self._sentences_begun
        if level in (words.ALL, words.HOLD):
            turn.halt = await self._desk.stop_all()  # a pause: "go on" brings it all back
            turn.founded = True
            left = turn.halt.get("still_running", [])
            self._ask(_LEFT.format(", ".join(left)) if left else "", turn.halt)
            return
        turn.halt = await self._desk.halt_word(work.STOPPED if level == words.THIS else work.PAUSED)
        paused = turn.halt["tasks"]
        left = turn.halt.get("still_running", [])
        turn.founded = bool(paused)
        if not (paused or left):
            # Nothing to stop, and still no leave to go on. "Cancel that" can mean a paused one.
            turn.halt = {} if level == words.THIS else {"tasks": [], "note": "none was at work"}
            if bare:
                turn.mute, self._due_at = True, None
        if paused and (one := turn.halt.get("one_of_many")):
            # Told once, by news: what the model says to the words themselves may be a guess.
            turn.mute, turn.refuses = True, _WHICH
            self._due_at = None
            self._ask(
                f"The words cancelled this task: {json.dumps(one, ensure_ascii=False)}. The others "
                "go on. Say which one it was. If they meant another one, resume this and cancel "
                "that.",
                turn.halt,
            )
        elif turn.halt:
            self._ask(_LEFT.format(", ".join(left)) if left else "", turn.halt)

    def _ask(self, text: str, halt: "Mapping[str, Any]") -> None:
        """Have the person asked *text*, and told what the stop left unread. The model may not
        ask for the stop itself, so it hears of that as news."""
        if unread := halt.get("maybe_not_read"):
            text += (
                " What you passed on before the stop may not have been read: "
                f"{json.dumps(unread, ensure_ascii=False)}. Say so, and that they can ask again."
            )
        if text:
            self._memory.news[""] = work.News("", text.strip(), True, "")

    def _is_over(self, secs: float = LAST_WORDS_SECS) -> bool:
        """The person's sentence is whole. The last words can come a little after the service
        told the end of the sound."""
        quiet = self._now() - max(self._stopped_at, self._words_at)
        return not self._unheard() and quiet >= secs

    async def _whole_words(self, turn: _Turn) -> str:
        """Wait for the last words of the *turn* a call came in, also when they begin to speak
        again, then act on them if they are a stop: that goes before what the model makes of it.
        The words of another turn that began meanwhile, which can take the wish back."""
        while not self._is_over():
            await asyncio.sleep(TICK_SECS)
        await self._heed()
        return "" if turn is self._now_in else self._now_in.heard

    # ── the tools ──

    async def _work(self) -> None:
        """Calls run in the order they came; the ones of one turn that came together are answered
        together. After one that failed the rest of them is not done."""
        ahead: "_Asked | None" = None
        while True:
            batch, ahead = [ahead or await self._calls.get()], None
            turn, session = batch[0].turn, batch[0].session
            answers: "list[tuple[str, Mapping[str, Any]]]" = []
            failed, asked = "", False
            while batch:
                asks = batch.pop(0)
                call = asks.call
                if failed:
                    answer: "dict[str, Any] | None" = {
                        "not_done": f"the step before failed: {failed}"
                    }
                    self._desk.audit(call.name, "denied")
                else:
                    answer = await self._answer(asks)
                    failed = str((answer or {}).get("error") or "")
                if answer is not None:
                    answers.append((call.call_id, answer))
                    asked |= bool(failed) or call.name not in work.ACTS
                if self._calls.empty():
                    await asyncio.sleep(BATCH_SECS)
                if self._calls.empty():
                    break
                following = self._calls.get_nowait()
                if following.turn is turn and following.session is session:
                    batch.append(following)
                else:
                    ahead = following
            self._open_calls = self._calls.qsize() + (ahead is not None)
            if turn is self._now_in and not (self._speaking or self._answers_card()):
                self._keep_turn()
            # It can say "it has started" beside the call: then only what it asked for is owed.
            waits = turn is self._now_in and not turn.mute
            if waits and (asked or not turn.answered):
                self._due_at = self._now()
            if turn is not self._now_in and not turn.persons:
                # What follows from this result can come after the person's words by now.
                self._now_in.refuses = self._now_in.refuses or _AT_ONCE
            if session is None or session is not self._session or not answers:
                continue  # the next session is told the tasks with the person's next words
            if turn.news is not None:
                turn.owes = True
            try:
                await bounded(lambda: session.tool_results(answers), duplex.CALL_SECS)
            except Exception as exc:
                logger.debug("live voice answers were not taken (%s)", type(exc).__name__)
                self._drop(session)

    async def _answer(self, asks: _Asked) -> "dict[str, Any] | None":
        """What a call gets, by the rights of the turn it came in. ``None`` is no answer: a
        model that repeats itself without end stops at that, and hears the next sentence as
        ever. Each leaves one line in the security log, here or in :meth:`Desk.call`."""
        call, turn = asks.call, asks.turn
        self.counts.calls += 1
        if call.name == "ignore":
            self._desk.audit(call.name, "ok")
            # After it answered or did something it means "nothing more", and takes back nothing.
            if turn.calls == 1 and not turn.answered:
                turn.mute = True
                self._due_at = None if turn is self._now_in else self._due_at
                if turn.news is not None and turn.news.tries >= MAX_TELLS:
                    self._told(turn.news)
            return None  # an answer gives it another turn, in which it calls this again
        since = ""
        may = turn.persons and (turn.refuses is None or turn is self._now_in)
        if call.name in work.ACTS and may:
            since = await self._whole_words(turn)
        refusal = turn.refuses if turn.persons else _NOT_ASKED
        if turn is self._now_in and self._answers_card():
            refusal = _FOR_A_CARD
        # The model hears the words that stopped the work too, and may ask for the same.
        same = turn.halt is not None and asks.sentence == self._sentence_of_stop
        stops = call.name in ("cancel_task", "pause_task")
        if asks.sentence < self._sentence_of_stop or (same and not stops and refusal is None):
            refusal = _TOO_LATE
        elif asks.sentence == self._replayed and asks.session is not self._heir:
            refusal = _HEARD_AGAIN
        elif (
            refusal is None
            and not same
            and not words.adds_nothing(f"{turn.heard[len(asks.heard):]} {since}")
        ):
            refusal = {"error": _SAID_MORE, "they_said": f"{turn.heard} {since}".strip()}
        if call.name in work.ACTS and refusal is not None:
            self._desk.audit(call.name, "denied")
            session, renewing = (
                asks.session,
                self._renewing is not None and not self._renewing.done(),
            )
            if turn is self._now_in and self._met_news() and self._mic.holds and not renewing:
                if session is not None and session is self._session and not self._mic.cut:
                    self._start_over(session)
            return dict(refusal)
        key = json.dumps([call.name, dict(call.arguments)], sort_keys=True, ensure_ascii=False)
        if call.name in work.ACTS and key in turn.did:
            self._desk.audit(call.name, "ok")
            return {"ok": True, "note": "already done in this turn. Say nothing more."}
        if stops and same and turn.halt:
            # A second press of the same Stop would be a hard one, and nobody asked for that.
            self._desk.audit(call.name, "ok")
            return turn.halt
        if turn is self._now_in and self._is_over():
            self._keep_turn()
        answer = await self._desk.call(call.name, call.arguments, turn.heard)
        if "error" not in answer:
            turn.did.add(key)
            ends = call.name in ("cancel_task", "pause_task", "resume_task")
            turn.founded |= ends or answer.get("state") == work.FINISHED
            did = {"create_task": "started", "send_message": "passed on to"}.get(call.name)
            if did:
                # For the next session: what "it" is, and that it is not to be sent once more.
                self._memory.keep("assistant", f"({did} {answer.get('task_id')})")
        return answer

    # ── time ──

    async def _fill_gaps(self) -> None:
        """Quiet in place of the page's sound when none came for :data:`SOUND_GAP_SECS`. Not in
        :meth:`_clock`: a session that is slow to take it holds no stop back."""
        while True:
            await asyncio.sleep(TICK_SECS)
            if self._now() - self._sound_at > SOUND_GAP_SECS:
                await self.hear(_QUIET)

    async def _clock(self) -> None:
        """What nobody's event brings: news, an answer that does not come, a session's age."""
        look_at = 0.0
        while True:
            await asyncio.sleep(TICK_SECS)
            now = self._now()
            if now >= look_at:
                look_at = now + LOOK_SECS
                for news in await self._desk.look():
                    self._memory.news[news.task] = news
                fresh = {k: n for k, n in self._memory.news.items() if self._desk.stands(n)}
                self._memory.news = fresh
                if (tasks := self._desk.shown()) != self._shown:
                    self._shown = tasks
                    await self._send({"type": "tasks", "tasks": tasks})
                kept = self._session is None or self._unheard() or now < self._replay_kept
                self._mic.holds = self._mic.holds and (kept or self._met_news())
            if not self._heeded and self._is_over():
                await self._heed()  # also when the session is lost: it needs no model
            while self._held and not self._undecided():
                event = self._held[0]
                try:
                    await self._on_its_voice(event)
                except duplex.ProviderFailed:
                    if self._session is not None:
                        self._drop(self._session)
                if self._held and self._held[0] is event:
                    del self._held[0]
            self._end_card()  # first: a late hint would open it again
            await self._answer_card()
            if self._session is None:
                continue
            due = self._due_at
            if (
                due is not None
                and now > due + NUDGE_SECS
                and not (self._open_calls or self._speaking)
            ):
                self._due_at, self._begins_by = None, now + BEGIN_SECS
                if again := self._once_more():
                    await self._tell(again)
            renewing = self._renewing is not None and not self._renewing.done()
            if not renewing and now > self._opened_at + self._secs - RENEW_SECS:
                self._renewing = asyncio.ensure_future(self._replace())
            elif not renewing and self._memory.news and self._quiet():
                await self._tell_news()

    def _once_more(self) -> str:
        """What the model is told when it said nothing, or nothing if that is old by now."""
        if (news := self._now_in.news) is not None and not self._now_in.persons:
            still = self._memory.news.get(news.task) is news and self._desk.stands(news)
            if not still or news.tries >= MAX_TELLS:
                self._told(news)
                # What it makes of that can come at any time, beside other words. Another
                # session owes nothing.
                if self._renewing is None or self._renewing.done():
                    self._renewing = asyncio.ensure_future(self._replace())
                return ""
            news.tries += 1
            self._due_at = self._now()
            return f"[event] {news.text}"
        said = json.dumps(self._now_in.heard, ensure_ascii=False)
        return (
            "[event] The person heard no answer yet. Do nothing twice. Answer them in one short "
            f"sentence. They said: {said}"
        )

    async def _tell_news(self) -> None:
        """The next piece of news, one at a time. What waits for the person goes first. It stays
        in the memory until the model speaks of it or was told :data:`MAX_TELLS` times, so a
        socket that goes meanwhile loses none."""
        for old in [one for one in self._memory.news.values() if one.tries >= MAX_TELLS]:
            self._told(old)  # given up on a socket that went before it was settled
        if not self._memory.news:
            return
        news = min(self._memory.news.values(), key=lambda one: not one.waits)
        if not self._desk.stands(news):  # a card can be answered since the last look
            del self._memory.news[news.task]
            return
        self._keep_turn()
        self._card_again()  # from here on a yes could mean this
        news.tries += 1
        if news.card is not None and news.tries <= MAX_TELLS:
            await self._read_card(news, news.card)
            return
        self._due_at = self._now()
        self._now_in = _Turn(news=news, founded=True, owes=True)
        self._begins_by = self._due_at + BEGIN_SECS
        await self._tell(f"[event] {news.text}")

    def _told(self, news: work.News) -> None:
        if self._memory.news.get(news.task) is news:
            del self._memory.news[news.task]
            self._desk.settled(news)


def _added(given: "list[tuple[str, str]]", now: "list[tuple[str, str]]") -> Any:
    """What *now* has after its common start with *given*: an entry can stand there twice."""
    same = 0
    while same < min(len(given), len(now)) and given[same] == now[same]:
        same += 1
    return now[same:]


def _reading(text: str) -> float:
    return len(text) * (READING_SECS if words.is_chinese(text) else READING_LETTER_SECS)


async def _hears(session: ConversationSession, pcm: bytes) -> bool:
    """Whether *session* took the sound. One that raises or does not answer is gone."""
    try:
        return await bounded(lambda: session.send_audio(pcm), duplex.CALL_SECS)
    except Exception as exc:
        logger.warning("a live voice session took no sound (%s)", type(exc).__name__)
        return False


async def _takes(session: ConversationSession, text: str) -> bool:
    """Whether *session* took a text of core's."""
    try:
        await bounded(lambda: session.tell(text), duplex.CALL_SECS)
        return True
    except Exception as exc:
        logger.debug("a live voice text was not taken (%s)", type(exc).__name__)
        return False


async def _close(session: ConversationSession) -> None:
    try:
        await bounded(session.close, duplex.CALL_SECS)
    except Exception as exc:
        logger.warning("a live voice session did not close (%s)", type(exc).__name__)


async def run_conversation(
    ws: web.WebSocketResponse, conversation: Conversation, *, ended: "asyncio.Future[str]"
) -> str:
    """Run *conversation* over the prepared *ws*, as ``duplex_voice.run_session`` does for a
    voice that only reads. *ended* resolves with the code of a withdrawn grant. The caller closes
    *ws*."""
    code, tasks = "", []
    try:
        if ended.done():  # withdrawn while it waited for the socket before it: nobody is told
            code = ended.result()
            return "revoked"
        starting = asyncio.ensure_future(conversation.start())
        # The page says nothing before ``ready``, so what comes first is that it has gone.
        gone = asyncio.ensure_future(ws.receive())
        tasks = [starting, gone]
        first: "list[asyncio.Future[Any]]" = [starting, gone, ended]
        await asyncio.wait(first, timeout=duplex.START_SECS, return_when=asyncio.FIRST_COMPLETED)
        if ended.done():
            code = ended.result()
        elif gone.done():
            return "ok"
        elif not starting.done():
            code = duplex.CODE_FAILED
        elif problem := starting.result():
            code = problem if problem in duplex.START_CODES else duplex.CODE_FAILED
        else:
            await duplex._settle([gone])
            limit = int(MAX_CONVERSATION_SECS * 1000)
            await ws.send_json(
                {
                    "type": "ready",
                    "converses": True,
                    "resumes": conversation.resumes,
                    "max_duration_ms": limit,
                }
            )
            running = asyncio.ensure_future(conversation.run(ws))
            tasks.append(running)
            both: "list[asyncio.Future[Any]]" = [running, ended]
            await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
            code = ended.result() if ended.done() else running.result()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if not ws.closed:
            logger.warning("the live voice failed (%s)", type(exc).__name__)
            code = duplex.CODE_FAILED
    finally:
        for task in tasks:
            task.cancel()
        if code:
            await duplex.tell_end(ws, code)
        await duplex._settle(tasks)
        await conversation.aclose()
    return {
        "": "ok",
        duplex.CODE_CAP: "timeout",
        duplex.CODE_REVOKED: "revoked",
        duplex.CODE_OFF: "revoked",
        CODE_MOVED: "revoked",
    }.get(code, "error")


__all__ = ["CODE_MOVED", "Conversation", "Memory", "run_conversation"]
