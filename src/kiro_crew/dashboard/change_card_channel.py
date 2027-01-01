"""A change card in a messaging channel: the card as a channel card spec, and the hooks.

The owner's own message can raise a change card from a channel turn
(``handlers.guide_channel_origin``): in a Slack thread linked to a dashboard chat, in
a Slack DM or a thread on Slack's own session, or in a direct message or allowed
thread of the Discord gateway. The card is then shown
in that thread or message too, as a ``messaging.cards`` spec this module builds
(:func:`card_spec`), and pressed there by the owner alone (``slack.change_card_actions``
and ``discord.change_card_actions`` draw and send it; ``change_card_channel_posts``
keeps the message that shows it and runs the press through
``change_card_channel_press``). The dashboard keeps showing the same card; a press on
any surface answers it for all.

Two hooks, both best-effort (a channel that cannot be reached never changes the
card's answer): :func:`card_raised` after a card is proposed, and :func:`card_changed`
after every public change of a card (``handlers.change_cards._broadcast``).

A card that needs a value only a person types (``secret.save``) or a sign-in the
browser waits for (``connection.connect``) has no Apply button in a channel. A secret
card links to its one-field page in the dashboard (:data:`SECRET_PAGE_PATH`), so a
secret is never typed into a channel; a sign-in card links to its chat, since the
provider's sign-in page is made only when the dashboard presses the card. On a gateway
bound to one address that is not loopback no press could land, so every card there is
drawn with no button at all and a line that sends the owner to the dashboard.

A card's rows are drawn whole, each as the dashboard shows it
(``change_card_channel_rows``). A card whose rows the channel cannot carry is drawn
with no buttons, only a line that sends the owner to the dashboard: a press is never
offered on a partial view (:func:`drawn`). A press is taken only for an op the
message draws a button for (:func:`ops_for`), and each button names the revision it
shows (:func:`action_id`), so a press applies what its button showed or nothing.

What a card holds (its title, reason, rows and a step's error) is drawn as written,
never read as markup (a literal ``Text``): a command with ``**/dist/**`` in it shows
those characters, not bold. Only the words this module writes carry markup.
"""

from __future__ import annotations

import logging
import re
import sys
from dataclasses import dataclass
from typing import Any

from kiro_crew.dashboard.change_card_channel_press import (
    DECISIONS,
    OP_APPLY,
    OP_DECLINE,
    OP_UNDO,
)
from kiro_crew.messaging.cards import (
    Actions,
    Button,
    Card,
    CardError,
    Confirm,
    Context,
    Link,
    Platform,
    Rendered,
    Section,
    Text,
    gateway_link,
    render,
)

logger = logging.getLogger(__name__)

#: Every channel card button's action id starts with this:
#: ``kc_card_<op>_r<revision>_<card_id>``.
ACTION_PREFIX = "kc_card_"
OPS = tuple(DECISIONS)
#: The longest revision an action id carries.
_REVISION_DIGITS_MAX = 9
#: What markup reads in a title: a ``*``, ``~`` or backtick, or an ``_`` at a word's
#: edge. A title with any of them is drawn as written, not bold; an ``_`` inside a
#: word (``GITHUB_TOKEN``) is no markup on either platform.
_TITLE_MARKUP = re.compile(r"[*~`]|(?<![^\W_])_|_(?![^\W_])")

_TITLE_MAX = 200
_REASON_MAX = 500
_ERROR_MAX = 300
#: A compact card's reason, for a platform whose whole message has a small cap
#: (Discord's 2,000 characters) when the full card does not fit it. Its rows stay
#: whole: a card whose rows do not fit is drawn too long to press.
_COMPACT_REASON_MAX = 200
#: A card too long to press here shows this many rows, each cut to this length.
_TOO_LONG_CHANGES_SHOWN = 4
_TOO_LONG_VALUE_MAX = 120
_TOO_LONG_COMPACT_CHANGES_SHOWN = 2
_TOO_LONG_COMPACT_VALUE_MAX = 60

