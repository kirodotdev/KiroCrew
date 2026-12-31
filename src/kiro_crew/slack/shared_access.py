"""Shared Slack access: the Slack users besides the owner who may drive this Crew.

Off by default. The owner turns ``slack.shared_access.enabled`` on and lists Slack
member ids in ``slack.shared_access.user_ids``. A listed person then works with the
bot as the owner does in DMs, mentions and threads, under the owner's identity:
the owner's files, git and cloud credentials and connected tools. The owner-only
controls stay with :func:`kiro_crew.slack.handler.is_owner`.

``slack.allowed_users`` stays inert: this list is the only one that admits anybody,
so turning the switch on never admits a stale allowlist entry.

A listed id counts once :func:`check` passes it. By default
(``slack.shared_access.verify_with_slack`` off) that needs only a well-formed id
that is not the owner's: Slack is not asked, so a bot, a deactivated account or a
person in another workspace on the list is admitted too. With the flag on, Slack
must confirm it (``auth.test`` and ``users.info``, which needs ``users:read``): a
person, not deactivated, in the bot's own workspace. The list and both switches
are read live on every call, so a removal or a switch-off applies to the next
event. A confirmation is kept for
:data:`CONFIRMED_TTL_SECS` and then asked again; a refusal for
:data:`REFUSED_TTL_SECS`.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from kiro_crew.config.sections_slack import (
    DEFAULT_SHARED_TRUST,
    is_slack_user_id,
    shared_trust_level,
)

logger = logging.getLogger(__name__)

CONFIRMED_TTL_SECS = 600.0
REFUSED_TTL_SECS = 60.0

#: Why an id is not admitted. Closed set: these strings reach the audit log and the
#: settings page.
REASON_OK = "ok"
REASON_MALFORMED = "malformed_id"
REASON_OWNER = "owner"
REASON_NOT_FOUND = "user_not_found"
REASON_BOT = "bot_user"
REASON_DEACTIVATED = "deactivated"
REASON_OTHER_TEAM = "other_workspace"
REASON_UNVERIFIABLE = "unverifiable"
#: Admitted on the owner's list alone: ``verify_with_slack`` is off, Slack was not asked.
REASON_LISTED = "listed"
#: No owner id is saved: nothing can tell the owner's own id apart from anyone else's.
REASON_OWNER_UNSET = "owner_unset"
#: An add by email: Slack has nobody with that email in the bot's workspace.
REASON_EMAIL_NOT_FOUND = "email_not_found"
#: An add by email: the install lacks ``users:read.email``.
REASON_EMAIL_UNAVAILABLE = "email_lookup_unavailable"

#: An email address as the add route takes it: one ``@``, no spaces, a dotted domain.
_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+")


#: What a shared user at the ``chat`` trust level is told where a tool-less turn is not served.
SHARED_CHAT_UNSERVED_TEXT = "This channel cannot answer a chat-only account. Ask the bot's owner."


def is_email(value: str) -> bool:
    """Whether *value* has an email address's shape (what ``users.lookupByEmail`` takes)."""
    return len(value) <= 254 and _EMAIL.fullmatch(value) is not None


@dataclass(frozen=True)
class Verdict:
    """Slack's answer for one listed id."""

    user_id: str
    ok: bool
    reason: str
    name: str = ""
    checked_at: float = 0.0


#: The gateway's bot web client (``slack_sdk`` ``AsyncWebClient``), installed at
#: Slack start. ``None`` until then, and in a process without Slack.
_client: Any = None
_verdicts: dict[str, Verdict] = {}
#: Bumped by :func:`install`: an answer to a lookup begun before a reinstall (a
#: reconnect, maybe to another workspace) is never cached.
_generation = 0
#: Every id admitted as a shared user in this process. Kept after a removal or a
#: switch-off, so a message admitted just before either still meets the owner-only
#: refusals (:func:`was_shared`). One entry per person ever shared.
_ever_shared: set[str] = set()

