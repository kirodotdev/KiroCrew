"""In-session override of a command deny rule, decided on the dashboard approval card.

When the gate's ``deny-rules`` tier refuses a shell command in a session a person
is driving from the dashboard, the turn puts up an approval card instead of the
flat refusal: Allow once, Allow for this session, or Deny. The refusal follows the
chat's mode whoever made the call: the agent, one of its sub-agents, or one of the
chat's background turns (:func:`turn_follows_chat_mode`). Only the owner's own
dashboard click can send the two allow decisions (:data:`DENY_OVERRIDE_ACTIONS`,
checked by the slot approve route, or for a spawned sub-agent's card by the
coordinator decide route: ``child_deny_override``); any other answer to the card, including a
later trust or YOLO sweep, is read as a refusal (:func:`override_decision`). The
other way past the rule is the turn's own: when the chat's mode is above the rule's
scope stop (``security.deny_scope``; Approve for me only for the agent's own call on
the owner's own turn, Trust and a live YOLO for every call above), or the owner
already said yes to this kind of rule in the session (``session_approvals``), no card
is drawn and the call is allowed once
(``grant_answers.override_answered_by``, ``chat_turn/grant_override.py``). A rule held
for a person (``deny_scope.held_for_a_person``) shows its card on every call under
Trust and YOLO alike.

An allow does not approve the call by itself. The turn judges it again with the
rule's key waived (``HookManager.on_tool_call(..., deny_waivers=...)``), and the
transport floor judges it once more with the same keys, so any other rule the
command breaks still refuses, and every waiver used writes a ``deny_exception``
audit event or refuses. "Allow for this session" keeps the key on the slot in
memory (``_ChatSlot._deny_waivers``): it ends with the slot or a gateway restart
and never touches ``denied_commands.json``.

Never offered: for a rule a governance policy pins or the companion
``SecurityOverlay`` adds, for a self-guard rule (a self-protection floor, or any
self-protection or credential-exfiltration rule, see
``deny_waiver.deny_key_is_self_guard``), for any other gate tier, for an app-owned
slot, on a turn a Dashboard card, an app, a messaging channel or a Shared Crew
teammate sent, or for a command whose bytes are not verified. With
``agent.deny_override`` off nothing is offered,
no session override applies, and a card already showing cannot grant. Design:
``docs/request-for-change/rfc-deny-session-override.md``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import json
import logging
import re
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.dashboard import answering_mode, session_approvals
from kiro_crew.dashboard.source_providers.adf import _md_inline_code
from kiro_crew.security import deny_scope
from kiro_crew.security.denied_rules import _rule_id_for_pattern
from kiro_crew.security.deny_waiver import (
    deny_key_is_overlay,
    deny_key_is_pinned,
    deny_key_is_self_guard,
    deny_reason_key,
)
from kiro_crew.trust_patterns import extract_bash_command

logger = logging.getLogger(__name__)

#: The gate tier whose refusals a person may override.
DENY_OVERRIDE_TIER = "deny-rules"
#: Card decision: run this one call with the rule waived.
DENY_OVERRIDE_ONCE = "deny_override_once"
#: Card decision: waive the rule for this slot until it ends or the gateway restarts.
DENY_OVERRIDE_SESSION = "deny_override_session"
#: The decisions only an override card accepts, and only from the owner's dashboard.
DENY_OVERRIDE_ACTIONS = frozenset({DENY_OVERRIDE_ONCE, DENY_OVERRIDE_SESSION})
#: The permission-row field that marks a card as an override card.
DENY_OVERRIDE_META_KEY = "deny_override_rule"
#: Set on an override card whose rule key the card shows redacted: a YOLO sweep with
#: no exact key held for the card (:func:`override_card_stop`) maps the shown key back
#: to its rule (``deny_scope.rule_stops_now``, ``shown=True``) and leaves the card for
#: a person when it cannot.
DENY_OVERRIDE_KEY_SHOWN_AS = "deny_override_key_redacted"

#: The exact refusal key of each waiting override card, by the future its answer
#: settles: in memory only, as the card's own fields (shown, saved, served) carry the
#: key redacted, and it goes with the future.
_EXACT_KEYS: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()


def hold_exact_key(future: Any, key: str) -> None:
    """Keep refusal *key* with the override card that waits on *future*."""
    _EXACT_KEYS[future] = key


def override_card_stop(
    stop_of: Callable[..., str], future: Any, shown_key: str, *, shown: bool
) -> str:
    """The stop as saved now (*stop_of*, ``deny_scope.rule_stops_now``) of the rule that
    drew the override card waiting on *future*: read by the refusal key held for it
    (:func:`hold_exact_key`), else by the key the card shows (*shown_key*, mapped
    back to its rule when *shown*)."""
    exact = _EXACT_KEYS.get(future, "") if future is not None else ""
    return stop_of(exact) if exact else stop_of(shown_key, shown=shown)


def deny_override_key_fields(key: str, shown: str) -> dict[str, str]:
    """An override card's rule field for refusal *key*, shown as *shown* (redacted).

    Never empty. When the shown key differs from *key*,
    :data:`DENY_OVERRIDE_KEY_SHOWN_AS` is set too.
    """
    fields = {DENY_OVERRIDE_META_KEY: shown or "?"}
    if fields[DENY_OVERRIDE_META_KEY] != key:
        fields[DENY_OVERRIDE_KEY_SHOWN_AS] = "1"
    return fields


#: Slot origins (``SlotOrigin``) no person at the dashboard created: an app, a
#: cron job or the gateway itself. An untagged slot (``""``) and ``"user"`` remain.
_NOT_A_PERSON_ORIGINS = frozenset({"app", "cron", "system"})


@dataclass
class DenyOverrideOffer:
    """One override card's state, carried on the turn from the deny to the answer.

    ``key`` is the refusal key the card names; ``reason`` is the refusal text,
    already redacted for display; ``detail`` is a plain sentence on what the rule
    blocks (``deny_waiver.deny_key_description``), empty when none is known;
    ``scope`` is set from the answer (``"once"`` / ``"session"``) and empty until
    then. ``stop`` is the rule's scope stop (``deny_scope.rule_stop``), which
    decides which chat modes answer the card; YOLO, the tightest, until read.
    """

    key: str
    reason: str
    detail: str = ""
    scope: str = ""
    stop: str = deny_scope.STOP_YOLO


#: Rules whose prefix family would misdescribe them, read before the prefixes.
#: The S3 copy and S3 API upload rules send any local file off the machine, not
#: only keys. The rest get ``""``, the card's generic line, because no family line
#: fits: the SSM read rules only read a command's output, the SSM run rules run
#: commands on remote instances, and the export rules set keys rather than read
#: or send them. The bcdedit rule changes how Windows starts, which no family names.
_FAMILY_BY_RULE_ID: dict[str, str] = {
    "local-destructive-win-bcdedit-change": "",
    "credential-exfil-s3-cp": "file_upload",
    "credential-exfil-s3-mv": "file_upload",
    "credential-exfil-s3-sync": "file_upload",
    "aws-destructive-s3api-put-object": "file_upload",
    "aws-destructive-s3api-multipart-upload": "file_upload",
    "aws-destructive-ssm-get-command-invocation": "",
    "aws-destructive-ssm-list-command-invocations": "",
    "aws-destructive-ssm-send-command": "",
    "aws-destructive-ssm-start-session": "",
    "credential-exfil-export-aws-access": "",
    "credential-exfil-export-aws-secret": "",
}
#: Rule-id prefix -> the family an override card names in plain words. The card
#: shows one translated line per family (``components.denyOverride.family.*`` in
#: the dashboard catalog); the server sends only the family's slug. The first
#: matching prefix wins, so a narrower prefix sits above a wider one.
_FAMILY_BY_RULE_PREFIX: tuple[tuple[str, str], ...] = (
    ("git-publish-", "git_publish"),
    ("self-protection-", "self_protection"),
    ("sandbox-escape-", "sandbox_escape"),
    ("credential-exfil-", "credentials"),
    ("data-exfil-", "file_upload"),
    ("reverse-shell-", "remote_control"),
    ("aws-destructive-", "cloud"),
    ("iac-teardown-", "cloud"),
    ("local-destructive-rm-", "wipe"),
    ("local-destructive-mkfs", "wipe"),
    ("local-destructive-dd-", "wipe"),
    ("local-destructive-chmod-", "permissions"),
    ("local-destructive-chown-", "permissions"),
    ("local-destructive-git-reset-", "discard_changes"),
    ("local-destructive-win-icacls-", "permissions"),
    ("local-destructive-win-takeown-", "permissions"),
    ("local-destructive-win-", "wipe"),
    ("pipe-to-shell-", "download_run"),
    ("sql-", "database"),
)


def deny_key_family(key: str) -> str:
    """The plain-language family of the rule *key* names, or ``""`` when unknown.

    *key* is a rule id (a git-publish tag, a floor id) or a pattern, resolved to
    its built-in rule id. An operator rule, or any id no prefix covers, has no
    family; the card then shows its generic line.
    """
    if not key:
        return ""
    rule_id = _rule_id_for_pattern(key) or key
    if rule_id in _FAMILY_BY_RULE_ID:
        return _FAMILY_BY_RULE_ID[rule_id]
    for prefix, family in _FAMILY_BY_RULE_PREFIX:
        if rule_id.startswith(prefix):
            return family
    return ""


#: The longest rule name a transcript notice spells out. A built-in key is a rule
#: id and fits easily; an operator key is the rule's whole PATTERN, and a
#: shell-wrapper-aware pattern runs past 400 characters of regex. Past this much
#: the sentence holding it stops reading as a sentence, and the rest names nothing
#: a person reading the notice can act on -- the security settings page is where
#: the full body belongs.
_NOTE_LABEL_MAX = 72
_WHITESPACE_RUN_RE = re.compile(r"\s+")


def deny_key_note_label(key: str) -> str:
    """How a transcript notice names the rule *key*, safe to render as markdown.

    A built-in rule is named by its ID -- short, stable, and the spelling the
    security settings page shows -- so a pattern that resolves to one is replaced
    by it. An operator rule has no ID, no family and no description, so its
    pattern is the only name there is: it is collapsed to one line, trimmed to
    :data:`_NOTE_LABEL_MAX` and wrapped in an inline code span.

    The trim keeps BOTH ends. A deny pattern opens with the boundary and wrapper
    boilerplate every such rule carries (``(?:\\A|[;&|\\n ])``, the
    ``sudo|env|nohup`` alternation), so a head-only elision spends the whole
    budget on the part that is identical across rules, while the program and the
    argument that say which rule this is sit at the END.

    The wrapping is the correctness half, not decoration. The transcript renders
    markdown, and a deny pattern is regex: a backtick inside it (the ones matching
    ``` `which toolbox` ``` command substitution carry two) opens a code span over
    the rest of the sentence, and a ``*`` pair italicises whatever sits between.
    Both delimiters are then CONSUMED, so the pattern a person reads off the
    notice is not the pattern that fired -- ``[^;&|\\n]*\\s`` arrives as
    ``[^;&|\\n]s``, a different rule. Every character the notice shows is the
    rule's own; the one place it shortens a pattern is marked with ``…``.
    """
    label = _WHITESPACE_RUN_RE.sub(" ", _rule_id_for_pattern(key) or key).strip()
    if not label:
        return "(unnamed)"
    if len(label) > _NOTE_LABEL_MAX:
        head = (_NOTE_LABEL_MAX - 1) * 3 // 5
        tail = _NOTE_LABEL_MAX - 1 - head
        label = f"{label[:head]}…{label[-tail:]}"
    return _md_inline_code(label)


def is_deny_override_card(messages: Any, request_id: str) -> bool:
    """Whether the newest permission row for *request_id* in *messages* is an override card."""
    if not request_id:
        return False
    for message in reversed(messages or ()):
        if not isinstance(message, dict) or message.get("role") != "permission":
            continue
        try:
            meta = json.loads(message.get("cls") or "")
        except (TypeError, ValueError):
            continue
        if isinstance(meta, dict) and meta.get("request_id") == request_id:
            return bool(meta.get(DENY_OVERRIDE_META_KEY))
    return False


def slot_is_owners(slot: Any) -> bool:
    """Whether *slot* is one a person created and drives from the dashboard alone.

    :func:`slot_takes_chat_mode`, and not mirrored to Slack.
    """
    return slot_takes_chat_mode(slot) and not getattr(slot, "_slack_linked", False)


def slot_is_apps(slot: Any) -> bool:
    """Whether *slot* is an app's, or a worker an app runs with nobody at it."""
    return bool(getattr(slot, "_app", "") or getattr(slot, "unattended", False))


