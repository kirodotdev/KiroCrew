"""Credential masks an app declares in its manifest, under its OWN data directory.

An app that keeps a credential on disk (a provider token, a session cookie) declares
the files in ``app.json``::

    "credentialMasks": ["secrets.json", "tokens/oauth.json"]

Each entry is a path relative to the app's data directory,
``<data home>/apps/<name>/data/``. The sandbox then treats
``apps/<name>/data/<entry>`` exactly like a core ``HIDDEN`` crew-home leaf: it is
bind-masked in every sandbox mode, a symlink at the leaf or at a component below the
data home refuses the spawn, and a regular file with a second hard link refuses it
too. An entry names a FILE: a directory at a declared path refuses the spawn. The app's
own spawned backend gets its declared files back, each only while it is absent or a
regular file with one name, and nothing else does.

**A directory entry.** An entry of ONE segment ending in ``/`` (``"state/"``) names a
DIRECTORY, masked whole, so every file the app writes inside it is covered, including the
temp file a write stages beside its target and renames over it. A file mask cannot cover
that temp, and a rename over a masked file detaches the mask from every running session,
so an app that rewrites its credential by rename keeps it in a declared directory. Before
each Linux spawn the sandbox creates the directory when absent inside the app's existing
``data/``, or its moved-aside ``apps/.<name>-data-tmp/`` while the lifecycle holds the tree
there (``sandbox_staging._materialize_declared_mask_dirs``), so the mask is in place
before the backend first writes into it; a file or a link at the name refuses the spawn. Its backend gets the directory back only
while it is absent or a real directory. A declared directory gets the protection a core
``HIDDEN`` directory has: its files are not judged one by one for a second hard link,
because nothing outside the app's backend can name them. A directory entry needs App Kit
level 8, and an older host refuses a manifest carrying one (its grammar has no ``/``
ending), so it never runs the app with the directory unmasked.

**Wherever the data is.** The app lifecycle moves ``data/`` aside to
``apps/.<name>-data-tmp/`` while an install over kept data or a keep-data uninstall
replaces the app's files (an update leaves it in place), and a default uninstall removes
the manifest and keeps the data. So each entry is masked at both locations, and the
declaration is also kept in a record beside the app directory,
``apps/.<name>-credential-masks.json``, which :func:`remember_declaration` refreshes
whenever the gateway records the installed app and before an update removes the manifest
or an uninstall moves the data. The record is read with the manifests and only ever adds
masks, so a data
directory with no manifest beside it stays masked, and only a manifest that reads
cleanly rewrites or removes it.

**The agent tool gate.** The agent's file tools refuse every declared leaf to read and
to write, as they refuse a core crew-home secret leaf, its ``.tmp`` / ``.lock`` publish
artifacts included: the shipped built-ins' as static rows
(``security._CREW_SECRET_LEAVES``, from :func:`declared_crew_leaves` with
``installed=False``), and every installed tree's and retained record's, an adopted
former built-in's included, from a listing the gate takes within a deadline and reuses
for at most a second (:func:`tool_gate_crew_leaves`,
``security.paths_targets._app_credential_mask_rows``). A recorded install, update or
uninstall retires that listing at once (:func:`declarations_generation`). Where a
declaration cannot be known the gate fails closed over the app's own data: an
``app.json`` or record that is there but does not read cleanly fences the app's whole
data directory and what is beneath it, never a file beside it, and an ``apps/`` that
cannot be listed fences ``apps/``. The listing reads the shipped manifests again too,
so a built-in whose ``app.json`` did not read at import still fences
(:func:`tool_gate_home_rows`).

**Tightening only.** A declaration can add masks and never remove one: no seal reads
it, the tool gate reads it only as more refusals, and the one carve-out that reads it
(the app's own backend, ``sandbox_tiers.app_declared_mask_targets``) drops every core
leaf, so no core leaf's disposition depends on a manifest. An entry is refused when it is absolute, empty, holds a
``.`` / ``..`` / empty segment, a backslash, a colon, a control character or a lone
surrogate (no filesystem path can encode one), ends a segment in a space or a dot (Windows drops both, so ``a.`` would name ``a``), or is
over the length and depth caps. The app's name comes from where its manifest lives,
so an app cannot declare a leaf under another app's directory: a built-in's manifest
must name its own package, and an installed app's manifest must name the directory
it is installed in.

Where the declarations are read, per spawn and cached on each manifest's identity:
every shipped built-in package's ``app.json``, every installed app's
``<data home>/apps/<name>/app.json`` and every retained record. A manifest that is
absent, unreadable, not JSON or nested past the parser's depth declares nothing; an invalid entry is dropped and logged once, and the install
validation refuses it (``AppManifest.validate``). A read that fails is not cached, so the
next ask reads the file again.

The agent's file tools may not write a manifest or record that holds a fence
(:func:`tool_gate_declarations`, on the write gate only), and every installed app's
``app.json`` is also sealed read-only in the agent's sandbox
(:mod:`kiro_crew.app_manifest_files`). The rest of the installed tree is still
sandbox-writable: an agent shell that rewrites a retained record drops the fence it
holds on data left behind, as it could rewrite the app's code. The mask stops an agent
that reads files; it does not make an installed app's tree tamper-proof. Sealing the
rest of the tree is the operator's decision, not this seam's.

**One engine, two declarations.** ``agentReadOnlyDirs``
(:mod:`kiro_crew.apps.agent_readonly_dirs`) is read by the same functions with its own
:class:`DeclarationKind`: the same grammar, the same name-from-location rule, the same
sources, cache and retained record (under its own suffix). Only ``credentialMasks`` has
directory entries (``DeclarationKind.directory_entries``); an ``agentReadOnlyDirs`` entry
ending in ``/`` is still refused as an empty segment. Every function below takes
``kind`` and defaults to :data:`CREDENTIAL_MASKS`.

Process state only (a cache of parsed manifests and of the shipped packages' listing); no
per-caller data.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import json
import logging
import os
import re
import stat
import sys
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import config_dir
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

#: The ``app.json`` key.
MANIFEST_KEY = "credentialMasks"
#: At most this many entries per app.
MAX_ENTRIES = 32
#: An entry's UTF-8 length cap.
MAX_ENTRY_BYTES = 240
#: An entry's segment-count cap.
MAX_SEGMENTS = 16
#: Where an app's data directory sits under the data home, joined with its name.
APPS_LEAF = "apps"
DATA_LEAF = "data"
#: The manifest grammar's path separator, on every OS: an entry is a manifest string,
#: not a host path, and the sandbox joins it to the data home itself.
ENTRY_SEPARATOR = "/"
#: An entry ending in this names a directory (one segment, masked whole).
DIRECTORY_SUFFIX = ENTRY_SEPARATOR
#: The lifecycle's move-aside name for ``data/`` is ``.<name>`` plus this, beside the app
#: directory (``apps/manager_install.py``, ``manager_uninstall.py``, ``manager_adopt.py``).
STAGED_DATA_SUFFIX = "-data-tmp"
#: The retained declaration beside the app directory is ``.<name>`` plus this.
RECORD_SUFFIX = "-credential-masks.json"
#: A manifest larger than this declares nothing (no shipped manifest comes close).
_MAX_MANIFEST_BYTES = 1024 * 1024
#: The pin table's loader, its file (which ships beside this module) and that file's
#: harness override: ``builtin_adoption_pins`` (``_PINS_PATH``, ``HARNESS_PINS_ENV``),
#: read raw here only by :func:`pin_table_may_freeze`. A test pins the two equal.
_PIN_LOADER = "kiro_crew.apps.builtin_adoption_pins"
_PIN_TABLE = Path(__file__).resolve().parent / "adoption-pins.json"
_HARNESS_PIN_TABLE_ENV = "KIROCREW_HARNESS_ADOPTION_PINS"

_APP_NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_FORBIDDEN_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\\:\ud800-\udfff]")


class DeclarationKind(NamedTuple):
    """One manifest declaration this engine reads: its ``app.json`` key and record suffix."""

    #: The ``app.json`` key.
    key: str
    #: The retained record beside the app directory is ``.<name>`` plus this.
    record_suffix: str
    #: Whether an entry ending in :data:`DIRECTORY_SUFFIX` names a directory. Without it
    #: the ``/`` ending is an empty segment and refused, as it always was.
    directory_entries: bool = False


#: The ``credentialMasks`` declaration.
CREDENTIAL_MASKS = DeclarationKind(MANIFEST_KEY, RECORD_SUFFIX, directory_entries=True)

_lock = threading.Lock()
#: ``(manifest key, manifest path) -> ((dev, ino, size, mtime_ns), entries, clean)``.
_cache: dict[tuple[str, str], tuple[tuple[int, int, int, int], tuple[str, ...], bool]] = {}
#: Bumped whenever :func:`remember_declaration` runs (and by :func:`clear_cache`), so a
#: reader that reuses a listing of the declarations retires it when the gateway records
#: an install, update or uninstall (:func:`declarations_generation`).
_generation = 0
#: The declarations already read inside the current :func:`read_once_per_spawn` scope,
#: or ``None`` outside one.
_spawn_reads: contextvars.ContextVar[
    dict[tuple[object, ...], dict[str, tuple[str, ...]]] | None
] = contextvars.ContextVar("credential_masks_spawn_reads", default=None)
#: How many declaration reads have failed, on any thread: a listing or a manifest read
#: that raised, which no cache keeps. A spawn keeps a listing only when this did not move
#: while the listing was read (:func:`read_once_per_spawn`).
_failed_reads = 0


def _note_failed_read() -> None:
    """Count a read that failed, so no spawn keeps a listing it was part of."""
    global _failed_reads
    with _lock:
        _failed_reads += 1


@contextlib.contextmanager
def read_once_per_spawn() -> Iterator[None]:
    """Read each declaration once while this scope is open, and afresh in the next scope.

    One spawn asks for the declared masks and read-only directories from several passes;
    inside this scope they all get the listing the first ask read, so every pass judges
    the same declarations. A listing that a failed read was part of is not kept, so the
    next ask reads again, as it would outside a scope. Nothing outlives the scope, so the
    next spawn reads the host again. A recorded install, update or uninstall
    (:func:`declarations_generation`) retires the listing at once. A nested scope shares
    the outer one's listing.
    """
    if _spawn_reads.get() is not None:
        yield
        return
    token = _spawn_reads.set({})
    try:
        yield
    finally:
        _spawn_reads.reset(token)


def entry_error(entry: object, *, kind: DeclarationKind = CREDENTIAL_MASKS) -> str | None:
    """Why *entry* cannot be a *kind* entry, or ``None`` when it can."""
    if not isinstance(entry, str):
        return "must be a string"
    if not entry:
        return "must not be empty"
    if len(entry.encode("utf-8", errors="surrogatepass")) > MAX_ENTRY_BYTES:
        return f"must be at most {MAX_ENTRY_BYTES} bytes"
    if _FORBIDDEN_CHARS_RE.search(entry):
        return "must not contain a backslash, a colon, a control character or a lone surrogate"
    if entry.startswith(ENTRY_SEPARATOR):
        return "must be relative to the app's data directory"
    directory = kind.directory_entries and is_directory_entry(entry)
    segments = (entry_path(entry) if directory else entry).split(ENTRY_SEPARATOR)
    if directory and len(segments) > 1:
        return "a directory entry must be one name ending in '/'"
    if len(segments) > MAX_SEGMENTS:
        return f"must have at most {MAX_SEGMENTS} path segments"
    for segment in segments:
        if segment in ("", ".", ".."):
            return "must not contain an empty, '.' or '..' segment"
        if segment != segment.strip() or segment.endswith("."):
            return "must not start or end a segment with a space, or end one with a dot"
    return None


def is_directory_entry(entry: str) -> bool:
    """Whether *entry* names a directory (it ends in :data:`DIRECTORY_SUFFIX`)."""
    return entry.endswith(DIRECTORY_SUFFIX)


def entry_path(entry: str) -> str:
    """*entry*'s path below the data directory, without a directory entry's ``/``."""
    return entry[: -len(DIRECTORY_SUFFIX)] if is_directory_entry(entry) else entry


def _overlap_error(entries: list[str]) -> str | None:
    """Why two valid *entries* cannot both be declared, or ``None``.

    An entry at or beneath a directory entry is already masked by it, and the two kinds
    disagree on what may sit at the name, so the pair is refused rather than merged.
    """
    directories = {entry_path(e) for e in entries if is_directory_entry(e)}
    for entry in entries:
        path = entry_path(entry)
        for directory in directories:
            if is_directory_entry(entry) and path == directory:
                continue
            if path == directory or path.startswith(directory + ENTRY_SEPARATOR):
                return f"{entry!r} is at or beneath the directory entry {directory + '/'!r}"
    return None


def declaration_errors(value: object, *, kind: DeclarationKind = CREDENTIAL_MASKS) -> list[str]:
    """Validation errors for a manifest's *kind* value (``None`` is fine)."""
    if value is None:
        return []
    if not isinstance(value, list):
        return [f"{kind.key} must be a list of paths"]
    errors: list[str] = []
    if len(value) > MAX_ENTRIES:
        errors.append(f"{kind.key} must have at most {MAX_ENTRIES} entries")
    for index, entry in enumerate(value):
        reason = entry_error(entry, kind=kind)
        if reason is not None:
            errors.append(f"{kind.key}[{index}] {reason}")
    if kind.directory_entries:
        overlap = _overlap_error(
            [e for e in value if isinstance(e, str) and entry_error(e, kind=kind) is None]
        )
        if overlap is not None:
            errors.append(f"{kind.key}: {overlap}")
    return errors