#: Seam the tests replace.
clock: Callable[[], float] = time.monotonic


def install(client: Any) -> None:
    """Remember the bot web client the gateway checks listed ids with."""
    global _client, _generation
    _client = client
    _generation += 1
    _verdicts.clear()


def reset() -> None:
    """Forget the client and every answer (tests, gateway stop)."""
    install(None)
    _ever_shared.clear()


def _settings(cfg: Any) -> tuple[bool, list[str]]:
    shared = getattr(getattr(cfg, "slack", None), "shared_access", None)
    enabled = getattr(shared, "enabled", False) is True
    ids = getattr(shared, "user_ids", None)
    return enabled, list(ids) if isinstance(ids, list) else []


def verify_with_slack(cfg: Any) -> bool:
    """Whether listed ids must be confirmed by Slack (``slack.shared_access.verify_with_slack``)."""
    shared = getattr(getattr(cfg, "slack", None), "shared_access", None)
    return getattr(shared, "verify_with_slack", False) is True


def listed(cfg: Any, user_id: str) -> bool:
    """Whether the switch is on and *user_id* is on the list (not yet confirmed)."""
    enabled, ids = _settings(cfg)
    return enabled and bool(user_id) and user_id in ids


def listed_ids(cfg: Any) -> list[str]:
    """The listed ids while the switch is on, none while it is off (not yet confirmed)."""
    enabled, ids = _settings(cfg)
    return ids if enabled else []


def trust_level(cfg: Any, user_id: str) -> str:
    """The trust level of a listed shared user: their ``trust_by_user`` entry, else ``trust``.

    ``owner`` runs under the owner's approval mode, ``prompt`` asks for every tool
    call, ``chat`` runs no tools. A missing or unreadable setting reads as the
    fail-safe ``prompt``. Read live, so a change applies to the next message.
    """
    shared = getattr(getattr(cfg, "slack", None), "shared_access", None)
    by_user = getattr(shared, "trust_by_user", None)
    if isinstance(by_user, dict):
        level = shared_trust_level(by_user.get(user_id))
        if level:
            return level
    return shared_trust_level(getattr(shared, "trust", None)) or DEFAULT_SHARED_TRUST


def is_shared_user(cfg: Any, user_id: str, *, owner: bool) -> bool:
    """Whether *user_id* may drive this Crew from Slack as a shared user.

    *owner* is the caller's own owner test for *user_id*: the owner is never a
    shared user, so an owner id on the list changes nothing. True only while the
    switch is on, the id is listed and Slack confirmed it.
    """
    if owner or not listed(cfg, user_id):
        return False
    verdict = _verdicts.get(user_id)
    if verdict is None or not verdict.ok or _stale(verdict):
        return False
    if not _fits(verdict, verify=verify_with_slack(cfg)):
        return False
    _ever_shared.add(user_id)
    return True


def still_confirmed(cfg: Any, user_id: str, *, owner: bool) -> bool:
    """Whether *user_id* is listed NOW and Slack's last answer for them confirmed them.

    :func:`is_shared_user` without its expiry, for a check made where nothing primes
    the answer (a code channel's session judged mid-turn, long after the person's
    message). The list is read live, so the owner removing them, or switching shared
    access off, ends it at once; a refusal from Slack does too, and so does turning
    ``verify_with_slack`` on while only a list-only answer is held.
    """
    if owner or not listed(cfg, user_id):
        return False
    verdict = _verdicts.get(user_id)
    if verdict is None or not verdict.ok:
        return False
    # A Slack-confirmed answer holds in both modes; a list-only one only while Slack is not asked.
    return not (verify_with_slack(cfg) and verdict.reason == REASON_LISTED)


def was_shared(user_id: str) -> bool:
    """Whether *user_id* was admitted as a shared user earlier in this process."""
    return user_id in _ever_shared


def forget(user_id: str) -> None:
    """Drop the answer for *user_id*, so a re-listed id is checked with Slack again."""
    _verdicts.pop(user_id, None)