def slot_takes_chat_mode(slot: Any) -> bool:
    """Whether *slot* is a person's chat, so its own YOLO and its override cards reach it.

    A conductor, a worker, a Bot's thread and a chat mirrored to a Slack thread are.
    Not app-owned or unattended, not a cron or system session, not bound to a channel,
    cron or workflow session, not born in a messaging channel.
    """
    if slot_is_apps(slot) or getattr(slot, "_origin", "") in _NOT_A_PERSON_ORIGINS:
        return False
    if getattr(slot, "linked_session_key", ""):
        return False
    return not (
        getattr(slot, "channel_origin", False) or getattr(slot, "_channel_runtime_origin", False)
    )


def teammate_turn_admitted(slot: Any) -> bool:
    """Whether *slot*'s running turn is a teammate's whose senders are all still admitted.

    The teammate mark (``_turn_teammate_sent``) with who sent it (``_turn_teammate_who``,
    ``turn_sender.Senders``), checked from memory (``turn_sender.still_admitted``). A
    mark with nobody named, or a check that cannot answer, gives no rights. Never raises.
    """
    if getattr(slot, "_turn_teammate_sent", False) is not True:
        return False
    from kiro_crew.shared_crew.turn_sender import still_admitted

    return still_admitted(getattr(slot, "_turn_teammate_who", ()))


def contributors_admitted(slot: Any) -> bool:
    """Whether every teammate whose words *slot*'s running turn runs is still admitted.

    ``_turn_contributors``: teammates who sent or steered words into the turn, whoever
    opened it (a conductor's turn a teammate steered, a batch, a retry). True when
    there are none, so the owner's own turn is never asked. Never raises.
    """
    from kiro_crew.shared_crew.turn_sender import rights_hold

    return rights_hold(getattr(slot, "_turn_contributors", ()))


def turn_is_owners(slot: Any) -> bool:
    """Whether *slot*'s running turn holds the owner's turn rights, with no channel text in it.

    A turn the OWNER sent from the dashboard (``_turn_owner_sent``, which implies
    ``_turn_user_sent``), or one a Shared Crew teammate sent in a session
    (``_turn_teammate_sent``, never set in a Bot's chat:
    the decision record "a Shared Crew teammate gets the owner's permission settings and turn rights in a session").
    A turn another dashboard user sent, a cron delivery, an app injection, a loop
    wake or a sub-agent's completion is not. A messaging-channel steer admitted into
    the turn narrows it to channel authority for the rest of the turn.

    A teammate's turn holds them only while every person whose words it runs is still
    admitted (:func:`teammate_turn_admitted`), asked again at each call.
    """
    if getattr(slot, "_turn_owner_sent", False) is not True and not teammate_turn_admitted(slot):
        return False
    if not contributors_admitted(slot):
        return False
    return not (
        getattr(slot, "_turn_channel_origin", False)
        or getattr(slot, "_turn_channel_narrowed", False)
    )


#: Turn actors (``_ChatTurn._crew_log_actor``) of a chat's own background turns:
#: a loop, auto-nudge or work-ledger wake, and a sub-agent's completion. A cron
#: delivery, an app message and a peer chat's ``session_send`` are not among them.
_BACKGROUND_TURN_ACTORS = frozenset({"autonudge", "subagent"})


def turn_opens_in_chat_mode(owner_origin: object, *, creator_sent: bool = False) -> bool:
    """Whether a turn follows the chat's mode (``_turn_mode_opener``), by who opened it.

    A turn the owner opened does (*owner_origin*, the turn's ``_directive_owner_origin``).
    So does every other turn of the owner's crew while the Shared Crew preview is off: a
    conductor's ``session_send``, a cron delivery, a loop or nudge, a sub-agent's completion,
    a background job's wake. Under the preview a teammate may be behind any of those, so
    only a turn the chat's verified creator sent does (*creator_sent*). Never asked for text
    that is not the crew's (:func:`opener_is_outside`).
    """
    return owner_origin is True or creator_sent or _crew_is_owners_alone()


#: Queue-entry and row meta mark: ``True`` says the turn it starts does not follow the
#: chat's mode (``_run_chat``'s ``_outside_text``), ``False`` on a queue entry that it is the
#: owner's crew's whatever its origin marks say (a retry, a Continue the gateway asked for).
#: An entry with no mark is judged by its origin marks. A restored entry never follows.
OUTSIDE_TEXT_META_KEY = "outsideText"


def another_persons(
    user_origin: object,
    owner_origin: object,
    channel_origin: object,
    teammate_origin: object = False,
) -> bool:
    """Whether text with these origin marks is a dashboard user's not shown to be the owner.

    *user_origin* says a person sent it from the dashboard, *owner_origin* that the machine
    owner's own request did. *teammate_origin* that a Shared Crew teammate sent it in a
    session (:func:`is_teammate_session`), where their text is the owner's. A messaging
    channel's text is no dashboard user's: the channel mark alone narrows its turn.
    """
    if owner_origin is True or teammate_origin is True:
        return False
    return bool(user_origin) and not channel_origin


def _named(teammate_origin: object) -> bool:
    """Whether a teammate mark names who sent the text (``turn_sender.Senders``)."""
    return isinstance(teammate_origin, tuple) and bool(teammate_origin)


