"""``render(spec, platform)``: the one path from a card spec to a platform payload.

One pass over the spec, whose steps are, in effect, in this order:

1. **Structure.** Types, required parts, and counts (blocks, context items,
   buttons).
2. **Redact and defuse.** Every display string goes through
   :func:`~kiro_crew.messaging.renderer.display_safe_for` with
   :func:`~kiro_crew.platform.context.redact_via_context`, so the shared redactor
   (and a loaded companion's patterns) and the mention defuse run on every field.
   A ``Text``'s runs are joined first, since they read as one string. Slack
   ``mrkdwn`` is then escaped.
3. **Limits**, measured on the redacted, escaped string the platform receives,
   since a redaction placeholder can make text longer. Each breach is an
   :class:`~kiro_crew.messaging.cards.spec.Issue`. Under ``Fit.REFUSE`` it is
   raised in :class:`~kiro_crew.messaging.cards.spec.CardError` and nothing is
   returned; under ``Fit.KEEP`` it is logged and the value is sent unchanged.
4. **Emit.** Every string placed in the payload passes :meth:`_Pass.emit` in the
   form it ships, after every transformation, so what a reader sees is what was
   checked.

The renderer can emit only sections, context lines and button rows, with text
objects: nothing that names remote media, and a URL only inside a text, as a
builder-made :class:`~kiro_crew.messaging.cards.links.Link` (``<url|label>``). Every
Slack send also passes the client seam's ``blocks_request_remote_media`` refusal.

A button's :class:`~kiro_crew.messaging.cards.spec.Confirm` is Slack's confirmation
dialog; Discord has none, so there the button is one press.

Discord draws a card as one markdown ``content`` and rows of buttons, as its own
renderer draws a turn's choices (no embed: every Discord message suppresses them).
Each section is a paragraph and each context line Discord's ``-#`` subtext; every
markdown character in a shown string is backslash-escaped, so only the builder's
``**bold**`` and a :class:`~kiro_crew.messaging.cards.links.Link`'s ``[label](url)``
are markup. A link's URL may hold brackets only as an IPv6 host (``http://[::1]:7777``).

A ``literal`` :class:`~kiro_crew.messaging.cards.spec.Text` has no markup at all:
Slack gets a ``plain_text`` object, and Discord gets every markdown character
escaped, its ``**`` included. A card puts the data it carries there, so a command
such as ``npm run build -- **/dist/**`` reads as written. A button's ``value`` and an actions block's ``id`` have no Discord field
and are not sent: the ``custom_id`` is the action id.

This module is neutral (``test_messaging_import_purity``), so it imports nothing
from a channel package. The Slack escape is the three replacements
``slack/format.escape_mrkdwn`` makes; a test holds them equal.
"""

from __future__ import annotations

import ipaddress
import logging
import string
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from kiro_crew.messaging.cards.limits import DISCORD_LIMITS, SLACK_LIMITS, Limits
from kiro_crew.messaging.cards.links import Link
from kiro_crew.messaging.cards.spec import (
    Actions,
    Button,
    Card,
    CardError,
    Confirm,
    Context,
    Fit,
    Issue,
    Section,
    Text,
)
from kiro_crew.messaging.renderer import display_safe_for
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.platform.context import redact_via_context

logger = logging.getLogger(__name__)


class Platform(Enum):
    SLACK = "slack"
    DISCORD = "discord"


@dataclass(frozen=True)
class Rendered:
    """The native payload: Slack ``blocks``, or Discord ``content`` and ``components``."""

    blocks: list[dict[str, Any]] = field(default_factory=list)
    content: str = ""
    components: list[dict[str, Any]] = field(default_factory=list)


#: Slack parses ``<!channel>`` and ``<@U…>``; Discord ``@everyone`` and ``<@id>``.
_CAPABILITIES = {
    Platform.SLACK: TransportCapabilities(mention_grammars=True),
    Platform.DISCORD: TransportCapabilities(mention_grammars=True),
}
_DEFAULT_LIMITS = {Platform.SLACK: SLACK_LIMITS, Platform.DISCORD: DISCORD_LIMITS}
#: The redaction half of ``display_safe_for`` alone, for checking a string that
#: has already been defused.
_NO_MENTIONS = TransportCapabilities(mention_grammars=False)
_BUTTON_STYLES = ("default", "danger")


