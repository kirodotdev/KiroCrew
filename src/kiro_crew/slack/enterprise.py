"""Slack Enterprise Grid workspace validation (default-open).

Optionally restricts the bot to specific Enterprise Grid workspaces when
an operator configures ``slack.allowed_enterprise_ids``.  With no
allowlist configured (the default), all workspaces are accepted — this
is an opt-in restriction, not a hardcoded one.

Two layers of defence:
1. ``validate_enterprise()`` at gateway startup — calls ``auth.test``,
   caches the validated ``team_id``, and (when an allowlist is
   configured) blocks workspaces outside the allowlist.
2. ``check_message_origin()`` on every incoming message — compares the
   event's ``team`` field against the cached value (zero-cost in-memory
   check, no API call).  Catches hot-swap of ``.env`` tokens while the
   gateway is running.  Allows everything when no allowlist is set.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Container

from kiro_crew.config.loader import (
    ConfigReadError,
    config_local_path,
    config_path,
    read_config_for_update,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

# Cached at startup by validate_enterprise().  Checked per-message by
# check_message_origin().  Module-level — safe because the gateway runs
# in a single asyncio event loop.
_validated_team_id: str = ""
_validated_enterprise_id: str = ""

# The gateway's OWN bot_id, from the same startup ``auth.test`` response.
# Consulted by the trusted-bot admission in ``events.py`` so an operator who
# mistakenly lists this gateway's own bot id in ``slack.trusted_bot_ids``
# cannot make the gateway reply to itself in a loop.  Empty when auth.test
# was unavailable — the admission then fails CLOSED (trusts nobody), because
# a trust feature without verifiable self identity cannot apply its
# self-exclusion.
_validated_self_slack_bot_id: str = ""

# The gateway's own Slack USER id (``auth.test`` ``user_id``), the id a human
# writes as ``<@U…>`` to address this bot. Empty when auth.test was unavailable;
# consumers must then skip any check that needs it (no behaviour change).
_validated_self_user_id: str = ""

# Set of team_ids accepted by check_message_origin().  Contains the
# validated team_id plus any workspace IDs explicitly listed in
# ``slack.allowed_enterprise_ids`` config — populated once during
# validate_enterprise() so per-message checks remain pure in-memory
# lookups.  See ``_load_allowed_team_ids``.
_allowed_team_ids: set[str] = set()

# True when the operator configured a non-empty
# ``slack.allowed_enterprise_ids`` allowlist.  When False (the default),
# both validate_enterprise() and check_message_origin() are default-open.
_allowlist_configured: bool = False

# The operator's OWN ``slack.allowed_enterprise_ids`` entries, without the
# validated team_id ``_load_allowed_team_ids`` unions in.  Kept apart from
# ``_allowed_team_ids`` because the two gates below match this list against two
# DIFFERENT id spaces, so telling the operator which of their entries can act on
# which gate needs their entries alone -- see ``_diagnose_allowlist_id_spaces``.
_configured_ids: set[str] = set()


def _is_enterprise_id(value: str) -> bool:
    """Whether *value* is an org-level Enterprise Grid id rather than a workspace.

    Slack ids are prefixed by kind: ``E`` for an Enterprise Grid org, ``T`` for
    a workspace.  ``_read_allowlist`` already admits only those two prefixes, so
    "not an enterprise id" means "a workspace id" for anything that reached here.
    """
    return value.startswith("E")


def _diagnose_allowlist_id_spaces(configured: set[str], admitted: set[str]) -> None:
    """Warn when the operator's entries arm a gate none of them can satisfy.

    The two gates read the SAME ``slack.allowed_enterprise_ids`` list and match
    it against two DISJOINT id spaces, and only the second one decides whether a
    DM is answered:

    * :func:`validate_enterprise` compares ``enterprise_id or team_id``, so on
      Enterprise Grid an org-level ``E…`` entry satisfies startup and the boot
      logs ``Enterprise validation OK``.
    * :func:`check_message_origin` compares the event's workspace id --
      ``events.py`` sets ``event["team"]`` from the Socket Mode envelope's
      ``team_id`` -- and an ``E…`` id can never equal one, so an org entry
      admits no message.

    So an allowlist holding only the org id is armed (any entry leaves
    default-open) with nothing inbound able to match it: every DM is denied
    while startup reports success, which is strictly worse than configuring
    nothing.  Listing the org id is the natural reading of the field's name, so
    an operator reaches that state by following the config, and the only origin
    still admitted is the install workspace they never listed.

    Deliberately DIAGNOSTIC.  It admits nothing extra and narrows nothing:
    quietly treating an ``E…`` entry as org-wide admission would widen a
    security allowlist whose whole purpose is keeping another Grid workspace
    out, and this module refuses every other silent widening for the same
    reason.  The remedy is the operator's, so the message names it.

    Silent when the operator ALSO listed workspace ids: the ``E…`` entry is then
    redundant rather than load-bearing, inbound works, and warning every boot
    about a harmless entry would train operators to ignore the line that matters.
    """
    enterprise_entries = sorted(i for i in configured if _is_enterprise_id(i))
    workspace_entries = sorted(i for i in configured if not _is_enterprise_id(i))
    if not enterprise_entries or workspace_entries:
        return

    still_admitted = sorted(i for i in admitted if not _is_enterprise_id(i))
    logger.warning(
        "slack.allowed_enterprise_ids lists only org-level Enterprise Grid "
        "id(s) (%s). Those satisfy startup validation, but every inbound "
        "message is matched on the WORKSPACE team_id Slack puts in the event "
        "envelope, which an E-prefixed id can never equal — so they admit no "
        "inbound message and every DM is denied. Inbound is admitted only "
        "from: %s. Add each child workspace's T… id to the same list, "
        "alongside the org id (Grid needs both: the org id is what startup "
        "checks, the workspace ids are what messages are checked against).",
        ", ".join(enterprise_entries),
        ", ".join(still_admitted) or "no workspace at all",
    )
    sel().log_api_access(
        caller="gateway",
        operation="slack.allowed_team_ids_load",
        outcome="allowed",
        source="startup",
        resources=f"enterprise_only_entries={len(enterprise_entries)}",
        error="allowlist_admits_no_inbound_workspace",
    )


def _read_allowlist() -> tuple[set[str] | None, str]:
    """Read ``slack.allowed_enterprise_ids`` from config, or refuse the config.

    Returns ``(ids, "")`` on a usable config, or ``(None, reason)`` when the
    config cannot be honoured and the caller must fail CLOSED.

    **One reader.** The same validated read decides BOTH "is this config
    usable" and "what is the allowlist", so the two answers can never
    disagree.  Asking ``KiroCrewConfig.load()`` for the value while probing the
    file separately for health is what let malformed input reopen the
    allowlist: ``load()`` normalizes bad input away at several points and
    returns a defaults-shaped object, which is indistinguishable from "the
    operator configured nothing" -- and "configured nothing" means
    default-open.  Every shape below was a distinct door into that one room.

    A shape is refused when the operator clearly asked for a restriction we
    cannot honour, and accepted when it is genuinely absent:

    * unreadable / non-object file -> refuse (``ConfigReadError``)
    * a symlink whose target is missing -> refuse; the link is a configuration
      artifact, so config was meant to be here and is merely unavailable. This
      is deliberately NOT the same as the absent-file case below: no file at all
      means none was ever written, which is a fresh install.
    * absent file -> skip; an absent config is genuinely unconfigured
    * ``slack`` present but not an object -> refuse (``load()`` would coerce it
      to ``{}`` and drop the allowlist)
    * ``allowed_enterprise_ids`` absent -> skip, nothing configured here
    * present but not a list -> refuse (``load()`` iterates it, so a bare
      string yields per-character entries)
    * present and non-empty, but NO entry survives validation -> refuse; the
      operator asked for a restriction and none of it is usable, and silently
      collapsing to empty would mean default-open

    Mixed valid/invalid entries keep the valid ones, matching the loader: that
    narrows the allowlist rather than widening it, so it is not a widening
    door and dropping the operator's working ids would be a regression.

    ``config.local.json`` REPLACES the base list when it carries the key, which
    is what ``_deep_merge`` does to a list value -- so the overlay is applied
    last here too.
    """
    ids: set[str] = set()
    for path in (config_path(), config_local_path()):
        # A symlink whose target is GONE is not an absent config. The link is
        # itself a configuration artifact, so the operator meant config to live
        # here and it is currently unavailable -- which must not be read as
        # permission. ``exists()`` follows the link, so this is true ONLY when
        # the target is missing; an intact symlink pointing at a file that
        # happens to hold ``{}`` still reads as genuinely unconfigured below.
        if path.is_symlink() and not path.exists():
            return None, f"{path.name}: symlink target is missing"
        try:
            raw = read_config_for_update(path)
        except ConfigReadError as e:
            return None, str(e)
        if not raw:
            continue
        if "slack" not in raw:
            continue
        slack = raw["slack"]
        if not isinstance(slack, dict):
            return None, f"{path.name}: 'slack' is not a JSON object"
        if "allowed_enterprise_ids" not in slack:
            continue
        entries = slack["allowed_enterprise_ids"]
        if not isinstance(entries, list):
            return None, (
                f"{path.name}: slack.allowed_enterprise_ids is "
                f"{type(entries).__name__}, expected a list"
            )
        # Same per-entry filter the loader applies: Slack enterprise/team ids.
        usable = {
            e for e in entries if isinstance(e, str) and (e.startswith("E") or e.startswith("T"))
        }
        if entries and not usable:
            return None, (
                f"{path.name}: slack.allowed_enterprise_ids has "
                f"{len(entries)} entr{'y' if len(entries) == 1 else 'ies'} but "
                f"none is a usable Slack id"
            )
        ids = usable
    return ids, ""


def _load_allowed_team_ids() -> bool:
    """Populate ``_allowed_team_ids`` from validated state + config.

    Called by ``validate_enterprise()`` after the validated team_id has
    been cached.  The result includes:
      - the validated team_id (from ``auth.test``)
      - every entry in ``slack.allowed_enterprise_ids`` config

    On Enterprise Grid, ``auth.test`` returns BOTH an org-level
    ``enterprise_id`` (``E…``) and the install workspace's ``team_id`` (``T…``),
    while per-message events carry the child workspace ``team_id`` the message
    was sent in.  The two gates therefore need DIFFERENT entries from this one
    list, and a Grid operator needs both kinds in it:
    :func:`validate_enterprise` checks the ``enterprise_id``, so the org id must
    be listed or startup refuses; :func:`check_message_origin` checks each
    event's workspace id, so every child workspace id must be listed or its
    messages are denied.  :func:`_diagnose_allowlist_id_spaces` warns when only
    one of the two kinds is present, because each omission fails in a way the
    other does not explain.

    Sets ``_allowlist_configured`` based on whether the operator supplied
    any ``slack.allowed_enterprise_ids`` entries.  When none are
    configured the module stays default-open.

    Fail-closed on a degraded read: the allowlist value and the "is this config
    usable" judgement both come from :func:`_read_allowlist`, which documents
    that invariant and why it matters. When that read refuses the config, this
    function keeps ``_allowlist_configured`` True and admits NOTHING, and
    SEL-audits it, rather than silently widening the allowlist. Not even the
    validated team_id: which authenticated workspace is allowed is the very
    question the unreadable allowlist would have answered.

    Returns True when the read was DEGRADED (refused). The caller must honour
    that: no other source of ids -- including ones the caller derived from its
    own ``KiroCrewConfig.load()`` -- may widen the allowlist afterwards, or the
    refusal made here is silently undone one level up.
    """
    global _allowed_team_ids, _allowlist_configured, _configured_ids
    allowed: set[str] = set()
    if _validated_team_id:
        allowed.add(_validated_team_id)

    configured: set[str] | None
    try:
        configured, refusal = _read_allowlist()
    except Exception:
        configured, refusal = None, "unexpected error reading config"
        logger.exception(
            "Failed to read slack.allowed_enterprise_ids; failing closed " "with no origin admitted"
        )

    if configured is None:
        # The config cannot be honoured: unreadable, or a shape whose meaning
        # we cannot determine. An empty allowlist is indistinguishable from
        # "operator configured none", and "configured none" means default-open,
        # so guessing here is guessing in the WIDENING direction. Fail CLOSED:
        # keep the allowlist "configured" and admit NOTHING, and SEL-audit it.
        #
        # Deliberately NOT the validated team_id. Deciding WHICH authenticated
        # workspace is allowed is this allowlist's entire job, so answering
        # "whichever one just authenticated" is circular -- it trusts exactly
        # the thing being checked, and it reports success while doing so. On a
        # non-Grid workspace it is also permissive: the candidate checked below
        # is the bare team_id, which would be the one id admitted here, so a bot
        # token pointing at a FOREIGN workspace would validate against itself
        # and defeat the operator's restriction. The token lives in .env / the
        # environment while the allowlist lives in config.json, so those are
        # separate write surfaces -- an env-only token swap needs no file edit,
        # and the unreadable config can be an independent accident.
        #
        # Admitting nothing makes the caller's own candidate check refuse
        # startup, and makes check_message_origin() deny every origin.
        _allowlist_configured = True
        allowed = set()
        _configured_ids = set()
        logger.error(
            "slack.allowed_enterprise_ids could not be read (%s); "
            "failing closed with no origin admitted",
            refusal,
        )
        sel().log_api_access(
            caller="gateway",
            operation="slack.allowed_team_ids_load",
            outcome="denied",
            source="startup",
            error="config_load_degraded_fail_closed",
        )
        _allowed_team_ids = allowed
        return True
    elif configured:
        # Every config file read cleanly and the operator configured an
        # allowlist.
        _allowlist_configured = True
        allowed.update(configured)
        _configured_ids = set(configured)
    else:
        # Genuinely unconfigured: no config file, or a clean file with no
        # allowlist entries.  Stay default-open exactly as before.
        _allowlist_configured = False
        _configured_ids = set()

    _allowed_team_ids = allowed
    _diagnose_allowlist_id_spaces(_configured_ids, allowed)
    return False


def reload_allowed_team_ids() -> bool:
    """Re-read ``slack.allowed_enterprise_ids`` after a config write.

    The hot-apply entry point for the allowlist: a write from the dashboard, the
    CLI or ``$EDITOR`` must narrow (or widen) admission without a gateway
    restart, and ``check_message_origin`` reads the module cache this refills.

    Deliberately re-runs :func:`_load_allowed_team_ids` rather than taking the
    caller's reloaded config, because that function's validated read is the SOLE
    source of the allowlist -- a caller's ``KiroCrewConfig.load()`` snapshot
    normalizes bad input away and would reopen the allowlist it is meant to
    narrow (the two-reader widening this module documents at length). So a
    degraded read still fails CLOSED here: the allowlist stays "configured" and
    admits nothing until the file is readable again.

    Runs blocking file I/O (the config read), so callers on the event loop must
    dispatch it to a thread. Returns True when the read was DEGRADED.

    Runs whether or not a workspace has been validated yet. Before validation
    the module is default-open (nothing has populated the cache), so a reload
    that skipped this state would leave an operator's freshly written allowlist
    unapplied and every workspace admitted; :func:`_load_allowed_team_ids`
    already handles the unvalidated case -- it adds the validated team id only
    when there is one and enforces the configured ids regardless -- and
    ``validate_enterprise()`` re-runs it once the workspace is known.
    """
    # Waits for an in-flight validation, then reads the file as it is now.
    with _state_lock:
        degraded = _load_allowed_team_ids()
    if degraded:
        logger.error(
            "slack.allowed_enterprise_ids reload read a degraded config; "
            "admitting no origin until it is readable"
        )
    else:
        logger.info(
            "slack.allowed_enterprise_ids reloaded (%d id(s) admitted, allowlist %s)",
            len(_allowed_team_ids),
            "configured" if _allowlist_configured else "unconfigured",
        )
    sel().log_api_access(
        caller="config",
        operation="slack.allowed_team_ids_reload",
        outcome="denied" if degraded else "allowed",
        source="config",
        error="config_load_degraded_fail_closed" if degraded else "",
    )
    return degraded


def _governance_posture_permits_workspace(enterprise_id: str, team_id: str) -> bool:
    """Check the workspace against ``channels.posture.slack.allowed_enterprise_ids``.

    The governance ``channels`` ScopedMap may carry a policy-only ``posture`` for
    the ``slack`` member pinning ``allowed_enterprise_ids`` (and/or
    ``allowed_team_ids``) — an enterprise ceiling the agent cannot edit. We query
    it via ``governance_permits("channels", "slack/<leaf>:<value>")`` for each
    candidate id. Default-open (True) when no policy / no posture governs it, so a
    standalone host is unaffected. Fail-closed (deny) on ANY error — a
    PlatformCompositionError (a host that could not compose its companion) OR any
    other unexpected error → deny; a governance error must not
    silently permit a workspace the operator's posture would restrict.
    """
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        from kiro_crew.platform.governance_profiles import governance_permits

        # An empty session key resolves policy-only — exactly the ceiling we want:
        # the posture is policy-only (Rule 6 rejects a profile carrying it), so a
        # surface-bound profile must NOT additionally intersect here.  (The degrade
        # audit below uses the _host surface only for honest SEL attribution.)
        for leaf, value in (
            ("allowed_enterprise_ids", enterprise_id),
            ("allowed_team_ids", team_id),
        ):
            if not value:
                # An EMPTY id (Slack returns enterprise_id="" for every
                # non-Enterprise-Grid workspace, the common case) cannot satisfy
                # an explicitly-pinned allowlist, so it must fail CLOSED when the
                # leaf is pinned — otherwise an operator's un-weakenable
                # allowed_enterprise_ids ceiling is silently bypassed.  Probe the
                # posture with a sentinel that no real id can equal: if the leaf
                # is an allow-mode allowlist the sentinel is DENIED (pinned →
                # close); if the leaf is ungoverned / deny-mode / allow-any the
                # sentinel PERMITS (not pinned → the empty id is fine, skip).
                probe = governance_permits("channels", f"slack/{leaf}:\x00__unpinned_probe__")
                if not getattr(probe, "permitted", True):
                    return False
                continue
            decision = governance_permits("channels", f"slack/{leaf}:{value}")
            if not getattr(decision, "permitted", True):
                return False
        return True
    except PlatformCompositionError:
        raise
    except Exception:
        # Fail CLOSED: a governance evaluation error must DENY the
        # workspace, not silently permit it.  session
        # key=_host so the degrade SEL records the honest "host" surface (this
        # in-process admission check is not driven by a Slack session).
        try:
            from kiro_crew.platform.governance_profiles import (
                HOST_SESSION_KEY,
                audit_governance_degraded,
            )

            audit_governance_degraded(
                "slack_enterprise_posture",
                session_key=HOST_SESSION_KEY,
                scope="channels.posture",
                failed_closed=True,
            )
        except Exception:
            logger.debug("governance degrade audit unavailable", exc_info=True)
        return False


#: What the gateway had validated when a re-validation started, as
#: ``(allowlist configured, allowed team ids, self bot id, self user id)``, or
#: None. The validation clears the live state while its ``auth.test`` runs (off
#: the event loop), so :func:`check_message_origin` and the self-identity
#: readers answer from this until the new state is set: a Slack reconnect never
#: opens an armed allowlist, nor forgets who the bot is, even for a moment.
_revalidation_hold: tuple[bool, frozenset[str], str, str] | None = None
#: Orders a validation against an allowlist reload (both run off the event
#: loop): a reload waits for an in-flight validation and then re-reads the file,
#: so an older validation can never publish over a newer reload's restriction.
#: shortcut: a reload waits out the validation's ``auth.test`` (bounded by the
#: Slack client's own timeout); move the read off the lock if that ever matters.
_state_lock = threading.RLock()


def validate_enterprise(
    bot_token: str,
    *,
    extra_ids: set[str] | None = None,
) -> bool:
    """:func:`_validate_enterprise_unheld`, holding an armed restriction while it runs."""
    global _revalidation_hold
    with _state_lock:
        _revalidation_hold = (
            _allowlist_configured,
            frozenset(_allowed_team_ids),
            _validated_self_slack_bot_id,
            _validated_self_user_id,
        )
        try:
            return _validate_enterprise_unheld(bot_token, extra_ids=extra_ids)
        finally:
            _revalidation_hold = None


def _validate_enterprise_unheld(
    bot_token: str,
    *,
    extra_ids: set[str] | None = None,
) -> bool:
    """Validate the configured workspace (default-open).

    Calls ``auth.test`` to cache ``team_id`` and ``enterprise_id`` so
    ``check_message_origin()`` can verify each incoming message without
    an API call.

    Default-open: returns True for any workspace unless the operator
    configured an allowlist via ``slack.allowed_enterprise_ids``, in which
    case the workspace's enterprise_id must appear in that allowlist.  Logs
    the result to SEL for audit.

    ``extra_ids`` does NOT contribute to the admitted set, on any path. Callers
    pass their own ``KiroCrewConfig.load()`` snapshot of
    ``slack.allowed_enterprise_ids`` -- the same key :func:`_read_allowlist`
    reads here, taken earlier, so this read is never older and the snapshot can
    only differ by holding ids the operator has since REMOVED. Honouring it
    would either re-admit those ids or, on the ``auth.test``-failure path,
    manufacture a restriction the file says does not exist. So the validated
    read is the sole source of the allowlist and the snapshot is ignored
    (logged when it disagrees). The parameter is kept because it is part of the
    :class:`~kiro_crew.platform.interfaces.SlackEnterpriseGate` protocol, which
    another edition implements against a different allowlist source.
    """
    global _validated_team_id, _validated_enterprise_id, _allowed_team_ids
    global _allowlist_configured, _validated_self_slack_bot_id, _configured_ids
    global _validated_self_user_id

    # Clear stale state before re-validating.
    _validated_team_id = ""
    _validated_enterprise_id = ""
    _allowed_team_ids = set()
    _allowlist_configured = False
    _validated_self_slack_bot_id = ""
    _validated_self_user_id = ""
    _configured_ids = set()

    extra = extra_ids or set()

    try:
        from kiro_crew.slack.web_api import sync_web_client

        client = sync_web_client(bot_token)
        resp = client.auth_test()
    except Exception:
        # auth.test failed (missing slack_sdk or API error): the workspace
        # identity cannot be verified.  Whether we fail open or closed
        # depends on whether an allowlist is configured.
        #
        # An allowlist is configured if extra_ids was passed OR the
        # operator set slack.allowed_enterprise_ids in config.  Reading
        # config here cannot rely on auth.test having succeeded, so check
        # it directly -- through the SAME validated reader
        # ``_load_allowed_team_ids`` uses, so the two call sites cannot
        # disagree about whether a restriction exists.
        #
        # A config we cannot read counts as "a restriction may be in force".
        # Swallowing the error and leaving ``configured`` empty would make an
        # unreadable config indistinguishable from "no allowlist", and that
        # branch ACCEPTS an unverifiable workspace -- the same silent widening
        # this module exists to prevent, reached from the auth.test-failure
        # path instead of the startup path.
        # Guarded exactly like ``_load_allowed_team_ids``' call: an unexpected
        # exception from the reader (not just ConfigReadError -- e.g. a
        # RecursionError from pathologically nested JSON) must degrade to
        # "config unreadable" and fail CLOSED, not escape into
        # ``init_socket_mode()`` and take the gateway down. The pre-fix code
        # here wrapped its own read in ``except Exception``; keeping that
        # blanket guard at one call site and not the other would be an
        # asymmetry, and this branch is the one reached while Slack is already
        # failing.
        try:
            ids, refusal = _read_allowlist()
        except Exception:
            ids, refusal = None, "unexpected error reading config"
            logger.exception(
                "Failed to read slack.allowed_enterprise_ids while handling "
                "an auth.test failure; failing closed"
            )
        config_unreadable = ids is None
        if config_unreadable:
            logger.error(
                "slack.allowed_enterprise_ids could not be read (%s) while "
                "handling an auth.test failure; failing closed",
                refusal,
            )
        # ``extra`` is deliberately NOT unioned in. It is the caller's earlier
        # snapshot of this same key, so an id it holds that the read did not
        # return is one the operator REMOVED -- and using it here would
        # manufacture a restriction the file says does not exist, refusing
        # startup on a workspace nobody restricted. The file decides, including
        # when it decides to list nothing. An unreadable file is still refused
        # below via ``config_unreadable``: that is a config we cannot honour,
        # which is not the same as one that honestly lists no restriction.
        allowlist = ids or set()

        if allowlist or config_unreadable:
            # FAIL CLOSED: an operator restriction is in force but the
            # workspace identity could not be verified.  Accepting an
            # unverifiable workspace against an explicit allowlist would
            # silently bypass the restriction.  check_message_origin()
            # also denies because no validated team_id was cached.
            _allowlist_configured = True
            _allowed_team_ids = set(allowlist)
            logger.error(
                "Enterprise validation FAILED: auth.test unavailable and an "
                "allowlist is configured; cannot verify workspace identity."
            )
            sel().log_api_access(
                caller="gateway",
                operation="slack.enterprise_validation",
                outcome="denied",
                source="startup",
                error="auth_test_unavailable_with_allowlist",
            )
            return False

        # Default-open: no allowlist configured, so a missing slack_sdk or
        # auth.test failure must not block startup.  Without cached state,
        # check_message_origin() stays default-open too.
        logger.warning("Enterprise validation: auth.test unavailable; " "continuing default-open")
        sel().log_api_access(
            caller="gateway",
            operation="slack.enterprise_validation",
            outcome="allowed",
            source="startup",
            error="auth_test_unavailable",
        )
        return True

    enterprise_id = resp.get("enterprise_id", "")
    team_id = resp.get("team_id", "")
    team = resp.get("team", "")
    url = resp.get("url", "")

    # Cache for per-message checks (populates _allowlist_configured from
    # slack.allowed_enterprise_ids config).
    _validated_team_id = team_id
    _validated_enterprise_id = enterprise_id
    # auth.test on a bot token also names the bot's OWN bot_id; cache it so
    # the trusted-bot admission can refuse the gateway's own id (self-reply
    # loop guard). str() defends against a non-string field in a degraded
    # response.
    _validated_self_slack_bot_id = str(resp.get("bot_id") or "")
    _validated_self_user_id = str(resp.get("user_id") or "")
    degraded = _load_allowed_team_ids()
    if extra and degraded:
        # The config read REFUSED, and ``extra`` is the caller's own
        # ``KiroCrewConfig.load()``-derived value -- which degrades a torn
        # overlay by DROPPING it, yielding the pre-overlay BASE list. Unioning
        # it here would re-admit exactly the origins the operator removed in
        # that overlay, undoing the refusal `_load_allowed_team_ids` just made:
        # the same two-reader widening, with the CALLER as the second reader.
        # The allowlist stays configured and admits nothing.
        logger.error(
            "slack.allowed_enterprise_ids could not be read; ignoring %d "
            "caller-supplied id(s) rather than widening a degraded allowlist",
            len(extra),
        )
        sel().log_api_access(
            caller="gateway",
            operation="slack.enterprise_validation",
            outcome="denied",
            source="startup",
            error="extra_ids_ignored_on_degraded_config",
        )
    elif extra:
        # The read SUCCEEDED, so it is authoritative and ``extra`` cannot add
        # anything legitimate to it: ``extra`` is the caller's EARLIER
        # ``KiroCrewConfig.load()`` snapshot of the same
        # ``slack.allowed_enterprise_ids`` key, and this read is never older.
        # So an id in ``extra`` that the validated read did not return is an id
        # REMOVED from the file since the snapshot was taken, and unioning it
        # would undo that removal -- the two-reader widening again, with the
        # CALLER as the second reader and a stale snapshot as the wider read.
        # The file decides, including when it decides to list nothing.
        # Logged, not SEL-audited: ignoring the snapshot grants and denies
        # nothing by itself, and the access decision is audited below once the
        # candidate has actually been checked. Auditing here would have to name
        # an outcome before one exists.
        stale = extra - _allowed_team_ids
        if stale:
            logger.warning(
                "Ignoring %d caller-supplied slack.allowed_enterprise_ids "
                "value(s) that the validated read did not return: the "
                "allowlist was narrowed after the caller's config snapshot",
                len(stale),
            )

    # Default-open unless the operator configured an allowlist.
    if _allowlist_configured:
        candidate = enterprise_id or team_id
        if candidate not in _allowed_team_ids:
            logger.error(
                "Enterprise validation FAILED: enterprise_id=%s (team=%s) "
                "is not in slack.allowed_enterprise_ids.",
                enterprise_id,
                team,
            )
            if enterprise_id and not any(_is_enterprise_id(i) for i in _configured_ids):
                # The other half of the id-space split ``_diagnose_allowlist_id_spaces``
                # warns about, reached from the opposite direction: on Grid this
                # gate checks the ORG id, so an allowlist of child workspace ids
                # alone refuses startup and disables Slack outright. The error
                # above is true but reads as "your workspace is not allowed",
                # which is the wrong remedy — the operator's ids are right for
                # the per-message gate and simply cannot answer this one.
                logger.error(
                    "slack.allowed_enterprise_ids lists only workspace id(s) "
                    "and no org-level Enterprise Grid id. Startup is checked "
                    "against the org id (%s) while messages are checked "
                    "against workspace ids, so Grid needs both kinds in the "
                    "list: add %s alongside the workspace ids already there.",
                    enterprise_id,
                    enterprise_id,
                )
            sel().log_api_access(
                caller="gateway",
                operation="slack.enterprise_validation",
                outcome="denied",
                source="startup",
                resources=f"enterprise_id={enterprise_id} team={team} url={url}",
                error="enterprise_id_not_allowed",
            )
            return False

    # Governance posture (un-weakenable): the enterprise security policy may pin
    # ``channels.posture.slack.allowed_enterprise_ids`` — an enterprise ceiling the
    # AGENT cannot edit (config.json's slack.allowed_enterprise_ids is operator-
    # editable; the posture is the policy-level, agent-unweakenable equivalent).
    # This composes as an ADDITIONAL ceiling: the workspace must satisfy the
    # governance posture too. Default-open when no posture is configured.
    if not _governance_posture_permits_workspace(enterprise_id, team_id):
        logger.error(
            "Enterprise validation FAILED: enterprise_id=%s (team=%s) is not "
            "permitted by the governance channels.posture allowlist.",
            enterprise_id,
            team,
        )
        sel().log_api_access(
            caller="gateway",
            operation="slack.enterprise_validation",
            outcome="denied",
            source="startup",
            resources=f"enterprise_id={enterprise_id} team={team} url={url}",
            error="enterprise_id_not_allowed_by_governance",
        )
        return False

    logger.info(
        "Enterprise validation OK: enterprise_id=%s team=%s team_id=%s",
        enterprise_id,
        team,
        team_id,
    )
    sel().log_api_access(
        caller="gateway",
        operation="slack.enterprise_validation",
        outcome="allowed",
        source="startup",
        resources=f"enterprise_id={enterprise_id} team={team} team_id={team_id}",
    )
    return True


def validated_workspace() -> str:
    """The organization, else the workspace, the gateway's own Slack signed in to.

    From ``auth.test``, and only while that Slack's own connection is up
    (:func:`note_workspace_connected`): "" before its first connect, after a
    connect that failed or was refused, once it is closed, and while the workspace
    is being validated again. The owner id the gateway holds is a member id of
    this workspace, so a caller that matches the id elsewhere compares this.
    """
    return (_validated_enterprise_id or _validated_team_id) if _workspace_connected else ""


#: Whether the gateway's own Slack connection is up, as its connect path last said.
_workspace_connected = False


def note_workspace_connected(connected: bool) -> None:
    """Record whether the gateway's own Slack connection is up.

    The socket connect path says yes only after its connect returned, and no
    before each attempt; closing the connection says no. A workspace that passed
    ``auth.test`` on a connection that never came up, or that is gone, is thereby
    not one :func:`validated_workspace` answers.
    shortcut: Slack through the relay door never says yes, so there it answers "";
    have the door say so once a caller needs the workspace in relay mode.
    """
    global _workspace_connected
    _workspace_connected = connected is True


def validated_self_slack_bot_id() -> str:
    """The gateway's own bot_id from startup ``auth.test`` ("" when unavailable).

    Zero-cost in-memory read.  Consulted by the trusted-bot admission so the
    gateway's own id is never trusted even when an operator mistakenly lists
    it in ``slack.trusted_bot_ids`` (a self-reply loop otherwise).  Empty when
    auth.test failed or has not run — the admission then FAILS CLOSED and
    trusts nobody: a trust feature is configured but the identity needed to
    apply its self-exclusion cannot be verified, the same posture enterprise
    validation takes for an allowlist with unverifiable workspace identity.
    """
    held = _revalidation_hold
    return held[2] if held is not None else _validated_self_slack_bot_id


def validated_self_user_id() -> str:
    """The gateway's own bot USER id from startup ``auth.test`` ("" when unavailable).

    Zero-cost in-memory read. Lets thread-follow tell a message addressed to this
    bot from one addressed only to someone else; "" means unknown, and callers
    then keep their existing behaviour.
    """
    held = _revalidation_hold
    return held[3] if held is not None else _validated_self_user_id


def set_validated_self_identity(bot_id: str = "", user_id: str = "") -> None:
    """Record the gateway's own Slack identity from an edition gate's auth.test.

    An edition whose :class:`~kiro_crew.platform.interfaces.SlackEnterpriseGate`
    replaces :func:`validate_enterprise` never runs this module's own caching, so
    :func:`validated_self_slack_bot_id` stays empty and the trusted-bot admission refuses
    every listed peer bot. Such a gate calls this with no arguments before it
    re-validates, so a failed re-validation cannot keep a stale identity, and with
    the ``auth.test`` ``bot_id``/``user_id`` once the workspace is verified.
    """
    global _validated_self_slack_bot_id, _validated_self_user_id
    _validated_self_slack_bot_id = str(bot_id or "")
    _validated_self_user_id = str(user_id or "")


def trusted_bot_admission(slack_bot_id: str, trusted_ids: Container[str]) -> tuple[bool, str]:
    """Decide whether a bot-authored event is admitted, and why it is not.

    Returns ``(from_trusted_bot, deny_error)``.  ``deny_error`` is non-empty
    exactly when the event must be dropped and audited; it is ``""`` both for a
    human-authored event (no ``bot_id``) and for an admitted peer bot.

    This is the ONE owner of the admission rule.  Both drop sites — the live
    Socket Mode gate and the transport's ``receive`` — call it, so a rule change
    cannot land on one path while missing the other.  The rule is:

    - **Deny by default.** Admission requires a POSITIVE match against
      ``trusted_ids``, so an empty or unset allow-list drops every bot-authored
      event.
    - **The gateway's own id is never trusted**, even when an operator lists it:
      admitting it would make every reply re-enter as fresh input, a self-reply
      loop.
    - **Unverified self identity fails closed.** When startup ``auth.test`` did
      not run or failed, :func:`validated_self_slack_bot_id` is empty and the
      self-exclusion above cannot be applied, so nobody is trusted — the same
      posture enterprise validation takes for an allow-list it cannot bind to a
      verified workspace.

    ``trusted_ids`` is an ARGUMENT rather than a config read, because the two
    callers deliberately differ on read timing: the event gate reads the live
    config per event, while the transport freezes a constructor snapshot to
    match its ``allowed_users`` pattern.  Which timing is right depends on the
    wiring, not on the rule, so the wiring layer keeps that choice and this
    predicate stays free of config access.

    Loop bounding (the per-thread trusted-bot turn cap) is the dispatch layer's
    job; this decides admissibility only.
    """
    self_slack_bot_id = validated_self_slack_bot_id()
    is_own_bot = bool(slack_bot_id) and slack_bot_id == self_slack_bot_id
    from_trusted_bot = (
        bool(slack_bot_id)
        and bool(self_slack_bot_id)
        and not is_own_bot
        and slack_bot_id in trusted_ids
    )
    if not slack_bot_id or from_trusted_bot:
        return from_trusted_bot, ""
    if is_own_bot and slack_bot_id in trusted_ids:
        return False, "own_bot_id_never_trusted"
    if not self_slack_bot_id and slack_bot_id in trusted_ids:
        return False, "trusted_bot_requires_verified_self_id"
    return False, "untrusted_bot"


def check_message_origin(event_team_id: str) -> bool:
    """Verify an incoming message's team_id is allowed (default-open).

    Zero-cost in-memory comparison — no API call, no config load.  The
    allowed set is populated once during ``validate_enterprise()``;
    re-validate to refresh.

    Default-open: returns True for any message unless the operator
    configured an allowlist via ``slack.allowed_enterprise_ids``, in
    which case the event's team_id must appear in that allowlist.

    Every permission decision (accept, deny) is audited via SEL per the
    ``security-controls`` guideline.

    Enterprise Grid: ``auth.test`` returns an org-level ``enterprise_id``
    (``E…``) alongside the install workspace's ``team_id`` (``T…``), and
    per-message events carry the child workspace ``team_id`` the message was
    sent in.  This gate only ever compares that WORKSPACE id, so an org-level
    ``E…`` entry in ``slack.allowed_enterprise_ids`` cannot admit anything here
    however well it satisfies startup — operators must list each child
    workspace's ``T…`` id for its messages to be accepted.  An allowlist that
    holds only org ids is therefore armed and admits nothing;
    :func:`_diagnose_allowlist_id_spaces` warns at load time rather than letting
    that state be silent.
    """
    held = _revalidation_hold
    configured, allowed = (
        (held[0], held[1]) if held is not None else (_allowlist_configured, _allowed_team_ids)
    )
    if not configured:
        # No operator allowlist — accept all message origins.
        sel().log_api_access(
            caller="gateway",
            operation="slack.message_origin_check",
            outcome="allowed",
            source="message",
            resources=f"team_id={event_team_id}",
            error="no_allowlist_configured",
        )
        return True
    if not event_team_id:
        sel().log_api_access(
            caller="gateway",
            operation="slack.message_origin_check",
            outcome="denied",
            source="message",
            error="empty_team_id",
        )
        return False
    if event_team_id in allowed:
        sel().log_api_access(
            caller="gateway",
            operation="slack.message_origin_check",
            outcome="allowed",
            source="message",
            resources=f"team_id={event_team_id}",
        )
        return True
    sel().log_api_access(
        caller="gateway",
        operation="slack.message_origin_check",
        outcome="denied",
        source="message",
        resources=f"team_id={event_team_id}",
        error="not_in_allowlist",
    )
    return False
