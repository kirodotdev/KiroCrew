"""Kiro Crew snapshot and restore — portable state management.

The command and API facade. ``snapshot`` and ``restore`` are implemented here, together
with the seam that prepares a redacted copy for an off-host upload. ``restore_main``
sequences extraction and the bundle-shape refusals, and writes their
``state_restore_rejected`` audits. The rules both commands apply live in owner modules and
are re-exported below, so every existing import keeps resolving. The owners read the
helpers, drivers and limits a test replaces through this module at call time
(:func:`kiro_crew.snapshot_components._facade`), so a patch of one of those names here
reaches the owners' call sites too. Every other name resolves in the owner that defines or
imports it, and a patch of it belongs on that owner.

* :mod:`kiro_crew.snapshot_components` -- the component table and the tree-root check
* :mod:`kiro_crew.snapshot_archive` -- staging and the bundle format: the pinned copy, the
  extraction filter, the archive bound and the manifest readers
* :mod:`kiro_crew.snapshot_restore` -- the bundle predicates, the content-soundness refusal,
  the destination guards, and the replace transaction with its rollback
* :mod:`kiro_crew.snapshot_merge` -- merge-mode algorithms
* :mod:`kiro_crew.snapshot_scratch` -- where a build or a restore holds its tree in the clear
* :mod:`kiro_crew.snapshot_build` -- building a bundle: the size estimate and the staging
  pass that writes ``MANIFEST.json`` and publishes the tarball
* :mod:`kiro_crew.snapshot_merge_driver` -- the ``--mode merge`` driver and the
  notification copy
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import shutil  # noqa: F401 - facade re-exports (tests patch snapshot.shutil)
import socket
import sys
import tarfile
from contextlib import ExitStack, closing  # noqa: F401 - facade re-exports
from contextvars import ContextVar
from dataclasses import dataclass  # noqa: F401 - facade re-exports
from datetime import datetime, timezone
from enum import Enum  # noqa: F401 - facade re-exports
from pathlib import Path, PurePosixPath, PureWindowsPath  # noqa: F401 - facade re-exports
from typing import TYPE_CHECKING, Any, Callable  # noqa: F401 - facade re-exports

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.jsonl_util import (  # noqa: F401 - facade re-exports
    RECORD_CAP,
    UndecodableRecord,
    UnreadableRecord,
    strict_raw_records,
)
from kiro_crew.member_memory_backup import (  # noqa: F401 - facade re-exports
    StoresInUse,
    hold_stores_for_read,
    hold_stores_for_replace,
)
from kiro_crew.memory_stores import (  # noqa: F401 - facade re-exports
    MEMBER_BACKUPS_DIR_NAME,
    MEMORY_STORES_DIR_NAME,
    UnknownMemoryStore,
    is_host_local_store_state,
    memory_store_namespace_lock,
    named_store_product_file,
)
from kiro_crew.snapshot_agent_config import (  # noqa: F401 - facade re-exports
    _AGENT_CONFIG_NAMES,
    _NOTE_NAMES,
    _agent_config_paths,
    _hold_back_agent_config,
    _hold_back_agent_config_in,
    _owned_by_whole_tree_component,
    _restored_workspace_trees,
)
from kiro_crew.snapshot_archive import (  # noqa: F401 - facade re-exports
    _CONTROL_CHARS,
    _DB_SIDECAR_GLOBS,
    _DB_SUFFIXES,
    _FIRST_EXPORT_VERSION_WITH_NAMED_STORES,
    _FIRST_VERSION_WITH_NAMED_STORES,
    _MANIFEST_READ_LIMIT,
    _MAX_ARCHIVE_BYTES,
    _MAX_ARCHIVE_MEMBERS,
    DB_COPIED,
    DB_NOT_A_DATABASE,
    DB_UNSAFE_SOURCE,
    EXPORT_MANIFEST_VERSION,
    MANIFEST_VERSION,
    MAX_ARCHIVE_GIB_CEILING,
    SKIP_DB_UNPINNED_SOURCE,
    SKIP_LINKED_TREE_ROOT,
    DatabaseCopyFailed,
    ManifestUnreadable,
    _ArchiveTooLarge,
    _bound_gib,
    _bundle_carries_named_stores,
    _bundle_lacks_all,
    _chain_is_link_free,
    _copy_database_consistently,
    _copytree_safe,
    _data_filter,
    _dir_flags_nofollow,
    _escape_one,
    _hold_reader_lock,
    _immutable_read_may_stand_in,
    _make_staging_copy_writable,
    _manifest_components,
    _print_manifest,
    _recorded_skips,
    _records_omission_of,
    _refuse_if_changed_since,
    _refuse_oversized_archive,
    _refuse_oversized_tree,
    _refuse_unsound_required_capture,
    _rejection_recording_filter,
    _report_skip,
    _restage_databases,
    _safe_name,
    _skips_in,
    _staging_ignore,
    _staging_is_pinned,
    _terminal_safe,
    archive_byte_bound,
)
from kiro_crew.snapshot_build import (  # noqa: F401 - facade re-exports
    _build_snapshot,
    _caller_name,
    _configured_named_workspace_trees,
    _estimate_selected_bytes,
    _fsize,
    _report_named_workspaces_left_out,
    _staged_trees,
)
from kiro_crew.snapshot_components import (  # noqa: F401 - facade re-exports
    _BOM_TOLERANT_JSON_OBJECTS,
    _CONFIG_SETTINGS_DOCUMENTS,
    _CORE_FILE_COMPONENTS,
    _DERIVED_INDEXES,
    _FLAT_DOCUMENT_VALIDATORS,
    _HOST_LOCAL_PATHS,
    _JSON_OBJECT_LISTS,
    _LINKABLE_TREE_ROOTS,
    _LOCKED_DOCUMENT_TREES,
    _MERGE_NEVER_INSTALLS_FILES,
    _NAMED_WORKSPACE_PREFIX,
    _NAMED_WORKSPACE_TREES,
    _OPT_IN_COMPONENTS,
    _REPLACE_ONLY_COMPONENTS,
    _STRICT_JSON_LISTS,
    _TREE_DOCUMENT_VALIDATORS,
    _WHOLE_TREE_COMPONENTS,
    COMPONENT_HELP,
    COMPONENT_JSON_LISTS,
    COMPONENT_JSON_OBJECTS,
    COMPONENT_TREES,
    COMPONENTS,
    CORE_FILES,
    CORE_FILES_FLAT,
    CRONS_ARCHIVE_FILE,
    CRONS_HOME_FILE,
    NAMED_WORKSPACES,
    NEVER_SNAPSHOT_FILES,
    PRODUCT_TREE_DATABASES,
    SECURITY_SENSITIVE_FILES,
    VALID_COMPONENTS,
    ArchiveCronsUnplaceable,
    ComponentRefused,
    ComponentSpec,
    Purpose,
    SecretPolicy,
    UnsafeComponentRoot,
    _facade,
    _is_host_local,
    _may_hold_host_local,
    _mc_dir,
    _never_ships,
    _tree_roots_replace_clears,
    _want,
    adopt_archive_crons_name,
    archive_member_path,
    component_trees,
    is_named_workspace_tree,
    is_product_tree_database,
    name_crons_for_archive,
    named_workspace_scope,
    resolve_components,
    safe_tree_root,
    set_named_workspace_trees,
)
from kiro_crew.snapshot_merge import (  # noqa: F401 - facade re-exports
    _MERGE_ALLOWED_TABLES,
    _NOTIFICATION_RECORD_CAP,
    _NOTIFICATION_SOURCE_CAP,
    _SAFE_IDENTIFIER_RE,
    _TELEMETRY_SALT_BYTES,
    _TERMINATORS,
    NotificationCopyUnsupported,
    _copy_locked,
    _copy_tree_no_overwrite,
    _core_file_not_installed,
    _cron_rewrite_in_place,
    _install_core_file_if_absent,
    _install_notifications,
    _merge_crons,
    _merge_memory,
    _merge_named_stores,
    _merge_notifications,
    _notification_key,
    _open_notification_file,
    _read_cron_store_once,
    _report_unmerged_databases,
    _serialise_with_notification_writes,
    _usable_cron_shape,
    _validate_identifier,
    _write_merged_crons,
)
from kiro_crew.snapshot_merge_driver import (  # noqa: F401 - facade re-exports
    _copy_notifications,
    _do_merge,
)
from kiro_crew.snapshot_order import newest_first
from kiro_crew.snapshot_restore import (  # noqa: F401 - facade re-exports
    NamedStoresInUse,
    RollbackIncomplete,
    SourceComponentUnsound,
    _allocate_rollback_dir,
    _backup_and_copy,
    _backup_tree_or_refuse,
    _clear_store_directories,
    _component_payload_absent,
    _components_absent_from_bundle,
    _db_sidecars,
    _discard_partial_rollback,
    _do_replace,
    _do_replace_mutations,
    _drop_derived_indexes_absent_from_bundle,
    _install_locked_document,
    _lock_down_restored,
    _refuse_corrupt_source_databases,
    _refuse_dropped_entries,
    _refuse_unless_json_list,
    _refuse_unless_json_object,
    _refuse_unless_sound,
    _refuse_unless_valid_tree_document,
    _refuse_unsafe_destination_roots,
    _remove_locked_document,
    _restore_everything_from_rollback,
    _restore_locked_document,
    _rmtree_or_raise,
    _save_locked_document_to,
    _trees_absent_from_bundle,
    host_local_installable,
)
from kiro_crew.snapshot_restore_files import (  # noqa: F401 - facade re-exports
    _OWNER_ONLY_SETTINGS_FILES,
    _endorse_restored,
    _read_at,
    _restore_files_at,
)

if TYPE_CHECKING:
    from kiro_crew import snapshot_redact

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.snapshot_scratch import scratch_tree

#: What an install runs at its last point before the first live write. ``restore_main``
#: sets it to the pause of the jobs that run restored scripts, so a refusal raised before
#: that point leaves every job as it was.
_before_install: ContextVar[Callable[[], None] | None] = ContextVar(
    "snapshot_before_install", default=None
)


class ScriptJobPauseFailed(Exception):
    """A job that runs a restored script could not be paused, so nothing is installed."""


def _run_before_install() -> None:
    """Called by both install paths right before their first live write."""
    hook = _before_install.get()
    if hook is not None:
        hook()


# The import-time port the restore guard probes as a floor beside the port the client
# port chain resolves at call time, and alone when that chain cannot be consulted (see
# ``_gateway_probe_ports``).
try:
    from kiro_crew.config.loader import DASHBOARD_PORT as _DASHBOARD_PORT
except Exception:  # pragma: no cover - optional during early/standalone import
    _DASHBOARD_PORT = int(os.environ.get("KIROCREW_PORT", 5476))


def _redactor() -> Any:
    """The outbound redaction pass, imported on first use.

    `snapshot` is on the gateway's boot path, so importing the redaction code here would
    put it there too -- and a gateway never redacts anything. Resolved when a command that
    actually prepares an outbound copy asks for it, so `kirocrew gateway` reaches
    readiness without loading it. A ratchet compares the boot module set against the base
    branch's.
    """
    return importlib.import_module("kiro_crew.snapshot_redact")


def _default_snapshot_dir() -> str:
    """Return snapshot directory from config, falling back to <config_dir>/snapshots."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        d = KiroCrewConfig.load().snapshot_dir
        if d:
            return str(Path(d).expanduser())
    except Exception:
        pass
    try:
        from kiro_crew.config.paths import config_dir

        return str(config_dir() / "snapshots")
    except Exception:
        return str(Path.home() / ".kiro" / "crew" / "snapshots")


