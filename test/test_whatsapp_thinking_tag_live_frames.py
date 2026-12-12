"""Every live WhatsApp frame is a prefix of the final reply, so no frame shows reasoning.

A live frame is a real send with a push notification, and an edit cannot recall it.
The final pass reads a ``<thinking>`` tag quoted in code as code, but while the
reply is still arriving the text after a quoted tag can still turn it into
reasoning. Each fixture is streamed in two chunks split at every position, through
the real turn renderer, with and without a fold between the chunks.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from test_whatsapp_thinking_tag_in_code import CASES, IDS, REASONING
from test_whatsapp_turn_renderer import _pair, settle

from kiro_crew.messaging.outbound_files import hide_local_refs
from kiro_crew.whatsapp import turn_renderer
from kiro_crew.whatsapp.renderer import to_whatsapp_text
from kiro_crew.whatsapp.transport import WHATSAPP_CAPABILITIES
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

#: A reply long enough to open the live bubble before its quoted tag is decided.
LEAD = "Here is how the reply goes, step by step.\n\n"
FIXTURES = [LEAD + reply for reply, _ in CASES] + [LEAD + reply for reply in REASONING]
FIXTURE_IDS = [f"shown-{name}" for name in IDS] + [f"reasoning-{i}" for i in range(len(REASONING))]


def _bare(text: str) -> str:
    """*text* as words, without the dots a fold puts in place of a full stop."""
    return " ".join(re.sub(r"\.+", "", text).split())


#: The start of a tag still arriving. A frame shows it, as main's did, and it
#: carries no reasoning: the tag is hidden once it is whole.
_PARTIAL_TAG_RE = re.compile(
    r"</?(?:a(?:n(?:t(?:m(?:l(?::(?:t(?:h(?:i(?:n(?:k(?:i(?:ng?)?)?)?)?)?)?)?)?)?)?)?)?|t(?:h(?:i(?:n(?:k(?:i(?:ng?)?)?)?)?)?)?)?\Z"
)


def _frame_text(frame: str) -> str:
    """A frame without what only a frame adds: the close of a fence still open and a
    fence line still being typed, a tag still arriving, and a fold's dots."""
    lines = frame.removesuffix("...").rstrip().split("\n")
    while lines and lines[-1] and set(lines[-1]) <= set("`~"):
        lines.pop()
    return _PARTIAL_TAG_RE.sub("", "\n".join(lines)).rstrip()


async def _stream(reply: str, cut: int, *, fold: bool) -> tuple[list[str], list[str]]:
    """Every text a frame put on screen, and the messages as they finally stand."""
    transport, client = _pair()
    renderer = WhatsAppRenderer(transport, client, "c@s.whatsapp.net", WHATSAPP_CAPABILITIES)
    await renderer.on_turn_start()
    await renderer.on_text_chunk(reply[:cut])
    await settle(renderer)
    if fold:
        renderer.note_message_below()
    renderer._last_edit_at = 0.0  # skip the throttle for the second flush
    await renderer.on_text_chunk(reply[cut:])
    await settle(renderer)
    await renderer.on_done("end_turn")
    frames = [text for _jid, text in transport.sent] + [text for _id, text in client.edits]
    final = {message_id: text for message_id, text in client.edits}
    messages = [final.get(f"ID{i + 1}", text) for i, (_jid, text) in enumerate(transport.sent)]
    return frames, messages


async def _all_cuts(reply: str, *, fold: bool) -> list[str]:
    whole = to_whatsapp_text(reply)
    problems = []
    for cut in range(1, len(reply)):
        frames, messages = await _stream(reply, cut, fold=fold)
        if " ".join(map(_bare, messages)) != _bare(whole):
            problems.append(f"cut {cut}: the chat ends with {messages!r}, not {whole!r}")
        if not fold:
            problems += [
                f"cut {cut}: frame {frame!r} is not a start of {whole!r}"
                for frame in frames
                if not whole.startswith(_frame_text(frame))
            ]
        else:
            problems += [
                f"cut {cut}: sealed {sealed!r} is not a start of {whole!r}"
                for sealed in messages[:-1]
                if not _bare(whole).startswith(_bare(sealed))
            ]
    return problems


@pytest.mark.parametrize("fold", [False, True], ids=["streamed", "folded"])
@pytest.mark.parametrize("reply", FIXTURES, ids=FIXTURE_IDS)
def test_no_frame_shows_what_the_final_reply_hides(reply: str, fold: bool) -> None:
    problems = asyncio.run(asyncio.wait_for(_all_cuts(reply, fold=fold), timeout=60))
    assert not problems, "\n".join(problems[:5])


