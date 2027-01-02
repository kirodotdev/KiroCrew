"""Tracked-channel history-readability probe.

Slack grants OAuth scopes only at install time. An install without
``groups:history``/``message.groups`` (the default manifest offers them on
commented lines; code channels ask for them) cannot read a tracked private
channel's history, even when the bot receives @mentions there.
The probe makes one
``conversations.history(limit=1)`` capability check per tracked channel,
emitting a log warning (and a dashboard notification) for every channel the
bot token cannot read.

Callers dispatch :func:`warn_unreadable_tracked_channels` as a deferred task
(``asyncio.create_task``) — never on the gateway boot path — at gateway
startup after the Slack socket connects, and whenever a channel is added to
tracking dynamically. Best-effort by design: only definitive Slack error
codes are reported; transient network failures stay silent so a flaky link
never produces a false "reinstall your app" alarm.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable

if TYPE_CHECKING:
    from kiro_crew.slack.client import SlackClientOps

logger = logging.getLogger(__name__)

# Slack error codes that definitively mean the bot token cannot read the
# channel's history under its current OAuth grant:
# - ``missing_scope``: the install lacks a scope (for a private channel that
#   is ``groups:history``, which the default manifest leaves out).
# - ``channel_not_found``: the token cannot see the channel at all (a private
#   channel outside the grant's visibility looks nonexistent to the API).
UNREADABLE_ERRORS = frozenset({"missing_scope", "channel_not_found"})

_REINSTALL_HINT = (
    "With the default manifest in a private channel the bot has joined, an @mention of the bot "
    "still arrives. Messages and thread replies without an @mention do not arrive, and the bot "
    "cannot read earlier messages. If the bot should read the whole private channel, add the "
    "groups:history scope and message.groups event (uncomment both in the bundled manifest) and "
    "reinstall the app. A manifest "
    "from `kirocrew manifest` renames the slash command to /kirocrew-<alias>; "
    "the gateway answers it, and running the `kirocrew config set slack.command` "
    "line it prints keeps later manifest updates on that name (no restart)."
)

_HINT_BY_ERROR = {
    "missing_scope": _REINSTALL_HINT,
    "channel_not_found": (
        "Nothing arrives from a channel the bot has not joined. "
        "Check the channel ID and invite the bot if it is not a member. "
        "Check app permissions only if the channel is private and the bot is already a member."
    ),
}


def log_probe_failure(task: asyncio.Task[dict[str, str]]) -> None:
    """Done-callback for a dispatched probe task: retrieve and log its failure.

    A callback that only discards the task leaves a raised exception
    unretrieved, and asyncio then reports it from the task's finalizer at
    whatever later moment the garbage collector runs.
    """
    if not task.cancelled() and task.exception() is not None:
        logger.warning("Tracked-channel scope probe failed", exc_info=task.exception())


async def warn_unreadable_tracked_channels(
    slack: "SlackClientOps",
    channel_ids: Iterable[str],
    notify: Callable[..., object] | None = None,
) -> dict[str, str]:
    """Probe each tracked channel's history readability; warn on failures.

    Returns ``{channel_id: error_code}`` for every channel the bot token
    cannot read. When *notify* (``DashboardState.notify``-compatible) is
    given and at least one channel is unreadable, one aggregated dashboard
    notification is pushed. Never raises — safe to run fire-and-forget.
    """
    unreadable: dict[str, str] = {}
    for cid in sorted({c for c in channel_ids if c}):
        err = await slack.probe_channel_history(cid)
        if err in UNREADABLE_ERRORS:
            unreadable[cid] = err
            # The rule keys on the word "token" in the format string; the call
            # logs only a channel ID, a Slack error code, and a static hint —
            # no credential is in scope here.
            logger.warning(  # nosemgrep: python-logger-credential-disclosure
                "The bot token cannot read the history of tracked Slack channel %s (%s). %s",
                cid,
                err,
                _HINT_BY_ERROR[err],
            )
    if unreadable and notify is not None:
        groups: dict[str, list[str]] = {}
        for cid, code in unreadable.items():
            groups.setdefault(code, []).append(cid)
        advice = "\n".join(
            f"{', '.join(channels)}: {_HINT_BY_ERROR[code]}" for code, channels in groups.items()
        )
        try:
            notify(
                "agent",
                "Slack: tracked channel(s) unreadable",
                f"The bot cannot read the history of these tracked Slack channels.\n{advice}",
                meta={"channels": sorted(unreadable)},
                waits_on_person=True,
            )
        except Exception:
            logger.debug("scope-probe notification failed", exc_info=True)
    return unreadable


# ── Manifest drift: does the installed app carry what the switches need? ──

#: The install carries every bot scope the rendered manifest asks for.
STATUS_UP_TO_DATE = "up_to_date"
#: At least one required bot scope is missing: update the app and reinstall.
STATUS_NEEDS_UPDATE = "needs_update"
#: Scopes are granted, but Slack answered ``feature_disabled``: the workspace
#: does not have the Slack Code feature (code channels) turned on.
STATUS_FEATURE_DISABLED = "feature_disabled"
#: Slack did not say which scopes the install holds (no ``x-oauth-scopes``
#: header, a network failure, or an error other than a rejected token).
STATUS_UNKNOWN = "unknown"
#: No bot token is stored, so there is no install to compare against.
STATUS_NOT_CONFIGURED = "not_configured"
#: Slack rejected the stored bot token (``invalid_auth`` and friends).
STATUS_TOKEN_REJECTED = "token_rejected"

#: Errors that mean the stored bot token itself is no good.
_TOKEN_ERRORS = frozenset(
    {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired"}
)

#: Slack errors that answer nothing about the feature: try again later, or a
#: token, method or scope refusal that stops the call before the feature gate.
_INCONCLUSIVE_ERRORS = _TOKEN_ERRORS | frozenset(
    {
        "ratelimited",
        "rate_limited",
        "internal_error",
        "fatal_error",
        "service_unavailable",
        "request_timeout",
        "unknown_method",
        "not_allowed_token_type",
        "missing_scope",
    }
)

#: A channel id no workspace issues (``C`` + zeros). Asking
#: ``agents.conversations.listViews`` about it tells whether the feature exists at
#: all without touching any real conversation. A read; it can only fail.
_NO_SUCH_CHANNEL = "C00000000000"


def _slack_error(exc: BaseException) -> str:
    """Slack's ``error`` code from a ``SlackApiError``-shaped exception, else ''."""
    response = getattr(exc, "response", None)
    try:
        return str(response.get("error", "") or "") if response is not None else ""
    except Exception:
        return ""


