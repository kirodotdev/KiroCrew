"""An app's cron jobs: the manifest file, and promoting them into the running CronService.

The persisted cron definitions (``load_app_cron_defs``), the manifest digest stamped on
an app job and the resync of a job whose manifest entry changed, registration with the
CronService (``register_app_crons_with_service``), deregistration, and the disarm and
reconcile passes the execution decision drives.

Part of the ``kiro_crew.apps.bridges`` family: callers and tests reach every name here
as ``kiro_crew.apps.bridges.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
from pathlib import Path
from typing import Any, Callable

from kiro_crew import cron as cron_seams
from kiro_crew.apps.bridges_sources import _namespace, _registration_denied, _registration_source
from kiro_crew.apps.cron_sdk import CronSDK
from kiro_crew.apps.execution import shipped_builtin_app_root
from kiro_crew.apps.manager import app_dir, list_apps
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.cron import (
    CronPendingMismatch,
    CronStoreBusy,
    CronStoreUnreadable,
    lookup_cron_folder_id,
)
from kiro_crew.cron_script import resolve_script_path
from kiro_crew.cron_service.removed_runs import end_removed_runs
from kiro_crew.sel import sel
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger("kiro_crew.apps.bridges")


# ---------------------------------------------------------------------------
# Cron registration (deferred — writes a manifest for the CronService)
# ---------------------------------------------------------------------------

_CRON_MANIFEST_NAME = "app-crons.json"


def _app_crons_path(app_name: str) -> Path:
    """Path to the app's cron manifest within its install directory."""
    return app_dir(app_name) / _CRON_MANIFEST_NAME


