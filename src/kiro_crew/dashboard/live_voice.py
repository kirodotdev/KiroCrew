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
from dataclasses import replace
from typing import Any, Awaitable, Callable, Coroutine, Final, Mapping

from aiohttp import WSMsgType, web

from kiro_crew.dashboard import duplex_voice as duplex
from kiro_crew.dashboard import live_voice_hands as hands
from kiro_crew.dashboard import live_voice_notes as notes
from kiro_crew.dashboard import live_voice_sound as sound
from kiro_crew.dashboard import live_voice_tasks as work
from kiro_crew.dashboard import live_voice_words as words
from kiro_crew.dashboard.live_voice_asking import CardTalk
from kiro_crew.dashboard.live_voice_turn import MAX_TELLS, Asked, Counts, Memory, Turn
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
#: Words came and it was still this long: they are done, also when the service does not say so.
STILL_SECS = 1.0
#: A pause this long can be the end of what they say.
PAUSE_SECS = 0.2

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
#: Speech with no words at all, as a cough: after this nothing is waited for.
NO_WORDS_SECS = 3.0
#: How long after the end of the sound the last words of a sentence can come.
LAST_WORDS_SECS = 0.3
#: About how long a text with no sound takes to be read, a character: Chinese, and any other.
READING_SECS, READING_LETTER_SECS = 0.2, 0.07

#: With no sound from the page this long, quiet goes to the model in its place. It takes a gap for
#: the middle of a sentence and answers only once it hears that the sentence is over.
SOUND_GAP_SECS = 0.5

#: How long a page that says it plays is believed. It says so again with each sentence.
PAGE_PLAYS_SECS = 60.0

#: The calls of one turn, its own steps in an app apart (``hands.MAX_STEPS``). Past
#: it the model goes round in circles.
MAX_CALLS = 10
#: The same for looks and steps in a row that did nothing.
MAX_IDLE = 20
#: How many of its last steps the model gets back with each answer, and how much of each.
MAX_DONE, MAX_STEP_CHARS = 12, 120
#: How long after a step that is called once more the words of its end can come.
BESIDE_SECS = 0.6
#: A call that comes this soon after an answer was asked for before the model had read that.
READS_SECS = 0.15
#: Calls that come within this belong together and are answered together.
BATCH_SECS = 0.03
#: In ``Turn.held_until``: the answer that says so is not with the model yet.
_UNTOLD: Final = float("inf")
#: There too: any text for the app that has one and was opened once more since.
_ANEW: Final = 0
#: How many steps in a row have to fail before an agent gets the wish.
STUCK_AT = 2
#: While a step runs nobody is told anything: its answer comes first.
_NOT_YET: Final = "-"

Send = Callable[[dict[str, Any]], Awaitable[None]]
Open = Callable[[ConversationSetup], ConversationSession]


