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
one other way past the rule is the turn's own: when the chat's mode is above the
rule's scope stop (``security.deny_scope``; Trust and Approve for me only for the
agent's own call on the owner's own turn, a live YOLO for every call above), no
card is drawn and the call is allowed once
(``grant_answers.override_answered_by``, ``chat_turn/grant_override.py``).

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
``deny_waiver.deny_key_is_self_guard``), for any other gate tier, for an app-owned,
channel-linked or Slack-linked slot, on a turn a teammate, a channel, a cron or an
app sent, or for a command whose bytes are not verified. With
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
    """Whether *slot* is one a person created and drives from the dashboard.

    Not app-owned or unattended, not a cron or system session, not bound to a
    channel, cron or workflow session, not mirrored to Slack, not born in a
    messaging channel.
    """
    if getattr(slot, "_app", "") or getattr(slot, "unattended", False):
        return False
    if getattr(slot, "_origin", "") in _NOT_A_PERSON_ORIGINS:
        return False
    if getattr(slot, "linked_session_key", ""):
        return False
    if getattr(slot, "_slack_linked", False):
        return False
    return not (
        getattr(slot, "channel_origin", False) or getattr(slot, "_channel_runtime_origin", False)
    )


def turn_is_owners(slot: Any) -> bool:
    """Whether *slot*'s running turn holds the owner's turn rights, with no channel text in it.

    A turn the OWNER sent from the dashboard (``_turn_owner_sent``, which implies
    ``_turn_user_sent``), or one a Shared Crew teammate sent in a session
    (``_turn_teammate_sent``, never set in a Bot's chat:
    the decision record "a Shared Crew teammate gets the owner's permission settings and turn rights in a session").
    A turn another dashboard user sent, a cron delivery, an app injection, a loop
    wake or a sub-agent's completion is not. A messaging-channel steer admitted into
    the turn narrows it to channel authority for the rest of the turn.
    """
    if (
        getattr(slot, "_turn_owner_sent", False) is not True
        and getattr(slot, "_turn_teammate_sent", False) is not True
    ):
        return False
    return not (
        getattr(slot, "_turn_channel_origin", False)
        or getattr(slot, "_turn_channel_narrowed", False)
    )


#: Turn actors (``_ChatTurn._crew_log_actor``) of a chat's own background turns:
#: a loop, auto-nudge or work-ledger wake, and a sub-agent's completion. A cron
#: delivery, an app message and a peer chat's ``session_send`` are not among them.
_BACKGROUND_TURN_ACTORS = frozenset({"autonudge", "subagent"})


def turn_opens_in_chat_mode(actor: str, owner_origin: object, *, others_wrote: bool) -> bool:
    """Whether a turn opened by *actor* follows the chat's mode (``_turn_mode_opener``).

    A turn the owner opened (*owner_origin*, the turn's ``_directive_owner_origin``),
    or one of the chat's background turns (:data:`_BACKGROUND_TURN_ACTORS`) while
    every other turn of the chat did too (*others_wrote*, the slot's
    ``_others_wrote``): a loop or sub-agent that other work started (a teammate's,
    a cron's, an app's, a peer chat's) may be behind a background turn, and that
    work keeps today's refusal.
    """
    if actor == "user":
        return owner_origin is True
    return actor in _BACKGROUND_TURN_ACTORS and not others_wrote


def note_turn_opener(
    slot: Any,
    actor: str,
    owner_origin: object,
    *,
    background: bool = False,
    creator_sent: bool = False,
    teammate_sent: bool = False,
) -> None:
    """Record at a turn's start whether it follows the chat's mode (``_turn_mode_opener``).

    A turn that does not and is not a background turn marks the chat
    (``_others_wrote``), so its later background turns keep today's refusal. Under
    the Shared Crew preview a background turn never follows: a teammate can arm a
    loop on the owner's chat. *background* names one of the chat's own background
    turns whose actor says only that the agent started it: a turn Kiro Agent starts
    when one of the chat's background jobs ends (``dashboard.background_tasks``).

    Such a turn also marks the narrower ``_wake_foreign_wrote`` that only a job's
    wake reads (``background_tasks.wake_follows_chat_mode``), unless *creator_sent*:
    the turn is a live send from the chat's verified creator
    (``background_tasks.creator_vouches``).

    *teammate_sent*: a Shared Crew teammate opened the turn in a session
    (``_turn_teammate_sent``). It follows the chat's mode as the owner's does
    (*owner_origin* carries it), but still marks the job wake, which stays as
    the job-wake decision record says.
    """
    is_background = background or actor in _BACKGROUND_TURN_ACTORS
    others = getattr(slot, "_others_wrote", False) is True
    if is_background and not others:
        others = not _crew_is_owners_alone()
    if background:
        slot._turn_mode_opener = not others
    else:
        slot._turn_mode_opener = turn_opens_in_chat_mode(actor, owner_origin, others_wrote=others)
    if not slot._turn_mode_opener and not is_background:
        slot._others_wrote = True
        if not creator_sent:
            mark_wake_foreign(slot)
    elif teammate_sent and not creator_sent:
        mark_wake_foreign(slot)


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
    if getattr(slot, "_wake_foreign_wrote", False) is True:
        return
    slot._wake_foreign_wrote = True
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
            # A restored slot that may be a Bot's worker is not a session until its
            # saved record is read (``count_restored_workers``).
            and not _state.worker_identity_unresolved(slot)
        )
    except Exception:  # noqa: BLE001 -- unreadable keeps today's teammate refusal
        return False


