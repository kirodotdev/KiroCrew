"""An installed app's on-disk state, and the reads that must agree with it.

Where an app lives (``apps_dir``, ``app_dir``, ``app_data_dir``), its ``installed.json``
record (:class:`InstalledApp`), its approved ``permissions.api`` / ``permissions.events``
set, the fencing that withholds grants while an update has its tree moved aside
(``staged_app_grants``), the lifecycle result type (:class:`AppResult`) and the parsed
manifest of an installed app (``get_app_manifest``).

Part of the ``kiro_crew.apps.manager`` family: callers and tests reach every name here
as ``kiro_crew.apps.manager.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import errno
import json
import logging
import math
import os
import re
import stat
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple, Sequence

from kiro_crew import member_records
from kiro_crew.apps import protected_app_state
from kiro_crew.apps.execution import APP_NAME_RE
from kiro_crew.apps.host_exec_grants import revoke_host_exec
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.manifest_sections import BOT_GRANT_FAMILY
from kiro_crew.apps.point_grants import (
    explicit_only_grant_families,
    grant_source,
    point_grant_families,
)
from kiro_crew.apps.worker_auto_approve import WORKER_AUTO_APPROVE_GRANT_FAMILIES
from kiro_crew.apps.worker_auto_approve import revoke_app as revoke_worker_auto_approve
from kiro_crew.atomic_write import atomic_write, fsync_dir
from kiro_crew.config.loader import config_dir
from kiro_crew.jsonl_util import open_regular_nofollow
from kiro_crew.owner_only_files import ensure_directory

logger = logging.getLogger("kiro_crew.apps.manager")


APP_MANIFEST_FILENAME = "app.json"

INSTALLED_META_FILENAME = "installed.json"

# The approved ``permissions.api`` / ``permissions.events`` set, beside the
# record but in its own file so only the grant-owning paths ever write it.
APPROVED_GRANTS_FILENAME = "approved-grants.json"


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def apps_dir() -> Path:
    """Return the root directory for installed apps: ``~/.kiro/crew/apps/``."""
    return config_dir() / "apps"


def app_dir(name: str) -> Path:
    """Return the directory for a specific installed app.

    Raises ``ValueError`` for a name that is not one plain segment
    (``manifest_names.is_app_dir_name``): joined onto the apps folder it would name
    another app's tree or a path outside it.
    """
    # Function-local: a module-level name here is served by the manager facade.
    from kiro_crew.apps.manifest_names import is_app_dir_name

    if not is_app_dir_name(name):
        raise ValueError(f"not an app name: {name!r}")
    return apps_dir() / name


def _is_sidecar_entry(entry_name: str) -> bool:
    """Whether an ``apps_dir()`` entry is a gateway sidecar rather than an app.

    No admissible app name starts with a dot, and every working path the gateway
    puts beside an app directory does (``.<name>-update-{new,out,old}-<pid>-<hex>``,
    ``.<name>-update-inflight``, ``.<name>-data-tmp``). A retired tree still holds
    the app's previous ``installed.json``, so a walk that reads every entry's
    record lists the app twice. Every walk of ``apps_dir()`` skips these.
    """
    return entry_name.startswith(".")


#: How old the apps folder's mtime must be before a scan keyed on it is reused.
#: Filesystem timestamps are coarse (a kernel tick on Linux, 2 s on FAT), so two
#: changes inside one tick can leave the same mtime; a scan taken that soon after
#: the last change is not trusted.
_RECORDED_NAMES_SETTLE_NS = 3_000_000_000


class _FolderSignature(NamedTuple):
    st_dev: int
    st_ino: int
    st_mtime_ns: int


class _RecordedNames(NamedTuple):
    signature: _FolderSignature
    names: tuple[str, ...]


#: apps folder path -> its last scan.
_recorded_names_cache: dict[str, _RecordedNames] = {}

#: The signature of a cached scan that must not be reused; its names are still kept.
_STALE_SIGNATURE = _FolderSignature(-1, -1, -1)

#: Errors that mean an app entry or its record is not there (or not a directory).
_MISSING_RECORD_ERRNOS = frozenset((errno.ENOENT, errno.ENOTDIR, errno.ELOOP))


def _recorded_app_names(root: Path) -> tuple[str, ...]:
    """Sorted names of the entries under *root* that hold an ``installed.json``.

    The walk costs a stat per entry, and each stat gives up the GIL, so a folder of
    stray record-less entries makes every listing slow beside a busy thread. The
    result is reused while the folder's own stat is unchanged: adding, removing or
    renaming an entry moves its mtime, and ``_write_installed`` touches the folder
    so a record written into an existing entry moves it too. Callers still read
    each record, so an in-place edit, or a record removed, shows at once. An entry
    listed before stays listed while it exists, so a record moved aside and back
    shows at once too.

    shortcut: a record created inside an entry this process never listed, by
    anything other than ``_write_installed`` (a hand edit), is listed after the
    folder next changes.
    """
    try:
        st = root.stat()
    except OSError:
        return ()
    if not stat.S_ISDIR(st.st_mode):
        return ()
    settled = time.time_ns() - st.st_mtime_ns >= _RECORDED_NAMES_SETTLE_NS
    signature = _FolderSignature(st.st_dev, st.st_ino, st.st_mtime_ns)
    cached = _recorded_names_cache.get(str(root))
    if cached is not None and cached.signature == signature:
        return cached.names
    listed_before = frozenset(cached.names) if cached is not None else frozenset()
    names: list[str] = []
    skipped = 0
    inspection_failed = False
    with os.scandir(root) as entries:
        for entry in entries:
            if _is_sidecar_entry(entry.name):
                continue
            try:
                # Unlike Path.is_dir, DirEntry.is_dir raises on a symlink loop.
                if not entry.is_dir():
                    continue
            except OSError as exc:
                if exc.errno not in _MISSING_RECORD_ERRNOS:
                    inspection_failed = True
                continue
            if entry.name in listed_before:
                names.append(entry.name)
                continue
            try:
                record_st = os.stat(os.path.join(entry.path, INSTALLED_META_FILENAME))
            except OSError as exc:
                if exc.errno in _MISSING_RECORD_ERRNOS:
                    skipped += 1
                else:
                    inspection_failed = True
                continue
            if stat.S_ISREG(record_st.st_mode):
                names.append(entry.name)
            else:
                skipped += 1
    if skipped:
        logger.info("%s: skipped %d entries with no %s", root, skipped, INSTALLED_META_FILENAME)
    result = tuple(sorted(names))
    # A recent or incomplete scan is not reused, but its names are still kept.
    _recorded_names_cache[str(root)] = _RecordedNames(
        signature=signature if settled and not inspection_failed else _STALE_SIGNATURE,
        names=result,
    )
    return result


def app_data_dir(name: str) -> Path:
    """Return the app-scoped data directory: ``~/.kiro/crew/apps/{name}/data/``."""
    d = app_dir(name) / "data"
    ensure_directory(d)  # 0700 in the data home, apps/ and apps/<name>/ included
    return d


# ---------------------------------------------------------------------------
# Installed metadata
# ---------------------------------------------------------------------------

# Valid values for InstalledApp classification fields
_VALID_ORIGIN: frozenset[str] = frozenset({"builtin", "registry", "local", "external"})

_VALID_RESOURCES: frozenset[str] = frozenset({"gateway", "app"})

_VALID_LIFECYCLE: frozenset[str] = frozenset({"gateway", "app", "locked"})


def _read_enabled(data: dict[str, Any]) -> bool:
    """The one reading of ``enabled`` that every app reader shares.

    A JSON boolean is taken as is. A missing key reads as enabled, as before:
    every host writer stores a real bool, so only a hand-made record lacks it.
    Any other value (``"false"``, ``"true"``, ``0``, ``1``, ``null``) reads as
    DISABLED. ``bool()`` made any non-empty string enabled, so ``"false"``
    turned an app on; failing closed means an unclear value never runs an app.
    """
    if "enabled" not in data:
        return True
    value = data["enabled"]
    if isinstance(value, bool):
        return value
    logger.warning(
        "InstalledApp %s has a non-boolean enabled value %r: reading it as disabled",
        data.get("name", ""),
        value,
    )
    return False


def _read_schema_version(data: dict[str, Any]) -> int:
    """The one reading of ``schemaVersion`` that every app reader shares.

    A missing key reads as 1 so the legacy-migration branch runs. Every host
    writer stores a JSON integer; only a hand-made or corrupted record carries
    another shape. ``int()`` raises on a non-numeric string, a list or ``null``
    (TypeError/ValueError) and on a non-finite float (OverflowError, from a
    ``1e400`` or ``Infinity`` that ``json.loads`` parses to ``inf``), and that
    is the one field in ``from_dict`` whose coercion could escape -- unlike the
    string and boolean fields, which never raise -- so a damaged
    ``schemaVersion`` would crash a reader that another malformed field would
    not. Read an unusable value as 1 (forcing the migration pass), matching how
    ``enabled`` and the origin/lifecycle/resources fields degrade rather than
    raise.
    """
    if "schemaVersion" not in data:
        return 1
    value = data["schemaVersion"]
    if isinstance(value, bool):
        # A JSON bool is an int subclass; it is not a real schema version.
        value = None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        logger.warning(
            "InstalledApp %s has a non-integer schemaVersion %r: reading it as 1",
            data.get("name", ""),
            value,
        )
        return 1


def _read_not_before(data: dict[str, Any]) -> float:
    """``appTokensNotBefore`` as a float; a missing or unusable value is 0."""
    value = data.get("appTokensNotBefore", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    # NaN compares false with everything, so it would admit every token; a
    # non-finite cutoff refuses them all instead.
    try:
        cutoff = float(value)
    except OverflowError:  # an int too large for a float
        return math.inf
    return cutoff if math.isfinite(cutoff) else math.inf


class InstalledRecordShapeError(ValueError):
    """``installed.json`` parsed as JSON, but not as the object a record is.

    Raised rather than read as "not installed": an absent record lets install and
    cleanup paths treat the app's tree as a leftover, so a damaged one must stay
    visible as damaged.
    """


@dataclass
class InstalledApp:
    """Metadata persisted in ``installed.json`` for each installed app.

    Three orthogonal classification fields replace the old ``managed`` field:

    ``origin`` — where the app came from (set at install; a registry update rewrites it):
      - ``"builtin"``: baked into the Kiro Crew dashboard
      - ``"registry"``: installed from the curated app registry
      - ``"local"``: installed from a local directory path
      - ``"external"``: self-registered via SDK / API

    ``resources`` — who manages agent/skill/cron registration:
      - ``"gateway"``: Kiro Crew manages via bridges.py symlinks
      - ``"app"``: the app manages its own resource registration

    ``lifecycle`` — who manages updates and uninstall:
      - ``"gateway"``: Kiro Crew handles updates and uninstall
      - ``"app"``: the app handles its own updates
      - ``"locked"``: cannot be uninstalled (builtin only)
    """

    name: str = ""
    version: str = ""
    displayName: str = ""  # noqa: N815
    enabled: bool = True
    installedAt: str = ""  # noqa: N815
    updatedAt: str = ""  # noqa: N815
    source: str = ""  # concrete provenance: path, URL, "registry:name", "builtin"
    origin: str = "registry"  # builtin | registry | local | external
    resources: str = "gateway"  # gateway | app
    lifecycle: str = "gateway"  # gateway | app | locked
    schemaVersion: int = 2  # noqa: N815  — schema version for future migrations
    migratedTo: str = (
        ""  # noqa: N815  — target standalone app: "registry:{name}" or "standalone:{name}"
    )
    dev: bool = False  # dev mode: no-store UI serving + file-watch live reload
    # Whether this record has already received a default-on PROMOTION (see
    # ``_DEFAULT_ON_BACKFILL``).  Lives on the record rather than in a marker file
    # so it is written by the SAME atomic write that flips ``enabled``: two
    # separate writes have no correct ordering, since whichever goes first leaves
    # a window the other owns (a lost flag re-applies the promotion forever and
    # reverses the user's own disable; a flag that outlives a failed flip skips
    # the app forever and never delivers it).  A record created under the promoted
    # default is born ``True``: a first registration with ``defaultEnabled`` is
    # the promotion being received, so nothing is owed.  Meaningless-but-inert
    # (``False``) for every app that is not a promotion target.
    defaultOnBackfilled: bool = False  # noqa: N815
    # Structured install provenance, recorded for registry installs (see
    # ``set_app_provenance``).  ``source`` alone is a bare ``registry:<name>``
    # marker that re-resolves by name, so a same-named entry from a different
    # registry source could answer for this app; these fields pin WHICH source it
    # actually came from.  ``sourceUrl`` is the presence discriminator: empty
    # means a legacy record installed before provenance was captured (an empty
    # ``sourceRegistry`` is meaningful on its own — it denotes the bundled
    # catalog rather than a configured external registry).
    sourceUrl: str = ""  # noqa: N815  — git URL this app was installed from
    sourceRegistry: str = ""  # noqa: N815  — external registry id; "" = bundled catalog
    sourceCommit: str = ""  # noqa: N815  — commit SHA resolved in the source clone
    sourceSigner: str = ""  # noqa: N815  — verified signer id; "" = no verified signature
    # True while a newly declared session-control grant still needs a user
    # consent moment. Kept separate from ``enabled`` so a normal manual disable
    # never shows the re-consent warning.
    sessionApprovalConsentPending: bool = False  # noqa: N815
    # True once the owner consented to ``permissions.memberThreads``: set only
    # by an enable that recorded their consent while the manifest declared the
    # scope. A record from a host that ignored the scope never carries it, so an
    # app consented there reaches no member thread until the owner re-consents.
    memberThreadsConsented: bool = False  # noqa: N815
    # True once this app's approved set has been stored. Informational: the set
    # lives in the protected store (``apps.protected_app_state``), which alone
    # decides what is approved, because this file is writable from the app's
    # sandbox. The one-time import reads it to keep a record from before sets
    # were stored approving what its manifest declares.
    approvedGrantsStored: bool = False  # noqa: N815
    # Epoch seconds before which this app's tokens are refused. ``_write_installed``
    # moves it forward on every write that leaves the app disabled and on the
    # write that creates the record, so a token minted before a disable or before
    # an uninstall stays dead after the app is enabled or installed again. 0 on a
    # record from before the field existed: no cutoff.
    appTokensNotBefore: float = 0.0  # noqa: N815

    def validate_fields(self) -> list[str]:
        """Validate classification field values. Returns error list (empty = valid)."""
        errors: list[str] = []
        if self.origin not in _VALID_ORIGIN:
            errors.append(f"invalid origin: {self.origin!r}")
        if self.resources not in _VALID_RESOURCES:
            errors.append(f"invalid resources: {self.resources!r}")
        if self.lifecycle not in _VALID_LIFECYCLE:
            errors.append(f"invalid lifecycle: {self.lifecycle!r}")
        return errors

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v or isinstance(v, (bool, int))}

    def to_row_dict(self) -> dict[str, Any]:
        """``to_dict`` for an API row: without the gateway-internal token cutoff."""
        row = self.to_dict()
        row.pop("appTokensNotBefore", None)
        return row

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InstalledApp:
        if not isinstance(data, dict):
            raise InstalledRecordShapeError(
                f"installed record is a JSON {type(data).__name__}, not an object"
            )
        inst = cls(
            name=str(data.get("name", "")),
            version=str(data.get("version", "")),
            displayName=str(data.get("displayName", "")),
            enabled=_read_enabled(data),
            installedAt=str(data.get("installedAt", "")),
            updatedAt=str(data.get("updatedAt", "")),
            source=str(data.get("source", "")),
            origin=str(data.get("origin", "registry")),
            resources=str(data.get("resources", "gateway")),
            lifecycle=str(data.get("lifecycle", "gateway")),
            schemaVersion=_read_schema_version(data),
            migratedTo=str(data.get("migratedTo", "")),
            dev=bool(data.get("dev", False)),
            defaultOnBackfilled=bool(data.get("defaultOnBackfilled", False)),
            sourceUrl=str(data.get("sourceUrl", "")),
            sourceRegistry=str(data.get("sourceRegistry", "")),
            sourceCommit=str(data.get("sourceCommit", "")),
            sourceSigner=str(data.get("sourceSigner", "")),
            sessionApprovalConsentPending=bool(data.get("sessionApprovalConsentPending", False)),
            memberThreadsConsented=data.get(MEMBER_THREADS_CONSENT_KEY) is True,
            approvedGrantsStored=data.get("approvedGrantsStored") is True,
            appTokensNotBefore=_read_not_before(data),
        )
        # Migrate old "managed" field to new classification fields
        if inst.schemaVersion < 2 and "origin" not in data:
            old_managed = data.get("managed", "")
            if old_managed == "self":
                inst.origin = "external"
                inst.resources = "app"
                inst.lifecycle = "app"
            elif old_managed == "builtin":
                inst.origin = "builtin"
                inst.resources = "gateway"
                inst.lifecycle = "locked"
            elif old_managed in ("kirocrew", ""):
                # The coerced field, as read above: a non-string source must
                # classify, not crash the read.
                source = inst.source
                if source.startswith("registry:"):
                    inst.origin = "registry"
                elif source and not source.startswith("builtin"):
                    inst.origin = "local"
                else:
                    inst.origin = "registry"
                inst.resources = "gateway"
                inst.lifecycle = "gateway"
            inst.schemaVersion = 2
        errors = inst.validate_fields()
        if errors:
            logger.warning(
                "InstalledApp %s has invalid fields: %s — using defaults",
                inst.name,
                errors,
            )
            if inst.origin not in _VALID_ORIGIN:
                inst.origin = "registry"
            if inst.resources not in _VALID_RESOURCES:
                inst.resources = "gateway"
            if inst.lifecycle not in _VALID_LIFECYCLE:
                inst.lifecycle = "gateway"
        return inst


# ---------------------------------------------------------------------------
# Record lock: one writer of an app's installed.json at a time
# ---------------------------------------------------------------------------

# Every writer reads the record, changes it and replaces the whole file, so two
# writers that overlap lose one change (a dev-mode save landing after a widening
# update undoes its consent-pending mark). The lock is a SIDECAR outside the app
# directories, never installed.json: the record is replaced via os.replace, so a
# lock on it would sit on an inode the next writer never opens; and update_app
# moves the app's own entries out of its directory, so a lock there would move too.
_record_lock_state = threading.local()


def _record_lock_path(name: str) -> Path:
    # Outside apps/ so app listings and tree scans never meet a lock file.
    return config_dir() / "app-record-locks" / f"{name}.lock"


@contextmanager
def app_record_lock(name: str, *, timeout: float | None = None) -> Iterator[None]:
    """Hold *name*'s cross-process record lock; reentrant within one thread.

    POSIX ``flock`` / Windows ``msvcrt.locking`` via ``platform_compat.file_lock``,
    bounded and FAIL-CLOSED: a lock that cannot be taken raises, so no writer
    proceeds unserialized. A nested acquire in the same thread (a transaction
    calling ``_write_installed``) reuses the held lock instead of deadlocking on
    a second descriptor. *timeout* is how long to wait, ``file_lock``'s own ceiling
    when ``None``; 0 tries once.
    """
    held: dict[str, int] = getattr(_record_lock_state, "held", None) or {}
    _record_lock_state.held = held
    if held.get(name):
        held[name] += 1
        try:
            yield
        finally:
            held[name] -= 1
        return
    from kiro_crew import platform_compat

    path = _record_lock_path(name)
    ensure_directory(path.parent)
    fd = platform_compat.open_create_or_existing(path, os.O_RDWR)
    try:
        with platform_compat.file_lock(fd, exclusive=True, timeout=timeout):
            held[name] = 1
            try:
                yield
            finally:
                held.pop(name, None)
    finally:
        os.close(fd)


def holds_app_record_locks(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Release every record lock *fn* took with :func:`hold_app_record_lock`."""
    import functools
    from contextlib import ExitStack

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        stacks: list[ExitStack] = getattr(_record_lock_state, "stacks", None) or []
        _record_lock_state.stacks = stacks
        with ExitStack() as stack:
            stacks.append(stack)
            try:
                return fn(*args, **kwargs)
            finally:
                stacks.pop()

    return wrapper


