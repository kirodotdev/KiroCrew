"""Durable on-disk store for dynamic-workflow runs.

The ``RunRegistry`` is in-memory and loop-affine; without this, every run (its
authored script, event stream, result, and resume cache) is lost on a gateway
restart. This store persists each run as ONE JSON file under ``workflows.dir`` so
that across restarts the ``/workflows`` list, ``workflow_result``, and
rerun / restart-subtree all keep working — and a successful run's script stays
reusable.

Layout: ``<workflows.dir>/runs/<run_id>.json`` — one self-contained file per run
(``RunHandle.to_store_json``). JSON only — never pickle/marshal. Writes are
atomic (temp file + ``os.replace``) so a crash mid-write can't corrupt a run file.

The store is a thin, side-effect-only persistence layer: the registry owns the
truth in memory and calls ``save``/``delete`` on changes; ``load_all`` rehydrates
on startup. Live checkpoint failures leave execution authoritative in memory and
are surfaced by the registry. Inventory or protected-binding recovery failures
propagate: an incomplete authorized inventory must not look like an empty one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import secrets
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from kiro_crew import platform_compat, windows_acl
from kiro_crew.atomic_write import (
    atomic_write,
    discard_replacement,
    on_event_loop,
    replace_with_retry,
)
from kiro_crew.config.paths import config_dir
from kiro_crew.execution_context import execution_from_record
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE
from kiro_crew.pinned_fs import fd_real_path
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

# Optional dependency (gate F1): the workflows engine must stay importable without
# the full app/config stack. Imported at module top via try/except so the
# top-level-imports rule is satisfied; ``None`` when config isn't available, in
# which case default_workflows_dir() falls back to config_dir()/workflows.
try:
    from kiro_crew.config.loader import KiroCrewConfig
except ImportError:  # pragma: no cover - config layer optional for standalone engine
    KiroCrewConfig = None  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)

WORKFLOW_LIBRARY_DIR_NAME = "workflow_library"

# Default subdirectory under the resolved workflows dir.
_RUNS_SUBDIR = "runs"


class WorkflowInventoryError(OSError):
    """Recovery cannot establish the complete authorized run inventory."""


def default_workflows_dir() -> Path:
    """Resolve ``workflows.dir`` (config key) with a per-user default.

    Honors the ``workflows.dir`` config entry when set; otherwise defaults to
    ``<config_dir>/workflows`` (e.g. ``~/.kiro/crew/workflows``, or the
    ``KIROCREW_HOME`` override used by the dev instance).
    """
    # KiroCrewConfig is an optional dependency resolved at module top (gate F1);
    # when present, honor workflows.dir, else fall back to config_dir()/workflows.
    if KiroCrewConfig is not None:
        try:
            cfg = KiroCrewConfig.load()
            configured = getattr(getattr(cfg, "workflows", None), "dir", "") or ""
            if configured:
                return Path(configured).expanduser()
        except Exception:  # noqa: BLE001 - config optional / may not declare the key yet
            logger.debug("workflows.dir config lookup failed; using default", exc_info=True)
    return config_dir() / "workflows"


def default_workflow_library_dir() -> Path:
    """Return the agent-protected global definition-library directory."""
    return config_dir() / WORKFLOW_LIBRARY_DIR_NAME


def _start_order(item: tuple[float, dict]) -> tuple[float, float]:
    """Load order: when the run was admitted, then when its file was last written.

    The registry lists runs newest first by insertion order, so loading by file
    mtime alone would put a long run that finished last above newer runs. The
    admission time is saved on the record, so it survives the rewrite that demotes
    an interrupted run. A record from before it was saved falls back to its first
    event's timestamp (read as an epoch, so every timestamp form compares on one
    scale), and a record with neither ranks by its write time.
    """
    mtime, obj = item
    admitted = obj.get("admitted_at")
    if isinstance(admitted, (int, float)) and not isinstance(admitted, bool):
        try:
            if math.isfinite(admitted) and admitted > 0:
                return (float(admitted), mtime)
        except OverflowError:  # an integer too large for a float is no time at all
            pass
    events = obj.get("events")
    first = events[0] if isinstance(events, list) and events else None
    ts = first.get("ts") if isinstance(first, dict) else None
    start = mtime
    if isinstance(ts, str):
        try:
            parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            start = parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            start = mtime
    return (start, mtime)


def _redact(obj):
    """Recursively redact credentials / exfiltration URLs in a JSON-able value
    before it touches disk (defense-in-depth, mirrors the broadcast/persist rule).

    A non-finite float becomes ``None``, so the file stays strict JSON. A file that
    already holds a bare ``Infinity`` still loads: ``json.load`` accepts the token,
    and the response redactor nulls it on the way out. A tuple is walked like a
    list, as ``json.dump`` writes it as one."""
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, str):
        s, _ = redact_exfiltration_urls(obj)
        s, _ = redact_credentials(s)
        return s
    if isinstance(obj, dict):
        return {k: _redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_redact(v) for v in obj]
    return obj


class WorkflowRunStore:
    """JSON-per-run durable store for workflow runs (one file per ``run_id``)."""

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self._base = Path(base_dir) if base_dir else default_workflows_dir()
        self._runs_dir = self._base / _RUNS_SUBDIR
        self._dacl_skip_warned = False

    @property
    def runs_dir(self) -> Path:
        return self._runs_dir

    def _ensure_dir(self) -> bool:
        try:
            self._runs_dir.mkdir(parents=True, exist_ok=True)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("workflow store: directory unavailable (%s)", type(exc).__name__)
            return False

    def _restrict_run_file(self, path: Path) -> None:
        """Make one run file owner-only without ever failing the save.

        Follows the calling-thread rule ``config.loader_document`` applies to
        ``config.json``: off the event loop (``RunRegistry.persist_async`` runs
        ``save`` in a worker thread) the Windows owner-only DACL is applied on any
        volume, because there is no loop to stall. On the loop (the registry's
        synchronous ``_persist`` hooks) a DACL write to a UNC or mapped-drive path
        costs an unbounded SMB round-trip, so a non-local volume keeps its
        inherited DACL and says so once per store. On POSIX this is
        ``chmod(0o600)`` either way.

        A lockdown failure is swallowed: persistence must never break a run, and
        the payload has already been through ``_redact``.
        """
        if not platform_compat.IS_POSIX and on_event_loop():
            try:
                local = windows_acl.volume_is_local(path)
            except Exception:  # noqa: BLE001 - an unknown volume is not a local one
                local = False
            if not local:
                if not self._dacl_skip_warned:
                    self._dacl_skip_warned = True
                    logger.warning(
                        "workflow store: run files are on a non-local volume and "
                        "this checkpoint is running on the event loop, so the "
                        "owner-only DACL was skipped to avoid stalling the loop "
                        "on SMB; checkpoints written off the loop still get it"
                    )
                return
        try:
            platform_compat.restrict_to_owner(path)
        except OSError as exc:
            logger.debug("workflow store: owner-only lockdown failed (%s)", type(exc).__name__)

    def _path_for(self, run_id: str) -> Path:
        # run_ids are gateway-generated (wf_NNNNNN) or wf_<hex>; sanitize defensively
        # so a malformed id can never escape the runs dir via path traversal.
        safe = "".join(c for c in run_id if c.isalnum() or c in ("_", "-"))
        # Sanitizing is lossy: distinct ids that differ only in stripped chars
        # (e.g. "wf/1" vs "wf1") would otherwise collapse to the same file and
        # clobber each other. When sanitization changed the id, disambiguate with
        # a short hash of the original so the mapping stays injective. Well-formed
        # ids are unchanged, so their on-disk paths are preserved.
        if safe != run_id:
            digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:12]
            safe = f"{safe}-{digest}" if safe else digest
        return self._runs_dir / f"{safe}.json"

    def save(self, run_id: str, store_json: dict) -> None:
        """Persist one run atomically; report failures to the registry's health view."""
        if not run_id:
            return
        execution = execution_from_record(store_json, required=False)
        if store_json.get("memory_mode", "persistent") != "persistent" or (
            execution is not None and execution.memory_mode != "persistent"
        ):
            return
        path = self._path_for(run_id)
        if not self._ensure_dir():
            raise OSError("Workflow run directory unavailable")
        try:
            redacted = _redact(store_json)
            redacted["source_is_original"] = bool(store_json.get("source_is_original")) and (
                redacted.get("source") == store_json.get("source")
            )
            payload = json.dumps(redacted, default=str)
        except Exception as exc:  # noqa: BLE001
            logger.debug("workflow store: serialization failed (%s)", type(exc).__name__)
            raise OSError("Workflow snapshot serialization failed") from None
        tmp: str | None = None
        try:
            # The temp gets a random name created O_EXCL beside the run file (plus
            # O_NOFOLLOW on POSIX), so a link planted there cannot redirect the write.
            if platform_compat.IS_POSIX:
                # Created 0600 and written through the descriptor that created it:
                # no name is opened or chmod-ed again, so nothing swapped in at the
                # temp's name (a link, a FIFO) is followed or blocks the save. No
                # fsync, as before: this runs on the event loop, and a flush of the
                # whole record there would stall every chat turn behind the disk.
                atomic_write(path, payload, mode=OWNER_ONLY_FILE_MODE)
            else:
                # Windows needs the owner-only DACL on the temp while it is still
                # empty (the mode is a no-op there), so the record never sits in a
                # file other local users can read; the rename keeps it. The record
                # is written through the handle that created the temp, held open
                # across the DACL step, so a file swapped in at the temp's name
                # after the lockdown never receives it.
                name = str(path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp"))
                flags = (
                    os.O_RDWR
                    | os.O_CREAT
                    | os.O_EXCL
                    | getattr(os, "O_BINARY", 0)
                    | getattr(os, "O_NOINHERIT", 0)
                )
                fd = os.open(name, flags, OWNER_ONLY_FILE_MODE)
                tmp = name
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    self._restrict_run_file(Path(tmp))
                    handle.write(payload)
                replace_with_retry(tmp, path)
        except Exception as exc:  # noqa: BLE001 - registry reports the durability failure
            logger.debug("workflow store: write failed (%s)", type(exc).__name__)
            if tmp is not None:
                try:
                    discard_replacement(tmp)
                except OSError:
                    pass
            raise OSError("Workflow checkpoint write failed") from None

    def delete(self, run_id: str) -> None:
        """Remove a run's file (e.g. when evicted from the in-memory registry)."""
        try:
            self._path_for(run_id).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            logger.debug("workflow store: delete failed for %s", run_id, exc_info=True)

    def load_all(self) -> list[dict]:
        """Return every persisted run's JSON, oldest first (see ``_start_order``).

        Bad/corrupt files are skipped individually. Inventory access failures
        propagate so startup cannot mistake an unreadable store for an empty
        one. The registry decides how to rehydrate interrupted runs.
        """
        roots = [self._runs_dir]
        out: list[tuple[float, dict]] = []
        for root in roots:
            try:
                try:
                    root_info = root.stat()
                except FileNotFoundError:
                    # Windows may report a missing path beneath a plain file.
                    # Only a missing tree under an existing directory is empty.
                    for ancestor in root.parents:
                        try:
                            ancestor_info = ancestor.stat()
                        except FileNotFoundError:
                            continue
                        if not stat.S_ISDIR(ancestor_info.st_mode):
                            raise NotADirectoryError(
                                "Workflow inventory ancestor is not a directory"
                            )
                        break
                    else:
                        raise OSError("Workflow inventory has no accessible ancestor")
                    continue  # A first boot has no persisted directory yet.
                if not stat.S_ISDIR(root_info.st_mode):
                    raise NotADirectoryError("Workflow run inventory is not a directory")
                resolved_root = root.resolve()
                files = list(root.glob("*.json"))
            except Exception as exc:
                logger.debug("workflow store: discovery root unavailable (%s)", type(exc).__name__)
                # Fail startup without exposing a private path or exception payload.
                raise OSError(
                    "Workflow run inventory unavailable; repair storage and restart"
                ) from None
            for f in files:
                try:
                    # Resolve the trusted root once, not each candidate: legitimate
                    # data-home aliases are allowed, redirects after this point are not.
                    # Validate and read the same inode, including its mtime. Workflow
                    # payloads exceed the small identity-record reader's size cap.
                    fd = platform_compat.open_file_no_reparse(f, nonblocking=True)
                    try:
                        info = os.fstat(fd)
                        opened = fd_real_path(fd)
                        if (
                            not stat.S_ISREG(info.st_mode)
                            or info.st_nlink != 1
                            or (
                                platform_compat.IS_POSIX
                                and info.st_uid != platform_compat.local_user_id()
                            )
                            or opened is None
                            or Path(opened) != resolved_root / f.name
                        ):
                            continue
                        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as stream:
                            obj = json.load(stream)
                    finally:
                        os.close(fd)
                    if not isinstance(obj, dict) or not isinstance(obj.get("run_id"), str):
                        continue
                    execution = execution_from_record(obj, required=False)
                    if obj.get("memory_mode", "persistent") != "persistent" or (
                        execution is not None and execution.memory_mode != "persistent"
                    ):
                        continue
                    out.append((info.st_mtime, obj))
                except WorkflowInventoryError:
                    raise
                except Exception as exc:  # malformed data grants no restored execution authority
                    logger.debug(
                        "workflow store: skip unreadable record %s (%s)",
                        hashlib.sha256(f.name.encode("utf-8", errors="surrogatepass")).hexdigest()[
                            :12
                        ],
                        type(exc).__name__,
                    )
        out.sort(key=_start_order)
        return [obj for _, obj in out]