def _slack_bold(text: str) -> str:
    """``**bold**`` as Slack's ``*bold*``. A pair counts only when it closes on
    the same line with no ``*`` inside; anything else is left as written."""
    out, i = [], 0
    while (start := text.find("**", i)) >= 0:
        end = text.find("**", start + 2)
        inner = text[start + 2 : end] if end >= 0 else ""
        if not inner or "*" in inner or "\n" in inner:
            out.append(text[i : start + 1])
            i = start + 1
            continue
        out.append(f"{text[i:start]}*{inner}*")
        i = end + 2
    return "".join(out) + text[i:]


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _unescape(text: str) -> str:
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


#: Discord markdown read anywhere in a line, and only at its start (after spaces):
#: emphasis, code, spoilers, links, mentions; headings, lists, subtext, quotes.
_DISCORD_INLINE = frozenset("\\*_~`|[]()<")
_DISCORD_LINE_START = frozenset("#->+")
_ASCII_PUNCTUATION = frozenset(string.punctuation)
#: A link's URL that would end or split ``[label](url)``.
_DISCORD_LINK_GRAMMAR = frozenset("()[]<> \t\r\n")
_DISCORD_ACTION_ROW = 1
_DISCORD_BUTTON = 2
_DISCORD_STYLE = {"default": 2, "danger": 4}  # secondary, danger


def _bold_markers(text: str) -> set[int]:
    """The indexes of the ``*`` that open or close a ``**bold**`` pair, by Slack's rule:
    a pair counts only when it closes on the same line with no ``*`` inside."""
    keep: set[int] = set()
    i = 0
    while (start := text.find("**", i)) >= 0:
        end = text.find("**", start + 2)
        inner = text[start + 2 : end] if end >= 0 else ""
        if not inner or "*" in inner or "\n" in inner:
            i = start + 1
            continue
        keep.update((start, start + 1, end, end + 1))
        i = end + 2
    return keep


def _discord_markdown(text: str, *, bold: bool = True) -> str:
    """*text* with every Discord markdown character escaped but its bold pairs, and
    those too when *bold* is off."""
    keep = _bold_markers(text) if bold else set()
    out: list[str] = []
    line_start = True
    for i, ch in enumerate(text):
        if ch == "\n":
            line_start = True
        elif i in keep:
            line_start = False
        elif line_start and ch == " ":
            pass
        else:
            if ch in _DISCORD_INLINE or (line_start and ch in _DISCORD_LINE_START):
                ch = "\\" + ch
            line_start = False
        out.append(ch)
    return "".join(out)


def _discord_link_url_ok(url: str) -> bool:
    """Whether *url* can be written inside ``[label](url)``: none of the link
    grammar, except the brackets of an IPv6 host (``http://[::1]:7777/x``)."""
    rest = url
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    netloc = parts.netloc
    host_start, host_end = netloc.find("["), netloc.find("]")
    if host_start >= 0:
        try:
            ipaddress.IPv6Address((parts.hostname or "").split("%", 1)[0])
        except ValueError:
            return False
        bracketed = netloc[host_start : host_end + 1]
        rest = url.replace(bracketed, "", 1)
    return not any(c in _DISCORD_LINK_GRAMMAR for c in rest)


def _discord_unescape(text: str) -> str:
    """*text* as Discord shows it: a backslash before ASCII punctuation is dropped."""
    out: list[str] = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and text[i + 1 : i + 2] in _ASCII_PUNCTUATION:
            i += 1
        out.append(text[i])
        i += 1
    return "".join(out)


