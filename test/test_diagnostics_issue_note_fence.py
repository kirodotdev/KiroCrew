"""A shortened Report a Problem note does not leave a code fence open.

GitHub renders an issue form as one markdown body: ``### What happened``, the
note, then ``### Steps to reproduce`` and ``### Anything else`` (which names the
diagnostics bundle). A person who pastes a traceback inside a fenced code block
closes the fence, but when ``fit_note`` cuts the note inside that block the
kept head ends with the fence still open: the "Note shortened" notice and every
later section of the filed issue render as code. The fitted note must close a
fence the cut left open, inside the same byte budget.

The oracle renders the body with a CommonMark parser, so it judges what a reader
sees rather than restating the fence rule the code under test applies.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from markdown_it import MarkdownIt
from test_diagnostics import _pin_provenance

from kiro_crew import beacon, diagnostics, diagnostics_issue_note
from kiro_crew.dashboard import session_markdown
from kiro_crew.diagnostics import BundleResult
from kiro_crew.diagnostics_issue_note import ISSUE_URL_MAX_BYTES, NOTE_SHORTENED, _cost

NOTICE = NOTE_SHORTENED.strip()
BUNDLE = "kirocrew-diagnostics-20260811-120000-0a1b2c3d.zip"
SECTIONS = ("What happened", "Steps to reproduce", "Anything else")

TRACEBACK = (
    "".join(
        f'  File "/srv/kiro_crew/module_{i:02d}.py", line {100 + i}, in handler_{i}\n'
        f"    result = await self._dispatch(request, slot={i})\n"
        for i in range(80)
    )
    + "RuntimeError: the gateway lost the session\n"
)


def _rendered(field: str) -> tuple[list[str], str]:
    """The headings and the code text of the issue body GitHub builds around *field*."""
    body = (
        f"### {SECTIONS[0]}\n\n{field}\n\n### {SECTIONS[1]}\n\n_No response_\n\n"
        f"### {SECTIONS[2]}\n\nDiagnostics bundle: `{BUNDLE}`"
    )
    tokens = MarkdownIt().parse(body)
    headings = [tokens[i + 1].content for i, t in enumerate(tokens) if t.type == "heading_open"]
    code = "".join(t.content for t in tokens if t.type in ("fence", "code_block"))
    return headings, code


def _renders_as_text(field: str) -> bool:
    headings, code = _rendered(field)
    return headings == list(SECTIONS) and "Note shortened" not in code and BUNDLE not in code


@pytest.fixture
def pinned(monkeypatch):  # type: ignore[no-untyped-def]
    _pin_provenance(monkeypatch)
    monkeypatch.setattr(diagnostics, "_kiro_cli_version", lambda: "kiro-cli 2.14.2")
    monkeypatch.setattr(diagnostics.platform, "platform", lambda: "Linux-6.1-x86_64-with-glibc2.36")
    monkeypatch.setattr(beacon, "distribution", lambda: "wheel")


def _url(tmp_path, note: str) -> str:  # type: ignore[no-untyped-def]
    return diagnostics._issue_url(BundleResult(zip_path=tmp_path / BUNDLE, filename=BUNDLE), note)


def _field(url: str) -> str:
    return parse_qs(urlsplit(url).query, keep_blank_values=True)["what-happened"][0]


def _kept(field: str) -> str:
    return field.split(NOTE_SHORTENED, 1)[0]


@pytest.mark.parametrize(
    ("opener", "closer"),
    [
        ("```", "```"),
        ("```python", "```"),
        ("~~~", "~~~"),
        ("````text", "````"),
        ("   ```", "```"),
        ("````markdown\n```python", "```\n````"),
    ],
)
def test_a_note_cut_inside_a_code_block_closes_it(tmp_path, pinned, opener, closer) -> None:  # type: ignore[no-untyped-def]
    note = (
        "The gateway crashed when I opened a Bot's chat:\n\n"
        f"{opener}\n{TRACEBACK}{closer}\n\nIt happens every time after the update."
    )
    assert _renders_as_text(note)  # the person closed their fence
    url = _url(tmp_path, note)
    field = _field(url)

    assert len(url) <= ISSUE_URL_MAX_BYTES
    assert field.endswith(NOTICE)
    # The cut kept part of the traceback, and the block it is in is closed again
    # with a line of the outermost fence's own kind and length.
    assert "RuntimeError" not in field
    assert _renders_as_text(field)
    outer = closer.split("\n")[-1]
    kept = _kept(field)
    assert kept.endswith("\n" + outer)
    assert note.startswith(kept[: -len("\n" + outer)])


@pytest.mark.parametrize(
    ("opener", "end", "closer"),
    [
        # A no-break space after the run is not CommonMark's trailing whitespace,
        # so the line is content and the fence is still open where the cut lands.
        ("```\nfirst\n```\u00a0", "```", "```"),
        ("<!-- what I tried", "-->", "<!-- -->"),  # an HTML comment hides what follows it
    ],
)
def test_a_block_still_open_at_the_cut_closes(tmp_path, pinned, opener, end, closer) -> None:  # type: ignore[no-untyped-def]
    field = _field(_url(tmp_path, f"Crash:\n\n{opener}\n{TRACEBACK}{end}\n\nafter the update"))
    assert _renders_as_text(field)
    assert _kept(field).endswith("\n" + closer)


@pytest.mark.parametrize("prefix", ["", "## "])
def test_a_note_that_quotes_the_render_check_still_gets_its_closer(tmp_path, pinned, prefix) -> None:  # type: ignore[no-untyped-def]
    # Those words earlier in the note cannot stand in for the next section rendering.
    line = prefix + session_markdown._SENTINEL_BASE
    note = f"{line}\n\n```python\n{TRACEBACK}```\n\nafter the update"
    field = _field(_url(tmp_path, note))
    headings, code = _rendered(field)
    assert headings[-2:] == list(SECTIONS[1:])
    assert "Note shortened" not in code and BUNDLE not in code
    assert _kept(field).endswith("\n```")


def test_a_block_the_render_check_cannot_close_gets_no_closer(tmp_path, pinned, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def unsettled(content: str) -> str:
        raise ValueError(content[:10])

    monkeypatch.setattr(session_markdown, "_unterminated_blocks", unsettled)
    note = "Crash:\n```\n" + TRACEBACK
    field = _field(_url(tmp_path, note))

    assert field.endswith(NOTICE)
    assert note.startswith(_kept(field))


@pytest.mark.parametrize(
    "note",
    [
        # A fence in a list item: the notice, unindented, ends the item and its
        # fence, so the item needs no closer.
        "1. Run this:\n\n   ```\n"
        + "".join(f"   {line}\n" for line in TRACEBACK.splitlines())
        + "   ```\n\n2. Then it crashed.",
        # A list-item fence never closed, whose content leaves the item's indent:
        # the item, and its fence, end at the first unindented line.
        "1. Run kirocrew doctor:\n   ```\nTraceback (most recent call last):\n" + TRACEBACK,
        # A bare CR ends a line for the renderer, so this fence is already closed.
        "Crash:\n```\n```\r" + "log line " * 600,
    ],
)
def test_a_fence_the_renderer_already_closed_gets_no_closer(tmp_path, pinned, note) -> None:  # type: ignore[no-untyped-def]
    field = _field(_url(tmp_path, note))

    assert _renders_as_text(field)
    assert note.startswith(_kept(field))


def test_a_note_cut_inside_a_code_block_with_no_room_for_the_notice_closes_it() -> None:
    note = "Crash:\n```\n" + TRACEBACK + "```\nafter the update"
    room = _cost(NOTE_SHORTENED) - 1  # some room for the note, none for the notice
    fitted = diagnostics_issue_note.fit_note(note, ISSUE_URL_MAX_BYTES - room)

    assert _cost(fitted) <= room
    assert NOTICE not in fitted
    assert fitted.startswith("Crash:\n```\n")
    assert fitted.endswith("\n```")
    assert _renders_as_text(fitted)


@pytest.mark.parametrize("opener", ["```", "~~~~", "   ```python"])
def test_the_closer_never_takes_the_link_over_budget(opener) -> None:  # type: ignore[no-untyped-def]
    note = f"Crash:\n{opener}\n{TRACEBACK}"
    for room in range(0, _cost(note), 211):
        fitted = diagnostics_issue_note.fit_note(note, ISSUE_URL_MAX_BYTES - room)
        assert _cost(fitted) <= room, room


# Kinds the fix leaves alone: these come out exactly as on main.


def test_a_cut_after_a_closed_code_block_is_unchanged(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    note = "Crash:\n```\nValueError: x\n```\n\n" + "It keeps happening after a restart. " * 200
    field = _field(_url(tmp_path, note))
    assert note.startswith(_kept(field))
    assert _renders_as_text(field)


def test_a_cut_note_without_a_fence_is_unchanged(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    note = "Open a Bot, change its harness, and the list stays the same. " * 120
    field = _field(_url(tmp_path, note))
    kept = _kept(field)
    assert note.startswith(kept) and len(kept) > len(note) // 4


def test_a_note_that_fits_keeps_its_own_open_fence(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    note = "Crash:\n```\nValueError: x"
    assert _field(_url(tmp_path, note)) == note


def test_inline_triple_backticks_are_not_a_fence(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    note = "I ran ```kirocrew doctor``` and then: " + "the list stays the same. " * 300
    field = _field(_url(tmp_path, note))
    assert note.startswith(_kept(field))
