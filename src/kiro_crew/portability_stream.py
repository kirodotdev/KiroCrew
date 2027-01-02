"""Export-archive building for :mod:`kiro_crew.portability`.

The planning pass (:class:`ExportPlan`, :func:`plan_export`) and the two archive
builders -- :func:`create_export_zip` (in-memory, over a ``BytesIO``) and
:func:`stream_export_zip` (over a byte sink, for the streaming HTTP download) --
plus the helpers they rely on (:func:`_build_export_zip`,
:func:`_measure_nonsession_footprint`).

Callers import these names from :mod:`kiro_crew.portability`, which re-exports them.
The primitives shared with the import side (``_mc_dir``, ``_backup_sqlite``,
``_walk_contained``, the session writer/planner, …) are read through that facade when
a builder runs (:func:`_facade`), never at import. The facade imports this module to
re-export it, and this module imports nothing that imports the facade, so either one
can be the first a process imports.
"""

from __future__ import annotations

import importlib
import io
import json
import os
import shutil
import socket
import stat
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePath
from types import ModuleType
from typing import IO, Any, cast

from kiro_crew.config import loader as config_loader
from kiro_crew.cron_service.store_location import component_source
from kiro_crew.member_memory_backup import hold_stores_for_read
from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME
from kiro_crew.notifications.bus import without_restricted_notes
from kiro_crew.owner_only_files import SQLITE_SIDECAR_SUFFIXES
from kiro_crew.snapshot import (
    CRONS_ARCHIVE_FILE,
    CRONS_HOME_FILE,
    DB_COPIED,
    EXPORT_MANIFEST_VERSION,
    _caller_name,
    _copy_database_consistently,
    is_product_tree_database,
)

_FACADE = "kiro_crew.portability"


def _facade() -> ModuleType:
    """``kiro_crew.portability``, resolved when a builder runs: the builders' patch target.

    Each builder binds it as ``_pf`` and reads the shared helpers as ``_pf.<name>``, so a
    ``monkeypatch.setattr(portability, "<name>", ...)`` reaches this code as it reaches
    the facade's own. Resolved per call, never at import: imported while this module
    loads, the facade would, in a process that imports this module first, re-export this
    module's names before they are defined; and a stored reference would go stale when a
    test purges and re-imports the facade. :data:`sys.modules` answers first, because
    ``importlib.import_module`` is an attribute a test can patch; the import answers only
    in a process that imported this module and not yet the facade.
    """
    try:
        return sys.modules[_FACADE]
    except KeyError:
        return importlib.import_module(_FACADE)


#: The stem-order type the planner hands the writer; the same alias as
#: ``portability._SessionOrder``, repeated here for the annotations below.
_SessionOrder = list[str]

__all__ = [
    "ExportPlan",
    "create_export_zip",
    "plan_export",
    "stream_export_zip",
]