class _Pass:
    def __init__(self, platform: Platform, limits: Limits) -> None:
        self.platform = platform
        self.caps = _CAPABILITIES[platform]
        self.limits = limits
        self.issues: list[Issue] = []
        self.refused = False

    def issue(
        self,
        path: str,
        code: str,
        message: str,
        limit: int | None = None,
        actual: int | None = None,
        *,
        refuse: bool = True,
    ) -> None:
        self.issues.append(Issue(path, code, limit, actual, message))
        if refuse:
            self.refused = True
        else:
            logger.info(
                "card field sent over its cap: %s %s limit=%s actual=%s", path, code, limit, actual
            )

    def fit(self, text: str, cap: int, fit: Fit, path: str) -> str:
        if len(text) > cap:
            if fit.mode == "keep":
                self.issue(path, "too_long", "Sent as given.", cap, len(text), refuse=False)
            else:
                self.issue(path, "too_long", f"Keep this to {cap} characters.", cap, len(text))
        return text

    def count(self, n: int, cap: int, path: str, what: str) -> None:
        if not n:
            self.issue(path, "empty", f"Needs at least one of its {what}.")
        elif n > cap:
            self.issue(path, "too_many", f"Use at most {cap} {what}.", cap, n)

    def shown(self, text: str, path: str) -> str:
        """*text* redacted and defused; refused when it then shows nothing."""
        out = display_safe_for(text, self.caps, redactor=redact_via_context)
        if not out.replace("\u200b", "").strip():
            self.issue(path, "empty", "This text shows nothing.")
        return out

    def emit(self, text: str, path: str, *, markup: bool) -> str:
        """The last check on every string placed in a payload, in the form it
        ships: redaction must find nothing left in what the reader sees.

        Whatever this finds was made after redaction (the escape, the bold
        translation), so the string is refused rather than shown. ``markup``
        strings are read as the platform shows them: Slack's three entities
        decoded, Discord's backslash escapes dropped.
        """
        if not markup:
            reading = text
        elif self.platform is Platform.DISCORD:
            reading = _discord_unescape(text)
        else:
            reading = _unescape(text)
        if display_safe_for(reading, _NO_MENTIONS, redactor=redact_via_context) != reading:
            self.issue(path, "unredacted", "This text shows a credential.")
        return text

    def ident(self, value: Any, path: str, cap: int, fit: Fit, *, required: bool) -> str:
        """Routing data the gateway owns: never shown, redacted or cut."""
        if not isinstance(value, str):
            self.issue(path, "bad_type", "This must be text.")
            return ""
        if required and not value:
            self.issue(path, "empty", "This id is required.")
        return self.fit(value, cap, fit, path)

    def mrkdwn(self, text: Any, path: str, cap: int) -> dict[str, Any]:
        """*text* as a Slack ``mrkdwn`` text object, fitted to *cap*; a literal
        text as a ``plain_text`` one, which Slack shows as written."""
        if not isinstance(text, Text) or not isinstance(text.fit, Fit):
            self.issue(path, "bad_type", "This must be a Text.")
            return {"type": "mrkdwn", "text": ""}
        if not isinstance(text.runs, tuple) or not all(
            isinstance(r, (str, Link)) for r in text.runs
        ):
            self.issue(path, "bad_type", "A Text's runs are strings and links.")
            return {"type": "mrkdwn", "text": ""}
        if text.literal:
            joined = self.literal(text, path)
            out = self.emit(self.fit(joined, cap, text.fit, path), path, markup=False)
            return {"type": "plain_text", "text": out, "emoji": False}
        if not any(isinstance(r, Link) for r in text.runs):
            joined = "".join(r for r in text.runs if isinstance(r, str))
            safe = _slack_bold(_escape(self.shown(joined, path)))
        else:
            safe = self.linked(text.runs, path)
        out = self.emit(self.fit(safe, cap, text.fit, path), path, markup=True)
        return {"type": "mrkdwn", "text": out}

    def literal(self, text: Text, path: str) -> str:
        """A literal *text*'s runs joined, redacted and defused; it holds no link."""
        if any(isinstance(r, Link) for r in text.runs):
            self.issue(path, "bad_type", "A literal Text holds no link.")
            return ""
        return self.shown("".join(r for r in text.runs if isinstance(r, str)), path)

    def linked(self, runs: tuple[str | Link, ...], path: str) -> str:
        """*runs* with links: each stretch of strings redacted as one, each link as
        Slack's ``<url|label>``. A stretch of only spaces between links is kept."""
        out: list[str] = []
        stretch: list[str] = []

        def flush() -> None:
            joined = "".join(stretch)
            stretch.clear()
            if joined.strip():
                out.append(_slack_bold(_escape(self.shown(joined, path))))
            elif joined:
                out.append(joined)

        for run in runs:
            if isinstance(run, str):
                stretch.append(run)
                continue
            flush()
            label = _escape(self.shown(run.label, path)).replace("|", "\u2223")
            out.append(f"<{run.url.replace('&', '&amp;')}|{label}>")
        flush()
        return "".join(out)