#: Tags a removal joins from two pieces: a frame may show the pieces while they
#: arrive, as main's did, but never the reasoning after them.
JOINED = [
    LEAD + "`<thi<thinking>x</thinking>nking>` SECRET </thinking> ok",
    LEAD + "`<thin<thinking>x</thinking>king>` SECRET plan",
    LEAD + "<thin<thinking>x</thinking>king> SECRET",
]


@pytest.mark.parametrize("fold", [False, True], ids=["streamed", "folded"])
@pytest.mark.parametrize("reply", JOINED, ids=["in-a-pair-closed", "in-a-pair", "in-prose"])
def test_a_joined_tag_never_shows_its_reasoning(reply: str, fold: bool) -> None:
    async def run() -> list[str]:
        shown = []
        for cut in range(1, len(reply)):
            frames, messages = await _stream(reply, cut, fold=fold)
            shown += [f"cut {cut}: {text!r}" for text in frames + messages if "SECRET" in text]
        return shown

    shown = asyncio.run(asyncio.wait_for(run(), timeout=60))
    assert not shown, "\n".join(shown[:5])


@pytest.mark.asyncio
async def test_a_later_closer_never_rewrites_a_sealed_message() -> None:
    """Past one message the first is sealed while the reply streams. A later bare
    closer makes the reply read as main's, which hides what the code reading
    showed, so nothing from the quoted tag's line may be sealed until the end:
    every sealed message stays as sent, and the answer still arrives."""
    head = (
        "Start with `<thinking>`.\n"
        + "The parser processes a documented step.\n" * 140
        + "Close with `</thinking>`.\nNext steps follow.\n"
    )
    tail = "Finish by writing </thinking> after the reasoning.\nFINAL ANSWER 42."
    transport, client = _pair()
    renderer = WhatsAppRenderer(transport, client, "c@s.whatsapp.net", WHATSAPP_CAPABILITIES)
    await renderer.on_turn_start()
    await renderer.on_text_chunk(head)
    await settle(renderer)
    sent_before = list(transport.sent)
    renderer._last_edit_at = 0.0  # skip the throttle for the second flush
    await renderer.on_text_chunk(tail)
    await settle(renderer)
    await renderer.on_done("end_turn")
    final = {message_id: text for message_id, text in client.edits}
    messages = [final.get(f"ID{i + 1}", text) for i, (_jid, text) in enumerate(transport.sent)]
    whole = to_whatsapp_text(head + tail)
    assert " ".join(map(_bare, messages)) == _bare(whole), messages
    assert "FINAL ANSWER 42." in messages[-1], messages
    for i, (_jid, text) in enumerate(sent_before[:-1]):  # every message sealed early
        assert messages[i] == text and _bare(whole).startswith(_bare(text)), (i, text)


#: A removed block holding a backtick makes the walk re-read fences; past the
#: budget the whole reply reads as main's, so a fold must not seal past one.
_TB = "<thinking>a ` SECRET</thinking>\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(("before", "after"), [(10, 10), (16, 1)], ids=["10-10", "16-1"])
async def test_a_fold_never_seals_past_a_fence_reread(before: int, after: int) -> None:
    head = LEAD + _TB * before + "Intro done.\n"
    tail = _TB * after + "Quote `<thinking>` here. FINAL ANSWER\n"
    transport, client = _pair()
    renderer = WhatsAppRenderer(transport, client, "c@s.whatsapp.net", WHATSAPP_CAPABILITIES)
    await renderer.on_turn_start()
    await renderer.on_text_chunk(head)
    await settle(renderer)
    renderer.note_message_below()
    renderer._last_edit_at = 0.0  # skip the throttle for the second flush
    await renderer.on_text_chunk(tail)
    await settle(renderer)
    await renderer.on_done("end_turn")
    final = {message_id: text for message_id, text in client.edits}
    messages = [final.get(f"ID{i + 1}", text) for i, (_jid, text) in enumerate(transport.sent)]
    assert " ".join(map(_bare, messages)) == _bare(to_whatsapp_text(head + tail)), messages