def _entry_is_outside(entry: Any, session: bool = False) -> bool:
    """:func:`opener_is_outside` for one queue *entry* a turn was drained from.

    *session*: the turn's slot is a teammate's session (:func:`is_teammate_session`).
    """
    mark = (entry.get("meta") or {}).get(OUTSIDE_TEXT_META_KEY)
    if isinstance(mark, bool):
        return mark
    return another_persons(
        entry.get("_directive_user_origin"),
        entry.get("_directive_owner_origin"),
        entry.get("_directive_channel_origin"),
        session and _named(entry.get("_directive_teammate_origin")),
    )


def opener_is_outside(turn: Any) -> bool:
    """Whether *turn*'s opening text is not the owner's crew's, so it takes no chat mode.

    A Dashboard card's reply or an untrusted sender's (``_card_origin``), an app's (the
    turn's actor), one the caller names so (``_outside_text``), a queue entry read back
    from disk, whose author this process cannot name, and another dashboard user's
    (:func:`another_persons`): every way a person starts a turn, a send, an edit, a
    rewind, a Regenerate or an API request, is judged here by the origin marks it passes.
    A turn drained from the queue is judged entry by entry, so one outside entry in a
    batch is enough.
    """
    if (
        getattr(turn, "_card_origin", False) is True
        or getattr(turn, "_crew_log_actor", "") == "app"
        or getattr(turn, "_outside_text", False) is True
        or getattr(turn, "_turn_provenance_restored", False) is True
    ):
        return True
    entries = getattr(turn, "_queued_entries", ())
    # A teammate's text in a session is the owner's (:func:`is_teammate_session`), read
    # only when some text here carries the teammate mark.
    marked = _named(getattr(turn, "_directive_teammate_origin", ())) or any(
        _named(entry.get("_directive_teammate_origin")) for entry in entries
    )
    session = marked and is_teammate_session(getattr(turn, "slot", None))
    if entries:
        return any(_entry_is_outside(entry, session) for entry in entries)
    return another_persons(
        getattr(turn, "_directive_user_origin", False),
        getattr(turn, "_directive_owner_origin", False),
        getattr(turn, "_directive_channel_origin", False),
        session and _named(getattr(turn, "_directive_teammate_origin", ())),
    )


def note_turn_opener(
    slot: Any,
    actor: str,
    owner_origin: object,
    *,
    background: bool = False,
    creator_sent: bool = False,
    teammate_sent: bool = False,
    outside_text: bool = False,
    own_cron: bool = False,
) -> None:
    """Record at a turn's start whether it follows the chat's mode (``_turn_mode_opener``).

    *outside_text* is what :func:`opener_is_outside` says of the turn: text the owner's
    crew did not write, so it never follows (a listed sender's live message takes the
    chat's tool grants alone). Every other turn does as :func:`turn_opens_in_chat_mode` says.
    A turn that does not follow and is not a background turn marks the chat
    (``_others_wrote``), read only under the Shared Crew preview
    (:func:`others_may_steer`). *background* names one of the chat's own background
    turns whose actor says only that the agent started it: a turn Kiro Agent starts
    when one of the chat's background jobs ends (``dashboard.background_tasks``).

    A turn that is not the owner's or a background one also marks the narrower
    ``_wake_foreign_wrote`` that only a job's wake reads
    (``background_tasks.wake_withholds_grants``), unless *creator_sent*: the turn runs a
    send from the chat's verified creator (``background_tasks.creator_vouches``).
    *own_cron*: the turn runs a send from the script cron that minted the chat
    (``_cron_opener``). It spares that wake mark only; everything else is as for any cron.

    *teammate_sent*: a Shared Crew teammate opened the turn in a session
    (``_turn_teammate_sent``). It follows the chat's mode as the owner's does
    (*owner_origin* carries it), but still marks the job wake, which stays as
    the job-wake decision record says.
    """
    is_background = background or actor in _BACKGROUND_TURN_ACTORS
    owners = owner_origin is True and actor == "user"
    slot._turn_mode_opener = not outside_text and turn_opens_in_chat_mode(
        owners, creator_sent=creator_sent
    )
    if owners or is_background:
        if teammate_sent and not creator_sent:
            # A teammate's turn in a session takes the chat's mode, and marks the job wake.
            mark_wake_foreign(slot)
        return
    if not slot._turn_mode_opener:
        mark_others_wrote(slot)
    if not (creator_sent or own_cron):
        mark_wake_foreign(slot)


def mark_others_wrote(slot: Any) -> None:
    """Mark *slot* as one someone else wrote in (``_others_wrote``, :func:`others_may_steer`).

    The first mark tells YOLO: a chat marked so neither takes nor lends its creator's
    (``yolo_lineage.note_narrowed``). Never raises.
    """
    if getattr(slot, "_others_wrote", False) is True:
        return
    slot._others_wrote = True
    try:
        from kiro_crew.dashboard import yolo_lineage

        yolo_lineage.note_narrowed(slot)
    except Exception:
        logger.warning("Could not tell YOLO that someone else wrote in a chat", exc_info=True)


def mark_wake_foreign(slot: Any) -> None:
    """Mark *slot* as one someone else wrote in, for its job wakes (``_wake_foreign_wrote``).

    Also ends a restored chat's wait for its kept clean mark (``_wake_mark_restored``,
    read by ``chat_trust_restart``). A change schedules a kept-grant record write, so
    the next boot reads the chat marked. Never raises.
    """
    slot._wake_mark_restored = False
    # Counted even when the chat is marked already, so a clear that began before
    # this write never erases it (:func:`clear_wake_foreign`'s *since*).
    slot._wake_foreign_writes = wake_foreign_writes(slot) + 1
    marked = getattr(slot, "_wake_foreign_wrote", False) is True
    slot._wake_foreign_wrote = True
    try:
        from kiro_crew.dashboard.background_tasks import note_jobs_outside

        note_jobs_outside(slot)
    except Exception:  # noqa: BLE001 -- the tab's own mark still holds
        logger.debug("Could not keep a wake mark with the session's jobs", exc_info=True)
    if marked:
        return
    try:
        from kiro_crew.dashboard import chat_trust_restart

        chat_trust_restart.note_wake_mark_changed()
    except Exception:  # noqa: BLE001 -- the next record write catches up
        logger.debug("Could not tell the kept-grant record about a wake mark", exc_info=True)


def wake_foreign_writes(slot: Any) -> int:
    """How many times :func:`mark_wake_foreign` ran on *slot*. Never raises."""
    count = getattr(slot, "_wake_foreign_writes", 0)
    return count if isinstance(count, int) else 0


def clear_wake_foreign(slot: Any, *, since: int | None = None) -> None:
    """Clear *slot*'s job-wake mark (``_wake_foreign_wrote``): a person vouched for it.

    Called only for the owner's own Trust or YOLO pick on the chat itself, or a
    "Trust this worker" press on the Crew card of the worker's clean, verified creator.
    With *since* (:func:`wake_foreign_writes` read when the pick began), a foreign
    write made after that keeps the mark. The deny-rule mark (``_others_wrote``)
    stays. A later foreign write marks the chat again. A change schedules a
    kept-grant record write. Never raises.
    """
    if since is not None and wake_foreign_writes(slot) != since:
        return
    slot._wake_mark_restored = False
    if getattr(slot, "_wake_foreign_wrote", False) is not True:
        return
    slot._wake_foreign_wrote = False
    try:
        from kiro_crew.dashboard import chat_trust_restart

        chat_trust_restart.note_wake_mark_changed()
    except Exception:  # noqa: BLE001 -- the next record write catches up
        logger.debug("Could not tell the kept-grant record about a wake mark", exc_info=True)


def steer_marks_wake(*, loop_wake: bool, creator_sent: bool) -> bool:
    """Whether steered text that is not the owner's marks the chat's wake (``_wake_foreign_wrote``).

    Any text but a live steer from the chat's verified creator (*creator_sent*) or a
    loop wake does. A loop wake does only under the Shared Crew preview, where a
    teammate can arm the loop: the deny-rule mark (``_others_wrote``) a restored chat
    starts with is not the wake's.
    """
    if creator_sent:
        return False
    return not loop_wake or not _crew_is_owners_alone()


def is_teammate_session(slot: Any, *, is_bot: Callable[[Any], bool] | None = None) -> bool:
    """Whether a Shared Crew teammate's turn in *slot* holds the owner's turn rights.

    A session: a slot a person drives from the dashboard (:func:`slot_is_owners`)
    that is not a Bot's (``background_tasks.is_bot_slot``). A channel-, Slack-, cron-,
    app- or workflow-bound slot is neither, and nor is a read-only chat
    (``relay_archive``: a relay archive or a reopened cron run's transcript), which
    nobody drives. Never raises; unreadable is not a session.
    *is_bot* is a check taken once for a loop (``background_tasks.bot_slot_check``).
    """
    try:
        # ``import ... as`` and an attribute read: a from-import of a facade fires a
        # ``__path__`` probe per call (``test_facade_read_budget``).
        import kiro_crew.dashboard.state as _state
        from kiro_crew.dashboard.background_tasks import is_bot_slot
        from kiro_crew.dashboard.relay_archive import is_cron_run_read_only, is_relay_archive

        return (
            slot is not None
            and slot_is_owners(slot)
            and not is_relay_archive(slot)
            and not is_cron_run_read_only(slot)
            and not (is_bot or is_bot_slot)(slot)
            # A slot a Bot opened on any template runs as the Bot, and a restored slot
            # that may be a Bot's worker is not a session until its saved record is
            # read (``count_restored_workers``).
            and not _state.runs_as_bot_or_unresolved(slot)
        )
    except Exception:  # noqa: BLE001 -- unreadable keeps today's teammate refusal
        return False