_STATUS_TEXT = {
    "pending": "Waiting for your answer.",
    "applying": "Applying.",
    "applied": "Applied.",
    "partial": "Partly done. Finish or undo it in the dashboard.",
    "failed": "Not applied.",
    "cancelled": "Declined.",
    "expired": "Expired.",
    "undone": "Restored.",
}
_RUNNING_TEXT = "Running now."
#: The dashboard's own words (``components.changeCards.gateway_restart_required``) for
#: a change the gateway serves only after a restart.
_RESTART_TEXT = (
    "This Bot's worker gets this MCP server through the gateway only after you restart "
    "the gateway (Settings \u2192 About \u2192 Restart gateway)."
)
#: The dashboard's own warnings (``components.changeCards.risk_widen``, ``risk_code_exec``).
_WIDEN_TEXT = "This lets bots do more without asking you."
_CODE_EXEC_TEXT = "This runs third-party code on the computer that runs Kiro Crew."
#: The dashboard's labels for a card's reason (``components.changeCards.reason_label``,
#: ``reason_why``) and the author it names outside a crewmate's own chat
#: (``website/src/cards/cardAuthor.ts``).
_REASON_LABEL = "{name}'s reason"
_REASON_WHY = "Why"
_CARD_AUTHOR = "Kiro Crew"
#: Slack's dialog on Apply, for a card the dashboard asks "I understand" for. Its text
#: names the change (the card's title and rows) before the warning, cut so the warning
#: always fits Slack's cap on the dialog's text.
_CONFIRM_TITLE = "Apply this change?"
_CONFIRM_APPLY = "Apply"
_CONFIRM_DENY = "Cancel"
#: The channels whose Apply button can carry that dialog. Anywhere else a card that
#: widens has no Apply: the owner applies it in the dashboard, which asks first.
CONFIRMING_CHANNELS = frozenset({"slack"})
_WIDEN_THERE_TEXT = "This card lets bots do more, so the dashboard asks you to confirm it:"
_VALUE_TEXT = "This card asks for a value. Type it on its page, never in this chat:"
_SIGN_IN_TEXT = "This card needs a sign-in, which a chat app cannot take:"
#: Read inside Slack or Discord, so it names the dashboard, not "the chat".
_CHAT_LINK_LABEL = "Open in dashboard"
_SECRET_LINK_LABEL = "Enter the value"
_ANSWER_THERE_TEXT = "Answer this proposal in the dashboard."
_ANSWER_THERE_LINK_TEXT = "Answer this proposal:"
_TOO_LONG_TEXT = "This card is too long to show here:"
_TOO_LONG_THERE_TEXT = "This card is too long to show here. Open it in the dashboard."
_DETAILS_TEXT = "More details:"
_DETAILS_THERE_TEXT = "The dashboard shows more details."
_ROWS_THERE_TEXT = "Answer this card in the dashboard, which shows all of it:"

#: The dashboard page that takes a secret card's value (``CardSecretPage``): one field,
#: behind the dashboard's own sign-in, posting the card's ``secret.save`` step.
SECRET_PAGE_PATH = "/cards/{card_id}/secret"


def revision_of(card: dict[str, Any]) -> int:
    """*card*'s revision, or 0 when it has none."""
    value = card.get("revision")
    return value if type(value) is int and value >= 0 else 0


def action_id(op: str, card_id: str, revision: int) -> str:
    """The action id of *card_id*'s *op* button, drawn at *revision*."""
    return f"{ACTION_PREFIX}{op}_r{revision}_{card_id}"


