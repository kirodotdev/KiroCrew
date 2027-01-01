"""The install transaction: gates, clone, identity, build, ``onInstall``, register.

``install_from_registry`` runs every consent and admission gate before repository
bytes run, clones and builds through ``_clone_build_app`` with the identity and
admission gates between clone and build, checks again after the build and after
``onInstall``, records provenance from the final state, and restores or reports
every moved-aside checkout from its single ``finally``.

Its steps live in sibling owners: ``install_clone`` (clone, identity and admission,
build), ``install_rollback`` (putting a refused checkout back) and
``install_desktop_gate`` (the bundled interpreter's build-step verdict).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps import install_receipt
from kiro_crew.apps.admission import app_admission_denied, verified_signer
from kiro_crew.apps.app_redaction import unknown_permissions_warnings
from kiro_crew.apps.execution import (
    app_execution_denied,
    repository_bound_grant_denied,
    trusted_app_repository,
)
from kiro_crew.apps.manager import (
    AppResult,
    InstalledTreeRefused,
    get_app,
    install_app,
    registry_source_repository,
    update_app,
)
from kiro_crew.apps.manifest import (
    RESERVED_APP_NAME_CODE,
    AppManifest,
    app_name_error,
    is_reserved_app_name,
)
from kiro_crew.apps.registry_git_preflight import git_unavailable_refusal
from kiro_crew.apps.registry_pipeline import _FACADE
from kiro_crew.apps.registry_pipeline.catalog import (
    SOURCE_REGISTRY_PREFIX,
    _is_catalog_row,
    _manifest_shell_platform_refusal,
    _resolve_install_entry,
    resolve_installed_trust_repository,
)
from kiro_crew.apps.registry_pipeline.checkout import (
    _COMMIT_SHA_RE,
    _KILL_GRACE_PERIOD,
    _STRICT_SSH_ROUTE_CODE,
    _STRICT_SSH_ROUTE_REGISTRY_ERROR,
    _kill_process_group,
    _probe_settled,
    _resolved_clone_commit,
)
from kiro_crew.apps.registry_pipeline.git_targets import (
    _entry_git_url,
    _git_target_is_unsupported,
    _grant_repository,
    _strip_git_target_userinfo,
)
from kiro_crew.apps.registry_pipeline.indexes import _owner_tier_confirmed
from kiro_crew.apps.registry_pipeline.install_clone import (
    _clone_build_app,
    _InstallVerb,
    _refusal_line,
    _refuse_identity_mismatch,
    _report_retained_stale_checkouts,
)
from kiro_crew.apps.registry_pipeline.install_desktop_gate import (
    DESKTOP_BUILD_STEP_UNSUPPORTED,
    _desktop_build_refusal,
)
from kiro_crew.apps.registry_pipeline.install_rollback import (
    _desktop_layout_present,
    _register_and_check,
    _roll_back_post_script_refusal,
    _unpoison_rejected_checkout,
)
from kiro_crew.apps.registry_pipeline.manifests import _contained_join, _fetch_app_manifest
from kiro_crew.apps.registry_pipeline.process_wait import _communicate_with_timeout
from kiro_crew.apps.registry_pipeline.recovery import (
    _restorable_or_none,
    _slot_identity,
    _sweep_stale_checkouts,
    _undo_unfinished_source,
    app_source_dir,
    checkout_write_carveout,
)
from kiro_crew.apps.registry_pipeline.sources import (
    _owner_designated_repo_target,
    _registry_grantable,
    _sel_credential_grant,
)
from kiro_crew.apps.registry_pipeline.subprocess_env import _detect_probe_env, minimal_env
from kiro_crew.platform import redact_log_via_context as _redact_log_via_context
from kiro_crew.sandbox import (
    app_backend_secret_mask_targets,
    cgroup_scope_argv,
    create_subprocess_limited,
    sandboxed_spawn_argv,
    sandboxed_spawn_argv_async,
    wrap_argv,
    wrap_argv_async,
)
from kiro_crew.sel import sel
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(_FACADE)


class StreamingLogLines(list):
    """Drop-in replacement for ``list[str]`` that also pushes to an asyncio.Queue.

    Used by the streaming install endpoint to forward log lines in real-time
    without changing the signature of ``install_from_registry`` or any of its
    callees.  All existing ``log_lines.append()`` / ``.extend()`` calls work
    unchanged — the queue receives each line as it's added.
    """

    def __init__(self, queue: asyncio.Queue[str | None]) -> None:
        super().__init__()
        self._queue = queue

    def append(self, line: str) -> None:  # type: ignore[override]
        super().append(line)
        try:
            self._queue.put_nowait(line)
        except asyncio.QueueFull:
            pass  # drop if consumer is too slow

    def extend(self, lines) -> None:  # type: ignore[override]
        for line in lines:
            self.append(line)


_SCRIPT_TIMEOUT = 300

#: How much of a failed ``onInstall``'s output tail the gateway log keeps: about the
#: 50 lines the install response shows, and bounded even when one line is huge.
_SCRIPT_LOG_TAIL_CHARS = 4000


def _remote_controlled_url(entry: dict[str, Any]) -> bool:
    """Whether *entry*'s clone URL came from content we do not control.

    Drives the CREDENTIAL posture: a True answer means the clone runs
    credential-free and strict-sandboxed (:func:`anonymous_git_env`), because the
    URL is not one the owner typed.

    Both markers qualify. ``_registry`` is an external index's row. ``_catalog`` is
    the official catalog's, whose URL arrives in a document fetched over the network
    whose signature this client does not yet verify -- so it is remote-controlled in
    exactly the same way. Reading "no ``_registry``" as "owner-designated" held only
    while the sole marker-less rows came from the wheel's bundled seed, which the
    owner installed deliberately.
    """
    return bool(entry.get("_registry")) or bool(entry.get("_catalog"))


def _official_entry(entry: dict[str, Any]) -> bool:
    """Whether *entry* is an app WE list, which decides install-receipt eligibility.

    Deliberately NOT the negation of :func:`_remote_controlled_url`. A catalog row
    is remote-controlled (credential-free) AND official (receipt fires); collapsing
    both onto one boolean is what made the catalog row take owner credentials.
    """
    return not entry.get("_registry")


async def _retained_startup_refusal(name: str, log_lines: list[str]) -> dict[str, Any] | None:
    """Return a retryable refusal while old-version startup code remains live."""
    # Deferred to avoid registry -> hooks_integration -> manager import cycles at
    # module load. The dispatcher exists only in the gateway process; without it
    # there is no in-process retained startup task to own.
    from kiro_crew.apps.hooks_integration import stop_retained_startup_hooks

    if await stop_retained_startup_hooks(name, bounded=True):
        return None
    message = (
        f"cannot reinstall {name!r} while its timed-out startup hook is still "
        "running; retry after it exits"
    )
    log_lines.append(message)
    return {
        "ok": False,
        "name": name,
        "error": message,
        "code": "startup_hook_still_running",
        "retryable": True,
    }


def _trust_grant_would_stay_local(name: str) -> bool:
    """Whether re-granting trust for *name* would record a local source again.

    The trust grant endpoint binds to the INSTALLED app's provenance. When that
    provenance is positively local, the dialog can only ever record a local
    grant, which never covers a registry clone. Any failure to tell answers
    False, which keeps the existing consent-dialog behaviour.
    """
    try:
        installed = get_app(name)
        if installed is None:
            return False
        resolved, repository = resolve_installed_trust_repository(
            installed, allow_registry_lookup=False
        )
    except Exception:  # noqa: BLE001 - unknown provenance keeps the old path
        logger.warning("installed app trust provenance could not be resolved")
        return False
    return resolved and not repository


#: Why an app lifecycle hook is not run on native Windows. The one copy of the
#: text: ``run_lifecycle_script`` reports it for the sibling hooks too.
NATIVE_WINDOWS_HOOK_REFUSAL = (
    "app lifecycle hooks are not supported on native Windows (they run through /bin/bash)"
)


def _install_script_platform_refusal() -> str | None:
    """Why ``setup.onInstall`` cannot run on this host, or None when it can.

    ``onInstall`` runs through ``/bin/bash -c``, and native Windows has no
    ``/bin/bash``. The sibling hooks (``onEnable`` / ``onDisable`` /
    ``onUninstall``) refuse there up front in ``run_lifecycle_script``; this is
    the same policy for the one hook that runs in the install transaction, so
    the user gets a reason naming the platform instead of a spawn error that
    reads as the app's own script breaking.
    """
    if platform_compat.IS_POSIX:
        return None
    return f"install script not run: {NATIVE_WINDOWS_HOOK_REFUSAL}"


#: Why an app lifecycle hook is not run on a POSIX host where :func:`hook_bash`
#: finds nothing. Shared with ``run_lifecycle_script``, as the text above is.
NO_BASH_HOOK_REFUSAL = (
    "app lifecycle hooks run through bash, and this host has none in its system "
    "directories (such as /bin, /usr/bin or /run/current-system/sw/bin)"
)


def hook_bash() -> str | None:
    """The bash every app lifecycle hook runs through, or None when there is none.

    ``/bin/bash`` where it exists. NixOS keeps only ``sh`` in ``/bin``, so the
    other trusted system directories are tried next, never ``PATH``. The quiet
    lookup, because no hook timeout covers this and the other one's miss
    diagnostic walks ``PATH``, which a stalled mount can hang. Call it off the
    event loop: the system directories can sit on a stalled mount too.
    """
    if os.access("/bin/bash", os.X_OK):
        return "/bin/bash"
    return platform_compat.trusted_system_bin_quiet("bash")


def _adoption_pending(name: str) -> str | None:
    """The refusal for a pinned *name* whose record is still builtin-owned, else None."""
    from kiro_crew.apps.builtin_adoption_pins import adoption_pin

    pin = adoption_pin(name)
    if pin is None:
        return None
    from kiro_crew.apps.manager import builtin_owns_installed

    if not builtin_owns_installed(name):
        return None
    from kiro_crew.apps.builtin_adoption import pending_install_refusal

    return pending_install_refusal(pin)


async def _clear_earlier_memory_consent(name: str) -> str:
    """Remove memory consent an earlier app under *name* left, off the loop; the refusal.

    Only for a new registration (no install record there): an update keeps its consent,
    and so does a record that is there but does not read, which ``register_external_app``
    refuses before anything changes. A worker may wait for the consent lock, where the
    loop could only try it once; ``register_external_app`` then finds nothing left to clear.
    """

    def clear() -> None:
        from kiro_crew.apps.manager import (
            INSTALLED_META_FILENAME,
            _read_installed,
            _record_absent,
            app_dir,
        )
        from kiro_crew.memory_provider.consent import revoke_app

        record = app_dir(name) / INSTALLED_META_FILENAME
        if _record_absent(record) and _read_installed(name) is None:
            revoke_app(name)

    try:
        await asyncio.to_thread(clear)
    except (OSError, ValueError) as exc:
        return f"could not clear earlier memory consent for {name!r}: {exc}"
    return ""


async def install_from_registry(
    name: str,
    log_lines: list[str] | None = None,
    *,
    resolved_entry: dict[str, Any] | None = None,
    start_disabled: bool = False,
    before_replace: Callable[[], Awaitable[None]] | None = None,
    via: str = "store",
    agent_tools_consent: list[str] | tuple[str, ...] = (),
    grants_consent: object = None,
    shown_grants: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Clone an app from its git repo and install it.

    Source code is cloned to ``~/.kiro/crew/app-sources/{name}/`` (persistent,
    survives reboots, used by app update scripts).

    For self-managed apps (``managed: "self"`` in registry), only the clone +
    install script is run — Kiro Crew does NOT copy files to ``~/.kiro/crew/apps/``
    or register resources via bridges.  The app registers itself at runtime.

    For kirocrew-managed apps, files are copied to ``~/.kiro/crew/apps/{name}/``
    and resources are registered via bridges.py as usual.

    Args:
        name: Registry app name.
        log_lines: Optional list to collect log output.  Pass a
            :class:`StreamingLogLines` instance to stream logs in real-time
            via the SSE install endpoint.  If *None*, a plain ``list`` is used
            (original behaviour).
        resolved_entry: The registry row to act on, already resolved by a caller
            that fetched it fresh (the default-install pass). It replaces the
            lookup, whose answer may come from the agent-writable index cache, so
            no field the install executes (``detectInstalled``, the clone
            coordinates) can change between the caller's check and this use.
            Every later gate still runs on it. Refused for an app that is already
            installed, whose source pin it would otherwise skip. *None* resolves
            as before.
        start_disabled: Create new self-managed records disabled for a caller
            that performs the guarded enable separately. Managed installs already
            start disabled. Existing records keep their enabled state.
        before_replace: Awaited right before a managed app's files are copied in,
            once every gate, the build and ``onInstall`` have passed. An update takes
            the app down here; a self-managed app replaces no installed file.
        via: How the install was asked for, the ``via`` of
            ``kirocrew.app.installed`` and ``kirocrew.app.updated``: ``store`` (the
            store routes, the default) or ``default`` (the default-apps pass).
        agent_tools_consent: The ``agentTools`` entries the owner's trust card
            listed, approved by a fresh install where the manifest declares them
            (``install_app``). An update approves no tool of its own.
        grants_consent: The request's ``grantsConsent``, as sent: the ``pods`` and
            ``api`` entries the owner's trust card listed. A fresh install records the
            held ones the resolved row's card lists too (``builtin_owner_held``); an
            update records none. Its ``hosts`` entries approve ``permissions.hosts`` on a
            fresh install only where the resolved row's card listed them and the fetched
            manifest declares the same (``hosts_grant.card_hosts_consent``). Its
            ``ownerActions`` entries approve, on a fresh install, the kinds the fetched
            manifest declares the same way (``owner_actions_manifest.card_consent``).
            Its ``crewApi``
            entries approve, on a fresh install, the entries for the app's own Bots the
            fetched manifest declares too (``crew_api_grant.card_consent``); with none
            sent, none of those is. The app's own chats' entries are approved as declared.
        shown_grants: What a change card listed, for the writer that registers the app to
            compare with the manifest it reads (``card_install_grants``). ``None``, the
            App Store's install, passes nothing on.

    Steps:
    1. Validate the app exists in the trusted registry JSON
    2. Clone the repo to ~/.kiro/crew/app-sources/{name}/ (timeout: 60s)
    3. Build it (npm/pip, auto-detected) then run the install script from
       app.json if any (timeout: 300s)
    4. For kirocrew-managed: call install_app() or update_app()
    5. Store ``registry:<name>`` plus structured provenance (source URL,
       originating registry, resolved commit, verified signer) for future updates

    Returns a dict with ok, name, message/error, and log output.
    """
    # Only a card's press passes on what it listed: the store's calls stay as they were.
    card: dict[str, Any] = {} if shown_grants is None else {"shown_grants": shown_grants}
    # An already-installed app that carries provenance may only be re-installed
    # (updated) from the source it came from; fresh installs and legacy records
    # keep the historical bare-name lookup. Blocking reads → off the loop.
    # Reject an inadmissible name BEFORE the registry lookup and any
    # clone/build/onInstall work. The manifest/self-registration gates repeat
    # this check, but for a self-managed app they only fire at runtime
    # self-registration — without this early refusal the install would clone,
    # build, and run onInstall, then report success while leaving an
    # unregisterable checkout behind. Name admissibility is independent of
    # registry contents, so this precedes _resolve_install_entry.
    name_error = app_name_error(name)
    if name_error:
        outcome_early: dict[str, Any] = {
            "ok": False,
            "name": name,
            "error": name_error,
            "log": "",
        }
        # `code` only for the reserved-name refusals — same contract as the
        # register_external_app path (is_reserved_app_name gates the code there).
        if is_reserved_app_name(name):
            outcome_early["code"] = RESERVED_APP_NAME_CODE
        return outcome_early

    # A pinned former built-in whose record is still the built-in's switches to its
    # repository only through adoption. A registry install here would keep
    # `origin=builtin`/`lifecycle=locked` on a registry tree, so refuse it before
    # any clone, saying what this host does next.
    adoption_refusal = await asyncio.to_thread(_adoption_pending, name)
    if adoption_refusal is not None:
        return {"ok": False, "name": name, "code": "adoption_pending", "error": adoption_refusal}

    # A marketplace app is never replaced from the registry either: refuse it before
    # any clone, and before ``before_replace`` takes the app down (``update_app`` only
    # refuses after that, and the update would then be rolled back).
    from kiro_crew.apps.market_source import MARKET_OVERWRITE_HINT, is_market_source

    installed = await asyncio.to_thread(get_app, name)
    if installed is not None and is_market_source(installed.get("source")):
        error = f"{name!r} cannot be updated from the registry. {MARKET_OVERWRITE_HINT}"
        try:
            sel().log_api_access(
                caller="app_install_from_registry",
                operation="provenance",
                outcome="rejected",
                resources=f"name={name!r}",
                error=error,
            )
        except Exception as exc:  # an audit failure must never mask the refusal
            logger.debug("SEL audit failed for %s market refusal: %s", name, exc)
        return {"ok": False, "name": name, "code": "app_update_market_source", "error": error}

    # An installed app whose folder is a git checkout keeps its files: refuse that
    # here too, before any clone and before the take-down.
    from kiro_crew.apps.manager import app_dir, git_checkout_obstruction

    if installed is not None:
        checkout = await asyncio.to_thread(git_checkout_obstruction, app_dir(name))
        if checkout:
            return {"ok": False, "name": name, "code": "app_update_git_checkout", "error": checkout}

    entry: dict[str, Any] | None
    if resolved_entry is not None:
        # Fresh installs only. An installed app is pinned to its recorded source
        # (``_resolve_install_entry``), and a caller-supplied row must not skip that.
        if await asyncio.to_thread(get_app, name) is not None:
            return {
                "ok": False,
                "name": name,
                "error": f"app {name!r} is already installed; a resolved entry is for fresh installs",
            }
        entry, pin_error = dict(resolved_entry), ""
    else:
        entry, pin_error = await asyncio.to_thread(_resolve_install_entry, name)
    if pin_error:
        try:
            sel().log_api_access(
                caller="app_install_from_registry",
                operation="provenance_mismatch",
                outcome="rejected",
                resources=f"name={name!r}",
                error=pin_error,
            )
        except Exception as exc:  # an audit failure must never mask the refusal
            logger.debug("SEL audit failed for %s provenance mismatch: %s", name, exc)
        return {"ok": False, "name": name, "error": pin_error}
    if not entry:
        return {"ok": False, "error": f"app {name!r} not found in registry"}

    git_url = _entry_git_url(entry)
    if not git_url:
        return {"ok": False, "error": f"app {name!r} has no git URL configured"}
    if _git_target_is_unsupported(git_url):
        return {
            "ok": False,
            "name": name,
            "error": (
                "app registry clone URL contains an unsupported query or fragment or "
                "an ambiguous Git transport identity"
            ),
            "code": "invalid_registry_source",
        }
    # Before any gate that asks the operator for something: a trust grant or an
    # admission answer cannot help a host that has no git to fetch this row with.
    git_refusal = await asyncio.to_thread(git_unavailable_refusal, name)
    if git_refusal is not None:
        return git_refusal
    persisted_git_url = _strip_git_target_userinfo(git_url)

    # A per-app execution grant is consent to the repository the operator saw,
    # not to whichever repository later claims the same app name. New grants
    # record that coordinate; a legacy name-only grant needs one-time re-consent
    # before repository-backed bytes can be fetched or executed. This gate runs
    # before manifest fetch, credential selection, clone, build, or setup code.
    granted_repository = trusted_app_repository(name)
    trust_denied = repository_bound_grant_denied(name, repository=git_url)
    if trust_denied:
        # The exact coordinates are comparison inputs, not log/API data. Clone
        # URLs can contain userinfo credentials; every copy of this reason is
        # audited or returned to the dashboard, so keep it credential-free.
        reason = trust_denied
        # A bound mismatch must first be revoked. A legacy unbound grant instead
        # needs the normal consent dialog, whose stable trigger is the execution
        # denial code. Keep both existing wire behaviours explicit.
        code = "app_trust_repository_mismatch" if granted_repository else "app_execution_denied"
        # An unbound grant over an app still installed from a local folder is
        # the one case the consent dialog cannot fix: the grant endpoint binds to
        # the INSTALLED source, so granting again re-records a local grant and
        # this refusal repeats forever. Answer it with its own code, so the
        # dialog does not open, and carry the repository this update would
        # install from. That coordinate is the consent proof the update route
        # takes to switch the grant to the repository (``handle_update_app``).
        # It is the grant form, which the storefront rows already expose as
        # ``trustRepository``; the clone URL itself stays out of the response.
        trust_repository = ""
        if not granted_repository and await asyncio.to_thread(_trust_grant_would_stay_local, name):
            code = "app_trust_local_only"
            trust_repository = _grant_repository(git_url)
            reason = (
                "this app is trusted for its local source only, so that trust does "
                "not cover the repository version this update installs. Trust the "
                "repository to update the app from it; its data is kept"
            )
        audit_operation = (
            "trust_repository_mismatch"
            if granted_repository
            else "trust_repository_binding_required"
        )
        try:
            sel().log_api_access(
                caller="app_install_from_registry",
                operation=audit_operation,
                outcome="rejected",
                resources=f"name={name!r}",
                error=reason,
            )
        except Exception as exc:  # an audit failure must never mask the refusal
            logger.debug("SEL audit failed for %s trust repository mismatch: %s", name, exc)
        trust_refusal: dict[str, Any] = {
            "ok": False,
            "name": name,
            "error": reason,
            "code": code,
        }
        if trust_repository:
            trust_refusal["trustRepository"] = trust_repository
        return trust_refusal

    raw_repo = entry.get("repo", "")
    repo = _strip_git_target_userinfo(raw_repo) if isinstance(raw_repo, str) else ""
    branch = entry.get("branch", "main")
    subdirectory = entry.get("subdirectory", "")
    # Pinning is a CATALOG mechanism, so the pin is read only for a catalog row.
    #
    # `commit` is on the row-projection allowlist (`_REGISTRY_ROW_KEYS`), and that
    # projection also builds rows from an external registry's index -- untrusted,
    # index-controlled JSON. Reading it unconditionally would hand that index a
    # capability its `branch` field cannot express: a fetch BY SHA reaches objects
    # no branch contains (a commit force-pushed away, or one that only ever existed
    # on a side ref), while a branch clone can only ever reach what a ref points at.
    # The owner-configured `branch` would then stop bounding which code gets built
    # and runs `onInstall`.
    #
    # `_is_catalog_row` is the right test rather than a bare `_catalog` check,
    # because `_catalog` is index-settable while `_registry` is attached server-side
    # per configured registry and cannot be forged.
    if _is_catalog_row(entry):
        commit = str(entry.get("commit", "") or "")
    else:
        commit = ""
        if entry.get("commit"):
            # Not a refusal: `branch` is exactly the coordinate such a row is
            # entitled to, so honouring it is correct. But an index author who
            # believes they pinned deserves to see that they did not.
            logger.warning(
                "ignoring commit pin on non-catalog row %r: pinning is a catalog "
                "mechanism; installing from branch %r instead",
                name,
                branch,
            )

    # The pin is honoured or the install is refused -- there is no third option.
    #
    # `branch` above defaults to "main", and that default is what makes a quiet
    # failure possible: a catalog row carries a commit and no branch, so a path
    # that ignored `commit` would clone the tip of "main", SUCCEED, and record the
    # tip's commit as this app's provenance. The store would then look like it
    # installs pinned bytes while installing whatever the app's default branch
    # holds today. Refusing a malformed pin is the only safe answer, because the
    # alternative is inventing coordinates nobody signed.
    if commit and not _COMMIT_SHA_RE.match(commit):
        return {
            "ok": False,
            "name": name,
            "error": (
                f"app {name!r} carries a malformed pinned commit; refusing to "
                f"install rather than fall back to a branch"
            ),
        }

    # Confused-deputy defense on the INSTALL path (companion to the automatic
    # browse/refresh defense in ``anonymous_git_env``). An entry that came from
    # an owner-configured *external* registry index carries ``_registry`` (set
    # when the index is fetched/cached); its ``repo`` URL is index-controlled
    # content, not a repo the owner typed — the owner clicked Install on an
    # index-authored name/description. Because ``is_clone_host_trusted`` is
    # host-granular, such an entry can point at a private *sibling* repo on the
    # owner's own trusted forge; cloning it with the gateway's ambient git/ssh
    # identity would read that private repo as a confused deputy. So an
    # index-originated install clones credential-free + strict-sandboxed too.
    # Bundled (curated, shipped with Kiro Crew) entries have no ``_registry`` marker
    # and remain owner-designated → full credentials.
    #
    # Same-repo credential carve-out: when the entry's effective clone URL is
    # byte-identical to the owner-configured registry repo URL, the
    # confused-deputy argument does not apply — the owner explicitly designated
    # exactly that URL by adding the registry. The carve-out flips BOTH env
    # AND sandbox mode together (the strict sandbox hiding ~/.ssh is the
    # load-bearing enforcement on credential-helper setups, not the env alone).
    # Sibling repos on the same host remain anonymous+strict.
    # Credential posture and OFFICIALNESS are two different questions, and a
    # catalog row is the case that separates them: its URL arrives in a document
    # fetched over the network whose signature this client does not yet verify, so
    # it is remote-controlled content exactly like an external index's URL -- but
    # it IS an app we list, so its install receipt must still fire.
    #
    # Treating "no `_registry`" as "the owner designated this repo" was true while
    # the only marker-less rows came from the wheel's bundled seed, which the owner
    # installed deliberately. A catalog row is not that: nobody typed its URL, and
    # a repointed row on a trusted forge would otherwise be cloned with the
    # gateway's ambient git/ssh identity -- the confused-deputy read this posture
    # exists to prevent.
    index_originated = _remote_controlled_url(
        entry
    )  # OFFICIALNESS is decided from `_registry` ALONE, and BEFORE the
    # owner-designated carve-out below: that carve-out flips index_originated as a
    # CREDENTIAL decision (owner explicitly designated the repo), but an
    # external-index entry never becomes an official-catalog entry — install
    # receipts must not fire for it. A catalog row has no `_registry`, so it stays
    # official even though it takes the credential-free posture above.
    official_entry = _official_entry(entry)
    # The originating external registry id, recorded as provenance. Empty means
    # the bundled catalog shipped with Kiro Crew, which is itself a distinct source.
    # Captured BEFORE the owner-designated carve-out (same reasoning as above):
    # the entry still came from that external registry, and provenance must say so.
    source_registry = _strip_git_target_userinfo(str(entry.get("_registry", "") or ""))
    owner_designated_target = (
        await asyncio.to_thread(_owner_designated_repo_target, entry) if index_originated else ""
    )
    if index_originated and owner_designated_target:
        index_originated = False
        _sel_credential_grant("install_from_registry", _entry_git_url(entry) or "")
    elif index_originated and await _owner_tier_confirmed(entry):
        # An ``owner``-tier registry re-confirmed this exact clone URL in a fresh
        # fetch of its index. Install-only and never from the cache — see
        # `_owner_tier_confirmed`.
        index_originated = False
        _sel_credential_grant("install_from_registry_owner_tier", _entry_git_url(entry) or "")
    # Capture event kind before clone/build/install scripts can register or
    # otherwise change app state. The receipt describes this call's starting
    # state, not an intermediate side effect.
    was_installed = await asyncio.to_thread(get_app, name) is not None

    # Fetch the app's manifest for platform info and install script. This is a
    # read-only metadata fetch (git archive of app.json), safe to do before the
    # admission gate so a correctly-signed manifest can be passed to it.
    # Same-repo carve-out: if the entry is from an external index but its clone
    # URL matches the owner-configured registry repo (index_originated was
    # flipped to False above), use owner credentials for the manifest fetch too.
    manifest_owner_designated = bool(entry.get("_registry")) and not index_originated
    manifest = await _fetch_app_manifest(
        repo,
        branch,
        subdirectory,
        app_name=name,
        git_url=owner_designated_target or git_url,
        owner_designated=manifest_owner_designated,
        commit=commit,
        wait_on_progress=True,
    )

    # Admission: gate AFTER the manifest fetch (so a signed manifest is verified)
    # but BEFORE the repo is cloned and setup.onInstall runs, so a banned /
    # non-allowlisted / unsigned app is never cloned nor its install script run.
    admission_manifest = AppManifest.from_dict(manifest) if manifest else None
    # A lifecycle timeout `int()` cannot read is recorded by the parse, not raised,
    # and refused here so nothing is cloned and no `onInstall` runs for a manifest
    # install validation always refuses.
    setup_errors = admission_manifest.setup.validate() if admission_manifest else []
    if setup_errors:
        return {"ok": False, "name": name, "error": f"invalid app.json: {'; '.join(setup_errors)}"}
    # The version is not asked here: this manifest can be a stale local checkout.
    # The clone-time admission (``_clone_build_app_locked``) asks it on the
    # fetched manifest, before the build or ``onInstall`` runs.
    denied = await asyncio.to_thread(
        app_admission_denied,
        name,
        manifest=admission_manifest,
        action="install_from_registry",
        check_version=False,
    )
    if denied:
        sel().log_api_access(
            caller="app_install_from_registry",
            operation="admission",
            outcome="rejected",
            resources=f"name={name!r}",
            error=denied,
        )
        return {"ok": False, "name": name, "error": f"blocked by admission policy: {denied}"}

    # An automatic update refuses any permission the new version adds. Asked of
    # the prefetched manifest here only to skip a clone, build and ``onInstall``
    # whose result would be refused anyway; ``update_app`` asks again of the
    # cloned manifest, which is the answer that binds.
    from kiro_crew.apps import update_consent

    if update_consent.permission_widening_refused() and admission_manifest is not None:
        from kiro_crew.apps.manager import get_app_manifest

        installed_manifest = await asyncio.to_thread(get_app_manifest, name)
        if installed_manifest is None:
            # No baseline to compare with: refuse rather than read "unknown" as
            # "nothing approved", which a version declaring less would pass.
            return {
                "ok": False,
                "name": name,
                "error": update_consent.UNREADABLE_BASELINE_REFUSAL,
                "code": update_consent.NEEDS_CONSENT_CODE,
            }
        widened = update_consent.widened_permissions(
            installed_manifest.permissions, admission_manifest.permissions
        )
        widened += update_consent.widened_desktop(
            installed_manifest.desktop, admission_manifest.desktop
        )
        if widened:
            return {
                "ok": False,
                "name": name,
                "error": update_consent.consent_refusal(widened),
                "code": update_consent.NEEDS_CONSENT_CODE,
            }

    # NOTE: the provenance signer is computed LATER, from the identity-checked
    # CLONED manifest — not from this pre-clone prefetch. An update can pull a
    # commit whose manifest is not signed (or is signed by someone else);
    # provenance must record the artifact actually installed, not the preview.

    # Platform compatibility check — if the app requires a specific OS and
    # Kiro Crew is running on an incompatible platform, return client install
    # instructions instead of attempting a server-side install.
    manifest_platform = (manifest or {}).get("platform", {})
    from kiro_crew.apps.manifest import PlatformConfig

    # The parsed `os`, not the raw JSON: `null` means unset and any other
    # non-list supports no platform, and neither can be iterated raw.
    required_os = (admission_manifest.platform if admission_manifest else PlatformConfig()).os
    install_mode = manifest_platform.get("installMode", "server")

    if install_mode == "client" and not PlatformConfig(os=required_os).supports_platform(
        sys.platform
    ):
        client_install = manifest_platform.get("clientInstall", {})
        os_label = ", ".join(o.capitalize() if o != "macos" else "macOS" for o in required_os)
        return {
            "ok": False,
            "needsClientInstall": True,
            "name": name,
            "clientInstall": client_install,
            "platform": {"required": required_os, "current": PlatformConfig.current_os()},
            "error": f"This app requires {os_label} and must be installed on your local machine.",
        }

    is_self_managed = entry.get("resources") == "app"
    # An automatic update never turns a gateway-managed app into one that
    # registers itself: that path writes the new manifest through
    # ``register_external_app`` and never reaches ``update_app``'s consent check.
    if is_self_managed and update_consent.permission_widening_refused():
        return {
            "ok": False,
            "name": name,
            "error": "the new version registers its own resources, which needs your approval",
            "code": update_consent.NEEDS_CONSENT_CODE,
        }
    if log_lines is None:
        log_lines = []

    startup_refusal = await _retained_startup_refusal(name, log_lines)
    if startup_refusal is not None:
        return startup_refusal

    # Validate minKiroCrewVersion if declared
    min_version = (manifest or {}).get("minKiroCrewVersion", "")
    if min_version:
        from kiro_crew.apps.version import check_min_version

        ver_err = check_min_version(min_version)
        if ver_err:
            return {
                "ok": False,
                "name": name,
                "error": ver_err,
            }

    # detectInstalled, clone/build, dependency setup, and onInstall are all
    # executable third-party surfaces and share the same explicit admission.
    # A pressed update that gains something at once asks here, before the clone. A row
    # with no pin can answer from the installed checkout, so the clone is asked again
    # before its build (``_clone_build_app``), and what the build and what ``onInstall``
    # left is asked below. The check that binds comes last, in ``update_app`` or before a
    # self-managed app is registered.
    from kiro_crew.apps import card_install_grants, update_ask
    from kiro_crew.apps.manager import UpdateWaits

    asks = (
        await asyncio.to_thread(update_ask.installed_question, name, admission_manifest, early=True)
        if admission_manifest is not None
        else None
    )
    execution_denied = app_execution_denied(
        name,
        action="registry_install",
        caller="registry",
        repository=git_url,
    )
    if execution_denied:
        return {
            "ok": False,
            "name": name,
            "error": f"blocked by execution policy: {execution_denied}",
            # Same wire contract as the openCommand denial in routes_enable.py: the
            # frontend keys its affordance off `code`, never off this prose.
            # Without it the App Store cannot tell "needs a trust grant" from
            # any other install failure and the consent modal never opens.
            "code": "app_execution_denied",
            "log": "\n".join(log_lines),
            # The trust window lists these too, so one yes covers both.
            **(asks or {}),
        }
    if asks is not None:
        return {**update_ask.refusal(name, asks), "log": "\n".join(log_lines)}

    # Guard: check if already installed externally (e.g. user ran setup.sh manually)
    detect_cmd = entry.get("detectInstalled", "")
    detect_refusal = _manifest_shell_platform_refusal() if detect_cmd else None
    if detect_refusal:
        # No /bin/sh to run the probe through. Say so in the install log the user
        # reads, instead of a spawn error swallowed as "not installed", and go on:
        # the install proceeded on this host before, and still does.
        log_lines.append(f"detectInstalled not run: {detect_refusal}")
        logger.warning("detectInstalled not run for %s: %s", name, detect_refusal)
    elif detect_cmd:
        try:

            base_cmd = ["/bin/sh", "-c", detect_cmd]
            # Through the single sandboxed-spawn chokepoint, not a hand-rolled
            # wrap + cgroup pair: it applies the strict launcher, the credential
            # scrub and the cgroup DoS ceiling, AND it forwards the systemd bus
            # locators that the ceiling's own `systemd-run --user` wrapper needs
            # to reach the user bus, dropping them again with an `env -u` shim
            # inside the scope so the probe itself never sees a live bus address.
            # A caller-built env that omits those locators makes `systemd-run`
            # exit 1 before the command runs, which with DEVNULL stderr reads as
            # "not installed" for every app on a cgroup-delegated host.
            #
            # `_detect_probe_env` is the credential-free base it scrubs on top of:
            # no agent socket, no git credential helper, no prompt, no toolchain
            # variable. The command string comes from a registry manifest, which
            # is untrusted content, and `strict` mode's own scrub only runs when
            # the launcher does -- not on Windows, and not on a host with no
            # sandbox backend plus agent.sandbox_allow_unsandboxed_exec -- so the
            # env handed over here is the only control left on those hosts.
            sandboxed_cmd, probe_env, _cleanup = await sandboxed_spawn_argv_async(
                base_cmd,
                mode="strict",
                env=_detect_probe_env(),
                # ``strict`` leaves run/ and .local_secret readable, and this shell string
                # comes from a registry manifest.
                extra_hidden_dirs=await asyncio.to_thread(app_backend_secret_mask_targets),
                _prepare=sandboxed_spawn_argv,
            )
            proc = await create_subprocess_limited(
                *sandboxed_cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=probe_env,
                start_new_session=platform_compat.IS_POSIX,
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
            )
            await _communicate_with_timeout(proc, timeout=5)
            if proc.returncode == 0:
                return {
                    "ok": False,
                    "name": name,
                    "error": f"{name} is already installed on this machine. "
                    f"Launch it to register with Kiro Crew automatically.",
                }
        except (asyncio.TimeoutError, OSError):
            pass

    build_result: dict[str, Any] = {}
    slot_before = await asyncio.to_thread(_slot_identity, app_source_dir(name))
    # Cleared only after the transaction durably succeeds; the `finally` below reads it.
    durable_success = False
    # Every `return` below assigns here first (named `outcome`, not `result` —
    # the kirocrew-managed path below already uses `result` for the
    # install_app/update_app return value). `"log"` is stamped from
    # `log_lines` at assignment time, but the `finally` backstop can append to
    # `log_lines` (a restore confirmation, or the restore-failed WARNING) AFTER
    # that value is already computed — a `return`'s expression is evaluated
    # before `finally` runs, and `str.join` produces an immutable copy, so a
    # later append never reaches an already-built "log" string. Because
    # dicts ARE mutable, holding the same object here and re-stamping
    # `outcome["log"]` at the end of `finally` (below) closes that gap instead
    # of the WARNING silently never reaching the log the user sees.
    outcome: dict[str, Any] | None = None
    try:
        # Best-effort sweep of aged .stale-* / .partial-* dirs before the
        # install — prevents unbounded accumulation without blocking.
        await _sweep_stale_checkouts()

        # The verb every refusal line of this run carries. The page titles its
        # log panel "Install log" or "Update log" by whether this app has an
        # installed record, and the copy step below chooses `update_app` or
        # `install_app` by that same record, so the streamed lines read it too
        # -- one fact, three readers. Blocking read -> off the loop. The route
        # handler holds app_lifecycle_lock(name) across the whole transaction,
        # so the answer cannot change between here and the copy step.
        verb: _InstallVerb = "update" if await asyncio.to_thread(get_app, name) else "install"

        # Step 1: Clone the app repo and build it (npm/pip auto-detected).
        # `git clone` handles fetch + branch checkout; a subsequent install
        # run fast-forwards the existing clone instead of re-cloning. The
        # cleanup state for later gates (_checkout_preexisted /
        # _pre_pull_commit) rides on build_result — it describes the ACTIVE
        # checkout, accounting for a move-aside re-clone.
        # The credential-free URL the clone below runs against; every rollback pins to it.
        clone_git_url = _strip_git_target_userinfo(owner_designated_target or git_url)
        build_result = await _clone_build_app(
            owner_designated_target or git_url,
            name,
            log_lines,
            branch=branch,
            index_originated=index_originated,
            # Passed so the BUILD runs where the package is. The containment check
            # below is still authoritative for choosing app.json's directory.
            subdirectory=subdirectory,
            entry_repo=repo,
            commit=commit,
            # The registry entry's resource ownership feeds the desktop gate: the
            # runtime provisions only the apps it installs and spawns itself.
            self_managed=is_self_managed,
            verb=verb,
        )
        if not build_result["ok"]:
            # A pre-build refusal (identity/admission gate inside
            # _clone_build_app), a failed clone, or a failed build may have left
            # a non-restorable origin-mismatch checkout moved aside. Retained-stale
            # reporting and restorable-stale restoration are both owned by the
            # single `finally` below: it runs on every exit, knows durable_success,
            # and re-stamps outcome["log"], so no per-exit report or log join is
            # needed here.
            outcome = {**build_result}
            if outcome.get("code") == _STRICT_SSH_ROUTE_CODE and await asyncio.to_thread(
                _registry_grantable, str(entry.get("_registry") or "")
            ):
                # A grant would clone this row with the operator's ssh setup. A
                # catalog row, a build-pinned registry and a granted one keep the
                # plain sentence: there is nothing for them to grant.
                outcome["error"] = _STRICT_SSH_ROUTE_REGISTRY_ERROR
            return outcome

        app_source = build_result["pkg_dir"]
        clone_root = app_source
        if subdirectory:
            # ``subdirectory`` is untrusted index-controlled content. Join it
            # under the cloned source root with symlink-resolving containment so
            # an absolute/``..``/symlink value cannot point app.json (and thus
            # setup.onInstall) at an attacker-selected path outside the clone.
            contained = _contained_join(app_source, subdirectory)
            if contained is None:
                # subdirectory FAILED containment here — by definition it is
                # an escaping value (absolute, "..", or a symlink pointing
                # outside app_source). It must never be joined onto pkg_dir
                # for a filesystem write; that is exactly what
                # _contained_join guards against. The manifest-restore step
                # of _unpoison_rejected_checkout writes to
                # ``pkg_dir / manifest_relpath`` when checkout_preexisted is
                # True, so passing the raw subdirectory as manifest_relpath
                # there would let a symlinked subdirectory redirect that
                # write outside the sandboxed checkout.
                #
                # A successful clone+build already ran (build_result["ok"] is
                # True), so any moved-aside checkout from a branch/origin
                # re-convergence must not be silently stranded by this
                # refusal — but only the delete-this-run's-checkout /
                # restore-previous-checkout branch of the helper (taken when
                # checkout_preexisted is False) is safe here: it never
                # touches manifest_relpath. When the checkout PRE-existed,
                # skip cleanup entirely and return the refusal as-is rather
                # than risk that write.
                if not build_result.get("_checkout_preexisted"):
                    # Restoring a moved-aside checkout here means giving the
                    # rejected clone's own pkg_dir back to the CALLER as the
                    # active checkout, even though the containment gate just
                    # refused it. That is only safe for a restorable
                    # (same-origin, branch-drift) stale, never for a
                    # non-restorable (origin-mismatch, different repository)
                    # one — restoring an origin-mismatched stale here is
                    # exactly the "hand the build the tree the gate refused"
                    # case _restorable_stale exists to prevent, so it must be
                    # filtered out the same way every other restoration site
                    # in this module filters it.
                    await _unpoison_rejected_checkout(
                        name,
                        app_source_dir(name),
                        log_lines,
                        git_url=clone_git_url,
                        checkout_preexisted=False,
                        pre_pull_commit="",
                        restore_from=_restorable_or_none(
                            build_result.get("_pending_stale_cleanup"),
                            build_result.get("_restorable_stale"),
                        ),
                    )
                # The _unpoison above restores only a restorable stale, so an
                # origin-mismatch one is stranded here — the `finally`-owned
                # reporter names it and re-stamps outcome["log"].
                outcome = {
                    "ok": False,
                    "name": name,
                    "error": f"unsafe subdirectory {subdirectory!r} escapes the app source root",
                }
                return outcome
            app_source = contained

        # NOTE: a missing app.json is handled by the identity gate below
        # (fail-closed: unreadable manifest == mismatch), so a build step that
        # DELETES the manifest still goes through the refusal path and its
        # checkout cleanup rather than returning early with a poisoned tree.

        # Read the cloned repo's app.json once: it decides both the app's
        # IDENTITY and its install script.
        # Trust model: curated registry entry → cloned repo → app.json
        # (maintained by the app author).  The install script has the same
        # trust level as any code you clone and build locally.
        manifest_data: dict[str, Any] | None = None
        try:
            manifest_raw = await asyncio.to_thread(
                (app_source / "app.json").read_text,
                "utf-8",
            )
            parsed = loads_user_json(manifest_raw)
            if isinstance(parsed, dict):
                manifest_data = parsed
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            logger.debug("cloned app.json for %s is unreadable: %s", name, exc)

        # IDENTITY GATE, second pass: the primary gate already ran inside
        # _clone_build_app BEFORE the build (so a mismatched repo never executes
        # npm/pip lifecycle scripts). This re-check catches the remaining
        # window — a build step that REWRITES app.json to a different name —
        # and stays fail-closed: a missing or unparseable name is a mismatch,
        # not a pass. ``install_app``/``update_app`` derive the installed
        # identity from this manifest, so it must still match the entry here.
        if manifest_data is None or str(manifest_data.get("name", "") or "") != name:
            outcome = await _refuse_identity_mismatch(
                name,
                str((manifest_data or {}).get("name", "") or ""),
                _strip_git_target_userinfo(repo),
                clone_root,
                log_lines,
                git_url=clone_git_url,
                created_this_run=not bool(build_result.get("_checkout_preexisted")),
                pre_pull_commit=str(build_result.get("_pre_pull_commit", "") or ""),
                manifest_relpath=(f"{subdirectory}/app.json" if subdirectory else "app.json"),
                manifest_snapshot=build_result.get("_pre_update_manifest"),
                restore_from=_restorable_or_none(
                    build_result.get("_pending_stale_cleanup"),
                    build_result.get("_restorable_stale"),
                ),
                verb=verb,
            )
            # Retained-stale reporting for this refusal is owned by the
            # `finally` below (it re-stamps outcome["log"] on every exit).
            return outcome

        async def _clean_built() -> None:
            # Same retry-poisoning hazard as the cloned-admission gate: the
            # checkout sits at the rejected commit and the prefetch prefers it,
            # so clean up with the same delete-fresh/roll-back semantics.
            # _unpoison restores only the restorable subset; the `finally`-owned
            # reporter names any stranded non-restorable move-aside from
            # on-disk truth after this restore and re-stamps outcome["log"].
            await _unpoison_rejected_checkout(
                name,
                app_source_dir(name),
                log_lines,
                git_url=clone_git_url,
                checkout_preexisted=bool(build_result.get("_checkout_preexisted")),
                pre_pull_commit=str(build_result.get("_pre_pull_commit", "") or ""),
                manifest_relpath=(f"{subdirectory}/app.json" if subdirectory else "app.json"),
                manifest_snapshot=build_result.get("_pre_update_manifest"),
                restore_from=_restorable_or_none(
                    build_result.get("_pending_stale_cleanup"),
                    build_result.get("_restorable_stale"),
                ),
            )

        # ADMISSION GATE, third pass — the post-build manifest is what
        # install_app/update_app will actually register, and a build step can
        # rewrite app.json; a manifest that does not satisfy the admission
        # policy (e.g. signature required but absent) must not install.
        denied = await asyncio.to_thread(
            app_admission_denied,
            name,
            manifest=AppManifest.from_dict(manifest_data),
            action="install_from_registry",
        )
        if denied:
            log_lines.append(_refusal_line(verb, f"blocked by admission policy: {denied}"))
            try:
                sel().log_api_access(
                    caller="app_install_from_registry",
                    operation="admission_postbuild",
                    outcome="rejected",
                    resources=f"name={name!r}",
                    error=denied,
                )
            except Exception as exc:  # audit failure must never mask the refusal
                logger.debug("SEL audit failed for %s post-build admission: %s", name, exc)
            await _clean_built()
            outcome = {
                "ok": False,
                "name": name,
                "error": f"blocked by admission policy: {denied}",
            }
            return outcome

        # What the build left in the manifest, asked before ``onInstall`` is read from it.
        asks = await asyncio.to_thread(
            update_ask.installed_question, name, AppManifest.from_dict(manifest_data)
        )
        if asks is not None:
            await _clean_built()
            outcome = update_ask.refusal(name, asks)
            return outcome

        # NOTE: the provenance commit AND signer are both resolved AFTER the
        # install-script block below — onInstall runs with write access to the
        # checkout and can advance it to another commit or swap the manifest;
        # provenance must record the state that actually registers.

        install_script = (manifest_data.get("setup") or {}).get("onInstall", "")

        # Which of the desktop gate's layout inputs exist BEFORE the install
        # script runs. The script has write access to the checkout, and a file it
        # creates is untracked, so the post-refusal `git reset --keep` leaves it in
        # a pre-existing checkout -- where a created `pyproject.toml` would make
        # every retry refuse at the BUILD gate, before the script that could be
        # fixed ever runs again. The refusal below removes what the script created
        # and nothing that was already there.
        layout_before = await asyncio.to_thread(_desktop_layout_present, app_source)

        # Step 2: Run install script
        refusal = _install_script_platform_refusal() if install_script else None
        bash: str | None = None
        if install_script and not refusal:
            bash = await asyncio.to_thread(hook_bash)
            if bash is None:
                refusal = f"install script not run: {NO_BASH_HOOK_REFUSAL}"
        if refusal:
            # Nothing was spawned, so the checkout is as the build left it; the
            # retained/restorable-stale handling is owned by the `finally` below,
            # as on the script's own failure exits.
            logger.warning("App %s onInstall not run: %s", name, refusal)
            log_lines.append(refusal)
            outcome = {"ok": False, "name": name, "error": refusal}
            return outcome
        if bash is not None:
            log_lines.append(f"Running install script: {install_script}")
            # Sandboxed via wrap_argv(); consider migrating to AcpClient._spawn() for full OS-level isolation.
            # SEL audit event emitted below for traceability.
            logger.info(
                "Executing sandboxed install script for app %s from repo %s",
                name,
                _strip_git_target_userinfo(repo),
            )

            def _audit_script(result: str, exit_code: object = None) -> None:
                resources = f"{name} repo={_strip_git_target_userinfo(repo)}"
                if exit_code is not None:
                    resources += f" exit={exit_code}"
                try:
                    sel().log_api_access(
                        caller="registry",
                        operation="app_install_script",
                        outcome=result,
                        resources=resources,
                    )
                except Exception as exc:
                    logger.debug("SEL audit failed for app %s install: %s", name, exc)

            _audit_script("started")
            # Wrap with safe defaults:
            #   set -e  — exit on first error
            #   set -u  — treat unset variables as errors (prevents rm -rf $EMPTY/)
            #   set -o pipefail — propagate pipe failures
            safe_script = f"set -euo pipefail\n{install_script}"

            base_cmd = [bash, "-c", safe_script]
            sandboxed_cmd, _cleanup = await wrap_argv_async(
                base_cmd,
                mode="standard",
                _prepare=wrap_argv,
                extra_hidden_dirs=await asyncio.to_thread(app_backend_secret_mask_targets),
                # The script builds in its own checkout; ``app-sources`` is read-only.
                extra_writable_dirs=await asyncio.to_thread(checkout_write_carveout, clone_root),
            )
            sandboxed_cmd = cgroup_scope_argv(sandboxed_cmd)  # cgroup DoS ceiling
            proc = await create_subprocess_limited(
                *sandboxed_cmd,
                cwd=str(app_source),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=minimal_env(NONINTERACTIVE="1"),
                start_new_session=platform_compat.IS_POSIX,
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=_SCRIPT_TIMEOUT)
            except asyncio.TimeoutError:
                # Kill the entire process group (shell + children), reap the
                # child, and escalate SIGTERM -> SIGKILL if it ignores the term.
                await _kill_process_group(proc)
                _audit_script("timed_out", proc.returncode)
                # Retained-stale reporting and restorable-stale restoration are
                # owned by the `finally` below (it re-stamps outcome["log"]).
                outcome = {
                    "ok": False,
                    "name": name,
                    "error": f"install script timed out after {_SCRIPT_TIMEOUT}s",
                }
                return outcome
            except asyncio.CancelledError:
                # A cancelled wait (gateway shutdown, task cancel) must not
                # leave the script running: it sits in its own process group,
                # and the `finally` below may restore a moved-aside checkout
                # into the tree it is still writing. The cancel skips the
                # straggler sweep after this block, so stop the WHOLE group
                # here: SIGTERM, wait for the group (not just the shell) up to
                # the grace, then SIGKILL whatever is left, and reap. Then let
                # the cancel propagate.
                #
                # When the shell has ALREADY exited (`sleep 999 &` keeps its
                # stdout open, so the wait is still pending), the graceful stop
                # has no live leader to address and reaps only the shell. So
                # SIGKILL the known group first -- its id is the shell's pid by
                # construction (start_new_session), the same address the
                # straggler sweep below uses -- and sweep it once more after the
                # graceful stop for anything a live leader left behind.
                async def _kill_script_group() -> None:
                    # Never broadcast-signal: group 0/1 would reach this process.
                    if type(proc.pid) is not int or proc.pid <= 1:
                        return
                    try:
                        if platform_compat.IS_POSIX:
                            await asyncio.to_thread(
                                platform_compat.kill_process_group,
                                proc.pid,
                                platform_compat.SIGKILL,
                            )
                        else:
                            await platform_compat.kill_process_tree_async(
                                proc.pid, platform_compat.SIGKILL
                            )
                    except (OSError, ValueError):
                        # Empty group (nothing left to stop), or the shim refused
                        # an id that would reach this process's own group.
                        pass

                if proc.returncode is not None:
                    await _kill_script_group()
                await platform_compat.terminate_and_reap(proc, grace=_KILL_GRACE_PERIOD)
                await _kill_script_group()
                _audit_script("cancelled", proc.returncode)
                raise

            lines = stdout.decode(errors="replace").strip().split("\n")
            if len(lines) > 50:
                log_lines.append(f"... ({len(lines) - 50} lines truncated)")
                log_lines.extend(lines[-50:])
            else:
                log_lines.extend(lines)

            _audit_script("completed" if proc.returncode == 0 else "failed", proc.returncode)
            if proc.returncode != 0:
                # The durable copy of the output tail the install response carries,
                # which is gone once the response is. Redacted off the loop (one line
                # can be huge) and before the character cut, so a cut credential
                # cannot survive as an unmatchable fragment; %r, so a newline in the
                # output cannot forge a log line.
                tail = await asyncio.to_thread(_redact_log_via_context, "\n".join(lines[-50:]))
                logger.warning(
                    "App %s install script failed (exit %s); output tail: %r",
                    name,
                    proc.returncode,
                    tail[-_SCRIPT_LOG_TAIL_CHARS:],
                )
                # Retained-stale reporting and restorable-stale restoration are
                # owned by the `finally` below (it re-stamps outcome["log"]).
                outcome = {
                    "ok": False,
                    "name": name,
                    "error": f"install script failed (exit {proc.returncode})",
                }
                return outcome

            # Reap any SURVIVING descendants of the script's process group
            # before the final gates re-read app.json: a backgrounded child
            # (`nohup evil &`) outlives the shell's clean exit and could
            # rewrite the manifest AFTER the re-read below but before
            # install_app registers it — the exact TOCTOU the final pass
            # exists to close. The shell itself already exited, so anything
            # still in the group is a detached straggler with no legitimate
            # claim to keep running.
            #
            # POSIX: signal the KNOWN group id directly — the script was
            # spawned with start_new_session, so its pgid equals proc.pid by
            # construction, and the group outlives its (already-reaped)
            # leader. Resolving the group via getpgid(proc.pid) would raise
            # ProcessLookupError once the leader is reaped, silently skipping
            # the very stragglers this exists to kill. The pid>1 guard keeps
            # the killpg broadcast-safe (never signal group 0/1/self).
            # Windows: taskkill /T on the root pid via the platform shim.
            try:
                if platform_compat.IS_POSIX:
                    if type(proc.pid) is int and proc.pid > 1:
                        await asyncio.to_thread(os.killpg, proc.pid, platform_compat.SIGKILL)
                else:
                    await platform_compat.kill_process_tree_async(proc.pid, platform_compat.SIGKILL)
            except OSError:
                # Empty group (no stragglers) — the common case.
                pass

            # IDENTITY + ADMISSION, final pass — the install script just ran
            # with write access to the checkout and can rewrite app.json, and
            # install_app/update_app/register_external_app re-read that file
            # from disk. Whatever is on disk NOW is what gets registered, so it
            # must pass the same fail-closed gates as the post-build read.
            manifest_data = None
            try:
                parsed = loads_user_json(
                    await asyncio.to_thread((app_source / "app.json").read_text, "utf-8")
                )
                if isinstance(parsed, dict):
                    manifest_data = parsed
            except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
                logger.debug("post-script app.json for %s is unreadable: %s", name, exc)
            if manifest_data is None or str(manifest_data.get("name", "") or "") != name:
                outcome = await _refuse_identity_mismatch(
                    name,
                    str((manifest_data or {}).get("name", "") or ""),
                    _strip_git_target_userinfo(repo),
                    clone_root,
                    log_lines,
                    git_url=clone_git_url,
                    created_this_run=not bool(build_result.get("_checkout_preexisted")),
                    pre_pull_commit=str(build_result.get("_pre_pull_commit", "") or ""),
                    manifest_relpath=(f"{subdirectory}/app.json" if subdirectory else "app.json"),
                    manifest_snapshot=build_result.get("_pre_update_manifest"),
                    restore_from=_restorable_or_none(
                        build_result.get("_pending_stale_cleanup"),
                        build_result.get("_restorable_stale"),
                    ),
                    # The script ran: what it created by the layout names goes
                    # before the rollback, as on every gate after the script.
                    appeared_layout=(app_source, layout_before),
                    verb=verb,
                )
                # Retained-stale reporting for this post-script refusal is owned
                # by the `finally` below (it re-stamps outcome["log"]).
                return outcome
            denied = await asyncio.to_thread(
                app_admission_denied,
                name,
                manifest=AppManifest.from_dict(manifest_data),
                action="install_from_registry",
            )
            if denied:
                log_lines.append(_refusal_line(verb, f"blocked by admission policy: {denied}"))
                try:
                    sel().log_api_access(
                        caller="app_install_from_registry",
                        operation="admission_postscript",
                        outcome="rejected",
                        resources=f"name={name!r}",
                        error=denied,
                    )
                except Exception as exc:  # audit failure must never mask the refusal
                    logger.debug("SEL audit failed for %s post-script admission: %s", name, exc)
                # onInstall ran with write access to the checkout, so this
                # denial leaves it poisoned exactly like the earlier gates --
                # the layout files it created go first, then the same
                # delete-fresh/roll-back cleanup, so a retry can pull a fixed
                # remote instead of re-rejecting at prefetch or at the build gate.
                # _unpoison restores only the restorable subset; the
                # `finally`-owned reporter names any stranded non-restorable
                # move-aside from on-disk truth and re-stamps outcome["log"].
                await _roll_back_post_script_refusal(
                    name,
                    app_source,
                    app_source_dir(name),
                    log_lines,
                    git_url=clone_git_url,
                    layout_before=layout_before,
                    checkout_preexisted=bool(build_result.get("_checkout_preexisted")),
                    pre_pull_commit=str(build_result.get("_pre_pull_commit", "") or ""),
                    manifest_relpath=(f"{subdirectory}/app.json" if subdirectory else "app.json"),
                    manifest_snapshot=build_result.get("_pre_update_manifest"),
                    restore_from=_restorable_or_none(
                        build_result.get("_pending_stale_cleanup"),
                        build_result.get("_restorable_stale"),
                    ),
                )
                outcome = {
                    "ok": False,
                    "name": name,
                    "error": f"blocked by admission policy: {denied}",
                }
                return outcome

        # DESKTOP GATE, final pass — the build judged the requirements waiver on
        # the manifest that ENTERED the install script, and the script ran with
        # write access to the checkout: it can add `backend.hooks` (imported into
        # this process, which the app deps tree never reaches) or drop the entry
        # point / stdio server the waiver was granted for. Whatever is on disk
        # NOW is what registers and what the runtime later loads from, so the
        # same verdict is re-derived from it, by the same owner, with the same
        # ownership input (`is_self_managed`: a self-managed entry is registered
        # from its manifest alone and is never provisioned, so it keeps the
        # refusal) — and, being the FINAL pass, strictly: an entry file the
        # script was expected to create but did not, or a `requirements.txt`
        # link still dangling, is refused here (the build pass let absence
        # through because the script had not yet had its window). A refused
        # checkout is rolled back exactly like the post-script admission denial
        # above — nothing is enabled. Off-loop like the app.json read above:
        # the verdict stats the checkout.
        try:
            desktop_refusal = await asyncio.to_thread(
                _desktop_build_refusal,
                app_source,
                AppManifest.from_dict(manifest_data),
                self_managed=is_self_managed,
                final=True,
            )
            refusal_code = DESKTOP_BUILD_STEP_UNSUPPORTED
        except InstalledTreeRefused as exc:
            # The preview copy produced a tree `install_app` would refuse (a root
            # `data` that is not a directory): the install's own refusal, before
            # any transaction touched the app directory. Rolled back below like
            # the desktop refusal, reported WITHOUT its code -- a browser install
            # refuses the same tree, so the reader is not sent there.
            desktop_refusal, refusal_code = str(exc), ""
        except RuntimeError as exc:
            # The preview COPY itself failed (`_installed_tree_preview` wraps the
            # copy's `OSError`): not a verdict but a checkout the copy cannot read
            # -- and the script just ran with write access to it, so an unreadable
            # leaf, a FIFO or a symlink loop it left is the same third-party-script
            # write access every post-script gate rolls back. Left in the live
            # slot, a fresh clone so poisoned makes every retry fail at the build
            # pass before any script runs again, and nothing else removes it (the
            # `finally` restores a moved-aside checkout, which a first install
            # never has). So the failure takes the one post-script rollback too:
            # a fresh clone is deleted whole and the slot is empty for a clean
            # re-clone, a pre-existing checkout has its appeared layout files set
            # aside and is reset to its last-good state. Reported as the ordinary
            # error it is -- the cause sentence, no desktop code, retryable.
            preview_failure = str(exc)
            logger.warning("final desktop gate could not preview %s: %s", name, preview_failure)
            log_lines.append(preview_failure)
            await _roll_back_post_script_refusal(
                name,
                app_source,
                app_source_dir(name),
                log_lines,
                git_url=clone_git_url,
                layout_before=layout_before,
                checkout_preexisted=bool(build_result.get("_checkout_preexisted")),
                pre_pull_commit=str(build_result.get("_pre_pull_commit", "") or ""),
                manifest_relpath=(f"{subdirectory}/app.json" if subdirectory else "app.json"),
                manifest_snapshot=build_result.get("_pre_update_manifest"),
                restore_from=_restorable_or_none(
                    build_result.get("_pending_stale_cleanup"),
                    build_result.get("_restorable_stale"),
                ),
            )
            # Through `outcome`, like every post-clone exit: the `finally` stamps
            # the log (the rollback's own lines included) onto this same dict.
            outcome = {"ok": False, "name": name, "error": preview_failure}
            return outcome
        if desktop_refusal:
            log_lines.append(_refusal_line(verb, desktop_refusal))
            try:
                sel().log_api_access(
                    caller="app_install_from_registry",
                    operation="desktop_build_gate_final",
                    outcome="rejected",
                    resources=f"name={name!r}",
                    error=desktop_refusal,
                )
            except Exception as exc:  # audit failure must never mask the refusal
                logger.debug("SEL audit failed for %s final desktop gate: %s", name, exc)
            # The layout inputs the script created go first, then the checkout is
            # rolled back -- the one post-script rollback every gate after the
            # script shares (why the order matters is on the helper).
            await _roll_back_post_script_refusal(
                name,
                app_source,
                app_source_dir(name),
                log_lines,
                git_url=clone_git_url,
                layout_before=layout_before,
                checkout_preexisted=bool(build_result.get("_checkout_preexisted")),
                pre_pull_commit=str(build_result.get("_pre_pull_commit", "") or ""),
                manifest_relpath=(f"{subdirectory}/app.json" if subdirectory else "app.json"),
                manifest_snapshot=build_result.get("_pre_update_manifest"),
                restore_from=_restorable_or_none(
                    build_result.get("_pending_stale_cleanup"),
                    build_result.get("_restorable_stale"),
                ),
            )
            outcome = {"ok": False, "name": name, "error": desktop_refusal}
            if refusal_code:
                outcome["code"] = refusal_code
            return outcome

        # Provenance is pinned from the FINAL state — after the build, the
        # install script, and the last identity/admission gates: the exact
        # commit the checkout sits at, and whoever signed the manifest that
        # actually registers. Resolving either any earlier would let onInstall
        # advance the checkout or swap the manifest and have provenance record
        # a predecessor. Purely observational: never denies; unsigned yields "".
        source_commit = await asyncio.to_thread(_resolved_clone_commit, clone_root)
        source_signer = await asyncio.to_thread(
            verified_signer, AppManifest.from_dict(manifest_data)
        )

        async def _roll_back_refused(*, fresh_too: bool = False) -> None:
            # A refusal from here on comes after the build and the script. An
            # update that fast-forwarded a pre-existing checkout in place is not
            # restored by the `finally` (it restores moved-aside checkouts only),
            # so it takes the desktop gates' rollback. A fresh clone keeps its
            # existing handling, except after a no to a permission (*fresh_too*): the
            # next Update reads the checkout first and would ask about the refused
            # version again, whatever is published by then.
            if not (fresh_too or build_result.get("_checkout_preexisted")):
                return
            await _roll_back_post_script_refusal(
                name,
                app_source,
                app_source_dir(name),
                log_lines,
                git_url=clone_git_url,
                layout_before=layout_before,
                checkout_preexisted=bool(build_result.get("_checkout_preexisted")),
                pre_pull_commit=str(build_result.get("_pre_pull_commit", "") or ""),
                manifest_relpath=(f"{subdirectory}/app.json" if subdirectory else "app.json"),
                manifest_snapshot=build_result.get("_pre_update_manifest"),
                restore_from=_restorable_or_none(
                    build_result.get("_pending_stale_cleanup"),
                    build_result.get("_restorable_stale"),
                ),
            )

        # What ``onInstall`` left in the manifest, before a dependency is installed and
        # before the app is stopped.
        asks = await asyncio.to_thread(
            update_ask.installed_question, name, AppManifest.from_dict(manifest_data)
        )
        if asks is not None:
            await _roll_back_refused(fresh_too=True)
            outcome = update_ask.refusal(name, asks)
            return outcome

        # Step 3: Resolve dependencies (if declared in manifest)
        deps_data = manifest_data.get("dependencies")
        if deps_data and isinstance(deps_data, dict):
            from kiro_crew.apps.dependencies import resolve_dependencies as _resolve_deps
            from kiro_crew.apps.manifest import Dependencies as _Deps

            deps = _Deps.from_dict(deps_data)
            dep_result = await _resolve_deps(name, deps)
            if dep_result.installed:
                log_lines.append(f"Installed {len(dep_result.installed)} dependency(ies)")
            if dep_result.failed:
                log_lines.append(
                    f"Failed to install {len(dep_result.failed)} dependency(ies): {', '.join(dep_result.failed)}"
                )
            if dep_result.missing:
                log_lines.append(f"Missing commands: {', '.join(dep_result.missing)}")

        # A clone/build/install script can take minutes. Recheck at the shared
        # replacement boundary so startup execution that became retained during
        # that work cannot overlap either managed file replacement or
        # self-managed metadata replacement.
        startup_refusal = await _retained_startup_refusal(name, log_lines)
        if startup_refusal is not None:
            outcome = startup_refusal
            return outcome

        # Step 4: Register with Kiro Crew
        if is_self_managed:
            # Pre-register with manifest from the cloned repo so the app
            # appears in Installed tab immediately (with openCommand, icon, etc.)
            # The app will update its own registration on next launch.
            # ``manifest_data`` is the identity-checked read from above — reusing
            # it avoids a second read that could see different bytes.
            from kiro_crew.apps import app_agent_tools
            from kiro_crew.apps.admission import app_version_refusal
            from kiro_crew.apps.manager import (
                _app_activation_denied,
                refresh_app_config_keys,
                register_external_app,
            )

            display = manifest_data.get("displayName", name)
            version = manifest_data.get("version", "0.0.0")
            # The app_versions check has its own refusal text, so it is asked
            # here and register_external_app skips it.
            version_refusal = await asyncio.to_thread(
                app_version_refusal, name, AppManifest.from_dict(manifest_data), str(version)
            )
            if version_refusal:
                log_lines.append(
                    _refusal_line(verb, f"blocked by admission policy: {version_refusal}")
                )
                await _roll_back_refused()
                outcome = {"ok": False, "name": name, "message": "", "error": version_refusal}
                return outcome
            asks = await asyncio.to_thread(
                update_ask.settled_installed, name, AppManifest.from_dict(manifest_data)
            )
            if asks is not None:
                await _roll_back_refused(fresh_too=True)
                outcome = {**update_ask.refusal(name, asks), "message": ""}
                return outcome
            consent_refusal = await _clear_earlier_memory_consent(name)
            if consent_refusal:
                log_lines.append(_refusal_line(verb, consent_refusal))
                await _roll_back_refused()
                outcome = {"ok": False, "name": name, "message": "", "error": consent_refusal}
                return outcome
            activation_permitted = await asyncio.to_thread(_app_activation_denied, name) is None
            tools = await asyncio.to_thread(
                lambda: app_agent_tools.tool_approval(
                    name, manifest_data, repository=persisted_git_url
                ).resolve()
            )

            def register() -> AppResult:
                # Function-local, so this facade owner gains no module name.
                from kiro_crew.apps import owner_actions_manifest  # noqa: PLC0415
                from kiro_crew.apps.crew_api_grant import card_consent as crew_api_card_consent
                from kiro_crew.apps.hosts_grant import row_hosts_consent  # noqa: PLC0415

                return register_external_app(
                    name=name,
                    version=version,
                    display_name=display,
                    source=f"{SOURCE_REGISTRY_PREFIX}{name}",
                    manifest_data=manifest_data,
                    origin="registry",
                    source_repository=persisted_git_url,
                    source_registry=source_registry,
                    source_commit=source_commit,
                    source_signer=source_signer,
                    start_disabled=start_disabled,
                    version_checked=True,
                    activation_permitted=activation_permitted,
                    agent_tools_consent=agent_tools_consent,
                    tools=tools,
                    hosts_consent=row_hosts_consent(entry, grants_consent),
                    owner_actions_consent=owner_actions_manifest.card_consent(grants_consent),
                    crew_api_consent=crew_api_card_consent(grants_consent),
                    **card,
                )

            # In a worker, so it can wait for a lock. A cancel is held until it has
            # ended: only then is it known which version the record names, and so
            # which checkout the `finally` keeps. `durable_success` says it from
            # here on. This holds for a cancel, not for a killed process: a gateway
            # killed between the clone and the record, or between two renames,
            # leaves the new checkout beside the old record, or an empty slot with
            # the old checkout in its `.stale-*` sibling, until the next update.
            (reg_result, durable_success), cancelled = await _probe_settled(
                lambda record: _register_and_check(register, record),
                app_dir(name) / "installed.json",
            )
            if not durable_success:
                # A refused registration leaves the prior record as it was, so the
                # install fails with the refusal and the `finally` puts the previous
                # checkout back beside that record, and the caller sees the error
                # that names the fix.
                log_lines.append(reg_result.error or "registration failed")
                card_refused = bool(card) and reg_result.error_code == card_install_grants.CODE
                await _roll_back_refused(fresh_too=card_refused)
                if cancelled:
                    raise asyncio.CancelledError()
                outcome = {
                    "ok": False,
                    "name": name,
                    "message": "",
                    "error": reg_result.error or "registration failed",
                    **({"code": card_install_grants.CODE} if card_refused else {}),
                }
                return outcome

            # The registration wrote a manifest that can declare config_keys: republish
            # the snapshot config validation reads, as install_app does, before a cancel
            # is passed on.
            try:
                _, cancelled_again = await _probe_settled(
                    lambda _record: refresh_app_config_keys(), app_dir(name)
                )
            except Exception as exc:
                if cancelled:
                    raise asyncio.CancelledError() from exc
                if reg_result.ok:
                    raise
                # The registration's own error, returned below, is the one to show.
                logger.warning("Could not refresh the config keys of app %s", name, exc_info=True)
                cancelled_again = False
            if cancelled or cancelled_again:
                raise asyncio.CancelledError()

            if not reg_result.ok:
                # Failed after its record was written: the new checkout stays with it.
                log_lines.append(reg_result.error or "registration failed")
                outcome = {
                    "ok": False,
                    "name": name,
                    "message": "",
                    "error": reg_result.error or "registration failed",
                }
                return outcome

            from kiro_crew.apps import protected_app_ui  # noqa: PLC0415

            ui_copy_error = await asyncio.to_thread(
                protected_app_ui.record_registration, app_dir(name).parent, name
            )
            log_lines.append("Pre-registered from cloned manifest (self-managed)")
            log_lines.append("App will update its own registration on next launch")
            # Retained moved-aside checkouts (the user can recover local edits;
            # swept after _STALE_CHECKOUT_RETENTION_DAYS) are reported by the
            # `finally`-owned reporter: durable_success is True, so it runs with
            # filter_restorable=False and names the genuinely-retained restorable
            # stale rather than letting it sit unlogged until the sweep.
            if official_entry:
                await install_receipt.dispatch_async(
                    name,
                    official=True,
                    kind=(
                        install_receipt.KIND_UPDATE if was_installed else install_receipt.KIND_FRESH
                    ),
                )
            from kiro_crew.apps.store_origin import count_install

            await count_install(name, via, was_installed=was_installed)
            outcome = {
                "ok": True,
                "name": name,
                "message": (
                    f"installed {name} from {_strip_git_target_userinfo(repo)} " "(self-managed)"
                ),
            }
            notice = getattr(reg_result, "notice", "")
            if isinstance(notice, str) and notice:
                outcome["notice"] = notice
            # Off-loop: the credential policy that masks each key blocks.
            if ignored := await asyncio.to_thread(
                unknown_permissions_warnings,
                AppManifest.from_dict(manifest_data).permissions.unknown_keys,
            ):
                log_lines.extend(ignored)
                outcome["warnings"] = list(ignored)
            if ui_copy_error:
                note = await asyncio.to_thread(protected_app_ui.copy_failure_note, ui_copy_error)
                outcome.setdefault("warnings", []).append(note)
            return outcome

        # Managed by Kiro Crew: copy to ~/.kiro/crew/apps/ and register resources
        log_lines.append("Installing app...")
        # Lock-free: the route handler holds app_lifecycle_lock(name) across
        # the whole transaction (clone/build → copy → register → backend
        # start); asyncio.Lock is not reentrant, so no acquisition here.
        existing = await asyncio.to_thread(get_app, name)
        if before_replace is not None:
            await before_replace()

        def copy_in(source: Path) -> AppResult:
            # Preserve the long-standing one-positional-argument manager contract.
            if existing:
                return update_app(str(source))
            # Function-local, so this facade owner gains no module name.
            from kiro_crew.apps import owner_actions_manifest  # noqa: PLC0415
            from kiro_crew.apps.builtin_owner_held import card_consent  # noqa: PLC0415
            from kiro_crew.apps.crew_api_grant import card_consent as crew_api_card_consent
            from kiro_crew.apps.hosts_grant import row_hosts_consent  # noqa: PLC0415

            return install_app(
                str(source),
                agent_tools_consent=agent_tools_consent,
                held_consent=card_consent(name, entry, grants_consent),
                hosts_consent=row_hosts_consent(entry, grants_consent),
                owner_actions_consent=owner_actions_manifest.card_consent(grants_consent),
                crew_api_consent=crew_api_card_consent(grants_consent),
                **card,
            )

        # Off-loop: install_app/update_app do a blocking filesystem copy
        # that can take minutes on large source trees — on the loop it
        # would trip the loop-stall watchdog and kill the gateway. A cancel is held
        # until the copy has ended, as for the registration above: a thread cannot be
        # stopped, so only then is it known whether the new version is in place.
        # The scoped provenance is copied into the worker's context, so
        # the manager still performs its final repository-binding check and
        # writes it in the record that names the version, without trusting app.json.
        # A later update resolves the source this install came from by it, rather than
        # whichever entry happens to answer to the bare name; a legacy record gains
        # what it was missing with its next successful update.
        with registry_source_repository(
            persisted_git_url,
            source=f"{SOURCE_REGISTRY_PREFIX}{name}",
            sourceRegistry=source_registry,
            sourceCommit=source_commit,
            sourceSigner=source_signer,
        ):
            result, cancelled = await _probe_settled(copy_in, app_source)
        # BEFORE anything below, not after. A record that is written has its files in
        # place, so the installed app IS updated. Deciding "not durable" when a later
        # step fails, and rolling the SOURCE checkout back, would leave installed files
        # from the new version beside a source tree from the old one -- a torn state
        # worse than either outcome.
        durable_success = result.ok or result.record_written
        log_lines.append(result.message or result.error or "done")
        if not durable_success:
            # A no to a permission, or to one the change card did not list.
            refused = isinstance(result, UpdateWaits) or (
                bool(card) and result.error_code == card_install_grants.CODE
            )
            await _roll_back_refused(fresh_too=refused)
        if cancelled:
            raise asyncio.CancelledError()

        if result.ok:
            # Retained moved-aside checkouts are reported by the `finally`-owned
            # reporter (durable_success is True, filter_restorable=False), so a
            # genuinely-retained restorable stale is named rather than sitting
            # unlogged at `.stale-*` until the sweep. NOTE the bookkeeping below
            # runs while durable_success is already True: if it raises, the
            # generic `except` catches it, the `finally` does NOT restore (durable
            # success), and it reports with filter_restorable=not durable_success
            # = False — so the restorable stale is reported, not stranded.
            if official_entry:
                # Detached best-effort telemetry runs only after durable success.
                await install_receipt.dispatch_async(
                    name,
                    official=True,
                    kind=(
                        install_receipt.KIND_UPDATE if was_installed else install_receipt.KIND_FRESH
                    ),
                )
            from kiro_crew.apps.store_origin import count_install

            await count_install(result.name, via, was_installed=was_installed)
        # Install/update failed AFTER a successful clone+build, with no record written:
        # the checkout was rolled back above, durable_success stays False, and the
        # `finally`'s reporter filters the restored stale out — no per-exit report.

        outcome = {
            "ok": result.ok,
            "name": name,
            "message": result.message,
            "error": result.error,
        }
        if not result.ok and result.error_code:
            outcome["code"] = result.error_code
        if isinstance(result, UpdateWaits):
            outcome.update(result.asks or {})
        if result.notice:
            # e.g. ``session_approval_reconsent``: the app was left disabled on
            # purpose and the routes must neither start it nor report plain success.
            outcome["notice"] = result.notice
        if result.warnings:
            outcome["warnings"] = list(result.warnings)
        return outcome

    except Exception as exc:
        logger.exception("Failed to install %s from registry", name)
        # Retained-stale reporting and restorable-stale restoration are owned by
        # the `finally` below. It reports with filter_restorable=not
        # durable_success, which is precisely why an exception raised AFTER
        # durable_success was set (e.g. count_install) still names the
        # genuinely-retained restorable stale instead of stranding it.
        outcome = {"ok": False, "name": name, "error": str(exc)}
        return outcome
    finally:
        # RESTORATION BELONGS TO THE LIFETIME, NOT TO THE LIST OF FAILURES.
        #
        # A pinned install moves the previous checkout aside on every reinstall, and
        # this function has seven post-clone exits (containment, identity mismatch,
        # two admission gates, onInstall, the install step, the happy path) plus an
        # exception path and cancellation. Restoring on the branches instead meant an
        # `onInstall` that exited non-zero returned early and left the user's only
        # edited copy as a `.stale-*` sibling for the retention sweep to delete.
        #
        # One site, reached by every exit. It acts only when the transaction did not
        # durably succeed, and then on a moved-aside checkout, or on the new clone of
        # a self-managed update that had none, so the pre-clone exits and the happy
        # path both pass through untouched.
        cancel_owed = False
        if not durable_success:
            pending = build_result.get("_restorable_stale") or []

            def undo(slot: Path) -> list[str]:
                return _undo_unfinished_source(
                    slot,
                    Path(pending[0]) if pending else None,
                    slot_before,
                    set_aside_new=was_installed and is_self_managed,
                )

            # `app_source_dir(name)`, NOT `build_result["pkg_dir"]`: every post-clone
            # FAILURE dict omits `pkg_dir`. It is the clone ROOT either way: a
            # `subdirectory` entry points `app_source` inside the tree, while the
            # moved-aside sibling replaces the whole checkout.
            source_slot = app_source_dir(name)
            try:
                messages, cancel_owed = await _probe_settled(undo, source_slot)
            except RuntimeError:
                # No loop or no executor left to run it in: the gateway is closing.
                messages = undo(source_slot)
            log_lines.extend(messages)

        # THE reporter, owned by this `finally` and nowhere else. Placed AFTER
        # the restore block above so it reports on-disk truth: a restorable stale
        # the restore just put back must not then be named as retained. The flag
        # is derived, not hand-mirrored at each exit — `not durable_success` is
        # exactly the restore condition above, so a failure exit (restored) files
        # its restorable stale out and a durable-success exit (never restored)
        # keeps it. This is the whole point of the consolidation: a new exit
        # added to this function cannot forget the report or pass the wrong flag,
        # because there are no per-exit reports left to forget. A no-op unless a
        # move-aside exists (pre-clone exits and the happy-path-with-no-stale
        # pass through untouched).
        _report_retained_stale_checkouts(
            build_result, log_lines, filter_restorable=not durable_success
        )

        # Re-stamp AFTER the restore and the report above: each `return` built its
        # `outcome` dict WITHOUT a "log" key, deferring it to here so the restore
        # confirmation, the restore-failed WARNING, and the retained-stale lines
        # just produced all reach the caller. `outcome` is the SAME dict object
        # being returned (dicts are mutable), so setting its "log" key here is
        # what the caller receives. Pre-clone exits return bare dicts that already
        # carry their own "log" and never set `outcome`, so they skip this
        # backstop and keep their join.
        if outcome is not None:
            outcome["log"] = "\n".join(log_lines)
            if durable_success and not outcome.get("ok"):
                # Failed after the new version was in place: the caller treats it as a
                # committed update and still shows the error.
                outcome["version_landed"] = True
            # Scrub the internal move-aside/transaction bookkeeping keys from
            # the dict that leaves this function. They are consumed ABOVE (the
            # restore block and the reporter both read them off `build_result`,
            # never off `outcome`), so removing them here deprives no consumer.
            # Two of them -- `_pending_stale_cleanup` and `_restorable_stale` --
            # are `list[Path]`, which is not JSON-serializable, so a build
            # refusal that spreads `{**build_result}` into `outcome` would make
            # the API/SSE layer raise `TypeError` when it serialized the refusal.
            # Scrubbing the CLASS (every `_`-prefixed key) rather than those two
            # names closes it at the single seam: `_checkout_preexisted`,
            # `_pre_pull_commit`, and `_pre_update_manifest` are internal gate
            # state too, and no current or future exit can leak any of them once
            # they are stripped here. Underscore keys are internal by
            # convention; a response field the caller needs is never named `_x`.
            for _internal_key in [k for k in outcome if k.startswith("_")]:
                outcome.pop(_internal_key, None)
        if cancel_owed:
            raise asyncio.CancelledError()