def hold_app_record_lock(name: str) -> None:
    """Take *name*'s record lock until the enclosing ``@holds_app_record_locks`` returns.

    Called right before a writer first reads the record, so the lock spans its
    read, its checks and its write. Outside such a function it raises rather
    than run unserialized.
    """
    stacks = getattr(_record_lock_state, "stacks", None)
    if not stacks:
        raise RuntimeError("hold_app_record_lock needs an @holds_app_record_locks caller")
    stacks[-1].enter_context(app_record_lock(name))
    # A writer is changing the App until it lets the lock go: an unattended Crew API
    # call withdraws its approval while it does, or after it did
    # (``crew_api_grant.record_writer_active``, ``record_writes``).
    from kiro_crew.apps.crew_api_grant import (  # noqa: PLC0415
        record_writer_began,
        record_writer_ended,
    )

    record_writer_began(name)
    stacks[-1].callback(record_writer_ended, name)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _read_installed(
    name: str,
    *,
    manifest: AppManifest | Callable[[], AppManifest | None] | None = None,
    check_consent: bool = True,
) -> InstalledApp | None:
    """Read installed.json for an app, or None if not installed.

    *manifest* is the live manifest the caller already read. A permission
    check passes it so the pending decision uses the same manifest that
    showed the grant, rather than a second read that could differ. It may
    also be a reader from :func:`_manifest_reader`, which the consent check
    calls only when it needs the manifest and the caller then reuses, or one
    that only stats it (``staged_app_grants``, ``held_back_app_grants``); with
    that one, as with ``check_consent=False``, ``sessionApprovalConsentPending``
    is only the value decoded from the file.

    ``check_consent=False`` skips the consent check, and with it the manifest
    read that check can make, so ``sessionApprovalConsentPending`` is only the
    value decoded from the file, not the effective one (a record with no key
    reads False). It is for a caller that never reads that flag and hands the
    record to nobody who does: one that asks who owns the app, whether it is
    enabled, or its name. The owner's disable still applies.
    """
    from kiro_crew.apps import app_file_reads  # noqa: PLC0415 - not a facade name

    meta_path = app_dir(name) / INSTALLED_META_FILENAME
    if not meta_path.is_file():
        return None
    try:
        data = app_file_reads.record_json(meta_path)
        meta = InstalledApp.from_dict(data)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        logger.warning("Failed to read %s: %s", meta_path, exc)
        return None
    if check_consent and _session_approval_consent_unrecorded(name, data, manifest=manifest):
        meta.sessionApprovalConsentPending = True
    if meta.enabled and protected_app_state.owner_disabled(name):
        # The owner's disable stands outside the app's tree; this file can be
        # rewritten from the sandbox, so it never turns the app back on.
        meta.enabled = False
    return meta