def _header(headers: Any, name: str) -> str | None:
    """Case-insensitive header lookup over a dict or multidict; None if absent."""
    if not headers:
        return None
    try:
        items = headers.items()
    except Exception:
        return None
    for key, value in items:
        if str(key).lower() == name:
            if isinstance(value, (list, tuple)):
                value = ",".join(str(v) for v in value)
            return str(value)
    return None


def parse_granted_scopes(headers: Any) -> frozenset[str] | None:
    """The bot scopes Slack reports in ``x-oauth-scopes``; None when unreadable."""
    raw = _header(headers, "x-oauth-scopes")
    if raw is None:
        return None
    return frozenset(s.strip() for s in raw.split(",") if s.strip())


@dataclass(frozen=True)
class ManifestStatus:
    """The installed app compared with the manifest the switches need."""

    status: str
    #: Required bot scopes the install does not hold.
    missing_scopes: tuple[str, ...] = ()
    #: Bot scopes the install holds that the current manifest does not ask for.
    extra_scopes: tuple[str, ...] = ()
    #: Slack features answered ``feature_disabled`` (probe or runtime).
    disabled_features: tuple[str, ...] = ()
    #: The Slack app id, when Slack named it (for the App Manifest deep link).
    app_id: str = ""
    team_id: str = ""
    #: Short machine reason for ``unknown`` / ``token_rejected``.
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "missing_scopes": list(self.missing_scopes),
            "extra_scopes": list(self.extra_scopes),
            "disabled_features": list(self.disabled_features),
            "app_id": self.app_id,
            "team_id": self.team_id,
            "reason": self.reason,
        }


async def probe_manifest_status(
    client: Any,
    required_scopes: Iterable[str],
    *,
    known_scopes: Iterable[str] = (),
    probe_code_channels: bool = False,
) -> ManifestStatus:
    """Compare the install behind *client* (a bot-token ``AsyncWebClient``) with
    the manifest's *required_scopes*.

    *known_scopes* is every scope any manifest variant can ask for: an extra
    scope is reported only when it is one of those (a scope the user added to the
    app themselves is theirs, not drift). With *probe_code_channels*, a
    read-only ``agents.conversations.listViews`` on a channel id no workspace
    issues tells "workspace not enabled" (``feature_disabled``) apart from
    "enabled" (any other refusal). Never raises.
    """
    required = frozenset(required_scopes)
    try:
        auth = await client.auth_test()
    except Exception as exc:
        err = _slack_error(exc)
        if err in _TOKEN_ERRORS:
            return ManifestStatus(STATUS_TOKEN_REJECTED, reason=err)
        return ManifestStatus(STATUS_UNKNOWN, reason=err or type(exc).__name__)

    def _field(key: str) -> str:
        try:
            return str(auth.get(key, "") or "")
        except Exception:
            return ""

    team_id = _field("team_id")
    app_id = await _app_id(client, _field("bot_id"))
    granted = parse_granted_scopes(getattr(auth, "headers", None))
    if granted is None:
        return ManifestStatus(
            STATUS_UNKNOWN, app_id=app_id, team_id=team_id, reason="scopes_unreadable"
        )
    # The same install the gateway runs on: a reinstall the user just checked
    # becomes the live capability at once, without waiting for a reconnect.
    from kiro_crew.slack import features

    features.record_granted_scopes(granted)
    missing = tuple(sorted(required - granted))
    extra = tuple(sorted((granted & frozenset(known_scopes)) - required))
    disabled = {f for f, e in features.latched().items() if e == "feature_disabled"}
    if probe_code_channels and "code_channels:manage" in granted:
        answer = await _code_channels_answer(client)
        if answer is True:
            # Reported on the page only: the runtime latch is the connect probe's
            # and the runtime's to set, so a settings-page read never raises a
            # notification or switches a feature off by itself.
            disabled.add("code_channels")
        elif answer is False:
            # A probe that now gets past the gate retires a stale runtime record.
            disabled.discard("code_channels")
            features.clear_latch("code_channels")
        # No answer (a timeout, a rate limit): what is already known stands.
    if missing:
        status = STATUS_NEEDS_UPDATE
    elif disabled:
        status = STATUS_FEATURE_DISABLED
    else:
        status = STATUS_UP_TO_DATE
    return ManifestStatus(
        status,
        missing_scopes=missing,
        extra_scopes=extra,
        disabled_features=tuple(sorted(disabled)),
        app_id=app_id,
        team_id=team_id,
    )