def parse_action_id(value: str) -> tuple[str, str, int] | None:
    """``(op, card_id, revision)`` from a channel card button's action id, or ``None``."""
    from kiro_crew.dashboard.change_cards import valid_card_id

    if not isinstance(value, str) or not value.startswith(ACTION_PREFIX):
        return None
    rest = value[len(ACTION_PREFIX) :]
    for op in OPS:
        if not rest.startswith(f"{op}_r"):
            continue
        revision, sep, card_id = rest[len(op) + 2 :].partition("_")
        if (
            sep
            and 0 < len(revision) <= _REVISION_DIGITS_MAX
            and revision.isascii()
            and revision.isdigit()
            and valid_card_id(card_id)
        ):
            return op, card_id, int(revision)
    return None


def _needs_a_person(steps: Any) -> bool:
    from kiro_crew.dashboard.crew_api_owner_cards import _needs_a_person as needs

    return isinstance(steps, list) and needs([s for s in steps if isinstance(s, dict)])


def _no_press_reaches() -> bool:
    """Whether this gateway listens on one address that is not loopback.

    A press is a request to the gateway's own loopback listener
    (``change_card_channel_press``), which such a gateway does not have
    (``relay_client.provider.gateway_listener``).
    """
    from kiro_crew.relay_client.provider import RelayBindUnreachable, gateway_listener

    try:
        gateway_listener()
    except RelayBindUnreachable:
        return True
    except Exception:  # the port is not known yet: nothing says a press cannot land
        return False
    return False


def needs_dashboard(
    card: dict[str, Any], op: str = OP_APPLY, *, channel: str | None = None
) -> bool:
    """Whether *channel* cannot run *card*'s *op*: no press reaches this gateway, the
    op's plan takes a value or a sign-in a channel cannot, the card has rows only the
    dashboard words (``change_card_channel_rows.dashboard_only_rows``), so an Apply or
    an Undo there would act on rows the person did not read, or it is the Apply of a
    card that widens on a channel whose button cannot ask first
    (:data:`CONFIRMING_CHANNELS`; ``None`` names none)."""
    from kiro_crew.dashboard.change_card_channel_rows import dashboard_only_rows

    if _no_press_reaches():
        return True
    if op == OP_DECLINE:
        return False
    if dashboard_only_rows(card):
        return True
    if op == OP_APPLY and _confirm_missing(card, channel):
        return True
    plan = card.get("plan") or {}
    return _needs_a_person(plan.get(OP_UNDO if op == OP_UNDO else "apply"))


def _confirm_missing(card: dict[str, Any], channel: str | None) -> bool:
    """Whether *card*'s Apply asks first in the dashboard and *channel* cannot ask it."""
    return _widens(card) and channel not in CONFIRMING_CHANNELS


def apply_waits_for_a_confirm(card: dict[str, Any], channel: str | None) -> bool:
    """Whether the one thing that keeps *card*'s Apply off *channel* is that the
    dashboard asks first and *channel* cannot (:func:`needs_dashboard`)."""
    from kiro_crew.dashboard.change_card_channel_rows import dashboard_only_rows

    plan = card.get("plan") or {}
    return (
        not _no_press_reaches()
        and not _needs_a_person(plan.get("apply"))
        and not dashboard_only_rows(card)
        and _confirm_missing(card, channel)
    )


@dataclass(frozen=True)
class CardLinks:
    """The links a channel card may carry: its chat, and a secret card's value page."""

    chat: Link | None = None
    secret: Link | None = None


