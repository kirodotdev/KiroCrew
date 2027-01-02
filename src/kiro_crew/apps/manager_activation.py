"""Switching an installed app on and off.

``enable_app``, ``disable_app``, ``revoke_agent_tools`` and the governance check every
activation passes (``_app_activation_denied``).

Part of the ``kiro_crew.apps.manager`` family: callers and tests reach every name here
as ``kiro_crew.apps.manager.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import contextlib
import json
import logging
from typing import TYPE_CHECKING

from kiro_crew.apps import protected_app_state
from kiro_crew.apps.admission import app_admission_denied
from kiro_crew.apps.execution import (
    app_execution_denied,
    exempt_from_admission,
    shipped_builtin_app_root,
)
from kiro_crew.apps.host_exec_grants import grant_host_exec, host_exec_granted, revoke_host_exec
from kiro_crew.apps.manager_records import (
    INSTALLED_META_FILENAME,
    SESSION_APPROVAL_PENDING_KEY,
    STAGED_GRANT_FAMILIES,
    AppResult,
    _approved_grants,
    _declared_grant_entries,
    _import_app_tree_grants,
    _is_sidecar_entry,
    _now_iso,
    _read_installed,
    _session_approval_consent_unrecorded,
    _write_approved_grants,
    _write_installed,
    app_dir,
    apps_dir,
    get_app_manifest,
    hold_app_record_lock,
    holds_app_record_locks,
)
from kiro_crew.apps.manager_tree import _check_path_safety
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.apps.worker_auto_approve import revoke_app as revoke_worker_auto_approve
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.apps.crew_api_grant import GrantUnwritten

logger = logging.getLogger("kiro_crew.apps.manager")


# ---------------------------------------------------------------------------
# Enable / Disable
# ---------------------------------------------------------------------------


def _app_activation_denied(name: str, *, fail_closed: bool = False) -> str | None:
    """Return a denial reason if governance forbids activating app *name*, else None.

    The ``apps`` scope (a ScopedRuleset over app slugs) is the per-app activation
    allowlist: an enterprise policy may restrict which apps may run at all (e.g.
    ``apps: {mode: allow, allow: ["auto-research", "file-explorer"]}``).  Enabling
    is the activation chokepoint — a disabled app contributes no agents, skills,
    crons, or routes — so the gate lives here.  Resolution uses the ``_host``
    session key (surface ``host``): app activation is an operator/host action, so
    it is governed by the policy ceiling AND any ``bind: {type: surface, id:
    host}`` profile — an honest, stable bind target.  (It must NOT use an empty
    key, which classifies to surface ``unknown`` and silently matches nothing.)
    By default, a ``PlatformCompositionError`` propagates while any other
    evaluation error degrades to "no opinion".  With ``fail_closed=True``, the
    evaluator receives the strict disposition and any escaped evaluation error
    becomes a denial reason.
    """
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        from kiro_crew.platform.governance_profiles import (
            HOST_SESSION_KEY,
            governance_permits,
        )

        decision = governance_permits(
            "apps", name, session_key=HOST_SESSION_KEY, fail_closed=fail_closed
        )
        if not getattr(decision, "permitted", True):
            try:
                from kiro_crew.sel import sel

                sel().log_governance_decision(
                    session_key=HOST_SESSION_KEY,
                    tool_name=f"enable_app:{name}",
                    scope="apps",
                    item=name,
                    outcome="denied",
                    rule=getattr(decision, "rule", ""),
                    layer=getattr(decision, "layer", ""),
                    reason=getattr(decision, "reason", ""),
                )
            except Exception:
                logger.debug("app activation deny audit failed", exc_info=True)
            return getattr(decision, "reason", f"app {name!r} not permitted by policy")
        return None
    except PlatformCompositionError:
        raise
    except Exception as exc:
        # scope="apps" + app=name so the SEL records WHICH app's activation gate
        # degraded; session_key=_host so the SEL source is the honest "host"
        # surface (not "unknown"/"slack").  Wrapped so a late-import failure cannot
        # escape this branch and change its configured disposition.
        try:
            from kiro_crew.platform.governance_profiles import (
                HOST_SESSION_KEY,
                audit_governance_degraded,
            )

            audit_governance_degraded(
                "app_activation", session_key=HOST_SESSION_KEY, scope="apps", app=name
            )
        except Exception:
            logger.debug("governance degrade audit unavailable", exc_info=True)
        if fail_closed:
            return f"governance evaluation error: {exc}"
        return None


def _owner_enable_unrecorded(name: str) -> AppResult:
    """The refusal for an enable whose owner-enable marker could not be written.

    The record may already read enabled; enabling again (the "already enabled"
    path) retries the marker, so that is the recovery the message names.
    """
    return AppResult(
        ok=False,
        name=name,
        error=(
            f"could not record that the owner enabled {name!r}; free up space or fix "
            "the data folder's permissions, then enable the app again"
        ),
    )


def _enable_without_grant(name: str, unwritten: GrantUnwritten, next_step: str) -> AppResult:
    """The refusal for an enable whose Crew API grant could not be written
    (``crew_api_grant.after_enable``, which gives *unwritten*). *next_step* says how the
    app was left and what finishes the enable, ``{when}`` standing for when that can work."""
    return AppResult(
        ok=False,
        name=name,
        error=f"The Crew API access of {name!r} could not be updated {unwritten.why}. "
        + next_step.format(when=unwritten.when),
    )


#: The *next_step* for an app that was on and stays on. The CLI and a page's switch both
#: reach it, so it names no button.
_STILL_ON = "The app is still on with the access it had. Try again {when}."
#: The *next_step* for a stored approval on an app that was on, whose grant was not made.
_APPROVED_NOT_IN_EFFECT = (
    "The permissions you approved are saved. They may not all be in effect yet. "
    "Turn the app off and on again{when}. "
    "Scheduled jobs of the app that you deleted will come back."
)


def _not_in_effect(entries: list[str]) -> str:
    """The warning for a stored Crew API approval on an app with no grant. Turning the app
    off and on makes one from all of *entries*, a revoked one included, so it names them;
    where they cannot be named it advises nothing."""
    if not entries:
        return "The permissions you approved are saved. They are not in effect."
    return (
        _APPROVED_NOT_IN_EFFECT.format(when=" in Library")
        + " The app then gets Crew API access for all of these: "
        + ", ".join(entries)
        + "."
    )


@holds_app_record_locks
def enable_app(
    name: str,
    *,
    session_approval_consent: bool = False,
    member_threads_consent: bool = False,
    grants_consent: dict[str, list[str]] | None = None,
    connection_call_grants: dict[str, str] | None = None,
) -> AppResult:
    """Enable an installed app.

    ``member_threads_consent`` says the disclosure the owner confirmed named
    member threads. A consent whose disclosure did not is refused when the
    live manifest declares ``permissions.memberThreads`` beside the grant: an
    update can add the scope while the dialog is open, and a consent covers
    only what it showed.

    ``grants_consent`` names the held-back ``permissions.api``/``events``
    entries the owner was shown and approved (see ``approvedGrants``). Only
    those, and only while the live manifest still declares them, join the
    approved set; an entry added after the owner looked stays held back.
    Without it the app is enabled on the approved set.

    ``connection_call_grants`` is the ``{slug: grant id}`` the page showed beside
    the Connection tools: an approved tool is bound to that grant, and only while
    Crew still holds it (``connection_call_grants.connection_consent_bindings``).
    """
    if not _check_path_safety(name):
        return AppResult(ok=False, name=name, error=f"unsafe app name: {name!r}")
    hold_app_record_lock(name)
    # Finish the one-time import first: it records disables from an older build,
    # and one that ran after this enable would put the disable back.
    _import_app_tree_grants()
    meta = _read_installed(name)
    if not meta:
        return AppResult(ok=False, name=name, error=f"app {name!r} is not installed")

    # Governance: the ``apps`` allowlist may forbid activating this app entirely.
    gov_denied = _app_activation_denied(name)
    if gov_denied:
        return AppResult(ok=False, name=name, error=f"blocked by governance policy: {gov_denied}")

    # Admission: the ban/allowlist also gates activation so a policy that bans
    # an already-installed app blocks it from being (re-)enabled. Builtins
    # (origin == "builtin") are trusted first-party code shipped unsigned with
    # defaultEnabled=False, so a require_signature / non-empty allowlist policy
    # would otherwise make every core app permanently un-enableable. The gate
    # governs third-party install/enable, not first-party code — exempt builtins.
    if not exempt_from_admission(name, meta.origin):
        denied = app_admission_denied(name, manifest=get_app_manifest(name), action="enable")
        if denied:
            sel().log_api_access(
                caller="app_enable",
                operation="admission",
                outcome="rejected",
                resources=f"name={name!r}",
                error=denied,
            )
            return AppResult(ok=False, name=name, error=f"blocked by admission policy: {denied}")

    # Deny before enabled metadata or any route-level registration, dependency,
    # lifecycle-script, hook, or backend side effect can occur.
    execution_denied = app_execution_denied(
        name,
        action="enable",
        app_root=shipped_builtin_app_root(name),
        caller="app_enable",
    )
    if execution_denied:
        return AppResult(
            ok=False,
            name=name,
            error=f"blocked by execution policy: {execution_denied}",
            error_code="app_execution_denied",
        )

    if meta.sessionApprovalConsentPending and not session_approval_consent:
        return AppResult(
            ok=False,
            name=name,
            error="session approval consent must be confirmed from a disclosure surface",
            error_code="session_approval_consent_required",
        )
    # Judged against the manifest read once here, under the record lock the
    # lifecycle writers also take, and recorded from the same read below.
    consented_scope = False
    if session_approval_consent:
        consented = get_app_manifest(name)
        consented_scope = bool(
            consented
            and consented.permissions.sessionApproval
            and consented.permissions.memberThreads
        )
        if consented_scope and not member_threads_consent:
            # The dashboard shows this from its catalog
            # (``pages.appDetailPage.session_approval_member_threads_refused``);
            # this English is what every other caller reads.
            return AppResult(
                ok=False,
                name=name,
                error=(
                    "This app now also asks to reach your chats with your Bots. "
                    "Review it and enable again."
                ),
                error_code="session_approval_consent_required",
            )

    current_grants: dict[str, list[str]] | None = None
    if grants_consent is not None:
        try:
            # Strict: the approval is added to this set and the result replaces it, so
            # a set read as empty would drop everything the owner approved before.
            current_grants = _approved_grants(name, strict=True)
        except (OSError, ValueError):
            logger.warning("Could not read an app's approved set; an approval was not stored")
            return AppResult(
                ok=False,
                name=name,
                error="the change was not saved; try again",
                error_code="agent_tools_not_saved",
            )
    approve_grants = current_grants is not None
    # Deferred: an MCP helper's boot path imports this module, not the redaction one.
    from kiro_crew.apps.app_redaction import unknown_permissions_warnings  # noqa: PLC0415

    declared_by = get_app_manifest(name)
    warnings = unknown_permissions_warnings(
        declared_by.permissions.unknown_keys if declared_by else []
    )
    # A pending record still needs the consent written, even when it reads
    # enabled (one from before the consent marker existed).
    if meta.enabled and not approve_grants and not meta.sessionApprovalConsentPending:
        # An install upgraded while already enabled has no grant yet (the grant file
        # is new this version), and this early return is the path its owner hits when
        # they re-enable to recover. Mint here too, so re-enabling records the grant
        # instead of dead-ending at a 403. Still owner-authenticated: the owner,
        # governance and execution checks above have already passed.
        if not grant_host_exec(name):
            return _owner_enable_unrecorded(name)
        # The owner's enable is the one place an App's Crew API grant is made.
        # Deferred: keeps the Crew API grant code off the facade's import path.
        from kiro_crew.apps.crew_api_grant import after_enable  # noqa: PLC0415

        if unwritten := after_enable(name):
            return _enable_without_grant(name, unwritten, _STILL_ON)
        return AppResult(
            ok=True, name=name, message=f"{name} is already enabled", warnings=warnings
        )

    approval_saved = False
    if approve_grants and grants_consent is not None and current_grants is not None:
        live = get_app_manifest(name)
        if live is None:
            # Nothing declared can be approved; say so rather than report an
            # approval that changed nothing.
            return AppResult(
                ok=False,
                name=name,
                error="the app manifest cannot be read right now; try approving again",
                error_code="grants_manifest_unreadable",
            )
        declared = _declared_grant_entries(grant_source(live))
        # Checked in full before anything is written: a refusal stores nothing. Deferred:
        # it reaches crew_oauth, which the MCP listing path must not load.
        from kiro_crew.apps.connection_call_grants import (  # noqa: PLC0415
            GRANT_FAMILY as CONNECTION_CALLS,
        )
        from kiro_crew.apps.connection_call_grants import (  # noqa: PLC0415
            ConnectionConsentRefused,
            connection_consent_bindings,
        )

        calls_shown = {e for e in grants_consent.get(CONNECTION_CALLS, ()) if isinstance(e, str)}
        call_bindings: dict[str, str] = {}
        calls_consented = [e for e in declared[CONNECTION_CALLS] if e in calls_shown]
        if calls_consented:
            try:
                call_bindings = connection_consent_bindings(calls_consented, connection_call_grants)
            except ConnectionConsentRefused as refused:
                return AppResult(
                    ok=False, name=name, error=refused.message, error_code=refused.code
                )
        # Only what can list once approved (a revoked switch included) is taken from the
        # owner (``tool_approval``).
        acceptable = dict(declared)
        if declared.get("agentTools"):
            from kiro_crew.apps import app_agent_tools  # noqa: PLC0415 - facade cycle

            tools = app_agent_tools.tool_approval(name, live, live=True)
            if tools.third_party:
                acceptable["agentTools"] = [
                    e for e in declared["agentTools"] if e in tools.approvable
                ]
        approved: dict[str, list[str]] = {}
        for family in STAGED_GRANT_FAMILIES:
            shown = {e for e in grants_consent.get(family, ()) if isinstance(e, str)}
            # A family the stored set predates approves what is declared. An
            # explicit-only family is never absent here (``_parse_approved_grants``).
            kept = list(current_grants[family] if family in current_grants else declared[family])
            kept_set = set(kept)
            kept += [e for e in acceptable[family] if e in shown and e not in kept_set]
            approved[family] = kept
            approval_saved = approval_saved or not shown.isdisjoint(kept)
        turned_on = frozenset(
            e.partition("@")[0]
            for e in approved.get("agentTools", ())
            if e not in current_grants.get("agentTools", ())
        )
        failed_code = "agent_tools_not_saved"
        # Function-local, so the MCP helper's start-up never loads the decline record.
        from kiro_crew.apps import protected_app_declines  # noqa: PLC0415

        try:
            held_snapshot = protected_app_state.owner_held_snapshot(name)
            grants_snapshot = protected_app_state.read_grants_text(name)
            declined_snapshot = protected_app_declines.declined_snapshot(name)
            if turned_on:
                # The owner's turn-on is the one write that ends a revoke.
                revoked_snapshot = protected_app_state.revoked_tools_snapshot(name)
                protected_app_state.update_revoked_agent_tools(name, remove=turned_on)
            try:
                # Function-local, so this facade owner gains no module name.
                from kiro_crew.apps.builtin_owner_held import record_consent  # noqa: PLC0415

                # Before the set: a held entry it stores counts only once this names it.
                record_consent(name, approved, grants_consent)
                _write_approved_grants(name, approved)
                # The owner's last choice for a scope given here is to give it.
                protected_app_declines.forget_declined(name, approved.get("crewApi", ()))
                if call_bindings:
                    # With the set: a binding that fails to land takes the set back, so
                    # nothing this approval named is in force when it reports not saved.
                    failed_code = "connection_calls_not_saved"
                    protected_app_state.update_connection_grants(
                        name, call_bindings, keep=approved.get(CONNECTION_CALLS, ())
                    )
            except (OSError, ValueError):
                with contextlib.suppress(OSError, ValueError):
                    protected_app_state.write_grants_text(name, grants_snapshot)
                with contextlib.suppress(OSError, ValueError):
                    protected_app_state.restore_owner_held(name, held_snapshot)
                with contextlib.suppress(OSError, ValueError):
                    protected_app_declines.write_declined(name, declined_snapshot)
                if turned_on:
                    protected_app_state.restore_revoked_tools(name, revoked_snapshot)
                raise
        except (OSError, ValueError):
            logger.warning("Could not update an app's approved grants (%s)", failed_code)
            return AppResult(
                ok=False,
                name=name,
                error="the change was not saved; try again",
                error_code=failed_code,
            )
        meta.approvedGrantsStored = True
        # Function-local, so this facade owner gains no module name.
        from kiro_crew.apps.permissions_waiting_note import (  # noqa: PLC0415
            approval_unread,
            waiting_entries,
        )

        try:
            left = waiting_entries(name, approved, live)
            still_staged = bool(left) or approval_unread(name, live)
        except Exception:
            # The approval is stored; a failed count never claims that nothing is left.
            logger.warning("could not read what still waits on app %r", name, exc_info=True)
            still_staged = True
        sel().log_api_access(
            caller="app_enable",
            operation="grants_approved",
            outcome="partial" if still_staged else "success",
            resources=f"name={name!r}",
        )
    was_on = meta.enabled
    meta.enabled = True
    meta.sessionApprovalConsentPending = False
    if session_approval_consent:
        # Reaching here with the scope declared means the confirmed disclosure
        # named it (refused above otherwise). A manifest that gains the scope
        # later is not covered (``_session_approval_consent_unrecorded``).
        meta.memberThreadsConsented = consented_scope
    meta.updatedAt = _now_iso()
    # The owner's enable is the one write that ends their disable.
    protected_app_state.set_owner_disabled(name, False)
    _write_installed(name, meta, session_approval_consent=session_approval_consent)
    # Deferred: frame_sources stays off an MCP server's pre-list import budget.
    from kiro_crew.apps.frame_sources import refresh_frame_sources  # noqa: PLC0415

    refresh_frame_sources()

    # Mint the owner-enable grant. This path runs only after the owner, governance
    # and execution checks above, so it is owner-authenticated, and it is never
    # derived from installed.json, so a forged record cannot produce a grant.
    # The same marker authorizes the app token exchange, so an enable that could not
    # record it is reported, not passed off as success.
    if not grant_host_exec(name):
        return _owner_enable_unrecorded(name)
    # The owner's enable is the one place an App's Crew API grant is made or resumed.
    # Deferred: keeps the Crew API grant code off the facade's import path.
    from kiro_crew.apps.crew_api_grant import (  # noqa: PLC0415
        after_enable,
        held_until_commit,
        installed_grant_id,
        missing_grant,
    )

    # Only turning the App on makes a grant. An approval on an App already on only updates
    # one that is there, so it never gives back a grant the owner revoked.
    create = grants_consent is None or not was_on
    # On an App already on, only an approval of a stored Crew API entry has anything to do
    # with the grant: it updates one that is there, and says so where none is. Nothing
    # else, and no App without a grant, waits for the grant record's lock.
    confirmed = (
        not create
        and grants_consent is not None
        and not set(grants_consent.get("crewApi", ())).isdisjoint(approved.get("crewApi", ()))
    )
    unwritten = None
    if create or (confirmed and installed_grant_id(name) is not None):
        unwritten = after_enable(name, create=create)
    if unwritten:
        if was_on and approval_saved:  # a reloaded page has no approve button for these
            return _enable_without_grant(
                name,
                unwritten,
                _APPROVED_NOT_IN_EFFECT.format(when=" {when}"),
            )
        if was_on:
            return _enable_without_grant(name, unwritten, _STILL_ON)
        # Back to off: not ``disable_app``, which forgets the cron jobs the owner deleted.
        # The grant is still as the App's off state left it, and a pause would wait for
        # the same lock again.
        meta.enabled = False
        meta.updatedAt = _now_iso()
        try:
            # Set here too: the write below sets it only if the file still reads enabled.
            protected_app_state.set_owner_disabled(name, True)
            with held_until_commit(name):
                _write_installed(name, meta)  # revokes the host-exec grant (enabled is False)
        except (OSError, ValueError):
            logger.warning("could not turn %s off again after its enable failed", name)
            return _enable_without_grant(
                name,
                unwritten,
                "The app could not be turned off again. Disable it, then enable it again.",
            )
        refresh_frame_sources()
        if host_exec_granted(name):
            return AppResult(
                ok=False, name=name, error=f"could not revoke host-exec grant for {name!r}"
            )
        return _enable_without_grant(
            name, unwritten, "The app is still off. Enable it again {when}."
        )

    if confirmed and (entries := missing_grant(name)) is not None:
        # A success, so the route still does everything else the approval asks for. The
        # page shows the warning in place of "can use them now". It is the last one: the
        # enable route sends it as ``approval_held``.
        return AppResult(
            ok=True,
            name=name,
            message=f"enabled {name}",
            notice="approval_not_in_effect",
            warnings=(*warnings, _not_in_effect(entries)),
        )

    logger.info("Enabled app %s", name)
    return AppResult(
        ok=True,
        name=name,
        message=f"enabled {name}",
        warnings=warnings,
    )


@holds_app_record_locks
def revoke_agent_tools(name: str, entries: list[str]) -> AppResult:
    """Revoke every approved entry for the tool names in *entries*; nothing else changes.

    Only narrows: a name the set does not hold is ignored. A set that cannot be read
    and a write that fails are reported, and the stored set is left as it was.
    """
    if not _check_path_safety(name):
        return AppResult(ok=False, name=name, error=f"unsafe app name: {name!r}")
    hold_app_record_lock(name)
    if not _read_installed(name):
        return AppResult(ok=False, name=name, error=f"app {name!r} is not installed")
    revoked = {e.partition("@")[0] for e in entries}
    try:
        # Strict: a set that cannot be read now may approve these again once it can.
        # Partial: taking a yes back must work while another part of the set is damaged.
        current = _approved_grants(name, strict=True, partial=True)
        approved = current.get("agentTools", [])
        kept = [e for e in approved if e.partition("@")[0] not in revoked]
        if kept == approved:
            return AppResult(ok=True, name=name, message="nothing to revoke")
        # Keep the name first so an update that changes the tool keeps it off.
        revoked_snapshot = protected_app_state.revoked_tools_snapshot(name)
        protected_app_state.update_revoked_agent_tools(
            name, add=frozenset(e.partition("@")[0] for e in approved) & revoked
        )
        try:
            _write_approved_grants(name, {**current, "agentTools": kept})
        except (OSError, ValueError):
            protected_app_state.restore_revoked_tools(name, revoked_snapshot)
            raise
    except (OSError, ValueError):
        logger.warning("Could not store an app's revoked agent tools")
        return AppResult(
            ok=False,
            name=name,
            error="the change was not saved; try again",
            error_code="agent_tools_not_saved",
        )
    sel().log_api_access(
        caller="app_enable",
        operation="agent_tools_revoked",
        outcome="success",
        resources=f"name={name!r} revoked={len(approved) - len(kept)}",
    )
    return AppResult(ok=True, name=name, message="revoked")


def _session_approval_consent_unrecorded_on_disk(name: str) -> bool:
    """Whether *name*'s record on disk still owes a ``sessionApproval`` consent step.

    Either the record has no consent key while its manifest needs one, or it
    reads both enabled and pending. Every path that sets pending also disables
    the app, so the second shape comes only from a key-less record that another
    writer read (``_read_installed`` marks it pending) and saved before this
    reconcile ran.
    """
    try:
        raw = json.loads((app_dir(name) / INSTALLED_META_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if (
        isinstance(raw, dict)
        and raw.get("enabled", True) is not False
        and raw.get(SESSION_APPROVAL_PENDING_KEY)
    ):
        manifest = get_app_manifest(name)
        return bool(manifest and manifest.permissions.sessionApproval)
    return _session_approval_consent_unrecorded(name, raw)


def session_approval_consent_candidates() -> list[str]:
    """Installed apps whose ``sessionApproval`` grant was never consented to.

    A host upgrade changes the parser, not the manifest: an app installed when
    ``permissions.sessionApproval`` was still ignored may already declare it,
    and its record has no consent marker. Read-only; the caller marks each one
    with :func:`mark_session_approval_consent_pending` under the app's
    lifecycle lock.
    """
    try:
        entries = sorted(apps_dir().iterdir())
    except OSError:
        return []
    return [
        entry.name
        for entry in entries
        if not _is_sidecar_entry(entry.name)
        and _check_path_safety(entry.name)
        and _session_approval_consent_unrecorded_on_disk(entry.name)
    ]


@holds_app_record_locks
def mark_session_approval_consent_pending(name: str) -> bool:
    """Disable *name* and mark its ``sessionApproval`` grant pending, then audit it.

    Re-checks the record first, so a record uninstalled, consented or rewritten
    since :func:`session_approval_consent_candidates` is left alone. The caller
    holds ``app_lifecycle_lock(name)``, so no install, update or uninstall runs
    between this check and the write. The write adds the marker, so each record
    is handled once. Re-enabling goes through the disclosure surface.
    """
    hold_app_record_lock(name)
    if not _session_approval_consent_unrecorded_on_disk(name):
        return False
    try:
        raw = json.loads((app_dir(name) / INSTALLED_META_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    # A record that already holds the grant's consent owes it only for the
    # member-thread scope (``_session_approval_consent_unrecorded``).
    scope_only = (
        isinstance(raw, dict)
        and SESSION_APPROVAL_PENDING_KEY in raw
        and raw.get(SESSION_APPROVAL_PENDING_KEY) is not True
    )
    meta = _read_installed(name)
    if meta is None:
        return False
    meta.enabled = False
    meta.sessionApprovalConsentPending = True
    meta.updatedAt = _now_iso()
    _write_installed(name, meta)
    try:
        sel().log_api_access(
            caller="app_boot",
            operation="session_approval_widened",
            outcome="disabled",
            resources=f"name={name!r}",
            error=(
                "consent on record predates permissions.memberThreads; re-enable to consent"
                if scope_only
                else "install predates the consent record for permissions.sessionApproval; "
                "re-enable to consent"
            ),
        )
    except Exception:  # noqa: BLE001 - the disable already happened
        logger.warning("could not audit session approval reconcile for %r", name, exc_info=True)
    return True


@holds_app_record_locks
def disable_app(name: str) -> AppResult:
    """Disable an installed app without removing it."""
    # Deferred: frame_sources stays off an MCP server's pre-list import budget.
    from kiro_crew.apps.frame_sources import refresh_frame_sources  # noqa: PLC0415

    if not _check_path_safety(name):
        return AppResult(ok=False, name=name, error=f"unsafe app name: {name!r}")
    hold_app_record_lock(name)
    meta = _read_installed(name)
    if not meta:
        return AppResult(ok=False, name=name, error=f"app {name!r} is not installed")
    # Recorded first and outside the app's tree, so a later rewrite of installed.json
    # cannot turn the app back on. Fail closed: no success without it.
    try:
        protected_app_state.set_owner_disabled(name, True)
    except (OSError, ValueError) as exc:
        return AppResult(
            ok=False, name=name, error=f"could not record the disable of {name!r}: {exc}"
        )
    # A disable removes every job the app owns, so the next enable registers all of
    # them again, the ones the owner deleted included.
    try:
        protected_app_state.forget_deleted_app_crons(name)
    except (OSError, ValueError):
        logger.warning("could not clear the deleted cron jobs of %s", name, exc_info=True)
    if not meta.enabled:
        # Already disabled ON DISK -- which a sandboxed shell can forge by writing
        # enabled:false to the writable installed.json. This early return otherwise
        # skips the revoke the write path does, leaving a grant from a real earlier
        # enable live, so a pod still starts after the owner disabled the app. Revoke
        # here too, and fail closed if the grant cannot be removed. The record is
        # written after the revoke, so the token cutoff moves to now and a token
        # minted before this disable stays refused after a later enable.
        revoke_host_exec(name)
        revoke_worker_auto_approve(name)
        if host_exec_granted(name):
            return AppResult(
                ok=False, name=name, error=f"could not revoke host-exec grant for {name!r}"
            )
        meta.updatedAt = _now_iso()
        _write_installed(name, meta)
        refresh_frame_sources()
        return AppResult(ok=True, name=name, message=f"{name} is already disabled")

    meta.enabled = False
    meta.updatedAt = _now_iso()
    _write_installed(name, meta)  # revokes the host-exec grant (enabled is False)
    refresh_frame_sources()

    # Fail closed: a disable that reports success must not leave a live grant that
    # still authorizes a pod. _write_installed's revoke is best-effort, so verify.
    if host_exec_granted(name):
        return AppResult(
            ok=False, name=name, error=f"could not revoke host-exec grant for {name!r}"
        )

    logger.info("Disabled app %s", name)
    return AppResult(ok=True, name=name, message=f"disabled {name}")