def _stale(verdict: Verdict | None) -> bool:
    if verdict is None:
        return True
    ttl = CONFIRMED_TTL_SECS if verdict.ok else REFUSED_TTL_SECS
    return clock() - verdict.checked_at >= ttl


#: The answers :func:`check` gives without asking Slack.
_UNASKED_REASONS = frozenset({REASON_LISTED, REASON_MALFORMED, REASON_OWNER})


def is_owner_id(user_id: str, owner_id: str) -> bool:
    """Whether *user_id* is the owner's: the same id, or the same member under Slack's
    other prefix. Only the leading ``U`` or ``W`` may differ; the rest is compared as
    it is, so a ``U`` or ``W`` further in names another member."""
    return bool(owner_id) and (
        user_id == owner_id
        or (user_id[1:] == owner_id[1:] and {user_id[:1], owner_id[:1]} == {"U", "W"})
    )


async def find_by_email(client: Any, email: str) -> tuple[str, str]:
    """``(member id, "")`` for the Slack user with *email*, or ``("", reason)``. Never raises.

    ``users.lookupByEmail`` needs ``users:read.email``; an install without it answers
    ``missing_scope``, which is :data:`REASON_EMAIL_UNAVAILABLE`. The email is never logged.
    """
    if not is_email(email):
        return "", REASON_MALFORMED
    if client is None:
        return "", REASON_UNVERIFIABLE
    try:
        found = await client.users_lookupByEmail(email=email)
    except Exception as exc:
        error = ""
        response = getattr(exc, "response", None)
        if response is not None:
            try:
                error = str(response.get("error", "") or "")
            except Exception:
                error = ""
        if error == "users_not_found":
            return "", REASON_EMAIL_NOT_FOUND
        if error == "missing_scope":
            return "", REASON_EMAIL_UNAVAILABLE
        logger.warning("shared access: could not look up a Slack email (%s)", type(exc).__name__)
        return "", REASON_UNVERIFIABLE
    user = found.get("user") if hasattr(found, "get") else None
    user_id = str(user.get("id") or "") if isinstance(user, dict) else ""
    if not is_slack_user_id(user_id):
        return "", REASON_EMAIL_NOT_FOUND
    return user_id, ""


def _fits(verdict: Verdict, *, verify: bool) -> bool:
    """Whether *verdict* is an answer :func:`check` gives under *verify*.

    A cached answer from before the owner flipped ``verify_with_slack`` is asked
    again: a list-only pass never stands once Slack must confirm, and a Slack
    refusal never stands once it need not.
    """
    if verify:
        return verdict.reason != REASON_LISTED
    return verdict.reason in _UNASKED_REASONS


async def check(client: Any, user_id: str, *, owner_id: str, verify: bool) -> Verdict:
    """Whether *user_id* may be a shared user. Never raises.

    With *verify* off the owner's list is trusted: a well-formed id that is not
    the owner's passes as :data:`REASON_LISTED` and Slack is not called. With it
    on, ``users.info`` names the person and their workspace and ``auth.test`` names
    the bot's. A failed call is :data:`REASON_UNVERIFIABLE`, never a pass.
    """
    now = clock()

    def _no(reason: str, name: str = "") -> Verdict:
        return Verdict(user_id, False, reason, name, now)

    if not is_slack_user_id(user_id):
        return _no(REASON_MALFORMED)
    if is_owner_id(user_id, owner_id):
        return _no(REASON_OWNER)
    if not verify:
        return Verdict(user_id, True, REASON_LISTED, "", now)
    if client is None:
        return _no(REASON_UNVERIFIABLE)
    try:
        auth = await client.auth_test()
        info = await client.users_info(user=user_id)
    except Exception as exc:
        error = ""
        response = getattr(exc, "response", None)
        if response is not None:
            try:
                error = str(response.get("error", "") or "")
            except Exception:
                error = ""
        if error == "user_not_found":
            return _no(REASON_NOT_FOUND)
        logger.warning(
            "shared access: could not check a Slack user (%s: %s)",
            type(exc).__name__,
            error or "no Slack error code",
        )
        return _no(REASON_UNVERIFIABLE)
    user = info.get("user") if hasattr(info, "get") else None
    if not isinstance(user, dict):
        return _no(REASON_NOT_FOUND)
    raw_profile = user.get("profile")
    profile: dict[str, Any] = raw_profile if isinstance(raw_profile, dict) else {}
    label = profile.get("display_name") or profile.get("real_name") or user.get("name") or ""
    name = str(label)[:80]
    bot_team = str(auth.get("team_id") or "") if hasattr(auth, "get") else ""
    if user.get("is_bot") or user.get("is_app_user") or user_id == "USLACKBOT":
        return _no(REASON_BOT, name)
    if user.get("deleted"):
        return _no(REASON_DEACTIVATED, name)
    if not bot_team or str(user.get("team_id") or "") != bot_team:
        return _no(REASON_OTHER_TEAM, name)
    return Verdict(user_id, True, REASON_OK, name, now)