SESSION_APPROVAL_PENDING_KEY = "sessionApprovalConsentPending"
MEMBER_THREADS_CONSENT_KEY = "memberThreadsConsented"


def _session_approval_consent_unrecorded(
    name: str,
    data: Any,
    *,
    manifest: AppManifest | Callable[[], AppManifest | None] | None = None,
) -> bool:
    """Whether a record predates the consent marker while its manifest needs one.

    Every record this host writes carries ``sessionApprovalConsentPending``
    (``to_dict`` keeps every bool), so a record without the key was written by a
    host that ignored ``permissions.sessionApproval``. If the live manifest
    declares that grant, nobody ever consented to it. Key absence is only read
    in this fail-closed direction: it makes the grant pending, never approved.

    The member-thread scope is held to the same rule. A record that holds the
    grant's consent (the key present, not pending) covers
    ``permissions.memberThreads`` only when it also says
    ``memberThreadsConsented``, which an enable records only while the
    manifest declares the scope. Without it -- a record consented on a host that
    ignored the scope, or a manifest that gained the scope outside an update --
    the consent never covered the scope, so the grant reads pending again.
    """
    if isinstance(data, dict) and SESSION_APPROVAL_PENDING_KEY in data:
        if data.get(SESSION_APPROVAL_PENDING_KEY) is True:
            return False
        if data.get(MEMBER_THREADS_CONSENT_KEY) is True:
            return False
        live = _live_manifest(name, manifest)
        return bool(live and live.permissions.sessionApproval and live.permissions.memberThreads)
    live = _live_manifest(name, manifest)
    return bool(live and live.permissions.sessionApproval)


def _live_manifest(
    name: str, manifest: AppManifest | Callable[[], AppManifest | None] | None
) -> AppManifest | None:
    """The manifest a caller passed, read through its reader, or read now."""
    if manifest is None:
        return get_app_manifest(name)
    if callable(manifest):
        return manifest()
    return manifest


def _credential_free_source_metadata(value: str) -> str:
    """Sanitize an explicit remote URI while preserving path/id metadata."""
    candidate = value.strip()
    if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*://", candidate) is None:
        return value

    # Deferred because ``apps.registry`` imports this module.
    from kiro_crew.apps.registry import _strip_git_target_userinfo

    return _strip_git_target_userinfo(candidate)


def _enabled_on_disk(meta_path: Path) -> bool:
    """Whether the record on disk reads enabled; an unreadable one reads as enabled.

    Used only to decide whether a write turns the app off, so the doubtful case
    records the disable rather than missing it.
    """
    if not os.path.lexists(meta_path):
        return False
    try:
        # No-follow, non-blocking, regular files only: the app can put a FIFO here.
        raw = member_records._read_regular_no_follow(meta_path)
        data = json.loads(raw.decode("utf-8")) if raw is not None else None
    except (OSError, ValueError):
        return True
    return not isinstance(data, dict) or _read_enabled(data)


#: Largest ``installed.json`` the token checks read; a real record is a few KB.
_RECORD_READ_CAP = 256 * 1024

#: How far past an app's token cutoff a mint stamps ``iat`` and a disable moves the cutoff.
_TOKEN_CUTOFF_STEP = 0.001

#: The furthest ahead of the clock a mint stamps ``iat``. Past it the cutoff is not a
#: clock that ran ahead (an app can write any value into its own record), and a floor
#: kept for good near a float's precision limit could not be stepped past.
_TOKEN_FLOOR_MAX_LEAD = 30 * 24 * 3600.0


def _read_record_bytes(path: Path) -> bytes:
    """*path*'s bytes through :func:`open_regular_nofollow`, capped at :data:`_RECORD_READ_CAP`.

    The app can replace its own record with a link, a FIFO or a huge file; each raises
    ``OSError`` here, and absence raises ``FileNotFoundError``.
    """
    with open_regular_nofollow(path, max_bytes=_RECORD_READ_CAP) as fh:
        return fh.read()


def _next_token_cutoff(name: str, meta: InstalledApp) -> float:
    """The ``appTokensNotBefore`` a write of *meta* stores.

    Never earlier than what is on disk, so a writer holding a record read before a
    disable cannot reopen tokens the disable closed. A write that leaves the app
    disabled, or that creates the record, moves it to now, past the old cutoff and past
    the name's token floor (``protected_app_state.token_floor``): a disabling write skips
    a floor it cannot read, and a creating write raises on it.
    """
    meta_path = app_dir(name) / INSTALLED_META_FILENAME
    try:
        on_disk = _read_not_before(json.loads(_read_record_bytes(meta_path).decode("utf-8")))
        exists = True
    except FileNotFoundError:
        on_disk, exists = 0.0, False
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        on_disk, exists = 0.0, True
    cutoff = max(meta.appTokensNotBefore, on_disk)
    if not exists:
        cutoff = max(cutoff, protected_app_state.token_floor(name))
    elif not meta.enabled:
        # The app can lower the cutoff in its own record, not the floor. An unreadable
        # floor is skipped, so no start-time rewrite of an off app stops on it.
        try:
            cutoff = max(cutoff, protected_app_state.token_floor(name))
        except (OSError, ValueError):
            logger.warning("%s: could not read its app token floor", name, exc_info=True)
    if not meta.enabled or not exists:
        # Past the old cutoff too: a token minted while it was ahead of the clock
        # carries an ``iat`` just past it (:func:`app_token_iat_floor`).
        cutoff = max(cutoff + _TOKEN_CUTOFF_STEP, time.time())
    return cutoff