def teammate_steer_keeps_rights(slot: Any, teammate_origin: object) -> bool:
    """Whether a Shared Crew teammate's steer keeps *slot*'s running turn's owner rights.

    Only in a session (:func:`is_teammate_session`), never a Bot's chat, and
    only into a turn that holds them (the owner's, or a teammate's in a session),
    as the owner's own steer would. Read before the steer clears ``_turn_owner_sent``.
    """
    if teammate_origin is not True:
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
) -> None:
    """Record text that is not the owner's steered into *slot*'s running turn.

    It ends the turn's chat mode (``_turn_foreign_steered``) and marks the chat
    (``_others_wrote``), unless it is a loop wake that would open a turn following
    the chat's mode (:func:`note_turn_opener`): the chat is unmarked and no teammate
    exists, since under the Shared Crew preview a teammate can arm the loop. It
    marks ``_wake_foreign_wrote`` as :func:`steer_marks_wake` says.

    With *state*, a chat whose own YOLO does not reach the narrowed turn has its
    stored session policy re-derived at once, so the ``"auto"`` its sub-agents
    inherit goes before the steered text can ask for a spawn.

    *keeps_turn_rights* (:func:`teammate_steer_keeps_rights`): a teammate's steer in a
    session marks only the job wake, which stays as
    the job-wake decision record
    says; the turn keeps the chat's mode, as under the owner's own steer.
    """
    if steer_marks_wake(loop_wake=loop_wake, creator_sent=creator_sent):
        mark_wake_foreign(slot)
    if keeps_turn_rights:
        return
    others = getattr(slot, "_others_wrote", False) is True
    if not loop_wake or others or not _crew_is_owners_alone():
        slot._turn_foreign_steered = slot._others_wrote = True
        if state is not None:
            _resync_narrowed_chat_yolo(state, slot)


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
    """Whether a deny-rule refusal on *slot*'s running turn follows the chat's mode.

    The owner's own turn (:func:`turn_is_owners`), or a turn whose opener does
    (``_turn_mode_opener``: :func:`turn_opens_in_chat_mode`), such as one of the
    chat's background turns or the owner's turn into which only a loop wake was
    steered without the Shared Crew preview (:func:`note_steer`). Never a turn a messaging channel opened or steered, and never one
    into which text that is neither the owner's nor a loop wake's was steered (a
    teammate's, an app's, a peer chat's: ``_turn_foreign_steered``).
    """
    if turn_is_owners(slot):
        return True
    if any(
        getattr(slot, name, False)
        for name in ("_turn_channel_origin", "_turn_channel_narrowed", "_turn_foreign_steered")
    ):
        return False
    return getattr(slot, "_turn_mode_opener", False) is True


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

    The slot must be one a person created and drives from the dashboard: not
    app-owned, not bound to a channel, cron or workflow session, not mirrored to
    Slack. The turn must follow the chat's mode (:func:`turn_follows_chat_mode`).
    The call may be the agent's own or one of its sub-agents' (a child follows
    its parent chat's mode, so a backend that cannot tell them apart qualifies
    too), and must be a shell command whose bytes the transport delivered
    unredacted, so a low-fidelity child request never does.
    """
    if not slot_is_owners(slot) or not turn_follows_chat_mode(slot):
        return False
    return call_may_override(event) and deny_override_enabled()


def call_may_override(event: Any) -> bool:
    """Whether *event* is a call a deny override may reach: a shell command whose
    bytes the transport delivered unredacted, never a low-fidelity child request."""
    if getattr(event, "child_low_fidelity", False):
        return False
    if not getattr(event, "is_shell", False) or getattr(event, "tool_input_redacted", False):
        return False
    tool_input = getattr(event, "tool_input", "") or ""
    return bool(tool_input and extract_bash_command(tool_input))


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


def slot_deny_waivers(slot: Any, event: Any) -> frozenset[str]:
    """The keys *slot*'s session overrides waive for *event*, or none.

    A request :func:`slot_may_override` would not offer a card for gets no
    waiver either, so a session override never reaches an unverified call or
    a turn that does not follow the chat's mode.
    """
    waivers = getattr(slot, "_deny_waivers", None)
    if not waivers or not slot_may_override(slot, event):
        return frozenset()
    from kiro_crew.dashboard.background_tasks import slot_asks_nobody

    if slot_asks_nobody(slot):
        # A Bot's job turn, or a typed turn that reads one, takes no grant: the
        # call gets its (declined) override card instead (:func:`override_offer_key`).
        return frozenset()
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

    A Bot's job turn follows no chat mode, yet a call that would get the card
    there gets it too: born declined (``permission_prompt``), its refusal says
    nobody may answer it. No grant answers it (``grant_answers.grant_answering``).
    """
    if not slot_may_override(slot, event) and not _asks_nobody_but_eligible(slot, event):
        return None
    return unlocked_deny_key(getattr(tool_result, "tier", ""), getattr(tool_result, "reason", ""))


