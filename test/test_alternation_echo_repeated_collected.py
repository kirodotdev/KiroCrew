"""A collected turn that opens with the alternation placeholder twice drops both.

The model repeats the backend's alternation placeholder at the start of a reply
(``messaging/alternation_echo.py``), and it can write it more than once before its
own words. The readers that collect a turn's text themselves, ``drop_echo`` (a
sub-agent's run, a task step, a channel post, ``kirocrew chat``, a hook turn, an eval
turn, a timed-out call's continuation), ``stream_and_collect`` (a scheduled job, a
heartbeat, a thread wake) and the channel turn driver's first prompt (``TurnDriver``),
hold the opening text while it can still be the placeholder. After a cut, every whole
placeholder the rest still opens with is cut too, and what is left is held again
while it can still open like one, so only the words after them go out.

The enumerations split short texts at every point into two and three chunks and pin
what each reader yields for each split.
"""

from __future__ import annotations

import asyncio
import itertools

import pytest
from test_alternation_echo import _END, PLACEHOLDER, _ScriptedProvider, _text, _tool
from test_alternation_echo_turn_loops import _STALLED, _TOOL, _Scripted

from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.messaging import TransportCapabilities, TurnDriver
from kiro_crew.messaging.alternation_echo import OPENER, drop_echo
from kiro_crew.messaging.renderer import TEXT_CHUNK, SilentRenderer

pytestmark = pytest.mark.xdist_group("alternation_echo")

WORDS = "Here it is."
#: The short form a model repeats: the opener, a few words, then ``)``.
SHORT = OPENER + " here.)"


async def _events(events):
    for event in events:
        yield event


def _dropped(events) -> list[tuple[str, str]]:
    """``drop_echo``'s output as (kind, text) pairs."""

    async def run():
        return [(e.kind, e.text or "") async for e in drop_echo(_events(events))]

    return asyncio.run(run())


def _collected(events) -> tuple[str, list[str]]:
    """``stream_and_collect``'s result and its ``on_chunk`` calls."""
    from kiro_crew.llm_helpers import stream_and_collect

    chunks: list[str] = []
    text = asyncio.run(
        stream_and_collect(
            _ScriptedProvider(events),  # type: ignore[arg-type]
            "q",
            retry_transient=False,
            on_chunk=chunks.append,
        )
    )
    return text, chunks


class _Recording(SilentRenderer):
    """Keeps the text chunks the channel turn driver hands its renderer."""

    def __init__(self) -> None:
        super().__init__(TransportCapabilities())
        self.chunks: list[str] = []

    async def dispatch(self, event) -> None:
        if event.kind == TEXT_CHUNK:
            self.chunks.append(event.text)
        await super().dispatch(event)


def _driven(provider) -> tuple[str, list[str]]:
    """The channel turn driver's reply and the text chunks its renderer got."""
    renderer = _Recording()
    reply = asyncio.run(TurnDriver(provider, renderer).run("hi"))
    return reply, renderer.chunks


def _said(pairs: list[tuple[str, str]]) -> str:
    return "".join(text for kind, text in pairs if kind == EVENT_TEXT_CHUNK)