def _slack_button(p: _Pass, b: Any, path: str) -> dict[str, Any]:
    if not isinstance(b, Button) or not isinstance(b.fit, Fit):
        p.issue(path, "bad_type", "This must be a Button.")
        return {}
    lim = p.limits
    if b.style not in _BUTTON_STYLES:
        p.issue(f"{path}.style", "bad_type", "Style is default or danger.")
    if not isinstance(b.label, str):
        p.issue(f"{path}.label", "bad_type", "This must be text.")
        label = ""
    else:
        label = p.fit(p.shown(b.label, f"{path}.label"), lim.button_label, b.fit, f"{path}.label")
    out: dict[str, Any] = {
        "type": "button",
        "action_id": p.ident(b.action_id, f"{path}.action_id", lim.action_id, b.fit, required=True),
        "text": {"type": "plain_text", "text": p.emit(label, f"{path}.label", markup=False)},
    }
    if b.value is not None:
        out["value"] = p.ident(b.value, f"{path}.value", lim.button_value, b.fit, required=False)
    if b.style != "default":
        out["style"] = b.style
    if b.confirm is not None:
        out["confirm"] = _slack_confirm(p, b, f"{path}.confirm")
    return out


def _slack_confirm(p: _Pass, b: Button, path: str) -> dict[str, Any]:
    """*b*'s confirm as Slack's confirmation dialog: four plain texts, its confirm
    button red when *b* is."""
    c = b.confirm
    if not isinstance(c, Confirm):
        p.issue(path, "bad_type", "This must be a Confirm.")
        return {}
    lim = p.limits
    out: dict[str, Any] = {}
    for part, cap in (
        ("title", lim.confirm_title),
        ("text", lim.confirm_text),
        ("confirm", lim.confirm_button),
        ("deny", lim.confirm_button),
    ):
        value, where = getattr(c, part), f"{path}.{part}"
        if not isinstance(value, str):
            p.issue(where, "bad_type", "This must be text.")
            shown = ""
        else:
            shown = p.fit(p.shown(value, where), cap, b.fit, where)
        out[part] = {"type": "plain_text", "text": p.emit(shown, where, markup=False)}
    if b.style == "danger":
        out["style"] = "danger"
    return out


def _slack_block(p: _Pass, block: Any, path: str) -> dict[str, Any]:
    lim = p.limits
    if isinstance(block, Section):
        return {"type": "section", "text": p.mrkdwn(block.text, f"{path}.text", lim.section_text)}
    if isinstance(block, Context):
        p.count(len(block.items), lim.context_items, f"{path}.items", "context items")
        return {
            "type": "context",
            "elements": [
                p.mrkdwn(t, f"{path}.items[{i}]", lim.section_text)
                for i, t in enumerate(block.items)
            ],
        }
    if isinstance(block, Actions) and isinstance(block.fit, Fit):
        p.count(len(block.buttons), lim.buttons, f"{path}.buttons", "buttons")
        out: dict[str, Any] = {"type": "actions"}
        if block.id:
            out["block_id"] = p.ident(
                block.id, f"{path}.id", lim.block_id, block.fit, required=False
            )
        out["elements"] = [
            _slack_button(p, b, f"{path}.buttons[{i}]") for i, b in enumerate(block.buttons)
        ]
        return out
    p.issue(path, "bad_type", "Not a block this card can show.")
    return {}


def _discord_text(p: _Pass, text: Any, path: str, cap: int) -> str:
    """*text* as Discord markdown, fitted to *cap*."""
    if not isinstance(text, Text) or not isinstance(text.fit, Fit):
        p.issue(path, "bad_type", "This must be a Text.")
        return ""
    if not isinstance(text.runs, tuple) or not all(isinstance(r, (str, Link)) for r in text.runs):
        p.issue(path, "bad_type", "A Text's runs are strings and links.")
        return ""
    if text.literal:
        joined = _discord_markdown(p.literal(text, path), bold=False)
        return p.emit(p.fit(joined, cap, text.fit, path), path, markup=True)
    out: list[str] = []
    stretch: list[str] = []

    def flush() -> None:
        joined = "".join(stretch)
        stretch.clear()
        if joined.strip():
            out.append(_discord_markdown(p.shown(joined, path)))
        elif joined:
            out.append(joined)

    for run in text.runs:
        if isinstance(run, str):
            stretch.append(run)
            continue
        flush()
        if not _discord_link_url_ok(run.url):
            p.issue(path, "bad_link", "This link cannot be written as a Discord link.")
            continue
        label = _discord_markdown(p.shown(run.label, path).replace("\n", " "))
        out.append(f"[{label}]({run.url})")
    flush()
    return p.emit(p.fit("".join(out), cap, text.fit, path), path, markup=True)


