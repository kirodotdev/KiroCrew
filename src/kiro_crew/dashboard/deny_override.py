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


def turn_is_owners(slot: Any) -> bool:
    """Whether *slot*'s running turn is one the owner sent, with no channel text in it.

    Only a turn the OWNER sent from the dashboard (``_turn_owner_sent``, which
    implies ``_turn_user_sent``): a turn another dashboard user sent, a cron
    delivery, an app injection, a loop wake or a sub-agent's completion is not.
    A messaging-channel steer admitted into the turn narrows it to channel
    authority for the rest of the turn.
    """
    if getattr(slot, "_turn_owner_sent", False) is not True:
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
    So does every other turn of the owner's crew while no teammate exists: a conductor's
    ``session_send``, a cron delivery, a loop or nudge, a sub-agent's completion, a
    background job's wake. Under the Shared Crew preview a teammate may be behind any of
    those, so only a turn the chat's verified creator sent does (*creator_sent*).
    """
    return owner_origin is True or creator_sent or _crew_is_owners_alone()


#: Queue-entry meta mark: the turn this entry starts does not follow the chat's mode
#: (``_run_chat``'s ``_outside_text``). Set for a chat app's listed sender, a dashboard
#: user who is not the owner, and the retry of a turn that did not follow. It only ever
#: narrows a turn, so a restored entry keeps it.
OUTSIDE_TEXT_META_KEY = "outsideText"


def opener_is_outside(turn: Any) -> bool:
    """Whether *turn*'s opening text is not the owner's crew's, so it takes no chat mode.

    A Dashboard card's reply or an untrusted sender's (``_card_origin``), an app's (the
    turn's actor), one marked :data:`OUTSIDE_TEXT_META_KEY`, or a queue entry read back
    from disk, whose author this process cannot name.
    """
    return bool(
        getattr(turn, "_card_origin", False) is True
        or getattr(turn, "_crew_log_actor", "") == "app"
        or getattr(turn, "_outside_text", False) is True
        or getattr(turn, "_turn_provenance_restored", False) is True
    )


def note_turn_opener(
    slot: Any,
    actor: str,
    owner_origin: object,
    *,
    background: bool = False,
    creator_sent: bool = False,
    outside_text: bool = False,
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
    (``background_tasks.wake_withholds_grants``), unless *creator_sent*: the turn is a
    live send from the chat's verified creator (``background_tasks.creator_vouches``).
    """
    is_background = background or actor in _BACKGROUND_TURN_ACTORS
    owners = owner_origin is True and actor == "user"
    slot._turn_mode_opener = not outside_text and turn_opens_in_chat_mode(
        owners, creator_sent=creator_sent
    )
    if owners or is_background:
        return
    if not slot._turn_mode_opener:
        slot._others_wrote = True
    if not creator_sent:
        mark_wake_foreign(slot)


def mark_wake_foreign(slot: Any) -> None:
    """Mark *slot* as one someone else wrote in, for its job wakes (``_wake_foreign_wrote``).

    Also ends a restored chat's wait for its kept clean mark (``_wake_mark_restored``,
    read by ``chat_trust_restart``). A change schedules a kept-grant record write, so
    the next boot reads the chat marked. Never raises.
    """
    slot._wake_mark_restored = False
    if getattr(slot, "_wake_foreign_wrote", False) is True:
        return
    slot._wake_foreign_wrote = True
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