#: name -> (events, the words the turn keeps)
REPEATED = {
    # 1. Two or more whole placeholders in one held text, then words.
    "two-in-one-chunk": ([_text(PLACEHOLDER + PLACEHOLDER + WORDS), _END], WORDS),
    "two-with-blank-lines": (
        [_text(PLACEHOLDER + "\n\n" + PLACEHOLDER + "\n\n" + WORDS), _END],
        WORDS,
    ),
    "three-short-forms": ([_text((SHORT + "\n") * 3 + WORDS), _END], WORDS),
    # 2. The next placeholder arrives in later chunks, whole or split.
    "next-whole-in-the-next-chunk": (
        [
            _text(PLACEHOLDER[:30]),
            _text(PLACEHOLDER[30:]),
            _text("\n\n" + PLACEHOLDER),
            _text("\n\n" + WORDS),
            _END,
        ],
        WORDS,
    ),
    "next-split-across-chunks": (
        [
            _text(PLACEHOLDER),
            _text("\n\n" + PLACEHOLDER[:20]),
            _text(PLACEHOLDER[20:90]),
            _text(PLACEHOLDER[90:] + " " + WORDS),
            _END,
        ],
        WORDS,
    ),
    "next-starts-in-the-same-chunk": (
        [_text(PLACEHOLDER + "\n\n" + PLACEHOLDER[:40]), _text(PLACEHOLDER[40:] + "\n" + WORDS)],
        WORDS,
    ),
    # 3. Only placeholders, ended by a tool call, the completion or the stream's end.
    "only-placeholders-then-completion": ([_text(PLACEHOLDER), _text(PLACEHOLDER), _END], ""),
    "only-placeholders-then-stream-end": ([_text(PLACEHOLDER + "\n"), _text(SHORT)], ""),
    "only-placeholders-then-tool": (
        [_text(PLACEHOLDER), _text("\n\n" + SHORT), *_tool(), _text(WORDS), _END],
        WORDS,
    ),
    # 5. An opener that is not the placeholder, after a first placeholder.
    "then-opens-like-it": (
        [_text(PLACEHOLDER), _text("\n\n(No assistant"), _text(" was needed.) Done."), _END],
        "(No assistant was needed.) Done.",
    ),
    "then-unclosed-past-the-cap": (
        [_text(PLACEHOLDER + "\n"), _text(OPENER + " " + "x" * 400), _text(" end"), _END],
        OPENER + " " + "x" * 400 + " end",
    ),
}


class TestRepeatedPlaceholder:
    @pytest.mark.parametrize(("events", "kept"), REPEATED.values(), ids=REPEATED.keys())
    def test_drop_echo_keeps_only_the_words_after_every_placeholder(self, events, kept):
        out = _dropped(events)
        assert _said(out) == kept
        # Every other event passes once, in order.
        assert [k for k, _ in out if k != EVENT_TEXT_CHUNK] == [
            e.kind for e in events if e.kind != EVENT_TEXT_CHUNK
        ]

    @pytest.mark.parametrize(("events", "kept"), REPEATED.values(), ids=REPEATED.keys())
    def test_stream_and_collect_keeps_only_the_words_after_every_placeholder(self, events, kept):
        text, chunks = _collected(events)
        assert text == kept
        assert "".join(chunks) == kept

    @pytest.mark.parametrize(("events", "kept"), REPEATED.values(), ids=REPEATED.keys())
    def test_the_driver_s_first_prompt_keeps_only_the_words_after_every_placeholder(
        self, events, kept
    ):
        reply, chunks = _driven(_ScriptedProvider(events))
        assert reply == kept
        assert "".join(chunks) == kept

    def test_a_driver_continuation_drops_every_placeholder_it_opens_with(self):
        # A timed-out call's continuation is streamed through ``drop_echo``.
        provider = _Scripted(
            [_text("Checking. "), _TOOL, _STALLED],
            [_text(PLACEHOLDER + SHORT), _text(WORDS), _END],
        )
        reply, chunks = _driven(provider)
        assert len(provider.prompts) == 2
        assert reply == "".join(chunks) == "Checking. " + WORDS

    def test_words_after_the_placeholders_go_out_once_in_order(self):
        # 4. The words go out on the chunk that ended the hold, then as they came.
        events = [_text(PLACEHOLDER + SHORT + "Here"), _text(" it"), _text(" is."), _END]
        # The driver's redactor sets its own chunks: the ones it sets after one placeholder.
        once = [_text(SHORT + "Here"), _text(" it"), _text(" is."), _END]
        assert _driven(_ScriptedProvider(events)) == _driven(_ScriptedProvider(once))
        assert _driven(_ScriptedProvider(once))[0] == WORDS
        assert _dropped(events) == [
            (EVENT_TEXT_CHUNK, "Here"),
            (EVENT_TEXT_CHUNK, " it"),
            (EVENT_TEXT_CHUNK, " is."),
            ("complete", ""),
        ]
        assert _collected(events) == (WORDS, ["Here", " it", " is."])