def override_offer_scoped(tool_result: Any, slot: Any, event: Any) -> tuple[str, str] | None:
    """:func:`override_offer_key` with the rule's scope stop: ``(key, stop)``, else ``None``.

    Blocking: it reads governance pins and the keystone, so it runs off the loop.
    """
    key = override_offer_key(tool_result, slot, event)
    return None if key is None else (key, deny_scope.rule_stop(key))


def _asks_nobody_but_eligible(slot: Any, event: Any) -> bool:
    """:func:`slot_may_override` but for the mode, on a Bot's turn that asks nobody."""
    from kiro_crew.dashboard.background_tasks import slot_asks_nobody

    if not slot_is_owners(slot) or not slot_asks_nobody(slot):
        return False
    return call_may_override(event) and deny_override_enabled()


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


#: Whether the spawn the current task is making follows its chat's mode: set by
#: ``POST /api/spawn`` around its spawn call, so the run task it starts copies it,
#: and read once by that run (``SubagentManager._permission_policy``). A member
#: started later from the queue is admitted with False (the admission gate), and
#: a restored run's task reads the default False.
SPAWN_FOLLOWS_CHAT_MODE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "spawn_follows_chat_mode", default=False
)
#: The dashboard state that spawn ran under, set and copied the same way, so the
#: run's deny pass reads the chat it started from on a gateway with no Slack
#: transport (``slack.handler.get_dashboard_state`` is installed only with one).
SPAWN_DASHBOARD_STATE: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "spawn_dashboard_state", default=None
)


@contextlib.contextmanager
def spawn_follows_reset(*tokens: contextvars.Token[Any]) -> Iterator[None]:
    """Reset each spawn contextvar to its *tokens* entry when the spawn call ends."""
    try:
        yield
    finally:
        for token in reversed(tokens):
            token.var.reset(token)


def live_dashboard_state(state: Any = None) -> Any:
    """*state*, else the state ``slack.handler`` holds, else ``None``."""
    if state is not None:
        return state
    from kiro_crew.slack.handler import get_dashboard_state

    return get_dashboard_state()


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
        # The run live on that session key now: a continuation runs on its first
        # run's key with its own record, so the first run's flag would not be its.
        agents = getattr(getattr(state, "subagents", None), "_agents", None) or {}
        live = [
            run
            for run in agents.values()
            if not getattr(run, "done", True)
            and (getattr(run, "conversation_key", "") or f"subagent:{getattr(run, 'id', '')}")
            == parent_session_key
        ]
        newest = max(live, key=lambda run: getattr(run, "started", 0.0), default=None)
        return getattr(newest, "_deny_follows_chat_mode", False) is True
    if not parent_session_key.startswith("dashboard:"):
        return False
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(dashboard_slot_key(parent_session_key)) if callable(get_slot) else None
    return bool(
        slot is not None
        and getattr(slot, "running", False)
        and slot_is_owners(slot)
        and turn_follows_chat_mode(slot)
    )