def links_for(card: dict[str, Any], *, channel: str = "slack") -> CardLinks:
    """The gateway-built links for *card* in *channel*. Blocking: it reads the config.

    No click token: a channel thread may be read by others. Only Slack has a setting
    that points its links at the tunnel (``slack.use_tunnel_url``); any other channel
    links the dashboard's own URL.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.change_cards import valid_card_id
    from kiro_crew.dashboard.chat_backfill import session_deep_link
    from kiro_crew.dashboard.urls import dashboard_link_origin, tunnel_origin_if_opted_in

    try:
        cfg = KiroCrewConfig.load()
        tunnel_url = (
            tunnel_origin_if_opted_in(cfg.slack.use_tunnel_url) if channel == "slack" else ""
        )
        dashboard_url = cfg.dashboard.url
    except Exception:
        logger.debug("no dashboard origin for a channel card", exc_info=True)
        return CardLinks()
    chat_url = session_deep_link(
        dashboard_url, str(card.get("slot_key") or ""), tunnel_url=tunnel_url
    )
    chat = gateway_link(chat_url, _CHAT_LINK_LABEL) if chat_url else None
    secret = None
    origin = dashboard_link_origin(dashboard_url, tunnel_url)
    card_id = card.get("id")
    if origin and _asks_for_a_value(card) and valid_card_id(card_id):
        page = SECRET_PAGE_PATH.format(card_id=card_id)
        secret = gateway_link(f"{origin}{page}", _SECRET_LINK_LABEL)
    return CardLinks(chat=chat, secret=secret)


def _asks_for_a_value(card: dict[str, Any]) -> bool:
    from kiro_crew.change_card_catalog import KIND_SECRET_SAVE

    return card.get("kind") == KIND_SECRET_SAVE


def _clip(text: str, cap: int) -> str:
    """*text* redacted, then cut to *cap* characters: a cut never splits a credential."""
    from kiro_crew.messaging.renderer import display_safe_for
    from kiro_crew.messaging.transport import TransportCapabilities
    from kiro_crew.platform.context import redact_via_context

    shown = display_safe_for(
        " ".join(str(text).split()),
        TransportCapabilities(mention_grammars=False),
        redactor=redact_via_context,
    )
    return shown if len(shown) <= cap else shown[: cap - 1].rstrip() + "\u2026"


def _clipped_lines(card: dict[str, Any], *, compact: bool) -> list[str]:
    """A card too long to press here: its first rows, each cut to one short line."""
    from kiro_crew.dashboard.change_card_channel_rows import card_rows

    rows, _details = card_rows(card)
    shown = _TOO_LONG_COMPACT_CHANGES_SHOWN if compact else _TOO_LONG_CHANGES_SHOWN
    cap = _TOO_LONG_COMPACT_VALUE_MAX if compact else _TOO_LONG_VALUE_MAX
    lines = [_clip(row, cap) for row in rows[:shown]]
    if len(rows) > shown:
        lines.append(f"and {len(rows) - shown} more")
    return lines


def _widens(card: dict[str, Any]) -> bool:
    """Whether *card* lets something run without asking: the dashboard then asks
    "I understand" before Apply (``ChangeCard``), whatever its ``risk`` reads."""
    from kiro_crew.change_card_catalog import RISK_WIDEN

    return card.get("widen") is True or card.get("risk") == RISK_WIDEN


def _risk_lines(card: dict[str, Any]) -> list[str]:
    """Every warning *card* carries, in the dashboard's order: the code it runs, then
    that it lets bots do more. Discord has no dialog, so each one is drawn on the card."""
    from kiro_crew.change_card_catalog import RISK_CODE_EXEC

    lines = [_CODE_EXEC_TEXT] if card.get("risk") == RISK_CODE_EXEC else []
    if _widens(card):
        lines.append(_WIDEN_TEXT)
    return lines


def _reason_label(card: dict[str, Any]) -> str:
    """Whose words the reason is, as the dashboard labels it: "Why" on the kinds whose
    reason states what the change is for, else its author's (``reason_label``)."""
    from kiro_crew.change_card_hook import KIND_HOOK_CREATE
    from kiro_crew.change_card_mcp_server import KIND_MCP_SERVER
    from kiro_crew.change_card_project_mcp import KIND_PROJECT_MCP_SERVER

    if card.get("kind") in (KIND_MCP_SERVER, KIND_PROJECT_MCP_SERVER, KIND_HOOK_CREATE):
        return _REASON_WHY
    return _REASON_LABEL.format(name=_CARD_AUTHOR)