def app_token_cutoff(name: str) -> float | None:
    """When *name*'s app tokens start being accepted, or None to refuse them all.

    None when the app is not installed, is disabled (its record says so, or the
    owner's disable stands in ``protected_app_state``), or its record cannot be
    read: an app token is honoured only while the app is on.
    Reads ``installed.json`` alone (no manifest), because the auth middleware
    calls it on every app-token request.
    """
    meta_path = app_dir(name) / INSTALLED_META_FILENAME
    try:
        data = json.loads(_read_record_bytes(meta_path).decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not _read_enabled(data):
        return None
    # The owner's disable stands outside the app's tree, which the app can rewrite.
    if protected_app_state.owner_disabled(name):
        return None
    return _read_not_before(data)


def app_token_iat_floor(name: str) -> float:
    """The least ``iat`` an app token minted for *name* now carries: just past its cutoff,
    or 0 when :func:`app_token_cutoff` has none.

    A disable written while the clock ran ahead leaves the cutoff in the future, and the
    enable keeps it, so a token stamped with the clock would be refused until the clock
    caught up. A later disable moves the cutoff past this floor, so such a token still
    dies with it. A floor ahead of the clock is first recorded as the name's token floor,
    which a record created later for the name starts past, so the token dies at an
    uninstall too. When that cannot be recorded, or the floor is more than
    :data:`_TOKEN_FLOOR_MAX_LEAD` ahead (an infinite cutoff included), this is 0 and the
    token is refused as before.
    """
    cutoff = app_token_cutoff(name)
    if cutoff is None:
        return 0.0
    floor = cutoff + _TOKEN_CUTOFF_STEP
    now = time.time()
    if floor > now:
        if floor - now > _TOKEN_FLOOR_MAX_LEAD:
            return 0.0
        try:
            protected_app_state.raise_token_floor(name, floor)
        except (OSError, ValueError):
            logger.warning("%s: could not record its app token floor", name, exc_info=True)
            return 0.0
    return floor


def _write_installed(
    name: str,
    meta: InstalledApp,
    *,
    session_approval_consent: bool = False,
    on_written: Callable[[], None] = lambda: None,
) -> None:
    """Write credential-free installed.json metadata for an app.

    *on_written* is called once the file is replaced: a later step here can still raise.

    ``session_approval_consent`` is True only on the write that records the
    owner's consent (``enable_app``). Without it, a record that has no consent
    key on disk keeps ``sessionApprovalConsentPending`` (see
    ``_session_approval_save_rule``).

    A raw clone/source URL is a transport capability, not durable app identity.
    Registry callers already pass credential-free provenance, but the external
    registration API also accepts a free-form ``source`` and direct Python
    callers can supply ``sourceUrl`` independently.  ``sourceUrl`` is always a
    Git coordinate and is sanitized unconditionally.  ``source`` and
    ``sourceRegistry`` are discriminated metadata (path/marker/id OR URL), so
    only an explicit remote URI is sanitized; treating arbitrary ``:...@...:``
    text as SCP would corrupt valid POSIX filenames.

    ``approvedGrantsStored`` is kept set while the app's stored set exists, so a
    writer holding a record read before the set was stored cannot clear it. A
    write that turns an enabled record off first records the owner's disable in
    the protected store. That write, the record and the folder's entry are synced to
    disk before this returns, so a power loss cannot turn the app back on.

    The import is deferred because ``apps.registry`` imports this module.
    """
    from kiro_crew.apps.registry import _strip_git_target_userinfo

    # The save rule's on-disk read and the replace run under the record lock,
    # so no other writer can land between them.
    with app_record_lock(name):
        # Deferred: a record write alone needs it, not an MCP helper's import.
        from kiro_crew.apps.session_approval_save import (  # noqa: PLC0415
            _session_approval_save_rule,
        )

        rule = _session_approval_save_rule(
            app_dir(name),
            pending=meta.sessionApprovalConsentPending,
            consented=session_approval_consent,
            meta_filename=INSTALLED_META_FILENAME,
            manifest_filename=APP_MANIFEST_FILENAME,
            key=SESSION_APPROVAL_PENDING_KEY,
            read_manifest=lambda: get_app_manifest(name),
        )
        credential_free_meta = replace(
            meta,
            appTokensNotBefore=_next_token_cutoff(name, meta),
            approvedGrantsStored=meta.approvedGrantsStored or _approved_grants_stored(name),
            sessionApprovalConsentPending=meta.sessionApprovalConsentPending or rule == "pending",
            source=_credential_free_source_metadata(str(meta.source or "")),
            sourceUrl=_strip_git_target_userinfo(str(meta.sourceUrl or "")),
            sourceRegistry=_credential_free_source_metadata(str(meta.sourceRegistry or "")),
        )
        body = credential_free_meta.to_dict()
        if rule == "unrecorded":
            body.pop(SESSION_APPROVAL_PENDING_KEY, None)
        meta_path = app_dir(name) / INSTALLED_META_FILENAME
        turning_off = not credential_free_meta.enabled and _enabled_on_disk(meta_path)
        if turning_off:
            # Recorded before the record says disabled, so no read in between
            # sees the app off on disk yet on in the protected store.
            protected_app_state.set_owner_disabled(name, True)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(meta_path, json.dumps(body, indent=2) + "\n", fsync=turning_off)
        on_written()
        # A record written into an existing entry does not move the apps folder's
        # mtime, which is what other processes key their listing on. Cached scans
        # here go stale but keep their names (see _recorded_app_names).
        for key, scan in list(_recorded_names_cache.items()):
            _recorded_names_cache[key] = scan._replace(signature=_STALE_SIGNATURE)
        from kiro_crew.apps import execution  # module, not name: the facade serves names

        execution.invalidate_shipped_builtin_apps()  # an install, update or re-registration
        try:
            os.utime(meta_path.parent.parent)
        except OSError:
            logger.warning(
                "could not touch %s; other processes may list stale apps", meta_path.parent.parent
            )
        # The credential masks the manifest declares must outlive it beside the data
        # (apps.credential_masks).
        from kiro_crew.apps.recorded_outcome import keep_declarations  # noqa: PLC0415

        keep_declarations(name)
        # REVOKE-ONLY: drop any host-exec grant whenever a write leaves the app
        # disabled, so no disable path (disable, widen-until-consent, update) can leave
        # a stale grant that still starts a pod. Deliberately never GRANTS here: this
        # chokepoint runs on the boot re-registration of builtins, which reads back
        # ``installed.json`` -- a file a sandboxed shell can forge -- so minting from
        # ``enabled`` here would let a forged record plus a restart produce a real
        # grant. Only an enable or an owner registration writes the grant.
        # No-op when no grant exists. See ``apps.host_exec_grants``.
        if not credential_free_meta.enabled:
            revoke_host_exec(name)
            # Same revoke-only rule for the app's worker auto-approve grants: one
            # minted while a disable was in flight ends once the record says so.
            revoke_worker_auto_approve(name)
            # And what the gateway's audit route kept for it (limiter, retry ids).
            from kiro_crew.apps.sel_routes import forget_app  # noqa: PLC0415

            forget_app(name)
        # Pause-or-narrow only, for the same reason: never makes or resumes a grant.
        # Deferred: keeps the Crew API grant code off the facade's import path.
        from kiro_crew.apps import crew_api_grant  # noqa: PLC0415

        crew_api_grant.after_record_write(name, credential_free_meta.enabled)
        # An enable, disable or manifest change decides whether the app may still
        # hide its open chats.
        from kiro_crew.apps.hidden_sessions import request_hiding_refresh

        request_hiding_refresh()
        if turning_off:
            fsync_dir(meta_path.parent)


# Grant families held back on a widening update. ``sessionApproval`` is a flag
# with its own disable-until-consent path below; these are entry lists. The
# point families (``contributes.linkPreviews`` and the other points, registered in
# ``point_grants``) follow; a stored set from before one existed does not carry it, and a missing family approves what the manifest declares, as a missing
# file does for an install that never stored one.
STAGED_GRANT_FAMILIES = ("api", "events", *point_grant_families())
#: Families every stored set carries; the others are absent from an older file.
_ALWAYS_STORED_FAMILIES = ("api", "events")
#: Families an older file that lacks them approves nothing in (``point_grants``).
_EXPLICIT_ONLY_FAMILIES = explicit_only_grant_families()


def _parse_approved_grants(raw: Any) -> dict[str, list[str]]:
    """Read the parsed contents of an approved-grants file, failing closed.

    Anything but a mapping approves nothing, so a damaged file holds the app to
    none of its declared api/events entries rather than to all of them.

    An explicit-only family the file lacks reads as empty, so every reader and
    writer (an approval, an update, a re-registration) starts it from nothing.
    """
    record = raw if isinstance(raw, dict) else {}
    parsed: dict[str, list[str]] = {}
    for family in STAGED_GRANT_FAMILIES:
        if (
            family not in _ALWAYS_STORED_FAMILIES
            and family not in _EXPLICIT_ONLY_FAMILIES
            and isinstance(raw, dict)
            and family not in record
        ):
            # Written before this family existed: no decision recorded for it.
            continue
        entries = record.get(family)
        parsed[family] = (
            [e for e in entries if isinstance(e, str)] if isinstance(entries, list) else []
        )
    return parsed


def _approved_grants_path(name: str) -> Path:
    """*name*'s approved set, in the gateway-only store (:mod:`apps.protected_app_state`)."""
    return protected_app_state.grants_path(name)


def _approved_grants_stored(name: str) -> bool:
    try:
        return _approved_grants_path(name).is_file()
    except (OSError, ValueError):
        return False


#: The stored form of "approves what the manifest declares": an install from before
#: approved sets existed, or an external registration from before
#: :data:`_AWAITING_MANIFEST_KEY`. The first read fixes it (:func:`_freeze_declared`).
_APPROVE_DECLARED_KEY = "approveDeclared"
_APPROVE_DECLARED_TEXT = json.dumps({_APPROVE_DECLARED_KEY: True}) + "\n"
#: An external registration that sent no manifest: nothing is approved until the
#: owner's registration route sends the first one, which approves what it declares.
#: Never fixed from the app's own ``app.json``, which an agent can write.
_AWAITING_MANIFEST_KEY = "awaitingManifest"
_AWAITING_MANIFEST_TEXT = json.dumps({_AWAITING_MANIFEST_KEY: True}) + "\n"


def _import_app_tree_grants() -> None:
    """Carry every app's set from its own tree into the protected store, once.

    The app-tree copy (``apps/<name>/approved-grants.json``) is read here and never
    again. A record that never stored a set keeps approving what its manifest
    declares, as it did; one that stored a set and lost the file approves nothing.
    The marker written at the end closes the carry-over, so a file planted in an app
    tree afterwards is never read. Not inside a sandbox, where the store is masked.

    Every writer of the store runs this first, and the whole pass holds
    :func:`protected_app_state.grants_import_lock`, so an owner's approval is never
    overwritten by an importer that read the store before it.
    """
    if member_records._inside_sandbox() or protected_app_state.grants_imported():
        return
    with protected_app_state.grants_import_lock():
        if not protected_app_state.grants_imported():
            _import_app_tree_grants_locked()


def _disabled_before_upgrade(name: str, meta_path: Path) -> bool:
    """Whether the import must record *name* as owner-disabled.

    True for a record reading ``enabled: false``, and for one that cannot be read
    (fail closed: the owner enables it again). A built-in still owed its default-on
    promotion is left to ``backfill_default_on_builtins``, which turns it on, or, for
    a folded one, to the carry that reads it as on.
    """
    try:
        raw = member_records._read_regular_no_follow(meta_path)
        data = json.loads(raw.decode("utf-8")) if raw is not None else None
    except (OSError, ValueError, RecursionError):
        return True
    if not isinstance(data, dict):
        return True
    if _read_enabled(data):
        return False
    # Deferred: manager_builtins imports this module.
    from kiro_crew.apps.builtins import _FOLDED_PROMOTED_BUILTINS
    from kiro_crew.apps.manager_builtins import _DEFAULT_ON_BACKFILL

    # A folded built-in's record still owed the promotion is read as on when its
    # switch is carried over (``manager_builtins.folded_switch_state``), so it is
    # not recorded as the owner's disable here either.
    owed_promotion = (
        (name in _DEFAULT_ON_BACKFILL or name in _FOLDED_PROMOTED_BUILTINS)
        and data.get("source") == "builtin"
        and data.get("defaultOnBackfilled") is not True
    )
    return not owed_promotion


def _import_app_tree_grants_locked() -> None:
    # Deferred, as ``approved_manifest_permissions`` defers it: the MCP servers' listing
    # path imports this module.
    from kiro_crew.apps.unattended_grant import GRANT_FAMILY as UNATTENDED  # noqa: PLC0415

    root = apps_dir()
    entries = sorted(root.iterdir()) if root.is_dir() else []
    for entry in entries:
        name = entry.name
        if _is_sidecar_entry(name) or not APP_NAME_RE.fullmatch(name) or not entry.is_dir():
            continue
        meta_path = entry / INSTALLED_META_FILENAME
        if not meta_path.is_file():
            continue
        if _disabled_before_upgrade(name, meta_path):
            # A disable from an older build lives only in this app-writable file.
            protected_app_state.set_owner_disabled(name, True)
        if protected_app_state.read_grants_text(name) is not None:
            continue
        # Both files are in the app's tree: read no-follow, non-blocking, regular
        # files only, so a FIFO or a link planted there cannot stall the import.
        legacy_path = entry / APPROVED_GRANTS_FILENAME
        # A set that is lost, unreadable or not a mapping approves nothing in EVERY
        # family: ``{}`` would leave the point families out, and a family left out
        # approves what the manifest declares.
        nothing: dict[str, list[str]] = {family: [] for family in STAGED_GRANT_FAMILIES}
        grants: dict[str, list[str]] | None
        if not os.path.lexists(legacy_path):
            grants = None
        else:
            try:
                raw = member_records._read_regular_no_follow(legacy_path)
                grants = (
                    _parse_approved_grants(json.loads(raw.decode("utf-8")))
                    if raw is not None
                    else nothing
                )
            except (OSError, ValueError, RecursionError):
                grants = nothing
        if grants is None:
            try:
                raw = member_records._read_regular_no_follow(meta_path)
                stored = (
                    json.loads(raw.decode("utf-8")).get("approvedGrantsStored") if raw else True
                )
            except (OSError, ValueError, AttributeError, RecursionError):
                stored = True
            if stored is not True:
                protected_app_state.write_grants_text_locked(name, _APPROVE_DECLARED_TEXT)
                continue
            grants = nothing
        # The owner approves these families only on the app's page, so a file in the
        # app's tree never carries one over. Nor an unattended grant, for any app: no
        # build wrote this family to an app tree, so a file there that names it is not
        # the owner's (a built-in's start carries the stored one, ``builtin_approved_grants``).
        never_carried = (*_OWNER_APPROVED_FAMILIES, UNATTENDED)
        grants = {**grants, **{family: [] for family in never_carried}}
        # Nor the pods lifecycle entry or one for the app's own Bots: no build wrote
        # them to an app tree; the owner approves them only where a card or the page named them.
        from kiro_crew.apps.crew_api_grant import without_unshown_bot_entries  # noqa: PLC0415
        from kiro_crew.apps.pods_grant import without_unshown_lifecycle  # noqa: PLC0415

        grants = without_unshown_bot_entries(without_unshown_lifecycle(grants, None), None)
        protected_app_state.write_grants_text_locked(name, _approved_grants_text(grants))
    protected_app_state.mark_grants_imported()


def _read_approved_grants(name: str) -> dict[str, list[str]] | None:
    """Read *name*'s approved set from the protected store, failing closed.

    Always a set with every family. A missing, unreadable or unparsable set approves
    nothing. A set stored as "approve what is declared", or one written before a
    family existed, is fixed once to what the manifest declares at this first read
    (:func:`_freeze_declared`), so a later write to the agent-writable manifest
    widens nothing. A set holding a value that is not a list of strings is never fixed:
    it approves only the entries it names, and no read changes the file. A built-in's
    ``pods`` entry and the ``api`` entries its host-grants row holds read as approved only
    where the owner approved them on the app's page (``builtin_owner_held``).
    """
    return _approved_grants(name, strict=False)


def _approved_grants(name: str, *, strict: bool, partial: bool = False) -> dict[str, list[str]]:
    """:func:`_read_approved_grants`; when *strict*, a set that cannot be read or
    parsed whole (*partial*: at all) raises instead of approving nothing."""
    nothing: dict[str, list[str]] = {family: [] for family in STAGED_GRANT_FAMILIES}
    try:
        _import_app_tree_grants()
        text = protected_app_state.read_grants_text(name)
    except (OSError, UnicodeDecodeError, ValueError):
        if strict:
            raise
        # A constant message: the name and the error text derive from stored data.
        logger.warning("Failed to read an app's approved set; it approves nothing")
        return nothing
    if text is None:
        # No set in the store: nothing is approved. The app's own tree is never
        # read, so a file written there grants nothing.
        return nothing
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        if strict:
            raise
        return nothing
    from kiro_crew.apps.crew_api_grant import holds_malformed_value  # noqa: PLC0415

    malformed = holds_malformed_value(raw, STAGED_GRANT_FAMILIES)
    if malformed and strict and not partial:
        # Parsing drops such a value, so a writer would store the set without it.
        raise ValueError("an approved set holds a value that is not a list of entries")
    if isinstance(raw, dict) and raw.get(_AWAITING_MANIFEST_KEY) is True:
        return nothing
    parsed = (
        None
        if isinstance(raw, dict) and raw.get(_APPROVE_DECLARED_KEY) is True
        else _parse_approved_grants(raw)
    )
    if malformed:
        # Never fixed to the manifest: storing it would erase the value that parsing drops,
        # so a family the set lacks approves nothing and the file stays as it is.
        parsed = {**nothing, **(parsed or {})}
    elif parsed is None or not all(family in parsed for family in STAGED_GRANT_FAMILIES):
        parsed = _freeze_declared(name, text, parsed)
    # Function-local, so this facade owner gains no module name (``_facade_mirror``).
    from kiro_crew.apps.builtin_owner_held import without_unconsented  # noqa: PLC0415

    # A built-in's held entry counts only where its owner approved it on the app's page.
    return without_unconsented(name, parsed)


def _freeze_declared(
    name: str, text: str, parsed: dict[str, list[str]] | None
) -> dict[str, list[str]]:
    """Store, once, what a set that defers to the manifest approves right now.

    *parsed* is ``None`` for "approve what is declared" (an install from before
    approved sets, carried over by the import); otherwise it lacks the families it
    was written before. Each such family takes what the manifest declares at this
    read, which is what it granted until now, and the result is stored, so a later
    write to the agent-writable ``app.json`` is held back like any other widening.
    An explicit-only family takes nothing even then: no owner saw it in a prompt
    before approved sets existed, so it waits for the owner's approval.
    A built-in gets here only when its start reads a legacy set, to carry the owner's
    unattended approval (``manager.builtin_approved_grants``); that start then stores
    its shipped set over the result.

    Nothing is stored inside a sandbox, during an update's tree swap, without a
    readable manifest, or when the stored set changed since *text* was read; each
    of those reads approves only what the set itself records.
    """
    base = dict(parsed or {})
    recorded = {family: list(base.get(family, ())) for family in STAGED_GRANT_FAMILIES}
    if member_records._inside_sandbox() or _tree_swap_state(name)[0]:
        return recorded
    manifest = get_app_manifest(name)
    if manifest is None:
        return recorded
    declared = _declared_grant_entries(grant_source(manifest))
    # An explicit-only family is approved only by entries a stored set names, so a
    # set that defers to the manifest approves nothing in it (``point_grants``).
    frozen = {}
    for family in STAGED_GRANT_FAMILIES:
        if family in base:
            frozen[family] = base[family]
        elif family in _EXPLICIT_ONLY_FAMILIES:
            frozen[family] = []
        else:
            frozen[family] = declared[family]
    try:
        # The app's write lock, which every write of its set holds (``write_grants_text``),
        # in any thread or process: nothing an owner stores, and no uninstall's
        # removal, can land between this comparison and this write.
        with protected_app_state.grants_write_lock(name):
            if protected_app_state.read_grants_text(name) != text:
                return recorded
            protected_app_state.write_grants_text_locked(name, _approved_grants_text(frozen))
    except (OSError, ValueError):
        logger.warning("Could not store an app's approved set; it approves what it records")
        return recorded
    return frozen


def _effective_approved_grants(name: str, meta: InstalledApp | None) -> dict[str, list[str]] | None:
    """*name*'s approved set as *meta* (its install record) qualifies it.

    A missing file approves what the manifest declares (``None``) only for a
    record that has never stored a set. Once one was stored, a missing file
    approves nothing: it is a file an update's tree swap has not put back yet,
    or one that was lost, and neither is the owner's approval.
    """
    del meta  # the store alone decides; the record's flag is app-writable
    return _read_approved_grants(name)


def _approved_grants_text(grants: dict[str, list[str]]) -> str:
    body = {
        family: list(grants.get(family, ()))
        for family in STAGED_GRANT_FAMILIES
        if family in _ALWAYS_STORED_FAMILIES or family in grants
    }
    return json.dumps(body, indent=2) + "\n"


def _write_approved_grants(name: str, grants: dict[str, list[str]] | None) -> None:
    """Atomically store *name*'s approved set; ``None`` removes it (nothing approved).

    Only the grant-owning paths call this: install, update, registration and
    an owner approval. Every other record write leaves the set alone because it
    never touches this file.
    """
    _import_app_tree_grants()
    protected_app_state.write_grants_text(
        name, None if grants is None else _approved_grants_text(grants)
    )


def _write_approve_declared(name: str) -> None:
    """Store "approves what the manifest declares" for *name* (the pre-set form)."""
    _import_app_tree_grants()
    protected_app_state.write_grants_text(name, _APPROVE_DECLARED_TEXT)


def _write_awaiting_manifest(name: str) -> None:
    """Store that *name* was registered without a manifest (:data:`_AWAITING_MANIFEST_KEY`)."""
    _import_app_tree_grants()
    protected_app_state.write_grants_text(name, _AWAITING_MANIFEST_TEXT)


def _approved_grants_snapshot(name: str) -> str | None:
    """The stored set's text, for a writer that may have to put it back."""
    _import_app_tree_grants()
    return protected_app_state.read_grants_text(name)


def _restore_approved_grants(name: str, snapshot: str | None) -> None:
    _import_app_tree_grants()
    protected_app_state.write_grants_text(name, snapshot)


def _declared_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """``api``/``events`` entries from a manifest's permissions (object or raw dict)."""
    declared: dict[str, list[str]] = {}
    for family in STAGED_GRANT_FAMILIES:
        if isinstance(permissions, dict):
            entries = permissions.get(family)
        else:
            entries = getattr(permissions, family, None)
        declared[family] = (
            [e for e in entries if isinstance(e, str) and e] if isinstance(entries, list) else []
        )
    return declared


#: Families an install or a first registration never approves on its own: the install
#: prompt does not show them, so they wait for the owner on the app's page like an
#: update's new entries. ``bots``: the owner decides which Bots an app reaches.
#: ``browserSites``: the pages the app's own agent drives the browser on unasked.
#: ``browser``: the verbs ``ctx.browser`` and ``BrowserView`` use on its own slots' tabs.
#: ``browserRecipes``: the fixed clicks Crew runs on the app's own agent's tab.
#: ``browserRecipeWatch``: the separate yes for a watch recipe to run by itself.
#: ``agentTools``: a third-party app's agent tools. An install approves only the
#: entries its trust card listed (``install_app(agent_tools_consent=...)``).
#: ``harnessRequirements``: the guarantees an app's runs may require, which may move
#: such a run off the owner's default harness.
#: ``hosts``: machines the app launches in the owner's cloud account, which bill them. An
#: install approves it only where its card showed it (``hosts_grant.approved_on_install``).
#: ``ownerActions``: what an app's tools may ask the owner to do. An install approves only
#: the kinds its card listed (``owner_actions_manifest.approved_kinds_on_install``).
_OWNER_APPROVED_FAMILIES = (
    BOT_GRANT_FAMILY,
    "browserSites",
    "browser",
    "kiroOperations",
    "browserRecipes",
    "browserRecipeWatch",
    "agentTools",
    "harnessRequirements",
    "hosts",
    "ownerActions",
)


def _turned_off(name: str, tools: Any) -> frozenset[str] | None:
    """What the owner of *name* turned off: from *tools* when the caller has it, else read."""
    if tools is not None:
        return tools.revoked
    return protected_app_state.revoked_agent_tools_or_none(name)


def _card_approved_agent_tools(
    name: str, declared: Any, consent: Any, *, tools: Any = None
) -> list[str]:
    """The declared ``agentTools`` entries an install card's *consent* approves.

    Only entries the card listed and the manifest declares, and never a tool the
    owner turned off on the app's page (``read_revoked_agent_tools``): that tool
    waits for the owner's turn-on. A revoked list that cannot be read approves none;
    an on-loop caller passes the *tools* it resolved off-loop (``_widening_entries``).
    """
    shown = {e for e in consent if isinstance(e, str)}
    revoked = _turned_off(name, tools)
    if revoked is None:
        return []
    return [
        e
        for e in (declared or {}).get("agentTools", ())
        if e in shown and e.partition("@")[0] not in revoked
    ]


def _consented_grant_entries(permissions: Any, shown: Any = None) -> dict[str, list[str]]:
    """What an install or a first registration approves: the declared entries, less
    every :data:`_OWNER_APPROVED_FAMILIES` family, which starts empty.

    The ``pods`` lifecycle entry (``pods_grant.LIFECYCLE_ENTRY``) is approved only when
    *shown*, the entries the owner's trust card listed and sent back, names it: a CLI
    install, a registration and a card rendered by a dashboard from before the entry
    show no text naming start, restart and delete, so it waits on the app's page, as does a
    ``crewApi`` entry for the app's Bots *shown* omits (``without_unshown_bot_entries``).
    """
    from kiro_crew.apps.crew_api_grant import without_unshown_bot_entries  # noqa: PLC0415
    from kiro_crew.apps.pods_grant import without_unshown_lifecycle  # noqa: PLC0415

    declared = _declared_grant_entries(permissions)
    consented = {
        family: [] if family in _OWNER_APPROVED_FAMILIES else entries
        for family, entries in declared.items()
    }
    return without_unshown_bot_entries(without_unshown_lifecycle(consented, shown), shown)


def _approved_grants_after_manifest_change(
    *,
    existing_approved: dict[str, list[str]] | None,
    old_permissions: Any,
    new_permissions: Any,
) -> dict[str, list[str]]:
    """Return the approved set to store after an update or re-registration.

    The baseline is what the owner approved. A record from before the field
    approves what the replaced manifest declared; with no readable replaced
    manifest there is no known approval, so the baseline is empty. The result
    keeps only baseline entries the new manifest still declares: an entry the
    new manifest adds is not approved, and one it drops must be approved again
    if a later version brings it back.
    """
    old_declared = _declared_grant_entries(old_permissions) if old_permissions is not None else {}
    if existing_approved is not None:
        # A family the stored set predates approves what the replaced manifest declared.
        # An explicit-only family is never absent here (``_parse_approved_grants``).
        baseline = {
            family: (
                existing_approved[family]
                if family in existing_approved
                else old_declared.get(family, [])
            )
            for family in STAGED_GRANT_FAMILIES
        }
    else:
        baseline = old_declared
    declared = _declared_grant_entries(new_permissions)
    baseline_sets = {family: set(baseline.get(family, ())) for family in STAGED_GRANT_FAMILIES}
    return {
        family: [e for e in declared[family] if e in baseline_sets[family]]
        for family in STAGED_GRANT_FAMILIES
    }


def _held_back_entries(
    approved: dict[str, list[str]] | None, permissions: Any
) -> dict[str, list[str]]:
    """Declared api/events entries the approved set does not cover."""
    declared = _declared_grant_entries(permissions)
    if approved is None:
        return {family: [] for family in STAGED_GRANT_FAMILIES}
    held: dict[str, list[str]] = {}
    for family in STAGED_GRANT_FAMILIES:
        # One set per family: a link-preview provider may list any number of hosts.
        granted = set(approved[family]) if family in approved else None
        held[family] = [] if granted is None else [e for e in declared[family] if e not in granted]
    # The pods lifecycle entry waits only where ``ctx.pods.cli`` can run.
    from kiro_crew.apps.pods_grant import without_unneeded_lifecycle  # noqa: PLC0415

    return without_unneeded_lifecycle(held)


def _widening_entries(
    name: str,
    approved: dict[str, list[str]] | None,
    permissions: Any,
    *,
    tools: Any,
) -> dict[str, list[str]]:
    """The held-back entries that make an update or re-registration widen *name*'s grants.

    ``agentTools`` counts only the tools the app's page offers to approve, read from
    *tools* (``app_agent_tools.tool_approval``, built by the caller for the record it
    writes or reads): none of a first-party app, none of an adopted app's ceiling, none
    of a block approval could never turn on, and no tool the owner turned off (an off
    switch, not a new permission), none at all when the revoked list is unreadable.
    *tools* reads provenance only when tools are held back, so an off-loop caller
    resolves it first.
    """
    held = _held_back_entries(approved, permissions)
    if not held.get("agentTools"):
        return held
    if not tools.third_party:
        held.pop("agentTools", None)
    else:
        held["agentTools"] = [e for e in held["agentTools"] if tools.offers(e)]
    return held


#: The phases of ``update_app``'s sibling trees: the new tree it builds, the old
#: root entries while it moves them out, and those entries once all are out.
UPDATE_TREE_PHASES = ("new", "out", "old")

UPDATE_STAGING_DIRNAME = ".kirocrew-update"  #: holds those trees; sealed for every sandboxed spawn


def _update_tree_prefix(name: str, phase: str) -> str:
    """Name prefix of *name*'s ``update_app`` sibling tree in *phase*."""
    return f".{name}-update-{phase}-"


def _keep_mark(staging: Path, name: str, stem: str) -> Path:
    """The file in *staging* saying the old files of *stem*'s swap of *name* are kept."""
    return staging / f".{name}-keep-{stem}"


def _update_retired_tree_prefix(name: str) -> str:
    """Name prefix of the tree holding *name*'s old root entries once all are out."""
    return _update_tree_prefix(name, "old")


# Tree-swap fencing for this process. ``update_app`` holds a swap open from
# before it moves an app's old entries out until their retired tree is gone. Each
# swap start and end takes the next value of a process-wide sequence; an app's
# last value is kept in a bounded LRU, and its in-flight count only while one
# is open. A grant read that sees a swap in flight, or a change across its
# reads, grants nothing.
_TREE_SWAP_LAST_CAP = 256

# (swaps in flight, the app's last sequence value, the process sequence)
_SwapState = tuple[int, int | None, int]

_tree_swap_guard = threading.Lock()

_tree_swap_seq = 0

_tree_swaps_active: dict[str, int] = {}

_tree_swap_last: OrderedDict[str, int] = OrderedDict()

_tree_swap_trees: dict[str, list[tuple[Path, ...]]] = {}  # open swaps' trees: all the seal trusts


def _tree_swap_mark(name: str, delta: int) -> None:
    """Record a swap start (+1) or end (-1) for *name*; caller holds the guard."""
    global _tree_swap_seq
    _tree_swap_seq += 1
    active = _tree_swaps_active.get(name, 0) + delta
    if active > 0:
        _tree_swaps_active[name] = active
    else:
        _tree_swaps_active.pop(name, None)
    _tree_swap_last[name] = _tree_swap_seq
    _tree_swap_last.move_to_end(name)
    while len(_tree_swap_last) > _TREE_SWAP_LAST_CAP:
        _tree_swap_last.popitem(last=False)


@contextmanager
def _tree_swap(name: str, trees: tuple[Path, ...] = ()) -> Iterator[None]:
    with _tree_swap_guard:
        _tree_swap_mark(name, 1)
        _tree_swap_trees.setdefault(name, []).append(trees)
    try:
        yield
    finally:
        with _tree_swap_guard:
            _tree_swap_mark(name, -1)
            held = _tree_swap_trees.get(name, [])
            if trees in held:
                held.remove(trees)
            if not held:
                _tree_swap_trees.pop(name, None)


def _tree_swap_paths(name: str) -> tuple[Path, ...]:
    """Staging trees this process's open swaps of *name* made, never one found on disk."""
    with _tree_swap_guard:
        return tuple(p for trees in _tree_swap_trees.get(name, ()) for p in trees)


def _tree_swap_state(name: str) -> _SwapState:
    """``(in flight, last sequence value, process sequence)`` for *name*."""
    with _tree_swap_guard:
        return (_tree_swaps_active.get(name, 0), _tree_swap_last.get(name), _tree_swap_seq)


def _tree_swap_spanned(before: _SwapState, after: _SwapState) -> bool:
    """Whether a swap of the app was in flight at, or ran between, two states.

    An app whose last value is absent at both ends may have had it evicted in
    between; that takes at least ``_TREE_SWAP_LAST_CAP`` sequence steps.
    """
    if before[0] or after[0] or before[1] != after[1]:
        return True
    return after[1] is None and after[2] - before[2] >= _TREE_SWAP_LAST_CAP


def _update_marker_dir(name: str) -> Path:
    """Directory that exists while any process's update of *name* is in flight."""
    return app_dir(name).parent / f".{name}-update-inflight"


class _UpdateMarker:
    """One update's token in ``_update_marker_dir``, held across the tree swap.

    Each update adds its own file and, when done, removes it and then the
    directory, which stays while another update still holds a token. A reader
    asks one question of the directory -- does it exist -- so the check is a
    single stat rather than a listing. A crash leaves the directory behind,
    which only withholds grants from an app with nothing else on disk.
    """

    def __init__(self, token: Path) -> None:
        self._token = token

    @classmethod
    def hold(cls, name: str) -> _UpdateMarker:
        root = _update_marker_dir(name)
        token = root / f"{os.getpid()}-{os.urandom(4).hex()}"
        for _attempt in range(8):
            root.mkdir(parents=True, exist_ok=True)
            try:
                token.touch(mode=0o600, exist_ok=False)
            except FileNotFoundError:
                # Another update's cleanup removed the directory in between.
                continue
            return cls(token)
        raise OSError(f"could not mark the update of {name!r} in progress")

    def __enter__(self) -> _UpdateMarker:
        return self

    def __exit__(self, *_exc: object) -> None:
        try:
            self._token.unlink()
        except OSError:
            logger.warning("Could not remove update marker %s", self._token, exc_info=True)
        try:
            self._token.parent.rmdir()
        except OSError:
            pass  # another update still holds a token, or the directory is gone


def _update_in_progress(name: str) -> bool:
    """Whether an update of *name* (in any process) may have its tree moved aside."""
    try:
        return os.path.lexists(_update_marker_dir(name))
    except (OSError, ValueError):
        return True


def staged_app_grants(
    name: str, family: str, read_declared: Callable[[], Sequence[str] | None]
) -> list[str]:
    """Return *name*'s declared ``permissions.<family>`` entries that are approved.

    The enforcement points (``token_auth._app_api_allowlist``,
    ``ws_event_scope._read_declared_events``, the hook context) grant exactly
    this: declared by the live manifest (*read_declared*, ``None`` when there is
    none) and in the app's approved-grants file, both read fresh. An install
    whose record has never stored the file approves what is declared. An app
    with nothing on disk passes the declared entries unchanged (callers gate on
    installation themselves); an app directory without a readable record, or
    a tree an update has moved aside and not yet replaced, is not evidence of
    approval and grants nothing.
    """
    granted = _staged_app_grants(name, family, read_declared, _effective_approved_grants)
    return [] if granted is None else granted


def _known_app_grants(
    name: str, family: str, read_declared: Callable[[], Sequence[str] | None]
) -> list[str] | None:
    """:func:`staged_app_grants`, but ``None`` where it grants nothing because the
    approval cannot be read: an update has the tree moved aside or swaps it during the
    read, the app's files are there without a readable record, or the stored set
    cannot be read or parsed. Any other answer is the owner's approval."""
    try:
        return _staged_app_grants(
            name, family, read_declared, lambda app, _meta: _approved_grants(app, strict=True)
        )
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _staged_app_grants(
    name: str,
    family: str,
    read_declared: Callable[[], Sequence[str] | None],
    read_set: Callable[[str, InstalledApp], dict[str, list[str]] | None],
) -> list[str] | None:
    """:func:`staged_app_grants` with *read_set* as the approved-set read, and ``None``
    where it grants nothing for a reason other than what the owner approved."""
    swap_before = _tree_swap_state(name)
    if swap_before[0]:
        return None
    declared = read_declared()
    if declared is None:
        return None

    # The store alone decides what is approved, so the record's consent check gets a
    # reader that makes only the stat get_app_manifest() would make where it parses.
    def stat_only() -> None:
        # Keeps main's exception when app.json cannot be stat-ed; open and parse are skipped.
        (app_dir(name) / APP_MANIFEST_FILENAME).is_file()

    meta = _read_installed(name, manifest=stat_only)
    if meta is None:
        # The moved-aside tree first, then the live one: an update that ends
        # between the two checks has put the live tree back by the second.
        if _update_in_progress(name):
            return None
        root = app_dir(name)
        if (root / INSTALLED_META_FILENAME).exists() or (root / APP_MANIFEST_FILENAME).exists():
            return None
        granted = list(declared)
    else:
        grants = read_set(name, meta)
        if grants is None:
            # No set file beside a record that never stored one. The record
            # must still be the one read, with still no file, or an update
            # (in this process or another) moved the tree in between.
            if _read_installed(name, manifest=stat_only) != meta:
                return None
            granted = list(declared)
        else:
            if family not in grants:
                # The stored set predates this family: what is declared is approved.
                granted = list(declared)
            else:
                approved = set(grants[family])
                granted = [entry for entry in declared if entry in approved]
    if _tree_swap_spanned(swap_before, _tree_swap_state(name)):
        return None
    return granted


def held_back_app_grants(name: str, family: str, declared: Sequence[str]) -> list[str] | None:
    """The *declared* ``permissions.<family>`` entries still waiting for the owner.

    These are the entries the app detail page offers under "Approve new
    permissions": declared, but outside the approved set. Read only to word a
    refusal, never to grant. It lists nothing when nothing is known to be
    waiting: no readable record, no stored set, or a set that predates the
    family, because :func:`staged_app_grants` then withholds for another reason
    or approves what is declared.

    *declared* is what an earlier read of the manifest saw. ``None`` means the
    app moved after that read: an update is swapping its tree, or the live
    manifest declares other entries than *declared*, so the approved set read
    here may not belong to it.
    """
    if _tree_swap_state(name)[0] or _update_in_progress(name):
        return None
    live = get_app_manifest(name)
    if live is None or [e for e in getattr(live.permissions, family) if e] != list(declared):
        return None

    # The store alone decides what is held back, so the record's consent check gets a
    # reader that makes only the stat get_app_manifest() would make where it parses;
    # meta's consent flag is then the decoded value, which nothing here reads.
    def stat_only() -> None:
        # Keeps main's exception when app.json cannot be stat-ed; open and parse are skipped.
        (app_dir(name) / APP_MANIFEST_FILENAME).is_file()

    meta = _read_installed(name, manifest=stat_only)
    if meta is None:
        return []
    held = _held_back_entries(_effective_approved_grants(name, meta), {family: list(declared)})
    return held.get(family, [])


def _approved_grants_row(name: str) -> dict[str, Any]:
    """The ``approvedGrants`` key for an app row, absent when no set is stored."""
    # The protected store alone decides what an app holds, so the row reads the store
    # and not the install record its caller has already read.
    grants = _read_approved_grants(name)
    if grants is None:
        return {}
    # An empty link-preview family says nothing an app row needs: the row's
    # ``linkPreviewGrant`` is where a provider's approved and waiting entries live.
    shown = {
        family: entries
        for family, entries in grants.items()
        if family in _ALWAYS_STORED_FAMILIES or entries
    }
    return {"approvedGrants": shown}


def approved_manifest_permissions(app_info: dict[str, Any]) -> dict[str, Any]:
    """``app_info``'s manifest permissions limited to approved api/events entries.

    For the hook-context builders, which start from a ``get_app``/``list_apps``
    row; the live manifest and record are re-read through ``staged_app_grants``.
    """
    # Deferred, the second one off the MCP servers' listing path, which imports this module.
    from kiro_crew.apps import browser_recipes  # noqa: PLC0415
    from kiro_crew.apps import unattended_grant  # noqa: PLC0415
    from kiro_crew.apps import (  # noqa: PLC0415
        hosts_grant,
        members_grant,
        pods_grant,
        pull_requests_grant,
        slack_grant,
        webhook_connections_grant,
    )
    from kiro_crew.apps.aws_cli_operations import GRANT_KEY as AWS_CLI_KEY  # noqa: PLC0415
    from kiro_crew.apps.github_cli_commands import GRANT_FAMILY as GITHUB_CLI_KEY  # noqa: PLC0415
    from kiro_crew.apps.host_data_grants import GRANT_KEY as HOST_DATA_KEY  # noqa: PLC0415

    name = str(app_info.get("name", ""))
    manifest = app_info.get("manifest") or {}
    permissions = dict(manifest.get("permissions") or {})
    flags = (
        unattended_grant.GRANT_FAMILY,
        slack_grant.GRANT_FAMILY,
        pods_grant.GRANT_FAMILY,
        pull_requests_grant.GRANT_FAMILY,
        hosts_grant.GRANT_FAMILY,
        webhook_connections_grant.GRANT_FAMILY,
    )
    for family in STAGED_GRANT_FAMILIES:
        if (
            family not in permissions
            or family in WORKER_AUTO_APPROVE_GRANT_FAMILIES
            or family in members_grant.MEMBERS_GRANT_FAMILIES
            or family in flags
            or family in (HOST_DATA_KEY, AWS_CLI_KEY, GITHUB_CLI_KEY)
        ):
            # ``permissions.workerAutoApprove``, ``members``, ``unattended``, ``slack``,
            # ``pods``, ``pullRequests``, ``hosts`` and ``webhookConnections`` are flags, not
            # entry lists, and
            # ``permissions.hostData``, ``awsCli`` and ``githubCli`` build their seams from
            # what is declared: each stays as declared, because every use re-reads the
            # owner's approval
            # (``app_holds_worker_auto_approve``, ``app_members_sdk.grant_refusal``,
            # ``FlagGrant.refusal``, ``host_data_grants.grant_refusal``,
            # ``aws_cli_sdk.grant_refusal``, ``github_cli_sdk._granted``), so an entry the
            # owner approves after an update works with no restart.
            continue

        if family == browser_recipes.GRANT_FAMILY:
            live = get_app_manifest(name)
            raw = getattr(live.permissions, family) if live is not None else []
            declared = browser_recipes.parse_recipes(raw)
            approved = browser_recipes._approved(name, declared)
            permissions[family] = (
                [
                    definition
                    for definition, recipe in zip(raw, declared, strict=True)
                    if recipe in approved
                ]
                if declared
                else []
            )
            continue

        def _read(family: str = family) -> list[str] | None:
            live = get_app_manifest(name)
            if live is None:
                return None
            return [e for e in getattr(live.permissions, family) if e]

        permissions[family] = staged_app_grants(name, family, _read)
    return permissions


class SessionControlWidening(NamedTuple):
    """What a manifest newly asks of the owner's user-session consent.

    ``keys`` names the manifest keys added, for the SEL row; ``words`` says the
    same in plain words, for the operator-facing message. Both say exactly what
    the owner has not consented to yet, so a row never reports the grant itself
    as added when it was already held and only its member-thread scope is new.
    """

    keys: str
    words: str


_GRANT_WIDENING = SessionControlWidening(
    keys="permissions.sessionApproval",
    words="session approval control",
)
_GRANT_AND_SCOPE_WIDENING = SessionControlWidening(
    keys="permissions.sessionApproval and permissions.memberThreads",
    words="session approval control, including your chats with your Bots",
)
_SCOPE_WIDENING = SessionControlWidening(
    keys="permissions.memberThreads",
    words="session approval control over your chats with your Bots",
)


def _session_control_widening(
    prior: Permissions | None, requested: Permissions
) -> SessionControlWidening | None:
    """What user-session control *requested* adds that the owner has not consented to.

    Consent is captured when the owner enables the app, against the manifest of
    that moment, so any later manifest that reaches further must go back through
    it: the grant itself (``sessionApproval``) newly declared, or its
    member-thread scope (``memberThreads``) newly declared on a held grant.
    *prior* is the manifest consented to, ``None`` for a first install or
    registration. A scope flag without the grant widens nothing, because it
    grants nothing; the grant arriving later is judged then, scope included.
    ``None`` when nothing is added.
    """
    if not requested.sessionApproval:
        return None
    if prior is None or not prior.sessionApproval:
        return _GRANT_AND_SCOPE_WIDENING if requested.memberThreads else _GRANT_WIDENING
    if requested.memberThreads and not prior.memberThreads:
        return _SCOPE_WIDENING
    return None


def _pending_session_approval_after_manifest_change(
    *,
    existing_pending: bool,
    requested_session_approval: bool,
    widened_session_approval: bool,
) -> bool:
    if widened_session_approval:
        return True
    if not requested_session_approval:
        return False
    return existing_pending


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class AppResult:
    """Result of an app lifecycle operation."""

    ok: bool = True
    name: str = ""
    message: str = ""
    error: str = ""
    error_code: str = ""  # structured error code for HTTP status mapping
    secret: str = ""
    #: Machine-readable qualifier on a SUCCESSFUL result -- something the caller
    #: must show or act on even though the operation went through (an update that
    #: left the app disabled pending consent). Serialized as ``notice`` so it can
    #: never be mistaken for the failure ``code``.
    notice: str = ""
    #: What a SUCCESSFUL uninstall left for the owner to do by hand, each also in
    #: ``message`` for the CLI, or the unknown ``permissions`` keys an enable or update
    #: ignored. Not serialized here: the dashboard route that ran the operation adds
    #: each to its own ``warnings`` list, which the dashboard and the CLI show.
    warnings: tuple[str, ...] = ()
    #: The record this install, update or registration wrote is on disk, also when it failed later.
    record_written: bool = False
    #: Where a swap that keeps the old app files (``keep_old``) left them. Not serialized.
    kept_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"ok": self.ok, "name": self.name}
        if self.message:
            d["message"] = self.message
        if self.notice:
            d["notice"] = self.notice
        if self.error:
            d["error"] = self.error
        # `code` is the repo's wire contract for a machine-readable failure
        # (test_error_code_contract.py); `error` is advisory prose. This field
        # existed but was never serialized, so every structured code set by a
        # caller was silently dropped on the way to the client -- leaving the
        # frontend with untranslatable English prose and no way to tell WHICH
        # failure it was, which is why an execution-policy denial could not be
        # given an actionable affordance.
        if self.error_code:
            d["code"] = self.error_code
        return d