def teammate_in_session(request: Any, slot: Any) -> bool:
    """Whether *request* is a Shared Crew teammate's own, on *slot*, a session.

    The check a route runs when a teammate names the session they act from (the All
    chats press, Settings' Default Approval Mode row): :func:`is_teammate_session`.
    Never raises.
    """
    try:
        from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate

        return is_shared_crew_teammate(request) and is_teammate_session(slot)
    except Exception:  # noqa: BLE001 -- unreadable is not a teammate's session
        return False


def teammate_steer_keeps_rights(slot: Any, teammate_origin: object) -> bool:
    """Whether a Shared Crew teammate's steer keeps *slot*'s running turn's owner rights.

    Only in a session (:func:`is_teammate_session`), never a Bot's chat, and
    only into a turn that holds them (the owner's, or a teammate's in a session),
    as the owner's own steer would. Read before the steer clears ``_turn_owner_sent``.
    *teammate_origin* names who sent the steer (``turn_sender.Senders``).
    """
    if not isinstance(teammate_origin, tuple) or not teammate_origin:
        return False
    if (
        getattr(slot, "_turn_owner_sent", False) is not True
        and getattr(slot, "_turn_teammate_sent", False) is not True
    ):
        return False
    return is_teammate_session(slot)


def note_steer(
    slot: Any,
    *,
    loop_wake: bool,
    state: Any = None,
    creator_sent: bool = False,
    keeps_turn_rights: bool = False,
    outside_text: bool = False,
) -> None:
    """Record text that is not the owner's steered into *slot*'s running turn.

    While no teammate exists only an app's text or another dashboard user's
    (*outside_text*) ends the turn's chat mode (``_turn_foreign_steered``): a
    conductor's, a peer chat's or a loop's text is the
    owner's own crew at work, as the turn it would open is
    (:func:`turn_opens_in_chat_mode`). Under the Shared Crew preview only the chat's
    verified creator's does not. Text that ends it marks the chat (``_others_wrote``).
    It marks ``_wake_foreign_wrote`` as :func:`steer_marks_wake` says.

    With *state*, a chat whose own YOLO does not reach the narrowed turn has its
    stored session policy re-derived at once, so the ``"auto"`` its sub-agents
    inherit goes before the steered text can ask for a spawn.

    *keeps_turn_rights*: a teammate's steer in a session (:func:`is_teammate_session`)
    marks only the job wake, which stays as the job-wake decision record says; the
    turn keeps the mode it has, as under the owner's own steer, whoever started it.
    """
    if steer_marks_wake(loop_wake=loop_wake, creator_sent=creator_sent):
        mark_wake_foreign(slot)
    if keeps_turn_rights:
        return
    if outside_text or not (creator_sent or _crew_is_owners_alone()):
        slot._turn_foreign_steered = True
        mark_others_wrote(slot)
        if state is not None:
            _resync_narrowed_chat_yolo(state, slot)


def others_may_steer(slot: Any) -> bool:
    """Whether someone a teammate stands behind may direct work already started in *slot*.

    ``_others_wrote``, which counts only under the Shared Crew preview: with it off no
    teammate exists, and a restored chat starts marked.
    """
    return getattr(slot, "_others_wrote", False) is True and not _crew_is_owners_alone()


def _resync_narrowed_chat_yolo(state: Any, slot: Any) -> None:
    """Re-derive the session policies when *slot*'s chat holds its own YOLO. Never raises."""
    try:
        from kiro_crew.dashboard import chat_yolo
        from kiro_crew.dashboard.chat_handlers import sync_session_policies
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        if chat_yolo.live(effective_session_key(slot)):
            sync_session_policies(state)
    except Exception:
        logger.warning("Could not re-derive a steered chat's session policy", exc_info=True)


def _crew_is_owners_alone() -> bool:
    """Whether this process runs without the Shared Crew preview, so no teammate exists.

    Only the switch is read, never who has been admitted: a teammate is any person
    a Shared Crew admission path lets in, and no one list names them all. False
    when the switch cannot be read.
    """
    try:
        from kiro_crew.shared_crew.preview import preview_enabled

        return preview_enabled() is False
    except Exception:
        logger.warning("Shared Crew switch unreadable; background turns keep the refusal")
        return False


def turn_follows_chat_mode(slot: Any) -> bool:
    """Whether *slot*'s running turn follows the chat's mode: its YOLO, its Trust and
    the override card a denied command shows.

    The owner's own turn (:func:`turn_is_owners`), or a turn whose opener does
    (``_turn_mode_opener``: :func:`turn_opens_in_chat_mode`). Never a turn a messaging
    channel opened or steered, and never one into which an app's text, or under the
    Shared Crew preview a teammate's, was steered (``_turn_foreign_steered``).
    """
    if turn_is_owners(slot):
        return True
    if any(
        getattr(slot, name, False)
        for name in ("_turn_channel_origin", "_turn_channel_narrowed", "_turn_foreign_steered")
    ):
        return False
    if not contributors_admitted(slot):
        # A teammate whose words entered the turn lost access: refused as before,
        # whoever opened it.
        return False
    if (
        getattr(slot, "_turn_teammate_sent", False) is True
        and getattr(slot, "_turn_owner_sent", False) is not True
    ):
        # A teammate's turn opened in the chat's mode by the teammate mark: reached
        # only when ``turn_is_owners`` above found a sender that is not admitted now.
        return False
    return getattr(slot, "_turn_mode_opener", False) is True


def turn_is_listed_senders(slot: Any) -> bool:
    """Whether *slot*'s running turn is a listed channel sender's proven live message, or a
    wake-up such a turn set (``_run_chat``'s ``_listed_sender``), and no one else's text
    entered it. Its ordinary tool calls take the chat's grants (``grant_answers.turn_grant``);
    it never follows the chat's mode. Read for the wake-ups it sets
    (``channel_host.wake_rights.setter_follows``)."""
    turn = getattr(slot, "_running_turn", None)
    if getattr(turn, "_listed_sender", False) is not True:
        return False
    # What came into the turn after it opened: other text, or a channel run's result.
    entered = ("_turn_foreign_steered", "_turn_channel_narrowed", "_turn_run_from_channel")
    if getattr(turn, "_card_origin", False) or any(getattr(slot, name, False) for name in entered):
        return False
    return contributors_admitted(slot)


def call_is_agents_own(event: Any) -> bool:
    """Whether *event* is the chat agent's own call, as its transport proves it.

    False for a sub-agent's call (a foreign session, a native child) and for any
    call from a backend whose transport cannot tell the two apart
    (``AcpEvent.child_calls_marked``).
    """
    if getattr(event, "child_calls_marked", False) is not True:
        return False
    return not (getattr(event, "sub_session_id", "") or getattr(event, "native_child_call", False))


def slot_may_override(slot: Any, event: Any) -> bool:
    """Whether *event* on *slot*'s running turn is a call whose deny refusal can be overridden.

    The turn must follow the chat's mode (:func:`turn_follows_chat_mode`) in a chat
    that takes one (:func:`slot_takes_chat_mode`), or in a cron or system session's
    tab, where only a live gateway YOLO answers (``grant_answers.override_answered_by``
    shows no card there). The call may be the agent's own or one of its sub-agents' (a
    child follows its parent chat's mode, so a backend that cannot tell them apart
    qualifies too), and must be a shell command whose bytes the transport delivered
    unredacted, so a low-fidelity child request never does.
    """
    if slot_is_apps(slot) or not turn_follows_chat_mode(slot):
        return False
    return call_may_override(event) and deny_override_enabled()


def call_may_override(event: Any) -> bool:
    """Whether *event* is a call a deny override may reach: a shell command whose
    bytes the transport delivered unredacted, never a low-fidelity child request.

    A codex request that states the command of a call it shows as a read delivers them
    too (``AcpEvent.stated_input``)."""
    stated = getattr(event, "stated_input", "")
    if isinstance(stated, str) and stated:
        return True
    if getattr(event, "child_low_fidelity", False):
        return False
    if not getattr(event, "is_shell", False) or getattr(event, "tool_input_redacted", False):
        return False
    tool_input = getattr(event, "tool_input", "") or ""
    return bool(tool_input and extract_bash_command(tool_input))


def as_it_came(event: Any) -> Any:
    """*event* as the harness sent it, for one that goes on as its stated command.

    The card and the record read the command. What decides about the call reads this one
    (the second judgement, the PreToolUse hooks and their input, the program a yes
    records), so it meets the call as it does when no rule refused it.
    """
    return getattr(event, "judged_as", None) or event