def create_export_zip(
    *,
    include_sessions: bool = False,
    memory_only: bool = False,
    include_agent_templates: bool = False,
) -> tuple[bytes, dict]:
    """Create a zip archive of Kiro Crew state. Returns (zip_bytes, manifest_dict).

    *include_sessions* adds the dashboard chats (`_write_sessions`). It is off by
    default because a transcript holds everything the agent was shown, so an archive
    that carries chats is a different thing to hand around than one that does not;
    the manifest then records ``session_count`` and ``sessions_withheld``. With it
    off the archive is unchanged.

    *memory_only* narrows the archive to the snapshot's ``memory`` component
    (`MEMORY_ONLY_FILES` and `MEMORY_ONLY_TREES`): no config, crons, hooks, skills,
    other workspace files or chats, so memory can be handed to someone else without
    the rest of the install. The manifest records ``components: ["memory"]``. It
    wins over *include_sessions*.

    *include_agent_templates* adds the agent templates the crews name, and the ones
    those name in turn (:func:`bundled_agent_templates`), under ``agents/`` with every
    MCP server ``env``, ``headers`` and ``oauth.clientSecret`` value replaced by a
    placeholder. The manifest then lists them in ``agent_templates``. Off by default;
    with it off the archive is unchanged. A memory-only export carries none.
    """
    if memory_only:
        include_sessions = False
        include_agent_templates = False
    _pf = _facade()
    ts = _pf.datetime.now(_pf.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = f"kirocrew-export-{ts}"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        manifest = _build_export_zip(
            zf,
            prefix,
            include_sessions=include_sessions,
            memory_only=memory_only,
            include_agent_templates=include_agent_templates,
        )
    return buf.getvalue(), manifest


def _sqlite_member(zf: zipfile.ZipFile, arcname: str) -> IO[bytes]:
    """Open *arcname* in *zf* for a database: its write time, and mode ``0600`` on every host.

    ``force_zip64`` because the size is not known when the local header goes out, like
    `_add_from_fd`.
    """
    info = zipfile.ZipInfo(arcname, date_time=time.localtime(time.time())[:6])
    info.compress_type = zf.compression
    info.external_attr = 0o600 << 16
    return zf.open(info, "w", force_zip64=True)


def _add_sqlite_member(zf: zipfile.ZipFile, src: Path, arcname: str) -> int:
    """Back up the database *src* straight into *zf* as *arcname*; return its size.

    The backup streams into the open member (`_backup_sqlite`), so a large memory
    store is never held whole in RAM.
    """
    _pf = _facade()
    with _sqlite_member(zf, arcname) as dest:
        return _pf._backup_sqlite(src, dest)


def _keep_tree_member(rel: PurePath) -> bool:
    """`_keep_for_export`, minus the ``-wal``, ``-shm`` and ``-journal`` of a product database.

    Such a database (`is_product_tree_database`: the Knowledge library) is archived as one
    self-contained copy (`_add_tree_database`), and a log archived beside it would be
    replayed into whichever database it lands next to. The same suffixes on any other
    file are the operator's own and travel. Lexical only, like the filter it extends.
    """
    posix = rel.as_posix()
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        if posix.endswith(suffix) and is_product_tree_database(posix[: -len(suffix)]):
            return False
    return bool(_facade()._keep_for_export(rel))


def _refuse_if_replaced(rel: PurePath, src: Path, checked: os.stat_result) -> None:
    """Fail the export unless *src* is still the file the walk *checked*."""
    if not os.path.samestat(checked, os.lstat(src)):
        raise OSError(f"{rel.as_posix()} was replaced while it was copied; export again")


_same_file = os.path.samefile


def _listed_spelling(parent: str, parts: tuple[str, ...]) -> tuple[str, ...]:
    """*parts* below *parent* as the walk lists them; *parts* itself when that fails.

    On a case-insensitive volume a configured ``Project`` is the folder listed as
    ``project``: take the exact name, else the one case-insensitive match the volume
    says is the same folder.
    """
    listed: list[str] = []
    for part in parts:
        try:
            names = os.listdir(parent)
            if part not in names:
                matches = [n for n in names if n.casefold() == part.casefold()]
                if len(matches) != 1 or not _same_file(
                    os.path.join(parent, matches[0]), os.path.join(parent, part)
                ):
                    return parts
                part = matches[0]
        except OSError:
            return parts
        listed.append(part)
        parent = os.path.join(parent, part)
    return tuple(listed)


def _walked_parts(mc_real: str, path: Callable[[], str]) -> tuple[str, ...] | None:
    """*path*'s parts below the data home, spelled as the walk lists them, else ``None``.

    ``None`` when *path* cannot be resolved or does not sit in a walked tree. The walk names
    each tree by its literal spelling, whatever the volume holds.
    """
    try:
        rel = PurePath(os.path.realpath(path())).relative_to(mc_real)
    except (OSError, ValueError, RuntimeError):
        return None
    if not rel.parts:
        return None
    walked = ("workspace", "plan_memory", "skills")
    tree = next((t for t in walked if t.casefold() == rel.parts[0].casefold()), None)
    if tree is None:
        return None
    if tree != rel.parts[0]:
        try:
            if not _same_file(os.path.join(mc_real, tree), os.path.join(mc_real, rel.parts[0])):
                return None
        except OSError:
            return None
    return (tree, *_listed_spelling(os.path.join(mc_real, tree), rel.parts[1:]))


def _runtime_outbox(mc_real: str) -> tuple[str, ...] | None:
    """The runtime outbox's parts below the data home when a walk reaches it, else ``None``.

    The outbox is ``workspace_root()/outbox``. By default that root sits outside the data
    home, but ``KIROCREW_WORKSPACE`` or a saved ``workspace_dir`` can put it in a walked
    tree. Only the root is resolved, once, before the walk, so the keep filters stay
    lexical; ``outbox`` is joined to it unresolved, because a link there names a folder
    the walk reaches on its own path and must not be read as the outbox. The
    ``memory_stores/`` walk needs no such guard: `_keep_store_for_export` judges a store's
    contents by the any-depth rules.
    """
    root = _walked_parts(mc_real, lambda: os.fspath(config_loader.workspace_root(create=False)))
    return None if root is None else (*root, config_loader.OUTBOX_DIR_NAME)


def _without_outbox(
    outbox: tuple[str, ...] | None, keep: Callable[[PurePath], bool]
) -> Callable[[PurePath], bool]:
    """*keep*, also refusing every file below *outbox* (never a file named like it)."""
    if outbox is None:
        return keep
    n = len(outbox)
    return lambda member: not (len(member.parts) > n and member.parts[:n] == outbox) and keep(
        member
    )


def _database_sidecars(src: Path) -> dict[str, os.stat_result]:
    """Inspect without opening: a raw close here would drop the gateway's locks."""
    found = {}
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        try:
            st = os.lstat(f"{src}{suffix}")
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(
                f"the sidecar {src.name}{suffix} must be a regular file with no other hard link"
            )
        found[suffix] = st
    return found


def _add_tree_database(
    zf: zipfile.ZipFile,
    mc_real: str,
    rel: PurePath,
    src: Path,
    checked: os.stat_result,
    arcname: str,
) -> None:
    """Archive a product database *src* as one consistent file.

    The gateway holds it open under WAL, so SQLite reads it, as the snapshot does
    (`_copy_database_consistently`): a raw copy would close a descriptor of it here and
    drop the gateway's locks. SQLite takes only a path, so a file put at that name after
    the walk *checked* it fails the export before any of it is archived.
    """
    _refuse_if_replaced(rel, src, checked)
    sidecars = _database_sidecars(src)
    with tempfile.TemporaryDirectory() as private:
        copy = Path(private, rel.name)
        outcome = _copy_database_consistently(src, copy, root=Path(mc_real), rel_parts=rel.parts)
        if outcome != DB_COPIED:
            raise OSError(f"{rel.as_posix()} could not be read as a database ({outcome})")
        _refuse_if_replaced(rel, src, checked)
        # SQLite may create, grow, truncate or remove a log during a normal copy, and a write
        # may make a new -journal. A new -wal or -shm in place of an old one can be SQLite's too,
        # after every connection closed, but it cannot be told from a foreign one, so refuse.
        for suffix, after in _database_sidecars(src).items():
            if suffix == "-journal" or suffix not in sidecars:
                continue
            if not os.path.samestat(sidecars[suffix], after):
                raise OSError(
                    f"{rel.as_posix()}{suffix} was replaced while it was copied; export again"
                )
        with open(copy, "rb") as whole, _sqlite_member(zf, arcname) as dest:
            shutil.copyfileobj(whole, dest)


def _build_export_zip(
    zf: zipfile.ZipFile,
    prefix: str,
    *,
    include_sessions: bool,
    memory_only: bool,
    include_agent_templates: bool,
    session_order: _SessionOrder | None = None,
) -> dict:
    """Write every member into *zf* and return the manifest.

    The single enumeration both the in-memory builder (:func:`create_export_zip`,
    over a ``BytesIO``) and the streaming builder (`stream_export_zip`, over a sink
    that pushes bytes to the HTTP response) share, so the two produce equivalent
    archives. ``prefix`` is the archive's top directory; its timestamp is also the
    download filename's.

    *session_order* is the stem order a streaming export's pre-pass hands the writer
    (:func:`_plan_sessions`); the writer still judges each chat authoritatively.
    ``None`` lets :func:`_write_sessions` discover and sort the stems itself.
    """
    _pf = _facade()
    mc = _pf._mc_dir()
    contents_summary: dict = {}
    # Core JSON/text files (none of them is memory)
    core_files: tuple[str, ...] = (
        ()
        if memory_only
        else (
            "config.json",
            *_pf._SETTINGS_DOCUMENTS,
            "hooks.json",
            CRONS_HOME_FILE,
            "notifications.jsonl",
            "folders.json",
            "project_dir",
            "workspace_dir",
        )
    )
    for fname in core_files:
        src = mc / component_source(mc, fname)
        if src.is_file() and not src.is_symlink():
            archived = CRONS_ARCHIVE_FILE if fname == CRONS_HOME_FILE else fname
            with open(src, "rb") as fh:
                if fname == "notifications.jsonl":
                    notes = without_restricted_notes(fh.read())
                    zf.writestr(f"{prefix}/{archived}", notes)
                    contents_summary[archived] = len(notes)
                    continue
                _pf._add_from_fd(zf, fh.fileno(), f"{prefix}/{archived}")
            contents_summary[archived] = src.stat().st_size

    # The crewmate team list: one document in its own directory. Written by name like
    # the core files above -- the directory holds nothing else that rides (its lock
    # file is this host's runtime state), so the pinned tree walk below is not needed.
    teams_src = mc / "crew-teams" / "teams.json"
    if not memory_only and teams_src.is_file() and not teams_src.is_symlink():
        with open(teams_src, "rb") as fh:
            _pf._add_from_fd(zf, fh.fileno(), f"{prefix}/crew-teams/teams.json")
        contents_summary["crew-teams/teams.json"] = teams_src.stat().st_size

    # SQLite databases via backup API
    for db_name in ("memory.db", "memory_index.db"):
        src = mc / db_name
        if src.is_symlink():
            raise _pf._unverified(PurePath(db_name), "is a link or not a regular file")
        if src.is_file():
            # Only after the refusal: this opens *src* for writing, which also recovers a killed write.
            _pf._wal_checkpoint(src)
            contents_summary[db_name] = _add_sqlite_member(zf, src, f"{prefix}/{db_name}")

    # Directory trees: workspace, plan_memory, skills
    #
    # ``mc`` is resolved once, before the walk, and the walk is anchored on the
    # RESOLVED root: ``$KIROCREW_HOME`` may itself legitimately be a link, and
    # ``pin_directory`` refuses a reparse point at a name, so pinning the
    # configured spelling would return an empty archive on such a host.
    mc_real = os.path.realpath(mc)
    dir_counts: dict[str, int] = {}
    databases: list[PurePath] = []

    def add_database(rel: PurePath, src: Path, checked: os.stat_result) -> None:
        _add_tree_database(zf, mc_real, rel, src, checked, f"{prefix}/{rel.as_posix()}")
        databases.append(rel)

    # ``skill_count`` counts skill directories, not files, the same way the CLI
    # backup manifest does: a skill with scripts and references is still one skill.
    skill_dirs: set[str] = set()
    # A memory-only export walks only the memory half of the workspace; its
    # files still count as ``workspace_files`` so the import preview reads them.
    trees = _pf.MEMORY_ONLY_TREES if memory_only else ("workspace", "plan_memory", "skills")
    outbox = _runtime_outbox(mc_real)
    keep = _without_outbox(outbox, _keep_tree_member)
    for dirname in trees:
        count = -len(databases)
        for rel, fd in _pf._walk_contained(
            mc_real, PurePath(dirname), keep, on_database=add_database
        ):
            try:
                # A zip member name is POSIX-separated by spec; ``as_posix()`` keeps
                # it from depending on ``ZipInfo`` rewriting ``os.sep``.
                _pf._add_from_fd(zf, fd, f"{prefix}/{rel.as_posix()}")
            finally:
                os.close(fd)
            count += 1
            if dirname == "skills" and len(rel.parts) > 2:
                skill_dirs.add(rel.parts[1])
        count += len(databases)
        top = dirname.split("/", 1)[0]
        dir_counts[top] = dir_counts.get(top, 0) + count
    contents_summary["workspace_files"] = dir_counts.get("workspace", 0)
    if not memory_only:
        contents_summary["plan_memory_files"] = dir_counts.get("plan_memory", 0)
        contents_summary["skill_count"] = len(skill_dirs)

    # Named memory stores: the same pinned walk, with the tree's own filter and the
    # fence lifted (see `_open_verified`). A store's databases go through the backup
    # API like the root ones -- the gateway holds every store open under WAL while
    # this runs -- and the filter has already dropped their sidecars.
    stores: set[str] = set()
    databases.clear()
    with hold_stores_for_read(Path(mc_real) / MEMORY_STORES_DIR_NAME):
        for rel, fd in _pf._walk_contained(
            mc_real,
            PurePath(MEMORY_STORES_DIR_NAME),
            _pf._keep_store_for_export,
            fenced_ok=True,
            on_database=add_database,
        ):
            try:
                _pf._add_from_fd(zf, fd, f"{prefix}/{rel.as_posix()}")
            finally:
                os.close(fd)
            if len(rel.parts) > 1:
                stores.add(rel.parts[1])
    stores.update(rel.parts[1] for rel in databases)
    contents_summary["memory_store_count"] = len(stores)

    bundled_templates: list[str] = []
    if include_agent_templates:
        carried, past_cap = _pf.bundled_agent_templates()
        for stem, spec in carried:
            zf.writestr(
                f"{prefix}/{_pf.AGENT_TEMPLATES_DIR}/{stem}.json", json.dumps(spec, indent=2)
            )
            bundled_templates.append(stem)
        contents_summary["agent_template_count"] = len(bundled_templates)
        if past_cap:
            contents_summary["agent_templates_past_cap"] = past_cap

    # Build the envelope before selecting chats so their timestamp map is
    # budgeted against the same document the importer will read.
    manifest = {
        "version": _pf.MEMORY_EXPORT_MANIFEST_VERSION if memory_only else EXPORT_MANIFEST_VERSION,
        "format": "zip",
        "created_at": _pf.datetime.now(_pf.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "hostname": socket.gethostname(),
        "user": _caller_name(),
        # The importer moves the paths under this home to its own (`home_path_rewrite`).
        "home": str(Path.home()),
        "home_real": os.path.realpath(Path.home()),
        "contents": contents_summary,
    }
    if memory_only:
        manifest["components"] = ["memory"]
    if include_agent_templates:
        manifest["agent_templates"] = bundled_templates
    # The apps the export notice names, so the import can name the ones the other
    # machine has not set up (`portability_export.apps_not_set_up`).
    apps, apps_past_cap = ([], 0) if memory_only else _pf.recorded_apps()
    if apps:
        manifest["unbundled_apps"] = apps
    if apps_past_cap:
        manifest["unbundled_apps_past_cap"] = apps_past_cap
    if include_sessions:
        session_mtimes: dict[str, float] = {}
        # The writer judges each chat authoritatively under its lock (privacy +
        # the running import budget). A streaming export passes the pre-pass order
        # so the skipped-size header it already sent is an estimate of this count.
        exported, withheld, skipped = _pf._write_sessions(
            zf, mc_real, prefix, session_mtimes, manifest=manifest, order=session_order
        )
        contents_summary["session_count"] = exported
        contents_summary["sessions_withheld"] = withheld
        contents_summary["sessions_skipped_size"] = skipped
        manifest["session_mtimes"] = session_mtimes
    zf.writestr(f"{prefix}/MANIFEST.json", json.dumps(manifest, indent=2))

    return manifest


def _measure_nonsession_footprint(
    mc_real: str,
    *,
    memory_only: bool,
    include_agent_templates: bool,
) -> tuple[int, int]:
    """Stat-only ``(member_count, uncompressed_bytes)`` for every NON-session member.

    Mirrors what :func:`_build_export_zip` writes before the chats -- same files,
    same filters -- so the streaming export can budget the chat selection against the
    real baseline without compressing anything. The note history is sized whole, an
    upper bound on the copy the writer stores without its private-chat notes. A SQLite
    member is sized by its logical page total (`_sqlite_logical_size`), the bytes its
    backup writes.

    This walks the trees and stores exactly as the writer does (the pinned,
    reparse-safe `_walk_contained`), so a workspace junction is skipped here too and
    is never resolved.
    """
    _pf = _facade()
    mc = _pf._mc_dir()
    members = 0
    nbytes = 0

    core_files: tuple[str, ...] = (
        ()
        if memory_only
        else (
            "config.json",
            *_pf._SETTINGS_DOCUMENTS,
            "hooks.json",
            CRONS_HOME_FILE,
            "notifications.jsonl",
            "folders.json",
            "project_dir",
            "workspace_dir",
        )
    )
    for fname in core_files:
        src = mc / component_source(mc, fname)
        if src.is_file() and not src.is_symlink():
            members += 1
            nbytes += src.stat().st_size

    teams_src = mc / "crew-teams" / "teams.json"
    if not memory_only and teams_src.is_file() and not teams_src.is_symlink():
        members += 1
        nbytes += teams_src.stat().st_size

    for db_name in ("memory.db", "memory_index.db"):
        src = mc / db_name
        if src.is_symlink():
            raise _pf._unverified(PurePath(db_name), "is a link or not a regular file")
        if src.is_file():
            # Only after the refusal: this opens *src* for writing, which also recovers a killed write.
            _pf._wal_checkpoint(src)
            members += 1
            nbytes += _pf._sqlite_logical_size(src)

    def measure_database(_rel: PurePath, src: Path, _checked: os.stat_result) -> None:
        nonlocal members, nbytes
        _database_sidecars(src)  # before SQLite reads them
        members += 1
        nbytes += _pf._sqlite_logical_size(src)

    trees = _pf.MEMORY_ONLY_TREES if memory_only else ("workspace", "plan_memory", "skills")
    outbox = _runtime_outbox(mc_real)
    keep = _without_outbox(outbox, _keep_tree_member)
    for dirname in trees:
        for _rel, fd in _pf._walk_contained(
            mc_real, PurePath(dirname), keep, on_database=measure_database
        ):
            try:
                members += 1
                nbytes += os.fstat(fd).st_size
            finally:
                os.close(fd)

    with hold_stores_for_read(Path(mc_real) / MEMORY_STORES_DIR_NAME):
        for _rel, fd in _pf._walk_contained(
            mc_real,
            PurePath(MEMORY_STORES_DIR_NAME),
            _pf._keep_store_for_export,
            fenced_ok=True,
            on_database=measure_database,
        ):
            try:
                members += 1
                nbytes += os.fstat(fd).st_size
            finally:
                os.close(fd)

    if include_agent_templates and not memory_only:
        carried, _past_cap = _pf.bundled_agent_templates()
        for _stem, spec in carried:
            members += 1
            nbytes += len(json.dumps(spec, indent=2).encode("utf-8"))

    return members, nbytes


class ExportPlan:
    """Everything a streaming export must know BEFORE it sends the first byte.

    Produced by :func:`plan_export` from a stat-only pass. ``prefix`` is the
    archive's top directory and names the download file; ``bundled_templates`` is
    what the unbundled-templates header is computed against; ``session_order`` is
    the stem order the writer attempts, and ``sessions_skipped`` is an estimate of
    what the archive leaves out, carried in the ``X-Kirocrew-Sessions-Skipped-Size``
    header.
    """

    __slots__ = (
        "prefix",
        "created_at",
        "include_sessions",
        "memory_only",
        "include_agent_templates",
        "bundled_templates",
        "agent_templates_past_cap",
        "session_order",
        "sessions_skipped",
    )

    def __init__(
        self,
        *,
        prefix: str,
        created_at: str,
        include_sessions: bool,
        memory_only: bool,
        include_agent_templates: bool,
        bundled_templates: list[str],
        agent_templates_past_cap: int,
        session_order: _SessionOrder | None,
        sessions_skipped: int,
    ) -> None:
        self.prefix = prefix
        self.created_at = created_at
        self.include_sessions = include_sessions
        self.memory_only = memory_only
        self.include_agent_templates = include_agent_templates
        self.bundled_templates = bundled_templates
        self.agent_templates_past_cap = agent_templates_past_cap
        self.session_order = session_order
        self.sessions_skipped = sessions_skipped


def plan_export(
    *,
    include_sessions: bool = False,
    memory_only: bool = False,
    include_agent_templates: bool = False,
) -> ExportPlan:
    """Decide a streaming export's shape with a stat-only pass; no bytes are built.

    Fixes the archive timestamp/prefix, enumerates the agent templates that would be
    bundled, measures the non-session members stat-only
    (:func:`_measure_nonsession_footprint`), which raises ``DatabaseUnverified`` for a
    database the archive would lack, and -- when chats are asked for -- estimates the chat
    selection (:func:`_plan_sessions`) against that measurement.

    The returned plan lets the handler send the ``Content-Disposition`` filename and
    BOTH advisory headers on ``prepare()`` -- before the first body byte -- and hand
    the stem order to :func:`stream_export_zip`. The writer judges each chat again
    under its lock, so ``sessions_skipped`` is an advisory estimate, not an exact count.
    """
    if memory_only:
        include_sessions = False
        include_agent_templates = False
    _pf = _facade()
    mc = _pf._mc_dir()
    ts = _pf.datetime.now(_pf.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = f"kirocrew-export-{ts}"
    created_at = _pf.datetime.now(_pf.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    mc_real = os.path.realpath(mc)

    bundled_templates: list[str] = []
    agent_templates_past_cap = 0
    if include_agent_templates:
        carried, past_cap = _pf.bundled_agent_templates()
        bundled_templates = [stem for stem, _spec in carried]
        agent_templates_past_cap = past_cap

    session_order: _SessionOrder | None = None
    sessions_skipped = 0
    # Without chats too: a database the walk cannot verify stops the export here, while the
    # handler can still answer why, and not in the middle of a download.
    base_members, base_bytes = _measure_nonsession_footprint(
        mc_real, memory_only=memory_only, include_agent_templates=include_agent_templates
    )
    if include_sessions:
        # Build the same manifest skeleton the writer will, so the chat budget
        # reserves against the document the importer actually reads.
        contents_summary: dict = {}
        if include_agent_templates:
            contents_summary["agent_template_count"] = len(bundled_templates)
            if agent_templates_past_cap:
                contents_summary["agent_templates_past_cap"] = agent_templates_past_cap
        manifest_skeleton = {
            "version": EXPORT_MANIFEST_VERSION,
            "format": "zip",
            "created_at": created_at,
            "hostname": socket.gethostname(),
            "user": _caller_name(),
            "home": str(Path.home()),
            "home_real": os.path.realpath(Path.home()),
            "contents": contents_summary,
        }
        if include_agent_templates:
            manifest_skeleton["agent_templates"] = bundled_templates
        apps, apps_past_cap = _pf.recorded_apps()
        if apps:
            manifest_skeleton["unbundled_apps"] = apps
        if apps_past_cap:
            manifest_skeleton["unbundled_apps_past_cap"] = apps_past_cap
        session_order, sessions_skipped = _pf._plan_sessions(
            mc_real,
            prefix,
            base_members=base_members,
            base_bytes=base_bytes,
            manifest=manifest_skeleton,
        )

    return ExportPlan(
        prefix=prefix,
        created_at=created_at,
        include_sessions=include_sessions,
        memory_only=memory_only,
        include_agent_templates=include_agent_templates,
        bundled_templates=bundled_templates,
        agent_templates_past_cap=agent_templates_past_cap,
        session_order=session_order,
        sessions_skipped=sessions_skipped,
    )


def stream_export_zip(write: Callable[[bytes], int | None], plan: ExportPlan) -> dict:
    """Build the archive described by *plan*, pushing each chunk to *write*; returns the manifest.

    *write* is any sink that takes bytes -- in the dashboard it hands them to the
    HTTP response, so the first byte leaves as soon as the first zip chunk is ready
    rather than after the whole archive is built. The archive matches the one
    :func:`create_export_zip` builds for the same options; only the transport
    differs. The writer judges each chat under its lock in ``plan.session_order``.
    """

    class _Sink:
        # zipfile needs a writable without seek/tell to pick the streaming
        # (data-descriptor) member format; omitting those methods is what makes it
        # stream rather than seek back to patch each local header.
        def write(self, b: bytes) -> int:
            write(b)
            return len(b)

        def flush(self) -> None:
            pass

    with zipfile.ZipFile(cast(Any, _Sink()), "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        return _build_export_zip(
            zf,
            plan.prefix,
            include_sessions=plan.include_sessions,
            memory_only=plan.memory_only,
            include_agent_templates=plan.include_agent_templates,
            session_order=plan.session_order,
        )