def _audit(event_type: str, resources: str) -> None:
    """Emit a SEL audit event for snapshot/restore operations."""
    try:
        from kiro_crew.sel import SecurityEvent, sel

        sel().log(
            SecurityEvent(
                event_id=os.urandom(8).hex(),
                timestamp=datetime.now(timezone.utc).isoformat(),
                event_type=event_type,
                caller_identity=_caller_name(),
                agent="kirocrew",
                source="cli",
                operation=event_type,
                outcome="completed",
                resources=resources,
            )
        )
    except Exception as e:
        logging.getLogger(__name__).warning("SEL audit event '%s' failed: %s", event_type, e)


def _list_components() -> None:
    print("Available components:")
    for k, v in COMPONENT_HELP.items():
        print(f"  {k:16s} {v}")
    print("\nCombine with commas: --components memory,crons,skills")


def _warn_if_transcripts_left_behind(mc: Path, components: list[str] | None) -> None:
    """Say so when config is restored: no component carries the chats themselves.

    The dashboard lists chats from the ``sessions/*.jsonl`` files, not from
    ``session_map.json`` (that is the kiro-cli resume map), and no component
    carries ``sessions/``.
    """
    if not _want(components, "config"):
        return
    print(
        "⚠️  WARNING: chat history is not included in this restore. No component carries "
        f"sessions/ (the dashboard's chats), so {mc / 'sessions'} is left as it is and chats "
        "from the source machine will not appear."
    )


def _report_unredacted_upload() -> None:
    """Say plainly what an operator gets by turning redaction off."""
    print(
        "⚠️  Redaction is DISABLED by the switch in your backup directory, so this upload "
        "carries credential material in plaintext."
    )
    print(
        "   That is what makes the off-host copy restore complete. The bucket was "
        "verified private at setup and every write asserts your account owns it, but "
        "anyone who can read the bucket can read your credentials — treat it as secret."
    )


def _report_unresolved_payload(selected: list[str], *, uploading: bool = True) -> None:
    """Name the components in this bundle that carry uncertified credential material.

    A backup is NOT redacted, and that is deliberate: it goes to a destination the
    operator provisioned in their own account, and stripping a credential out of a backup
    produces an archive that cannot restore a working install — the token is part of the
    state being protected. The `SHARE` purpose is where content leaves the operator's
    control, and it refuses every component today precisely because no component has been
    certified safe to hand to someone else.

    What that reasoning does NOT cover is an operator who does not know what is in the
    bundle. A backup with no `--components` stages everything, which includes the config
    file holding a bot token in plaintext. So the bundle's credential-bearing contents are
    named on the way out. The operator keeps the un-redacted backup they need, and learns
    what they are sending without having to read the component table to find out.
    """
    riding = [name for name in selected if COMPONENTS[name].policy is SecretPolicy.UNRESOLVED]
    if not riding:
        return
    print(f"ℹ️  Riding this bundle, uncertified for sharing: {', '.join(sorted(riding))}.")
    if not uploading:
        # A local bundle: no off-host copy follows, so there is no "below" to point to.
        print(
            "   `config` carries credentials in plaintext at rest, and so does this "
            "bundle. Treat it as secret, and narrow it with --components if you do not "
            "need all of it."
        )
        return
    print(
        "   `config` carries credentials in plaintext at rest. Whether the copy that "
        "leaves this host still does is reported below; the bundle on local disk always "
        "does, so treat it as secret and narrow it with --components if you do not need "
        "all of it."
    )


class RedactionFailed(RuntimeError):
    """Redaction could not be completed, so there is nothing safe to upload.

    A `RuntimeError` on purpose, and not narrowable back to `Exception`. The off-host
    caller is the AWS Control app's backup route, whose error contract is already
    `AWSError -> aws_failed` and `RuntimeError -> backup_failed`; as a plain `Exception`
    this refusal escaped both and surfaced as an HTTP 500 with no machine-readable code, so
    an operator saw a crash where the product had actually made a correct safety decision.
    Verified before widening that nothing on the snapshot, redaction or app-backup path
    catches `RuntimeError`, so this cannot be swallowed into "send it unredacted" -- which
    would be far worse than the 500 it replaces.
    """


def _redacted_upload_copy(
    outfile: Path, workdir: Path
) -> "tuple[Path, snapshot_redact.RedactionReport] | None":
    """Build a redacted archive to upload in place of *outfile*.

    Returns ``None`` only when redaction is deliberately DISABLED by config — the one case
    where sending the original is the intended behaviour. Every failure raises
    `RedactionFailed` instead, because "could not redact" must never fall through to
    "upload it unredacted": that would turn a broken bundle into a credential leak.

    The local bundle is never touched. It sits on the machine that already holds these
    secrets, so redacting it would destroy the only copy that restores complete and buy
    nothing — the boundary worth defending is the one the upload crosses.
    """
    try:
        redact = _redactor().outbound_redaction_enabled()
    except _redactor().RedactionSwitchUnreadable as e:
        # The operator wrote this file on purpose and we cannot tell which way. Neither
        # silent answer is honest -- off ignores a request to scrub, on rewrites files they
        # may not have meant to touch -- so refuse the UPLOAD and name the file. The local
        # bundle is already written and is unaffected.
        raise RedactionFailed(
            f"{e}.\n"
            "   Refusing to upload rather than guess whether your files should be "
            "rewritten. Fix the file (or delete it to leave redaction off), then re-run."
        ) from e
    if not redact:
        return None
    try:
        return redacted_bundle_copy(outfile, workdir)
    except RedactionFailed as e:
        advice = _upload_advice(e.__cause__)
        if not advice:
            raise
        raise RedactionFailed(f"{e}{advice}") from e.__cause__


def _upload_advice(cause: BaseException | None) -> str:
    """What the operator can do about a refused UPLOAD, by the redaction's own reason.

    The advice names the upload's own controls (``--components``, the backup directory's
    redaction switch), so it is added here and not in :func:`redacted_bundle_copy`, whose
    other caller (an app's export, which always redacts) offers neither.
    """
    if isinstance(cause, _redactor().PayloadDatabaseUnprovable):
        return (
            ". It was NOT removed — uploading the remainder would report success and "
            "restore nothing. Your local snapshot is complete and unaffected. Re-run "
            "`kirocrew snapshot` once the database is readable, or turn the switch off in "
            "your backup directory to upload the bundle complete and unredacted"
        )
    if isinstance(cause, _redactor().OpaqueFilesPresent):
        return (
            ". They were NOT removed — a restore that silently lacks your own files is "
            "worse than an upload that stops. Narrow the selection with --components, or "
            "turn redaction off in your backup directory to upload the bundle complete and "
            "unredacted"
        )
    return ""


def redacted_bundle_copy(
    outfile: Path, workdir: Path, *, for_app: bool = False
) -> "tuple[Path, snapshot_redact.RedactionReport]":
    """A redacted copy of the bundle *outfile*, built inside *workdir*, and its report.

    Always redacts, whatever the operator's upload switch says: a caller that hands the
    copy to an app's own folder (``apps/host_exports_sdk.py``) redacts every time.
    Raises `RedactionFailed` when the pass cannot complete, naming what could not be
    shown clean and no remedy: each caller has its own (:func:`_upload_advice`).
    *workdir* must be a directory the caller controls and removes. *for_app* marks a copy
    bound for an app's own folder: the pass then also runs the active credential policy,
    a loaded companion's patterns included (``snapshot_redact.for_app_policy``).
    """
    stage = workdir / "redacted"
    try:
        with tarfile.open(outfile) as tf:
            _refuse_oversized_archive(tf)
            try:
                tf.extractall(path=str(stage), filter=_data_filter)  # nosec B202
            except TypeError:
                # Python < 3.11.4 has no `filter` parameter, so the same manual member
                # screen the restore path uses applies here. Without it the keyword is an
                # uncaught TypeError -- not caught by the clause below, which lists only
                # archive and I/O failures -- so the off-host path crashed on those
                # interpreters while the local snapshot had already been written.
                members = [m for m in tf.getmembers() if _data_filter(m) is not None]
                tf.extractall(path=str(stage), members=members)  # nosec B202
    except (tarfile.TarError, OSError, EOFError, _ArchiveTooLarge) as e:
        raise RedactionFailed(f"could not read the bundle back to redact it ({e})") from e
    roots = [d for d in stage.iterdir() if d.is_dir()] if stage.is_dir() else []
    if len(roots) != 1:
        raise RedactionFailed(f"expected one bundle root to redact, found {len(roots)}")

    try:
        with _redactor().for_app_policy(for_app):
            report = _redactor().redact_bundle_for_egress(roots[0])
    except _redactor().PayloadDatabaseUnprovable as e:
        shown = ", ".join(_safe_name(x) for x in sorted(e.details))
        raise RedactionFailed(
            f"the database this backup exists to carry cannot be shown free of "
            f"credentials: {shown}"
        ) from e
    except _redactor().OpaqueFilesPresent as e:
        shown = ", ".join(_safe_name(p) for p in sorted(e.paths)[:10])
        more = "" if len(e.paths) <= 10 else f" (+{len(e.paths) - 10} more)"
        raise RedactionFailed(
            f"{len(e.paths)} file(s) are not text, so they cannot be shown free of "
            f"credentials: {shown}{more}"
        ) from e
    except (OSError, ValueError) as e:
        # Any failure inside the pass means the copy cannot be proven clean. Letting it
        # out as a traceback would be indistinguishable from a crash, and the branch that
        # decides what to upload would never run — so it becomes a refusal like the rest.
        raise RedactionFailed(f"the redaction pass failed ({e})") from e
    redacted = workdir / f"{outfile.stem}.redacted.tar.gz"
    try:
        with tarfile.open(redacted, "w:gz") as tf:
            tf.add(str(roots[0]), arcname=roots[0].name)
        # The workdir is locked to the owner before any child is created (see the caller),
        # and this archive is STREAMED -- routing it through atomic_write would mean holding
        # a multi-gigabyte bundle in memory to pass as `content`. So this is the re-assert,
        # not the protection.
        rd = str(redacted)
        platform_compat.restrict_to_owner(rd)  # lockdown-ok: re-assert, owner-only workdir
    except OSError as e:
        raise RedactionFailed(f"could not write the redacted archive ({e})") from e
    return redacted, report