def request_is_agents_own(event: Any) -> bool:
    """Whether *event* is a call of the agent's own, never a sub-agent's.

    Only on a backend whose transport is proven to mark a sub-agent's call
    (``deny_waiver.child_calls_marked``); on any other, codex included, a child's
    call would look like the parent's. A native KAS sub-agent shares the session's
    id, so it has no ``sub_session_id``; the transport marks its calls instead.
    A cron run's waivers (``cron_deny_allow``) take this test:
    :func:`call_is_agents_own`, and never a low-fidelity child request.
    """
    return call_is_agents_own(event) and not getattr(event, "child_low_fidelity", False)


def deny_override_enabled() -> bool:
    """``agent.deny_override``, read on each call.

    ``False`` when the read raises, or when the load discarded the ``agent``
    section or a whole config file: ``load()`` then returns the default ``true``
    in place of an operator's ``false``, so trusting it would fail open.
    """
    try:
        cfg = KiroCrewConfig.load()
    except Exception:
        logger.warning("config unreadable; no deny override offered", exc_info=True)
        return False
    if cfg.degraded_sections & {DEGRADED_WHOLE_CONFIG, "agent"}:
        logger.warning("agent config section degraded; no deny override offered")
        return False
    return cfg.agent.deny_override


def slot_deny_waivers(slot: Any, event: Any, *, grant: str = "") -> frozenset[str]:
    """The keys *slot*'s session overrides waive for *event*, or none.

    A request :func:`slot_may_override` would not offer a card for gets no
    waiver either, so a session override never reaches an unverified call or
    a turn that does not follow the chat's mode. Under a *grant* (Trust or YOLO) a rule
    held for a person is never waived: its card shows on every call there.
    """
    waivers = getattr(slot, "_deny_waivers", None)
    if not waivers or not slot_may_override(slot, event):
        return frozenset()
    if grant:
        return frozenset(k for k in waivers if not deny_scope.held_for_a_person(k))
    return frozenset(waivers)


def _pinned_rule_ids() -> "set[str] | None":
    """Every rule id a governance policy pins, or ``None`` when that is unreadable.

    The display accessor on purpose: it unions every loaded profile's pins with
    the active ceiling, so a rule pinned anywhere is never offered.
    """
    from kiro_crew import security

    try:
        return set(security.pinned_builtin_command_ids_for_snapshot())
    except Exception:
        logger.warning("governance pins unreadable; no deny override offered", exc_info=True)
        return None


def _overlay_patterns() -> "set[str] | None":
    """The companion ``SecurityOverlay``'s patterns, or ``None`` when unreadable.

    Read through the platform authority's ``effective_patterns`` (the overlay's
    ADD-only patterns; the static baseline is empty), the same list the gate
    judges with, so a rule the overlay adds is never offered.
    """
    from kiro_crew.platform.context import current_context

    try:
        return set(current_context().security.effective_patterns())
    except Exception:
        logger.warning("security overlay unreadable; no deny override offered", exc_info=True)
        return None


def override_offer_key(tool_result: Any, slot: Any, event: Any) -> str | None:
    """The refusal key a card may offer to override for *tool_result*, else ``None``.

    A call a Bot's job turn makes gets the card too: with no mode or earlier yes to
    answer it, the card is born declined (``permission_prompt``) and its refusal says
    nobody may answer it.
    """
    if not slot_may_override(slot, event):
        return None
    return unlocked_deny_key(getattr(tool_result, "tier", ""), getattr(tool_result, "reason", ""))


def override_offer_scoped(tool_result: Any, slot: Any, event: Any) -> tuple[str, str] | None:
    """:func:`override_offer_key` with the rule's scope stop: ``(key, stop)``, else ``None``.

    Blocking: it reads governance pins and the keystone, so it runs off the loop.
    """
    key = override_offer_key(tool_result, slot, event)
    return None if key is None else (key, deny_scope.rule_stop(key))


def unlocked_deny_key(tier: str, reason: str) -> str | None:
    """The key of the unlocked deny rule a refusal (*tier*, *reason*) names, else ``None``.

    Unlocked: a ``deny-rules`` refusal whose rule is not a self-guard rule, not
    pinned by a governance policy and not added by the companion overlay.
    """
    if tier != DENY_OVERRIDE_TIER:
        return None
    key = deny_reason_key(reason or "")
    # A self-guard rule keeps its flat refusal: no card, so no waiver either.
    if key is None or not key_may_be_overridden(key):
        return None
    return key


#: Whether the run the current task is starting follows its chat's mode: set around the
#: call that starts it (:func:`spawn_mode`) by the spawn, continue, follow-up and retry
#: routes, and read once when the run is admitted (``SubagentManager._take_spawn_follows``).
#: A run that waits in the queue keeps it (``SubagentManager.carry_spawn_follows``). No
#: record of a run says which turn asked for it, so a run a restart resumes reads the
#: default False.
SPAWN_FOLLOWS_CHAT_MODE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "spawn_follows_chat_mode", default=False
)
#: The Shared Crew teammates whose words the turn starting that run ran, set and kept the
#: same way (``SubagentInfo._spawn_senders``): ``()`` for none.
SPAWN_SENDERS: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "spawn_senders", default=()
)
#: Whether the chat's approve-for-me answers the turn starting that run, set and kept the
#: same way (``SubagentInfo._approve_for_me``). ``None`` only for a follow-up a person writes
#: to a live run (``continuation.QueuedFollowUp``).
SPAWN_APPROVE_FOR_ME: contextvars.ContextVar[bool | None] = contextvars.ContextVar(
    "spawn_approve_for_me", default=False
)
#: The agents of the run that asks for it and of the runs above that one, set and kept the
#: same way (``SubagentInfo._approve_for_me_askers``); ``None`` when they are not known.
SPAWN_ASKERS: contextvars.ContextVar[tuple[str, ...] | None] = contextvars.ContextVar(
    "spawn_askers", default=None
)
#: The dashboard state that spawn ran under, set and copied the same way, so the
#: run's deny pass reads the chat it started from on a gateway with no Slack
#: transport (``slack.handler.get_dashboard_state`` is installed only with one).
SPAWN_DASHBOARD_STATE: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "spawn_dashboard_state", default=None
)


#: The session that the sub-agent run whose request the current task asks about follows, or
#: ``""`` when no mode may answer for it (``answering_mode.run_takes_mode``), set around
#: each ask (:func:`asking_for_run`): the gateway's approver is handed the run's parent
#: session, never the run.
RUN_FOLLOWS: contextvars.ContextVar[str] = contextvars.ContextVar("run_follows", default="")


@contextlib.contextmanager
def _reset_after(*tokens: contextvars.Token[Any]) -> Iterator[None]:
    """Reset each contextvar to its *tokens* entry on the way out."""
    try:
        yield
    finally:
        for token in reversed(tokens):
            token.var.reset(token)


def spawn_mode(
    state: Any,
    follows: bool,
    senders: object = (),
    *,
    approve_for_me: bool | None = False,
    askers: tuple[str, ...] | None = None,
) -> contextlib.AbstractContextManager[None]:
    """Within it, a run that is started follows its chat's mode when *follows*, and its
    approve-for-me too when *approve_for_me* and no profile binds one of *askers*, while the
    teammates in *senders* are admitted, and reads that chat from *state*. The senders ride either way: a later continuation of
    the run runs their words too."""
    from kiro_crew.shared_crew.turn_sender import merge

    return _reset_after(
        SPAWN_FOLLOWS_CHAT_MODE.set(follows),
        SPAWN_APPROVE_FOR_ME.set(follows and approve_for_me),
        SPAWN_ASKERS.set(askers),
        SPAWN_SENDERS.set(merge(senders)),
        SPAWN_DASHBOARD_STATE.set(state),
    )


def asking_for_run(info: Any, state: Any = None) -> contextlib.AbstractContextManager[None]:
    """Within it, an approver answers for the sub-agent run *info* (:data:`RUN_FOLLOWS`)."""
    root = answering_mode.followed_session(info, state)
    takes = answering_mode.run_takes_mode(info, root)
    return asking_for_session(root if takes and root else "")


def asking_for_session(root: str) -> contextlib.AbstractContextManager[None]:
    """Within it, an approver answers for work that follows the session *root*, ``""`` for
    work no mode may answer (:data:`RUN_FOLLOWS`)."""
    return _reset_after(RUN_FOLLOWS.set(root))


def live_dashboard_state(state: Any = None) -> Any:
    """*state*, else the state ``slack.handler`` holds, else ``None``."""
    if state is not None:
        return state
    from kiro_crew.slack.handler import get_dashboard_state

    return get_dashboard_state()


