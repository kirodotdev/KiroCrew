"""The Report a Problem issue link stays under GitHub's URL limit.

``diagnostics._issue_url`` pre-fills GitHub's bug form with the user's note. A
signed-out visitor is sent through GitHub's sign-in page with the whole link as
its return address, encoded once more, and that page answers with an error once
its own URL passes about 6.6 KB (an ASCII link of about 5.3 KB); past about 8 KB
GitHub refuses the link outright. So a note that
would push the link past ``ISSUE_URL_MAX_BYTES`` is shortened, at a character
boundary, with a line saying where the full note is.
"""

from __future__ import annotations

import re
import zipfile
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urlsplit

import pytest
from test_diagnostics import _isolate, _pin_provenance

from kiro_crew import beacon, diagnostics
from kiro_crew.diagnostics import BundleResult

BUDGET = 4_000
NOTICE = "The full note is in versions.txt in the attached diagnostics bundle."
SHORTENED = f"\n\n[Note shortened to fit the link. {NOTICE}]"
#: Where GitHub sends a signed-out visitor, with the issue link encoded after it.
SIGN_IN = "https://github.com/login?return_to="
#: Every ``%`` starts a whole escape: no escape was cut in half.
WELL_FORMED_QUERY = re.compile(r"(?:[^%]|%[0-9A-F]{2})*")

LONG_NOTES = {
    "ascii": "Open a Bot, change its harness, and the list stays the same. " * 120,
    # 3-byte UTF-8 characters, each nine bytes once percent-encoded.
    "three_byte": "模型列表显示错误，切换后仍然不变。" * 300,
    # 4-byte UTF-8 characters, each twelve bytes once percent-encoded.
    "four_byte": "\U0001f600\U0001f680\U00010348" * 700,
    "punctuation": "<a href='x?y=1&z=2'>#%{}[]|\\^~`</a> " * 250,
    "newlines": "step one\nstep two\r\n\n- a bullet\n" * 250,
    # A ZWJ family emoji: the cut counts code points, so it may split the
    # sequence, and the link must still be valid UTF-8.
    "zwj_family": "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466 family " * 200,
}


@pytest.fixture
def pinned(monkeypatch):  # type: ignore[no-untyped-def]
    """Fixed host answers, so the link's other fields do not vary by machine."""
    _pin_provenance(monkeypatch)
    monkeypatch.setattr(diagnostics, "_kiro_cli_version", lambda: "kiro-cli 2.14.2")
    monkeypatch.setattr(diagnostics.platform, "platform", lambda: "Linux-6.1-x86_64-with-glibc2.36")
    monkeypatch.setattr(beacon, "distribution", lambda: "wheel")


def _result(tmp_path, **over) -> BundleResult:  # type: ignore[no-untyped-def]
    name = "kirocrew-diagnostics-20260811-120000-0a1b2c3d.zip"
    return BundleResult(zip_path=tmp_path / name, filename=name, **over)


def _note_field(url: str) -> str:
    return parse_qs(urlsplit(url).query, keep_blank_values=True)["what-happened"][0]


@pytest.mark.parametrize("kind", sorted(LONG_NOTES))
def test_a_long_note_keeps_the_link_within_the_budget(tmp_path, pinned, kind) -> None:  # type: ignore[no-untyped-def]
    note = LONG_NOTES[kind]
    url = diagnostics._issue_url(_result(tmp_path), note)

    assert len(url.encode("utf-8")) <= BUDGET
    query = urlsplit(url).query
    assert WELL_FORMED_QUERY.fullmatch(query)
    # Every escape decodes as UTF-8: no character's bytes were split.
    unquote(query, errors="strict")
    field = _note_field(url)
    assert field.endswith(NOTICE + "]")
    kept = field.split("\n\n[Note shortened", 1)[0]
    assert kept and note.startswith(kept)
    # The cut keeps as much of the note as the budget allows: what is left is
    # less than one encoded character plus the trailing whitespace dropped.
    assert len(url) > BUDGET - 64
    # GitHub's sign-in page carries the link encoded once more as its return
    # address; it was seen to accept 6,630 bytes.
    assert len(SIGN_IN + quote(url, safe="")) < 6_600


@pytest.mark.parametrize("kind", [*sorted(LONG_NOTES), "short"])
def test_the_note_counter_matches_the_link_encoder(tmp_path, pinned, kind) -> None:  # type: ignore[no-untyped-def]
    """``fit_note`` counts a note's bytes as the encoder writes them."""
    from kiro_crew import diagnostics_issue_note

    note = LONG_NOTES.get(kind, "a short note\nwith & = + %")
    result = _result(tmp_path)
    url = diagnostics._issue_url(result, note)
    field = _note_field(url)
    assert len(url) == len(diagnostics._issue_url(result, "")) + diagnostics_issue_note._cost(field)