def _report_redaction(report: "snapshot_redact.RedactionReport") -> None:
    """Say what left the host in what state, per path, so it can be judged not trusted.

    Every path here is BUNDLE-DERIVED -- a workspace filename the operator (or anything
    writing to their home) chose, or an archive member name. Printing one raw lets it
    repaint the very report the operator is reading to decide whether to trust the upload,
    so each goes through `_safe_name` at this single point rather than at each `print`.
    """
    print(f"🛡️  Redacted the outbound copy ({report.total} replacement(s)).")
    for rel, n in sorted(report.replacements.items()):
        print(f"     {_safe_name(rel)}: {n}")
    if report.dropped:
        shown = ", ".join(_safe_name(d) for d in sorted(report.dropped))
        print(f"     dropped entirely: {shown}")
    if report.skipped_unreadable:
        shown = ", ".join(_safe_name(s) for s in sorted(report.skipped_unreadable))
        print(f"     could not be proven clean, so removed: {shown}")
    print(
        "     The LOCAL archive is unredacted and still restores complete. Restoring the "
        "off-host copy gives you working memory with inert credentials — re-enter them."
    )


def prepare_redacted_copy(outfile: Path, workdir: Path, selected: list[str]) -> Path | None:
    """Produce a redacted copy of *outfile* for a caller that is about to send it off-host.

    Returns the redacted archive's path, or ``None`` when the operator has not opted in --
    in which case the caller sends *outfile* itself. Raises `RedactionFailed` when the
    pass cannot complete, because "could not redact" must never fall through to "send it
    unredacted".

    This is the seam the off-host path consumes. It deliberately knows nothing about a
    destination: the bucket, its hardening, the consent grant and the transport all belong
    to the AWS Control app, which owns one drive bucket per account and routes every call
    through the deploy engine's `run_aws` chokepoint. What is left here is the one thing
    that app does not do -- rewriting the bytes that leave -- and it is kept here because
    it is the snapshot format's own business, not the transport's.

    *workdir* must be a directory the caller controls and removes; the redacted copy is
    written inside it. The LOCAL bundle is never touched: it sits on the machine that
    already holds these secrets, so redacting it would destroy the only copy that restores
    complete and buy nothing.
    """
    _report_unresolved_payload(selected)
    prepared = _redacted_upload_copy(outfile, workdir)
    if prepared is None:
        _report_unredacted_upload()
        return None
    payload, report = prepared
    _report_redaction(report)
    return payload


# ── Snapshot ──────────────────────────────────────────────────────────────────


def _report_redacted_bundle(snap: Path) -> None:
    """Tell the operator up front that this bundle's credentials are inert.

    A redacted bundle is structurally sound — the databases open, the JSON parses, the
    trees are complete — so nothing downstream refuses it, and that is deliberate. What it
    is NOT is a bundle you can restore and walk away from: the fields that authenticate
    have been replaced. Saying so here is the difference between an operator who re-enters
    a token and one who spends an evening debugging a bot that will never connect.
    """
    mf = snap / "MANIFEST.json"
    if not mf.is_file():
        return
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    info = data.get("redaction") if isinstance(data, dict) else None
    if not isinstance(info, dict) or not info.get("redacted"):
        return

    print("🛡️  This bundle was REDACTED before it left its host.")
    reps = info.get("replacements")
    if isinstance(reps, dict) and reps:
        total = sum(v for v in reps.values() if isinstance(v, int))
        print(f"   {total} value(s) were replaced across {len(reps)} path(s):")
        for rel, n in sorted(reps.items())[:12]:
            # BOTH halves come out of a manifest this host did not write, so both are
            # escaped. Filtering non-integers while SUMMING does not make the count safe
            # to PRINT: a crafted value here is what repaints the report the operator is
            # reading to decide whether the upload can be trusted.
            print(f"     {_safe_name(rel)}: {_safe_name(str(n))}")
    dropped = info.get("dropped")
    if isinstance(dropped, list) and dropped:
        print(
            "   Left out entirely: " + ", ".join(_safe_name(d) for d in sorted(map(str, dropped)))
        )
    rebuild = info.get("indexes_needing_rebuild")
    if isinstance(rebuild, list) and rebuild:
        print(
            "   Search index(es) absent and will need rebuilding: "
            + ", ".join(_safe_name(d) for d in sorted(map(str, rebuild)))
        )
    print(
        "   Your memory and settings restore normally; anything that AUTHENTICATES does "
        "not. Re-enter those credentials after restoring."
    )


#: Exit status of `kirocrew snapshot --strict` when the bundle was written but omits
#: entries it was asked to carry. Distinct from 1 (no usable bundle) so a caller can
#: tell "written but incomplete" apart from "failed". Without `--strict` such a run
#: still exits 0, because existing callers treat any non-zero exit as a failed backup.
EXIT_INCOMPLETE = 3

_MAX_ARCHIVE_GIB_HELP = (
    "Set the bound on a bundle's uncompressed content in GiB (default 4, at most "
    f"{MAX_ARCHIVE_GIB_CEILING}) for this run only. A bundle written past the default "
    "restores with a --max-archive-gib at least as large on restore."
)


def _archive_bound_from_args(args: argparse.Namespace) -> int | None:
    """The byte bound this run enforces, or ``None`` after printing why the flag is refused.

    One validator for both commands, so `snapshot` can never write a bound `restore`
    would not accept. An absent flag is the default bound, never an error.
    """
    gib = getattr(args, "max_archive_gib", None)
    if gib is not None and not 1 <= gib <= MAX_ARCHIVE_GIB_CEILING:
        print(f"❌ --max-archive-gib must be between 1 and {MAX_ARCHIVE_GIB_CEILING}, got: {gib}")
        return None
    return archive_byte_bound(gib)