def live_run_on(state: Any, session_key: str) -> Any:
    """The sub-agent run live on *session_key* now, or ``None``: a continuation runs on its
    first run's key with its own record, so the first run's would not be its."""
    agents = getattr(getattr(state, "subagents", None), "_agents", None) or {}
    live = [
        run
        for run in list(agents.values())
        if not getattr(run, "done", True)
        and (getattr(run, "conversation_key", "") or f"subagent:{getattr(run, 'id', '')}")
        == session_key
    ]
    return max(live, key=lambda run: getattr(run, "started", 0.0), default=None)


def spawned_child_follows_chat_mode(state: Any, parent_session_key: str) -> bool:
    """Whether a sub-agent spawned now from *parent_session_key* follows its chat's mode.

    Read when the spawn request arrives, before the handler awaits anything, so a
    turn that ends meanwhile cannot lend its successor's state: a dashboard
    chat's turn must follow the chat's mode (:func:`turn_follows_chat_mode`), so a
    run a teammate's, a channel's, a cron's or an app's turn started does not; a
    nested run follows when the run that spawned it does
    (``SubagentInfo._deny_follows_chat_mode``).
    """
    if parent_session_key.startswith("subagent:"):
        newest = live_run_on(state, parent_session_key)
        return answering_mode.run_follows(newest)
    if parent_session_key.startswith("cron:"):
        from kiro_crew.cron_service import run_mode

        # The job's own turn, not a Slack reply or a tab's turn on the job's session.
        return run_mode.own_turn(parent_session_key)
    if not parent_session_key.startswith("dashboard:"):
        from kiro_crew.dashboard.workflow_step_mode import step_launch

        # A workflow's step: as the step itself does.
        launch = step_launch(parent_session_key, state)
        return launch is not None and launch.follows_now
    from kiro_crew.dashboard import card_send
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

    if card_send.card_turn_running(parent_session_key):
        return False
    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(dashboard_slot_key(parent_session_key)) if callable(get_slot) else None
    return bool(
        slot is not None
        and getattr(slot, "running", False)
        and slot_takes_chat_mode(slot)
        # Nor a turn that reads the end of a workflow run channel content started.
        and getattr(slot, "_turn_run_from_channel", False) is not True
        and turn_follows_chat_mode(slot)
    )


def spawned_child_senders(state: Any, parent_session_key: str) -> tuple[str, ...]:
    """The teammates whose words the work spawning a sub-agent from *parent_session_key*
    runs now: a chat's running turn's sender and contributors, or a parent run's own
    (``SubagentInfo._spawn_senders``). Read with :func:`spawned_child_follows_chat_mode`."""
    from kiro_crew.shared_crew.turn_sender import merge, of_turn

    if parent_session_key.startswith("subagent:"):
        return merge(getattr(live_run_on(state, parent_session_key), "_spawn_senders", ()))
    if not parent_session_key.startswith("dashboard:"):
        from kiro_crew.dashboard.workflow_step_mode import step_launch

        # A workflow's step: the teammates its run's start named.
        return merge(getattr(step_launch(parent_session_key, state), "senders", ()))
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(dashboard_slot_key(parent_session_key)) if callable(get_slot) else None
    if slot is None or not getattr(slot, "running", False):
        return ()
    return of_turn(slot)


def asking_turn_senders(request: Any, state: Any) -> tuple[str, ...]:
    """:func:`spawned_child_senders` for the session an internal caller presents, read with
    :func:`asking_turn_follows`."""
    if request.get("internal_auth") is not True:
        return ()
    return spawned_child_senders(state, request.headers.get("X-Session-Key", ""))


def asking_senders(request: Any, state: Any) -> tuple[str, ...]:
    """The teammates behind *request*: a Shared Crew teammate's own (``sender_of``), and
    the turn an internal caller presents (:func:`asking_turn_senders`). Read on arrival."""
    from kiro_crew.shared_crew.turn_sender import merge, sender_of

    return merge(sender_of(request), asking_turn_senders(request, state))


def teammate_wrote_in_slot(state: Any, slot: Any) -> bool:
    """Whether a Shared Crew teammate may have written in the chat *slot*, as its saved
    participants list says (``turn_sender.may_hold_teammates``): only a list that names
    someone besides the owner. Never raises."""
    from kiro_crew.shared_crew.turn_sender import may_hold_teammates

    return may_hold_teammates(slot, str(getattr(state, "owner_id", "") or ""))


def chat_slot_of(state: Any, session_key: str) -> Any:
    """The chat slot showing the session *session_key*, else ``None``. Never raises."""
    if not session_key or state is None:
        return None
    try:
        from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
        from kiro_crew.shared_crew.memory_changes import slot_for_session

        get_slot = getattr(state, "get_slot", None)
        name = dashboard_slot_key(session_key)
        slot = get_slot(name) if callable(get_slot) and name else None
        return slot if slot is not None else slot_for_session(state, session_key)
    except Exception:  # noqa: BLE001 -- no chat found asks
        logger.warning("could not find the chat of %s", session_key, exc_info=True)
        return None


def teammate_may_have_written_in(state: Any, session_key: str) -> bool:
    """:func:`teammate_wrote_in_slot` for the chat showing *session_key* (a sub-agent's
    session read up through the live runs that spawned it) where this process holds it;
    True (unknown, so it asks) for a dashboard chat it does not hold, whose saved list
    only an off-loop read could tell (:func:`continuation_senders_known` makes that
    read). Never raises."""
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

    chat = _live_chat_session(state, session_key)
    slot = chat_slot_of(state, chat)
    if slot is not None:
        return teammate_wrote_in_slot(state, slot)
    try:
        return bool(chat) and bool(dashboard_slot_key(chat))
    except Exception:  # noqa: BLE001 -- unread asks
        return True


def _live_chat_session(state: Any, session_key: str) -> str:
    """*session_key*, read up through the live sub-agent runs that spawned it."""
    agents = getattr(getattr(state, "subagents", None), "_agents", None) or {}
    for _ in range(_MAX_RUN_HOPS):
        if not session_key.startswith("subagent:"):
            break
        run = agents.get(session_key.partition(":")[2])
        session_key = str(getattr(run, "parent_session_key", "") or "")
    return session_key


#: Sub-agent hops :func:`_chats_of_run` reads up toward a chat before it gives up.
_MAX_RUN_HOPS = 32


def _run_origin(state: Any, session_key: str) -> str:
    """*session_key*, or for a workflow step's session the session that started its run
    (``workflow_step_mode.step_launch``), read up through runs a step started; ``""``
    for a run this process does not know. Never raises."""
    from kiro_crew.dashboard.workflow_step_mode import step_launch

    try:
        for _ in range(_MAX_RUN_HOPS):
            launch = step_launch(session_key, state)
            if launch is None:
                return session_key
            if launch.session_key == session_key:
                return ""
            session_key = launch.session_key
    except Exception:  # noqa: BLE001 -- no chat found: the words are refused
        logger.warning("could not find the run of %s", session_key, exc_info=True)
    return ""


def _chats_of_run(agents: Any, run_id: str) -> set[str]:
    """The sessions that started the spawn trees of run *run_id* and of its conversation's
    first run, each read up through every sub-agent that spawned it, from the live run, or
    its record when this process holds none; ``""`` among them for one not found on the
    way. Raises ``LookupError`` for a record that is there but cannot be read: the
    ancestry is unknown, never empty. BLOCKING (record reads)."""
    from kiro_crew.subagent_persistence import read_state

    def link(run: str) -> tuple[str, str]:
        live = (agents or {}).get(run)
        if live is not None:
            return (
                str(getattr(live, "parent_session_key", "") or ""),
                str(getattr(live, "conversation_key", "") or ""),
            )
        record = read_state(run)
        if record is None:
            if _record_present(run):
                # There but unreadable: unknown, never an empty ancestry.
                raise LookupError(f"run record {run} cannot be read")
            record = {}  # no record: no chat found on the way, as on main
        return str(record.get("parent_session") or ""), str(record.get("conversation_key") or "")

    def chat(run: str) -> str:
        parent = f"subagent:{run}"
        for _ in range(_MAX_RUN_HOPS):
            if not parent.startswith("subagent:"):
                return parent
            parent = link(parent.partition(":")[2])[0]
        return ""

    root = link(run_id)[1].partition(":")[2] or run_id
    return {chat(run_id), chat(root)}


def _record_present(run_id: str) -> bool:
    """Whether run *run_id*'s ``state.json`` is on disk (True when that cannot be told).
    BLOCKING."""
    from kiro_crew.subagent_persistence import _agent_dir

    try:
        return (_agent_dir(run_id) / "state.json").exists()
    except ValueError:
        return False  # no folder such an id could name
    except OSError:
        return True


def chats_of_run(state: Any, run_id: str) -> set[str]:
    """:func:`_chats_of_run` on *state*'s sub-agents. BLOCKING."""
    return _chats_of_run(getattr(getattr(state, "subagents", None), "_agents", None), run_id)


async def run_known(state: Any, run_id: str) -> bool:
    """Whether sub-agent run *run_id* is live here or has a record a continuation can
    read; one with neither is refused as unknown before it takes any text, so it is
    noted nowhere (:func:`note_asking`)."""
    agents = getattr(state, "subagents", None)
    if agents is not None and agents.get(run_id) is not None:
        return True
    import asyncio

    from kiro_crew.subagent_persistence import read_state

    return await asyncio.to_thread(read_state, run_id) is not None