def note_steer(
    slot: Any,
    *,
    loop_wake: bool,
    state: Any = None,
    creator_sent: bool = False,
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
    """
    if steer_marks_wake(loop_wake=loop_wake, creator_sent=creator_sent):
        mark_wake_foreign(slot)
    if outside_text or not (creator_sent or _crew_is_owners_alone()):
        slot._turn_foreign_steered = slot._others_wrote = True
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
#: The dashboard state that spawn ran under, set and copied the same way, so the
#: run's deny pass reads the chat it started from on a gateway with no Slack
#: transport (``slack.handler.get_dashboard_state`` is installed only with one).
SPAWN_DASHBOARD_STATE: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "spawn_dashboard_state", default=None
)


#: Whether the sub-agent run whose request the current task asks about takes what a mode
#: answers (:func:`run_takes_mode`), set around each ask (:func:`asking_for_run`): the
#: gateway's approver is handed the run's parent session, never the run.
RUN_TAKES_MODE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "run_takes_mode", default=False
)


@contextlib.contextmanager
def _reset_after(*tokens: contextvars.Token[Any]) -> Iterator[None]:
    """Reset each contextvar to its *tokens* entry on the way out."""
    try:
        yield
    finally:
        for token in reversed(tokens):
            token.var.reset(token)


def spawn_mode(state: Any, follows: bool) -> contextlib.AbstractContextManager[None]:
    """Within it, a run that is started follows its chat's mode when *follows*, and reads
    that chat from *state*."""
    return _reset_after(SPAWN_FOLLOWS_CHAT_MODE.set(follows), SPAWN_DASHBOARD_STATE.set(state))


def asking_for_run(info: Any) -> contextlib.AbstractContextManager[None]:
    """Within it, an approver answers for the sub-agent run *info* (:data:`RUN_TAKES_MODE`)."""
    return _reset_after(RUN_TAKES_MODE.set(run_takes_mode(mode_root(info), info)))


def mode_root(info: Any, state: Any = None) -> str:
    """The session whose mode the sub-agent run *info* follows: the one its spawn tree
    started from, and for a tree a workflow's step started, the one that started the
    workflow run (``workflow_step_mode``). The step's own key where that run is unknown or a
    channel's: neither lends its steps a mode."""
    from kiro_crew.dashboard.workflow_step_mode import step_launch

    root = getattr(info, "root_session_key", "") or getattr(info, "parent_session_key", "") or ""
    launch = step_launch(root, state)
    return root if launch is None or launch.from_channel else launch.session_key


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
        for run in agents.values()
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
        return getattr(newest, "_deny_follows_chat_mode", False) is True
    if not parent_session_key.startswith("dashboard:"):
        from kiro_crew.dashboard.workflow_step_mode import step_launch

        # A workflow's step: as the step itself does.
        launch = step_launch(parent_session_key, state)
        return launch is not None and launch._deny_follows_chat_mode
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


def asking_turn_follows(request: Any, state: Any) -> bool:
    """Whether the turn that sent *request* follows its chat's mode now.

    Only for an internal caller, by the session it presents
    (:func:`spawned_child_follows_chat_mode`): a header alone proves nothing. A route
    reads it when the request arrives, before it awaits anything.
    """
    return request.get("internal_auth") is True and spawned_child_follows_chat_mode(
        state, request.headers.get("X-Session-Key", "")
    )


def run_takes_mode(root_session_key: str, info: Any) -> bool:
    """Whether what a mode answers, or an earlier yes in the chat, may reach the run *info*.

    Under a chat, only a run whose spawn tree started from a turn that follows the chat's
    mode (``info._deny_follows_chat_mode``): never one a card's, an app's, a channel's or a
    teammate's turn started. Never a run an app started itself; one under a scheduled job
    follows the job, whoever made it. Nor one a non-owner's channel turn reached
    (``messaging.owner_grants``), nor one under a workflow run whose starter lends no mode
    (:func:`mode_root`).
    """
    from kiro_crew.apps.app_workflows import is_step_session_key
    from kiro_crew.messaging import owner_grants

    if getattr(info, "app", "") or owner_grants.withheld_of(info):
        return False
    if is_step_session_key(root_session_key):
        return False
    if not root_session_key.startswith("dashboard:"):
        return True
    return getattr(info, "_deny_follows_chat_mode", False) is True


def chat_mode_now(state: Any, slot: Any) -> str:
    """The mode *slot*'s chat is on, as its sub-agents follow it: ``"yolo"``, ``"trust"`` or
    ``""``. An app's expiring grant is no Trust (``grant_answers.on_trust``)."""
    if state.is_yolo_active() and state.yolo_reaches(slot):
        return "yolo"
    # circular import: both reach the chat runner, which imports this.
    from kiro_crew.dashboard.chat_runner import _slot_is_trusted
    from kiro_crew.dashboard.grant_answers import on_trust

    return "trust" if on_trust(slot) and _slot_is_trusted(slot, granted=True) else ""


def root_chat(root_session_key: str, state: Any = None) -> tuple[Any, Any]:
    """``(state, slot)`` of the chat a spawn tree started from, or ``(None, None)``.

    The slot must be a person's chat (:func:`slot_takes_chat_mode`) that no teammate
    may steer (:func:`others_may_steer`).
    """
    if not root_session_key.startswith("dashboard:"):
        return None, None
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

    state = live_dashboard_state(state)
    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(dashboard_slot_key(root_session_key)) if callable(get_slot) else None
    if state is None or slot is None or not slot_takes_chat_mode(slot) or others_may_steer(slot):
        return None, None
    return state, slot


def yolo_passes(key: str | None) -> bool:
    """Whether a live YOLO passes the unlocked deny rule *key* with no card.

    Every one but a rule held for a person and a rule an organisation's policy keeps
    at the YOLO stop. Blocking: it reads config and the keystone.
    """
    if key is None or not deny_override_enabled():
        return False
    return not deny_scope.applies_in(deny_scope.rule_stop(key), deny_scope.STOP_YOLO)


def yolo_waiver_keys() -> frozenset[str]:
    """The refusal key of every rule that is on and that a live YOLO passes
    (:func:`yolo_passes`), for a surface that names its waivers before the gate judges.

    Each rule under its id and its pattern: the gate names either. Without a self-guard
    rule, a governance pin or a companion overlay pattern. Blocking; empty when anything
    cannot be read.
    """
    from kiro_crew.hooks import effective_denied_regexes_from_config

    try:
        patterns = set(effective_denied_regexes_from_config())
        keys = patterns | {rid for p in patterns if (rid := _rule_id_for_pattern(p))}
        stop_of = deny_scope.rule_stops_now()
        return request_waivers(
            frozenset(
                key
                for key in keys
                if not deny_key_is_self_guard(key)
                and not deny_scope.applies_in(stop_of(key), deny_scope.STOP_YOLO)
            )
        )
    except Exception:
        logger.warning("deny rules unreadable; YOLO passes none", exc_info=True)
        return frozenset()


def spawned_child_yolo_waivers(
    root_session_key: str,
    tier: str,
    reason: str,
    state: Any = None,
    answered: set[str] | None = None,
) -> frozenset[str]:
    """The deny-rule key a live YOLO, or an earlier yes, waives for a spawned sub-agent's
    refusal, or none.

    A ``spawn_run`` / ``spawn_sub_agents`` child follows the mode of the chat its
    spawn tree started from (*root_session_key*, :func:`root_chat`): with a live YOLO
    that reaches that chat an unlocked deny rule (:func:`unlocked_deny_key`) is passed
    (:func:`yolo_passes`), and so is one of a kind the owner already said yes to in the
    chat (``session_approvals``). Otherwise the chat shows its override card
    (``child_deny_override``). *answered*, when given, gets which of the two did
    (``"yolo"``, ``"session"``). Blocking: it reads config, governance pins and the
    keystone.
    """
    state, slot = root_chat(root_session_key, state)
    if slot is None:
        return frozenset()
    from kiro_crew.dashboard import grant_answers, session_approvals

    key = unlocked_deny_key(tier, reason)
    if key is None:
        return frozenset()
    if chat_mode_now(state, slot) == grant_answers.ANSWERED_BY_YOLO and yolo_passes(key):
        by = grant_answers.ANSWERED_BY_YOLO
    elif session_approvals.covers(slot, session_approvals.deny_kind(key)) and (
        deny_override_enabled()
    ):
        by = grant_answers.ANSWERED_BY_SESSION
    else:
        return frozenset()
    if answered is not None:
        answered.add(by)
    return frozenset({key})


def run_mode(root_session_key: str, info: Any, *, inherits_auto: bool, state: Any = None) -> str:
    """The approval mode a spawned run answers under now: ``"yolo"``, ``"trust"`` or ``""``.

    ``""`` for a run no mode may answer for (:func:`run_takes_mode`). Under a chat, that
    chat's (:func:`root_chat`). Under a cron or a channel conversation, a live gateway
    YOLO, else ``"trust"`` while the run still holds the ``"auto"`` its parent session
    stored (*inherits_auto*). A memory read; never raises.
    """
    from kiro_crew.safety_override import safety_override

    try:
        if not run_takes_mode(root_session_key, info):
            return ""
        if root_session_key.startswith("dashboard:"):
            state, slot = root_chat(root_session_key, state)
            return chat_mode_now(state, slot) if slot is not None else ""
        # ``gateway --approval yolo``'s grant is not a channel conversation's.
        launch = safety_override().is_cli_launch is True
        if safety_override().is_active() and (root_session_key.startswith("cron:") or not launch):
            return "yolo"
        return "trust" if inherits_auto else ""
    except Exception:
        logger.debug("Could not read a spawned run's mode", exc_info=True)
        return ""


def unattended_yolo_waivers(root_session_key: str, tier: str, reason: str) -> frozenset[str]:
    """The deny-rule key a live gateway YOLO waives for a run no chat shows a card for.

    A cron run or a sub-agent under one has nobody to answer a card, so the gateway's
    YOLO passes what it passes in a chat (:func:`yolo_passes`); with no YOLO the refusal
    stands. Never a run under a messaging channel. Blocking.
    """
    from kiro_crew.safety_override import safety_override

    if not root_session_key.startswith("cron:") or not safety_override().is_active():
        return frozenset()
    key = unlocked_deny_key(tier, reason)
    return frozenset({key}) if key is not None and yolo_passes(key) else frozenset()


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
    override card (``child_deny_override.spawned_child_override``). A run under a cron
    has no such card: only a live gateway YOLO passes its refusal
    (:func:`unattended_yolo_waivers`). None for a run no mode may answer for
    (:func:`run_takes_mode`), when the child's client cannot carry the waiver to its
    transport floor, or for a call that is not one an override may reach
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
    if not run_takes_mode(root_session_key, info):
        return frozenset()
    if root_session_key.startswith("cron:"):
        waived = await asyncio.to_thread(unattended_yolo_waivers, root_session_key, tier, reason)
        if waived:
            ask.deny_answered_by.add("yolo")
        return waived
    if ask.deny_kinds:
        from kiro_crew.dashboard.session_approvals import deny_kind

        key = await asyncio.to_thread(unlocked_deny_key, tier, reason)
        if key and deny_kind(key) in ask.deny_kinds:
            return frozenset({key})
    waived = await asyncio.to_thread(
        spawned_child_yolo_waivers, root_session_key, tier, reason, state, ask.deny_answered_by
    )
    if waived:
        return waived
    from kiro_crew.dashboard.child_deny_override import spawned_child_override

    keep_earlier = ask.deny_commit
    if keep_earlier is not None:
        live, slot = root_chat(root_session_key, state)
        if slot is None or not chat_mode_now(live, slot) or not keep_earlier():
            return frozenset()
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


def asked_work_follows(request: Any, state: Any, *, run_follows: bool) -> bool:
    """Whether work this caller asks of a run follows the chat's mode.

    What a turn asks for follows when the turn does (:func:`asking_turn_follows`, as the
    spawn route judges its caller). What the machine owner asks for from their own
    dashboard keeps what the run has (*run_follows*). Nobody else's does: a Shared Crew
    teammate, an app, a relayed pane, or a channel, cron or teammate turn.
    """
    try:
        if request.get("internal_auth") is True:
            return asking_turn_follows(request, state)
        from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
        from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

        return (
            run_follows
            and not relayed_by_pane(request)
            and is_host_owner_dashboard_request(request)
        )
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

    For a cron run's allowed rules (``cron_deny_allow``) and the rules YOLO passes on a
    surface with no card (:func:`yolo_waiver_keys`), read per request as the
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