class Conversation(CardTalk):
    """The conversation of one socket. :meth:`run` until it ends; its answer says how."""

    def __init__(self, memory: Memory, open_session: Open, secs: float, desk: work.Desk) -> None:
        super().__init__()
        self._memory = memory
        memory.begins()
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
        #: What it does beside the conversation, which ends with it.
        self._beside: "set[asyncio.Task[None]]" = set()
        self._renewing: "asyncio.Task[None] | None" = None
        self._relay: "asyncio.Task[None] | None" = None
        self._mic = sound.Microphone()
        #: When the page's last sound came.
        self._sound_at = 0.0
        #: One writer of sound at a time, so a replay never mixes with the live sound.
        self._mic_turn = asyncio.Lock()
        self._calls: "asyncio.Queue[Asked]"
        self._calls = asyncio.Queue()
        #: The last sentence that stopped work. What an earlier one still waits to do was asked for
        #: before that.
        self._sentence_of_stop = 0
        #: Calls not answered yet.
        self._open_calls = 0
        #: What was done before, while the calls being answered are the end of a wish that the model
        #: does a second time: the switches stand as it left them. Else empty.
        self.counts = Counts()
        #: Resolved with a code when the conversation can not go on.
        self.over: "asyncio.Future[str]" = asyncio.get_running_loop().create_future()

        # ── the turn ──
        self._now_in = Turn()
        #: Its words stand in the memory, so the next ones open another.
        self._kept = True
        #: Of that, what was said before they last began to speak, and since.
        self._before, self._utterance = "", ""
        #: What the page shows of the turn before the sentence under way, once it shows words of that.
        self._shown_after: "str | None" = None
        self._sentences_begun = 0
        #: The turn of a call that comes after they began to speak and before a word of it.
        self._wordless: "Turn | None" = None
        #: The number of the last sentence that had words.
        self._worded = 0
        #: Whether what they said since was looked at for a stop word, one look at a time.
        self._heeded = True
        self._heeding = asyncio.Lock()
        #: What the model said meanwhile to words that look like a stop.
        self._held: "list[OwnSpeech | OwnSpeechEnd]" = []
        #: A sentence that says that something is done, with its sound, while the answers of the
        #: steps do not say so; since when, and when the model had the last answers.
        self._claim: "list[OwnSpeech | OwnSpeechEnd]" = []
        self._claimed_at = self._told_at = self._acted_at = 0.0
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
        #: When all that was sent has been heard: a guess until the page tells, which alone knows
        #: how long a reading takes. And when told news should have begun.
        self._voice_until = self._begins_by = 0.0
        #: The states the model was told last, and the tasks the page was.
        self._noted = self._noted_place = ""
        #: What they have in front is being read.
        self._noting = False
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
            self._desk.hands.close()  # at once: the wait for the workers lets a step to its end
            try:
                if not self._speaking:  # said, and the voice ended before it was acted on
                    await self._heed()
            finally:
                await duplex._settle(tasks)

    async def aclose(self) -> None:
        """End the sessions. The tasks go on, and a step of the voice itself does not. Safe to call
        twice."""
        self._desk.hands.close()
        self._card_again()  # nobody answered it: the next socket asks
        self._keep_turn()
        mine = [t for t in (self._relay, self._renewing, *self._beside) if t is not None]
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
        told = words.INSTRUCTIONS_ACTING if self._desk.hands.on else words.INSTRUCTIONS
        setup = ConversationSetup(told, self._desk.tools, self._all_said().history())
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
        self._claim = []
        self._noted_place = ""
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
        self._in_background(_close(session), self._closing)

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
            or self._claim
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
            turn.calls += event.name not in hands.NAMES
            turn.tried = True
            turn.acted |= event.name in work.ACTS and event.name != "look"
            turn.looked |= event.name in hands.NAMES
            # The model goes round in circles, or calls more in one breath than any wish needs.
            waits = self._calls.qsize() >= MAX_IDLE
            turn.left_out += waits
            if waits or turn.calls > MAX_CALLS or turn.idle >= MAX_IDLE:  # no answer
                self.counts.calls += 1
                self._desk.audit(event.name, "denied")
                return
            self._open_calls += 1
            at = self._now()
            wish = self._desk.hands.wish(at if turn is self._now_in else 0.0)
            asked = Asked(event, turn, self._session, self._sentences_begun, turn.heard, at, wish)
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

    async def _on_its_voice(self, event: "OwnSpeech | OwnSpeechEnd") -> None:
        if isinstance(event, OwnSpeech) and event.text:
            self._claim = []  # what it says next takes its place
            if self._is_acting() and self._not_so(event.text):
                self._mark_an_end(event.text)
                self._claim, self._claimed_at = [event], self._now()
                return
        elif self._claim:
            if isinstance(event, OwnSpeech) or event.reason != duplex.SAID_INTERRUPTED:
                kept = sum(len(one.pcm16) for one in self._claim if isinstance(one, OwnSpeech))
                more = len(event.pcm16) if isinstance(event, OwnSpeech) else 0
                if kept + more <= duplex.MAX_PIECE_BYTES:  # no such sentence is longer
                    self._claim.append(event)
                return
            self._claim = []
        if isinstance(event, OwnSpeech):
            await self._on_own_speech(event)
        else:
            if event.reason == duplex.SAID_INTERRUPTED:
                await self._cut()
            elif self._plays:
                self._plays = False
                await self._said(duplex.SAID_DONE)

    def _is_acting(self) -> bool:
        """It answers words of the person and may do itself what they ask for."""
        turn = self._now_in
        mine = turn.persons and turn.news is None and turn.halt is None
        return mine and self._desk.hands.on and not turn.mute

    def _not_so(self, text: str) -> str:
        """What the model is told of its *text* when that says a thing is done and the answers of
        its steps do not, or ``""``. A step that runs or did not work says it, never a word: those
        only tell which sentence is about an end. It hears that once for a wish, and what it says
        after that is heard: a sentence can be about an earlier step or in answer to a question, and
        no word of two languages tells which step it means, so a second correction would silence
        true ones. But of a wish that was broken off, and of a press that waits for their own
        click, it is never heard that it is done."""
        turn, ends = self._now_in, words.says_done(text)
        if turn.broken_off and not words.tells_of_a_rest(text):
            return notes.NOT_SO if ends or not turn.corrected else ""
        if not ends:
            return ""
        if self._open_calls:
            return _NOT_YET
        if turn.corrected:
            return notes.FOR_THEIR_CLICK if turn.undone is notes.FOR_THEIR_CLICK else ""
        if turn.undone:
            return notes.STUCK if turn.failed >= STUCK_AT and not turn.handed else turn.undone
        to_save = words.asks_to_save(turn.heard)
        if to_save and turn.acted and not turn.saved and words.asks_to_save(text):
            return notes.NOT_SAVED
        of_a_task = turn.task_done and not to_save
        nothing = not (turn.acted or of_a_task) and self._acted_at < self._words_at
        return notes.NOTHING_CALLED if nothing and words.says_only_done(text) else ""

    def _did_nothing(self, turn: Turn) -> bool:
        """It called no tool since they spoke. The answer of a step for the words before can come
        after these ones, and what it says then can be about that."""
        return not (turn.tried or turn.corrected) and self._told_at < self._words_at

    async def _settle_claim(self) -> None:
        """Let what was kept back be heard once it is so, or tell the model once that it is not."""
        turn = self._now_in
        text = "".join(one.text for one in self._claim if isinstance(one, OwnSpeech))
        since = self._now() - max(self._claimed_at, self._told_at)
        if self._open_calls or self._speaking or since < BESIDE_SECS:
            return  # it can say it by itself, now that it knows
        check = self._not_so(text)
        if not check:
            self._held[:0], self._claim = self._claim, []
        elif turn.corrected:
            self._claim = []
        elif check is not turn.undone or since >= NUDGE_SECS:  # else it tries another way by now
            self._claim, self._due_at = [], self._now()
            turn.corrected = turn.tried = True
            turn.asked += 1
            turn.handed |= check is notes.STUCK
            quoted, asked = (json.dumps(one, ensure_ascii=False) for one in (text, turn.heard))
            app, done = self._desk.hands.app(), turn.done()
            await self._tell(check.format(quoted, asked=asked, app=app, done=done))

    async def _on_speaking(self, on: bool) -> None:
        self._end_card()  # before this can hold it open
        self._speaking = on
        if not on:
            # Kept until its words came: they can come before this or after.
            self._stopped_at, self._words_due = self._now(), not self._utterance
            self._sound_is_done()
            return
        self._held.clear()  # they speak on before it was heard
        self._claim = []
        over_voice = self._is_heard()
        self._card_unheard()
        await self._cut()
        if self._utterance:
            await self._heed()  # the sentence before this one is whole, and may be a stop
        self._mic.holds = True
        again, self._over_voice = self._wordless is not None, over_voice
        half = "" if self._now_in.did else self._now_in.heard
        self._wordless = Turn(persons=True, refuses={}, half=half)
        if self._now_in.mute:  # nothing of that turn comes any more, this one is another
            self._keep_turn()
        # A pause inside a sentence: the turn goes on until the model answers.
        self._before = "" if self._kept else self._now_in.heard
        self._utterance, self._heeded, self._shown_after = "", False, None
        self._sentences_begun += 1
        self._desk.hands.person_speaks(again=again)
        await self._note()
        self._in_background(self._note_place())

    async def _on_words(self, text: str) -> None:
        text = redact_via_context(text).strip()
        self._words_due = False
        if not text:
            self._sound_is_done()
            return
        self._utterance, self._wordless = f"{self._utterance} {text}".strip(), None
        self._worded = self._sentences_begun
        self._shown_after = self._before
        shown, begins = self._now_in.heard, self._kept
        if begins:
            shown = ""
            beside, turn = self._news_beside(), Turn(persons=True)
            if beside is not None:
                turn.news, turn.refuses, turn.founded = beside, notes.AT_ONCE, True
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

    async def _note_place(self) -> None:
        """The app in front and the apps there are, when that changed: names of apps and counts,
        never what a window says. Only while they speak: a text that comes as a sentence ends keeps
        the service from telling that end, and the model takes it for the last thing that was said,
        to which it says nothing. A step sees by itself what is in front."""
        if self._noting:
            return  # one is under way, and is for the newest sentence too
        self._noting = True
        try:
            session, front = self._session, await self._desk.hands.in_front()
            text = json.dumps(front, ensure_ascii=False)
            new = front and text != self._noted_place and await self._desk.admitted()
            while self._in_words() and self._mic.still_for() >= PAUSE_SECS:
                await asyncio.sleep(TICK_SECS)
        finally:
            self._noting = False
        if new and session is self._session and self._in_words():
            self._noted_place = text
            await self._tell(f"[note] In front of the person now: {text}")

    def _in_words(self) -> bool:
        """The person speaks, and no word of it came yet."""
        return self._speaking and self._worded != self._sentences_begun

    def _in_background(
        self, step: "Coroutine[Any, Any, None]", among: "set[asyncio.Task[None]] | None" = None
    ) -> None:
        among = self._beside if among is None else among
        doing = asyncio.ensure_future(step)
        among.add(doing)
        doing.add_done_callback(among.discard)

    async def _tell(self, text: str) -> None:
        session, text = self._session, redact_via_context(text)  # it can quote the model's words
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
        """A sentence is about to be heard. What it says of a finish is counted here; where the voice
        acts by itself, :meth:`_not_so` held it to the answers of its steps before."""
        turn = self._now_in
        self._plays, self._due_at, turn.answered, turn.owes = False, None, True, False
        self._mark_an_end(piece.text)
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
        hands_on = self._desk.hands.on and turn.persons and turn.news is None
        if hands_on and self._did_nothing(turn) and words.claims_an_act(text):
            # It says that it will do something and has called nothing. It hears that once.
            turn.tried = turn.corrected = True
            self._in_background(self._once_said(turn, notes.NOTHING_DONE, text))
        if hands_on and turn.failed >= STUCK_AT and not turn.handed:
            turn.handed = True  # it ends with the wish not done, and nobody is asked
            self._in_background(self._once_said(turn, notes.STUCK, text))
        if hands_on and not turn.tried and words.finds_nothing(text):
            turn.tried = True
            self._in_background(self._once_said(turn, notes.NO_LOOK, text))
        if hands_on and turn.looked and not turn.urged and words.gives_up(text):
            if self._desk.hands.not_open():
                turn.urged, turn.answered, self._due_at = True, False, self._now()
                await self._tell(notes.NOT_LOOKED)
                return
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

    def _mark_an_end(self, text: str) -> None:
        turn = self._now_in
        turn.told_of = list(turn.steps) if words.tells_an_end(text) else []
        turn.ended_at = self._now() if words.says_finished(text) else -1.0

    async def _once_said(self, turn: Turn, check: str, text: str) -> None:
        """Give the model *check* about its *text*, once it has said that, if it is still so: it
        does then what it said it did, or gives the wish to an agent."""
        stuck, asked, calls, until = check is notes.STUCK, turn.calls, self.counts.calls, 0.0
        wish = turn.wish or self._desk.hands.wish(0.0)
        while turn is self._now_in:
            # Any call, also one of before that is not answered yet, goes on with the wish by
            # itself: with this note beside it all of it is done twice.
            under_way = self._open_calls > 0 or self.counts.calls != calls
            if turn.calls != asked or (under_way and not stuck):
                return
            if self._plays or self._open_calls or not until:
                until = self._now() + BESIDE_SECS
            if self._now() >= until:
                break
            await asyncio.sleep(TICK_SECS)
        still = turn.failed >= STUCK_AT if stuck else not turn.steps
        still = still and self._desk.hands.stands(wish)
        if turn is self._now_in and still and not self._speaking:
            await self._tell(check.format(json.dumps(text, ensure_ascii=False)))

    def _in_chinese(self) -> bool:
        last = next((text for who, text in reversed(self._memory.said) if who == "user"), "")
        return words.is_chinese(last)

    async def _say(self, text: str, *, confirm: bool = False) -> None:
        """A sentence of the gateway itself, for the page's reader. The model says nothing beside
        it, until the person speaks or there is other news. *confirm*: the page tells when all of
        it was heard."""
        self._keep_turn()
        self._now_in, self._due_at = Turn(founded=True, answered=True, mute=True), None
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
            turn.mute, turn.refuses, self._due_at = True, notes.ONLY_QUIET, None
            return
        self._sentence_of_stop = self._sentences_begun
        if level in (words.ALL, words.HOLD):
            turn.halt = await self._desk.stop_all()  # a pause: "go on" brings it all back
            turn.founded = True
            left = turn.halt.get("still_running", [])
            self._ask(notes.LEFT.format(", ".join(left)) if left else "", turn.halt)
            return
        turn.halt = await self._desk.halt_word(work.STOPPED if level == words.THIS else work.PAUSED)
        if "stopped" in turn.halt:  # its own step, and no task
            turn.founded = True
            return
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
            turn.mute, turn.refuses = True, notes.WHICH
            self._due_at = None
            self._ask(
                f"The words cancelled this task: {json.dumps(one, ensure_ascii=False)}. The others "
                "go on. Say which one it was. If they meant another one, resume this and cancel "
                "that.",
                turn.halt,
            )
        elif turn.halt:
            self._ask(notes.LEFT.format(", ".join(left)) if left else "", turn.halt)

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

    async def _whole_words(self, turn: Turn) -> str:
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
        together. After one that failed, or that is left to the person, the rest is not done."""
        ahead: "Asked | None" = None
        while True:
            batch, ahead = [ahead or await self._calls.get()], None
            turn, session = batch[0].turn, batch[0].session
            answers: "list[tuple[str, dict[str, Any], Any]]" = []
            failed, asked, undone = "", False, None
            whole: "list[str]" = []
            part: "str | None" = None
            acted = False
            while batch:
                asks = batch.pop(0)
                call = asks.call
                if failed:
                    answer: "dict[str, Any] | None" = {"not_done": f"the step before {failed}"}
                    self._desk.audit(call.name, "denied")
                else:
                    answer = await self._answer(asks)
                    got = answer or {}
                    failed = f"failed: {got['error']}" if got.get("error") else ""
                    if not failed and notes.IN_PART & got.keys():
                        failed = "was done in part"
                    elif not failed and hands.OTHER_WINDOW in got:
                        failed = "led to another window. Call again what is meant for that one"
                    elif not failed and hands.NOT_OPEN in got:
                        failed = "opened nothing yet that could be told. Look, then go on"
                if answer is not None:
                    if call.name in work.ACTS and call.name != "look":
                        if "not_done" in answer:  # why it was not begun is the step before it
                            undone = undone or notes.FAILED
                        else:
                            undone = notes.why_undone(answer)
                        acted = True
                        if "not_all_typed" in answer:
                            part = answer.get("there") or "a part of it"
                        elif call.name in hands.TYPES_TEXT and not undone:
                            part = ""
                        if not undone:
                            said = [one for one in call.arguments.values() if isinstance(one, str)]
                            whole.append(" ".join([call.name, *said])[:MAX_STEP_CHARS])
                    # Also what was not done because of a step names what that one found.
                    names = call.name in hands.NAMES or "not_done" in answer
                    wish = (asks.turn.wish or asks.wish) if names else None
                    answers.append((call.call_id, answer, wish))
                    asked |= bool(failed) or call.name not in work.ACTS or call.name in hands.NAMES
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
            turn = turn.means or turn
            turn.whole = [*turn.whole, *whole][-MAX_DONE:]
            turn.task_done |= any(work.tells_of_an_end(got) for _one, got, _wish in answers)
            turn.part = turn.part if part is None else part
            untold = [key for key, at in turn.held_until.items() if at == _UNTOLD]
            turn.held_until.update(dict.fromkeys(untold, self._now() + READS_SECS))
            if turn is self._now_in and not (self._speaking or self._answers_card()):
                self._keep_turn()
            # It can say "it has started" beside the call: then only what it asked for is owed.
            waits = turn is self._now_in and not turn.mute
            if waits and (asked or not turn.answered):
                self._due_at = self._now()
            if turn is not self._now_in and not turn.persons:
                # What follows from this result can come after the person's words by now.
                self._now_in.refuses = self._now_in.refuses or notes.AT_ONCE
            of_screen = any(wish is not None for _one, _got, wish in answers)
            if of_screen and not await self._desk.admitted():
                continue  # taken back since: what a step read goes nowhere
            if session is None or session is not self._session or not answers:
                continue  # the next session is told the tasks with the person's next words
            if turn.news is not None:
                turn.owes = True
            # One waits for the others of its batch, and they can have stopped or paused it since.
            told = [(one, self._desk.hands.told(got, wish)) for one, got, wish in answers]
            turn.undone = turn.undone if undone is None else undone
            turn.broken_off |= any(  # before the model can speak of it
                wish is not None and not self._desk.hands.stands(wish)
                for _one, got, wish in answers
                if {"error", "not_all_typed"} & got.keys()
            )
            try:
                await bounded(lambda: session.tool_results(told), duplex.CALL_SECS)
            except Exception as exc:
                logger.debug("live voice answers were not taken (%s)", type(exc).__name__)
                self._drop(session)
            self._told_at = self._now()
            self._acted_at = self._told_at if acted else self._acted_at
            turn.held_until.update(dict.fromkeys(untold, self._told_at + READS_SECS))

    async def _whose(self, asks: Asked) -> Asked:
        """*asks* with the turn it belongs to. One that came while a new sound had no words yet
        waits for them. When none come, as after a cough, that was no sentence, and the call is for
        the words before it, unless those were answered already."""
        turn = asks.turn
        if turn.refuses == {} and turn.means is None:
            await self._whole_words(turn)
            over = self._kept and self._now_in.answered
            if self._wordless is turn and not over:
                self._wordless, turn.means = None, self._now_in
                self._desk.hands.no_words_came()
                turn.wish = self._desk.hands.wish(asks.at)
        if (means := turn.means) is None:
            return asks
        means.tried = True
        heard = means.heard
        return replace(asks, turn=means, wish=turn.wish, sentence=self._worded, heard=heard)

    async def _answer(self, asks: Asked) -> "dict[str, Any] | None":
        """What a call gets, by the rights of the turn it came in. ``None`` is no answer: a
        model that repeats itself without end stops at that, and hears the next sentence as
        ever. Each leaves one line in the security log, here or in :meth:`Desk.call`."""
        if asks.call.name in work.ACTS:
            asks = await self._whose(asks)
        call, turn = asks.call, asks.turn
        self.counts.calls += 1
        if call.name == "ignore":
            self._desk.audit(call.name, "ok")
            # After it answered or did something it means "nothing more", and takes back nothing.
            my = self._desk.hands
            acted = turn.failed or my.done(asks.wish) or my.unsure(asks.wish)
            if turn.calls == 1 and not (turn.answered or acted):
                turn.mute = True
                self._due_at = None if turn is self._now_in else self._due_at
                if turn.news is not None and turn.news.tries >= MAX_TELLS:
                    self._told(turn.news)
            return None  # an answer gives it another turn, in which it calls this again
        since = ""
        key = hands.step_key(call.name, call.arguments)
        types = call.name in hands.TYPES_TEXT
        text = str(call.arguments.get("text") or "") if types else ""
        repeats = call.name in hands.NAMES - hands.SAME_AGAIN and not text
        # That waits a moment, so it comes before what they said meanwhile is asked for.
        once_more = repeats and await self._begins_again(asks, key)
        may = turn.persons and (turn.refuses is None or turn is self._now_in)
        if call.name in work.ACTS and may:
            since = await self._whole_words(turn)
        refusal = turn.refuses if turn.persons else notes.NOT_ASKED
        if turn is self._now_in and self._answers_card():
            refusal = notes.FOR_A_CARD
        # The model hears the words that stopped the work too, and may ask for the same.
        same = turn.halt is not None and asks.sentence == self._sentence_of_stop
        stops = call.name in ("cancel_task", "pause_task")
        if asks.sentence < self._sentence_of_stop or (same and not stops and refusal is None):
            refusal = notes.TOO_LATE
        elif asks.sentence == self._replayed and asks.session is not self._heir:
            refusal = notes.HEARD_AGAIN
        elif (
            refusal is None
            and not same
            and not words.adds_nothing(f"{turn.heard[len(asks.heard):]} {since}")
        ):
            refusal = {"error": notes.SAID_MORE, "they_said": f"{turn.heard} {since}".strip()}
        elif refusal is None and call.name in hands.NAMES and words.is_yes_or_no(turn.heard):
            if self._desk.a_card_waits():
                refusal = notes.CAN_BE_FOR_A_CARD
        if call.name in work.ACTS and refusal is not None:
            self._desk.audit(call.name, "denied")
            turn.idle += call.name in hands.NAMES
            if not refusal:  # it answers the half they had said: let it have the whole
                if self._wordless is not None and self._now_in.answered:
                    # No word came, and what they said before is answered.
                    return dict(notes.AT_ONCE)
                heard, half = self._now_in.heard, turn.half
                if not heard.startswith(half):  # it said something meanwhile, which ended that turn
                    heard = f"{half} {heard}"
                return {"error": notes.SPOKE_ON, "they_said": heard}
            session, renewing = (
                asks.session,
                self._renewing is not None and not self._renewing.done(),
            )
            if turn is self._now_in and self._met_news() and self._mic.holds and not renewing:
                if session is not None and session is self._session and not self._mic.cut:
                    self._start_over(session)
            return dict(refusal)
        if call.name in hands.NAMES:
            replayed = key in turn.again and hash(self._desk.hands.where()) == turn.again_at
            # A text is held back whenever it comes again: in the next app it can be in no place.
            typed = bool(text) and turn.done_at.pop(key, None) is not None
            in_one_breath = asks.at < turn.held_until.get(key, 0.0)
            anew = bool(text) and asks.at < turn.held_until.get(_ANEW, 0.0)
            if in_one_breath or once_more or typed or anew or (repeats and replayed):
                for gone in (turn.told_of, turn.again):
                    if key in gone:
                        gone.remove(key)
                turn.held_until[key] = _UNTOLD
                self._desk.audit(call.name, "ok")
                turn.idle += 1
                left = turn.partly.get(key, {})
                if "not_all_typed" in left:
                    return {"not_all_typed": notes.PART_THERE}
                there = notes.THERE if typed or in_one_breath else notes.OTHER_THERE
                note = there if text else "done already. Not done again."
                return hands.as_told({"ok": True, "note": note, **left})
        elif call.name in work.ACTS and key in turn.did:
            self._desk.audit(call.name, "ok")
            return {"ok": True, "note": "already done in this turn. Say nothing more."}
        if stops and same and turn.halt:
            # A second press of the same Stop would be a hard one, and nobody asked for that.
            self._desk.audit(call.name, "ok")
            return turn.halt
        if turn is self._now_in and self._is_over():
            self._keep_turn()
        answer = await self._desk.call(call.name, call.arguments, turn.heard, asks.wish)
        # The panel shows it until they ask for something else, which they can have done by now.
        shows = call.name in hands.NAMES and (turn is self._now_in or not self._now_in.persons)
        if shows and (theirs := hands.left_to_them(answer)):
            await self._send({"type": "left", "what": theirs, "app": self._desk.hands.app()})
        undone = call.name in hands.NAMES and {"error", "not_all_typed"} & answer.keys()
        if undone and shows and (app := self._desk.hands.paused(asks.wish)):
            # The run is over in a moment, and its state with it: this stays until they speak.
            await self._send({"type": "left", "what": app, "paused": True})
        if undone and turn.ended_at >= 0 and not self._claim:
            answer = {**answer, "you_were_wrong": notes.SAID_DONE}
        if call.name in hands.NAMES and (done := self._desk.hands.done(asks.wish))[1:]:
            # In a long wish it loses which part comes next: what they asked for, and how far it is.
            answer = {**answer, "they_asked": turn.heard, "outside_done_so_far": done[-MAX_DONE:]}
        if call.name in hands.NAMES:
            failed = "error" in answer and not {"needs_click", "for_no_task"} & answer.keys()
            turn.failed = turn.failed + 1 if failed else 0
            turn.idle = 0 if "did" in answer else turn.idle + 1
        turn.handed |= call.name == "create_task" and "error" not in answer
        if "error" not in answer:
            # The end of a wish that comes a second time finds its switches as it left them.
            # In another view, as of the next room, the same switch is another one.
            here = hash(self._desk.hands.where())
            found = str(answer.get("did")).startswith("found ")
            if found and key in turn.steps and turn.views.get(key) == here:
                turn.again, turn.again_at = [
                    one for one in turn.steps if one != key and turn.views.get(one) == here
                ], here
            turn.did.add(key)
            if call.name in hands.NAMES:
                turn.saved |= "saved" in answer or hands.saves(call.arguments)
                turn.steps.append(key)
                if asks.at <= turn.ended_at:
                    turn.told_of.append(key)
                turn.views[key] = here
                turn.done_at[key] = self._now()
                turn.founded = True
                parts = ("not_all_typed", "not_pressed", "needs_click")
                turn.partly[key] = {part: answer[part] for part in parts if part in answer}
                # An end that comes twice opens the app once more, and has the text in other words.
                app = self._desk.hands.app()
                over = call.name == "open_app" and app == turn.wrote_in
                turn.held_until.pop(_ANEW, None)
                turn.held_until |= {_ANEW: _UNTOLD} if over else {}
                turn.wrote_in = app if text or over else ""
            ends = call.name in ("cancel_task", "pause_task", "resume_task")
            turn.founded |= ends or answer.get("state") == work.FINISHED
            did = {"create_task": "started", "send_message": "passed on to"}.get(call.name)
            if did:
                # For the next session: what "it" is, and that it is not to be sent once more.
                self._memory.keep("assistant", f"({did} {answer.get('task_id')})")
        if turn.left_out:
            why = f"{turn.left_out} calls after this: too many at once. Call again what is left"
            answer, turn.left_out = {**answer, "not_taken": why}, 0
        return hands.as_told(answer)

    async def _begins_again(self, asks: Asked, key: int) -> bool:
        """Whether the model does a step once more after it was through with the wish: it speaks
        of the end, and calls the first or the last step again beside that, a moment before or
        after. One it asked for before that step was done is a part of the wish."""
        turn = asks.turn
        after = asks.at > turn.done_at.get(key, asks.at)
        if after:
            until = asks.at + BESIDE_SECS
            while key not in turn.told_of and self._now() < until:
                await asyncio.sleep(TICK_SECS)
        return after and key in turn.told_of

    # ── time ──

    async def _fill_gaps(self) -> None:
        """Quiet in place of the page's sound when none came for :data:`SOUND_GAP_SECS`. Not in
        :meth:`_clock`: a session that is slow to take it holds no stop back."""
        while True:
            await asyncio.sleep(TICK_SECS)
            if self._now() - self._sound_at > SOUND_GAP_SECS:
                await self.hear(sound.QUIET)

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
            worded = self._worded == self._sentences_begun
            if self._speaking and self._mic.still_for() >= (
                STILL_SECS if worded else NO_WORDS_SECS
            ):
                await self._on_speaking(False)  # its end was not told
            if not self._heeded and self._is_over():
                await self._heed()  # also when the session is lost: it needs no model
            if self._claim:
                await self._settle_claim()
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
                and not (self._open_calls or self._speaking or self._claim)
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
        turn = self._now_in
        said = json.dumps(turn.heard, ensure_ascii=False)
        turn.asked += 1
        if self._is_acting() and not turn.answered and turn.asked < MAX_TELLS:
            self._due_at = self._now()  # it can stay silent to that too
        if turn.broken_off:
            return f"{notes.LEFT_OFF.format(done=turn.done())} They said: {said}"
        if turn.steps:
            return (
                "[check] The person hears nothing. If a step of what they asked for is left, do it "
                f"now. If none is, say so in one short sentence. They said: {said}"
            )
        if self._is_acting() and not turn.calls:
            return f"{notes.DO_IT} They said: {said}"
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
        self._now_in = Turn(news=news, founded=True, owes=True)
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
