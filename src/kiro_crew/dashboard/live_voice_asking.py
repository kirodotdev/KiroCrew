"""A live conversation reads the card of a task out and hears the answer to it.

:class:`CardTalk` is the part of :class:`~kiro_crew.dashboard.live_voice.Conversation` for that: the
question in the gateway's own words, from when on an answer counts, how loud it has to be, and what
becomes of it. Which card may be answered, and what a plain yes is, stands in ``live_voice_cards``.
"""

from __future__ import annotations

from statistics import median
from typing import TYPE_CHECKING

from kiro_crew.dashboard import duplex_voice as duplex
from kiro_crew.dashboard import live_voice_cards as cards
from kiro_crew.dashboard import live_voice_notes as notes
from kiro_crew.dashboard import live_voice_sound as sound
from kiro_crew.dashboard import live_voice_tasks as work
from kiro_crew.dashboard.live_voice_turn import MAX_TELLS, Memory, Turn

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


class CardTalk:
    """Its card, and what they said to it since."""

    # Of the conversation: read here, and set where a question or an answer moves them.
    _desk: work.Desk
    _memory: Memory
    _now_in: Turn
    _speaking: bool
    _sentences_begun: int
    _heeded: bool
    _due_at: "float | None"
    _voice_until: float

    if TYPE_CHECKING:

        def _now(self) -> float: ...
        def _id(self) -> str: ...
        def _in_chinese(self) -> bool: ...
        def _is_over(self, secs: float = ...) -> bool: ...
        def _unheard(self) -> bool: ...
        def _keep_turn(self) -> None: ...
        def _told(self, news: work.News) -> None: ...
        async def _tell(self, text: str) -> None: ...
        async def _say(self, text: str, *, confirm: bool = False) -> None: ...

    def __init__(self) -> None:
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

    def _weigh(self, pcm: bytes) -> None:
        """How loud it was while the question was read, and since. The page's own sound alone, in the
        order it was taken: on the same line the page says that the question was heard."""
        if self._card is None:
            return
        loud = sound.loudness(pcm)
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

    def _answers_card(self) -> bool:
        """What they said since the card was played is an answer to it, as far as it goes."""
        said = self._to_card
        return self._card is not None and bool(cards.verdict(said) or cards.is_unclear(said))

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
        turn.mute, turn.refuses, self._heeded = True, notes.FOR_A_CARD, True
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

    async def _receipt(self, turn: Turn, text: str) -> None:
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


__all__ = ["ANSWER_SECS", "CardTalk", "HEARD_SECS", "YES_SECS"]
