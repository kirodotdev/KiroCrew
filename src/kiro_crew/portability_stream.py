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
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePath
from types import ModuleType
from typing import Any, cast

from kiro_crew import pinned_fs
from kiro_crew import portability_bot_export as _bots
from kiro_crew.cron_service.store_location import component_source
from kiro_crew.member_memory_backup import hold_stores_for_read
from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME
from kiro_crew.notifications.bus import without_restricted_notes
from kiro_crew.owner_only_files import SQLITE_SIDECAR_SUFFIXES
from kiro_crew.snapshot import (
    CRONS_ARCHIVE_FILE,
    CRONS_HOME_FILE,
    EXPORT_MANIFEST_VERSION,
    _caller_name,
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

#: The export roster: ``(name, slug)`` per Bot, as ``portability_bot_export.load_roster``.
_Roster = Sequence[tuple[str, str]]


#: The export's Bots, read once per export (``portability_bot_export.export_bots``):
#: the measurement pass and the writer both use this one value, so the archive's Bot
#: stores, its manifest fields and the footprint the chat budget is measured against
#: all describe the same roster.
BotExport = _bots.ExportBots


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
    mc = _pf._mc_dir()
    ts = _pf.datetime.now(_pf.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = f"kirocrew-export-{ts}"

    _pf._wal_checkpoint(mc / "memory.db")
    _pf._wal_checkpoint(mc / "memory_index.db")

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


def _add_sqlite_member(zf: zipfile.ZipFile, src: Path, arcname: str) -> int:
    """Back up the database *src* straight into *zf* as *arcname*; return its size.

    The backup streams into the open member (`_backup_sqlite`), so a large memory
    store is never held whole in RAM. The member carries its write time and mode
    ``0600``. ``force_zip64`` because the size is not known when the local header goes
    out, like `_add_from_fd`.
    """
    _pf = _facade()
    info = zipfile.ZipInfo(arcname, date_time=time.localtime(time.time())[:6])
    info.compress_type = zf.compression
    info.external_attr = 0o600 << 16
    with zf.open(info, "w", force_zip64=True) as dest:
        return _pf._backup_sqlite(src, dest)


#: How many times a product database is copied again when its log restarted under the copy.
_TREE_DATABASE_COPY_ATTEMPTS = 3

#: A SQLite WAL header: magic, version, page size, checkpoint count, salts, checksums.
_WAL_HEADER_BYTES = 32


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


def _copy_out(fd: int, dest: Path) -> None:
    """Copy the whole file behind *fd* to *dest*, a file in a private directory."""
    os.lseek(fd, 0, os.SEEK_SET)
    with os.fdopen(os.dup(fd), "rb") as src, open(dest, "wb") as out:
        shutil.copyfileobj(src, out)


def _database_state(fd: int, log_fd: int | None) -> tuple[object, ...]:
    """What must not change while the database *fd* and its log *log_fd* are copied.

    With a log: which file it is and its header, which SQLite rewrites whenever it
    restarts the log. A checkpoint writes into the main file only pages whose frames are
    still in that log, so a main file copied while one runs is made whole again from the
    log copied after it. An empty log has no header, and a sync that writes it and
    checkpoints it empty again leaves its mark only on the main file, so then, as without a
    log, the main file's size and times count too.
    """
    st = os.fstat(fd)
    main = (st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    if log_fd is None:
        return main
    log = os.fstat(log_fd)
    os.lseek(log_fd, 0, os.SEEK_SET)
    header = os.read(log_fd, _WAL_HEADER_BYTES)
    return (log.st_dev, log.st_ino, header, *(main if len(header) < _WAL_HEADER_BYTES else ()))


def _add_tree_database(
    zf: zipfile.ZipFile, mc_real: str, rel: PurePath, fd: int, arcname: str
) -> int:
    """Archive the product database the walk opened as *fd* as one consistent file.

    The gateway holds it open under WAL, so part of it lives in its ``-wal``. Both files
    are read through descriptors the export's own checks opened (`_open_contained_file`),
    never by name, into a private directory, and SQLite backs that pair up into one file
    (`_add_sqlite_member`). When the log restarted between the two copies, or the database
    behind an empty log changed (`_database_state`), the pair is copied again; after the
    last attempt the export fails rather than carry a library the import would refuse.
    """
    _pf = _facade()
    log_rel = rel.with_name(rel.name + "-wal")
    with tempfile.TemporaryDirectory() as private:
        copy = Path(private, rel.name)
        log_copy = Path(private, log_rel.name)
        for _attempt in range(_TREE_DATABASE_COPY_ATTEMPTS):
            with _pf._open_contained_file(mc_real, log_rel) as log_fd:
                before = _database_state(fd, log_fd)
                _copy_out(fd, copy)
                if log_fd is None:
                    log_copy.unlink(missing_ok=True)
                else:
                    _copy_out(log_fd, log_copy)
            with _pf._open_contained_file(mc_real, log_rel) as log_fd:
                if _database_state(fd, log_fd) == before:
                    return _add_sqlite_member(zf, copy, arcname)
    raise OSError(f"{rel.as_posix()} kept changing while it was copied; export again")


def _build_export_zip(
    zf: zipfile.ZipFile,
    prefix: str,
    *,
    include_sessions: bool,
    memory_only: bool,
    include_agent_templates: bool,
    session_order: _SessionOrder | None = None,
    bot_export: BotExport | None = None,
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

    *bot_export* is the roster :func:`plan_export` computed; ``None`` computes it here.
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
        if src.is_file() and not src.is_symlink():
            contents_summary[db_name] = _add_sqlite_member(zf, src, f"{prefix}/{db_name}")

    # Directory trees: workspace, plan_memory, skills
    #
    # ``mc`` is resolved once, before the walk, and the walk is anchored on the
    # RESOLVED root: ``$KIROCREW_HOME`` may itself legitimately be a link, and
    # ``pin_directory`` refuses a reparse point at a name, so pinning the
    # configured spelling would return an empty archive on such a host.
    mc_real = os.path.realpath(mc)
    dir_counts: dict[str, int] = {}
    # ``skill_count`` counts skill directories, not files, the same way the CLI
    # backup manifest does: a skill with scripts and references is still one skill.
    skill_dirs: set[str] = set()
    # A memory-only export walks only the memory half of the workspace; its
    # files still count as ``workspace_files`` so the import preview reads them.
    trees = _pf.MEMORY_ONLY_TREES if memory_only else ("workspace", "plan_memory", "skills")
    for dirname in trees:
        count = 0
        for rel, fd in _pf._walk_contained(mc_real, PurePath(dirname), _keep_tree_member):
            try:
                # A zip member name is POSIX-separated by spec; ``as_posix()`` keeps
                # it from depending on ``ZipInfo`` rewriting ``os.sep``.
                arcname = f"{prefix}/{rel.as_posix()}"
                if is_product_tree_database(rel.as_posix()):
                    _add_tree_database(zf, mc_real, rel, fd, arcname)
                else:
                    _pf._add_from_fd(zf, fd, arcname)
            finally:
                os.close(fd)
            count += 1
            if dirname == "skills" and len(rel.parts) > 2:
                skill_dirs.add(rel.parts[1])
        top = dirname.split("/", 1)[0]
        dir_counts[top] = dir_counts.get(top, 0) + count
    contents_summary["workspace_files"] = dir_counts.get("workspace", 0)
    if not memory_only:
        contents_summary["plan_memory_files"] = dir_counts.get("plan_memory", 0)
        contents_summary["skill_count"] = len(skill_dirs)

    # Each roster Bot's own stores: its dashboard record, briefing and claimed
    # welcome, and the artifact package its dashboard pins. Bindings, rules, goals,
    # page snapshots and crewmate files are never carried (`portability_bot_export`).
    bot_fields: Mapping[str, Any] = {}
    if not memory_only:
        found = bot_export if bot_export is not None else _bots.export_bots(mc_real)
        bot_files = 0
        for rel, fd in _bots.iter_bot_store_files(mc_real, found.roster):
            try:
                _pf._add_from_fd(zf, fd, f"{prefix}/{rel.as_posix()}")
            finally:
                os.close(fd)
            bot_files += 1
        contents_summary["bot_store_files"] = bot_files
        bot_fields = found.fields

    # Named memory stores: the same pinned walk, with the tree's own filter and the
    # fence lifted (see `_open_verified`). A store's databases go through the backup
    # API like the root ones -- the gateway holds every store open under WAL while
    # this runs -- and the filter has already dropped their sidecars.
    stores: set[str] = set()
    with hold_stores_for_read(Path(mc_real) / MEMORY_STORES_DIR_NAME):
        for rel, fd in _pf._walk_contained(
            mc_real, PurePath(MEMORY_STORES_DIR_NAME), _pf._keep_store_for_export, fenced_ok=True
        ):
            try:
                arcname = f"{prefix}/{rel.as_posix()}"
                if is_product_tree_database(rel.as_posix()):
                    real = pinned_fs.fd_real_path(fd)
                    if real is None:
                        continue
                    _add_sqlite_member(zf, Path(real), arcname)
                else:
                    _pf._add_from_fd(zf, fd, arcname)
            finally:
                os.close(fd)
            if len(rel.parts) > 1:
                stores.add(rel.parts[1])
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
    manifest.update(bot_fields)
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
    bots: _Roster | None = None,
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
    is never resolved. *bots* is the export's roster; ``None`` reads it here.

    A Bot store file is opened by the walk and sized by ``fstat``, like the trees:
    the walk yields a containment-checked descriptor, not a parent directory to
    ``fstatat`` in, and the pinned package is learned by reading ``instance.json``.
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
        if src.is_file() and not src.is_symlink():
            members += 1
            nbytes += _pf._sqlite_logical_size(src)

    trees = _pf.MEMORY_ONLY_TREES if memory_only else ("workspace", "plan_memory", "skills")
    for dirname in trees:
        for rel, fd in _pf._walk_contained(mc_real, PurePath(dirname), _keep_tree_member):
            try:
                members += 1
                nbytes += os.fstat(fd).st_size
                if is_product_tree_database(rel.as_posix()):
                    # Its one member holds at most the main file and its log.
                    with _pf._open_contained_file(mc_real, rel.with_name(rel.name + "-wal")) as log:
                        nbytes += 0 if log is None else os.fstat(log).st_size
            finally:
                os.close(fd)

    if not memory_only:
        roster = bots if bots is not None else _bots.load_roster(mc_real)
        for _rel, fd in _bots.iter_bot_store_files(mc_real, roster):
            try:
                members += 1
                nbytes += os.fstat(fd).st_size
            finally:
                os.close(fd)

    with hold_stores_for_read(Path(mc_real) / MEMORY_STORES_DIR_NAME):
        for rel, fd in _pf._walk_contained(
            mc_real, PurePath(MEMORY_STORES_DIR_NAME), _pf._keep_store_for_export, fenced_ok=True
        ):
            try:
                if is_product_tree_database(rel.as_posix()):
                    real = pinned_fs.fd_real_path(fd)
                    if real is None:
                        continue
                    members += 1
                    nbytes += _pf._sqlite_logical_size(Path(real))
                else:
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
        "bot_export",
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
        bot_export: BotExport | None = None,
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
        self.bot_export = bot_export


def plan_export(
    *,
    include_sessions: bool = False,
    memory_only: bool = False,
    include_agent_templates: bool = False,
) -> ExportPlan:
    """Decide a streaming export's shape with a stat-only pass; no bytes are built.

    Runs the WAL checkpoints the build needs, fixes the archive timestamp/prefix,
    enumerates the agent templates that would be bundled, and -- when chats are
    asked for -- estimates the chat selection (:func:`_plan_sessions`) against a
    stat-only measurement of the non-session members (:func:`_measure_nonsession_footprint`).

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

    _pf._wal_checkpoint(mc / "memory.db")
    _pf._wal_checkpoint(mc / "memory_index.db")

    mc_real = os.path.realpath(mc)
    # One read of config.json and one roster for the whole export: the measurement
    # below and the writer (`stream_export_zip`) both use it.
    bot_export = None if memory_only else _bots.export_bots(mc_real)

    bundled_templates: list[str] = []
    agent_templates_past_cap = 0
    if include_agent_templates:
        carried, past_cap = _pf.bundled_agent_templates()
        bundled_templates = [stem for stem, _spec in carried]
        agent_templates_past_cap = past_cap

    session_order: _SessionOrder | None = None
    sessions_skipped = 0
    if include_sessions:
        base_members, base_bytes = _measure_nonsession_footprint(
            mc_real,
            memory_only=memory_only,
            include_agent_templates=include_agent_templates,
            bots=bot_export.roster if bot_export is not None else None,
        )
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
        # The real count is known only once the archive is written; every Bot store
        # file is one of the non-session members, so that total is an upper bound
        # and the reserve is never smaller than the manifest the writer produces.
        contents_summary["bot_store_files"] = base_members
        if bot_export is not None:
            manifest_skeleton.update(bot_export.fields)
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
        bot_export=bot_export,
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
            bot_export=plan.bot_export,
        )
