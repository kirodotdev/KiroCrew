"""Registering a self-managed (external) app, which installs and runs itself.

``register_external_app`` records the app's metadata so the dashboard can show it;
the app owns its own install and resource registration.

Part of the ``kiro_crew.apps.manager`` family: callers and tests reach every name here
as ``kiro_crew.apps.manager.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any

from kiro_crew.apps import protected_app_state
from kiro_crew.apps.admission import app_admission_denied
from kiro_crew.apps.execution import repository_bound_grant_denied
from kiro_crew.apps.host_exec_grants import grant_host_exec
from kiro_crew.apps.manager_activation import _app_activation_denied
from kiro_crew.apps.manager_builtins import _builtin_owns_install
from kiro_crew.apps.manager_records import (
    _AWAITING_MANIFEST_TEXT,
    APP_MANIFEST_FILENAME,
    INSTALLED_META_FILENAME,
    AppResult,
    InstalledApp,
    _approved_grants_after_manifest_change,
    _approved_grants_snapshot,
    _card_approved_agent_tools,
    _consented_grant_entries,
    _declared_grant_entries,
    _effective_approved_grants,
    _now_iso,
    _pending_session_approval_after_manifest_change,
    _read_installed,
    _restore_approved_grants,
    _session_control_widening,
    _widening_entries,
    _write_approved_grants,
    _write_awaiting_manifest,
    _write_installed,
    app_data_dir,
    app_dir,
    get_app_manifest,
    hold_app_record_lock,
    holds_app_record_locks,
)
from kiro_crew.apps.manager_tree import _check_path_safety
from kiro_crew.apps.manifest import (
    RESERVED_APP_NAME_CODE,
    AppManifest,
    Permissions,
    app_name_error,
    cron_permission_error,
    is_reserved_app_name,
)
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.atomic_write import atomic_write
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.manager")


# ---------------------------------------------------------------------------
# External (self-managed) app registration
# ---------------------------------------------------------------------------


@holds_app_record_locks
def register_external_app(
    name: str,
    version: str,
    display_name: str,
    *,
    source: str = "",
    manifest_data: dict[str, Any] | None = None,
    origin: str = "external",
    resources: str = "app",
    lifecycle: str = "app",
    source_repository: str = "",
    source_registry: str = "",
    source_commit: str = "",
    source_signer: str = "",
    start_disabled: bool = False,
    version_checked: bool = False,
    activation_permitted: bool | None = None,
    agent_tools_consent: list[str] | tuple[str, ...] = (),
    tools: Any = None,
    hosts_consent: list[str] | tuple[str, ...] = (),
    owner_actions_consent: list[str] | tuple[str, ...] = (),
    crew_api_consent: list[str] | tuple[str, ...] = (),
    crew_api_declined: list[str] | tuple[str, ...] = (),
    shown_grants: dict[str, Any] | None = None,
) -> AppResult:
    """Register a self-managed app with Kiro Crew's app system.

    ``version_checked=True`` says the caller already asked the governance
    ``app_versions`` list off the loop (``admission.app_version_refusal``), so
    admission skips that blocking read here. ``activation_permitted`` is the caller's
    off-loop answer to the ``apps`` activation check (``_app_activation_denied``) that
    a carried-over record's owner-enable marker waits on; ``None`` asks it here.
    ``tools`` is the caller's ``app_agent_tools.tool_approval`` for the record this
    call writes, resolved off the loop; ``None`` builds it here for that record (the
    repository coordinate it keeps when the request names none), read only when tools
    are held back.

    Self-managed apps (``resources="app"``) handle their own agent/skill/MCP
    registration.  Kiro Crew only tracks metadata so the dashboard can display them.

    If the app is already registered, updates version and manifest.

    Args:
        name: App identifier (kebab-case).
        version: Semver version string.
        display_name: Human-readable name.
        source: Where the app was installed from (path, URL, etc.).
        manifest_data: Optional full app.json content to persist.
        origin: Classification — where the app came from.
        resources: Classification — who manages resource registration.
        lifecycle: Classification — who manages updates/uninstall.
        source_repository: Server-resolved repository coordinate for a registry
            install/update. An empty value on an existing repository-owned record
            is a metadata refresh, not permission to erase its provenance.
        source_registry: The external registry id *source_repository* was listed in,
            empty for the bundled catalog. Written, with the next two, in the record
            write that names the version; ignored without *source_repository*.
        source_commit: The commit installed from it.
        source_signer: The signer admission verified for it.
        start_disabled: Create a new record disabled until an explicit enable.
            Existing records retain their enabled state, subject to consent.
        agent_tools_consent: Entries the owner's install card disclosed. Only a
            fresh registration approves entries its manifest still declares.
        hosts_consent: The ``hosts`` entries that card listed
            (``hosts_grant.card_hosts_consent``). A fresh registration approves
            ``permissions.hosts`` only when they are exactly what its manifest declares.
        owner_actions_consent: The ``ownerActions`` entries that card listed
            (``owner_actions_manifest.card_consent``). A fresh registration approves
            only those its manifest declares.
        crew_api_consent: The ``crewApi`` entries that card listed
            (``crew_api_grant.install_card_consent``). A fresh registration approves an
            entry for the app's own Bots or a ``TICKED_ONLY_SCOPES`` scope only where it
            is listed; the rest waits on the app's page. The app's own chats' other
            entries are approved as declared.
        crew_api_declined: The ``TICKED_ONLY_SCOPES`` that card showed a box for and
            the owner left unticked (``crew_api_grant.install_card_declined``). A fresh
            registration records them as not given; a re-registration keeps the record.
        shown_grants: What a change card listed (``card_install_grants``): a manifest
            whose permissions ask for more is refused before any write, and a fresh
            registration approves only what the card showed. ``None`` compares nothing.

    Returns:
        AppResult indicating success or failure. Its ``record_written`` says whether the
        record on disk is the one this call wrote, also for a failure after that write,
        so no caller has to read the record back to tell.
    """
    if not _check_path_safety(name):
        return AppResult(ok=False, error=f"unsafe app name: {name!r}")

    # Enforce the canonical app-name contract on the self-registration path
    # (CWE-178). Admission normalizes with NFKC+casefold+strip, but the backend
    # below stores/resolves the app by the RAW name (app_dir(name),
    # _write_installed(name), write_app_secret(name)), so without this an
    # admitted "Safe-App"/"safe-app "/Unicode-equivalent would diverge from the
    # approved identity. install_app/update_app reach the same contract via
    # AppManifest.validate(); this closes the register_external gap.
    name_error = app_name_error(name)
    if name_error:
        return AppResult(
            ok=False,
            name=name,
            error=f"invalid app name: {name_error}",
            error_code=RESERVED_APP_NAME_CODE if is_reserved_app_name(name) else "",
        )

    # Builtin provenance is assigned only by register_builtin_apps(). Accepting
    # it from self-registration would make the execution exemption caller-controlled.
    if origin == "builtin":
        sel().log_api_access(
            caller="app_register_external",
            operation="provenance",
            outcome="rejected",
            resources=f"name={name!r} origin=builtin",
            error="builtin origin is reserved",
        )
        return AppResult(
            ok=False,
            name=name,
            error="builtin origin is reserved for KiroCrew-shipped apps",  # brand-ok: BASE error text
        )

    # Admission: register_external_app writes enabled=True and is HTTP-reachable
    # (POST /api/apps/register), so it is an install+enable path and MUST be
    # gated too — otherwise a banned/non-allowlisted app can self-register and
    # activate with no admission control. Pass the self-reported manifest (when
    # provided) so a correctly-signed app is admitted under require_signature.
    admission_manifest = None
    # The manifest arrives from the request body. An empty value is no manifest,
    # as before; a non-empty one that is not a JSON object cannot be parsed.
    if manifest_data and not isinstance(manifest_data, dict):
        return AppResult(ok=False, name=name, error="manifest must be a JSON object")
    if manifest_data:
        admission_manifest = AppManifest.from_dict(manifest_data)
        # Self-registration parses without validating, and parsing records a
        # lifecycle timeout `int()` cannot read instead of raising. Refuse it here,
        # before any write, the way install validation does.
        setup_errors = admission_manifest.setup.validate()
        if setup_errors:
            return AppResult(ok=False, name=name, error="; ".join(setup_errors))
    # Function-local, so this facade owner gains no module name (``_facade_mirror``).
    from kiro_crew.apps import card_install_grants

    asked = admission_manifest.permissions if admission_manifest else Permissions()
    if refused := card_install_grants.refusal(name, shown_grants, asked):
        return AppResult(ok=False, name=name, error=refused, error_code=card_install_grants.CODE)
    denied = app_admission_denied(
        name,
        manifest=admission_manifest,
        action="register_external",
        check_version=not version_checked,
        version=version,
    )
    if denied:
        sel().log_api_access(
            caller="app_register_external",
            operation="admission",
            outcome="rejected",
            resources=f"name={name!r}",
            error=denied,
        )
        return AppResult(ok=False, name=name, error=f"blocked by admission policy: {denied}")

    hold_app_record_lock(name)
    existing = _read_installed(name)
    requested_repository = source_repository.strip()
    preserve_server_provenance = bool(
        existing and not requested_repository and existing.sourceUrl.strip()
    )
    # Self-managed registry apps use the public registration contract on every
    # launch. That request cannot carry a server-resolved clone coordinate, so an
    # omission refreshes app-owned metadata while the durable install coordinate
    # remains the authority for an existing grant. Only an internal caller that
    # supplies a non-empty repository can request a source transition.
    trust_repository = (
        existing.sourceUrl.strip()
        if preserve_server_provenance and existing is not None
        else requested_repository
    )
    trust_denied = repository_bound_grant_denied(name, repository=trust_repository)
    if trust_denied:
        sel().log_api_access(
            caller="app_register_external",
            operation="trust_repository",
            outcome="rejected",
            resources=f"name={name!r}",
            error=trust_denied,
        )
        return AppResult(
            ok=False,
            name=name,
            error=trust_denied,
            error_code="app_trust_repository_mismatch",
        )

    dest = app_dir(name)

    # Builtin provenance is assigned ONLY by register_builtin_apps(). A
    # self-registration must never OVERWRITE an existing builtin-owned record
    # (which the update branch below would do — downgrading origin/lifecycle to
    # external/app). That would both hand a third-party app a shipped builtin's
    # execution exemption AND leave the boot-warmed first-party name / MCP-server
    # sets stale until the next gateway restart. Stand down, mirroring
    # register_builtin_apps()'s refusal to take over a user-installed app — so a
    # builtin's provenance is immutable at runtime and the warmed sets stay valid.
    if existing and _builtin_owns_install(existing):
        sel().log_api_access(
            caller="app_register_external",
            operation="provenance",
            outcome="rejected",
            resources=f"name={name!r}",
            error="builtin-owned app cannot be replaced by self-registration",
        )
        return AppResult(
            ok=False,
            name=name,
            error=(
                f"{name!r} is a KiroCrew-shipped builtin and cannot be replaced "  # brand-ok: BASE error text
                "by self-registration"
            ),
        )

    # A marketplace record's ``market:`` source and zip sha256 are its
    # provenance and trust coordinate; the update branch below would replace
    # them. Refused like a folder update (manager_install.update_app).
    from kiro_crew.apps.market_source import MARKET_OVERWRITE_HINT, is_market_source

    if existing and is_market_source(existing.source):
        error = f"{name!r} cannot be replaced by self-registration. {MARKET_OVERWRITE_HINT}"
        sel().log_api_access(
            caller="app_register_external",
            operation="provenance",
            outcome="rejected",
            resources=f"name={name!r}",
            error=error,
        )
        return AppResult(
            ok=False,
            name=name,
            error=error,
            error_code="app_update_market_source",
        )

    # Self-registration admits a new manifest the way install and update do, so it
    # applies the same cron-grant rule. A re-registration at the version already on
    # record, whose recorded manifest already scheduled crons without the grant, is
    # a routine relaunch of an app registered before the rule rather than an
    # update: it keeps registering so the app's crons keep firing, and the rule
    # reaches the app with its next version.
    if admission_manifest is not None:
        cron_grant_error = cron_permission_error(admission_manifest)
        if cron_grant_error and existing:
            recorded = get_app_manifest(name)
            if (
                recorded is not None
                and recorded.version == admission_manifest.version
                and cron_permission_error(recorded)
            ):
                cron_grant_error = ""
        if cron_grant_error:
            sel().log_api_access(
                caller="app_register_external",
                operation="manifest",
                outcome="rejected",
                resources=f"name={name!r}",
                error=cron_grant_error,
            )
            return AppResult(ok=False, name=name, error=f"invalid manifest: {cron_grant_error}")

    # Self-registration is routine (self-managed apps re-register on every
    # launch) and the app authors its own manifest, so this path can widen the
    # session-approval grant without any user moment -- the same gap
    # ``update_app`` closes with ``widened_session_approval``. Compare against the
    # manifest that was consented to (the persisted one; none for a first
    # registration) and, if the grant or its member-thread scope is new,
    # register the app DISABLED so the user sees it on the detail page and
    # enables it deliberately.
    requested_permissions = Permissions.from_dict(
        (
            manifest_data["permissions"]
            if isinstance(manifest_data, dict)
            and isinstance(manifest_data.get("permissions"), dict)
            else {}
        ),
        name,
    )
    requested_session_approval = requested_permissions.sessionApproval
    prior_manifest = get_app_manifest(name) if existing else None
    session_control_widening = _session_control_widening(
        prior_manifest.permissions if prior_manifest else None, requested_permissions
    )
    widened_session_approval = session_control_widening is not None
    # Same holding back as ``update_app`` for added api/events entries. A first
    # registration approves what it declares: there is no earlier approval to
    # widen, as with an install.
    new_permissions = grant_source(manifest_data) if isinstance(manifest_data, dict) else None
    prior_grants = _effective_approved_grants(name, existing) if existing else None
    # The stored set as it stands, for a rollback to put back exactly.
    try:
        prior_grants_text = _approved_grants_snapshot(name) if existing else None
    except (OSError, ValueError) as exc:
        # Before any write: nothing to put back yet.
        return AppResult(
            ok=False, name=name, error=f"could not read the approved permissions of {name!r}: {exc}"
        )
    if admission_manifest is not None:
        # The same wide-entry rule an install applies, to entries this registration adds:
        # a re-registration keeps what the sealed approval record already holds (never
        # the app-writable app.json), and one still awaiting its first manifest has none.
        # It reuses the store reads above, so no extra blocking read is added.
        from kiro_crew.apps.manifest import api_entry_errors  # noqa: PLC0415

        sealed = prior_grants if prior_grants_text != _AWAITING_MANIFEST_TEXT else {}
        if existing and sealed is None:
            # A record that never stored a set approves what its manifest declares.
            sealed = {"api": list(prior_manifest.permissions.api) if prior_manifest else []}
        recorded_api = set((sealed or {}).get("api") or [])
        added_api = [e for e in admission_manifest.permissions.api if e not in recorded_api]
        if api_errors := api_entry_errors(name, added_api):
            return AppResult(
                ok=False, name=name, error=f"invalid manifest: {'; '.join(api_errors)}"
            )
    prior_owner_disabled = protected_app_state.owner_disabled(name)
    if tools is None:
        # Deferred: ``app_agent_tools`` reads the manager facade, which imports this module.
        from kiro_crew.apps.app_agent_tools import tool_approval  # noqa: PLC0415

        tools = tool_approval(name, manifest_data, repository=trust_repository)
    approved_grants: dict[str, list[str]] | None
    if not manifest_data:
        if existing:
            approved_grants = _effective_approved_grants(name, existing)
        elif (stored_text := _approved_grants_snapshot(name)) is not None:
            # A record the folder lost (renamed aside, recreated): the sealed set
            # stands, a registration still awaiting its first manifest included. The
            # folder's own app.json, which an agent can write, never decides it.
            approved_grants = (
                None
                if stored_text == _AWAITING_MANIFEST_TEXT
                else _effective_approved_grants(name, None)
            )
        else:
            approved_grants = None
    elif existing and prior_grants_text == _AWAITING_MANIFEST_TEXT:
        # The first manifest of a registration that declared nothing, sent by this
        # owner route: approved as declared, as a first registration with it would be.
        # The sealed store, not the agent-writable app.json, says none came before.
        approved_grants = _consented_grant_entries(
            new_permissions, {"crewApi": list(crew_api_consent)}
        )
    elif existing:
        approved_grants = _approved_grants_after_manifest_change(
            existing_approved=prior_grants,
            old_permissions=grant_source(prior_manifest),
            new_permissions=new_permissions,
        )
    else:
        approved_grants = card_install_grants.within_shown(
            name,
            shown_grants,
            _consented_grant_entries(new_permissions, {"crewApi": list(crew_api_consent)}),
        )
        approved_grants["agentTools"] = _card_approved_agent_tools(
            name, new_permissions, agent_tools_consent, tools=tools
        )
        # Function-local, so this facade owner gains no module name (``_facade_mirror``).
        from kiro_crew.apps.hosts_grant import GRANT_FAMILY as HOSTS  # noqa: PLC0415
        from kiro_crew.apps.hosts_grant import approved_on_install  # noqa: PLC0415

        approved_grants[HOSTS] = approved_on_install(
            _declared_grant_entries(new_permissions), hosts_consent
        )
        from kiro_crew.apps import owner_actions_manifest as owner_actions  # noqa: PLC0415

        approved_grants[owner_actions.GRANT_FAMILY] = owner_actions.approved_kinds_on_install(
            _declared_grant_entries(new_permissions), owner_actions_consent
        )
    grant_widening = (
        _widening_entries(name, approved_grants, new_permissions, tools=tools)
        if manifest_data
        else {}
    )
    widened_grants = any(grant_widening.values())

    record_written = False

    def _record_landed() -> None:
        nonlocal record_written
        record_written = True

    if existing:
        # Build replacement metadata without mutating the persisted snapshot;
        # it remains the rollback source if either durable write fails.
        meta = replace(
            existing,
            version=version,
            displayName=display_name,
            updatedAt=_now_iso(),
            enabled=False if widened_session_approval else existing.enabled,
            sessionApprovalConsentPending=(
                _pending_session_approval_after_manifest_change(
                    existing_pending=existing.sessionApprovalConsentPending,
                    requested_session_approval=requested_session_approval,
                    widened_session_approval=widened_session_approval,
                )
                if manifest_data
                else existing.sessionApprovalConsentPending
            ),
            resources=resources,
            lifecycle=lifecycle,
            approvedGrantsStored=existing.approvedGrantsStored or bool(manifest_data),
        )
        if not preserve_server_provenance:
            if source:
                meta.source = source
            meta.sourceUrl = requested_repository
            meta.sourceRegistry = source_registry if requested_repository else ""
            meta.sourceCommit = source_commit if requested_repository else ""
            meta.sourceSigner = source_signer if requested_repository else ""
            meta.origin = origin

        manifest_path = dest / APP_MANIFEST_FILENAME
        prior_manifest_text = (
            manifest_path.read_text(encoding="utf-8") if manifest_path.is_file() else None
        )
        # The record as it is on disk, restored byte for byte on rollback. A
        # rewrite of ``existing`` would add a consent key that a record from
        # before the key existed never had, and could record no consent needed.
        meta_path = dest / INSTALLED_META_FILENAME
        prior_meta_text = meta_path.read_text(encoding="utf-8") if meta_path.is_file() else None
        manifest_text = json.dumps(manifest_data, indent=2) + "\n" if manifest_data else ""
        # Deferred: keeps the Crew API grant code off the facade's import path.
        from kiro_crew.apps import crew_api_grant  # noqa: PLC0415

        # The writes below can roll back, so the App's Crew API grant is changed only
        # once they have all landed.
        failure: AppResult | None = None
        with crew_api_grant.held_until_commit(name):
            try:
                if manifest_data:
                    # Narrowing first: the new set is a subset of the old one, so
                    # it is safe beside either manifest.
                    _write_approved_grants(name, approved_grants)
                if manifest_data and (widened_session_approval or widened_grants):
                    # Disable (or hold back) first when adding a grant so the new
                    # manifest is never live beside metadata that authorizes it.
                    _write_installed(name, meta, on_written=_record_landed)
                    atomic_write(manifest_path, manifest_text)
                else:
                    # Remove the grant durably before clearing pending consent.
                    if manifest_data:
                        atomic_write(manifest_path, manifest_text)
                    _write_installed(name, meta, on_written=_record_landed)
            except Exception as exc:  # noqa: BLE001 - rolled back, then reported
                rollback_errors: list[str] = []
                # The record first: while the new one stands, the approvals it was
                # written with stay too, so a permission it gave up never comes back.
                if record_written:
                    try:
                        if prior_meta_text is not None:
                            atomic_write(meta_path, prior_meta_text)
                        else:
                            _write_installed(name, existing)
                        record_written = False
                    except (OSError, ValueError) as rollback_exc:
                        rollback_errors.append(f"metadata rollback failed: {rollback_exc}")
                if not record_written:
                    try:
                        # The set exactly as it was before this registration.
                        if manifest_data:
                            _restore_approved_grants(name, prior_grants_text)
                        # A widening write that turned the app off recorded a disable; the
                        # record is back, so that mark goes back too.
                        protected_app_state.set_owner_disabled(name, prior_owner_disabled)
                    except (OSError, ValueError) as rollback_exc:
                        rollback_errors.append(f"metadata rollback failed: {rollback_exc}")
                    try:
                        if manifest_data:
                            if prior_manifest_text is None:
                                manifest_path.unlink(missing_ok=True)
                            else:
                                atomic_write(manifest_path, prior_manifest_text)
                    except OSError as rollback_exc:
                        rollback_errors.append(f"manifest rollback failed: {rollback_exc}")
                detail = f"failed to persist external registration: {exc}"
                if rollback_errors:
                    detail += f" ({'; '.join(rollback_errors)})"
                failure = AppResult(
                    ok=False, name=name, error=detail, record_written=record_written
                )
            finally:
                # A refresh asked for by the first write may read the record before the
                # manifest (or its rollback) lands; ask once more now both are final.
                from kiro_crew.apps.hidden_sessions import request_hiding_refresh

                request_hiding_refresh()
        if failure is None or record_written:
            crew_api_grant.after_record_write(name, meta.enabled)
        if failure is not None:
            return failure
    else:
        # The approvals as they stand and whether a record is there, read before anything
        # changes: a write below that fails puts back the approvals and undoes only the
        # writes that landed (as ``install_app`` does).
        meta_path = dest / INSTALLED_META_FILENAME
        # Function-local, so the MCP helper's start-up never loads the decline record.
        from kiro_crew.apps import protected_app_declines  # noqa: PLC0415

        try:
            prior_held_text = protected_app_state.owner_held_snapshot(name)
            prior_declined_text = protected_app_declines.declined_snapshot(name)
            prior_set_text = _approved_grants_snapshot(name)
            prior_secret = protected_app_state.read_secret(name)
        except (OSError, UnicodeError, ValueError) as exc:
            return AppResult(
                ok=False, name=name, error=f"could not read the approvals of {name!r}: {exc}"
            )
        # Function-local, so this facade owner gains no module name (``_facade_mirror``).
        from kiro_crew.apps.manager_lookup import _record_absent  # noqa: PLC0415

        if not _record_absent(meta_path):
            # A record that is there but did not read, or a path something else occupies,
            # is not a fresh install: refused before anything changes, so a failed
            # registration never clears or replaces what an earlier install left.
            return AppResult(
                ok=False,
                name=name,
                error=(
                    f"the install record of {name!r} cannot be read; repair or remove its "
                    f"{INSTALLED_META_FILENAME}, then register it again"
                ),
            )
        # New registration. Ticked Bots that an earlier install under this name left
        # behind go first; if they cannot be removed, nothing is registered.
        # Deferred: an MCP server lists its tools without loading the Bot grant store.
        from kiro_crew.apps.bot_grant_store import remove_granted_bots

        try:
            remove_granted_bots(name)
        except (OSError, ValueError) as exc:
            return AppResult(
                ok=False, name=name, error=f"could not clear earlier Bot access for {name!r}: {exc}"
            )
        # Memory consent an earlier install under this name left behind goes too; if
        # it cannot be removed, nothing is registered.
        from kiro_crew.memory_provider.consent import revoke_app

        try:
            revoke_app(name)
        except (OSError, ValueError) as exc:
            return AppResult(
                ok=False,
                name=name,
                error=f"could not clear earlier memory consent for {name!r}: {exc}",
            )
        # Browsing sites the owner added for an earlier install go too.
        try:
            protected_app_state.forget_owner_browser_sites(name)
        except (OSError, ValueError) as exc:
            return AppResult(
                ok=False,
                name=name,
                error=f"could not clear earlier browsing sites for {name!r}: {exc}",
            )
        dest.mkdir(parents=True, exist_ok=True)
        meta = InstalledApp(
            name=name,
            version=version,
            displayName=display_name,
            # Callers that guard activation separately need the first durable
            # record disabled, just as a new session-control grant needs consent.
            enabled=not (widened_session_approval or start_disabled),
            sessionApprovalConsentPending=widened_session_approval,
            installedAt=_now_iso(),
            source=source,
            sourceUrl=requested_repository,
            sourceRegistry=source_registry if requested_repository else "",
            sourceCommit=source_commit if requested_repository else "",
            sourceSigner=source_signer if requested_repository else "",
            origin=origin,
            resources=resources,
            lifecycle=lifecycle,
            approvedGrantsStored=approved_grants is not None,
        )

        def _remove_record() -> None:
            nonlocal record_written
            meta_path.unlink(missing_ok=True)
            record_written = False

        try:
            # The data folder and the new secret first: a failure there changes nothing
            # else, and the manifest, written last and atomically, is never left replaced
            # beside approvals put back.
            app_data_dir(name)
            from kiro_crew.dashboard.token_auth import generate_app_secret  # noqa: PLC0415

            fresh_secret = generate_app_secret()
            # The protected store only: a copy an older release left in the app's folder
            # stays until the registration commits (``write_app_secret`` below).
            protected_app_state.write_secret(name, fresh_secret)
            if approved_grants is not None:
                if manifest_data:
                    # Function-local, so this facade owner gains no module name.
                    from kiro_crew.apps.builtin_owner_held import record_consent  # noqa: PLC0415

                    # The tools the install card listed and the owner sent back are their
                    # approval; a fresh registration's record replaces an earlier install's,
                    # as an install's does. A set recovered from the sealed store with no
                    # manifest is the earlier approval itself, so its record stays as it is.
                    record_consent(
                        name,
                        approved_grants,
                        {"agentTools": list(approved_grants.get("agentTools", ()))},
                        replace=True,
                    )
                _write_approved_grants(name, approved_grants)
                if manifest_data:
                    # Function-local, so this facade owner gains no module name.
                    from kiro_crew.apps.crew_api_grant import declined_on_card  # noqa: PLC0415

                    # The card's decision, as an install writes it; an earlier install's
                    # record under this name goes.
                    protected_app_declines.write_declined(
                        name, declined_on_card(new_permissions, crew_api_declined)
                    )
            else:
                # Nothing declared yet: the first manifest this route sends is approved
                # as declared; one written into the app's folder approves nothing.
                _write_awaiting_manifest(name)
            _write_installed(name, meta, on_written=_record_landed)
            # Persist manifest if provided (so dashboard can show full info).
            if manifest_data:
                atomic_write(
                    dest / APP_MANIFEST_FILENAME, json.dumps(manifest_data, indent=2) + "\n"
                )
        except Exception as exc:  # noqa: BLE001 - undone, then reported
            detail = f"failed to persist external registration: {exc}"
            undo_errors: list[str] = []
            # The record first, which no earlier one stood for (refused above). While it
            # stands, what it was written with stays too, so an approval that outlived an
            # earlier install never comes back beside it.
            try:
                _remove_record()
            except OSError as undo_exc:
                undo_errors.append(str(undo_exc))
            # Then each on its own, so one that fails does not keep the others: the
            # approvals and the disable mark the record's write may set before it writes.
            undos = [
                lambda: protected_app_state.restore_owner_held(name, prior_held_text),
                lambda: protected_app_declines.write_declined(name, prior_declined_text),
                lambda: _restore_approved_grants(name, prior_set_text),
                lambda: protected_app_state.set_owner_disabled(name, prior_owner_disabled),
                # The secret this call wrote first goes back to the one it replaced.
                lambda: (
                    protected_app_state.secret_path(name).unlink(missing_ok=True)
                    if prior_secret is None
                    else protected_app_state.write_secret(name, prior_secret)
                ),
            ]
            for undo in [] if record_written else undos:
                try:
                    undo()
                except (OSError, ValueError) as undo_exc:
                    undo_errors.append(str(undo_exc))
            if undo_errors:
                detail += f" (rollback failed: {'; '.join(undo_errors)})"
            from kiro_crew.apps.hidden_sessions import request_hiding_refresh

            request_hiding_refresh()
            if record_written:
                from kiro_crew.apps import crew_api_grant  # noqa: PLC0415

                crew_api_grant.after_record_write(name, meta.enabled)
            return AppResult(ok=False, name=name, error=detail, record_written=record_written)

    def _finish() -> AppResult:
        nonlocal activation_permitted
        # The record can be written before the manifest, and it kept what the manifest
        # then on disk declared.
        keep_declarations(name)
        # Ensure data directory exists
        app_data_dir(name)

        # Generate app secret only for new registrations — preserve existing secrets
        from kiro_crew.dashboard.token_auth import generate_app_secret, write_app_secret

        # The stored record alone: a registration from before the gateway kept it gets a new
        # secret IN ITS RESPONSE, the only channel a self-managed app has, rather than one
        # replaced behind its back.
        try:
            has_secret = protected_app_state.read_secret(name) is not None
        except (OSError, UnicodeDecodeError, ValueError):
            has_secret = False
        is_new_secret = not (existing and has_secret)
        if is_new_secret:
            if existing is None:
                # Stored inside the fresh registration's rollback block above. Now that it
                # committed, a copy an older release left in the app's folder goes, as
                # ``write_app_secret`` removes it: best effort, the stored secret stands.
                import contextlib  # noqa: PLC0415 - this facade owner gains no module name

                from kiro_crew.dashboard.token_auth import _legacy_secret_path  # noqa: PLC0415

                secret = fresh_secret
                with contextlib.suppress(OSError):
                    _legacy_secret_path(name).unlink()
            else:
                secret = generate_app_secret()
                write_app_secret(name, secret)
            # A first registration is an owner-authenticated install+enable (the route
            # requires an owner dashboard request), so it records the owner-enable marker
            # the token exchange reads (``validate_app_secret``). A re-registration records
            # it, governance permitting, only for a record a release that kept the secret in
            # the app's folder left: no stored secret, and a grant set sealed by the upgrade's
            # one-time import (``_import_app_tree_grants``). ``enabled`` is off while an owner
            # disable stands (``_read_installed``). Spec: dashboard-token-auth, "Who can mint one".
            carried_over = existing is not None and prior_grants_text is not None
            if meta.enabled and carried_over and activation_permitted is None:
                activation_permitted = _app_activation_denied(name) is None
            if meta.enabled and (not existing or (carried_over and activation_permitted)):
                if not grant_host_exec(name):
                    # The record is written; enabling it (the "already enabled" path)
                    # retries the marker.
                    return AppResult(
                        ok=False,
                        name=name,
                        error=(
                            f"registered {name}, but could not record that the owner "
                            "enabled it; free up space or fix the data folder's "
                            "permissions, then enable the app in the App Store"
                        ),
                    )
        else:
            # Every caller is owner-authenticated, and the folder holds no copy, so the
            # response is how a self-managed app gets its secret back, e.g. after a
            # registry install registered it first.
            try:
                secret = protected_app_state.read_secret(name) or ""
            except (OSError, UnicodeDecodeError, ValueError):
                secret = ""

        action = "updated" if existing else "registered"
        logger.info(
            "External app %s %s: v%s (origin=%s, resources=%s, lifecycle=%s)",
            name,
            action,
            version,
            origin,
            resources,
            lifecycle,
        )
        if session_control_widening is not None:
            sel().log_api_access(
                caller="app_register",
                operation="session_approval_widened",
                outcome="disabled",
                resources=f"name={name!r}",
                error=f"registration added {session_control_widening.keys}; re-enable to consent",
            )
            return AppResult(
                ok=True,
                name=name,
                message=(
                    f"{action} {name} v{version}; disabled because this manifest newly "
                    f"requests {session_control_widening.words} -- review it on the app page "
                    "and enable it"
                ),
                secret=secret,
                notice="session_approval_reconsent",
            )
        # Deferred, as above: a first registration does not reach that import.
        from kiro_crew.apps.crew_api_grant import asked_by_manifest  # noqa: PLC0415

        if asked_by_manifest(grant_widening):
            sel().log_api_access(
                caller="app_register",
                operation="grants_widened",
                outcome="staged",
                resources=f"name={name!r}",
                error="registration added permissions.api/events entries; approve to grant them",
            )
        result = AppResult(
            ok=True,
            name=name,
            message=f"{action} {name} v{version}",
            secret=secret,
        )
        return result

    # Function-local, so this facade owner gains no module name.
    from kiro_crew.apps.recorded_outcome import finish_recorded, keep_declarations  # noqa: PLC0415

    return finish_recorded(name, version, _finish)