def _cron_defs_from_manifest(
    app_name: str,
    manifest: AppManifest,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build scheduler definitions from an authoritative app manifest."""
    cron_defs: list[dict[str, Any]] = []
    registered: list[str] = []
    for cron in manifest.crons:
        namespaced = _namespace(app_name, cron.name)
        cron_defs.append(
            {
                "name": namespaced,
                "every": cron.every,
                "cron_expr": cron.cron_expr,
                "agent": cron.agent,
                "message": cron.message,
                "command": cron.command,
                "script": cron.script,
                "hook": cron.hook,
                "app": app_name,
                "agent_sequence": cron.agent_sequence,
                "env": cron.env,
                "persistent_session": cron.persistent_session,
                "silent": cron.silent,
                "enabled": cron.enabled,
                "timezone": cron.timezone,
                "skip_dates": cron.skip_dates,
                "folder": cron.folder,
                "timeout": cron.timeout,
                "timeout_secs": cron.timeout_secs,
                "strict_schedule": cron.strict_schedule,
                "auto_pause_after_failures": cron.auto_pause_after_failures,
                "alert_after_failures": cron.alert_after_failures,
            }
        )
        registered.append(namespaced)
    return cron_defs, registered


def _register_crons(app_name: str, manifest: AppManifest) -> list[str]:
    """Write app cron definitions to a manifest file for later CronService pickup.

    The actual CronService registration happens at enable time via
    ``register_app_crons_with_service()``. This just persists the definitions
    so they survive restarts.

    Returns list of namespaced cron names.
    """
    cron_defs, registered = _cron_defs_from_manifest(app_name, manifest)
    if not cron_defs:
        return []

    path = _app_crons_path(app_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic: the scheduler reads this file at every start, so a write cut off
    # part way must leave the previous definitions in place, not a torn file.
    from kiro_crew.unchanged_file import already_written

    text = json.dumps(cron_defs, indent=2)
    if not already_written(path, text):
        atomic_write(path, text)
        logger.info("Wrote %d cron definition(s) for app %s", len(cron_defs), app_name)
    return registered


def _deregister_crons(app_name: str) -> int:
    """Remove the app's cron manifest."""
    path = _app_crons_path(app_name)
    if path.is_file():
        path.unlink()
        logger.info("Removed cron manifest for app %s", app_name)
        return 1
    return 0


def load_app_cron_defs(app_name: str) -> list[dict[str, Any]]:
    """Load persisted cron definitions for an app (used by CronService bridge).

    The return type is a promise to the caller, so it is enforced rather than
    assumed. ``app-crons.json`` lives in the app's INSTALL directory, which is
    ordinary user-writable state -- a hand-edit, a partial restore, or an app
    that writes its own file can leave valid JSON that is not a list of
    objects. That parses cleanly, so catching ``JSONDecodeError`` does not see
    it, and the value flows into ``register_app_crons_with_service``'s
    ``for d in defs: d.get("name", "")`` -- which raises ``AttributeError`` on
    a string (iterating a JSON object yields its keys) and ``TypeError`` on a
    scalar, from OUTSIDE the per-job ``try`` that makes one bad cron skippable.

    Two levels, because they fail differently:

    - a non-list top level is the whole file being wrong, and is treated
      exactly like the unreadable case above -- no definitions, app enables
      without crons.
    - a non-object ENTRY is one bad row among good ones, and is skipped the
      way an entry whose registration raises already is, so the remaining
      crons still register.
    """
    path = _app_crons_path(app_name)
    if not path.is_file():
        return []
    try:
        data = json.loads(read_bytes_with_retry(path).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        # A manifest that exists but cannot be read (for example one left torn by
        # an interrupted write) is logged at WARNING and treated as no crons, so
        # none of the app's scheduled jobs from it are registered.
        logger.warning(
            "App %s: cron manifest %s could not be read (%s); ignoring it",
            app_name,
            path,
            type(exc).__name__,
        )
        return []
    if not isinstance(data, list):
        logger.warning(
            "App %s: cron manifest %s is not a JSON array (%s); ignoring it",
            app_name,
            path,
            type(data).__name__,
        )
        return []
    defs = [entry for entry in data if isinstance(entry, dict)]
    if len(defs) != len(data):
        logger.warning(
            "App %s: cron manifest %s has %d entry/entries that are not JSON objects; skipping them",
            app_name,
            path,
            len(data) - len(defs),
        )
    return defs


def _resolve_and_vet_app_script(
    script: str,
    app_root: Path,
    vet_script_file: Callable[[str], str | None],
) -> tuple[str, str, str | None]:
    """Resolve an app cron's script against its bundle and scan its body.

    One function so ``register_app_crons_with_service`` can hand BOTH filesystem
    steps to a single ``asyncio.to_thread`` call: resolution stats the script and
    may walk the builtin manifest sources, and the body scan reads up to
    ``_MAX_SCRIPT_SCAN_BYTES``. Splitting them across two offloads would pay two
    thread hops per job for one logically atomic check.

    Returns ``(file_path, func_name, error)``. ``error`` is the body scan's
    refusal string, or ``None`` when the script passes. Resolution failures
    propagate as ``PermissionError``/``FileNotFoundError``/``ValueError`` for the
    caller's existing handler, which audits them as a path rejection -- a
    distinction the caller keeps, so the SEL trail still separates "path refused"
    from "body refused".

    ``vet_script_file`` is injected rather than imported here because the import
    is deferred at the call site to break the ``mcp_cron`` -> ... -> ``bridges``
    cycle, and re-importing it inside a worker thread would reopen that.
    """
    file_path, func_name = resolve_script_path(script, app_root=app_root)
    return file_path, func_name, vet_script_file(file_path)


#: The ``app-crons.json`` keys an app's manifest OWNS on its registered job --
#: the ones :func:`register_app_crons_with_service` re-applies, one by one, when
#: the entry's value for that key changes. ``name`` and ``app`` are the job's
#: identity, not its content. ``enabled`` is deliberately absent: the manifest
#: value is the INITIAL pause state only, and whether the job is paused afterwards
#: belongs to the person (``user_paused``) and to the failure auto-pause, so an
#: author flipping it does not count as a change and never overrides either.
#:
#: The stamp (:func:`app_cron_manifest_digest`) is KEYED, one ``key=digest`` per
#: entry here, so a key added later is simply missing from older stamps and
#: counts as changed on its own; the other keys keep their per-field history.
_MANIFEST_OWNED_CRON_KEYS: tuple[str, ...] = (
    "every",
    "cron_expr",
    "agent",
    "message",
    "command",
    "script",
    "agent_sequence",
    "env",
    "persistent_session",
    "silent",
    "timezone",
    "skip_dates",
    "folder",
    "timeout",
    "timeout_secs",
    "strict_schedule",
    "auto_pause_after_failures",
    "alert_after_failures",
    "hook",
)


#: Manifest-owned keys added after jobs already carried stamps without them,
#: with the value an entry that does not name the key means. A stamp lacking
#: one was written by a build that never sent the key, so whatever the job
#: holds for it is a person's choice; only a manifest value other than this
#: default is the author's change. Without it, the first pass after an upgrade
#: would reset a hand-set value on every app job to the default.
_LATE_KEY_DEFAULTS: dict[str, Any] = {
    "strict_schedule": False,
    "auto_pause_after_failures": None,
    "alert_after_failures": None,
    "hook": "",
}


#: Hex characters kept of each per-key sha256. 12 (48 bits) tells "the author
#: changed this field" from "did not" on one job's own history, which is the
#: only comparison ever made; the whole keyed stamp (~330 chars) then fits the
#: general short-string cap with room for the keys above to grow.
_FIELD_DIGEST_CHARS = 12


def _field_digest(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:_FIELD_DIGEST_CHARS]


def app_cron_manifest_digest(cron_def: dict[str, Any]) -> str:
    """The stamp :func:`register_app_crons_with_service` leaves on an app job.

    One ``key=digest`` (a short sha256 of the key's canonical JSON value) per
    manifest-owned key, joined with ``,`` -- so two definitions that spell the
    same thing stamp the same, and a later entry can be compared with the stamp
    FIELD BY FIELD: only the keys whose manifest value changed are re-applied,
    and a person's edit to a key the author never touched stays. Keyed rather
    than positional so a key added to ``_MANIFEST_OWNED_CRON_KEYS`` later is
    the only one an older stamp counts as changed. Computed over the
    DEFINITION, not the job: the job holds the resolved script path and the
    resolved folder id, which can differ between hosts for the same manifest.
    """
    return _join_stamp(_stamp_digests(cron_def))


def _stamp_digests(cron_def: dict[str, Any]) -> dict[str, str]:
    return {
        key: _field_digest(cron_def.get(key, _LATE_KEY_DEFAULTS.get(key)))
        for key in _MANIFEST_OWNED_CRON_KEYS
    }


def _stored_digest(stored: dict[str, str], key: str) -> str | None:
    """*key*'s digest in a readable stamp, reading a late key the stamp lacks as
    its default (see ``_LATE_KEY_DEFAULTS``)."""
    if key not in stored and key in _LATE_KEY_DEFAULTS:
        return _field_digest(_LATE_KEY_DEFAULTS[key])
    return stored.get(key)


def _join_stamp(digests: dict[str, str]) -> str:
    return ",".join(f"{key}={digests[key]}" for key in _MANIFEST_OWNED_CRON_KEYS)


def _stamp_fields(stamp: str) -> dict[str, str] | None:
    """The per-key digests a stored stamp holds, or None for a stamp this build
    cannot read (empty, or not ``key=digest`` pairs). A key this build knows
    that the stamp lacks is simply absent from the result, and so compares as
    changed; a key the stamp has that this build does not know is dropped."""
    if not stamp:
        return None
    fields: dict[str, str] = {}
    for part in stamp.split(","):
        key, sep, value = part.partition("=")
        if not sep or not value:
            return None
        if key in _MANIFEST_OWNED_CRON_KEYS:
            fields[key] = value
    return fields


def _manifest_job_fields(
    cron_def: dict[str, Any],
    *,
    command: str,
    script: str,
    folder_id: str,
    digest: str,
) -> dict[str, Any]:
    """The ``CronSDK`` keyword arguments one definition maps to, minus ``name``.

    One mapping for both the create and the re-apply path so the two cannot
    drift: a key carried on create but not on re-apply would be exactly the bug
    this exists to close. ``command``/``script`` are the vetted (and, for a
    script, resolved) values, ``folder_id`` the resolved Schedule-page folder.
    ``enabled`` is not here: see ``_MANIFEST_OWNED_CRON_KEYS``.
    """
    fields = dict(
        message=cron_def.get("message", ""),
        every_secs=cron_def.get("every"),  # JSON "every" -> Python "every_secs"
        cron_expr=cron_def.get("cron_expr"),
        agent=cron_def.get("agent") or "",
        command=command,
        script=script,
        agent_sequence=cron_def.get("agent_sequence") or None,
        env=cron_def.get("env") or None,
        persistent_session=bool(cron_def.get("persistent_session", False)),
        silent=bool(cron_def.get("silent", False)),
        # An empty timezone resolves to the config zone and then to UTC at fire
        # time, so a manifest that pins an hour meaningful only in one zone must
        # have it threaded here, not corrected by a second write.
        timezone=cron_def.get("timezone") or "",
        skip_dates=cron_def.get("skip_dates") or None,
        # 0 (or a def written before these keys existed) = the scheduler
        # default; CronService validates the pair.
        timeout=cron_def.get("timeout") or 0,
        timeout_secs=cron_def.get("timeout_secs") or 0,
        strict_schedule=bool(cron_def.get("strict_schedule", False)),
        # None (or a def written before the key existed) = the scheduler default.
        auto_pause_after_failures=cron_def.get("auto_pause_after_failures"),
        alert_after_failures=cron_def.get("alert_after_failures"),
        folder_id=folder_id,
        app_manifest_digest=digest,
    )
    # Only when set, so every other job's create is called as before.
    if cron_def.get("hook"):
        fields["hook"] = cron_def["hook"]
    return fields


#: The definition keys ``CronService.update_job`` has no branch for. They are the
#: fields the fire-time vet and a secret grant's pin bind to, so the scheduler
#: accepts them at creation only; a manifest change to one of them reaches the
#: job the way the app-kit manifest reference says it does, when the job is
#: recreated: a disable and enable of the app, or a code reload of a hook app
#: (``retire_app_crons_for_reload``).
_CREATE_ONLY_CRON_KEYS: tuple[str, ...] = ("command", "script", "agent_sequence", "env", "hook")


#: Manifest key -> the ``CronSDK.update_job_async`` keyword(s) it is applied
#: through. ``every`` and ``cron_expr`` are one schedule, so a change to either
#: sends both (the gate reads ``cron_expr`` first and falls back to ``every_secs``).
_UPDATE_KWARGS_FOR_KEY: dict[str, tuple[str, ...]] = {
    "every": ("every_secs", "cron_expr"),
    "cron_expr": ("every_secs", "cron_expr"),
    "agent": ("agent_id",),
    "message": ("message",),
    "persistent_session": ("persistent_session",),
    "silent": ("silent",),
    "timezone": ("timezone",),
    "skip_dates": ("skip_dates",),
    "folder": ("folder_id",),
    "timeout": ("timeout",),
    "timeout_secs": ("timeout_secs",),
    "strict_schedule": ("strict_schedule",),
    "auto_pause_after_failures": ("auto_pause_after_failures",),
    "alert_after_failures": ("alert_after_failures",),
}


def _changed_manifest_keys(job: Any, current: dict[str, str]) -> list[str]:
    """The manifest-owned keys whose entry digest differs from *job*'s stamp.

    A job whose stamp this build cannot read has no per-field history, so every
    key counts as changed.
    """
    stored = _stamp_fields(job.app_manifest_digest)
    if stored is None:
        return list(_MANIFEST_OWNED_CRON_KEYS)
    return [key for key in _MANIFEST_OWNED_CRON_KEYS if _stored_digest(stored, key) != current[key]]


def _unapplicable_in_place(job: Any, cron_def: dict[str, Any], changed: list[str]) -> list[str]:
    """The *changed* keys the update gate cannot apply to *job*.

    A create-only key (``_CREATE_ONLY_CRON_KEYS``), and a ``message`` the entry
    cleared while the job still holds one (the gate keeps the stored prompt on
    an empty value). Registration reports these as pending a re-enable; a code
    reload recreates the job instead (:func:`retire_app_crons_for_reload`).
    """
    return [
        key
        for key in changed
        if key in _CREATE_ONLY_CRON_KEYS
        or (key == "message" and not cron_def.get("message") and job.message)
    ]


async def _resync_app_cron(
    sdk: CronSDK,
    job: Any,
    cron_def: dict[str, Any],
    *,
    digest: str,
    command: str,
    script: str,
    folder_id: str,
) -> str:
    """Bring an already-registered app job up to its changed manifest entry.

    Precedence, per field: the manifest wins for a manifest-owned field whose
    MANIFEST value changed since the stamp (the author moved it), a person's
    edit wins for every other field (the author did not touch it, so the stamp
    and the entry agree there and nothing is sent), and the job's pause state
    (``enabled``/``user_paused``/``auto_paused``) is kept always -- it is the
    person's, or the failure auto-pause's, never the manifest's. A job whose
    stamp this build cannot read (none, or not ``key=digest`` pairs) has no
    per-field history, so every manifest-owned field counts as changed once; a
    stamp that merely lacks a key this build knows counts that key alone.

    In place, through ``CronSDK.update_job_async``, so the job keeps its id, run
    history, chat tab and every setting the manifest does not own (delivery
    channel, model, chat visibility, a secret grant). The job is never removed
    and recreated: a remove-then-add would lose it when the create gate refuses
    the replacement, and would reset those settings on every pass.

    Two kinds of change cannot be applied in place and are REPORTED instead,
    every pass, until the app is disabled and enabled (which rebuilds the job
    from the manifest): a key in ``_CREATE_ONLY_CRON_KEYS``, and a ``message``
    cleared to empty (the update gate keeps the stored prompt on an empty value,
    so stamping it as applied would hide a job still running obsolete
    instructions). The stamp written holds, for each such key, the digest of
    what the job ACTUALLY carries, never the entry's -- so the drift stays
    visible: every later pass sees the stamp differ, finds the same pending
    keys and reports them again. When that is ALL that differs, nothing is
    written, so a person's edits made in the meantime are not rewritten pass
    after pass.

    Returns ``"updated"``, ``"partial"`` (updated; a change is pending a
    re-enable), ``"pending"`` (nothing new to apply; a pending change was
    reported again), ``"stale"`` (another registrar re-stamped the job between
    this pass's snapshot and its locked write; nothing written) or
    ``"vanished"`` (gone before the locked write).
    """
    fields = _manifest_job_fields(
        cron_def, command=command, script=script, folder_id=folder_id, digest=digest
    )
    # The create-only keys as the JOB carries them, in manifest spelling where
    # the two coincide. ``script`` is the exception: the job holds the resolved
    # path, which no manifest spelling equals, so once it drifts it stays
    # visibly drifted until a disable/enable rebuilds the job.
    carried = {
        "command": job.command or "",
        "script": job.script or "",
        "agent_sequence": list(job.agent_sequence or []),
        "env": dict(job.env or {}),
        "hook": job.hook or "",
    }
    vetted = {
        "command": command or "",
        "script": script or "",
        "agent_sequence": list(cron_def.get("agent_sequence") or []),
        "env": dict(cron_def.get("env") or {}),
        "hook": cron_def.get("hook") or "",
    }

    current = _stamp_digests(cron_def)
    changed = _changed_manifest_keys(job, current)

    pending: list[str] = []
    applied = dict(current)
    for key in _unapplicable_in_place(job, cron_def, changed):
        if key in _CREATE_ONLY_CRON_KEYS:
            if carried[key] == vetted[key]:
                # The entry moved but what the job runs already matches it.
                continue
            applied[key] = _field_digest(carried[key])
        else:
            applied[key] = _field_digest(job.message)
        pending.append(key)
    applied_stamp = _join_stamp(applied)
    if pending and job.app_manifest_digest == applied_stamp:
        _report_pending_reenable(sdk.app_name, job.name, pending)
        return "pending"

    # The create-path fields in the update gate's spelling: ``agent`` is
    # ``agent_id`` there (the SDK's create path renames it on the way down).
    source = dict(fields)
    source["agent_id"] = source.pop("agent")
    update_kwargs: dict[str, Any] = {"app_manifest_digest": applied_stamp}
    for key in changed:
        if key in pending:
            continue
        for kwarg in _UPDATE_KWARGS_FOR_KEY.get(key, ()):
            update_kwargs[kwarg] = source[kwarg]
    # Spelled for the update gate, which differs from the create gate in three
    # more places: the create-only keys are never sent; a 0 wake budget is refused rather than read as the default, so
    # it becomes the explicit default build_job would store; and a short
    # interval is refused rather than raised to the floor, so it is clamped as
    # build_job clamps it, with cron_expr winning over every as build_job has it
    # win.
    if "timeout_secs" in update_kwargs:
        from kiro_crew.cron_service.model import HOOK_JOB_DEFAULT_TIMEOUT_SECS

        update_kwargs["timeout_secs"] = int(
            update_kwargs["timeout_secs"]
            or (HOOK_JOB_DEFAULT_TIMEOUT_SECS if job.hook else cron_seams._JOB_TIMEOUT_SECS)
        )
    # The update gate reads None as "leave it", so an entry that dropped one of
    # the two failure limits sends the default the create path would have stored.
    if update_kwargs.get("auto_pause_after_failures", 0) is None:
        update_kwargs["auto_pause_after_failures"] = cron_seams._AUTO_PAUSE_THRESHOLD
    if update_kwargs.get("alert_after_failures", 0) is None:
        update_kwargs["alert_after_failures"] = cron_seams._ALERT_AFTER_DEFAULT
    if "cron_expr" in update_kwargs:
        if update_kwargs["cron_expr"]:
            update_kwargs["every_secs"] = None
        elif update_kwargs["every_secs"]:
            update_kwargs["every_secs"] = max(
                int(update_kwargs["every_secs"]), cron_seams._MIN_INTERVAL_SECS
            )

    overwritten = _overwritten_fields(job, update_kwargs)
    # Read BEFORE the write: ``job`` is the store's own object, and the locked
    # update mutates it in place, so afterwards it carries the new stamp.
    had_stamp = _stamp_fields(job.app_manifest_digest) is not None
    stamp_read = job.app_manifest_digest
    try:
        # Compare-and-swap on the stamp this pass computed its fields from: the
        # snapshot was taken several awaited steps ago (vetting, folder lookup),
        # and a CLI enable or another registrar may have applied a manifest to
        # this job -- and a person may have edited it -- in between. Fields
        # computed against the old stamp would then overwrite those writes, so
        # the locked update refuses, and the next registration pass recomputes
        # from the record as it then stands.
        updated = await sdk.update_job_async(
            job.id, expect_app_manifest_digest=stamp_read, **update_kwargs
        )
    except CronPendingMismatch:
        logger.info(
            "App %s: cron %r was re-stamped by another registrar during this pass; "
            "left for the next registration to reconcile",
            sdk.app_name,
            job.name,
        )
        return "stale"
    if updated is None:
        # Gone between the snapshot and the locked write (a disable raced us):
        # nothing to bring up to date, and nothing to recreate here -- the
        # registrar that removed it owns what happens next.
        return "vanished"
    if overwritten:
        # Each replaced value, old and new, so a person whose Schedule-page edit
        # the manifest just overrode can see what moved and put it back. At
        # WARNING for a job with no readable stamp: that job may carry edits
        # made under the old rule (nothing recorded which manifest it came
        # from, so the whole entry is applied once) and this line is the only
        # record of what they were.
        logger.log(
            logging.INFO if had_stamp else logging.WARNING,
            "App %s: cron %r re-applied from its manifest%s: %s",
            sdk.app_name,
            job.name,
            "" if had_stamp else " (job predates the manifest stamp)",
            "; ".join(f"{key}: {old!r} -> {new!r}" for key, old, new in overwritten),
        )
    if pending:
        _report_pending_reenable(sdk.app_name, job.name, pending)
        return "partial"
    return "updated"


#: The longest a single old or new value is quoted in the re-apply log line. A
#: ``message`` may run to thousands of characters; the line is for a person
#: looking for what moved, not a backup of the field.
_OVERWRITE_LOG_VALUE_CHARS = 120


def _overwritten_fields(job: Any, update_kwargs: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    """``(field, old, new)`` for each update-gate field whose value this pass changes.

    Read against the job as it stands BEFORE the locked write, in the spelling
    the update gate stores (``every_secs``/``cron_expr`` live on the schedule;
    ``skip_dates`` None means ``[]``). The stamp itself is not a field a person
    edits and is left out.
    """
    schedule = job.schedule
    current: dict[str, Any] = {
        "message": job.message,
        "every_secs": schedule.every_secs if schedule.kind == "every" else None,
        "cron_expr": schedule.cron_expr if schedule.kind == "cron" else None,
        "agent_id": job.agent_id or "",
        "persistent_session": bool(job.persistent_session),
        "silent": bool(job.silent),
        "timezone": job.timezone or "",
        "skip_dates": list(job.skip_dates or []),
        "timeout": int(job.timeout or 0),
        "timeout_secs": int(job.timeout_secs),
        "strict_schedule": bool(job.strict_schedule),
        "auto_pause_after_failures": job.auto_pause_after_failures,
        "alert_after_failures": job.alert_after_failures,
        "folder_id": job.folder_id or "",
    }
    changed: list[tuple[str, Any, Any]] = []
    for key, old in current.items():
        if key not in update_kwargs:
            continue
        new = update_kwargs[key]
        if key == "skip_dates":
            new = list(new or [])
        elif key == "every_secs":
            # The update gate leaves an existing schedule alone on a falsy value
            # (a cron_expr entry sends None here), so None is "no change".
            if not new:
                continue
        elif key == "cron_expr" and not new:
            continue
        elif key == "cron_expr":
            from kiro_crew.cron_service.schedule import pin_random_cron_fields

            # The store keeps a random (``R``) field as this job's pick of it.
            new = pin_random_cron_fields(new, job.id)
        elif key == "message" and not new:
            # The gate skips an empty message (a command/script job has none).
            continue
        if old != new:
            changed.append((key, _clip(old), _clip(new)))
    return changed


def _clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > _OVERWRITE_LOG_VALUE_CHARS:
        return value[:_OVERWRITE_LOG_VALUE_CHARS] + "..."
    return value


def _report_pending_reenable(app_name: str, job_name: str, pending: list[str]) -> None:
    """Say, in the log and the SEL trail, that a manifest change is waiting on a re-enable.

    Emitted on EVERY registration pass while the drift stands, not once: a
    single line at one gateway start is the silent-mismatch shape this re-sync
    exists to remove.
    """
    logger.warning(
        "App %s: cron %r changed %s in its manifest; the scheduler cannot apply "
        "these to an existing job (accepted at creation only, or an empty value "
        "it does not store), so the job keeps its current value(s) until the app "
        "is disabled and enabled again",
        app_name,
        job_name,
        ", ".join(pending),
    )
    sel().log_api_access(
        caller="app_bridge",
        operation="app_cron_resync_pending_reenable",
        outcome="denied",
        resources=f"app={app_name} cron={job_name} fields={','.join(pending)}",
    )


def _admitted_app_cron_defs(app_name: str) -> tuple[list[dict[str, Any]], Path]:
    """The cron definitions the central execution decision admits for *app_name*,
    with the bundle root their ``script`` specs resolve against.

    Synchronous filesystem work (provenance lookup, the admission decision, the
    manifest or ``app-crons.json`` read), kept in one function so the registrar
    can hand all of it to a worker thread in one hop. No definitions when the
    app is denied, has no manifest, or declares no crons.
    """
    manifest, app_root = _registration_source(app_name)
    if _registration_denied(
        app_name,
        action="cron_register",
        app_root=app_root,
    ):
        return [], app_root
    if shipped_builtin_app_root(app_name) is not None:
        if manifest is None:
            return [], app_root
        defs, _ = _cron_defs_from_manifest(app_name, manifest)
        return defs, app_root
    return load_app_cron_defs(app_name), app_root


def _installed_manifest_cron_defs(app_name: str) -> list[dict[str, Any]] | None:
    """The cron definitions the app's installed manifest declares, or None when
    the manifest cannot be read or its ``crons`` is present but not a list of
    objects (the manifest parser drops what is not, so it would read as fewer
    crons). The shape check and the names come from one read of ``app.json``."""
    manifest, root = _registration_source(app_name)
    if manifest is None:
        return None
    try:
        raw = loads_user_json(read_bytes_with_retry(root / "app.json").decode("utf-8"))
        crons = raw.get("crons", []) if isinstance(raw, dict) else None
        if not isinstance(crons, list) or not all(isinstance(c, dict) for c in crons):
            return None
        manifest = AppManifest.from_dict(raw)
    except (OSError, ValueError, TypeError):
        return None
    return _cron_defs_from_manifest(app_name, manifest)[0]


#: Why an enable builds no missing job while the app's kept-jobs record is unreadable.
_KEPT_UNREADABLE = (
    "the id and pause its last disable kept could not be read; it is scheduled once they can be"
)


def _forget_kept_crons_if_none_declared(app_name: str) -> None:
    """Drop *app_name*'s kept cron jobs when its installed manifest declares no crons.

    Blocking. Kept when the manifest cannot be read, or declares crons the
    admission decision did not let through.
    """
    from kiro_crew.apps import kept_app_crons

    if kept_app_crons.read(app_name) and _installed_manifest_cron_defs(app_name) == []:
        try:
            kept_app_crons.forget(app_name)
        except OSError:
            logger.warning("App %s: could not drop its kept cron jobs", app_name, exc_info=True)


def _left_out_line(name: str, existing: Any, reason: str) -> str:
    """The line enable and Sync show for a cron entry registration did not apply."""
    what = "was not updated" if existing is not None else "was not scheduled"
    return f"cron {name!r} {what}: {reason}"


async def register_app_crons_with_service(
    app_name: str,
    cron_service: Any,
    refused: list[str] | None = None,
    *,
    create_folders: bool = True,
) -> list[str]:
    """Promote admitted app cron definitions into the running CronService.

    Third-party definitions come from the installed ``app-crons.json`` only
    after the central execution decision admits them. Shipped builtin jobs are
    rebuilt from their immutable package manifest so a mutable derivative cannot
    forge a trusted command.

    ASYNC: awaits ``CronSDK.add_job_async``, which offloads each store-lock spin
    to a worker thread — so this can be awaited directly on the gateway event
    loop (no ``asyncio.to_thread`` wrapper, no caller-side timer re-arm) without
    parking the loop. Timer arming is owned by CronService.

    Idempotent for an unchanged manifest, and the path a CHANGED manifest
    reaches an existing install by: every job carries a per-field stamp of the
    manifest entry it was built from (``app_manifest_digest``), and a job whose
    stamp equals the current entry's is left exactly as it is -- hand edits
    included. A job whose stamp differs is brought up to the manifest by
    :func:`_resync_app_cron` FIELD BY FIELD -- only the keys whose manifest
    value changed are sent, so a person's edit to a key the author never
    touched stays -- and re-stamped; a job with no readable stamp (created
    before it existed) takes the whole entry once. Its pause state is kept
    always, and a change the scheduler cannot apply in place (a create-only
    key, ``_CREATE_ONLY_CRON_KEYS``, or a message cleared to empty) waits for
    a disable/enable of the app and says so in the log and the SEL trail on
    every pass until then (the stamp records what the job carries for that
    key, not the entry, so the drift is never marked as applied).

    Returns the names of the jobs CREATED by this pass. A re-synced job is not
    new and is reported in the log and the SEL trail instead.

    *refused*, when given, receives one line per entry this pass refused or failed
    to write (:func:`_left_out_line`: the entry's name and the reason the log
    gives), so enable and Sync can show the person what to fix.

    ``create_folders=False`` is the gateway start's: a Schedule folder the manifest names
    and that does not exist leaves the job ungrouped. A folder appears when a person
    installs, enables or updates the app, never because the gateway was started.
    """
    if cron_service is None:
        return []

    # Off-loop: this coroutine is awaited on the gateway loop (app enable, app
    # update, gateway start), and admission walks the builtin app directories,
    # reads manifests and the installed app-crons.json. Inline that parks every
    # request and the heartbeat for the scan.
    defs, app_root = await asyncio.to_thread(_admitted_app_cron_defs, app_name)
    if not defs:
        # A version that declares no crons retires what its last disable kept; a
        # denied app, or a manifest that cannot be read, keeps it for the next enable.
        await asyncio.to_thread(_forget_kept_crons_if_none_declared, app_name)
        return []

    sdk = CronSDK(app_name, cron_service)
    # The id, pause, kind and run generation of each job the last disable removed, so
    # the job it rebuilds below is the same job, still paused if the owner paused it.
    # None: the record cannot be read, and no job is built new in place of its own.
    from kiro_crew.apps import kept_app_crons

    kept = await asyncio.to_thread(kept_app_crons.read, app_name)
    # A pending rebuild asks the store, not the service's cached jobs: a removal
    # another process made may not have reached the cache yet.
    listed = await sdk.list_jobs_async(include_disabled=True) if kept else sdk.list_jobs()
    existing_jobs = {j.name: j for j in listed}
    # The owner deleted these; a missing one is not re-created until the app's
    # disable or uninstall clears the record (``protected_app_state``).
    # Imported here so the bridges facade does not serve the module itself.
    from kiro_crew.apps import protected_app_state

    deleted = await asyncio.to_thread(protected_app_state.deleted_app_crons, app_name)

    # circular import: mcp_cron → security → ... → hooks_integration → bridges
    from kiro_crew.mcp_cron import (
        _command_cron_platform_refusal,
        _vet_script_file,
        _vet_shell_command,
    )

    newly_registered: list[str] = []
    resynced: list[str] = []
    left_out = refused if refused is not None else []
    for d in defs:
        name = d.get("name", "")
        if not name:
            continue
        existing = existing_jobs.get(name)
        if existing is None and name in deleted:
            continue
        if existing is None and kept is None:
            left_out.append(_left_out_line(name, None, _KEPT_UNREADABLE))
            continue
        digest = app_cron_manifest_digest(d)
        replacing = existing is not None and (existing.hook or "") != (d.get("hook") or "")
        if existing is not None and not replacing and existing.app_manifest_digest == digest:
            # Built from the manifest entry on disk now, so nothing in it is
            # news: whatever differs on the job is a hand edit, and it stays.
            continue
        command = d.get("command") or ""
        script = d.get("script") or ""
        # Security vetting: same checks as the MCP cron_add path
        if command:
            # Off-loop: a long command takes long to judge.
            err = await asyncio.to_thread(_vet_shell_command, command)
            err = err or _command_cron_platform_refusal()
            if err:
                logger.warning("App %s: cron %r command rejected: %s", app_name, name, err)
                left_out.append(_left_out_line(name, existing, err))
                sel().log_api_access(
                    caller="app_bridge",
                    operation="app_cron_command_vetted",
                    outcome="denied",
                    resources=f"app={app_name} cron={name}",
                    error=err,
                )
                continue
            sel().log_api_access(
                caller="app_bridge",
                operation="app_cron_command_vetted",
                outcome="allowed",
                resources=f"app={app_name} cron={name}",
            )
        if script:
            try:
                # Off-loop, for the same reason as the folder lookup below: this
                # coroutine is awaited on the gateway loop (app enable, gateway
                # start), and this step stats the script, may walk the builtin
                # manifest sources for the bundle, and reads up to
                # _MAX_SCRIPT_SCAN_BYTES (256 KiB) for the body scan. Inline that
                # parks every request and the heartbeat for its duration.
                #
                # `app_root` is bundle context the generic resolver cannot infer:
                # an app's manifest names its script RELATIVE to its own tree
                # ("job.py:run"), and this is that tree -- the immutable package
                # dir for a shipped builtin, the installed snapshot for a third
                # party, exactly as `_registration_source` chose it. Without it a
                # relative spec resolved against the gateway process's CWD, so
                # vetting looked for the file wherever the process happened to
                # start and denied the cron on every pass.
                file_path, func_name, err = await asyncio.to_thread(
                    _resolve_and_vet_app_script, script, app_root, _vet_script_file
                )
                if err:
                    logger.warning("App %s: cron %r script rejected: %s", app_name, name, err)
                    left_out.append(_left_out_line(name, existing, err))
                    sel().log_api_access(
                        caller="app_bridge",
                        operation="app_cron_script_vetted",
                        outcome="denied",
                        resources=f"app={app_name} cron={name}",
                        error=err,
                    )
                    continue
                # Persist the RESOLVED spec, not the manifest's relative one.
                # Every later consumer re-resolves `job.script` with no app
                # context -- the fire-time governance gate, the launcher, the
                # dashboard's source endpoint -- so a relative spec on the
                # record would be re-resolved against their CWD and reproduce
                # this very bug after registration had already passed.
                script = f"{file_path}:{func_name}"
                sel().log_api_access(
                    caller="app_bridge",
                    operation="app_cron_script_vetted",
                    outcome="allowed",
                    resources=f"app={app_name} cron={name}",
                )
            except (PermissionError, FileNotFoundError, ValueError) as exc:
                logger.warning("App %s: cron %r script path rejected: %s", app_name, name, exc)
                left_out.append(_left_out_line(name, existing, str(exc)))
                sel().log_api_access(
                    caller="app_bridge",
                    operation="app_cron_script_vetted",
                    outcome="denied",
                    resources=f"app={app_name} cron={name}",
                    error=str(exc),
                )
                continue
        try:
            # Resolve the manifest's folder NAME against existing Schedule-page
            # folders. cron_folders.json is dashboard-owned and rewritten
            # wholesale by its state, so this never writes it: a MISSING name is
            # created only through the dashboard's own folder service
            # (``cron_service.folder_creator``, set by the gateway's dashboard).
            # Without one (the CLI), at gateway start, or on any other error, the
            # job degrades to ungrouped with a logged warning rather than failing
            # the app's enable: the job matters more than its grouping.
            folder_id = ""
            folder_ref = d.get("folder") or ""
            if folder_ref:
                # Off-loop: the lookup reads and JSON-parses cron_folders.json,
                # and this coroutine is awaited on the gateway loop (app enable,
                # gateway startup), so a large or slow-to-read file would stall
                # every request and the heartbeat with it.
                found = await asyncio.to_thread(lookup_cron_folder_id, folder_ref)
                folder_id = found.folder_id
                creator = getattr(cron_service, "folder_creator", None)
                if create_folders and found.missing and inspect.iscoroutinefunction(creator):
                    folder_id, made_err = await creator(folder_ref)
                    found = found._replace(error=made_err)
                if found.error:
                    logger.warning(
                        "App %s: cron %r registered ungrouped: %s", app_name, name, found.error
                    )
            fields = _manifest_job_fields(
                d, command=command, script=script, folder_id=folder_id, digest=digest
            )
            enabled = bool(d.get("enabled", True))
            if replacing and existing is not None:
                # A change of kind (hook <-> other) is a new job; a pause carries over.
                # shortcut: the create's own vets run on the new fields first, in
                # memory, so a refused entry raises here and keeps the old job; a
                # store failure between the removal and the create still loses the
                # pause; upgrade to one locked replace in the store if that is ever seen.
                enabled = enabled and existing.enabled and not existing.user_paused
                cron_service._build_job(
                    **sdk._add_job_kwargs(name, approval_mode="", enabled=enabled, **fields)
                )
                if not await sdk.remove_job_async(existing.id):
                    continue
            elif existing is not None:
                how = await _resync_app_cron(
                    sdk,
                    existing,
                    d,
                    digest=digest,
                    command=command,
                    script=script,
                    folder_id=folder_id,
                )
                resynced.append(f"{name} ({how})")
                sel().log_api_access(
                    caller="app_bridge",
                    operation="app_cron_resync_job",
                    outcome="allowed",
                    resources=f"app={app_name} cron={name} how={how}",
                )
                continue
            # Atomic add-if-absent: the name check and the append happen under
            # one store lock (fresh _sync first), so a CLI enable racing the
            # gateway's own registration cannot persist duplicate jobs. The
            # existing_jobs snapshot above remains only a cheap fast path to
            # skip vetting for jobs already up to date; this call is the
            # authority.
            restore: dict[str, Any] = {}
            was = (kept or {}).get(name) if existing is None else None
            if was is not None and was["hook"] != (d.get("hook") or ""):
                # A change of kind is a new job, as on a live row; a pause carries over.
                enabled = enabled and not was["paused"]
            elif was is not None:
                # The owner's pause, or resume, outranks the manifest's initial state.
                # One generation above the removed row's, so a run of it that merges
                # late does not land on this job (``run_merge._merge_job_result``).
                enabled = not was["paused"]
                restore = {"job_id": was["id"], "run_generation": was["generation"] + 1}
            if restore:
                job = await sdk._add_job_if_absent_async(
                    restore, name=name, enabled=enabled, **fields
                )
            else:
                job = await sdk.add_job_if_absent_async(name=name, enabled=enabled, **fields)
            if job is None:
                # Lost the race (or already present): another registrar
                # persisted this name first. Correct outcome — not "new".
                continue
            newly_registered.append(name)
            sel().log_api_access(
                caller="app_bridge",
                operation="app_cron_kind_replaced" if replacing else "app_cron_add_job",
                outcome="allowed",
                resources=f"app={app_name} cron={name}",
            )
        except Exception as exc:
            logger.warning(
                "App %s: failed to register cron %r (%s): %s",
                app_name,
                name,
                type(exc).__name__,
                exc,
            )
            left_out.append(_left_out_line(name, existing, str(exc) or type(exc).__name__))
            sel().log_api_access(
                caller="app_bridge",
                operation="app_cron_kind_replaced" if replacing else "app_cron_add_job",
                outcome="failed",
                resources=f"app={app_name} cron={name}",
                error=str(exc),
            )

    if kept:
        # Used up: a rebuilt job holds its id and pause again, and a job the manifest
        # does not declare must not hand them to a later job of the same name. Only
        # a declared job this pass could not build keeps its entry for the next one.
        declared = {d.get("name", "") for d in defs}
        live = {j.name for j in await sdk.list_jobs_async(include_disabled=True)}
        left = {n: v for n, v in kept.items() if n in declared and n not in live}
        try:
            if left:
                await asyncio.to_thread(kept_app_crons.remember, app_name, left)
            else:
                await asyncio.to_thread(kept_app_crons.forget, app_name)
        except (OSError, ValueError):
            logger.warning("App %s: could not update its kept cron jobs", app_name, exc_info=True)

    if newly_registered:
        logger.info(
            "App %s: registered %d cron job(s) with scheduler: %s",
            app_name,
            len(newly_registered),
            ", ".join(newly_registered),
        )
    if resynced:
        logger.info(
            "App %s: re-applied a changed manifest to %d cron job(s): %s",
            app_name,
            len(resynced),
            ", ".join(resynced),
        )
    return newly_registered


def _keep_removed_manifest_crons(app_name: str, rows: list[Any]) -> None:
    """Add the manifest jobs a disable removed (*rows*) to *app_name*'s kept record. Blocking.

    A manifest job is a stamped one, or an unstamped one (made before stamps) the
    installed manifest names; a job the app made at runtime is its own to make
    again. An entry an earlier enable could not use yet stays while the manifest
    declares it (all stay when the manifest cannot be read). An
    unreadable record is replaced: what it held cannot be used, and left in place
    it would hold every job back. A failure is logged: the jobs are gone either
    way, and without the record they come back as the manifest declares them.
    """
    from kiro_crew.apps import kept_app_crons

    manifest_defs = _installed_manifest_cron_defs(app_name)
    declared = None if manifest_defs is None else {d.get("name") for d in manifest_defs}
    removed = {
        j.name: {
            "id": j.id,
            "paused": bool(j.user_paused),
            "hook": j.hook or "",
            "generation": j.run_generation,
        }
        for j in rows
        if j.app_manifest_digest or (declared is not None and j.name in declared)
    }
    try:
        pending = kept_app_crons.read(app_name) or {}
        keep = {n: e for n, e in pending.items() if declared is None or n in declared}
        keep.update(removed)
        if keep:
            kept_app_crons.remember(app_name, keep)
        elif pending:
            kept_app_crons.forget(app_name)
    except (OSError, ValueError):
        logger.warning(
            "App %s: could not record its cron jobs' ids and pauses", app_name, exc_info=True
        )


#: Apps whose post-reload cron rollback has not succeeded yet. The hook
#: reconciler adds an app when that removal fails (its next tick finishes it
#: before any enable runs). It lives here, beside the removal itself, so that
#: EVERY completed full removal clears it: the reconciler's own retry, a
#: dashboard disable and an uninstall all go through
#: :func:`deregister_app_crons_reporting_failures`.
pending_reload_cron_rollback: set[str] = set()


async def deregister_app_crons_reporting_failures(app_name: str, cron_service: Any) -> int:
    """Remove app-owned cron jobs, reporting EVERY failure to the caller.

    Same removal as :func:`deregister_app_crons_from_service`, which wraps this
    and is what most callers want. The difference is the disposition of an
    unexpected failure, and it exists because ``0`` is otherwise ambiguous: it is
    the honest answer for an app that owned nothing, and it is also what a write
    that never reached disk looks like from outside. A caller about to do
    something irreversible has to tell those apart, because the second case
    leaves still-ENABLED rows on disk that keep firing against an app directory
    that is gone.

    The rows cannot be re-counted to settle it either. A failing ``_save()``
    leaves the removed rows filtered out of the in-memory job list and only a
    reload restores them, so a post-hoc ``list_jobs`` reports the removal that
    did not persist.

    Returns the number of jobs removed. ``0`` from this function means the app
    owned no jobs, and nothing else.
    """
    if cron_service is None:
        return 0
    sdk = CronSDK(app_name, cron_service)
    try:
        # Each removed job as the store held it under the removal's lock, so the
        # next enable rebuilds the manifest ones under the same id and pause.
        rows: list[Any] = []
        sdk._removed_rows = rows
        removed = await sdk.remove_all_async()
        if rows:
            await asyncio.to_thread(_keep_removed_manifest_crons, app_name, rows)
        # Any completed full removal settles a rollback the hook reconciler still
        # owes this app. Without this, a dashboard disable that removed the jobs,
        # then a re-enable that registered fresh ones, would leave the marker set
        # and the reconciler's next tick would delete the new jobs.
        pending_reload_cron_rollback.discard(app_name)
        return removed
    except (CronStoreBusy, CronStoreUnreadable) as exc:
        logger.warning(
            "App %s: cron cleanup could not complete (%s): %s",
            app_name,
            type(exc).__name__,
            exc,
        )
        sel().log_api_access(
            caller="app_bridge",
            operation="app_crons_deregister",
            outcome="failed",
            resources=app_name,
            error=str(exc),
        )
        raise
    except Exception as exc:
        logger.warning(
            "App %s: failed to remove crons from scheduler (%s): %s",
            app_name,
            type(exc).__name__,
            exc,
        )
        sel().log_api_access(
            caller="app_bridge",
            operation="app_crons_deregister",
            outcome="failed",
            resources=app_name,
            error=str(exc),
        )
        raise


async def deregister_app_crons_from_service(app_name: str, cron_service: Any) -> int:
    """Remove app-owned cron jobs from the running CronService.

    Mirrors :func:`register_app_crons_with_service`. Uses :class:`CronSDK`,
    which only removes jobs tagged ``created_by="app:{app_name}"`` — other
    apps' jobs are unaffected.

    ASYNC: awaits ``CronSDK.remove_all_async``, which removes all owned jobs in
    ONE atomic ``CronService.remove_jobs_by_owner`` transaction (owned set
    selected against the in-lock reloaded on-disk state, store-lock spin
    offloaded to a worker thread) — all-or-nothing, never a partial removal that
    orphans still-ENABLED app jobs, and never a cache-only snapshot that could
    miss a cross-process creation. Awaitable directly on the gateway loop.

    Idempotent — safe to call when no jobs are registered (returns ``0``).
    Returns the number of jobs removed.

    Propagates :class:`CronStoreBusy` and :class:`CronStoreUnreadable`
    (re-raised) so a cleanup that could not complete is REPORTED to the
    disable/uninstall caller as a failure rather than masked as a successful ``0``
    while owned jobs stay enabled and keep executing. The two are siblings, not
    subclasses, so each needs naming: an unreadable store degrades to an empty job
    list, which is indistinguishable HERE from an app that owned nothing.

    An UNEXPECTED failure is reported as ``0``, which a caller must not read as
    "the app owned nothing" — the logging and the audit entry above are where that
    case is visible. A caller that has to tell the two apart, because what it does
    next cannot be undone, calls
    :func:`deregister_app_crons_reporting_failures` instead.
    """
    try:
        return await deregister_app_crons_reporting_failures(app_name, cron_service)
    except (CronStoreBusy, CronStoreUnreadable):
        raise
    except Exception:
        # Logged and audited by the call above; this frame only chooses the
        # disposition its own callers are written against.
        return 0


async def retire_app_crons_for_reload(
    app_name: str, cron_service: Any, *, dropped_only: bool = False
) -> int:
    """Remove the app's jobs that a code reload must not carry over, keep the rest.

    A reload swaps an enabled app's code in place (a Sync, or an out-of-process
    reinstall the hook reconciler picks up), and :func:`register_app_crons_with_service`
    runs right after it. A job the current manifest still declares is KEPT: its
    id, run history and enabled state survive, and registration brings its
    fields up to the manifest in place. Removing it here instead would hand the
    app a fresh job with no last run, which an app that catches up a missed run
    reads as "never ran".

    Removed, as a disable would remove them: jobs absent from the current manifest,
    and jobs the app created at runtime through ``ctx.cron`` (its new
    ``on_startup`` is what recreates those, so keeping them could duplicate them).
    A declared job with a change :func:`_unapplicable_in_place` names is removed
    too, so registration recreates it from the manifest and the reload applies
    a changed ``command``/``script``/``env``/``agent_sequence`` (or a cleared
    ``message``) at once. A job with no readable stamp counts every key as
    changed, so it is recreated as well. A runtime job carries no stamp, so one
    sharing a declared job's name is normally removed. A change to or from a
    hook job is the exception, even without a stamp: registration needs the
    old job to carry its pause to the replacement.

    ``dropped_only`` is for an app update, which re-runs no ``on_startup`` and
    recreates no job: it removes only the stamped manifest jobs the installed
    manifest does not declare, and keeps every declared job and every job the
    app made at runtime. It reads the declared names from the manifest itself,
    never from ``app-crons.json``, whose read failure means "no crons", and
    removes nothing when the manifest cannot be read or its ``crons`` is not a
    list of objects.

    Same failure contract as :func:`deregister_app_crons_reporting_failures`:
    ``CronStoreBusy`` and ``CronStoreUnreadable`` propagate. Returns the number
    of jobs removed.
    """
    if cron_service is None:
        return 0
    if dropped_only:
        manifest_defs = await asyncio.to_thread(_installed_manifest_cron_defs, app_name)
        if manifest_defs is None:
            return 0
        defs = manifest_defs
    else:
        defs, _ = await asyncio.to_thread(_admitted_app_cron_defs, app_name)
    declared = {str(d.get("name")): d for d in defs if d.get("name")}

    def keep(job: Any) -> bool:
        cron_def = declared.get(job.name)
        if dropped_only:
            return cron_def is not None or not job.app_manifest_digest
        if cron_def is None:
            return False
        if (job.hook or "") != (cron_def.get("hook") or ""):
            return True  # Registration replaces it and carries its pause.
        changed = _changed_manifest_keys(job, _stamp_digests(cron_def))
        return not _unapplicable_in_place(job, cron_def, changed)

    # ``keep`` runs inside the removal's store lock, on the reloaded jobs, so a
    # job another process wrote since this process last read the store is
    # judged by what is on disk.
    try:
        removed = await cron_service.remove_jobs_by_owner(f"app:{app_name}", keep=keep)
    except (CronStoreBusy, CronStoreUnreadable) as exc:
        logger.warning(
            "App %s: cron reload cleanup could not complete (%s): %s",
            app_name,
            type(exc).__name__,
            exc,
        )
        sel().log_api_access(
            caller="app_bridge",
            operation="app_crons_reload_retire",
            outcome="failed",
            resources=app_name,
            error=str(exc),
        )
        raise
    await end_removed_runs(cron_service, removed)
    sel().log_api_access(
        caller="app_bridge",
        operation="app_crons_reload_retire",
        outcome="completed",
        resources=f"app={app_name} removed={len(removed)}",
    )
    return len(removed)


async def disarm_app_crons_for_execution(
    app_name: str,
    cron_service: Any,
) -> int:
    """Atomically remove app-owned jobs with best-effort audit logging."""
    if cron_service is None:
        return 0
    removed = await cron_service.remove_jobs_by_owner(f"app:{app_name}", delete_history=True)
    await end_removed_runs(cron_service, removed)
    try:
        sel().log_api_access(
            caller="app_bridge",
            operation="app_crons_execution_disarm",
            outcome="completed",
            resources=f"app={app_name} removed={len(removed)}",
        )
    except Exception:  # noqa: BLE001 - cleanup verdict must survive audit failure
        logger.debug("app cron execution-disarm audit failed", exc_info=True)
    return len(removed)


def _cron_restore_denied(name: str, admitted: dict[str, int] | None = None) -> bool:
    """Whether the execution decision keeps *name*'s stored jobs from coming back.

    Blocking: it enumerates the shipped app directories and reads manifests.
    """
    _, root = _registration_source(name)
    return bool(
        _registration_denied(name, action="cron_boot_restore", app_root=root, admitted=admitted)
    )


def _judge_job_owners(owners: set[str] | None) -> tuple[set[str], list[str]]:
    """Every installed app's name, and the ones whose jobs may not come back. Blocking.

    Only an app that owns a job has one to lose, so no app outside *owners* is asked about.
    ``None`` is a job store that could not be read: every app may own one, and taking the
    first one's jobs off raises, which leaves the scheduler stopped.
    """
    from kiro_crew.apps.execution import audit_admitted_apps
    from kiro_crew.spec_rebuild_memo import one_rebuild

    admitted: dict[str, int] = {}
    with one_rebuild():
        enabled = {
            name: bool(app_info.get("enabled"))
            for app_info in list_apps(manifests=False)
            if (name := app_info.get("name", ""))
        }
        refused = [
            name
            for name, on in enabled.items()
            if (owners is None or name in owners)
            and (not on or _cron_restore_denied(name, admitted))
        ]
    audit_admitted_apps(admitted, action="cron_boot_restore", caller="app_bridge")
    return set(enabled), refused


async def reconcile_app_crons_for_execution(cron_service: Any) -> list[str]:
    """Disarm persisted app jobs before the gateway starts cron timers.

    ``CronService.create`` has loaded the durable store but has not armed its
    timer yet when this runs. Any cleanup failure propagates so the caller can
    leave the scheduler stopped rather than execute a denied job.
    """
    if cron_service is None:
        return []

    cron_owner_names: set[str] = set()
    for job in await cron_service.list_jobs_async(include_disabled=True):
        owner = str(getattr(job, "created_by", ""))
        if owner.startswith("app:") and owner != "app:":
            cron_owner_names.add(owner.removeprefix("app:"))
    try:
        cron_service.raise_if_store_unreadable()
        owners_known = True
    except CronStoreUnreadable:
        owners_known = False  # it lists as empty: every app may own a job
    if owners_known and not cron_owner_names:
        return []  # no app has a job to lose

    disarmed: list[str] = []

    # It reads each app's record, and this runs on the gateway boot path: off the loop.
    installed_names, refused = await asyncio.to_thread(
        _judge_job_owners, cron_owner_names if owners_known else None
    )

    def _has_record(name: str) -> bool:
        from kiro_crew.apps.manager import app_enabled_state

        if Path(name).name != name or name.startswith("."):
            return False
        enabled = app_enabled_state(name)
        if enabled is None:
            return True
        # Written after the listing: judged as a listed app is (``_judge_job_owners``).
        return enabled and not _cron_restore_denied(name)

    def _not_orphaned(names: list[str]) -> set[str]:
        """Those with a record after all, or whose cut update is still open.

        An update another process runs clears its own record once the app's is written, so
        the app's is looked at last: one that ends just now is seen on one of the two sides.
        """
        if not names:
            return set()
        from kiro_crew.apps.interrupted_updates import recorded_updates

        open_updates = recorded_updates()
        return {n for n in names if n in open_updates or _has_record(n)}

    async def _pause_app_crons(name: str) -> int:
        owner = f"app:{name}"
        paused = 0
        jobs = await cron_service.list_jobs_async(include_disabled=True)
        cron_service.raise_if_store_unreadable()
        for job in jobs:
            if str(getattr(job, "created_by", "")) == owner and job.enabled:
                if await cron_service.enable_job_async(job.id, False, expected_owner=owner):
                    paused += 1
        try:
            sel().log_api_access(
                caller="app_bridge",
                operation="app_crons_execution_pause",
                outcome="completed",
                resources=f"app={name} paused={paused}",
            )
        except Exception:  # noqa: BLE001 - the pause must survive audit failure
            logger.debug("app cron execution-pause audit failed", exc_info=True)
        return paused

    # An owner whose record is on disk but cannot be read is installed, just
    # unlisted: never an orphan. Admission cannot be confirmed without the
    # record, so a denied owner's jobs are paused rather than removed: nothing
    # fires (the timer runs enabled jobs only, and a repaired record re-enables
    # nothing) and the person's job settings survive. A readable record of an app
    # that is off or may not run is an ordinary owner below.
    # So is one whose killed update could not be undone yet (``apps.interrupted_updates``).
    candidates = sorted(cron_owner_names - installed_names)
    unreadable = await asyncio.to_thread(_not_orphaned, candidates)
    for app_name in candidates:
        if app_name in unreadable:
            if await asyncio.to_thread(_cron_restore_denied, app_name):
                paused = await _pause_app_crons(app_name)
                logger.warning(
                    "Boot: paused %d persisted cron(s) for app %s; its record could not " "be read",
                    paused,
                    app_name,
                )
                continue
            logger.warning(
                "App %s: keeping its persisted crons; its record exists but could not be " "listed",
                app_name,
            )
            continue
        reason = "orphaned app cron owner has no installed app"
        logger.warning(
            "App %s: denying persisted cron restore (cron_boot_restore): %s",
            app_name,
            reason,
        )
        try:
            sel().log_api_access(
                caller="app_bridge",
                operation="app_execution_admission",
                outcome="denied",
                resources=(f"app={app_name} action=cron_boot_restore " "provenance=unverified"),
                error=reason,
            )
        except Exception:  # noqa: BLE001 - denial must survive audit unavailability
            logger.debug("app execution denial audit failed", exc_info=True)

        removed = await disarm_app_crons_for_execution(app_name, cron_service)
        if removed:
            disarmed.append(app_name)
            logger.warning(
                "Boot: disarmed %d persisted cron(s) for orphaned app %s",
                removed,
                app_name,
            )

    for app_name in refused:
        removed = await disarm_app_crons_for_execution(app_name, cron_service)
        if removed:
            disarmed.append(app_name)
            logger.warning(
                "Boot: disarmed %d persisted cron(s) for inactive app %s",
                removed,
                app_name,
            )
    return disarmed