def get_app_manifest(name: str) -> AppManifest | None:
    """Return the parsed manifest for an installed app, or None."""
    from kiro_crew.apps import app_file_reads  # noqa: PLC0415 - not a facade name

    manifest_path = app_dir(name) / APP_MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None
    try:
        return app_file_reads.manifest_at(manifest_path)
    except Exception:
        return None


def _manifest_reader(name: str) -> Callable[[], AppManifest | None]:
    """A reader of *name*'s manifest for one call, keeping the first one it parses.

    A caller hands it to ``_read_installed`` and then calls it itself, so the
    record's consent check and the caller share one read, and only when the record
    was read first. A missing or unparseable manifest is not kept, so a later use
    reads again, as two separate reads would. Make one per call: nothing outlives it.
    """
    kept: list[AppManifest] = []

    def read() -> AppManifest | None:
        if not kept:
            manifest = get_app_manifest(name)
            if manifest is None:
                return None
            kept.append(manifest)
        return kept[0]

    return read


# Scan and central publication are one ordered operation. Lifecycle changes for
# different apps can finish concurrently; without this lock an older scan can
# publish after a newer scan and resurrect stale keys.
_config_keys_refresh_lock = threading.Lock()


def _scan_installed_app_config_keys(root: Path) -> frozenset[str]:
    keys: set[str] = set()
    from kiro_crew.apps.app_file_reads import may_declare  # noqa: PLC0415 - not a facade name
    from kiro_crew.gate_walk import one_walk  # noqa: PLC0415 - not a facade name

    with one_walk():
        for name in _recorded_app_names(root):
            try:
                installed = _read_installed(name, check_consent=False)
            except Exception:
                # InstalledApp.from_dict performs real coercion and can raise for a
                # malformed field. One damaged record must not freeze every other
                # app's last published declarations.
                logger.warning(
                    "Skipping malformed installed-app record for %s", name, exc_info=True
                )
                continue
            if installed is None or not may_declare(name, "config_keys"):
                continue
            manifest = get_app_manifest(name)
            if manifest is not None and not manifest.config_keys_error:
                keys.update(manifest.config_keys)
    return frozenset(keys)


def refresh_app_config_keys() -> frozenset[str]:
    """Scan installed apps and atomically publish their config declarations.

    Startup and lifecycle callers perform this synchronous filesystem work;
    config validation only reads the published in-memory snapshot.
    """
    from kiro_crew.config.validation import (
        extension_config_keys,
        replace_extension_config_keys,
    )

    with _config_keys_refresh_lock:
        try:
            keys = _scan_installed_app_config_keys(apps_dir())
        except Exception:
            logger.debug("app config-key discovery failed", exc_info=True)
            return extension_config_keys("apps")
        return replace_extension_config_keys("apps", keys)