def valid_entries(value: object, *, kind: DeclarationKind = CREDENTIAL_MASKS) -> tuple[str, ...]:
    """The admissible entries of *value*, deduplicated in declaration order.

    Past :data:`MAX_ENTRIES` nothing is taken, the same answer validation gives.
    """
    if not isinstance(value, list) or len(value) > MAX_ENTRIES:
        return ()
    return _without_covered(
        e for e in value if isinstance(e, str) and entry_error(e, kind=kind) is None
    )


def _without_covered(entries: Iterable[str]) -> tuple[str, ...]:
    """*entries* deduplicated in order, less each one an overlapping directory entry covers.

    The directory stays, so the whole tree is still masked.
    """
    unique = list(dict.fromkeys(entries))
    directories = {entry_path(e) for e in unique if is_directory_entry(e)}
    return tuple(
        e
        for e in unique
        if is_directory_entry(e)
        or not any(e == d or e.startswith(d + ENTRY_SEPARATOR) for d in directories)
    )


def crew_leaf(app: str, entry: str) -> str:
    """The crew-home-relative leaf *entry* names for *app*: ``apps/<app>/data/<entry>``.

    A directory entry's leaf carries no trailing ``/``: it is a path, joined like any other.
    """
    return f"{APPS_LEAF}/{app}/{DATA_LEAF}/{entry_path(entry)}"


