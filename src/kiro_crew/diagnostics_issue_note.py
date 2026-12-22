"""Fit the user's note into the Report a Problem issue link's byte budget.

``diagnostics._issue_url`` pre-fills GitHub's bug form with the user's note.
:func:`fit_note` shortens that note so the whole link stays within
:data:`ISSUE_URL_MAX_BYTES`. The other form fields are fixed by the bundle and
are never shortened.
"""

from __future__ import annotations

from urllib.parse import quote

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


def _block_closer(text: str) -> str:
    """The lines that close a code fence or HTML block left open at the end of *text*.

    GitHub renders the issue form as one markdown body, so a block the cut leaves
    open turns the notice and every later section into code. The session export's
    CommonMark check finds and verifies the closer; a block it cannot settle gets none.
    """
    from kiro_crew.dashboard import session_markdown  # imported only for a cut note

    try:
        closer = session_markdown._unterminated_blocks(text)
    except ValueError:
        return ""
    return "\n" + closer if closer else ""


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
    code fence or HTML block closes that block before the notice, within the
    same room, so the form's later sections do not render as code. When neither
    a character nor the notice fits, the note comes out empty.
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
    # A cut inside a code fence or HTML block closes it, within the same room.
    head_room = ISSUE_URL_MAX_BYTES - fixed_len - _cost(notice)
    closer = _block_closer(head)
    while closer and _cost(head) + _cost(closer) > head_room:
        head = head[:-1].rstrip()
        closer = _block_closer(head)
    head += closer
    return head + notice if head else notice.strip()