def test_a_note_that_fits_is_sent_whole(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    note = "The model list shows the wrong harness.\nIt happens after a restart."
    result = _result(tmp_path)
    url = diagnostics._issue_url(result, note)

    assert _note_field(url) == note
    assert NOTICE not in url
    # The link is the empty-note link with only the note filled in.
    fields = [
        (key, note if key == "what-happened" else value)
        for key, value in parse_qsl(
            urlsplit(diagnostics._issue_url(result, "")).query, keep_blank_values=True
        )
    ]
    assert url == f"{diagnostics._ISSUE_NEW_URL}?" + urlencode(fields, quote_via=quote)


def test_a_note_exactly_at_the_budget_is_sent_whole(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    result = _result(tmp_path)
    room = BUDGET - len(diagnostics._issue_url(result, ""))
    at_budget = diagnostics._issue_url(result, "a" * room)
    over_budget = diagnostics._issue_url(result, "a" * (room + 1))

    assert len(at_budget) == BUDGET
    assert _note_field(at_budget) == "a" * room
    assert len(over_budget) <= BUDGET
    assert _note_field(over_budget).endswith(NOTICE + "]")


@pytest.mark.parametrize("note", ["", "   ", "\n\t \r\n"])
def test_an_empty_note_stays_empty(tmp_path, pinned, note) -> None:  # type: ignore[no-untyped-def]
    url = diagnostics._issue_url(_result(tmp_path), note)

    assert _note_field(url) == ""
    assert NOTICE not in url


def test_a_long_context_shortens_only_the_note(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    """The note gives way first; the bundle's own fields are never cut."""
    members = {f"logs/kiro-cli-{i:03d}-with-a-long-member-name.log": 1 for i in range(90)}
    result = _result(tmp_path, login_residuals=members)
    empty = diagnostics._issue_url(result, "")
    assert len(empty) > BUDGET

    assert _note_field(empty) == ""
    # A note shorter than the notice is sent as it is: the notice would only
    # make the link longer.
    assert _note_field(diagnostics._issue_url(result, "it broke")) == "it broke"
    shortened = _note_field(diagnostics._issue_url(result, "it broke after the update " * 8))
    assert shortened == f"[Note shortened to fit the link. {NOTICE}]"
    context = parse_qs(urlsplit(empty).query)["context"][0]
    assert (
        parse_qs(urlsplit(diagnostics._issue_url(result, "x" * 9000)).query)["context"][0]
        == context
    )


def test_a_link_with_no_room_for_the_notice_drops_the_notice(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    """Fields that leave room for some note but not the notice: a link that opens wins."""
    notice_bytes = len(quote(SHORTENED, safe=""))
    members: dict[str, int] = {}
    while len(diagnostics._issue_url(_result(tmp_path, login_residuals=members), "")) < (
        BUDGET - notice_bytes + 40
    ):
        members[f"logs/kiro-cli-{len(members):03d}-with-a-long-member-name.log"] = 1
    result = _result(tmp_path, login_residuals=members)
    assert BUDGET - notice_bytes < len(diagnostics._issue_url(result, "")) < BUDGET

    note = "it-broke-after-the-update-" * 40
    url = diagnostics._issue_url(result, note)

    assert len(url.encode("utf-8")) <= BUDGET
    field = _note_field(url)
    assert NOTICE not in field
    assert field and note.startswith(field)
    # As much of the note as fits: one more character would pass the budget.
    assert len(url) + len(quote(note[len(field)], safe="")) > BUDGET


def test_a_note_with_room_for_neither_a_character_nor_the_notice_is_empty() -> None:
    """Under 12 bytes of room: a 4-byte character (12 encoded) does not fit."""
    from kiro_crew import diagnostics_issue_note

    assert diagnostics_issue_note.NOTE_SHORTENED == SHORTENED
    note = "\U0001f600" * 500
    for room in (0, 1, 11):
        assert diagnostics_issue_note.fit_note(note, BUDGET - room) == ""
    assert diagnostics_issue_note.fit_note(note, BUDGET - 12) == "\U0001f600"


def test_the_cut_can_split_a_zwj_sequence() -> None:
    """21 bytes of room: one person (12 encoded) and its ZWJ (9), then the cut."""
    from kiro_crew import diagnostics_issue_note

    kept = diagnostics_issue_note.fit_note(LONG_NOTES["zwj_family"], BUDGET - 21)
    assert kept == "\U0001f468\u200d"


def test_the_terminal_link_is_unchanged(tmp_path, pinned) -> None:  # type: ignore[no-untyped-def]
    result = _result(tmp_path)
    short = diagnostics.terminal_issue_url(result, "")

    for note in LONG_NOTES.values():
        assert diagnostics.terminal_issue_url(result, note) == short
    assert "what-happened" not in short
    assert NOTICE not in short


def test_the_bundle_keeps_the_whole_note(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _isolate(monkeypatch, tmp_path / "home")
    note = "Line of a long description that keeps going. " * 150 + "LAST-LINE-MARKER"

    r = diagnostics.collect_bundle(note=note, output_dir=tmp_path / "out")

    assert len(r.github_issue_url) <= BUDGET
    assert "LAST-LINE-MARKER" not in r.github_issue_url
    assert _note_field(r.github_issue_url).endswith(NOTICE + "]")
    with zipfile.ZipFile(r.zip_path) as zf:
        versions = zf.read("versions.txt").decode("utf-8")
    assert note.strip() in versions