@pytest.mark.parametrize(
    "tail",
    ["\nThen </thinking> done.", " then </thinking> done.", "\nmore\nThen </thinking> done."],
    ids=["next-line", "same-line", "later-line"],
)
@pytest.mark.parametrize(
    "head",
    [
        "Here: `<thinking>SECRET</thinking>`",
        "```\n<thinking>SECRET</thinking>\n```",
        "The parser processes a documented step.\n" * 120 + "Here: `<thinking>SECRET</thinking>`",
    ],
    ids=["inline-pair", "fenced-pair", "after-a-sealed-message"],
)
def test_a_later_bare_closer_never_leaves_a_sample_in_a_frame(head: str, tail: str) -> None:
    """A quoted whole block reads as a sample until a bare closer arrives, after
    which the reply reads as main's and hides it. So no frame may show it before
    the reply is final: every frame is a start of the final reply. (After a ```
    the same-line closer leaves the fence open, so there the final reply shows it.)"""
    reply = LEAD + head + tail

    async def run() -> list[str]:
        problems: list[str] = []
        whole = to_whatsapp_text(reply)
        # Every cut from just before the quoted pair to the end, where the reading
        # can change; earlier cuts only stream plain text.
        start = max(len(LEAD) + 1, len(reply) - len(tail) - 60)
        for cut in range(start, len(reply)):
            frames, messages = await _stream(reply, cut, fold=False)
            problems += [
                f"cut {cut}: {text[-80:]!r}"
                for text in frames + messages
                if ("SECRET" in text and "SECRET" not in whole)
                or (len(messages) == 1 and not whole.startswith(_frame_text(text)))
            ]
            if " ".join(map(_bare, messages)) != _bare(whole):
                problems.append(f"cut {cut}: the chat ends with {messages[-1][-80:]!r}")
        return problems

    problems = asyncio.run(asyncio.wait_for(run(), timeout=60))
    assert not problems, "\n".join(problems[:5])


def test_the_fixtures_reach_the_live_bubble() -> None:
    """The lead opens the bubble on its own, so every cut past it streams a frame."""
    frames, _ = asyncio.run(_stream(FIXTURES[0], len(LEAD), fold=False))
    assert frames and re.match(re.escape(LEAD.strip()), frames[0])


def test_a_tag_only_conversion_forms_is_never_sealed_past() -> None:
    """A tag an escape code joins exists only in what conversion reads, so a fold
    never seals past it, even when a real tag follows below."""
    head = "intro `<thin\x1b[0mking>` sample\n\nline two\n\nthen <thinking>x</thinking> done\n"
    assert turn_renderer._clean_cut(head, "") == 0


@pytest.mark.parametrize(
    "reply",
    [
        "Wrap it in `<thinking>` tags **b ![x y** more words",
        "a </thinking> stray then ![x y** more words",
    ],
    ids=["quoted-tag", "stray-closer"],
)
def test_no_open_block_keeps_the_text_after_an_unclosed_picture(reply: str) -> None:
    """The final pass puts what the frames hid on its own line, closing and reopening
    a block only when one is open: a quoted tag or a stray closer opens none."""
    seamed = turn_renderer._with_hidden_text_on_its_own_line(reply)
    assert seamed is not None and seamed.count("<thinking>") == reply.count("<thinking>"), seamed
    assert to_whatsapp_text(seamed).endswith("![x y** more words")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("above", "below"),
    [
        (
            "Here is the detailed answer so far: ",
            "~~~\n<thinking>hidden reasoning</thinking>\nThe answer is 42.",
        ),
        (
            "Here is the detailed answer so far: ",
            "```\n<thinking>hidden reasoning</thinking>\nThe answer is 42.",
        ),
        (
            "Here is the detailed answer so far: ",
            "  ~~~ x\n<thinking>hidden reasoning</thinking>\nDone.",
        ),
        ("Start\n", "~~~\n<thinking>shown sample</thinking>\n~~~\nThe answer is 42."),
        ("Start\n~~~\n<thinking>shown", " sample</thinking>\n~~~\nThe answer is 42."),
        (
            "Here: `<thinking>hidden reasoning</thinking>` and so far: ",
            "~~~\n<thinking>hidden reasoning</thinking>\nThen </thinking> done.",
        ),
        ("Intro line here.\n ", "   ~~~\n<thinking>hidden reasoning</thinking>\nDone."),
        ("Intro line here.\n    ", "```\n<thinking>hidden reasoning</thinking>\nDone."),
        ("Intro line here.\n\t", "~~~\n<thinking>hidden reasoning</thinking>\nDone."),
        ("Intro line here.\n  ", "```\n<thinking>shown sample</thinking>\n```\nDone."),
        ("Here is the answer so far: ", "    ``` literal\nThe answer is 42."),
    ],
    ids=[
        "tilde-mid-line",
        "backtick-mid-line",
        "indented-with-info",
        "real-fence",
        "inside-a-fence",
        "both",
        "four-spaces-split",
        "four-spaces-whole",
        "tab",
        "real-fence-indented",
        "mid-line-not-a-fence",
    ],
)
async def test_a_fold_seam_never_makes_a_fence_the_reply_lacks(above: str, below: str) -> None:
    """The text below a fold is read on its own, so a fence mark that sits mid-line
    in the whole reply must not open a fence there: the sealed part and the rest
    read exactly as the whole reply, and nothing it hides shows in either."""
    reply = LEAD + above + below
    frames, messages = await _stream(reply, len(LEAD + above), fold=True)
    whole = to_whatsapp_text(reply)
    if "hidden reasoning" not in whole:
        assert not any("hidden reasoning" in text for text in frames + messages), messages
    assert " ".join(map(_bare, messages)) == _bare(whole), (messages, whole)