def _discord_button(p: _Pass, b: Any, path: str) -> dict[str, Any]:
    if not isinstance(b, Button) or not isinstance(b.fit, Fit):
        p.issue(path, "bad_type", "This must be a Button.")
        return {}
    lim = p.limits
    if b.style not in _DISCORD_STYLE:
        p.issue(f"{path}.style", "bad_type", "Style is default or danger.")
    if b.confirm is not None and not isinstance(b.confirm, Confirm):
        p.issue(f"{path}.confirm", "bad_type", "This must be a Confirm.")
    if not isinstance(b.label, str):
        p.issue(f"{path}.label", "bad_type", "This must be text.")
        label = ""
    else:
        label = p.fit(p.shown(b.label, f"{path}.label"), lim.button_label, b.fit, f"{path}.label")
    return {
        "type": _DISCORD_BUTTON,
        "style": _DISCORD_STYLE.get(b.style, _DISCORD_STYLE["default"]),
        "label": p.emit(label, f"{path}.label", markup=False),
        "custom_id": p.ident(b.action_id, f"{path}.action_id", lim.action_id, b.fit, required=True),
    }


def _discord(p: _Pass, spec: Card) -> Rendered:
    lim = p.limits
    parts: list[str] = []
    rows: list[dict[str, Any]] = []
    buttons = 0
    for i, block in enumerate(spec.body):
        path = f"body[{i}]"
        if isinstance(block, Section):
            parts.append(_discord_text(p, block.text, f"{path}.text", lim.section_text))
        elif isinstance(block, Context):
            p.count(len(block.items), lim.context_items, f"{path}.items", "context items")
            line = " \u00b7 ".join(
                _discord_text(p, t, f"{path}.items[{n}]", lim.section_text)
                for n, t in enumerate(block.items)
            )
            parts.append("\n".join(f"-# {piece}" for piece in line.split("\n")))
        elif isinstance(block, Actions) and isinstance(block.fit, Fit):
            p.count(len(block.buttons), lim.buttons, f"{path}.buttons", "buttons")
            shown = [
                _discord_button(p, b, f"{path}.buttons[{n}]") for n, b in enumerate(block.buttons)
            ]
            buttons += len(shown)
            per_row = max(1, lim.row_buttons)
            for start in range(0, len(shown), per_row):
                row = shown[start : start + per_row]
                rows.append({"type": _DISCORD_ACTION_ROW, "components": row})
        else:
            p.issue(path, "bad_type", "Not a block this card can show.")
    if buttons > lim.buttons:
        p.issue("body", "too_many", f"Use at most {lim.buttons} buttons.", lim.buttons, buttons)
    if len(rows) > lim.rows:
        p.issue("body", "too_many", f"Use at most {lim.rows} button rows.", lim.rows, len(rows))
    content = "\n\n".join(part for part in parts if part)
    if not content:
        p.issue("content", "empty", "This card shows nothing.")
    content = p.fit(content, lim.content, Fit.REFUSE, "content")
    return Rendered(content=content, components=rows)


def render(spec: Card, platform: Platform, limits: Limits | None = None) -> Rendered:
    """Render *spec* for *platform*. Raises :class:`CardError` and returns nothing
    when any check fails under ``Fit.REFUSE``."""
    if not isinstance(spec, Card) or not isinstance(spec.body, tuple):
        raise CardError([Issue("card", "bad_type", None, None, "This must be a Card.")])
    lim = limits or _DEFAULT_LIMITS[platform]
    p = _Pass(platform, lim)
    p.count(len(spec.body), lim.blocks, "body", "blocks")
    if platform is Platform.DISCORD:
        out = _discord(p, spec)
    else:
        out = Rendered(blocks=[_slack_block(p, b, f"body[{i}]") for i, b in enumerate(spec.body)])
    if p.refused:
        raise CardError(list(p.issues))
    return out