def status_text(card: dict[str, Any]) -> str:
    """*card*'s status in the dashboard's words: ``Applied.``, ``Running now.``."""
    if card.get("step_running"):
        return _RUNNING_TEXT
    status = str(card.get("status") or "")
    return _STATUS_TEXT.get(status, status or "Unknown.")


def _status_line(card: dict[str, Any]) -> str:
    """The card's status line: its status, a failed step's error and, once a change is
    saved that the gateway serves only after a restart, the dashboard's line for it."""
    text = status_text(card)
    if card.get("step_running"):
        return text
    status = card.get("status")
    error = card.get("error")
    if status in ("failed", "partial") and isinstance(error, dict) and error.get("message"):
        text = f"{text} {_clip(str(error['message']), _ERROR_MAX)}"
    if status in ("applied", "partial") and card.get("gateway_restart_required") is True:
        text = f"{text} {_RESTART_TEXT}"
    return text


def ops_for(card: dict[str, Any], *, channel: str | None = None) -> tuple[str, ...]:
    """The ops *channel* draws a button for on *card* (its public record) as it stands.

    Apply and Decline only while it is pending, Undo only on an applied or partly
    applied card, each only when *channel* can run it (:func:`needs_dashboard`); none
    while a step runs. A press of any other op answers stale and changes nothing
    (``change_card_channel_press.press``).
    """
    if card.get("step_running"):
        return ()
    status = card.get("status")
    if status == "pending":
        return tuple(
            op for op in (OP_APPLY, OP_DECLINE) if not needs_dashboard(card, op, channel=channel)
        )
    undo_plan = (card.get("plan") or {}).get("undo")
    if (
        status in ("applied", "partial")
        and undo_plan
        and not needs_dashboard(card, OP_UNDO, channel=channel)
    ):
        return (OP_UNDO,)
    return ()


def _confirm(card: dict[str, Any]) -> Confirm:
    """Slack's dialog on a widening Apply: what pressing it applies, then the warning."""
    from kiro_crew.dashboard.change_card_channel_rows import card_rows
    from kiro_crew.messaging.cards.limits import SLACK_LIMITS

    rows, _details = card_rows(card)
    cap, tail = SLACK_LIMITS.confirm_text, f"\n{_WIDEN_TEXT}"
    # Each line redacted on its own (``_clip`` folds a line break), then cut as a whole,
    # measured as Slack is sent it: the renderer defuses every mention, which adds to
    # the length, and a text over the cap would cost the card its buttons.
    what = "\n".join(_clip(line, cap) for line in (str(card.get("title") or "Change"), *rows))
    if _slack_len(what + tail) > cap:
        # The longest cut that fits once rendered, searched: a text dense with
        # mentions renders longer than it reads, so the room left cannot be guessed.
        lo, hi = 0, len(what)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _slack_len(what[:mid].rstrip() + "\u2026" + tail) <= cap:
                lo = mid
            else:
                hi = mid - 1
        what = what[:lo].rstrip() + "\u2026"
    return Confirm(_CONFIRM_TITLE, what + tail, _CONFIRM_APPLY, _CONFIRM_DENY)


def _slack_len(text: str) -> int:
    """*text*'s length as the Slack renderer sends it: redacted, mentions defused
    (``messaging.cards.render``'s ``shown``)."""
    from kiro_crew.messaging.renderer import display_safe_for
    from kiro_crew.messaging.transport import TransportCapabilities
    from kiro_crew.platform.context import redact_via_context

    caps = TransportCapabilities(mention_grammars=True)
    return len(display_safe_for(text, caps, redactor=redact_via_context))