def staged_crew_leaf(app: str, entry: str) -> str:
    """The leaf *entry* names while the lifecycle holds *app*'s data aside."""
    return f"{APPS_LEAF}/.{app}{STAGED_DATA_SUFFIX}/{entry_path(entry)}"


def record_path(app: str, *, kind: DeclarationKind = CREDENTIAL_MASKS) -> Path:
    """Where *app*'s retained declaration lives: ``apps/.<app><record suffix>``."""
    return config_dir() / APPS_LEAF / f".{app}{kind.record_suffix}"


def _record_app_name(filename: str, kind: DeclarationKind) -> str | None:
    """The app a retained *kind* record named *filename* is for, or ``None``."""
    if not (filename.startswith(".") and filename.endswith(kind.record_suffix)):
        return None
    name = filename[1 : -len(kind.record_suffix)]
    return name if _APP_NAME_RE.fullmatch(name) else None


def _load_json(path: Path) -> object:
    """*path*'s parsed JSON, or ``None`` when it cannot be read or parsed."""
    try:
        return _read_json(path)
    except OSError:
        return None


def _read_json(path: Path) -> object:
    """*path*'s parsed JSON, or ``None`` when it cannot be parsed; raises ``OSError`` unread."""
    try:
        return loads_user_json(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        # RecursionError: a body nested past the parser's depth, well under the size cap.
        return None


def _clean_declaration(
    path: Path, expected_name: str, kind: DeclarationKind = CREDENTIAL_MASKS
) -> tuple[str, ...] | None:
    """*path*'s declared entries when the whole manifest reads cleanly, else ``None``.

    Cleanly means a regular file within the size cap, parsed as a JSON object whose
    ``name`` is *expected_name* and whose *kind* value passes validation. Unlike
    :func:`_read_entries`, a failure is ``None`` rather than ``()``, so the caller can tell
    "declares nothing" from "could not be read".
    """
    try:
        info = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_MANIFEST_BYTES:
        return None
    data = _load_json(path)
    if not isinstance(data, dict) or data.get("name") != expected_name:
        return None
    declared = data.get(kind.key)
    if declaration_errors(declared, kind=kind):
        return None
    return valid_entries(declared, kind=kind)


def _read_entries(
    path: Path, expected_name: str, kind: DeclarationKind = CREDENTIAL_MASKS
) -> tuple[str, ...]:
    """*path*'s admissible entries when its ``name`` is *expected_name*, else ``()``.

    Cached on the file's identity, so a spawn re-parses only a manifest that changed.
    Never raises: a manifest this cannot read declares nothing, and is read again next time.
    """
    return _read_declaration(path, expected_name, kind)[0]


def _read_declaration(
    path: Path, expected_name: str, kind: DeclarationKind = CREDENTIAL_MASKS
) -> tuple[tuple[str, ...], bool]:
    """:func:`_read_entries`, and whether *path* is absent or reads cleanly.

    Cleanly is :func:`_clean_declaration`'s sense. An absent file is clean (it declares
    nothing); one that is there but is not a regular file within the size cap, cannot
    be read or parsed, names another app or carries an invalid entry is not.
    """
    key = (kind.key, str(path))
    try:
        info = os.stat(path)
    except FileNotFoundError:
        with _lock:
            _cache.pop(key, None)
        return (), True
    except OSError:
        with _lock:
            _cache.pop(key, None)
        _note_failed_read()
        return (), False
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_MANIFEST_BYTES:
        return (), False
    ident = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    with _lock:
        hit = _cache.get(key)
    if hit is not None and hit[0] == ident:
        return hit[1], hit[2]
    entries: tuple[str, ...] = ()
    clean = False
    try:
        data = _read_json(path)
    except OSError:
        # Not cached: a file another process holds open for a moment reads on the next ask.
        _note_failed_read()
        return (), False
    if isinstance(data, dict) and data.get("name") == expected_name:
        declared = data.get(kind.key)
        errors = declaration_errors(declared, kind=kind)
        if errors:
            logger.warning(
                "app %s: ignoring invalid %s entries in %s: %s",
                expected_name,
                kind.key,
                path,
                "; ".join(errors),
            )
        entries = valid_entries(declared, kind=kind)
        clean = not errors
    with _lock:
        _cache[key] = (ident, entries, clean)
    return entries, clean


@functools.cache
def _builtins_root() -> Path:
    """The shipped ``builtins/`` directory, resolved once: this module does not move."""
    return Path(__file__).resolve().parent / "builtins"


@functools.cache
def _builtin_manifest_path(root: Path, package: str) -> Path:
    """``<root>/<package>/app.json``, built and parsed once per directory and package.

    Every sandboxed spawn asks for the declared masks several times, and building
    and formatting these paths would otherwise be most of what each ask costs.
    :func:`_builtin_manifests` lists the directory again when it changes and every
    manifest is stat'ed on each ask, so a package or a manifest that changes is read
    as it is on disk.
    """
    path = root / package / "app.json"
    str(path)  # pathlib parses lazily; parse here so the cached path never parses again
    return path


#: The last listing of the shipped packages: ``(root, (inode, mtime_ns), pairs)``.
_builtin_listing: tuple[Path, tuple[int, int], tuple[tuple[str, Path], ...]] | None = None
#: A listing is kept only once the directory's mtime is older than this: a change in the
#: same timestamp tick as the listing would leave the stamp as it was.
_SETTLED_NS = 2_000_000_000


def _builtin_manifests() -> list[tuple[str, Path]]:
    """``(installed name, app.json)`` for every shipped built-in package.

    The listing is kept while the directory's inode and mtime stay the same, as
    ``execution._shipped_builtin_apps`` keeps its scan, so a package added or removed
    is listed on the next ask without the directory being scanned on every one. A
    directory changed within the last two seconds is listed on every ask.
    """
    global _builtin_listing
    now = time.time_ns()
    root = _builtins_root()
    try:
        info = os.stat(root)
        kept = _builtin_listing
        stamp = (info.st_ino, info.st_mtime_ns)
        if kept is not None and kept[1] == stamp and kept[0] == root:
            return list(kept[2])
        packages = sorted(entry.name for entry in os.scandir(root) if entry.is_dir())
    except OSError:
        _note_failed_read()
        return []
    pairs = tuple(
        (package.replace("_", "-"), _builtin_manifest_path(root, package))
        for package in packages
        if not package.startswith(("_", "."))
    )
    if now - info.st_mtime_ns > _SETTLED_NS:
        _builtin_listing = (root, stamp, pairs)
    return list(pairs)


def builtin_package_entries(
    package_root: Path, kind: DeclarationKind = CREDENTIAL_MASKS
) -> tuple[str, ...]:
    """The entries the built-in leg reads from the package directory *package_root*.

    Its ``app.json`` under the name the directory spells, ``_`` as ``-``, exactly as
    :func:`declared_masks` reads a package :func:`_builtin_manifests` lists: what a pin
    row freezes from a wheel copy a release deletes
    (``builtin_adoption_baseline.freeze_deleted_copy``).
    """
    name = package_root.name.replace("_", "-")
    if package_root.name.startswith(("_", ".")) or not _APP_NAME_RE.fullmatch(name):
        return ()
    return _read_entries(package_root / "app.json", name, kind)


def pin_table_may_freeze(key: str) -> bool:
    """Whether a pin row could carry a deleted copy's frozen limit input under *key*.

    The readers of a frozen input that run before every stdio MCP server lists its
    tools (this module's built-in leg, which the ``security`` import reads for its
    static rows, and the ``agentTools`` deny universe) would otherwise load the pin
    table's loader in each of those processes while no row froze such an input. So the
    table's file is read raw first, as ``adoption_pin.py`` writes it with ``json.dumps``:
    a key its text never names is in no row, and only a table that names it is loaded
    and validated, which then decides. Once this process has the loader (the gateway's
    adoption, a test that repoints the table) it decides at once.
    """
    if _PIN_LOADER in sys.modules:
        return True
    return _pin_table_names(os.environ.get(_HARNESS_PIN_TABLE_ENV) or str(_PIN_TABLE), key)


@functools.lru_cache(maxsize=32)
def _pin_table_names(path: str, key: str) -> bool:
    """Whether the pin table at *path* holds the JSON key *key*; it ships immutable."""
    try:
        return json.dumps(key) in Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        # The loader reads such a table as empty, so it froze nothing either.
        return False


def _frozen_builtin_declarations(kind: DeclarationKind) -> list[tuple[str, tuple[str, ...]]]:
    """``(name, entries)`` a pin row froze for a pinned built-in whose package has no manifest.

    The built-in leg of an app whose wheel copy a release deleted: what that copy's
    manifest gave :func:`builtin_package_entries` (the row's ``deletedCopy``, under the
    manifest key), so its masks and seals stay as the last shipped copy left them
    (app-kit-platform.md § 33, row 9). A package whose ``app.json`` is there is read
    from it, and a frozen value beside it is never read. The ``security`` import reads
    this for its static rows, so the table is loaded only when it can freeze this
    declaration (:func:`pin_table_may_freeze`), and it never raises: a failure is logged
    and freezes nothing, which leaves the installed leg, as with no frozen value.
    """
    if not pin_table_may_freeze(kind.key):
        return []
    try:
        from kiro_crew.apps.builtin_adoption_pins import frozen_limit_input, load_adoption_pins

        root = _builtins_root()
        found: list[tuple[str, tuple[str, ...]]] = []
        for name, pin in sorted(load_adoption_pins().items()):
            frozen = frozen_limit_input(pin, kind.key)
            if not frozen or os.path.lexists(_builtin_manifest_path(root, name.replace("-", "_"))):
                continue
            found.append((name, valid_entries(frozen, kind=kind)))
        return found
    except Exception:
        logger.warning("could not read the frozen built-in %s", kind.key, exc_info=True)
        _note_failed_read()
        return []


def _installed_manifests(
    kind: DeclarationKind = CREDENTIAL_MASKS, *, strict: bool = False
) -> list[tuple[str, Path]]:
    """``(installed name, file)`` for every app directory and retained record in the live home.

    An app directory contributes its ``app.json``; a retained *kind* record
    (``.<name><record suffix>``) contributes itself, under the name it is for. *strict*
    raises when the data home's ``apps/`` exists but cannot be listed, for a reader
    that must refuse rather than read "nothing declared".
    """
    try:
        apps = config_dir() / APPS_LEAF
        names: list[str] = []
        records: list[tuple[str, Path]] = []
        for entry in os.scandir(apps):
            if entry.is_dir():
                names.append(entry.name)
            elif (record_app := _record_app_name(entry.name, kind)) is not None:
                records.append((record_app, apps / entry.name))
    except FileNotFoundError:
        return []
    except Exception:
        _note_failed_read()
        if strict:
            raise
        # A data home this cannot list declares nothing here; the sandbox's own pass over
        # the same home refuses the spawn when the home itself cannot be resolved.
        logger.warning("could not list the installed apps for their %s", kind.key, exc_info=True)
        return []
    manifests = [(name, apps / name / "app.json") for name in names if _APP_NAME_RE.fullmatch(name)]
    return sorted([*manifests, *records])


def declared_masks(
    *, builtin: bool = True, installed: bool = True, kind: DeclarationKind = CREDENTIAL_MASKS
) -> dict[str, tuple[str, ...]]:
    """Every app's declared entries on this host, ``{app name: entries}``.

    Only apps that declare at least one entry appear. A built-in and an installed tree
    under the same name contribute the union, since both masks protect the same
    directory. *builtin* and *installed* choose which manifests are read; the built-in
    leg holds, for a pinned app whose wheel copy is deleted, the declaration its pin row
    froze (:func:`_frozen_builtin_declarations`).
    """
    return _declared_masks(builtin=builtin, frozen=builtin, installed=installed, kind=kind)


def _declared_masks(
    *, builtin: bool, frozen: bool, installed: bool, kind: DeclarationKind
) -> dict[str, tuple[str, ...]]:
    """:func:`declared_masks`, with the frozen part of the built-in leg chosen on its own.

    In declaration order: the shipped packages, a deleted copy's frozen declaration in
    its place, then the installed trees and records. Read once per
    :func:`read_once_per_spawn` scope, and inside one it answers what it answers outside.
    """
    reads = _spawn_reads.get()
    if reads is None:
        return _read_declared_masks(builtin=builtin, frozen=frozen, installed=installed, kind=kind)
    try:
        home = str(config_dir())
    except Exception:
        # The installed leg reports a data home it cannot resolve; it is not raised here.
        return _read_declared_masks(builtin=builtin, frozen=frozen, installed=installed, kind=kind)
    key = (builtin, frozen, installed, kind, home, _generation)
    if key not in reads:
        failed_before = _failed_reads
        masks = _read_declared_masks(builtin=builtin, frozen=frozen, installed=installed, kind=kind)
        if _failed_reads != failed_before:
            return masks
        reads[key] = masks
    return dict(reads[key])


def _read_declared_masks(
    *, builtin: bool, frozen: bool, installed: bool, kind: DeclarationKind
) -> dict[str, tuple[str, ...]]:
    """:func:`_declared_masks`, read from disk now."""
    declarations = [
        *(
            (name, _read_entries(path, name, kind))
            for name, path in (_builtin_manifests() if builtin else ())
            if _APP_NAME_RE.fullmatch(name)
        ),
        *(_frozen_builtin_declarations(kind) if frozen else ()),
        *(
            (name, _read_entries(path, name, kind))
            for name, path in (_installed_manifests(kind) if installed else ())
            if _APP_NAME_RE.fullmatch(name)
        ),
    ]
    out: dict[str, dict[str, None]] = {}
    for name, entries in declarations:
        if entries:
            out.setdefault(name, {}).update(dict.fromkeys(entries))
    return {name: tuple(entries) for name, entries in sorted(out.items())}


def declared_crew_leaves(
    *, installed: bool = True, kind: DeclarationKind = CREDENTIAL_MASKS
) -> tuple[str, ...]:
    """Every declared mask as a crew-home-relative leaf, sorted and deduplicated.

    Each entry at both places its app's data can be: ``data/`` and the lifecycle's
    move-aside directory.

    ``installed=False`` reads only the shipped built-ins, for the agent tool gate:
    ``security._CREW_SECRET_LEAVES`` adds those once, at import, so the agent's file
    tools refuse a built-in's credential file as they refuse a core one, and no core row
    has to name the app. The shipped manifests are part of the installed product, so
    that set is fixed for the process; an installed app's manifest changes with each
    install, so the gate lists those separately (:func:`tool_gate_crew_leaves`), and
    reads the shipped ones again there in case one did not read at import
    (:func:`tool_gate_home_rows`).
    """
    return tuple(
        sorted(
            {
                leaf
                for app, entries in declared_masks(installed=installed, kind=kind).items()
                for entry in entries
                for leaf in (crew_leaf(app, entry), staged_crew_leaf(app, entry))
            }
        )
    )


def declared_crew_dir_leaves(*, installed: bool = True) -> frozenset[str]:
    """The subset of :func:`declared_crew_leaves` that directory entries name."""
    return frozenset(
        leaf
        for app, entries in declared_masks(installed=installed).items()
        for entry in entries
        if is_directory_entry(entry)
        for leaf in (crew_leaf(app, entry), staged_crew_leaf(app, entry))
    )


def declared_crew_leaves_for(
    app: str, *, builtin: bool, kind: DeclarationKind = CREDENTIAL_MASKS
) -> tuple[str, ...]:
    """*app*'s declared masks as crew-home-relative leaves, from ONE manifest source.

    *builtin* reads the shipped package's manifest, otherwise the installed tree's: the
    caller names the code it runs, so a backend gets back what its own manifest declared.
    A deleted copy's frozen declaration is not read: no code of that copy runs.
    """
    masks = _declared_masks(builtin=builtin, frozen=False, installed=not builtin, kind=kind)
    return tuple(crew_leaf(app, entry) for entry in masks.get(app, ()))


def declared_crew_dir_leaves_for(app: str, *, builtin: bool) -> frozenset[str]:
    """The directory entries among :func:`declared_crew_leaves_for`, from the same source."""
    masks = _declared_masks(
        builtin=builtin, frozen=False, installed=not builtin, kind=CREDENTIAL_MASKS
    )
    return frozenset(crew_leaf(app, e) for e in masks.get(app, ()) if is_directory_entry(e))


class ToolGateLeaves(NamedTuple):
    """What the agent tool gate fences for the apps' masks it lists (:func:`tool_gate_crew_leaves`)."""

    #: The declared leaves: each fenced with everything beneath it, and the ``.tmp`` /
    #: ``.lock`` publish artifacts in its own directory, as a core crew-home secret leaf is.
    declared: tuple[str, ...]
    #: The directories fenced whole because a declaration could not be read. No artifact
    #: rule: every file a write stages inside one is beneath it already, and the
    #: directory each sits in (``apps/<name>``, ``apps``, the data home) is not the app's data.
    unreadable: tuple[str, ...]


def tool_gate_crew_leaves(kind: DeclarationKind = CREDENTIAL_MASKS) -> ToolGateLeaves:
    """The crew-home leaves the agent tool gate adds for the INSTALLED apps' masks.

    *kind* picks the declaration read, ``credentialMasks`` by default; the
    ``agentReadOnlyDirs`` write fence reads its own key the same way.

    Every installed tree's and retained record's ``credentialMasks`` (an adopted former
    built-in is one of them), each at both places its app's data can be, as
    :func:`declared_crew_leaves` gives them. The shipped built-ins' declarations are
    static rows of the gate (``security.paths_lists._CREW_SECRET_LEAVES``), which
    :func:`tool_gate_home_rows` reads again; a built-in's record repeats them here, and the
    gate leaves out a row it already holds
    (``security.paths_targets._list_app_credential_mask_rows``).

    Fails closed where the declaration cannot be known, only ever over the app's own
    data: a manifest or record that is there but does not read cleanly
    (:func:`_read_declaration`) adds its app's whole data directory at both places, and
    an ``apps/`` that exists but cannot be listed adds ``apps`` itself, under which every
    declaration lies, each as an :attr:`ToolGateLeaves.unreadable` directory. Nothing
    here can name a path outside ``apps/<name>/data/`` or the lifecycle's move-aside of
    it, nor a publish artifact outside them, so the gate gains refusals and loses none.
    """
    return tool_gate_declarations(kind)[0]


def tool_gate_declarations(
    kind: DeclarationKind = CREDENTIAL_MASKS,
) -> tuple[ToolGateLeaves, tuple[str, ...]]:
    """:func:`tool_gate_crew_leaves`, and the files those fences come from, in one listing.

    The second item is every installed manifest and retained record that declares an
    entry or does not read cleanly, as a crew-home leaf (``apps/<name>/app.json``,
    ``apps/.<name><record suffix>``). Only the WRITE gate takes it, never the read gate:
    rewriting one of these files is how the fence it holds would be dropped
    (``agent_readonly_dirs.write_protected_home_paths``).
    """
    try:
        sources = _installed_manifests(kind, strict=True)
    except Exception:
        logger.warning(
            "could not list the installed apps for their %s; the tool gate fences %s/",
            kind.key,
            APPS_LEAF,
            exc_info=True,
        )
        return ToolGateLeaves((), (APPS_LEAF,)), ()
    return _gate_declarations(sources, kind)


def _gate_declarations(
    sources: list[tuple[str, Path]], kind: DeclarationKind
) -> tuple[ToolGateLeaves, tuple[str, ...]]:
    """:func:`tool_gate_declarations` over *sources*, ``(name, manifest or record)`` pairs."""
    declared: set[str] = set()
    unreadable: set[str] = set()
    fencing: set[str] = set()
    for name, path in sources:
        entries, clean = _read_declaration(path, name, kind)
        if not clean:
            unreadable.add(f"{APPS_LEAF}/{name}/{DATA_LEAF}")
            unreadable.add(f"{APPS_LEAF}/.{name}{STAGED_DATA_SUFFIX}")
        if entries or not clean:
            # A record is ``apps/.<name>...``; a manifest is ``apps/<name>/app.json``.
            parent = "" if path.name.startswith(".") else f"{name}/"
            fencing.add(f"{APPS_LEAF}/{parent}{path.name}")
        for entry in entries:
            declared.add(crew_leaf(name, entry))
            declared.add(staged_crew_leaf(name, entry))
    leaves = ToolGateLeaves(tuple(sorted(declared)), tuple(sorted(unreadable)))
    return leaves, tuple(sorted(fencing))


def tool_gate_home_rows() -> ToolGateLeaves:
    """:func:`tool_gate_crew_leaves` as ``$HOME``-relative rows, one per data-home prefix.

    The shape of a ``_SENSITIVE_HOME_DIRS`` row, so the gate anchors and re-anchors them
    (``KIROCREW_HOME``) exactly as it does a core row.

    The shipped built-ins' manifests are read here too, the same way. Their static rows
    come from one read at import, so a manifest that did not read then (another process
    held it open) would leave its rows out for the process's life; read again, it fences
    its app's whole data directory while it does not read cleanly, and its declared rows
    once it does. The gate leaves out the rows its static lists already hold.
    """
    # Imported at call time, so loading this module never loads the security package.
    from kiro_crew.security.paths_lists import _CREW_HOME_PREFIXES

    def rows(leaves: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(f"{prefix}/{leaf}" for leaf in leaves for prefix in _CREW_HOME_PREFIXES)

    installed = tool_gate_crew_leaves()
    shipped = _gate_declarations(_builtin_manifests(), CREDENTIAL_MASKS)[0]
    return ToolGateLeaves(
        rows((*installed.declared, *shipped.declared)),
        rows((*installed.unreadable, *shipped.unreadable)),
    )


def declarations_generation() -> int:
    """A counter :func:`remember_declaration` bumps, so a reused listing can be retired."""
    return _generation


def remember_declaration(app: str, *, kind: DeclarationKind = CREDENTIAL_MASKS) -> None:
    """Make *app*'s retained record match its installed ``app.json``.

    Called by the gateway whenever it records the installed app and before an update removes
    the manifest or an uninstall moves the app's data, so the masks outlive the manifest.
    Only a manifest that reads cleanly (:func:`_clean_declaration`) changes the record: one
    declaring nothing removes it. A missing, unreadable, unparseable, misnamed or invalid
    ``app.json`` (a built-in's record, a tree mid-copy, a hand edit) leaves the record as
    it is, because the data beside it may still hold the files the last clean manifest
    declared. Raises ``OSError`` when the record cannot be written or removed: an
    uninstall that keeps the data refuses on it rather than leave a credential unmasked.
    Either way it bumps :func:`declarations_generation`, so the agent tool gate's next
    check lists the declarations afresh instead of reusing a listing taken before.
    """
    if not _APP_NAME_RE.fullmatch(app):
        return
    try:
        _remember_declaration(app, kind)
    finally:
        _bump_generation()


def _bump_generation() -> None:
    global _generation
    with _lock:
        _generation += 1


def _remember_declaration(app: str, kind: DeclarationKind) -> None:
    """:func:`remember_declaration`'s record update."""
    manifest = config_dir() / APPS_LEAF / app / "app.json"
    if not manifest.is_file():
        return
    entries = _clean_declaration(manifest, app, kind)
    if entries is None:
        logger.warning(
            "app %s: keeping its retained %s record as it is, because %s does not read " "cleanly",
            app,
            kind.key,
            manifest,
        )
        return
    record = record_path(app, kind=kind)
    if entries:
        body = json.dumps({"name": app, kind.key: list(entries)}, indent=2) + "\n"
        atomic_write(record, body, restrict_to_owner=True)
    else:
        record.unlink(missing_ok=True)


def adopt_restored_record(app: str, bundle_record: Path, live_record: Path) -> bool:
    """Add the masks a restored bundle's record for *app* declares to *live_record*.

    A restore calls this before it moves the app's data, so a credential the data holds is
    masked on this host before it lands, the app's own ``app.json`` there or not. Tightening
    only, like every record: the live record's entries stay and the bundle's are added after
    them; a live record that does not read cleanly is left as it is, since it already
    fences the whole data folder. True when the record was written. Raises ``OSError``
    when it cannot be written, or when the bundle's record is there but does not read
    cleanly: on its source host that record fences the whole data folder, and the sandbox
    masks no entry of it, so the data must not land without it. Raises it too when the
    union would not read cleanly (past :data:`MAX_ENTRIES`), since the sandbox would then
    mask none of it. The caller refuses before any data moves.

    shortcut: the masks last until the app's install here rewrites the record from its own
    ``app.json`` (:func:`remember_declaration`), as an update does; carry them past that
    only if an install that declares fewer masks than the source ever needs to.
    """
    if not _APP_NAME_RE.fullmatch(app):
        # Not a name the sandbox reads masks for either (`_installed_manifests`).
        return False
    try:
        live_st = os.lstat(live_record)
    except FileNotFoundError:
        live_st = None
    if live_st is not None and not stat.S_ISREG(live_st.st_mode):
        # A directory or link at the record's name is listed as neither an app nor a
        # record (`_installed_manifests`), so it fences nothing: the data must not land,
        # whatever the bundle brings.
        raise OSError(f"{live_record.name} here is not a regular file")
    if not os.path.lexists(bundle_record):
        return False
    incoming = _clean_declaration(bundle_record, app)
    if incoming is None:
        raise OSError(f"the bundle's credential-masks record for {app} does not read cleanly")
    if not incoming:
        return False
    live, clean = _read_declaration(live_record, app)
    if not clean:
        # A record that does not read cleanly fences the app's whole data folder; a list
        # written over it would narrow that fence, so it stays as it is.
        logger.warning("app %s: kept its unreadable %s as it is", app, live_record)
        return False
    # Both sides are valid already, so the union drops duplicates and any entry a
    # directory entry now covers, and only then meets the entry cap: past it a record
    # declares nothing, so the restore refuses instead.
    merged = list(_without_covered((*live, *incoming)))
    if not merged or declaration_errors(merged):
        raise OSError(
            f"{app}'s credential masks here and in the bundle together exceed "
            f"{MAX_ENTRIES} entries or overlap"
        )
    if merged == list(live):
        return False
    body = json.dumps({"name": app, MANIFEST_KEY: merged}, indent=2) + "\n"
    try:
        # A host that has never installed an app has no `apps/` yet.
        live_record.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(live_record, body, restrict_to_owner=True)
    finally:
        _bump_generation()
    return True


def clear_cache() -> None:
    """Forget every parsed manifest and the shipped packages' listing (tests)."""
    global _builtin_listing
    with _lock:
        _cache.clear()
    _builtin_listing = None
    _bump_generation()