#: What anyone the bot does not answer reads, privately. ``{owner}`` is
#: ``code_channels.surface.owner_name()``.
NOT_AUTHORIZED_TEXT = (
    "⛔ Only {owner} and the people they share Slack access with can use this bot. "
    "The owner adds people in the dashboard: Settings → Messaging Channels → Slack → "
    "Share Slack access."
)
#: What the owner reads for ``/<command> users`` and in the config modal.
ADD_PEOPLE_TEXT = (
    "Add or remove people in the dashboard: Settings → Messaging Channels → Slack → "
    "Share Slack access."
)
#: The reply a shared user gets for an owner-only command or button.
SHARED_OWNER_ONLY_TEXT = "Blocked: Only the bot owner can do that."

#: The buttons a shared user may press: tool approvals (the handler admits only
#: the requester's own prompt, Trust on it included), the review-mode draft of
#: their own turn (the handler admits only the requester or the owner), question
#: cards (an answer is a new message, as if typed; refused in a code channel but the
#: one they opened), Approve / Reject on a helper agent's card in a code channel (the
#: handler admits only the owner or the channel's opener; its Trust stays the
#: owner's) and Stop. Everything else on a card (settings, channels, sessions,
#: resume, link, allowlist) is the owner's.
_SHARED_ACTIONS = frozenset(
    {
        "approve_tool",
        "reject_tool",
        "trust_tool",
        "kc_code_channel_worker_approve",
        "kc_code_channel_worker_reject",
        "mc_stop_confirm",
        "mc_stop_cancel",
        "stop_kill_now",
        "mc_review_approve",
        "mc_review_edit",
        "mc_review_revise",
        "mc_review_cancel",
    }
)
_SHARED_ACTION_PREFIXES = (
    "mc_inline_stop_",
    "mc_tool_approve_",
    "mc_tool_deny_",
    # Deny with reason (``slack.approval_reason``): its handler admits only the
    # person whose turn posted the prompt, as Deny's does.
    "mc_tool_reason_",
    "mc_tool_trust_",
    "options_choice_",
    "options_several",
)


_FORWARDED_BODY = re.compile(
    r"--- UNTRUSTED FORWARDED CONTENT BEGIN \[(\w+)\] ---.*?"
    r"--- UNTRUSTED FORWARDED CONTENT END \[\1\] ---",
    re.DOTALL,
)