def note_refused() -> Any:
    """The answer to a request :func:`note_asking` could not note: nothing was delivered.
    No ``Retry-After``: a closed chat or a run with no chat stays so."""
    from aiohttp import web

    return web.json_response(
        {
            "error": "the run's chat is closed or could not be saved, so nothing was " "delivered",
            "code": "teammate_note_unsaved",
        },
        status=503,
    )


def teammate_still_acting(request: Any, slot: Any = None) -> bool:
    """Whether a Shared Crew teammate's write may still land now: their access is live
    (``turn_sender.still_admitted``) and, when *slot* is the session they act from, it is
    still open and still one (:func:`teammate_in_session`). The one recheck every write a
    teammate causes runs at the write itself, after whatever lock or await it waited on
    since the route admitted them. True for a request that is no teammate's. Never
    raises; unreadable is no."""
    try:
        from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate
        from kiro_crew.shared_crew.turn_sender import sender_of, still_admitted

        if not is_shared_crew_teammate(request):
            return True
        if not still_admitted(sender_of(request)):
            return False
        if slot is None:
            return True
        app = getattr(request, "app", None)
        state = app.get("state") if app is not None else None
        open_slots = getattr(state, "_slots", None)
        if isinstance(open_slots, dict) and open_slots.get(getattr(slot, "key", None)) is not slot:
            return False
        return teammate_in_session(request, slot)
    except Exception:  # noqa: BLE001 -- unreadable keeps the write from landing
        logger.warning("could not recheck a teammate's write", exc_info=True)
        return False


async def note_or_refusal(
    state: Any, request: Any, run_id: str, *also: str, arrived: Any = None
) -> Any:
    """:func:`note_asking` as a route's answer: ``None`` to go on, :func:`note_refused`
    when nothing could be noted, and a 403 ``teammate_access_ended`` for a teammate whose
    access ended while the note saved (the owner gate checked it before). Every route that notes a
    teammate before their words go calls this, then rechecks what else its own wait
    could change (a Pause all, a closed chat) before the effect."""
    from kiro_crew.shared_crew import turn_sender

    mine = turn_sender.sender_of(request)
    noted = await note_asking(state, request, run_id, *also, arrived=arrived)
    # Before the save's own failure: a stop that goes on unnoted must not go for them.
    if mine and not teammate_still_acting(request):
        return teammate_access_ended()
    return None if noted else note_refused()


def teammate_access_ended() -> Any:
    """403 for a teammate's request whose access ended (or whose session closed) while it
    waited between the route's check and its write (:func:`teammate_still_acting`)."""
    from aiohttp import web

    return web.json_response(
        {
            "error": "your access to this Crew ended, so nothing was changed",
            "code": "teammate_access_ended",
        },
        status=403,
    )


async def note_asking(
    state: Any, request: Any, run_id: str, *also: str, arrived: Any = None
) -> bool:
    """Note the teammates behind *request* in each chat whose work run *run_id* (and the
    sessions *also*) is, before their words reach it with no row of theirs in that chat:
    the request's own teammate (``turn_sender.note_teammate``), and everyone the asking
    turn's chat holds (``turn_sender.note_people_of``) when the senders the handler read
    on arrival (*arrived*, else read now) name anyone else. A restart reads those lists
    (:func:`continuation_senders_known`). False when a list could not be saved, or a
    chat is closed or there is none, so the words could be noted nowhere; the caller
    then delivers nothing. Nothing to note for the owner."""
    import asyncio

    from kiro_crew.shared_crew import turn_sender

    # Read whatever the preview says: a Kiro relay teammate is let in either way.
    mine = turn_sender.sender_of(request)
    own = bool(mine)
    if arrived is None:
        arrived = asking_turn_senders(request, state)
    theirs = bool(set(arrived) - set(mine))
    if not own and not theirs:
        return True
    runs = [run_id] if run_id else []
    keys: set[str] = set()
    pending = list(also)
    for _ in range(_MAX_RUN_HOPS):
        for run in runs:
            try:
                pending += await asyncio.to_thread(chats_of_run, state, run)
            except LookupError:
                # An ancestor's record cannot be read: no chat to note the words in, so
                # they are refused as any words noted nowhere are.
                logger.warning("could not read the spawn tree of %s", run, exc_info=True)
                return False
        runs = []
        for key in pending:
            # A sub-agent's session, or a workflow step's, is noted in the chat its
            # spawn tree or run started from; an empty session names no chat, so words
            # for it could be noted nowhere.
            key = _run_origin(state, key)
            if key.startswith("subagent:"):
                runs.append(key.partition(":")[2])
            else:
                keys.add(key)
        pending = []
        if not runs:
            break
    else:
        keys.add("")
    source = None
    if theirs:
        source = chat_slot_of(
            state,
            _run_origin(state, _live_chat_session(state, request.headers.get("X-Session-Key", ""))),
        )
    found = {k: chat_slot_of(state, k) for k in sorted(keys)}
    if any(s is None for s in found.values()):
        # Words that can be noted nowhere are not sent: a closed chat's saved list would
        # come back without them, and a run with no chat has no list.
        return False
    slots = {id(s): s for s in found.values()}
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    saved = True
    others = tuple(p for p in arrived if p not in mine)
    for slot in slots.values():
        named = turn_sender.note_teammate(slot, request) if own else True
        if theirs:
            named = turn_sender.note_people_of(slot, source, others) and named
        if not named:
            # Someone whose words these are could not be written to the list by name.
            saved = False
        try:
            ok = await save_slot_off_loop(state, slot, expected_history_key=slot_history_key(slot))
        except Exception:  # noqa: BLE001 -- refused by the caller as retryable
            logger.warning(
                "could not save who wrote in %s", getattr(slot, "key", ""), exc_info=True
            )
            ok = False
        if not ok:
            slot._dirty = True  # the flush retries it
            saved = False
    return saved


def _saved_list_names_someone(state: Any, session_key: str) -> bool | None:
    """:func:`teammate_wrote_in_slot` for the chat *session_key* that has no live slot,
    read from its saved metadata line as a reopen reads it; ``None`` (unknown) for a line
    that cannot be read, False for no line. BLOCKING."""
    from types import SimpleNamespace

    from kiro_crew.shared_crew import participants

    log = getattr(state, "conversation_log", None)
    if log is None:
        return False
    try:
        meta, readable = log.get_metadata_status(session_key)
    except Exception:  # noqa: BLE001 -- unread asks
        logger.warning("could not read the saved chat %s", session_key, exc_info=True)
        return None
    if not readable:
        return None
    if not meta:
        return False
    saved = SimpleNamespace(key=session_key)
    participants.restore_from_metadata(saved, meta)
    return teammate_wrote_in_slot(state, saved)


async def continuation_senders_known(state: Any, conv_id: str) -> bool:
    """Make sure a continuation of the sub-agent conversation *conv_id* names everyone its
    earlier runs rested on, and say whether it may follow the chat's mode.

    This process knows them for a conversation that started here, or one it already read
    (``turn_sender.of_conversation``). One that comes through a restart is known only by
    the saved list of the chat that started it, open or closed: where that names a
    teammate (:func:`teammate_wrote_in_slot`), it rests on words nobody here can name, so
    it follows no mode and asks. No chat is as on main: a teammate's words for a run with
    no chat were refused (:func:`note_asking`). A run record or a saved list that cannot
    be read is unknown: it asks, is not kept, and is read again on the next continuation.
    """
    import asyncio

    from kiro_crew.shared_crew import turn_sender

    manager = getattr(state, "subagents", None)
    if manager is None:
        return True  # no sub-agents here
    key = f"subagent:{conv_id}"
    kept = manager.__dict__.setdefault("_conversation_senders", {})
    # Known: it started in this process, or it was read here before. A run of it held now
    # proves neither (a restart's resume holds one that read nothing).
    born = manager.__dict__.get("_conversations_born") or {}
    if key not in kept and key not in born:
        try:
            chats = await asyncio.to_thread(_chats_of_run, {}, conv_id)
        except Exception:  # noqa: BLE001 -- unknown: asks, and is read again next time
            logger.warning("could not read the record of %s", key, exc_info=True)
            return False
        held: bool | None = False
        for chat in chats:
            slot = chat_slot_of(state, _live_chat_session(state, chat))
            if slot is not None:
                named: bool | None = teammate_wrote_in_slot(state, slot)
            elif chat:
                # A closed chat: its saved list, read as a reopen would read it.
                named = await asyncio.to_thread(_saved_list_names_someone, state, chat)
            else:
                named = False
            held = True if (held or named) else (None if named is None else held)
        if held is None:
            return False  # an unread list: unknown, so not kept
        turn_sender.remember_conversation(kept, key, turn_sender.UNNAMED if held else (), born)
    return not any(k in turn_sender.UNNAMED for k in kept.get(key, ()))