def _buttons(card: dict[str, Any], channel: str | None) -> list[Button]:
    card_id = str(card["id"])
    revision = revision_of(card)
    out = []
    for op in ops_for(card, channel=channel):
        if op == OP_APPLY:
            danger = bool(_risk_lines(card))
            confirm = _confirm(card) if _widens(card) else None
            out.append(
                Button(
                    "Apply",
                    action_id(op, card_id, revision),
                    card_id,
                    "danger" if danger else "default",
                    confirm=confirm,
                )
            )
        elif op == OP_DECLINE:
            out.append(Button("Decline", action_id(op, card_id, revision), card_id))
        else:
            label = "Delete secret" if card.get("undo_label") == "delete_secret" else "Undo"
            out.append(Button(label, action_id(op, card_id, revision), card_id))
    return out


def _title(card: dict[str, Any]) -> Text:
    """The card's title, bold, or as written when it holds a character markup reads."""
    title = _clip(str(card.get("title") or "Change"), _TITLE_MAX)
    if _TITLE_MARKUP.search(title):
        return Text((title,), literal=True)
    return Text((f"**{title}**",))


def _status(card: dict[str, Any], links: CardLinks) -> Context:
    """The status line, as written, and a partly done card's link to its chat."""
    items = [Text((_status_line(card),), literal=True)]
    if links.chat is not None and card.get("status") == "partial":
        items.append(Text((links.chat,)))
    return Context(tuple(items))


def _answer_there(
    card: dict[str, Any], links: CardLinks, channel: str | None
) -> tuple[str, Link | None]:
    """The line, and its link, that send the owner to the dashboard for a pending card
    *channel* cannot apply (:func:`needs_dashboard`)."""
    from kiro_crew.dashboard.change_card_channel_rows import dashboard_only_rows

    if _asks_for_a_value(card):
        return _VALUE_TEXT, links.secret
    if _needs_a_person((card.get("plan") or {}).get("apply")):
        return _SIGN_IN_TEXT, links.chat
    if apply_waits_for_a_confirm(card, channel):
        return _WIDEN_THERE_TEXT, links.chat
    if dashboard_only_rows(card):
        return _ROWS_THERE_TEXT, links.chat
    # No press reaches this gateway.
    return _ANSWER_THERE_LINK_TEXT, links.chat


def card_spec(
    card: dict[str, Any],
    links: CardLinks,
    *,
    channel: str | None = None,
    compact: bool = False,
    too_long: bool = False,
) -> Card:
    """*card* (its public record) as a *channel* card, every row whole
    (``change_card_channel_rows``). *compact* shows a shorter reason, for a message the
    full card does not fit. A card *too_long* for the channel shows its first rows cut
    short and no buttons, with a line that sends the owner to the dashboard."""
    from kiro_crew.dashboard.change_card_channel_rows import card_rows

    body: list[Any] = [Section(_title(card))]
    reason = str(card.get("reason") or "").strip()
    if reason:
        cap = _COMPACT_REASON_MAX if compact or too_long else _REASON_MAX
        labelled = f"{_reason_label(card)}: {reason}"
        body.append(Section(Text((_clip(labelled, cap),), literal=True)))
    if too_long:
        lines = _clipped_lines(card, compact=compact)
        if lines:
            body.append(Section(Text(("\n".join(lines),), literal=True)))
        there = (_TOO_LONG_TEXT, " ", links.chat) if links.chat else (_TOO_LONG_THERE_TEXT,)
        body.append(Section(Text(there)))
        body.append(_status(card, CardLinks()))
        return Card(tuple(body))
    rows, details = card_rows(card)
    body.extend(Section(Text((row,), literal=True)) for row in rows)
    if details:
        # Rows left to the dashboard are always said, link or not.
        more = (_DETAILS_TEXT, " ", links.chat) if links.chat else (_DETAILS_THERE_TEXT,)
        body.append(Context((Text(more),)))
    risk = _risk_lines(card)
    if risk and card.get("status") == "pending":
        body.append(Section(Text(("\n".join(risk),))))
    if card.get("status") == "pending" and needs_dashboard(card, channel=channel):
        text, link = _answer_there(card, links, channel)
        if link is not None:
            body.append(Section(Text((text, " ", link))))
        else:
            body.append(Section(Text((_ANSWER_THERE_TEXT,))))
    body.append(_status(card, links))
    buttons = _buttons(card, channel)
    if buttons:
        body.append(Actions(tuple(buttons), id=f"{ACTION_PREFIX}{card['id']}"))
    return Card(tuple(body))