_ESC = "\x1b"
#: A sentence that opens a fold's line, then a fence mark the conversion's screen
#: (escape codes stripped, pictures hidden) brings to the start of what follows.
_SAID = "Here is a sufficiently long answer. "
_BLOCK = "\n<thinking>hidden reasoning</thinking>\nThe answer is 42."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("above", "below"),
    [
        (_SAID, f"{_ESC}[0m~~~{_BLOCK}"),
        (_SAID, f"{_ESC}[1;31m```{_BLOCK}"),
        (_SAID, f"{_ESC}]0;title\a~~~{_BLOCK}"),
        (_SAID, f"\u200b~~~{_BLOCK}"),
        (_SAID, f"\ufeff```{_BLOCK}"),
        (_SAID, f"![chart](/data/chart.png)~~~{_BLOCK}"),
        (_SAID, f"{_ESC}[0m~~~\r{_BLOCK.replace(chr(10), chr(13) + chr(10))}"),
        (_SAID, f"{_ESC}[0m  ~~~{_BLOCK}"),
        (_SAID, f"{_ESC}[0m    ~~~{_BLOCK}"),
        ("Intro.\n" + _ESC + "[0m~~~\ncode line one and", f" more\n~~~{_BLOCK}"),
        (
            "Intro.\n" + _ESC + "[0m~~~\nsample <thinking>shown</thinking> and",
            " more words\n~~~\nDone.",
        ),
        ("Here: `x ", f"<thin{_ESC}[0mking>hidden reasoning</thinking> y` and done."),
        (f"{_SAID}<thin{_ESC}[0mking>hidden reasoning", " and more"),
        (f"{_SAID}<thin![a](/data/a.png)king>hidden reasoning", " and more"),
        (f"Intro.\n<thin{_ESC}[0mking>hidden reasoning and more", " words</thinking>\nDone."),
        (f"Intro.\n<thin{_ESC}[0mking>hidden reasoning", " and more words</thinking>\nDone."),
    ],
    ids=[
        "csi-reset",
        "csi-colour",
        "osc-title",
        "zero-width-space",
        "byte-order-mark",
        "hidden-picture",
        "crlf",
        "indented",
        "four-spaces-after-escape",
        "fence-above-opened-by-escape",
        "sample-in-fence-opened-by-escape",
        "tag-joined-by-escape",
        "open-block-joined-by-escape",
        "open-block-joined-by-picture",
        "block-joined-by-escape-closed-below",
        "block-joined-by-escape-split-below",
    ],
)
async def test_a_fold_reads_fences_as_conversion_does(above: str, below: str) -> None:
    """Conversion screens the text before it reads a line: an escape code or a hidden
    picture in front of a mark can open a fence the raw text does not have. A fold
    reads the fence there too, above its cut and below it, so the parts still read
    as the whole reply and nothing it hides shows."""
    reply = LEAD + above + below
    frames, messages = await _stream(reply, len(LEAD + above), fold=True)
    whole = to_whatsapp_text(hide_local_refs(reply))
    # Word by word, so a cut through the reasoning cannot hide half of it from
    # the check: no word the whole reply leaves out shows anywhere.
    hidden = set(_bare(reply).split()) - set(_bare(whole).split())
    for text in frames + messages:
        assert not hidden & set(_bare(text).split()), (text, whole)
    assert " ".join(map(_bare, messages)) == _bare(whole), (messages, whole)
