"""How ``SlackRenderer`` cuts the turn's text: into steps' narration and reply pieces.

The import path callers use is :mod:`kiro_crew.slack.renderer`, which re-exports
every name here.
"""

from __future__ import annotations

import re

from kiro_crew.dashboard.chat_utils_turn_text import open_construct_at_end
from kiro_crew.messaging.display_safety import FURTHER_READINGS, canonicalize_display
from kiro_crew.slack.break_point import last_break

#: Characters held back below ``max_message_chars`` when splitting. The shared
#: splitter may exceed its limit by the fence scaffolding of a whole-line
#: placement; this absorbs the ordinary case so no chunk reaches
#: :data:`SLACK_MSG_LIMIT`, where ``_render_fallback`` truncates it.
_SPLIT_HEADROOM = 100

#: Appended to a partially-streamed assistant row that the dispatcher rescues when
#: a turn dies mid-flight. Without it the retry reads a reply that simply stops
#: mid-sentence and cannot tell a truncated turn from a finished one — so it may
#: treat the work as already reported and answer nothing. The wording addresses
#: the next turn directly, because that turn is the only consumer.
#:
#: It lives in the Slack package rather than in the shared ``messaging`` layer because the rescue
#: it belongs to is Slack-only, and for the reason in ``delivered_text``: Slack is
#: the one renderer that records WHICH appended bytes the API acknowledged, so it
#: is the one channel where a turn that dies mid-flight can persist text the user
#: provably saw. Other renderers on the shared path do emit mid-turn; none of them
#: can say afterwards what the user retained.
PARTIAL_TURN_MARKER = (
    "\n\n_[This turn was cut off here by a transport/backend failure, not finished. "
    "Everything above was already established — continue from this point instead of "
    "starting the request over.]_"
)

#: Largest piece of the reply sent in one ``chat.appendStream``. Slack caps a
#: ``markdown_text`` chunk at 12,000 characters; the margin leaves room for the
#: redaction placeholders ``_append_stream`` may lengthen a piece by.
_STREAM_APPEND_MAX = 10_000

#: Longest narration a step's details carry. Narration is a sentence or two
#: before a tool call; the bound keeps a long one from flooding the plan.
_NARRATION_MAX_CHARS = 1_500

#: Seconds between two early sends of one turn's reply text
#: (``SlackRenderer._show_early``): appends stay far below Slack's rate limit.
_EARLY_SEND_GAP_SECS = 3.0

#: Characters of whole paragraphs, as the platform shows them, that must be in
#: hand after an early cut. More than any redaction rule reads across to join
#: two runs (the key-pair rule: a 300-character window and a 40-character run),
#: so text sent early can never pair with text that comes after it.
_EARLY_SCAN_REACH = 400

_DISPLAY_READINGS = (canonicalize_display, *FURTHER_READINGS)
_PARAGRAPH_START_RE = re.compile(r"\n\n(?=\S)")
_THINKING_OPEN_RE = re.compile(r"<(?:antml:)?thinking>")
_THINKING_CLOSE_RE = re.compile(r"</(?:antml:)?thinking>")


def _reply_construct_open(text: str) -> bool:
    """Whether *text* ends inside a construct that only renders whole.

    An ``[OPTIONS:`` line, a code fence or a widget still open
    (``open_construct_at_end``, the dashboard's own segment-cut rule), or a
    ``<thinking>`` block with no close yet. A tool call landing there (a
    background child's call interleaves with the parent's stream) must not cut
    the text: the halves would be sealed apart and neither would parse.
    """
    if open_construct_at_end(text):
        return True
    opens = [m.start() for m in _THINKING_OPEN_RE.finditer(text)]
    closes = [m.start() for m in _THINKING_CLOSE_RE.finditer(text)]
    return bool(opens) and (not closes or opens[-1] > closes[-1])


def _early_cut(text: str) -> int:
    """Where held reply text may be cut so that its start shows early, or 0.

    Right after a blank line, and only when nothing is open there: the next
    line starts a new paragraph (it is not indented, so no list item goes on),
    and the text before it ends outside every construct that renders whole
    (``_reply_construct_open``) and outside a ``-----BEGIN`` key block. A key
    or a link holds no such blank line, so neither is ever cut. No cut is made
    while a construct ``_reply_construct_open`` names is open anywhere in the
    held text: the seal may still remove or rewrite it, so it is no kept distance.

    The paragraphs between the cut and the LAST blank line stay in hand, and
    they must show as ``_EARLY_SCAN_REACH`` characters or more under every
    reading the display scan takes. Whole paragraphs as shown, because raw
    length is no distance: a link's target is not shown, and text after the
    last blank line may still be half a link.
    Only the last blank line that leaves that much is tried: an earlier one
    would cost a walk of the text each, and the caller tries again later.
    """
    if _reply_construct_open(text):
        return 0
    starts = [match.end() for match in _PARAGRAPH_START_RE.finditer(text)]
    kept_to = starts.pop() if starts else 0
    cut = next(
        (
            start
            for start in reversed(starts)
            # The shortest of the readings the display scan takes.
            if min(len(read(text[start:kept_to])) for read in _DISPLAY_READINGS)
            >= _EARLY_SCAN_REACH
        ),
        0,
    )
    head = text[:cut]
    if head.rfind("-----BEGIN") > head.rfind("-----END") or _reply_construct_open(head):
        return 0
    return cut


def _append_pieces(text: str, limit: int = _STREAM_APPEND_MAX) -> list[str]:
    """Cut *text* into pieces of at most *limit* characters, in order.

    Each cut lands after the break :func:`~kiro_crew.slack.break_point.last_break`
    picks: the last line break at least a quarter into the piece, else the last
    such space, so a piece never ends inside a word; a text with no break that
    counts is cut where the limit falls. Joined, the pieces are *text* exactly.
    """
    pieces: list[str] = []
    while len(text) > limit:
        index = last_break(text, limit)
        cut = index + 1 if index > 0 else limit
        pieces.append(text[:cut])
        text = text[cut:]
    if text:
        pieces.append(text)
    return pieces