def spawned_child_yolo_waivers(
    root_session_key: str, tier: str, reason: str, state: Any = None
) -> frozenset[str]:
    """The deny-rule key a live YOLO waives for a spawned sub-agent's refusal, or none.

    A ``spawn_run`` / ``spawn_sub_agents`` child follows the mode of the chat its
    spawn tree started from (*root_session_key*): with a live YOLO that reaches
    that chat, a chat a person created and drives from the dashboard where no other
    work has run (``_others_wrote``), an unlocked deny rule (:func:`unlocked_deny_key`)
    is passed, unless the rule's scope stop is YOLO (``deny_scope``). Under every
    other mode the chat shows its override card instead (``child_deny_override``).
    Blocking: it reads config, governance pins and the keystone.
    """
    if not root_session_key.startswith("dashboard:"):
        return frozenset()
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

    state = live_dashboard_state(state)
    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(dashboard_slot_key(root_session_key)) if callable(get_slot) else None
    if state is None or slot is None or not slot_is_owners(slot):
        return frozenset()
    # Someone else's work reached the chat since (a teammate's, a cron's, a peer's
    # turn or steered text): it may be what steers the run now, so it is refused.
    if getattr(slot, "_others_wrote", False) is True:
        return frozenset()
    if not (state.is_yolo_active() and state.yolo_reaches(slot)):
        return frozenset()
    key = unlocked_deny_key(tier, reason)
    if key is None or not deny_override_enabled():
        return frozenset()
    # A rule whose scope stop is YOLO applies under YOLO too: the card shows.
    if deny_scope.applies_in(deny_scope.rule_stop(key), deny_scope.STOP_YOLO):
        return frozenset()
    return frozenset({key})


async def spawned_child_deny_pass(
    root_session_key: str,
    info: Any,
    ask: Any,
    refusal: Any,
    *,
    watch: Any = None,
    state: Any = None,
) -> frozenset[str]:
    """``tool_permission.Policy.deny_pass`` for the spawned sub-agent run *info*.

    :func:`spawned_child_yolo_waivers`, off the event loop; else the chat's
    override card (``child_deny_override.spawned_child_override``); none when the
    turn that spawned the run did not follow its chat's mode
    (``info._deny_follows_chat_mode``), the child's client cannot carry the
    waiver to its transport floor, or the call is not one an override may reach
    (:func:`call_may_override`).
    """
    if getattr(info, "_deny_follows_chat_mode", False) is not True:
        return frozenset()
    if not call_may_override(ask.event):
        return frozenset()
    if not client_accepts_deny_waivers(getattr(ask.wire, "client", None)):
        return frozenset()
    meta = getattr(refusal, "meta", None) or {}
    tier = str(meta.get("rule_id", "") or "")
    reason = getattr(refusal, "reason", "") or ""
    waived = await asyncio.to_thread(
        spawned_child_yolo_waivers, root_session_key, tier, reason, state
    )
    if waived:
        return waived
    from kiro_crew.dashboard.child_deny_override import spawned_child_override

    # Normal or Trust (or a YOLO that does not reach the chat): the chat's override card.
    keys = await spawned_child_override(
        root_session_key, ask, tier, reason, watch=watch, state=state
    )
    commit = ask.deny_commit
    if keys and commit is not None:
        # Another caller steered the run while the card showed (``api_spawn_steer``
        # ends its following): the allow grants nothing.
        ask.deny_commit = lambda: (
            getattr(info, "_deny_follows_chat_mode", False) is True and commit()
        )
    return keys


def steer_keeps_following(request: Any, state: Any) -> bool:
    """Whether a steer from this caller leaves the run following its chat's mode.

    Only the machine owner's own dashboard, or an internal caller presenting a
    session that itself follows its chat (:func:`spawned_child_follows_chat_mode`),
    as the spawn route judges its caller. A Shared Crew teammate, an app, a relayed
    pane, or a channel, cron or teammate turn may direct what the run does next.
    """
    try:
        if request.get("internal_auth") is True:
            caller_session = request.headers.get("X-Session-Key", "")
            return spawned_child_follows_chat_mode(state, caller_session)
        from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
        from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

        return not relayed_by_pane(request) and is_host_owner_dashboard_request(request)
    except Exception:
        # An unreadable caller is not shown to be the owner's.
        return False


def stop_following_chat_mode(state: Any, agent_id: str) -> None:
    """End run *agent_id*'s following of its chat's mode before another caller steers it.

    Its deny refusals then stand as a run's own (:func:`spawned_child_deny_pass`),
    the chat's session overrides stop reaching it, and a card it already shows grants
    nothing (the pass's commit reads the flag again).
    """
    agents = getattr(getattr(state, "subagents", None), "_agents", None) or {}
    info = agents.get(agent_id)
    if info is not None and getattr(info, "_deny_follows_chat_mode", None) is not False:
        info._deny_follows_chat_mode = False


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

    For a cron run's allowed rules (``cron_deny_allow``), read per request as the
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