def snapshot_main(
    argv: list[str] | None = None,
    *,
    parsed: argparse.Namespace | None = None,
    scratch_dir: Path | None = None,
) -> int:
    """Build a snapshot bundle; the exit code is the command's.

    *scratch_dir* is ``_build_snapshot``'s: the existing directory the unredacted staging
    tree is made in, by default one of its own under the masked staging root
    (``snapshot_scratch.scratch_tree``).
    """
    if parsed is None:
        p = argparse.ArgumentParser(
            prog="kirocrew-snapshot",
            description="Create a portable .tar.gz snapshot of Kiro Crew state.",
        )
        p.add_argument("output_dir", nargs="?", default=_default_snapshot_dir())
        p.add_argument("--keep", type=int, default=7)
        p.add_argument("--list", action="store_true", dest="list_snapshots")
        p.add_argument(
            "--allow-unpinned-staging",
            action="store_true",
            dest="allow_unpinned",
            help=(
                "Stage by path name on a platform that cannot open a directory "
                "relative to a descriptor. Without this the snapshot is refused there "
                "rather than taken with a traversal an ancestor swap could redirect. "
                "The archive's MANIFEST.json records that it was staged unpinned."
            ),
        )
        p.add_argument("--components", default=None)
        p.add_argument("--purpose", default=Purpose.BACKUP.value)
        p.add_argument(
            "--strict",
            action="store_true",
            help=(
                "Exit 3 instead of 0 when the bundle was written but omits entries it "
                "was asked to carry (see MANIFEST.json 'skipped'). The bundle is kept."
            ),
        )
        p.add_argument("--to", default=None, help=argparse.SUPPRESS)
        p.add_argument(
            "--max-archive-gib",
            type=int,
            default=None,
            dest="max_archive_gib",
            help=_MAX_ARCHIVE_GIB_HELP,
        )
        parsed = p.parse_args(argv)
    args = parsed
    allow_unpinned = bool(getattr(args, "allow_unpinned", False))

    if args.keep <= 0:
        print(f"❌ --keep value must be a positive integer, got: {args.keep}")
        return 1
    archive_bound = _archive_bound_from_args(args)
    if archive_bound is None:
        return 1

    # The off-host destination is the AWS Control app's, so any `--to` is refused. Kept
    # as an explicit refusal rather than dropped, because silently accepting
    # `--to s3://…` would write the bundle into a local directory named `s3:`.
    if getattr(args, "to", None):
        print(
            f"❌ --to is no longer accepted (you passed {args.to!r}).\n"
            f"   This command writes a local bundle. To keep a copy off-host, open the\n"
            f"   AWS Control app's Backup section, which owns the bucket and the push."
        )
        return 1

    # `list` and `ls` read as the listing verb (`kirocrew snapshot list`), but the
    # optional positional takes any word as the output directory, so they silently
    # wrote a full bundle into `./list/` and pruned it. Refused unless they name a
    # directory that already exists, which is the only case the user could mean it.
    output_dir = getattr(args, "output_dir", None)
    if output_dir in ("list", "ls") and not Path(output_dir).is_dir():
        print(
            f"❌ {output_dir!r} is not a snapshot directory, and no snapshot was taken.\n"
            f"   Did you mean `kirocrew snapshot --list`? To write into a directory\n"
            f"   named {output_dir!r}, create it first or pass ./{output_dir}/."
        )
        return 1

    out = Path(output_dir or _default_snapshot_dir())

    if args.list_snapshots:
        if not out.is_dir():
            print(f"No snapshots found in {out}")
            return 0
        snaps = newest_first(list(out.glob("kirocrew-snapshot-*.tar.gz")))
        for s in snaps:
            print(s)
        if not snaps:
            print(f"No snapshots found in {out}")
        return 0

    mc = _mc_dir()
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # Resolve the seam before doing any work: a refusal here must cost nothing and
    # must not leave a half-written bundle behind.
    try:
        purpose = Purpose(getattr(args, "purpose", None) or Purpose.BACKUP.value)
    except ValueError:
        print(
            f"❌ Unknown --purpose: {args.purpose} "
            f"(known: {', '.join(p.value for p in Purpose)})"
        )
        return 1
    supplied = getattr(args, "components", None)
    requested = [c.strip() for c in supplied.split(",") if c.strip()] if supplied else None
    if supplied and not requested:
        # `--components ,` parses to no names. Treating that as "no selection" is the
        # dangerous reading: it would produce a bundle carrying nothing but a manifest,
        # report success, and then `--keep` would count that empty bundle as the newest
        # backup and prune a real one. An explicit flag that names nothing is a mistake
        # in the invocation, so it fails before anything is written.
        print(
            f"❌ --components was given as {supplied!r}, which names no components.\n"
            "   Refusing rather than writing an empty bundle that retention would "
            "count as a backup.\n"
        )
        _list_components()
        return 1
    try:
        selected = resolve_components(requested, purpose)
    except ComponentRefused as e:
        print(f"❌ {e}")
        return 1

    # A SELECTIVE bundle gets a root directory name that released restores refuse. They
    # ignore the component map and move every live core file (`sel_hmac.key` included)
    # aside before checking the archive, but they exit with "Invalid snapshot format"
    # when the root does not start with `kirocrew-snapshot-`.
    # The TARBALL keeps the familiar name so `--list`, pruning and `--keep` still glob it.
    # Filled by the staging pass below, and read by the retention guard after it.
    omissions: list[dict[str, str]] = []
    # Complete means every default component; an opt-in one added on top keeps it complete.
    complete = {c for c in COMPONENTS if c not in _OPT_IN_COMPONENTS} <= set(selected)
    name = f"kirocrew-snapshot-{ts}"
    root_name = name if complete else f"kirocrew-partial-{ts}"

    # Pre-flight size estimate, over what this run will actually stage.
    if mc.is_dir():
        total_bytes, unreadable = _estimate_selected_bytes(mc, selected)
        total_mb = total_bytes / (1024 * 1024)
        if total_mb > 500:
            print(f"⚠️  {mc} is {total_mb:.0f} MB — snapshot may be large and slow")
        if unreadable:
            # stderr, and a count: stdout carries the bundle path, and the staging pass
            # names each entry in MANIFEST.json.
            print(
                f"⚠️  skipped {unreadable} unreadable entr"
                f"{'y' if unreadable == 1 else 'ies'} while estimating the size",
                file=sys.stderr,
            )

    # NO pre-staging WAL checkpoint: it needs a write open, and SQLite re-resolves the name,
    # so a swap after any check would truncate another database's log. The backup API
    # already copies WAL-resident rows, so every database stays `mode=ro`.

    try:
        outfile = _build_snapshot(
            mc,
            out,
            name,
            selected=selected,
            purpose=purpose,
            root_name=root_name,
            allow_unpinned=allow_unpinned,
            skipped_out=omissions,
            max_archive_bytes=archive_bound,
            scratch_dir=scratch_dir,
        )
    except _ArchiveTooLarge as e:
        # Refused while staging, before any tarball existed: nothing is published under
        # the name retention and restore look for, and nothing is pruned.
        _audit("snapshot_rejected", f"reason=archive_too_large detail={e}")
        print(f"❌ {e}.")
        if e.kind == "entries":
            # The entry-count bound is fixed, so the override would refuse the same way.
            print(
                "   No bundle was written and nothing was pruned. Leave a component out "
                "with --components."
            )
        else:
            print(
                "   No bundle was written and nothing was pruned. Leave a component out with "
                "--components, or pass --max-archive-gib N here and at least N to "
                "`kirocrew restore`."
            )
        return 1
    except pinned_fs.PinnedPathRefusal as exc:
        # A refusal is a decision this command made on purpose. A traceback would
        # read like a crash and bury the sentence saying what to do about it.
        #
        # It is also a PERMISSION decision, so it belongs in the SEL log next to
        # `state_restore_rejected`. Without the audit, the one outcome a reviewer would
        # most want a record of -- staging declined on an unsupported platform -- would
        # leave no trace.
        _audit("snapshot_rejected", f"reason=unpinnable_staging detail={exc}")
        print(f"❌ {exc}")
        return 1
    except UnsafeComponentRoot as e:
        # Raised before the archive was published, so this is a clean refusal rather than
        # a crash. Reported as one, for the same reason as the refusal above.
        _audit("snapshot_rejected", f"reason=unsafe_component_root detail={e}")
        print(f"❌ {e}")
        return 1
    except DatabaseCopyFailed as e:
        # A database that could not be copied consistently means the bundle would restore
        # incomplete memory. Refusing is the only honest answer: a bundle reported as
        # created is a bundle the operator will rely on.
        _audit("snapshot_rejected", f"reason=database_copy_failed detail={e}")
        print(f"❌ {e}")
        print("   No bundle was written. Stop the gateway and re-run.")
        return 1
    except UnknownMemoryStore as e:
        # A memory store refused the read, most often through its locks: one is redirected
        # or not a private regular file, or the stores changed while they were read without
        # the namespace lock. The detail names the cause. Raised before the archive was
        # published, so it is a refusal and reads as one.
        _audit("snapshot_rejected", f"reason=memory_store_refused detail={e}")
        print(f"❌ {e}")
        print("   No bundle was written.")
        return 1
    except PermissionError as e:
        # EACCES or EPERM on a directory the run must open: an ancestor of the data home
        # that grants search but not read, a sandbox rule, a file a component declares.
        # The pinned walk cannot work around it, so it ends the run as a refusal with
        # its audit entry, never as a traceback. Tolerated entries inside a tree never
        # reach here; staging records those in MANIFEST.json instead.
        _audit("snapshot_rejected", f"reason=permission_denied detail={e}")
        print(f"❌ No snapshot was written: permission denied on {_safe_name(e.filename, str(e))}.")
        print(
            f"   This user must be able to open every directory on the way to the data "
            f"home ({_safe_name(mc)}) and to write to {_safe_name(out)}. Nothing was pruned."
        )
        return 1

    sz = outfile.stat().st_size
    human = f"{sz // 1024}K" if sz < 1024 * 1024 else f"{sz / 1024 / 1024:.1f}M"

    # The bound belongs at CREATION, not only on the paths that move a bundle around. A
    # bundle past it cannot be restored by this tool, so reporting success would promise a
    # backup that does not exist -- and the prune below would then delete older bundles that
    # DO restore in favour of one that never will. Checked before both. The staged tree was
    # already held to the same bound, so this read-back is the backstop for an archive
    # whose headers disagree with what was staged.
    try:
        with tarfile.open(outfile) as probe:
            _refuse_oversized_archive(probe, max_bytes=archive_bound)
    except _ArchiveTooLarge as e:
        print(f"❌ {e}.")
        print(
            f"   The archive is written at {outfile}, and nothing was pruned -- but this "
            "tool cannot restore it. Narrow it with --components, then delete this one."
        )
        _audit("snapshot_rejected", f"{outfile} ({human}): {e}")
        return 1
    except (tarfile.TarError, OSError, EOFError) as e:
        print(f"❌ The archive just written could not be read back ({e}).")
        print(f"   Left in place at {outfile}; nothing was pruned.")
        _audit("snapshot_rejected", f"{outfile} ({human}): unreadable: {e}")
        return 1

    print(f"✅ Snapshot created: {outfile} ({human})")
    # The bundle on local disk is not redacted either, so it gets the same notice as
    # the copy that leaves the host: which components carry credential material.
    _report_unresolved_payload(selected, uploading=False)
    _report_named_workspaces_left_out(mc, selected)

    _audit("snapshot_created", f"{outfile} ({human})")

    # Prune. --keep is a promise about local disk, so retention runs after every
    # successful bundle unless the omission guard below holds it: a daily backup must
    # not turn into an unbounded pile of bundles -- the disk fills, and then the
    # snapshot that would have worked cannot be written either.
    # Newest by the stamp in the name, not the mtime: a bundle copied back in
    # from off-host storage is not newer than the one this run just wrote. That
    # bundle holds the first slot whatever the others say, so a clock set back
    # after a future-stamped run cannot prune it either.
    others = [p for p in out.glob("kirocrew-snapshot-*.tar.gz") if p.name != outfile.name]
    snaps = [outfile, *newest_first(others)]
    # A run that could not carry something it was asked to does not prune by age alone:
    # with `--keep 1` an incomplete bundle would delete the last complete one. An older
    # bundle is pruned only when its manifest is readable with a skipped list and it
    # holds no regular file at or under any path this run omitted. A skip record alone
    # does not prove absence: a database can still ride as a byte copy. The member check
    # lets a schedule that can never carry a path (a sandboxed cron) keep its count.
    # Every other older bundle is kept, and goes away on the next complete run.
    # Asked as a CLASS via `pinned_fs.omits_wanted_data`, never by listing reason codes,
    # so a new reason counts as incomplete by default.
    omitted = [s for s in omissions if pinned_fs.omits_wanted_data(s["reason"])]
    # Older bundles name the cron store as an archive does, not as the data home does.
    omitted_paths = [archive_member_path(str(s["path"])) for s in omitted]
    held: list[Path] = []
    for old in snaps[args.keep :]:
        if omitted and not _bundle_lacks_all(old, omitted_paths):
            held.append(old)
            continue
        old.unlink()
        print(f"🗑  Pruned: {_safe_name(old.name)}")
    if held:
        reasons = ", ".join(sorted({str(s["reason"]) for s in omitted}))
        print(
            f"⚠️  Not pruning {len(held)} older bundle{'' if len(held) == 1 else 's'}: this "
            f"bundle omits {len(omitted)} entr{'y' if len(omitted) == 1 else 'ies'} it was "
            f"asked to carry ({reasons}; see MANIFEST.json), which "
            f"{'that one' if len(held) == 1 else 'those'} may still hold, so a complete "
            "bundle is not replaced by an incomplete one: "
            + ", ".join(_safe_name(p.name) for p in held)
        )

    remaining = len(list(out.glob("kirocrew-snapshot-*.tar.gz")))
    print(f"📦 Snapshots in {out}: {remaining} (keep={args.keep})")
    # Opt-in only. The same predicate that held the prune decides the exit, so a caller
    # never has to re-classify `skipped` reasons itself.
    if omitted and getattr(args, "strict", False):
        print(f"⚠️  --strict: exiting {EXIT_INCOMPLETE} because this bundle is incomplete.")
        return EXIT_INCOMPLETE
    return 0