def shared_command_refused(user_id: str, text: str, *, modifiers: bool = True) -> bool:
    """Whether *text* from a shared user is a command they may not send.

    A leading ``/`` (after any bot mention) reaches the agent harness's own command
    parser or the dashboard chat's slash commands (``/agent``, ``/model``, ``/goal``,
    ``/tools trust-all``), and a ``!temporary`` / ``!incognito`` modifier keeps the
    owner's own record from holding the turn. Both are the owner's. False for the
    owner and for anyone who is not a shared user.

    The modifier scan reads only the person's own words: a forwarded message's
    fenced body is someone else's, and with *modifiers* False (a card's
    model-authored label) only the leading ``/`` is judged.
    """
    # circular import: slack.handler composes the access module that imports this one.
    from kiro_crew.messaging import privacy_mode
    from kiro_crew.slack import handler

    if not handler.is_shared_listed(user_id):
        return False
    stripped = text.lstrip()
    if stripped.startswith("<@") and ">" in stripped:
        stripped = stripped[stripped.index(">") + 1 :].lstrip()
    if stripped.startswith("/"):
        return True
    return modifiers and bool(privacy_mode.strip_tokens(_FORWARDED_BODY.sub("", text))[1])


def shared_action_permitted(action_id: str) -> bool:
    """Whether a shared user may press the button *action_id* at all.

    A tool-approval press (Trust included) is let through to its handler, which
    knows the pending prompt and admits only the person whose turn posted it.
    """
    return action_id in _SHARED_ACTIONS or action_id.startswith(_SHARED_ACTION_PREFIXES)


async def prime_shared_user(user_id: str, orch: Any = None) -> None:
    """:func:`prime` with the gateway's live config (read through *orch*). Never raises."""
    # circular import: slack.handler composes the access module that imports this one.
    from kiro_crew.slack import handler

    if not user_id or handler.is_owner(user_id):
        return
    try:
        await prime(handler.slack_cfg(orch), user_id, owner_id="")
    except Exception:
        logger.warning("shared access: check of a listed user failed", exc_info=True)


async def lookup(
    client: Any, user_id: str, *, owner_id: str, verify: bool, refresh: bool = False
) -> Verdict:
    """The answer for *user_id* under *verify*, from the cache while it is fresh.

    The settings page reads it to show each person's name; an add passes
    ``refresh=True`` so the id is checked now. The answer is kept for the gate too.
    """
    cached = _verdicts.get(user_id)
    # The owner test runs before the cache: an id confirmed while no owner was saved
    # (or another one was) is the owner's now, and never counts as someone shared with.
    if is_owner_id(user_id, owner_id):
        return Verdict(user_id, False, REASON_OWNER, cached.name if cached else "", clock())
    if not refresh and not _stale(cached) and cached is not None and _fits(cached, verify=verify):
        return cached
    generation = _generation
    verdict = await check(client, user_id, owner_id=owner_id, verify=verify)
    # Kept for the gate only when *client* is the bot the gateway runs on: an answer
    # from other credentials (a token saved but not yet live) names another
    # workspace, so the gateway checks the id with its own client instead.
    if _same_bot(client) and generation == _generation:
        _verdicts[user_id] = verdict
    return verdict


def _same_bot(client: Any) -> bool:
    """Whether *client* speaks for the bot the gateway's Slack connection runs on."""
    if _client is None or client is None:
        return False
    if client is _client:
        return True
    token = getattr(client, "token", None)
    return bool(token) and token == getattr(_client, "token", None)


async def prime(cfg: Any, user_id: str, *, owner_id: str) -> None:
    """Check a listed *user_id* with Slack when its last answer is missing or old.

    Called on the event path before the synchronous gates read
    :func:`is_shared_user`, so a newly listed person is admitted on their first
    message. A no-op for the owner, an unlisted id and a fresh answer.
    """
    if not user_id or user_id == owner_id or not listed(cfg, user_id):
        return
    verify = verify_with_slack(cfg)
    cached = _verdicts.get(user_id)
    if cached is not None and not _stale(cached) and _fits(cached, verify=verify):
        return
    generation = _generation
    verdict = await check(_client, user_id, owner_id=owner_id, verify=verify)
    # Re-read: the list may have changed while Slack answered, and a reinstall
    # (reconnect) since the lookup began voids its answer.
    if listed(cfg, user_id) and generation == _generation:
        _verdicts[user_id] = verdict