async def _app_id(client: Any, slack_bot_id: str) -> str:
    """The app id behind *slack_bot_id* via ``bots.info`` (needs ``users:read``); '' on failure."""
    if not slack_bot_id:
        return ""
    try:
        info = await client.bots_info(bot=slack_bot_id)
        bot = info.get("bot") or {}
        return str(bot.get("app_id") or "")
    except Exception:
        return ""


async def _code_channels_answer(client: Any) -> bool | None:
    """Slack's answer to the code-channel read: True = ``feature_disabled``,
    False = past the gate (success or any other definitive refusal), None = no
    answer (a transport failure, a rate limit or a Slack-side error)."""
    try:
        await client.api_call(
            "agents.conversations.listViews", params={"channel_id": _NO_SUCH_CHANNEL}
        )
    except Exception as exc:
        err = _slack_error(exc)
        if err == "feature_disabled":
            return True
        if not err or err in _INCONCLUSIVE_ERRORS:
            return None
        return False
    return False


async def _code_channels_refused(client: Any) -> bool:
    """True only when Slack answers the code-channel read with ``feature_disabled``."""
    return await _code_channels_answer(client) is True


async def refresh_capabilities(client: Any, *, probe_code_channels: bool = False) -> None:
    """Re-read what the install can use: the connect-time capability probe.

    Run on every Slack (re)connect. Clears the process latches, records the
    granted bot scopes from ``auth.test``'s ``x-oauth-scopes`` (unknown when the
    header is absent or the token is refused; a call that fails for any other
    reason keeps the scopes last read), and with *probe_code_channels* asks a
    read-only ``agents.conversations.listViews`` whether the workspace has code
    channels at all. Logs one line; never raises.
    """
    from kiro_crew.slack import features

    try:
        features.clear_latch()
        try:
            auth = await client.auth_test()
        except Exception as exc:
            err = _slack_error(exc)
            if err in _TOKEN_ERRORS or err == "not_allowed_token_type":
                # The token itself is refused: nothing it held can be trusted.
                features.record_granted_scopes(None)
            # Otherwise (a network failure, a rate limit, a Slack-side error) the
            # install is unchanged as far as anyone knows: keep the scopes last
            # read, so a reconnect probe that fails does not switch a feature off
            # in the middle of a turn.
            if err == "not_allowed_token_type":
                for feature in features.REQUIRED_SCOPE:
                    features.latch_unavailable(feature, err)
            logger.info("Slack capability probe: scopes unknown (%s)", err or type(exc).__name__)
            return
        granted = parse_granted_scopes(getattr(auth, "headers", None))
        features.record_granted_scopes(granted)
        if (
            granted is not None
            and probe_code_channels
            and features.REQUIRED_SCOPE[features.CODE_CHANNELS] in granted
            and await _code_channels_refused(client)
        ):
            features.latch_unavailable(features.CODE_CHANNELS, "feature_disabled")
        summary = ", ".join(
            f"{f}={'available' if ok else reason}"
            for f in features.REQUIRED_SCOPE
            for ok, reason in [features.availability(f)]
        )
        logger.info("Slack capability probe: %s", summary)
    except Exception:
        logger.debug("Slack capability probe failed", exc_info=True)


def capability_notifier(notify: Callable[..., object] | None) -> Callable[[str, str], None] | None:
    """A ``features.set_capability_notifier`` callback posting one dashboard note."""
    if notify is None:
        return None
    labels = {"agent_sessions": "Agent sessions", "code_channels": "Code channels"}
    reasons = {
        "feature_disabled": "Slack has not enabled this feature for your workspace",
        "missing_scope": "your Slack app is missing a permission it needs; update the "
        "app's manifest from Settings → Messaging Channels → Slack and reinstall it",
        "not_allowed_token_type": "Slack refused the bot token for this feature",
    }

    def _notify(feature: str, error: str) -> None:
        notify(
            "agent",
            f"Slack: {labels.get(feature, feature)} unavailable",
            f"{labels.get(feature, feature)} is on in Settings, but "
            f"{reasons.get(error, error)}. Slack keeps working as before.",
            meta={"feature": feature, "error": error},
            # A permission or a token is the person's to give; a workspace feature is not.
            waits_on_person=error in ("missing_scope", "not_allowed_token_type"),
        )

    return _notify