# ── Restore ───────────────────────────────────────────────────────────────────


#: The ``source`` :func:`_gateway_probe_port` reports when the client chain could not
#: answer and the guard probes the import-time port instead.
_PROBE_PORT_FALLBACK_SOURCE = "import-time default"

#: The ``source`` the guard's debug line names for its second probe: the import-time
#: port, probed as a floor whenever the chain resolved a different one (see
#: :func:`_gateway_probe_ports`).
_PROBE_PORT_FLOOR_SOURCE = "import-time default floor"


def _gateway_probe_port() -> tuple[int, str]:
    """The loopback port the client chain names for the restore guard, and the step that named it.

    Resolved at call time through the chain every client command uses
    (``kiro_crew.port_resolution``: ``KIROCREW_PORT``, ``KIROCREW_BOUND_PORT``, the
    port written in ``dashboard.url``, on POSIX the verified run marker, then the
    default), so a gateway on a configured port is found without the user also
    exporting ``KIROCREW_PORT``. The chain fails soft by design (an unreadable config or marker
    falls through to the next step), so an exception out of it is unexpected; the
    guard protects a restore and must not crash it, and must not answer "not
    running" without probing anything, so it then probes :data:`_DASHBOARD_PORT`, the
    import-time port, which is what the guard probes when the chain is unavailable.
    """
    try:
        from kiro_crew import port_resolution

        return port_resolution.resolve_client_port_src(None)
    except Exception as e:
        logging.getLogger(__name__).warning(
            "Could not resolve the gateway port (%s); the restore guard probes port %d",
            e,
            _DASHBOARD_PORT,
        )
        return _DASHBOARD_PORT, _PROBE_PORT_FALLBACK_SOURCE


def _gateway_probe_ports() -> list[tuple[int, str]]:
    """Every loopback port the restore guard probes, each with the step that named it.

    The port the client chain resolves comes first (:func:`_gateway_probe_port`). Then,
    when that port differs from :data:`_DASHBOARD_PORT`, the import-time port follows as
    a floor: before the guard resolved anything it probed that port and nothing else, so
    keeping it in the list means the guard refuses in every case it refused before.
    Without the floor, a ``dashboard.url`` that names one port while this home's gateway
    still listens on the default one (started with ``--port``, or the config changed and
    the gateway never restarted) would let a restore run under a live gateway. When the
    two ports are the same, as they are whenever the chain fell through to its default or
    the chain itself failed, the port is probed once.
    """
    port, source = _gateway_probe_port()
    ports = [(port, source)]
    if port != _DASHBOARD_PORT:
        ports.append((_DASHBOARD_PORT, _PROBE_PORT_FLOOR_SOURCE))
    return ports


def _is_gateway_running() -> bool:
    """Check if the Kiro Crew gateway is listening on its dashboard port.

    Probes every port :func:`_gateway_probe_ports` names and answers True as soon as one
    accepts the connection; a refused connect on each of them reads as not running.
    """
    # Deterministic override (used by tests / scripted restores) — avoids a real
    # socket probe whose result is environment-dependent.
    override = os.environ.get("KIROCREW_ASSUME_GATEWAY_RUNNING")
    if override is not None:
        return override.strip().lower() not in ("", "0", "false", "no")
    for port, source in _gateway_probe_ports():
        logging.getLogger(__name__).debug("restore guard probes 127.0.0.1:%d (%s)", port, source)
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            continue
    return False


def _hold_back_executables(
    snap: Path, mc: Path, components: list[str] | None, mode: str
) -> dict[str, list[str]]:
    """Switch off, in the staged bundle, every cron and hook that would run a command.

    Uses the dashboard import's own helpers, so both ways in apply one rule: a
    command or script cron is restored paused (a command failing the ``cron_add``
    vet is dropped), and a script hook is restored disabled. Message-only crons and
    skill-only hooks run nothing and are left as they are. Returns the names, for
    :func:`_report_held_back`, keyed ``dropped`` / ``paused`` / ``unrunnable`` /
    ``hooks``, plus ``kept_crons``: the names a merge's destination already has.
    """
    # Imported here: the portability family imports this module at load time.
    from kiro_crew import portability

    _disable_imported_script_hooks = portability._disable_imported_script_hooks
    _sanitize_imported_crons = portability._sanitize_imported_crons

    held: dict[str, list[str]] = {
        "dropped": [],
        "paused": [],
        "unrunnable": [],
        "hooks": [],
        "kept_crons": [],
        "script_files": [],
        "script_paused": [],
        "script_pause_failed": [],
        "live_store_replaced": [],
    }
    if mode == "replace" and _want(components, "crons") and (snap / "crons.json").is_file():
        # Replace swaps the live cron store for the bundle's, so none of its jobs survive.
        held["live_store_replaced"] = ["crons.json"]
    if _want(components, "cron-scripts"):
        # The live jobs that run these are paused before the restore installs them
        # (`_pause_jobs_on_restored_scripts`): the same consent the bundle's own jobs get.
        held["script_files"] = _cron_scripts_restored(snap, mc, mode)
    if _want(components, "crons"):
        # The restore judges the store's shape itself (merge skips an unusable one,
        # replace validates it), so only the vet and the pause are applied here.
        held["dropped"], held["paused"], held["unrunnable"] = _sanitize_imported_crons(
            snap / CRONS_HOME_FILE, drop_malformed=False
        )
        if mode == "merge":
            # A merge skips a bundle job whose name the home already has, so those
            # names are not the bundle's and must not be reported as restored.
            held["kept_crons"] = sorted(_cron_names(mc / CRONS_HOME_FILE))
    if _want(components, "config"):
        # Merge keeps an existing hooks.json, so the bundle's hooks only land where
        # there is none. Still switched off either way; only named when installed.
        installs_hooks = mode == "replace" or not os.path.lexists(mc / "hooks.json")
        hooks = _disable_imported_script_hooks(snap / "hooks.json")
        if installs_hooks:
            held["hooks"] = hooks
    return held


def _cron_scripts_restored(snap: Path, mc: Path, mode: str) -> list[str]:
    """The ``crons/``-relative files this restore installs, changes, or removes.

    Replace also counts live-only files it removes; merge counts only new bundle files.
    """
    root = snap / "crons"
    if not root.is_dir() or platform_compat.is_link_or_junction(root):
        return []
    changed: list[str] = []
    for src in sorted(root.rglob("*")):
        rel = src.relative_to(root)
        if not src.is_file() or src.is_symlink() or _is_host_local(("crons", *rel.parts)):
            continue
        live = mc / "crons" / rel
        if not os.path.lexists(live):
            changed.append(rel.as_posix())
        elif mode == "replace" and (
            not live.is_file() or live.is_symlink() or live.read_bytes() != src.read_bytes()
        ):
            changed.append(rel.as_posix())
    live_root = mc / "crons"
    if mode == "replace" and not platform_compat.is_link_or_junction(live_root):
        for live in sorted(live_root.rglob("*")):
            rel = live.relative_to(live_root)
            if (
                live.is_file()
                and not live.is_symlink()
                and not _is_host_local(("crons", *rel.parts))
                and not (root / rel).is_file()
            ):
                changed.append(rel.as_posix())
    return changed


def _pause_jobs_on_restored_scripts(mc: Path, held: dict[str, list[str]]) -> None:
    """Pause enabled script and command jobs whenever this restore changes crons/.

    An app's script-only job is exempt when its script is outside crons/
    (:func:`_script_outside_crons`): it runs from the app's bundle. Run before the
    first live write, refusing the restore if the live store cannot be read or paused.
    A replace that swaps in the bundle's crons.json skips this: no live job survives it.
    """
    if not held["script_files"] or held["live_store_replaced"]:
        # The bundle's own command and script jobs are already restored paused.
        return
    # Imported here: the cron service is not on the snapshot module's load path.
    from kiro_crew.cron import CronService, CronStoreBusy, CronStoreUnreadable

    try:
        svc = CronService(base_dir=mc)
        # A store that does not parse loads as empty rather than raising.
        svc.raise_if_store_unreadable()
        jobs = svc.list_jobs(include_disabled=False)
    except (CronStoreBusy, CronStoreUnreadable, OSError):
        held["script_pause_failed"] = ["(the cron store could not be read)"]
        return
    for job in jobs:
        if not (job.command or job.script):
            continue
        if (
            job.script
            and not job.command
            and str(job.created_by or "").startswith("app:")
            and _script_outside_crons(job.script, mc)
        ):
            continue
        _pause_one(svc, job, held)


def _script_outside_crons(spec: str, mc: Path) -> bool:
    """Whether *spec* names an absolute script path outside ``mc/crons``.

    Both the path as stored and the file it resolves to must be outside: a link
    under ``crons/`` is replaced by the restore whatever it points at. A relative
    spec resolves against the running process's directory, and a spec that cannot
    be read or resolved, a missing bundle script included, is unknown, so neither
    is taken as outside.
    Inside is decided by file identity as well as by spelling, so on a
    case-insensitive file system a ``Crons/`` spelling is inside too.
    """
    # Through the facade, so a patch of it reaches this caller too.
    from kiro_crew.cron_script import _data_home_spec, _split_script_spec

    try:
        module = os.path.expanduser(_data_home_spec(_split_script_spec(spec)[0]))
        if not os.path.isabs(module):
            return False
        crons = mc / "crons"
        # Strict: a non-strict resolve swallows a permission error and returns a
        # path that may never reach the link into crons/.
        stored, target = Path(os.path.abspath(module)), Path(module).resolve(strict=True)
        return not (
            _within(stored, Path(os.path.abspath(crons))) or _within(target, crons.resolve())
        )
    except (ValueError, OSError, RuntimeError):
        return False


def _within(path: Path, root: Path) -> bool:
    """Whether *path* is *root* or below it, by spelling or by file identity."""
    from kiro_crew.platform_compat import strip_extended_length_prefix as plain

    if plain(path).is_relative_to(plain(root)):
        return True
    if not os.path.lexists(root):
        return False
    return any(os.path.lexists(p) and os.path.samefile(p, root) for p in (path, *path.parents))


