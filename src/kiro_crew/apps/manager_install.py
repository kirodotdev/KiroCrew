"""Installing an app from a local directory, and updating it in place.

``install_app`` and ``update_app``, the per-app lifecycle lock they share
(``app_lifecycle_lock``) and the registry coordinate one operation is scoped to
(``registry_source_repository``).

Part of the ``kiro_crew.apps.manager`` family: callers and tests reach every name here
as ``kiro_crew.apps.manager.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import shutil
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from kiro_crew.apps import (
    agent_readonly_dirs,
    credential_masks,
    protected_app_state,
)
from kiro_crew.apps.admission import app_admission_denied
from kiro_crew.apps.execution import repository_bound_grant_denied
from kiro_crew.apps.manager_records import (
    APP_MANIFEST_FILENAME,
    INSTALLED_META_FILENAME,
    AppResult,
    InstalledApp,
    InstalledRecordShapeError,
    _approved_grants_after_manifest_change,
    _approved_grants_snapshot,
    _card_approved_agent_tools,
    _consented_grant_entries,
    _effective_approved_grants,
    _held_back_entries,
    _now_iso,
    _pending_session_approval_after_manifest_change,
    _read_installed,
    _restore_approved_grants,
    _session_control_widening,
    _tree_swap,
    _UpdateMarker,
    _widening_entries,
    _write_approved_grants,
    _write_installed,
    app_data_dir,
    app_dir,
    get_app_manifest,
    hold_app_record_lock,
    holds_app_record_locks,
    refresh_app_config_keys,
)
from kiro_crew.apps.manager_tree import (
    InstalledTreeRefused,
    _check_path_safety,
    _copy_app_tree,
    _keep_mark,
    _lstat_pinned,
    _min_version_refusal_code,
    _move_in_new_entries,
    _move_into,
    _move_out_old_entries,
    _new_pinned_dir,
    _owned_data_dir,
    _pin,
    _pinned_app_dir,
    _put_back_data,
    _remove_any_shape,
    _remove_in,
    _remove_tree,
    _rename_pinned,
    _reserved_name_code,
    _restore_old_entries,
    _temp_data_name_obstruction,
    _update_trees,
    _validate_manifest,
    copy_app_tree_as_installed,
    ensure_update_staging_dir,
    gateway_data_dir_obstruction,
    git_checkout_obstruction,
    preserved_data_awaits,
)
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE, mkdirs_owner_only
from kiro_crew.platform_compat import is_link_or_junction, rmtree_force
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kiro_crew.apps.backend_runtime.provisioning import _PinnedDir
    from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline

logger = logging.getLogger("kiro_crew.apps.manager")


# Per-app lifecycle locks, shared by every async entry point (registry
# install, dashboard install/update/uninstall routes).  Once the blocking
# copy runs off-loop, two concurrent operations on the same app could
# otherwise race the installed-check against the copy — and install/uninstall
# work in the same app directory beside the kept ``data/``, so an interleaving can
# destroy preserved user data.  Different apps proceed in parallel.
_LIFECYCLE_LOCKS: dict[str, LoopBoundLock] = {}


# Registry installs call ``install_app(source)`` / ``update_app(source)`` with one
# positional argument. Keep that internal callable contract (tests and
# downstream integrations replace these functions), while carrying the server-
# resolved provenance (record fields by name) through ``asyncio.to_thread`` without
# putting it in the app-controlled manifest. Context variables are copied into to_thread workers
# and remain task-local when two registry installs run concurrently.
_REGISTRY_SOURCE_REPOSITORY: ContextVar[dict[str, Any] | None] = ContextVar(
    "kirocrew_registry_source_repository", default=None
)


@contextmanager
def registry_source_repository(repository: str, **provenance: str) -> Iterator[None]:
    """Scope a sanitized registry coordinate to one manager operation.

    *provenance* is the rest of where the app came from, as ``InstalledApp`` fields
    (``source``, ``sourceRegistry``, ``sourceCommit``, ``sourceSigner``), so the record
    write that names the version names them too.
    """
    coordinate = repository.strip()
    if not coordinate:
        raise ValueError("registry source repository is required")
    token = _REGISTRY_SOURCE_REPOSITORY.set({**provenance, "sourceUrl": coordinate})
    try:
        yield
    finally:
        _REGISTRY_SOURCE_REPOSITORY.reset(token)


def _effective_source_repository(explicit: str) -> str:
    """Resolve an explicit/local source against the scoped registry source."""
    contextual = _REGISTRY_SOURCE_REPOSITORY.get()
    return str(contextual["sourceUrl"]) if contextual is not None else explicit.strip()


def app_lifecycle_lock(name: str) -> LoopBoundLock:
    """Return the per-app lock guarding install/update/uninstall (loop-bound).

    Must be called from (and the lock used on) the event loop thread; the
    guarded blocking work itself runs off-loop via executor/``to_thread``.
    This async lock serializes route handlers only and does not imply exclusive
    backend-lifecycle ownership. New lifecycle paths must go through the public
    ``start_app_backend`` or ``stop_app_backend`` entry points, which take
    ``_health_reconcile_lock`` and ``_lock`` and call
    ``_advance_lifecycle_locked``; they never mutate ``_processes`` directly.
    """
    if name not in _LIFECYCLE_LOCKS:
        _LIFECYCLE_LOCKS[name] = LoopBoundLock()
    return _LIFECYCLE_LOCKS[name]


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------


@holds_app_record_locks
def install_app(
    source: str | Path,
    *,
    expected_name: str | None = None,
    source_repository: str = "",
    market_source: str = "",
    source_commit: str = "",
    agent_tools_consent: list[str] | tuple[str, ...] = (),
    held_consent: Mapping[str, list[str]] | None = None,
    hosts_consent: Sequence[str] = (),
    owner_actions_consent: Sequence[str] = (),
    crew_api_consent: Sequence[str] = (),
    crew_api_declined: Sequence[str] = (),
    shown_grants: dict[str, Any] | None = None,
    expected_tree: str | None = None,
) -> AppResult:
    """Install an app from a local directory path.

    1. Validate manifest and any caller-pinned app identity
    2. Copy to ``~/.kiro/crew/apps/{name}/``
    3. Write ``installed.json``

    Resource registration (agents, skills, crons) is handled separately
    by the bridge module — this function only manages files.

    ``market_source`` (``market:<ref>@<n>``) marks a marketplace install. It is
    written by the FIRST durable record write, with ``origin = "local"`` and
    ``sourceCommit = source_commit``, so no record ever names the staging folder
    as the source of marketplace code; a local-folder grant would admit that.
    The install-time trust check then compares against the listing coordinate.

    ``agent_tools_consent`` is the ``agentTools`` entries the owner's trust card
    listed. Only those the manifest declares are approved; every other declared
    tool waits for the owner on the app's page, so an install no card preceded
    approves none.

    ``held_consent`` is the ``pods`` and ``api`` entries that card listed and the
    owner's click sent back (``builtin_owner_held.card_consent``). A built-in's held
    entries among them count as the owner's approval; with none, its held entries wait
    for the owner on the app's page (``builtin_owner_held.record_consent``).

    ``hosts_consent`` is the ``hosts`` entries that card listed and the owner's click sent
    back (``hosts_grant.card_hosts_consent``). ``permissions.hosts`` is approved only when
    it is exactly what the installed manifest declares; otherwise it waits for the owner.

    ``owner_actions_consent`` is the ``ownerActions`` entries that card listed and the
    owner's click sent back (``owner_actions_manifest.card_consent``). Only those the
    manifest declares are approved; every other declared kind waits for the owner.
    ``crew_api_consent``/``crew_api_declined``: its Crew API boxes ticked and left unticked.
    ``shown_grants`` is what a change card listed (``card_install_grants``): a manifest
    whose permissions ask for more is refused before any write, and only what the card
    showed is approved. ``None`` compares nothing.
    ``expected_tree`` is the ``plugin_import_checks.install_digest`` of the tree the
    caller checked: when the copy's is another, the copy is removed and nothing is
    installed (``changed_since_preview``), and after the check nothing more is read
    from *source*, so its protected UI copy holds no script. ``None`` compares nothing.
    """
    # Imported here, not at module level: the MCP listing imports this module and
    # its import budget has no room (test_mcp_listing_import_budget).
    from kiro_crew.apps import protected_app_ui

    market_coordinate = ""
    if market_source:
        # Imported here so the manager facade's star import gains no new names.
        from kiro_crew.apps.market_source import market_trust_coordinate

        market_coordinate = market_trust_coordinate(market_source)
        if not market_coordinate or source_repository:
            return AppResult(
                ok=False,
                error="invalid marketplace source",
                error_code="market_source_invalid",
            )
    source = Path(source).expanduser().resolve()
    if not source.is_dir():
        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="failed",
            resources=f"source={source!s}",
            error="source is not a directory",
        )
        return AppResult(ok=False, error=f"source is not a directory: {source}")

    # Function-local, so this facade owner gains no module name (``_facade_mirror``).
    from kiro_crew.apps import checked_manifest  # noqa: PLC0415

    # One read: the validation, every check below and the copy compare use these bytes.
    manifest_bytes = checked_manifest.read_bytes(source / APP_MANIFEST_FILENAME)
    errors = _validate_manifest(source, manifest_bytes)
    if errors:
        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="failed",
            resources=f"source={source!s}",
            error="; ".join(errors),
        )
        return AppResult(
            ok=False,
            error="; ".join(errors),
            error_code=_reserved_name_code(source),
        )

    assert manifest_bytes is not None  # _validate_manifest refuses a missing one
    manifest = AppManifest.from_json_bytes(manifest_bytes)
    name = manifest.name
    if expected_name is not None and name != expected_name:
        detail = (
            f"app identity changed during install: expected {expected_name!r}, " f"found {name!r}"
        )
        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="failed",
            resources=f"source={source!s}",
            error=detail,
        )
        return AppResult(
            ok=False,
            name=name,
            error=detail,
            error_code="app_identity_changed",
        )
    # Function-local, so this facade owner gains no module name (``_facade_mirror``).
    from kiro_crew.apps import card_install_grants

    if refused := card_install_grants.refusal(name, shown_grants, manifest.permissions):
        return AppResult(ok=False, name=name, error=refused, error_code=card_install_grants.CODE)
    dest = app_dir(name)

    # Guard against path traversal in manifest name
    if not _check_path_safety(name):
        sel().log_api_access(
            caller="app_install",
            operation="path_safety_check",
            outcome="rejected",
            resources=f"name={name!r}",
            error="unsafe app name (path traversal attempt)",
        )
        return AppResult(ok=False, name=name, error=f"unsafe app name: {name!r}")

    # Admission: the app allowlist/ban/signature gate INSTALL, not just
    # activation, so a banned / non-allowlisted app never lands on disk.
    denied = app_admission_denied(name, manifest=manifest, action="install")
    if denied:
        sel().log_api_access(
            caller="app_install",
            operation="admission",
            outcome="rejected",
            resources=f"name={name!r}",
            error=denied,
        )
        return AppResult(ok=False, name=name, error=f"blocked by admission policy: {denied}")

    # Check if already installed — reject, use update_app() or uninstall first
    hold_app_record_lock(name)
    try:
        existing = _read_installed(name)
    except InstalledRecordShapeError as exc:
        return AppResult(
            ok=False,
            name=name,
            error=f"app {name!r} has a damaged {INSTALLED_META_FILENAME}: {exc}",
            error_code="app_record_damaged",
        )
    if existing:
        from kiro_crew.apps.market_source import MARKET_OVERWRITE_HINT, is_market_source

        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="failed",
            resources=f"name={name!r}",
            error=f"already installed (v{existing.version})",
        )
        return AppResult(
            ok=False,
            name=name,
            error=f"app {name!r} is already installed (v{existing.version}). "
            + (
                MARKET_OVERWRITE_HINT
                if is_market_source(existing.source)
                else f"Update it in place instead (from the app's page, or "
                f"`kirocrew app update {name}`), or uninstall first."
            ),
        )

    # A record that is there but does not read: this install repairs the app, so the
    # owner's agent edits belong to it too (``keep_agent_edits_over_repair`` below).
    from kiro_crew.apps.agent_copies import install_id
    from kiro_crew.apps.manager_lookup import _record_absent

    repairs = not _record_absent(dest / INSTALLED_META_FILENAME)
    earlier_install = install_id(name) if repairs else ""

    source_repository = _effective_source_repository(source_repository)
    trust_denied = repository_bound_grant_denied(
        name, repository=market_coordinate or source_repository
    )
    if trust_denied:
        sel().log_api_access(
            caller="app_install",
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

    # Kept data (a prior default uninstall's) stays at data/ for the whole install, so a
    # running sandbox keeps its masks and seals on it. Only an older version's install or
    # uninstall, killed part-way, leaves it at the temp name; it is put back first.
    data_dir = dest / "data"
    tmp_data = dest.parent / f".{name}-data-tmp"

    # BEFORE anything moves: the temp name must be free or hold the gateway's own
    # set-aside copy. A link or a file planted there is refused whole, with a sentence
    # naming it (see _temp_data_name_obstruction). Nothing has been touched yet.
    tmp_obstruction = _temp_data_name_obstruction(tmp_data)
    if tmp_obstruction:
        sel().log_api_access(
            caller="app_install",
            operation="data_tmp_name",
            outcome="rejected",
            resources=f"name={name!r}",
            error=tmp_obstruction,
        )
        return AppResult(ok=False, name=name, error=tmp_obstruction)

    # Data in two places: nothing here tells which copy is complete, so the install
    # is refused and neither is deleted, as update_app does. A lone tmp_data is restored.
    if _owned_data_dir(tmp_data) and _owned_data_dir(data_dir):
        two_places = (
            f"{tmp_data} holds a copy of this app's data left by an earlier "
            "interrupted install, update or uninstall; move what you need from it "
            f"back into {data_dir} and remove it, then retry the install."
        )
        sel().log_api_access(
            caller="app_install",
            operation="data_in_two_places",
            outcome="rejected",
            resources=f"name={name!r}",
            error=two_places,
        )
        return AppResult(ok=False, name=name, error=two_places)

    # BEFORE the transaction opens, the same question the copied tree and the
    # preview answer, asked of an app directory already standing at `dest` with
    # no record (a prior default uninstall's leftover, or an orphaned partial
    # copy): a `data` there that is a link or a file is not an owned directory,
    # so the orphan cleanup below would unlink
    # it -- a pre-existing entry gone with no refusal, no log line and no error,
    # where update_app and uninstall_app refuse the identical shape before they
    # mutate anything. Refused here with the predicate's own sentence, and
    # nothing has been touched yet.
    if dest.exists():
        refusal = gateway_data_dir_obstruction(dest)
        if refusal:
            sel().log_api_access(
                caller="app_install",
                operation="install",
                outcome="failed",
                resources=f"name={name!r}",
                error=refusal,
            )
            return AppResult(ok=False, name=name, error=refusal)

    # What must be gone before the files are replaced. A refusal here puts back the note,
    # so the app of a killed update still comes back at the next start; data put back stays.
    # The note goes first: a kill after the data moved would otherwise restore the app
    # without it. The owner's browser sites go last: only a disk error in these three
    # removals can lose a record, and then never the one that keeps a site off.
    # Deferred: an MCP server lists its tools without loading these stores.
    from kiro_crew.apps.bot_grant_store import remove_granted_bots
    from kiro_crew.memory_provider.consent import revoke_app

    note: str | None = None
    failing = f"cannot clear an interrupted update of {name!r}"
    try:
        # This install takes away files an older killed update left here, so no start may
        # put back the rest of them any more.
        note = protected_app_state._read_update_record(name)
        protected_app_state.write_update_stem(name, None)
        # An owned tmp_data is the sole surviving copy from a prior crash.
        failing = "cannot put the kept data back"
        if _owned_data_dir(tmp_data):
            dest.mkdir(parents=True, exist_ok=True)
            _put_back_data(name, tmp_data)
        # What the owner decided for an earlier install under this name goes before this
        # one exists; if it cannot be removed, nothing is installed.
        failing = f"could not clear earlier memory consent for {name!r}"
        revoke_app(name)
        failing = f"could not clear earlier Bot access for {name!r}"
        remove_granted_bots(name)
        failing = f"could not clear earlier browsing sites for {name!r}"
        protected_app_state.forget_owner_browser_sites(name)
    except (OSError, ValueError) as exc:
        try:
            if note is not None:
                protected_app_state.write_update_stem(name, note)  # both its lines
        except (OSError, ValueError) as undo_exc:
            logger.error("Failed to undo the refused install of app %s: %s", name, undo_exc)
        error = f"{failing}: {exc}"
        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="failed",
            resources=f"name={name!r}",
            error=error,
        )
        return AppResult(ok=False, name=name, error=error)

    # With kept data the new files are built in the sealed staging folder and moved in
    # beside it, so no step here, the cleanup of a failed one included, touches data/.
    kept = _owned_data_dir(data_dir)
    tree = dest
    if kept:
        from kiro_crew.apps.manager_uninstall import _rmtree_app_dir  # one owner binds it
        from kiro_crew.git_coord import long_path_spelling  # deferred: the listing's import budget

        # Longer than the app folder's own path, which is the one a package has to fit.
        staged = _update_trees(name, f"{os.getpid()}-{os.urandom(4).hex()}")[0]
        tree = Path(long_path_spelling(str(staged)))

    def _remove_failed_copy() -> None:
        """Remove what this install put on disk; kept data stays."""
        if tree.exists():
            rmtree_force(tree)
        if kept:
            try:
                _rmtree_app_dir(dest, keep_data=True)
            except OSError as exc:
                logger.warning("Could not clear the failed install of %s: %s", name, exc)

    try:
        if dest.exists():
            # No installed metadata for this app (checked above), yet the dest dir
            # exists. Holding only data/, it is what a default uninstall
            # keeps, the expected reinstall case.
            # Anything else left in it is an orphaned partial copy from a prior
            # crash (e.g. hard kill mid-install). Either way, remove and re-copy.
            # rmtree_force clears a read-only entry the earlier copy kept from its
            # source. It never raises, so a folder that still stays fails the install.
            if any(entry != "data" for entry in os.listdir(dest)):
                logger.warning("Removing orphaned partial install at %s", dest)
            else:
                logger.info("Reinstalling %s into the folder its uninstall kept", name)
        if kept:
            _rmtree_app_dir(dest, keep_data=True)
            ensure_update_staging_dir()
            # A killed install's copy. The record lock is held and no record stands, so no
            # update owns one; left there, it takes the space this copy needs.
            from kiro_crew.apps.manager_adopt import _retired_trees  # deferred: import cycle

            for stale in _retired_trees(name, ("new",)):
                stuck_copy: list[str] = []
                if not rmtree_force(long_path_spelling(str(stale)), failures=stuck_copy):
                    raise OSError(
                        f"cannot remove an interrupted install's copy: "
                        f"{(stuck_copy or [str(stale)])[0]} stays"
                    )
        elif dest.exists():
            stuck: list[str] = []
            if not rmtree_force(dest, failures=stuck):
                raise OSError(
                    f"cannot remove the leftover app folder: {(stuck or [str(dest)])[0]} stays"
                )
        _copy_app_tree(source, tree)
        refused = checked_manifest.copied_refusal(
            tree / APP_MANIFEST_FILENAME, manifest_bytes, "install"
        )
        if refused:
            raise ValueError(refused)  # removes the copy
        if expected_tree is not None and checked_manifest.copied_tree_changed(tree, expected_tree):
            raise checked_manifest.TreeChanged()
        # On disk before the record names it (``tree_sync``). Function-local, so this
        # facade owner gains no module name (``_facade_mirror``).
        from kiro_crew.apps.tree_sync import sync_record, sync_tree
        from kiro_crew.atomic_write import fsync_dir

        sync_tree(tree)
        fsync_dir(dest.parent.parent)  # the first install creates ``apps/``
        # The scripts the dashboard will run: copied from the source this install
        # copies, never from the sandbox-writable tree (``protected_app_ui``). A
        # checked tree's source stays writable after the check, so nothing more is
        # read from it: a converted plugin, the one caller, has no scripts.
        ui_source = None if expected_tree is not None else source / "ui"
        protected_app_ui.discard(
            protected_app_ui.record(name, ui_source, source, allow_hardlinks=True)
        )
        ui_copy = protected_app_ui.copy_root(name)
        sync_tree(ui_copy)
        fsync_dir(ui_copy.parent.parent)
        # The gateway's own root entries -- ``.app_secret`` and, when kept data
        # stands, ``data`` -- are never the source's: a
        # source entry so named reaches the app directory verbatim only when the
        # gateway has nothing of its own to put there. ``.app_secret`` goes first, and goes
        # WITHOUT being followed: the copy keeps an in-tree link as a link, and
        # write_app_secret below opens the path it is given, so a shipped
        # ``.app_secret -> ui/leak.js`` would otherwise have the secret written
        # into a file the unauthenticated UI route serves. This is the removal
        # the install-time preview (copy_app_tree_as_installed) applies, so the
        # gate's judgment and the install agree on what stands here.
        _remove_any_shape(tree / ".app_secret")

        # Kept data wins over whatever the source shipped under that name (an empty
        # data/ from the package, a file, a link). Removed from the staged copy, then
        # the rest moves in through pins, as update_app does it. The app folder's own mode
        # and access list are left alone, as an update leaves them.
        if kept:
            _remove_any_shape(tree / "data")
            with (
                contextlib.closing(_pin(tree)) as new_pin,
                contextlib.closing(_pin(_pinned_app_dir(name))) as dest_pin,
            ):
                _move_in_new_entries(new_pin, dest_pin, [], read_only_dirs=True)
            rmtree_force(tree)
        # What now stands at `data` is what app_data_dir() below will meet: the
        # kept directory, the source's own `data/` on a first
        # install, or nothing. Anything else there -- a shipped FILE, a dangling
        # link -- is a name its mkdir cannot stand beside, so it is refused HERE,
        # before installed.json exists, instead of raising after the record is
        # written and leaving a half-installed app behind. The preview copy the
        # desktop gate judges asks the same predicate (copy_app_tree_as_installed).
        refusal = gateway_data_dir_obstruction(dest)
        if refusal:
            raise InstalledTreeRefused(refusal)
        # Created as soon as the tree is published, before any record write that can
        # fail, so a tree never stays on disk without its data directory: the sandbox
        # refuses every spawn while an app declaring a credential-mask directory has
        # none (``sandbox_staging._materialize_declared_mask_dirs``). A failure here
        # removes the tree below.
        app_data_dir(name)
    except InstalledTreeRefused as exc:
        _remove_failed_copy()
        protected_app_ui.forget(name)
        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="failed",
            resources=f"name={name!r}",
            error=str(exc),
        )
        return AppResult(ok=False, name=name, error=str(exc))
    except (OSError, shutil.Error, ValueError) as exc:
        _remove_failed_copy()
        protected_app_ui.forget(name)
        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="failed",
            resources=f"name={name!r}",
            error=f"copy failed: {exc}",
        )
        if isinstance(exc, checked_manifest.TreeChanged):
            return AppResult(
                ok=False, name=name, error=str(exc), error_code=card_install_grants.CODE
            )
        return AppResult(ok=False, name=name, error=f"failed to copy app files: {exc}")

    # Write installed metadata
    meta = InstalledApp(
        name=name,
        version=manifest.version,
        displayName=manifest.displayName,
        enabled=False,  # installed but not enabled until explicitly enabled
        sessionApprovalConsentPending=bool(manifest.permissions.sessionApproval),
        approvedGrantsStored=True,
        installedAt=_now_iso(),
        source=market_source or str(source),
        # Only a registry install scopes a repository; a folder or marketplace
        # install is local.
        origin="registry" if source_repository else "local",
        sourceUrl=source_repository.strip(),
        sourceCommit=source_commit if market_source else "",
    )
    # A registry install names its whole source in this one record write.
    meta = replace(meta, **(_REGISTRY_SOURCE_REPOSITORY.get() or {}))
    # Installing is the consent moment for everything the manifest declares.
    # Written before the record, so no record ever sits beside a missing set.
    #
    # One unit: a failed write part-way through (disk full, permissions) must not
    # leave a record with no secret, read as installed. Only what
    # this block wrote is undone; the copied tree, with any preserved ``data/``,
    # stays for the next install of this name to take over.
    #
    # The approved set is put back as it was rather than removed. An installed app
    # was refused above, so no prior record exists to lose, but an approved set can
    # outlive its record, and that set is restored byte for byte.
    # Function-local, so the MCP helper's start-up never loads the decline record.
    from kiro_crew.apps import protected_app_declines  # noqa: PLC0415

    try:
        prior_grants_text = _approved_grants_snapshot(name)
        prior_startup_text = protected_app_state.read_startup_text(name)
        prior_held_text = protected_app_state.owner_held_snapshot(name)
        prior_declined_text = protected_app_declines.declined_snapshot(name)
        try:
            prior_secret = protected_app_state.read_secret(name)
        except UnicodeDecodeError:
            prior_secret = None  # no secret this gateway wrote; the new one replaces it
    except (OSError, ValueError) as exc:
        return AppResult(
            ok=False,
            name=name,
            error=f"could not read the approved permissions or startup approval of {name!r}: {exc}",
            error_code="app_install_approvals_unreadable",
        )
    # circular import: token_auth -> dashboard -> bridges -> manager
    from kiro_crew.dashboard.token_auth import generate_app_secret, write_app_secret

    record_written = False

    def _record_landed() -> None:
        nonlocal record_written
        record_written = True

    try:
        declared = grant_source(manifest)
        grants = card_install_grants.within_shown(
            name,
            shown_grants,
            _consented_grant_entries(
                declared, {**(held_consent or {}), "crewApi": list(crew_api_consent)}
            ),
        )
        grants["agentTools"] = _card_approved_agent_tools(name, declared, agent_tools_consent)
        # Function-local, so this facade owner gains no module name (``_facade_mirror``).
        from kiro_crew.apps.hosts_grant import GRANT_FAMILY as HOSTS
        from kiro_crew.apps.hosts_grant import approved_on_install

        grants[HOSTS] = approved_on_install(declared, hosts_consent)
        from kiro_crew.apps import owner_actions_manifest as owner_actions

        grants[owner_actions.GRANT_FAMILY] = owner_actions.approved_kinds_on_install(
            declared, owner_actions_consent
        )
        # Function-local, so this facade owner gains no module name (``_facade_mirror``).
        from kiro_crew.apps.builtin_owner_held import record_consent
        from kiro_crew.apps.crew_api_grant import declined_on_card

        # Before the set, as the page's approval: only what this install's card listed,
        # its agent tools included.
        shown = {**(held_consent or {}), "agentTools": list(grants["agentTools"])}
        record_consent(name, grants, shown, replace=True)
        _write_approved_grants(name, grants)
        protected_app_declines.write_declined(name, declined_on_card(declared, crew_api_declined))
        if not manifest.ui.startup:
            protected_app_state.write_startup_text(name, None)
        # The secret for token-based auth (App Kit §5.1), before the record: nothing gives
        # an app that reads as installed a missing one.
        write_app_secret(name, generate_app_secret())
        sync_record(protected_app_state.grants_path(name))
        sync_record(protected_app_state.secret_path(name))
        for record in (protected_app_state._owner_held_path, protected_app_declines.declined_path):
            with contextlib.suppress(FileNotFoundError):  # an install may hold back none
                sync_record(record(name))
        _write_installed(name, meta, on_written=_record_landed, synced=True)
    except (OSError, ValueError) as exc:
        try:
            (dest / INSTALLED_META_FILENAME).unlink(missing_ok=True)
            record_written = False
            protected_app_state.restore_owner_held(name, prior_held_text)
            protected_app_declines.write_declined(name, prior_declined_text)
            _restore_approved_grants(name, prior_grants_text)
            protected_app_state.write_startup_text(name, prior_startup_text)
            if prior_secret is not None:
                protected_app_state.write_secret(name, prior_secret)
            else:
                protected_app_state.secret_path(name).unlink(missing_ok=True)
        except (OSError, ValueError) as undo_exc:
            logger.error("Failed to undo the install record of app %s: %s", name, undo_exc)
        # The record's write asked for a refresh that may have read it; ask again.
        from kiro_crew.apps.hidden_sessions import request_hiding_refresh

        request_hiding_refresh()
        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="failed",
            resources=f"name={name!r}",
            error=f"install record: {exc}",
        )
        return AppResult(
            ok=False,
            name=name,
            error=f"failed to record the install: {exc}",
            record_written=record_written,
        )

    if repairs:
        # circular import: bridges imports this family at load
        from kiro_crew.apps.bridges import keep_agent_edits_over_repair

        try:
            keep_agent_edits_over_repair(
                name, earlier_install=earlier_install, source=meta.sourceUrl or meta.source
            )
        except Exception:  # noqa: BLE001 - the app is installed either way
            logger.warning("could not copy the agent files of %r", name, exc_info=True)

    def _finish() -> AppResult:
        # Audit successful install for all callers (CLI, registry, dashboard)
        sel().log_api_access(
            caller="app_install",
            operation="install",
            outcome="success",
            resources=f"name={name!r} version={manifest.version}",
        )

        from kiro_crew.apps.startup_modules import withdrawal_notice

        startup_notice = (
            withdrawal_notice(name, "install")
            if prior_startup_text is not None and not manifest.ui.startup
            else ""
        )
        refresh_app_config_keys()
        logger.info("Installed app %s v%s from %s", name, manifest.version, source)
        # Deferred: an MCP helper's boot path imports this module, not the redaction one.
        from kiro_crew.apps.app_redaction import unknown_permissions_warnings  # noqa: PLC0415
        from kiro_crew.apps.builtin_shadow import shadowed_builtin_notice

        shadow_notice = shadowed_builtin_notice(name, meta)
        ignored = unknown_permissions_warnings(manifest.permissions.unknown_keys)
        return AppResult(
            ok=True,
            name=name,
            message=f"installed {name} v{manifest.version}"
            + startup_notice
            + (f"; {shadow_notice}" if shadow_notice else "")
            + "".join(f"; {line}" for line in ignored),
            notice=("session_approval_reconsent" if manifest.permissions.sessionApproval else ""),
        )

    # Function-local, so this facade owner gains no module name.
    from kiro_crew.apps.recorded_outcome import finish_recorded  # noqa: PLC0415

    return finish_recorded(name, manifest.version, _finish)


# ---------------------------------------------------------------------------
# Update (re-install in place)
# ---------------------------------------------------------------------------


@dataclass
class UpdateWaits(AppResult):
    """``update_app``'s answer when it waits for the person's yes to what the update adds;
    ``asks`` is what they are shown (``update_ask.question``)."""

    asks: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {**super().to_dict(), **(self.asks or {})}


@dataclass(frozen=True)
class AdoptionProvenance:
    """The registry coordinate a former built-in record is adopted onto (``manager_adopt``).

    ``baseline`` is set once the app's wheel copy is gone: the pin row's frozen copy,
    which the swap compares with and carries in place of the record's ``app.json``
    copy and approved set (``builtin_adoption_baseline``). ``keep_old`` is set by
    ``manager_adopt.readopt_record``: it allows a record already on *repository*, which
    that function has checked, and moves the old app files there instead of deleting them.
    ``kept`` then receives the path they ended up at.
    """

    repository: str
    commit: str
    baseline: GrantBaseline | None = None
    keep_old: Path | None = None
    kept: list[str] = field(default_factory=list)


@holds_app_record_locks
def update_app(
    source: str | Path,
    *,
    expected_name: str | None = None,
    source_repository: str = "",
    _adoption: AdoptionProvenance | None = None,
    in_place: bool = False,
) -> AppResult:
    """Update an already-installed app from a local directory path.

    1. Validate new manifest
    2. Preserve ``data/`` directory
    3. Replace app files
    4. Update ``installed.json``

    ``expected_name``: when given, reject the update unless the source
    manifest's ``name`` matches — callers that lock/route by app name must
    not let a mismatched source mutate a different app.

    ``_adoption`` is set only by ``manager_adopt.adopt_builtin_record``: the
    builtin-owned record becomes a registry record of *repository* at *commit*
    (``origin=registry``, ``lifecycle=gateway``) in the same transaction. It is
    refused BEFORE anything is mutated unless the record is builtin-owned and the
    new manifest neither holds back a grant the adoption does not carry
    (``builtin_adoption_checks.held_outside_carried``) nor widens session control,
    so an adopted app keeps its ``enabled`` flag and every approved grant.
    ``in_place``: *source* is the app's own git-checkout folder (``update_in_place``).
    """
    # Imported here, not at module level: the MCP listing imports this module and
    # its import budget has no room (test_mcp_listing_import_budget).
    from kiro_crew.apps import protected_app_ui

    try:
        source = Path(source).expanduser().resolve()
        if not source.is_dir():
            return AppResult(ok=False, error=f"source is not a directory: {source}")
    except (OSError, RuntimeError, ValueError):  # NUL byte, unknown ~user, symlink loop, stat error
        return AppResult(ok=False, error=f"source is not a directory: {source}")

    # Function-local, so this facade owner gains no module name.
    from kiro_crew.apps import checked_manifest  # noqa: PLC0415

    # One read: the validation, every check below and the copy compare use these bytes.
    manifest_bytes = checked_manifest.read_bytes(source / APP_MANIFEST_FILENAME)
    errors = _validate_manifest(source, manifest_bytes)
    if errors:
        # The coded refusal lets the dashboard name the app and say what to do;
        # the joined errors stay as the detail. A new version that only needs a
        # newer Kiro Crew keeps the min-version code: its maker has nothing to fix.
        # Any other error wins, since that one still needs the maker.
        code = "app_update_invalid"
        if len(errors) == 1:
            code = _min_version_refusal_code(source) or code
        return AppResult(ok=False, error="; ".join(errors), error_code=code)

    assert manifest_bytes is not None  # _validate_manifest refuses a missing one
    manifest = AppManifest.from_json_bytes(manifest_bytes)
    name = manifest.name
    if expected_name is not None and name != expected_name:
        return AppResult(
            ok=False,
            name=expected_name,
            error=f"source manifest name {name!r} does not match app {expected_name!r}",
        )
    dest = app_dir(name)

    # Guard against path traversal in manifest name
    if not _check_path_safety(name):
        return AppResult(ok=False, error=f"unsafe app name: {name!r}")
    from kiro_crew.apps import update_in_place  # noqa: PLC0415 - no facade name

    if in_place and (not_checkout := update_in_place.refusal(name, source, dest)):
        return not_checkout

    # Admission: re-gate on update so a policy that tightens after install
    # (e.g. an app is later banned) blocks a subsequent update in place.
    denied = app_admission_denied(name, manifest=manifest, action="update")
    if denied:
        sel().log_api_access(
            caller="app_update",
            operation="admission",
            outcome="rejected",
            resources=f"name={name!r}",
            error=denied,
        )
        return AppResult(ok=False, name=name, error=f"blocked by admission policy: {denied}")

    # Consent to session-approval control is captured at install/enable, but the
    # route guard reads the LIVE manifest. Without this check a routine update
    # that adds ``permissions.sessionApproval`` would gain control of the user's
    # sessions with no consent moment. Read the old manifest BEFORE the tree is
    # replaced so the old grant remains the consent boundary, and read the record
    # against that same manifest: the replacement record lands in a new tree, so
    # the record's pending state must not depend on a second manifest read.
    hold_app_record_lock(name)
    old_manifest = get_app_manifest(name)
    try:
        existing = _read_installed(name, manifest=old_manifest)
    except InstalledRecordShapeError as exc:
        return AppResult(
            ok=False,
            name=name,
            error=f"app {name!r} has a damaged {INSTALLED_META_FILENAME}: {exc}",
            error_code="app_record_damaged",
        )
    if not existing:
        return AppResult(ok=False, name=name, error=f"app {name!r} is not installed")
    if in_place:  # The folder holds only the new manifest: no known baseline below.
        old_manifest = None

    # A marketplace record's ``market:<ref>@<n>`` source and zip sha256 are its
    # provenance and its trust coordinate; the record write below would replace
    # them with the folder path. shortcut: refused outright until a marketplace
    # update path (resolve, verify, re-confirm) exists; upgrade then.
    from kiro_crew.apps.market_source import MARKET_OVERWRITE_HINT, is_market_source

    if is_market_source(existing.source):
        error = f"{name!r} cannot be updated from a folder. {MARKET_OVERWRITE_HINT}"
        sel().log_api_access(
            caller="app_update",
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

    source_repository = _effective_source_repository(source_repository)
    trust_denied = repository_bound_grant_denied(name, repository=source_repository)
    if trust_denied:
        sel().log_api_access(
            caller="app_update",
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

    old_version = existing.version
    requested_session_approval = bool(manifest.permissions.sessionApproval)
    # An adoption whose wheel copy is gone compares with the pin row's frozen copy:
    # without a copy, nothing rewrites the record's copy and approved set.
    baseline = _adoption.baseline if _adoption is not None else None
    old_permissions = (
        baseline.permissions
        if baseline is not None
        else old_manifest.permissions if old_manifest else None
    )
    session_control_widening = _session_control_widening(old_permissions, manifest.permissions)
    widened_session_approval = session_control_widening is not None
    # ``permissions.api`` / ``permissions.events`` are read live too. An added
    # entry is held back instead of disabling the app: it keeps running on the
    # set the owner approved until they approve the new one.
    approved_grants = _approved_grants_after_manifest_change(
        existing_approved=(
            baseline.approved
            if baseline is not None
            else _effective_approved_grants(name, existing)
        ),
        old_permissions=baseline.grants if baseline is not None else grant_source(old_manifest),
        new_permissions=grant_source(manifest),
    )
    # Same discriminator as ``manager_builtins._builtin_owns_install`` (a later
    # owner, so not importable here): only ``register_builtin_apps`` writes it.
    builtin_owned = existing.source == "builtin" or existing.origin == "builtin"
    # What waits is what the record this update writes will hold back, not the outgoing
    # one; a built-in's record stays the built-in's.
    from kiro_crew.apps.app_agent_tools import tool_approval  # noqa: PLC0415 - facade cycle

    tools = tool_approval(
        name,
        manifest,
        repository=(
            None
            if builtin_owned and _adoption is None
            else (_adoption.repository if _adoption else source_repository)
        ),
    )
    grant_widening = _widening_entries(name, approved_grants, grant_source(manifest), tools=tools)
    widened_grants = any(grant_widening.values())
    # Deferred: keeps the Crew API grant code off the facade's import path.
    from kiro_crew.apps.crew_api_grant import asked_by_manifest  # noqa: PLC0415

    version_asks = asked_by_manifest(grant_widening)
    if _adoption is not None:
        if not builtin_owned and _adoption.keep_old is None:
            return AppResult(
                ok=False,
                name=name,
                error=f"app {name!r} is not a built-in record",
                error_code="not_builtin_owned",
            )
        # Function-local, so this facade owner gains no module name (``_facade_mirror``).
        from kiro_crew.apps.builtin_adoption_checks import held_outside_carried

        # The held entries an adoption may not carry, from the one answer the adoption
        # check reads too, so the check and the swap agree on one tree.
        adoption_held = held_outside_carried(
            _held_back_entries(approved_grants, grant_source(manifest)),
            baseline.owner_held_api if baseline is not None else frozenset(),
        )
        if widened_session_approval or any(adoption_held.values()):
            return AppResult(
                ok=False,
                name=name,
                error="the repository version requests permissions the built-in did not hold",
                error_code="adoption_would_widen",
            )

    # An automatic update has no consent moment, so it refuses ANY widening here,
    # against the manifest that would actually run, before a file moves. The
    # registry pipeline checks its prefetched manifest earlier to skip the clone;
    # this is the check that binds.
    from kiro_crew.apps import update_consent

    if update_consent.permission_widening_refused():
        from kiro_crew.apps.registry_pipeline.catalog import _version_newer

        # An automatic update installs only a version newer than the one it
        # replaces. The index it was chosen from can name a newer version than
        # the source actually carries.
        if not _version_newer(manifest.version, old_version):
            return AppResult(
                ok=False,
                name=name,
                error=(
                    f"the source has version {manifest.version!r}, which is not newer "
                    f"than the installed {old_version!r}"
                ),
                error_code=update_consent.NOT_NEWER_CODE,
            )
        if old_manifest is None:
            # No baseline to compare with, so nothing is known to be approved.
            sel().log_api_access(
                caller="app_update",
                operation="auto_update_consent",
                outcome="rejected",
                resources=f"name={name!r} version={manifest.version}",
                error="installed manifest unreadable",
            )
            return AppResult(
                ok=False,
                name=name,
                error=update_consent.UNREADABLE_BASELINE_REFUSAL,
                error_code=update_consent.NEEDS_CONSENT_CODE,
            )
        widened = update_consent.widened_permissions(old_manifest.permissions, manifest.permissions)
        # The ``desktop`` block is not a ``permissions`` field, but its windows and
        # shortcuts take effect with the new manifest just the same.
        widened += update_consent.widened_desktop(old_manifest.desktop, manifest.desktop)
        # Whatever the Update button would install held back (a staged grant entry
        # the owner has not approved, ``ui.frameSources`` and ``contributes`` points
        # included) or turned off (session control it newly reaches) waits for the
        # owner too, named by family, so the field list above is not the only gate.
        widened += [f for f in version_asks if f not in widened]
        if widened_session_approval and "sessionApproval" not in widened:
            widened.append("sessionApproval")
        if widened:
            sel().log_api_access(
                caller="app_update",
                operation="auto_update_consent",
                outcome="rejected",
                resources=f"name={name!r} version={manifest.version}",
                error=",".join(widened),
            )
            return AppResult(
                ok=False,
                name=name,
                error=update_consent.consent_refusal(widened),
                error_code=update_consent.NEEDS_CONSENT_CODE,
            )

    # An update a person asked for names what works at once and waits for their yes.
    # This is the check that binds; the earlier ones only ask before the app is stopped.
    from kiro_crew.apps import update_ask

    asks = update_ask.settled(
        name, old_manifest, manifest, checkout_bytes=manifest_bytes if in_place else None
    )
    if asks is not None:
        return update_ask.waits(name, asks)

    # Carry every persisted field forward from ``existing``, overriding only
    # what the update changes. Keeping this metadata inside the file transaction
    # means any write failure restores the old tree and old metadata together.
    meta = replace(
        existing,
        version=manifest.version,
        displayName=manifest.displayName,
        updatedAt=_now_iso(),
        enabled=False if widened_session_approval else existing.enabled,
        sessionApprovalConsentPending=_pending_session_approval_after_manifest_change(
            existing_pending=existing.sessionApprovalConsentPending,
            requested_session_approval=requested_session_approval,
            widened_session_approval=widened_session_approval,
        ),
        source=existing.source if in_place else str(source),
        # A registry update makes the record a registry one; a built-in changes
        # provenance only through adoption, below.
        origin="registry" if source_repository and not builtin_owned else existing.origin,
        sourceUrl=existing.sourceUrl if in_place else source_repository.strip(),
        sourceRegistry=existing.sourceRegistry if in_place else "",
        sourceCommit="",
        sourceSigner="",
        approvedGrantsStored=True,
    )
    # A registry update names its whole source in this one record write.
    meta = replace(meta, **(_REGISTRY_SOURCE_REPOSITORY.get() or {}))
    if _adoption is not None:
        meta = replace(
            meta,
            source=f"registry:{name}",
            origin="registry",
            resources="gateway",
            lifecycle="gateway",
            migratedTo="",
            sourceUrl=_adoption.repository,
            sourceCommit=_adoption.commit,
        )

    def _finish() -> AppResult:
        # The swap's record write left the Crew API grant alone; narrow it on the live manifest.
        # Deferred: keeps the Crew API grant code off the facade's import path.
        from kiro_crew.apps import crew_api_grant  # noqa: PLC0415

        crew_api_grant.after_record_write(name, meta.enabled)
        if not in_place:
            app_data_dir(name)
        # An adoption runs on the boot path before ``register_builtin_apps``, which
        # publishes every record's config keys before the dashboard serves.
        if _adoption is None:
            refresh_app_config_keys()
            # Before the route's app_reload, so the reloaded dashboard gets the new frame origins.
            # Deferred: frame_sources stays off an MCP server's pre-list import budget.
            from kiro_crew.apps.frame_sources import refresh_frame_sources  # noqa: PLC0415

            refresh_frame_sources()

        logger.info(
            "Updated app %s: v%s -> v%s from %s",
            name,
            old_version,
            manifest.version,
            source,
        )
        # Deferred: an MCP helper's boot path imports this module, not the redaction one.
        from kiro_crew.apps.app_redaction import unknown_permissions_warnings  # noqa: PLC0415
        from kiro_crew.apps.startup_modules import withdrawal_notice

        startup_notice = (
            withdrawal_notice(name, "update")
            if prior_startup_text is not None and not manifest.ui.startup
            else ""
        )
        warnings = unknown_permissions_warnings(manifest.permissions.unknown_keys)
        if session_control_widening is not None:
            sel().log_api_access(
                caller="app_update",
                operation="session_approval_widened",
                outcome="disabled",
                resources=f"name={name!r}",
                error=f"update added {session_control_widening.keys}; re-enable to consent",
            )
            return AppResult(
                ok=True,
                name=name,
                message=(
                    f"updated {name} v{old_version} -> v{manifest.version}; "
                    f"disabled because this version newly requests {session_control_widening.words}"
                    " -- review it on the app page and enable again" + startup_notice
                ),
                notice="session_approval_reconsent",
                warnings=warnings,
            )
        if widened_grants and not version_asks:
            # The page's banner says the same (``grants_reconsent_notice_own_bots``).
            return AppResult(
                ok=True,
                name=name,
                message=(
                    f"updated {name} v{old_version} -> v{manifest.version}; "
                    "it needs your OK for a new permission, which stays off until you "
                    "approve it on the app page" + startup_notice
                ),
                warnings=warnings,
            )
        if widened_grants:
            sel().log_api_access(
                caller="app_update",
                operation="grants_widened",
                outcome="staged",
                resources=f"name={name!r}",
                error="update added permissions.api/events entries; approve to grant them",
            )
            # Deferred: it reaches crew_oauth, which the MCP listing path must not load.
            from kiro_crew.apps.connection_call_grants import (  # noqa: PLC0415
                CONNECT_BLOCKED,
                update_blocked_words,
                update_step,
            )

            step = words = None
            try:
                step = update_step(name, manifest, grant_widening)
                if step in CONNECT_BLOCKED:
                    words = update_blocked_words(name, manifest, grant_widening)
            except Exception:  # noqa: BLE001 - the update is already installed
                logger.warning("Could not read which Connections are connected", exc_info=True)
            asks = words or {
                "connect": "this version adds tools of a Connection that is not connected; they "
                "stay off until you connect it in Settings → Connections and approve them on the "
                "app page",
            }.get(
                step or "",
                "this version requests new permissions, which stay off until you "
                "approve them on the app page",
            )
            return AppResult(
                ok=True,
                name=name,
                message=(
                    f"updated {name} v{old_version} -> v{manifest.version}; {asks}" + startup_notice
                ),
                warnings=warnings,
            )
        return AppResult(
            ok=True,
            name=name,
            message=f"updated {name} v{old_version} -> v{manifest.version}" + startup_notice,
            warnings=warnings,
        )

    # Function-local, so this facade owner gains no module name.
    from kiro_crew.apps.recorded_outcome import finish_recorded  # noqa: PLC0415

    if in_place:
        from kiro_crew.apps.checkout_activation import activating_checkout

        with activating_checkout(dest / APP_MANIFEST_FILENAME, manifest):
            failed, prior_startup_text = update_in_place.write_record(
                name, dest, meta, existing, approved_grants, manifest, manifest_bytes
            )
            if failed:
                return failed
            return replace(
                finish_recorded(name, manifest.version, _finish), checked_manifest=manifest
            )

    # The data directory and app secret stay where they are; only the app's other
    # root entries are replaced.
    data_dir = dest / "data"
    secret_file = dest / ".app_secret"
    tmp_data = dest.parent / f".{name}-data-tmp"
    tmp_secret = dest.parent / f".{name}-secret-tmp"
    stem = f"{os.getpid()}-{os.urandom(4).hex()}"
    trees = _update_trees(name, stem)
    staging, moving_out, retired = trees
    moved_in: list[str] = []

    # BEFORE the transaction opens: what stands at `data` must be a real
    # directory. A LINK is not: the update keeps the link itself, and an in-tree
    # directory it names is retired -- and deleted -- with the old entries on
    # this function's own success path. A FILE is not either: app_data_dir
    # cannot create the data directory beside it. The install refuses to create
    # either shape (gateway_data_dir_obstruction); one
    # that predates the refusal, or that the app's own runtime made, is refused
    # here by that same predicate -- the one question every entry point asks
    # before it mutates -- whole, with the old tree and record untouched. The
    # predicate counts a Windows directory junction as a link, as the rest of
    # the app manager does.
    refusal = gateway_data_dir_obstruction(dest)
    if refusal:
        sel().log_api_access(
            caller="app_update",
            operation="update",
            outcome="failed",
            resources=f"name={name!r}",
            error=refusal,
        )
        return AppResult(ok=False, name=name, error=refusal)

    # BEFORE the transaction opens, too: an app folder that is a git checkout keeps
    # its files. The update route and install_from_registry refuse it before they
    # stop or clone anything; this binds every caller that reaches the swap.
    checkout = git_checkout_obstruction(dest)
    if checkout:
        sel().log_api_access(
            caller="app_update",
            operation="git_checkout",
            outcome="rejected",
            resources=f"name={name!r}",
            error=checkout,
        )
        return AppResult(ok=False, name=name, error=checkout, error_code="app_update_git_checkout")

    # BEFORE the transaction opens, too: the temp name must be free or the
    # gateway's own stale copy (see _temp_data_name_obstruction and install_app).
    tmp_obstruction = _temp_data_name_obstruction(tmp_data)
    if tmp_obstruction:
        sel().log_api_access(
            caller="app_update",
            operation="data_tmp_name",
            outcome="rejected",
            resources=f"name={name!r}",
            error=tmp_obstruction,
        )
        return AppResult(ok=False, name=name, error=tmp_obstruction)

    # BEFORE the transaction opens, too: the installed `.app_secret` must be a
    # regular file or absent. A LINK cannot be preserved: the update replaces
    # the app files an in-tree target names, and the secret is lost on the
    # update's success path. Refuse before anything moves, matching the
    # `data`-link pre-transaction shape.
    if is_link_or_junction(secret_file):
        secret_link_refusal = (
            "`.app_secret` in the app directory is a link; the update replaces "
            "the app files it can point into and the secret is lost. Replace the link with a regular "
            "`.app_secret` file holding the same secret, then retry the update."
        )
        sel().log_api_access(
            caller="app_update",
            operation="secret_link",
            outcome="rejected",
            resources=f"name={name!r}",
            error=secret_link_refusal,
        )
        return AppResult(ok=False, name=name, error=secret_link_refusal)

    # BEFORE the transaction opens, too: data in two places. An install over kept
    # data, a keep-data uninstall or an update of the earlier shape stopped part-way
    # leaves `data/` partial and `.<name>-data-tmp` holding what it moved, maybe the
    # only complete copy. Nothing here tells that from an older copy, so neither is
    # deleted.
    if _owned_data_dir(tmp_data) and _owned_data_dir(data_dir):
        two_places = (
            f"{tmp_data} holds a copy of this app's data left by an earlier "
            "interrupted install, update or uninstall; move what you need from it "
            f"back into {data_dir} and remove it, then retry the update."
        )
        sel().log_api_access(
            caller="app_update",
            operation="data_in_two_places",
            outcome="rejected",
            resources=f"name={name!r}",
            error=two_places,
        )
        return AppResult(ok=False, name=name, error=two_places)

    # Clean up a stale secret copy from a previous failed update
    if tmp_secret.is_file() and secret_file.is_file():
        tmp_secret.unlink()

    # The approved set lives outside the tree the swap retires, so a rollback puts
    # this copy back itself. Read before the marker is held: a set that cannot be
    # read refuses the update with nothing changed and no marker left behind.
    try:
        prior_grants_text = _approved_grants_snapshot(name)
        prior_startup_text = protected_app_state.read_startup_text(name)
    except (OSError, ValueError) as exc:
        return AppResult(
            ok=False,
            name=name,
            error=f"could not read the approved permissions or startup approval of {name!r}: {exc}",
        )
    prior_owner_disabled = protected_app_state.owner_disabled(name)
    # The same for a recovery after a hard kill, which has only what is on disk.
    from kiro_crew.apps import interrupted_updates  # noqa: PLC0415 - the listing's import budget

    try:
        prior = interrupted_updates.before_update(
            name,
            prior_grants_text,
            prior_startup_text,
            prior_owner_disabled,
            new_grants=approved_grants,
            turns_off=existing.enabled and not meta.enabled,
        )
    except (OSError, ValueError) as exc:
        return AppResult(ok=False, name=name, error=f"could not read the UI scripts copy: {exc}")

    # BEFORE the transaction opens, too: the app directory is held for the whole
    # swap, so every listing and rename below names the directory checked here.
    # A link at it, or at an ancestor since it was made canonical, refuses the update with
    # nothing moved.
    try:
        dest_pin = _pin(_pinned_app_dir(name))
    except OSError as exc:
        pin_refusal = f"the app directory of {name!r} cannot be held for the update: {exc}"
        sel().log_api_access(
            caller="app_update",
            operation="app_dir_pin",
            outcome="rejected",
            resources=f"name={name!r}",
            error=pin_refusal,
        )
        return AppResult(ok=False, name=name, error=pin_refusal)
    try:
        update_marker = _UpdateMarker.hold(name)
    except OSError as exc:
        dest_pin.close()
        return AppResult(ok=False, name=name, error=f"failed to update app files: {exc}")
    new_pin: _PinnedDir | None = None
    out_pin: _PinnedDir | None = None
    pins = contextlib.ExitStack()
    pins.callback(dest_pin.close)
    record_written = False

    def _record_landed() -> None:
        nonlocal record_written
        record_written = True

    with pins, _tree_swap(name, trees), update_marker:
        previous_ui: Path | None = None
        ui_recorded = False
        try:
            # The old manifest leaves the app directory below: its credential masks
            # and read-only directories must stand in their records first
            # (apps.credential_masks, apps.agent_readonly_dirs).
            credential_masks.remember_declaration(name)
            agent_readonly_dirs.remember_declaration(name)
            # ``data`` and ``.app_secret`` never move, so a running agent's fences on
            # them hold. The source-owned record never reaches the live tree.
            ensure_update_staging_dir()
            # In gateway-protected state before anything moves: recovery after a hard
            # kill restores only the tree with this stem (``manager_adopt``).
            protected_app_state.write_update_stem(name, stem, prior)
            if _adoption is not None and _adoption.keep_old is not None:
                # Before anything moves: the leftover sweep then never removes them.
                _keep_mark(staging.parent, name, stem).touch(mode=OWNER_ONLY_FILE_MODE)
            copy_app_tree_as_installed(source, staging, data_preserved=preserved_data_awaits(name))
            # Everything above, the owner's yes included, was decided on the bytes read
            # first. Nothing locks the source folder, so the copied ones are compared.
            refused = checked_manifest.copied_refusal(
                staging / APP_MANIFEST_FILENAME, manifest_bytes, "update"
            )
            if refused:
                raise InstalledTreeRefused(refused)
            new_pin = pins.enter_context(contextlib.closing(_pin(staging)))
            _remove_in(new_pin, INSTALLED_META_FILENAME)
            # On disk before the old files leave (``tree_sync``). Function-local, so this
            # facade owner gains no module name (``_facade_mirror``).
            from kiro_crew.apps.tree_sync import sync_record, sync_tree
            from kiro_crew.atomic_write import fsync_dir

            sync_tree(staging)
            out_pin = pins.enter_context(contextlib.closing(_new_pinned_dir(moving_out)))
            _move_out_old_entries(dest_pin, out_pin)
            _rename_pinned(out_pin, retired)
            _move_in_new_entries(new_pin, dest_pin, moved_in)

            # What a crashed sibling operation left at the temp names goes back.
            if _owned_data_dir(tmp_data) and _lstat_pinned(dest_pin, "data") is None:
                _move_into(tmp_data, dest_pin, "data")
            if tmp_secret.is_file() and _lstat_pinned(dest_pin, ".app_secret") is None:
                _move_into(tmp_secret, dest_pin, ".app_secret")
            dest_pin.verify()
            # Before the record: a root `data` that is not a directory (nothing
            # preserved was put back over it) would fail app_data_dir() below, after
            # the new metadata was durable -- refused here instead, and the rollback
            # restores the old tree and record (see install_app).
            refusal = gateway_data_dir_obstruction(dest)
            if refusal:
                raise InstalledTreeRefused(refusal)
            # The scripts the dashboard will run: copied from the source this update
            # installs, never from the sandbox-writable tree (``protected_app_ui``).
            previous_ui = protected_app_ui.record(name, source / "ui", source, allow_hardlinks=True)
            ui_recorded = True
            # Both under their final names, while the rollback can still put the old back.
            ui_copy = protected_app_ui.copy_root(name)
            sync_tree(ui_copy)
            fsync_dir(ui_copy.parent.parent)
            if existing.enabled and not meta.enabled:
                # Turned off for consent. Decided here, from the record read
                # before the swap: the swap leaves no record on disk for
                # ``_write_installed`` to compare against. The rollback below
                # puts the prior state back. Not before the old record is out, or a kill
                # while the new files are copied leaves the old version off.
                protected_app_state.set_owner_disabled(name, True)
            _write_approved_grants(name, approved_grants)
            sync_record(protected_app_state.grants_path(name))
            if not manifest.ui.startup:
                protected_app_state.write_startup_text(name, None)
            _write_installed(name, meta, on_written=_record_landed, synced=True)
        except (OSError, shutil.Error, ValueError, InstalledTreeRefused) as exc:
            rollback_error = ""
            if record_written:
                # The new record leaves with the new files, or it holds the old one's name;
                # first, so it never stands beside a part of them.
                moved_in.insert(0, INSTALLED_META_FILENAME)
            try:
                if not _restore_old_entries(name, trees, moved_in, dest_pin, out_pin, new_pin):
                    raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dest))
                # The old record came back with the old entries.
                record_written = False
                _restore_approved_grants(name, prior_grants_text)
                protected_app_state.write_startup_text(name, prior_startup_text)
                protected_app_state.set_owner_disabled(name, prior_owner_disabled)
                dest_pin.verify()
                _write_installed(name, existing, synced=True)
                with contextlib.suppress(OSError):  # a stale stem matches no later tree
                    protected_app_state.write_update_stem(name, None)
            except (OSError, shutil.Error, ValueError) as rollback_exc:
                rollback_error = f"; rollback failed: {rollback_exc}"
                if record_written and new_pin is not None:
                    # It may have left before the step that failed.
                    with contextlib.suppress(OSError):
                        record_written = _lstat_pinned(new_pin, INSTALLED_META_FILENAME) is None
                logger.error("Failed to restore app %s after update error", name, exc_info=True)
            if ui_recorded and record_written:
                protected_app_ui.discard(previous_ui)  # the new version stands
            elif ui_recorded:
                # Its own step, after the tree: a failure here never stops the tree
                # and the record going back.
                try:
                    protected_app_ui.restore(name, previous_ui)
                except (OSError, ValueError) as ui_exc:
                    rollback_error += f"; UI script copy not restored: {ui_exc}"
                    logger.error("Failed to restore app %s's UI script copy", name, exc_info=True)
            return AppResult(
                ok=False,
                name=name,
                error=f"failed to update app files: {exc}{rollback_error}",
                record_written=record_written,
            )

        assert out_pin is not None and new_pin is not None  # bound by the swap above
        with contextlib.suppress(OSError):  # the live record is back; a stale stem is inert
            protected_app_state.write_update_stem(name, None)
        if _adoption is not None and _adoption.keep_old is not None:
            try:
                mkdirs_owner_only(_adoption.keep_old.parent)
                shutil.move(retired, _adoption.keep_old)
                _adoption.kept.append(str(_adoption.keep_old))
            except (OSError, shutil.Error):
                # A name the leftover sweep does not read. A failed rename leaves them
                # where they are, under the mark that keeps them.
                kept = retired.with_name(f".{name}-kept-{_adoption.keep_old.name}")
                try:
                    rename_with_retry(retired, kept)
                except OSError:
                    kept = retired
                _adoption.kept.append(str(kept))
                logger.warning(
                    "could not move the old files of %s to %s; they are in %s",
                    name,
                    _adoption.keep_old,
                    kept,
                    exc_info=True,
                )
            if _adoption.kept[-1] != str(retired):
                with contextlib.suppress(OSError):  # a stale mark is swept
                    _keep_mark(staging.parent, name, stem).unlink(missing_ok=True)
        else:
            _remove_tree(out_pin)
        _remove_tree(new_pin)
        protected_app_ui.discard(previous_ui)

    return finish_recorded(name, manifest.version, _finish)
