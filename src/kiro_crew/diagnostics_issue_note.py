"""Fit the user's note into the Report a Problem issue link's byte budget.

``diagnostics._issue_url`` pre-fills GitHub's bug form with the user's note.
:func:`fit_note` shortens that note so the whole link stays within
:data:`ISSUE_URL_MAX_BYTES`. The other form fields are fixed by the bundle and
are never shortened.
"""

from __future__ import annotations

from urllib.parse import quote

from kiro_crew.messaging.split import close_open_fence

#: The longest pre-filled issue link the dashboard hands out, in bytes. GitHub
#: sends a signed-out visitor to its sign-in page with the whole link encoded
#: again as the return address, and that page errors once its own URL passes
#: about 6.6 KB (an ASCII issue link of about 5.3 KB); past about 8 KB GitHub
#: refuses the issue link outright. GitHub was seen to accept a sign-in URL of
#: 6,630 bytes. Measured with an all-escape note filling a 4,000-byte link, the
#: sign-in URL is 6,410 bytes with today's fields and 6,590 with every field
#: empty, so a long note is shortened to keep the whole link within this budget.
ISSUE_URL_MAX_BYTES = 4_000
#: Ends a note shortened to fit :data:`ISSUE_URL_MAX_BYTES`. ``versions.txt``
#: in the bundle keeps the whole note.
NOTE_SHORTENED = (
    "\n\n[Note shortened to fit the link. The full note is in versions.txt"
    " in the attached diagnostics bundle.]"
)


def _cost(text: str) -> int:
    """Bytes *text* takes as a query value (``urlencode(..., quote_via=quote)``)."""
    return len(quote(text, safe=""))


#: Stands for the form's next section when checking how a cut note renders.
_NEXT_SECTION = "### kirocrew-next-section"


def _ends_in_code(text: str) -> bool:
    """Whether what follows *text* in the issue body would render as code."""
    from markdown_it import MarkdownIt  # ~35 ms to import, paid only for a cut note

    tokens = MarkdownIt("commonmark").parse(f"{text}\n\n{_NEXT_SECTION}")
    # Only the last block counts, so the note's own copy of the words cannot pass.
    last = tokens[-3:]
    return not (
        [t.type for t in last] == ["heading_open", "inline", "heading_close"]
        and last[1].content == _NEXT_SECTION[4:]
    )


def _fence_closer(text: str) -> str:
    """The line that closes a code fence left open at the end of *text*, else ``""``.

    GitHub renders the issue form as one markdown body, so a fence the cut
    leaves open turns the notice and every later section into code. The closer
    is added only when a CommonMark render shows the text ends in code and the
    closer ends it, so a fence the renderer already closed (a list item that
    ended, a bare CR) is left alone.
    """
    closed = close_open_fence(text)
    if closed == text or not _ends_in_code(text):
        return ""
    closer = "\n" + closed[len(text) :].lstrip("\n")
    return "" if _ends_in_code(text + closer) else closer


def fit_note(note: str, fixed_len: int) -> str:
    """*note*, shortened so a link of *fixed_len* bytes without it stays in budget.

    *fixed_len* is the length of the same link with an empty note. A note that
    fits is returned unchanged. When the other fields alone pass the budget, a
    note longer than the bare notice is replaced by it and a shorter one is sent
    as it is; that link stays over. Otherwise the note keeps its longest leading
    run of whole characters that fits, followed by :data:`NOTE_SHORTENED` when
    the notice fits too, since a link that opens beats one that explains. The cut
    counts each character's encoded bytes and is made before encoding, so it
    never splits a character's UTF-8 bytes or a percent-escape. A cut inside a
    fenced code block closes that fence before the notice, within the same room,
    so the form's later sections do not render as code. When neither a
    character nor the notice fits, the note comes out empty.
    """
    # shortcut: the cut counts code points, so a combining mark or a ZWJ emoji
    # sequence can lose its tail at the cut; cut on grapheme clusters if a
    # reporter's language makes that common.
    room = ISSUE_URL_MAX_BYTES - fixed_len
    if _cost(note) <= room:
        return note
    if room < 0:
        bare = NOTE_SHORTENED.strip()
        return bare if _cost(bare) < _cost(note) else note
    notice = NOTE_SHORTENED if _cost(NOTE_SHORTENED) <= room else ""
    room -= _cost(notice)
    kept = 0
    for index, char in enumerate(note):
        room -= _cost(char)
        if room < 0:
            break
        kept = index + 1
    head = note[:kept].rstrip()
    # A cut inside a fenced code block closes it, within the same room.
    head_room = ISSUE_URL_MAX_BYTES - fixed_len - _cost(notice)
    closer = _fence_closer(head)
    while closer and _cost(head) + _cost(closer) > head_room:
        head = head[:-1].rstrip()
        closer = _fence_closer(head)
    head += closer
    return head + notice if head else notice.strip()