def _pause_one(svc: Any, job: Any, held: dict[str, list[str]]) -> None:
    """Pause one job through the store's locked pause, and list it as paused or failed."""
    from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable

    try:
        paused = svc.enable_job(job.id, enabled=False)
    except (CronStoreBusy, CronStoreUnreadable, OSError):
        paused = False
    held["script_paused" if paused else "script_pause_failed"].append(job.name)


def _report_script_pauses(held: dict[str, list[str]]) -> None:
    """Name the jobs `_pause_jobs_on_restored_scripts` paused, or failed to.

    Called by :func:`_report_held_back`, and by any refusal after the pause, so a
    restore never ends with jobs paused that it did not name.
    """
    if held.get("script_paused"):
        print(
            "⏸  PAUSED: these cron jobs run a script or command, and this restore changed crons/:"
        )
        for name in held["script_paused"]:
            print(f"     {_safe_name(_terminal_safe(name))}")
        print(
            "   Check each script in crons/, then resume the job on the dashboard's "
            "Schedules page."
        )
    if held.get("script_pause_failed"):
        print(
            "⚠  NOT paused: these cron jobs run a script or command, and this restore "
            "changed crons/, but pausing them failed:"
        )
        for name in held["script_pause_failed"]:
            print(f"     {_safe_name(_terminal_safe(name))}")
        print("   Pause them with `kirocrew cron pause <id>` before restarting the gateway.")
    # Printed once: a refusal and the final summary both call this.
    held["script_paused"], held["script_pause_failed"] = [], []


def _cron_names(path: Path) -> set[str]:
    """The job names in a cron store, or none when it cannot be read as one.

    Read through the merge's own one-open reader: non-blocking, so a FIFO at the
    name cannot hang the restore, and anything but one regular file is refused.
    """
    try:
        text, _seen, _fd = _read_cron_store_once(path, what="cron store")
        data = json.loads(text)
    except (OSError, ValueError, RecursionError):
        return set()
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        return set()
    return {j["name"] for j in jobs if isinstance(j, dict) and isinstance(j.get("name"), str)}


def _report_held_back(held: dict[str, list[str]], mc: Path) -> None:
    """Name what the restore switched off or dropped, and how to turn it back on.

    A paused job is named only when it is in the live store after the restore and
    was not there before: a merge skips a same-named job and can refuse the whole
    cron file, and neither installs anything to switch on.
    """
    if held["paused"] or held["unrunnable"]:
        installed = _cron_names(mc / CRONS_HOME_FILE) - set(held["kept_crons"])
        for key in ("paused", "unrunnable"):
            held[key] = [name for name in held[key] if name in installed]
    if held["dropped"]:
        print(
            "⚠️  Not restored: these cron jobs have a command that fails the check "
            "`cron_add` applies:"
        )
        for name in held["dropped"]:
            print(f"     {_safe_name(_terminal_safe(name))}")
    if held["paused"]:
        print("⏸  Restored PAUSED: these cron jobs run a command or script:")
        for name in held["paused"]:
            print(f"     {_safe_name(_terminal_safe(name))}")
        print("   Check each one, then resume it on the dashboard's Schedules page.")
    if held["unrunnable"]:
        print("⏸  Restored PAUSED, cannot run on Windows: these cron jobs run a shell command:")
        for name in held["unrunnable"]:
            print(f"     {_safe_name(_terminal_safe(name))}")
        print("   Recreate each one as a script cron or a message cron.")
    _report_script_pauses(held)
    if held["hooks"]:
        print("⏸  Restored DISABLED: these hooks run a shell command:")
        for name in held["hooks"]:
            print(f"     {_safe_name(_terminal_safe(name))}")
        print("   Check each one, then enable it on the dashboard's Hooks page.")
    if held.get("agent_config"):
        # The held list names what the ARCHIVE carried; a current copy exists only where
        # the live tree has one, so the two cases are not worded alike.
        kept = [n for n in held["agent_config"] if os.path.lexists(mc / n)]
        absent = [n for n in held["agent_config"] if n not in kept]
        for heading, names in (
            ("Not restored, kept your current copy of these agent-config files:", kept),
            ("Not installed (no current copy):", absent),
        ):
            if names:
                print(heading)
                for name in names:
                    print(f"     {_safe_name(_terminal_safe(name))}")
        print("   They set permissions, hooks and MCP servers for the next agent session.")
        print("   Copy anything you want from the archive by hand after reading it.")
    for name in held.get("notes", []):
        print(f"Restored notes: {_safe_name(_terminal_safe(name))}")


def _is_interactive() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty() and sys.stdout.isatty())
    except (ValueError, AttributeError):
        return False


def _resolve_mode(explicit: str | None) -> str | None:
    """The restore mode the operator chose, or None after saying why none was.

    Restore has no default mode: Replace overwrites the live settings documents, so the
    mode is either named with ``--mode`` or typed at a prompt. Off a terminal there is
    nobody to ask, so the command refuses. Whether a ``memory.db`` exists says nothing
    about what the operator wants and never selects a mode.
    """
    if explicit:
        return explicit
    if not _is_interactive():
        _audit("state_restore_rejected", "reason=mode_not_chosen")
        print(
            "❌ No restore mode was chosen and no terminal is available to ask. "
            "Run again with --mode merge or --mode replace."
        )
        return None
    print(
        "Choose how to restore:\n"
        "  merge    keep what this install already has and add what the archive carries\n"
        "  replace  overwrite this install's state with the archive's (current state is "
        "backed up first)"
    )
    print("Type merge or replace: ", end="", flush=True)
    try:
        answer = sys.stdin.readline().strip()
    except (KeyboardInterrupt, EOFError):
        answer = ""
    if answer not in ("merge", "replace"):
        _audit("state_restore_rejected", "reason=mode_not_chosen")
        print("\n❌ No restore mode was chosen. Nothing was changed.")
        return None
    return answer