def _splits(text: str):
    """Every split of *text* into two and into three non-empty chunks."""
    for i in range(1, len(text)):
        yield [text[:i], text[i:]]
    for i, j in itertools.combinations(range(1, len(text)), 2):
        yield [text[:i], text[i:j], text[j:]]


def _from(chunks: list[str], start: int) -> list[str]:
    """*chunks* from character *start* of their joined text on: the chunk holding it is
    cut there, and the ones after it come as they are."""
    out, pos = [], 0
    for chunk in chunks:
        end = pos + len(chunk)
        if end > start:
            out.append(chunk[max(start - pos, 0) :])
        pos = end
    return out


#: name -> (text, where the turn's own words start in it, or None when it has none)
SPLIT_TEXTS = {
    "no-placeholder": (WORDS, 0),
    "one-placeholder-then-words": (SHORT + "\n\n" + WORDS, len(SHORT) + 2),
    "one-placeholder-alone": (SHORT + "\n", None),
    "unclosed-opener-then-words": (OPENER + " for now, then words", 0),
    "two-placeholders-then-words": (SHORT + "\n" + SHORT + " " + WORDS, 2 * len(SHORT) + 2),
}


class TestEverySplit:
    @pytest.mark.parametrize(("text", "start"), SPLIT_TEXTS.values(), ids=SPLIT_TEXTS.keys())
    def test_drop_echo_yields_the_words_for_every_split(self, text, start):
        for chunks in _splits(text):
            got = [t for k, t in _dropped([_text(c) for c in chunks]) if k == EVENT_TEXT_CHUNK]
            # The words go out from the chunk that ends the hold, then as they came;
            # an opener the stream ends unclosed goes out as it came.
            want = [] if start is None else _from(chunks, start)
            assert got == want, chunks

    @pytest.mark.parametrize(("text", "start"), SPLIT_TEXTS.values(), ids=SPLIT_TEXTS.keys())
    def test_stream_and_collect_yields_the_words_for_every_split(self, text, start):
        for chunks in _splits(text):
            got = _collected([_text(c) for c in chunks] + [_END])
            if start is None:
                want: tuple[str, list[str]] = ("", [])
            elif start:
                want = (text[start:], _from(chunks, start))
            elif text.startswith(OPENER):
                # An opener the turn ends unclosed is held to the end, then collected
                # in one piece.
                want = (text, [text])
            else:
                want = (text, chunks)
            assert got == want, chunks


class _Recorder:
    """Stands in for the placeholder pattern and keeps the length of every text it is handed."""

    def __init__(self, pattern) -> None:
        self._pattern = pattern
        self.sizes: list[int] = []

    def match(self, text: str, pos: int = 0):
        self.sizes.append(len(text))
        return self._pattern.match(text, pos)


def _many(n: int) -> list:
    """*n* whole placeholders, each in its own chunk, then the words."""
    events = [_text(("\n\n" if i else "") + PLACEHOLDER) for i in range(n)]
    return [*events, _text("\n\n" + WORDS), _END]


_READERS = {
    "drop_echo": lambda events: _said(_dropped(events)),
    "stream_and_collect": lambda events: _collected(events)[0],
    "driver": lambda events: _driven(_ScriptedProvider(events))[0],
}


class TestBoundedHold:
    @pytest.mark.parametrize("reader", list(_READERS))
    def test_the_hold_stays_the_size_of_one_placeholder(self, reader, monkeypatch):
        from kiro_crew.messaging import alternation_echo

        handed = {}
        for n in (20, 40):
            recorder = _Recorder(alternation_echo._ECHO_RE)
            monkeypatch.setattr(alternation_echo, "_ECHO_RE", recorder)
            assert _READERS[reader](_many(n)) == WORDS
            handed[n] = recorder.sizes
        # No text the pattern reads holds more than two placeholders and a chunk ...
        assert max(handed[40]) <= 3 * len(PLACEHOLDER)
        # ... so twice the placeholders is about twice the reading, never four times.
        assert sum(handed[40]) < 3 * sum(handed[20])