def stop_revoked_runs_following(state: Any) -> None:
    """End following the chat's mode for every live sub-agent run a teammate who is not
    admitted now started (:func:`stop_following_chat_mode`), so no reader of the run's
    flag answers for it after a revoke. Never raises."""
    try:
        agents = getattr(getattr(state, "subagents", None), "_agents", None) or {}
        for agent_id, info in list(agents.items()):
            if not answering_mode.run_senders_admitted(info):
                stop_following_chat_mode(state, agent_id)
    except Exception:  # noqa: BLE001 -- each run's own check still asks at every call
        logger.warning("ending revoked runs' chat mode failed", exc_info=True)


def asking_turn_follows(request: Any, state: Any) -> bool:
    """Whether the turn that sent *request* follows its chat's mode now.

    Only for an internal caller, by the session it presents
    (:func:`spawned_child_follows_chat_mode`): a header alone proves nothing. A route
    reads it when the request arrives, before it awaits anything.
    """
    return request.get("internal_auth") is True and spawned_child_follows_chat_mode(
        state, request.headers.get("X-Session-Key", "")
    )


async def spawned_child_deny_pass(
    root_session_key: str | None,
    info: Any,
    ask: Any,
    refusal: Any,
    *,
    watch: Any = None,
    state: Any = None,
) -> frozenset[str]:
    """``tool_permission.Policy.deny_pass`` for the spawned sub-agent run *info*.

    What answers for the run (``answering_mode.of_run``) passes the rule, or the chat
    behind it shows its override card (``child_deny_override.spawned_child_override``). A
    run with no chat behind it, such as one under a scheduled job, has no such card. None
    for a run no mode may answer for, when the child's client cannot carry the waiver to
    its transport floor, or for a call that is not one an override may reach
    (:func:`call_may_override`).

    A command can break several rules, each asked of this in turn. A person's yes to one
    passes the next of a kind it covers. While the chat is on a mode, a next one that
    needs its own yes gets its own card, and the yes before it is kept, as on the chat's
    own card; on no mode the refusal stands.
    """
    if not call_may_override(ask.event):
        return frozenset()
    if not client_accepts_deny_waivers(getattr(ask.wire, "client", None)):
        return frozenset()
    meta = getattr(refusal, "meta", None) or {}
    tier = str(meta.get("rule_id", "") or "")
    reason = getattr(refusal, "reason", "") or ""
    answer = answering_mode.of_run(state, info, root_session_key)
    key = await asyncio.to_thread(unlocked_deny_key, tier, reason)
    if key is None:
        return frozenset()
    if ask.deny_kinds and session_approvals.deny_kind(key) in ask.deny_kinds:
        return frozenset({key})
    passed_by = await asyncio.to_thread(answer.passes, key)
    if passed_by:
        ask.deny_answered_by.add(passed_by)
        return frozenset({key})
    if answer.chat is None or root_session_key is None:
        return frozenset()  # nobody to show the card to
    from kiro_crew.dashboard.child_deny_override import spawned_child_override

    keep_earlier = ask.deny_commit
    if keep_earlier is not None and not (answer.mode and keep_earlier()):
        return frozenset()
    # Normal or Trust (or a YOLO that does not reach the chat): the chat's override card.
    keys = await spawned_child_override(
        root_session_key, ask, tier, reason, watch=watch, state=state
    )
    commit = ask.deny_commit
    if keys and commit is not None:
        # Another caller steered the run while the card showed (``api_spawn_steer``
        # ends its following): the allow grants nothing.
        ask.deny_commit = lambda: (answering_mode.run_follows(info) and commit())
    return keys


def asked_work_follows(request: Any, state: Any, *, run_follows: bool) -> bool:
    """Whether work this caller asks of a run follows the chat's mode.

    What a turn asks for follows when the turn does (:func:`asking_turn_follows`, as the
    spawn route judges its caller). What the machine owner asks for from their own
    dashboard keeps what the run has (*run_follows*), and a Shared Crew teammate's does
    too unless the table keeps it the owner's (``teammate_rules.STEER_KEEPS_CHAT_MODE``,
    which it does). Nobody else's does: an app, a relayed pane, or a channel, cron or
    teammate turn.
    """
    try:
        if request.get("internal_auth") is True:
            return asking_turn_follows(request, state)
        from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
        from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane
        from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate
        from kiro_crew.shared_crew.teammate_rules import STEER_KEEPS_CHAT_MODE, is_owner_only

        if not run_follows or relayed_by_pane(request):
            return False
        if is_host_owner_dashboard_request(request):
            return True
        return is_shared_crew_teammate(request) and not is_owner_only(STEER_KEEPS_CHAT_MODE)
    except Exception:
        # An unreadable caller is not shown to be the owner's.
        return False


def steer_keeps_following(request: Any, state: Any) -> bool:
    """Whether text this caller sends a run leaves it following its chat's mode: a steer
    that directs what the run does next, or a retry that asks for its work again."""
    return asked_work_follows(request, state, run_follows=True)


def stop_following_chat_mode(state: Any, agent_id: str) -> None:
    """End run *agent_id*'s following of its chat's mode before another caller steers it.

    Its deny refusals then stand as a run's own (:func:`spawned_child_deny_pass`),
    the chat's session overrides stop reaching it, and a card it already shows grants
    nothing (the pass's commit reads the flag again). Each such steer also ends every yes
    to a call the run asked for before it (``LateApprovals.note_redirected``).
    """
    agents = getattr(getattr(state, "subagents", None), "_agents", None) or {}
    info = agents.get(agent_id)
    if info is not None and getattr(info, "_deny_follows_chat_mode", None) is not False:
        info._deny_follows_chat_mode = False
    pre = getattr(info, "_pre_steer", None) if info is not None else None
    if info is not None and pre is not None:
        # For good: a refused steer pending now (``turn_sender.run_steer_refused``) does
        # not bring it back.
        info._pre_steer = (pre[0], False)
    late = getattr(info, "_late_approvals", None)
    if late is not None:
        late.note_redirected()


def key_may_be_overridden(key: str) -> bool:
    """Whether the rule *key* names is one a person may override at all.

    Not a self-guard rule (it keeps its flat refusal: no card, so no waiver
    either), not pinned by a governance policy, not a companion overlay pattern.
    A read that fails offers nothing. The dashboard card and a cron job's allowed
    rules (``cron_deny_allow``) both take this one test.
    """
    if not key or deny_key_is_self_guard(key):
        return False
    pinned = _pinned_rule_ids()
    if pinned is None or deny_key_is_pinned(key, pinned):
        return False
    overlay = _overlay_patterns()
    return overlay is not None and not deny_key_is_overlay(key, overlay)


def override_decision(outcome: str) -> tuple[str, str]:
    """``(outcome, scope)`` for the answer an override card received.

    Only :data:`DENY_OVERRIDE_ACTIONS` approve, with scope ``"once"`` or
    ``"session"``. ``rejected_once`` keeps its meaning. Everything else,
    a plain ``approved`` included (a trust or YOLO sweep, another surface's
    one-shot approve), is a refusal: only the owner's own click, or the turn's
    grant answering Allow once (``grant_answers``), grants an override.
    """
    if outcome == DENY_OVERRIDE_ONCE:
        return "approved", "once"
    if outcome == DENY_OVERRIDE_SESSION:
        return "approved", "session"
    if outcome == "rejected_once":
        return "rejected_once", ""
    return "rejected", ""


def client_accepts_deny_waivers(client: Any) -> bool:
    """Whether *client*'s ``approve_tool`` can carry the waivers to its floor.

    A transport that cannot would judge the call without them and refuse it, so
    the override is not offered there in the first place.
    """
    try:
        params = inspect.signature(client.approve_tool).parameters
    except (TypeError, ValueError, AttributeError):
        return False
    return "deny_waivers" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def request_waivers(keys: frozenset[str]) -> frozenset[str]:
    """*keys* without every key a governance pin or the companion overlay holds.

    For a cron run's allowed rules (``cron_deny_allow``) and the rules YOLO passes on a
    surface with no card (``answering_mode.Answer.waivers``), read per request as the
    hook gate reads them, so a pin that lands mid-run holds on the next call, and
    so does ``agent.deny_override``. A read that fails waives nothing.
    """
    from kiro_crew import security
    from kiro_crew.platform.context import current_context
    from kiro_crew.security.deny_waiver import waivable_keys

    if not deny_override_enabled():
        return frozenset()
    try:
        return waivable_keys(
            keys,
            security.pinned_builtin_command_ids_for_snapshot(),
            current_context().security.effective_patterns(),
        )
    except Exception:
        logger.warning("governance pins or security overlay unreadable; no waiver", exc_info=True)
        return frozenset()


def request_takes_waivers(provider: Any, event: Any) -> bool:
    """Whether a deny waiver could reach *event* on *provider* at all: the agent's
    own call, on a provider that carries waivers to its transport floor."""
    return request_is_agents_own(event) and client_accepts_deny_waivers(provider)