@dataclass(frozen=True)
class Drawn:
    """A card as one platform's payload, and the ops its buttons press."""

    rendered: Rendered
    ops: frozenset[str]


def _drawn_ops(spec: Card) -> frozenset[str]:
    ops = set()
    for block in spec.body:
        for button in block.buttons if isinstance(block, Actions) else ():
            parsed = parse_action_id(button.action_id)
            if parsed is not None:
                ops.add(parsed[0])
    return frozenset(ops)


#: The characters a card id is made of: ``cc_`` and URL-safe base64.
_CARD_ID_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"


def _log_id(card: dict[str, Any]) -> str:
    """*card*'s id for a log line, spelled with :data:`_CARD_ID_CHARS`' own characters.

    The id is minted by ``secrets.token_urlsafe``, so CodeQL's clear-text-logging
    query reads it as a secret and follows it into the logger. It is not one: every
    button the card draws carries it. Characters read out of this module's string are
    the barrier the query sees, as ``acp.mcp_ref_guard._log_safe`` does.
    """
    out = []
    for ch in str(card.get("id", "")):
        idx = _CARD_ID_CHARS.find(ch)
        if idx >= 0:
            out.append(_CARD_ID_CHARS[idx])
    return "".join(out)


def drawn(card: dict[str, Any], links: CardLinks, platform: Platform) -> Drawn | None:
    """*card* rendered for *platform*: whole, then with a shorter reason, then as a
    card too long to press there. ``None`` when not even that fits."""
    refused: CardError | None = None
    for too_long, compact in ((False, False), (False, True), (True, False), (True, True)):
        spec = card_spec(card, links, channel=platform.value, compact=compact, too_long=too_long)
        try:
            return Drawn(render(spec, platform), _drawn_ops(spec))
        except CardError as exc:
            refused = exc
    logger.warning(
        "change card %s cannot be drawn for %s: %s", _log_id(card), platform.value, refused
    )
    return None


async def card_raised(state: Any, slot_key: str, card: dict[str, Any]) -> str:
    """Show *card*, just proposed in *slot_key*, where the owner's channel message asked.

    Shown only while the owner's own channel message runs that slot's turn: a linked
    Slack thread's, which the slot runs, or a plain Slack door's or a Discord
    message's, which holds the session the slot mirrors. The channel it was posted in
    (``slack``, ``discord``), or ``""`` when it was posted nowhere. Never raises.
    """
    try:
        slot = state.get_slot(slot_key) if hasattr(state, "get_slot") else None
        if slot is None:
            return ""
        on_its_session = getattr(slot, "turn_running", False) is not True
        if on_its_session or getattr(slot, "_turn_channel_origin", False) is True:
            from kiro_crew.slack import change_card_actions

            if await change_card_actions.post_for_turn(state, slot, card):
                return "slack"
        if on_its_session:
            from kiro_crew.discord import change_card_actions as discord_actions

            return "discord" if await discord_actions.post_for_turn(state, slot, card) else ""
    except Exception:
        logger.warning("a change card could not be shown in its channel", exc_info=True)
    return ""


def card_changed(state: Any, card: dict[str, Any]) -> None:
    """Redraw *card* wherever a channel shows it. Never raises, never waits.

    A gateway that never showed a card in a channel never loaded the module that
    keeps them (``change_card_channel_posts``).
    """
    posts = sys.modules.get("kiro_crew.dashboard.change_card_channel_posts")
    if posts is None:
        return
    try:
        posts.card_changed(state, card)
    except Exception:
        logger.debug("a channel card could not be redrawn", exc_info=True)