def restore_main(argv: list[str] | None = None, *, parsed: argparse.Namespace | None = None) -> int:
    if parsed is None:
        p = argparse.ArgumentParser(
            prog="kirocrew-restore", description="Restore KiroCrew state from a snapshot."
        )
        p.add_argument("snapshot", nargs="?")
        p.add_argument(
            "--mode",
            choices=("replace", "merge"),
            help=(
                "replace = overwrite existing state, merge = keep it and add; "
                "asked on a terminal when omitted, refused off a terminal"
            ),
        )
        p.add_argument("--dry-run", action="store_true")
        p.add_argument(
            "--force", action="store_true", help="Allow restore even if gateway is running"
        )
        p.add_argument("--components")
        p.add_argument("--list-components", action="store_true")
        p.add_argument(
            "--allow-unpinned-staging",
            action="store_true",
            dest="allow_unpinned",
            help=(
                "Restore by path name on a platform that cannot open a directory "
                "relative to a descriptor. Without this the restore is refused there "
                "rather than run with a destination an ancestor swap could redirect."
            ),
        )
        p.add_argument(
            "--max-archive-gib",
            type=int,
            default=None,
            dest="max_archive_gib",
            help=_MAX_ARCHIVE_GIB_HELP,
        )
        parsed = p.parse_args(argv)
    args = parsed
    allow_unpinned = bool(getattr(args, "allow_unpinned", False))

    if args.list_components:
        _list_components()
        return 0

    if not args.snapshot:
        print("❌ snapshot file is required (unless --list-components is given)")
        return 1

    archive_bound = _archive_bound_from_args(args)
    if archive_bound is None:
        return 1
    raised_bound = getattr(args, "max_archive_gib", None) is not None

    force = getattr(args, "force", False)
    if not force and _is_gateway_running():
        _audit("state_restore_rejected", "reason=gateway_running")
        print("❌ Gateway is running. Stop it first (kirocrew stop) or use --force.")
        return 1

    # An s3:// argument is refused, not fetched: the drive bucket, the consent grant and
    # the transport are the AWS Control app's, and its restore deliberately lands the
    # archive in a staging folder rather than hot-swapping live state. Everything below
    # therefore operates on a LOCAL path -- and still treats it as untrusted input, since
    # a bundle that arrived from object storage is untrusted regardless of whose bucket it
    # came from. The extraction filter, the archive bound and the source-database
    # integrity refusal are that validation, and all three run BEFORE any live state
    # moves; the destination integrity check further down reports on the result and is not
    # what makes a bundle safe to apply.
    if str(args.snapshot).startswith("s3://"):
        # Fetching is the AWS Control app's job: it owns the drive bucket, the
        # consent grant and the transport, and its restore deliberately lands the
        # archive in a staging folder rather than hot-swapping live state. This command
        # then restores from that local path. Refused explicitly rather than treated as
        # a filename, which would look for a directory named `s3:`.
        #
        # Escaped before printing: this is caller-supplied text on its way to a terminal.
        print(
            f"❌ Cannot fetch {_safe_name(str(args.snapshot))} directly.\n"
            "   Download it from the AWS Control app's Backup section first, then pass\n"
            "   the local path to this command."
        )
        return 1

    snap_path = Path(args.snapshot)
    if not snap_path.is_file():
        print(f"❌ File not found: {snap_path}")
        return 1

    components: list[str] | None = None
    if args.components:
        requested = [c.strip() for c in args.components.split(",") if c.strip()]
        if not requested:
            # Same reasoning as the snapshot side: an explicit flag that names nothing
            # is an invocation mistake. Reading it as "restore no components" would
            # print success while touching nothing, which is worse than refusing.
            print(
                f"❌ --components was given as {args.components!r}, which names no "
                "components. Refusing rather than reporting a restore that did "
                "nothing.\n"
            )
            _list_components()
            return 1
        # Restore reads whatever the bundle holds, so the purpose gate does not apply
        # here — only the unknown-name refusal does.
        try:
            components = resolve_components(requested, Purpose.BACKUP)
        except ComponentRefused as e:
            print(f"❌ {e}\n")
            _list_components()
            return 1

    mc = _mc_dir()
    mode = _resolve_mode(getattr(args, "mode", None))
    if mode is None:
        return 1

    # The archive is opened and bounded by its member headers BEFORE the staging root is
    # created, so a refused archive leaves the data home exactly as it was.
    tar: tarfile.TarFile | None = None
    try:
        tar = tarfile.open(str(snap_path), "r:gz")
        # The bound belongs on EVERY path that reads an archive, not just the ones that
        # crossed a network. A local bundle can be hostile or simply wrong, and on Python
        # < 3.11.4 the fallback below calls `getmembers()`, which materialises every
        # entry -- so an archive declaring millions of them exhausts memory first.
        declared_bytes = _refuse_oversized_archive(tar, max_bytes=archive_bound)
        if raised_bound:
            # Past the default bound the operator vouched for the size, not for the disk,
            # so a raised bound is held to the free space where extraction would land: the
            # staging root is a direct child of the data home, on the same disk.
            free = shutil.disk_usage(mc).free
            if declared_bytes > free:
                raise _ArchiveTooLarge(
                    f"This archive declares {declared_bytes / (1024 ** 3):.2f} GiB of "
                    "uncompressed content, more than the "
                    f"{free / (1024 ** 3):.2f} GiB free where it would be extracted"
                )
    except (_ArchiveTooLarge, tarfile.TarError, OSError, EOFError) as e:
        if tar is not None:
            tar.close()
        too_large = isinstance(e, _ArchiveTooLarge)
        reason = "archive_too_large" if too_large else "extraction_failed"
        _audit("state_restore_rejected", f"reason={reason} from={snap_path.name}")
        if too_large:
            print(f"❌ {e}.\n   Nothing was restored.")
        else:
            print(f"❌ This snapshot could not be extracted ({e}).\n   Nothing was restored.")
        return 1

    # The extracted bundle sits in the clear until it is installed, so it is made where no
    # sandbox can read it, on the data home's disk rather than a tmpfs /tmp
    # (`snapshot_scratch`), and owner-only before any member is written.
    with closing(tar), scratch_tree("restore-") as work, named_workspace_scope():
        # Security checks are enforced inside _data_filter (no TOCTOU gap).
        # Extraction can still fail where listing passed (conflicting members, a truncated
        # stream); that must report and exit 1 like every other refusal, not traceback.
        try:
            with tar:
                rejected_entries: list[str] = []
                # Kept apart: a named workspace tree is only restored when the manifest
                # declares it, so a drop there refuses only such a restore.
                rejected_named: list[str] = []
                _filter = _rejection_recording_filter(rejected_entries, rejected_named)
                try:
                    tar.extractall(work, filter=_filter)
                except TypeError:
                    # Python < 3.11.4: filter param not supported, apply manually
                    members = [m for m in tar.getmembers() if _filter(m) is not None]
                    tar.extractall(work, members=members)
                if rejected_entries:
                    # A bundle with dropped entries is not what its manifest describes, and
                    # replace clears a component's live state before checking the archive.
                    # Only this layer can tell a rejected entry from one never carried.
                    print(
                        "❌ This archive contains "
                        f"{len(rejected_entries)} entr{'ies' if len(rejected_entries) > 1 else 'y'} "
                        "that cannot be extracted safely "
                        f"({', '.join(sorted(rejected_entries)[:3])}"
                        f"{', ...' if len(rejected_entries) > 3 else ''}). Restoring it would "
                        "apply an incomplete bundle and, in replace mode, clear live state the "
                        "archive cannot put back.\n   Nothing was restored."
                    )
                    _audit(
                        "state_restore_rejected",
                        f"reason=unsafe_archive_entries from={snap_path.name}",
                    )
                    return 1
        except (tarfile.TarError, OSError, EOFError) as e:
            _audit(
                "state_restore_rejected",
                f"reason=extraction_failed from={snap_path.name}",
            )
            print(f"❌ This snapshot could not be extracted ({e}).\n   Nothing was restored.")
            return 1

        # Both roots: `kirocrew-snapshot-` (complete) and `kirocrew-partial-` (selective,
        # named so released versions refuse it). This version reads the manifest.
        snap_dirs = [
            d
            for d in work.iterdir()
            if d.is_dir()
            and (d.name.startswith("kirocrew-snapshot-") or d.name.startswith("kirocrew-partial-"))
        ]
        if not snap_dirs:
            print("❌ Invalid snapshot format")
            return 1
        if len(snap_dirs) > 1:
            # Two roots make the selection that drives `replace` a coin toss, and
            # replace deletes.
            print(
                "❌ This archive contains more than one snapshot root "
                f"({', '.join(sorted(_safe_name(d.name) for d in snap_dirs))}). Refusing rather "
                "than guessing which one to restore."
            )
            _audit("state_restore_rejected", f"reason=multiple_roots from={snap_path.name}")
            return 1
        snap = snap_dirs[0]
        try:
            adopt_archive_crons_name(snap)
        except ArchiveCronsUnplaceable as e:
            print(f"❌ Restore refused: {e}", file=sys.stderr)
            _audit("state_restore_rejected", f"reason=crons_unplaceable from={snap_path.name}")
            return 1
        partial_root = snap.name.startswith("kirocrew-partial-")

        _print_manifest(snap)
        _report_redacted_bundle(snap)
        try:
            declared = _manifest_components(snap)
        except ManifestUnreadable as e:
            print(f"❌ {e}")
            print(
                "   Refusing to guess what this bundle contains. A manifest this "
                "version cannot parse may mean a corrupt archive, so an explicit "
                "--components does not override it."
            )
            _audit("state_restore_rejected", f"reason=manifest_unreadable from={snap_path.name}")
            return 1
        if declared is not None and NAMED_WORKSPACES in declared:
            # Its trees are the bundle's own top-level `workspace-<name>/` folders, and only
            # in a bundle that declares the component: an older one restores none of them.
            # Extraction already dropped every link, so a directory here is the bundle's own.
            set_named_workspace_trees(tuple(d.name for d in snap.iterdir() if d.is_dir()))
        if partial_root and declared is None and components is None:
            # A partial root with no component map would fall through to all-components,
            # so replace would displace live components it never held. Only a COMPLETE
            # (pre-v3) bundle may omit the map. An explicit selection is checked against
            # the bundle's actual contents below, not trusted.
            print(
                "❌ This archive is marked partial but carries no component map, so "
                "there is no way to tell what it holds.\n"
                "   Refusing: restoring it as if it were complete would move live "
                "components it never contained.\n"
                "   Pass --components explicitly if you know what it carries."
            )
            _audit(
                "state_restore_rejected",
                f"reason=partial_without_manifest from={snap_path.name}",
            )
            return 1
        if components is None:
            # With components unset, _want() answers True for everything, so replace would
            # clear state a selective bundle never had. Default to the manifest's map (v3+),
            # even when empty; a pre-v3 bundle has none and did hold everything.
            if declared is not None:
                # A DECLARED component with no payload is refused, like the explicit branch
                # below: the product writes `memory` into bundles of homes with no memory,
                # and replace would then erase live memory with nothing to put back. A
                # derived index (`memory_index.db`) alone is not payload.
                # `artifacts` and `uploads` are legitimately empty, and declared hollow
                # bundles there change nothing, so they must not block the restore.
                hollow = [
                    c
                    for c in declared
                    # Only `memory` clears live state even when the bundle carries nothing
                    # for it; every other component mutates only what the bundle carries.
                    if c == "memory" and _component_payload_absent(snap, c)
                ]
                if hollow:
                    print(
                        "❌ This bundle declares "
                        f"{', '.join(sorted(hollow))} but carries no data for "
                        f"{'them' if len(hollow) > 1 else 'it'}. Restoring would clear the "
                        "live state for those components with nothing to put back. Refusing "
                        "rather than partially erasing what is there."
                    )
                    _audit(
                        "state_restore_rejected",
                        f"reason=declared_without_payload from={snap_path.name}",
                    )
                    return 1
                components = declared
                print(
                    "🔧 Components (from bundle manifest): "
                    f"{','.join(components) if components else '(none)'}"
                )
        elif declared is not None:
            # An explicit selection the bundle does not contain is a refusal, not a
            # no-op: replace mode would move the live files of that component out to
            # the rollback dir and have nothing to put back. Membership in the declaration
            # is not enough: a bundle can declare `memory` and carry none of it.
            absent = [
                c for c in components if c not in declared or _component_payload_absent(snap, c)
            ]
            if absent:
                print(
                    f"❌ This bundle does not contain: {', '.join(sorted(absent))}\n"
                    f"   It carries: {', '.join(declared) if declared else '(nothing)'}"
                )
                return 1
        elif partial_root:
            # A partial root with no component map, which the guard above lets
            # through so an operator who knows the contents can name them. What
            # they named still has to be there: the same refusal as the branch
            # above, decided by what the archive holds because there is no map to
            # decide it from.
            absent = _components_absent_from_bundle(snap, components)
            if absent:
                print(
                    f"❌ This bundle does not contain: {', '.join(sorted(absent))}\n"
                    "   Its manifest carries no component map, so this is read from "
                    "the archive's contents.\n"
                    "   Refusing: replace mode would move that component's live files "
                    "aside with nothing to put back."
                )
                _audit(
                    "state_restore_rejected",
                    f"reason=named_component_absent from={snap_path.name}",
                )
                return 1
            # "Carried" above means any ONE declared path (just `memory.db`, say), but
            # replace clears every directory of the component first. Checked only for
            # replace (merge clears nothing) and only for trees live state HAS.
            if mode == "replace":
                absent_trees = _trees_absent_from_bundle(snap, components, mc)
                if absent_trees:
                    print(
                        "❌ This bundle carries no component map and is missing "
                        f"{', '.join(absent_trees)}, which live state HAS.\n"
                        "   Refusing: --mode replace clears a component's directories "
                        "before copying, so this would delete live state the archive "
                        "cannot put back. Naming the component does not establish that "
                        "the archive holds every part of it.\n"
                        "   Use --mode merge, which clears nothing, or a bundle that "
                        "carries a component map."
                    )
                    _audit(
                        "state_restore_rejected",
                        f"reason=partial_replace_absent_tree from={snap_path.name}",
                    )
                    return 1
        if rejected_named and components is not None and NAMED_WORKSPACES in components:
            print(
                f"❌ This archive contains {len(rejected_named)} entr"
                f"{'ies' if len(rejected_named) > 1 else 'y'} in its named workspace folders "
                f"that cannot be extracted safely ({', '.join(sorted(rejected_named)[:3])}"
                f"{', ...' if len(rejected_named) > 3 else ''}).\n   Nothing was restored."
            )
            _audit("state_restore_rejected", f"reason=unsafe_archive_entries from={snap_path.name}")
            return 1
        # Only a restore that will install cron state is refused while an old-location
        # store waits to be moved, once the components are known and before anything live
        # changes: a second store beside the old one would set the original jobs aside.
        if _want(components, "crons") and os.path.lexists(snap / CRONS_HOME_FILE):
            from kiro_crew.cron_service.store_location import unmoved_store_refusal

            unmoved = unmoved_store_refusal(mc)
            if unmoved:
                print(f"❌ Restore refused: {unmoved}", file=sys.stderr)
                _audit("state_restore_rejected", f"reason=cron_store_unmoved from={snap_path.name}")
                return 1
        if components:
            print(f"🔧 Components: {','.join(components)}")
        _warn_if_transcripts_left_behind(mc, components)

        if args.dry_run:
            print(f"\n🔍 Dry run — would restore to {mc} in {mode} mode")
            print("Files in snapshot:")
            for f in sorted(snap.rglob("*")):
                if f.is_file():
                    # Archive-derived, and a dry run is exactly when the operator is
                    # reading the list to decide whether to proceed.
                    print(f"  {_safe_name(f.relative_to(snap).as_posix())}")
            return 0

        mc.mkdir(parents=True, exist_ok=True)
        # Before either mode installs anything. Extraction screened entry NAMES; this reads
        # what they became on disk, which no spelling of a name gets past. Read here, not at
        # module level: the import side owns the walker and imports this facade.
        from kiro_crew.portability import _strip_host_local_store_state

        _strip_host_local_store_state(snap)
        try:
            # Replace installs everything it carries; merge installs only what the
            # destination is missing. Both are validated for exactly what they will put in
            # place, so neither mode can install a database it never checked.
            _refuse_corrupt_source_databases(
                snap,
                components,
                mc_for_merge=None if mode == "replace" else mc,
            )
        except SourceComponentUnsound as e:
            _audit(
                "state_restore_rejected",
                f"reason=source_integrity_check_failed from={snap_path.name}",
            )
            print(f"❌ {e}")
            return 1
        # A bundle may come from someone else, so anything in it that runs a shell
        # command on its own is installed switched off -- the same rule the dashboard
        # import applies. Done on the staged copy, after the source checks above have
        # judged the files as the archive carried them, and before either mode reads it.
        try:
            held_back = _hold_back_executables(snap, mc, components, mode)
            held_back["agent_config"], held_back["notes"] = _hold_back_agent_config(
                snap, mc, components, mode, allow_unpinned=allow_unpinned
            )
        except (OSError, pinned_fs.PinnedPathRefusal) as exc:
            # Only the staged copy was touched: live state is as it was.
            _audit("state_restore_rejected", f"reason=staging_rewrite_failed detail={exc}")
            print(f"❌ Could not prepare the bundle's crons, hooks and agent config: {exc}")
            print("   Nothing was restored; your current state is unchanged.")
            return 1
        # The first project-MCP scan treats every folder in the recent list as approved,
        # so a bundle's list must not become this install's before that record exists.
        # The record stays even if the restore then fails: removing it again cannot be
        # made safe against a concurrent approval, and a stray seal only means this
        # install's own project servers ask once.
        if (
            _want(components, "dashboard")
            and (snap / "recent_projects.json").is_file()
            and (mode == "replace" or not os.path.lexists(mc / "recent_projects.json"))
        ):
            from kiro_crew.project_mcp_approvals import seal_without_migration

            try:
                if seal_without_migration(mc):
                    print(
                        "  🔒 Wrote an empty project MCP approvals record, so the restored "
                        "recent projects approve no server. It stays even if this restore stops."
                    )
            except OSError as exc:
                _audit("state_restore_rejected", f"reason=approvals_record_failed detail={exc}")
                print(f"❌ Could not write the project MCP approvals record: {exc}")
                print("   Nothing was restored; your current state is unchanged.")
                return 1

        def pause_or_refuse() -> None:
            # Each install calls this right before its first live write, so a refusal
            # before that point pauses nothing and none after it can leave a script it
            # wrote under an enabled job. Every return from the install on names them.
            _pause_jobs_on_restored_scripts(mc, held_back)
            if held_back["script_pause_failed"]:
                raise ScriptJobPauseFailed()

        hook_token = _before_install.set(pause_or_refuse)
        # Contained here rather than allowed to propagate: a refusal is a decision
        # this command made on purpose, and a traceback would read like a crash and
        # bury the one sentence saying what to do about it.
        try:
            if mode == "replace":
                _do_replace(snap, mc, components, allow_unpinned=allow_unpinned)
            else:
                _do_merge(snap, mc, components, allow_unpinned=allow_unpinned)
        except ScriptJobPauseFailed:
            _audit("state_restore_rejected", "reason=script_job_pause_failed")
            print("❌ Could not pause the cron jobs that run the scripts this bundle carries.")
            _report_script_pauses(held_back)
            print("   No file was restored.")
            return 1
        except pinned_fs.PinnedPathRefusal as exc:
            # Same reasoning as the snapshot handler, and this one reuses the event name
            # already established for a declined restore rather than inventing a second.
            _audit("state_restore_rejected", f"reason=unpinnable_staging detail={exc}")
            print(f"❌ {exc}")
            _report_script_pauses(held_back)
            return 1
        except UnsafeComponentRoot as e:
            # Raised before any bundle data was written (the approvals seal above may
            # remain), so this is a clean refusal. Report it
            # as one rather than letting a traceback out -- the same contract every other
            # refusal on this path already follows.
            print(f"❌ {e}")
            _report_script_pauses(held_back)
            return 1
        except ComponentRefused as e:
            # A mode that cannot restore what was asked for, raised at the top of the merge
            # before any mutation. Same clean-refusal contract as the branch above; the
            # message names the mode that can.
            _audit("state_restore_rejected", f"reason=mode_unsupported detail={e}")
            print(f"❌ {e}")
            _report_script_pauses(held_back)
            return 1
        except NamedStoresInUse as e:
            # Also before any mutation: a store open elsewhere would keep writing into an
            # unlinked database after the replace. The gateway check at the top catches the
            # ordinary case; this is the one `--force` and a second process can reach.
            _audit("state_restore_rejected", f"reason=named_store_in_use from={snap_path.name}")
            print(f"❌ {e}")
            _report_script_pauses(held_back)
            return 1
        except UnreadableRecord as exc:
            # The notification merge aborts on a record it cannot deliver intact, so
            # that a partial copy is never reported as a success -- see
            # `_merge_notifications`. That refusal is as deliberate as the two above and
            # belongs in this list; while it was missing, it left this command as a
            # TRACEBACK, which tells the operator their tool broke rather than that their
            # data was rejected. Deliberately narrower than `(OSError, UnreadableRecord)`,
            # which is what the merge itself catches: an `OSError` here could come from
            # any copy in the restore, and labelling one of those a refused notification
            # record would be a wrong message rather than a missing one.
            _audit("state_restore_rejected", f"reason=unreadable_notification_record detail={exc}")
            print(f"❌ {exc}")
            _report_script_pauses(held_back)
            return 1
        except SourceComponentUnsound as e:
            # `_allocate_rollback_dir` raises this when every candidate name for the current
            # timestamp is taken. Rare, and still a refusal rather than a crash: it happens
            # before any bundle data is written (the approvals seal above may remain), so
            # the bundle left nothing behind and the operator needs a
            # sentence rather than a stack trace. The pre-flight validator raises the same
            # type and is caught above; this handler covers the execution boundary, which
            # had no catch for it at all.
            _audit(
                "state_restore_rejected",
                f"reason=rollback_dir_unavailable from={snap_path.name}",
            )
            print(f"❌ {e}")
            _report_script_pauses(held_back)
            return 1
        except RollbackIncomplete as e:
            # Said first and said plainly: the operator's next action depends on it.
            print(f"❌ The restore failed partway through: {e.cause}")
            locations = ", ".join(
                _safe_name(str(p)) for p in (e.backup, e.store_backup) if p is not None
            )
            print(
                "   Putting your previous state back did NOT fully succeed. Some of it "
                f"exists only in {locations} now:"
            )
            for item in e.failed[:10]:
                print(f"     {_safe_name(item)}")
            if len(e.failed) > 10:
                print(f"     (+{len(e.failed) - 10} more)")
            print(
                "   Recover those by hand BEFORE re-running, or the next restore's "
                "rollback set will be taken from this half-reverted state."
            )
            _audit(
                "state_restore_rejected",
                f"reason=rollback_incomplete from={snap_path.name}: {e.cause}",
            )
            _report_script_pauses(held_back)
            return 1
        except (OSError, DatabaseCopyFailed) as e:
            # A full disk, a read-only filesystem, or a file another process holds open
            # fails MID-mutation, which is a different answer from the refusals above:
            # `_do_replace` has already put the whole saved set back and re-raised. So the
            # home is on its pre-restore generation and the operator needs to be told that
            # much -- a traceback says a restore blew up without saying what state they are
            # now in, which is the one thing they need to know before retrying.
            print(f"❌ The restore failed partway through: {e}")
            print("   Your previous state was put back; nothing from the bundle remains.")
            _audit(
                "state_restore_rejected",
                f"reason=io_failure from={snap_path.name}: {e}",
            )
            _report_script_pauses(held_back)
            return 1
        except BaseException:
            # Anything unhandled still names the jobs the install's pause switched off.
            _report_script_pauses(held_back)
            raise
        finally:
            _before_install.reset(hook_token)

    # Integrity check
    if _want(components, "memory") and (mc / "memory.db").is_file():
        try:
            # `closing`, not a bare `with sqlite3.connect(...)`: the connection's own
            # context manager ends the TRANSACTION and leaves the handle open. Windows
            # refuses to move or replace a file that still has one, so a leak here makes
            # the NEXT restore in the same process fail on the database this one just
            # installed -- and leaves the restored file held open either way.
            with closing(sqlite3.connect(str(mc / "memory.db"))) as conn:
                result = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        except Exception as e:
            result = str(e)
        if result == "ok":
            print("🔍 memory.db integrity: OK")
        else:
            print(f"⚠️  memory.db integrity check failed: {result}")
            _audit("state_restore_rejected", f"reason=integrity_check_failed from={snap_path.name}")
            _report_script_pauses(held_back)
            return 1
        if not (mc / "memory_index.db").is_file():
            print(
                "⚠️  memory_index.db is missing — full-text search may not "
                "work until the FTS index is rebuilt."
            )

    comp_str = ",".join(components) if components else "all"
    _audit("state_restored", f"mode={mode} components={comp_str} from={snap_path.name}")

    _report_held_back(held_back, mc)
    print("\n⚠️  Restart kirocrew gateway to pick up changes: kirocrew restart")
    return 0
