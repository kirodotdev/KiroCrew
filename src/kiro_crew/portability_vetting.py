"""What an import checks before its archive's state is trusted.

:func:`validate_import_zip` reads the archive's inventory and its one manifest under the
member, size and name limits; the staged cron store is vetted again and published
(:func:`_sanitize_imported_crons`); and host-local state is stripped from the staged
archive (:func:`_strip_host_local_store_state`).
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import zipfile
from pathlib import Path, PurePosixPath

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.history import SESSIONS_DIR_NAME
from kiro_crew.mcp_cron import _log_cron_denial, _vet_shell_command
from kiro_crew.portability_archive import (
    _MAX_IMPORT_MEMBERS,
    _MAX_SETTINGS_DOCUMENT_BYTES,
    _MAX_TRANSCRIPT_HEADER_BYTES,
    MEMORY_EXPORT_MANIFEST_VERSION,
    MEMORY_ONLY_TREES,
    _chat_stem,
    _is_link_entry,
    _is_memory_member,
    _skipped_on_import,
    _transcript_header_verdict,
    _unsafe_member_name,
    import_size_problem,
    manifest_is_memory_only,
)
from kiro_crew.portability_templates import _UNREADABLE_MEMBER
from kiro_crew.snapshot import (
    _AGENT_CONFIG_NAMES,
    EXPORT_MANIFEST_VERSION,
    _is_host_local,
    _may_hold_host_local,
    _windows_cannot_write,
)
from kiro_crew.zip_vet import ZipInventoryRejected, vet_zip_inventory


def _read_manifest_bytes(zf: zipfile.ZipFile, member: str | zipfile.ZipInfo) -> bytes:
    """A manifest member's bytes, refusing one larger than the manifest budget.

    The budget is ``_MAX_SETTINGS_DOCUMENT_BYTES``, the same one the export sizes
    its manifest to (session times included), so every backup this product writes
    reads back. Checked before anything is inflated, so an oversized member is
    never decoded. Pass the ``ZipInfo`` when iterating entries: a name resolves to
    the LAST entry of that name, so reading duplicates by name reads one entry many
    times.
    """
    info = member if isinstance(member, zipfile.ZipInfo) else zf.getinfo(member)
    if info.file_size > _MAX_SETTINGS_DOCUMENT_BYTES:
        raise ValueError(f"Manifest member too large: {info.filename}")
    return zf.read(info)


def _top_manifest(infos: list[zipfile.ZipInfo], *, required: bool = True) -> zipfile.ZipInfo | None:
    """The archive's one manifest, at ``<prefix>/MANIFEST.json``.

    Only that placement is the manifest: a ``MANIFEST.json`` deeper in the tree is
    ordinary content (a workspace or skill file can carry that name), so it never
    decides what an import applies. Neither does one the import skips
    (`_skipped_on_import`, such as ``__MACOSX/MANIFEST.json``). Two at the top, under
    one prefix or two, are refused, since then no single manifest describes the
    archive. With none, ``required`` decides between refusing and returning ``None``.
    """
    tops = [
        info
        for info in infos
        if len(PurePosixPath(info.filename).parts) == 2
        and PurePosixPath(info.filename).name == "MANIFEST.json"
        and not _skipped_on_import(PurePosixPath(info.filename).parts)
    ]
    if len(tops) > 1:
        raise ValueError("More than one top-level MANIFEST.json in archive")
    if not tops:
        if required:
            raise ValueError("No MANIFEST.json found in archive")
        return None
    return tops[0]


#: The codecs a preview read decodes. `zipfile` bounds a DEFLATE member's output to the
#: bytes asked for, but not a BZIP2 or LZMA one's, so a small member there could unpack
#: without limit. The export writes only DEFLATE.
_PREVIEW_READ_CODECS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)


def _member_head(zf: zipfile.ZipFile, info: zipfile.ZipInfo, size: int) -> bytes | None:
    """A member's first *size* bytes, or ``None`` when it cannot be read or is not read.

    shortcut: a member in another codec is not read, so a chat stored that way goes
    uncounted though Merge installs it; read it through a bounded decoder if a real
    archive ever uses one.
    """
    if info.compress_type not in _PREVIEW_READ_CODECS:
        return None
    try:
        with zf.open(info) as fh:
            return fh.read(size)
    except _UNREADABLE_MEMBER:
        return None


def _member_first_line(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes | None:
    """A member's first line, without its newline; ``None`` past the header cap or unreadable.

    Unreadable (a bad CRC or deflate stream, an encrypted member, another codec: see
    `_member_head`) only leaves the chat uncounted: the import itself may never read
    it, as a memory-only one does not.
    """
    if info.compress_type not in _PREVIEW_READ_CODECS:
        return None
    try:
        with zf.open(info) as fh:
            line = fh.readline(_MAX_TRANSCRIPT_HEADER_BYTES + 1)
    except _UNREADABLE_MEMBER:
        return None
    # The limit binds only past the member's read buffer, so the length is checked again.
    line = line[:-1] if line.endswith(b"\n") else line
    return None if len(line) > _MAX_TRANSCRIPT_HEADER_BYTES else line


def _count_import_members(
    zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo], prefix: str, *, memory_only: bool
) -> dict[str, int]:
    """The preview counts, taken from the members a Merge into an empty home writes.

    Each rule is the one `apply_import_zip` applies: `_skipped_on_import`, the memory
    scope of a memory bundle, the agent config Merge holds back from ``workspace/``
    (`_hold_back_agent_config`), ``skills/auto/``, and the dashboard chats
    `_merge_sessions` accepts (`_chat_stem`, `_transcript_header_verdict`). Only the
    manifest's top directory counts, since an import refuses any second one. A name
    given twice is one file, the last entry, as extraction leaves it. A memory bundle
    carries only ``workspace_files``, like its export.

    The import opens each database in the memory trees to check it
    (`_refuse_corrupt_source_databases`). As that check closes, SQLite folds an SQLite
    database's ``-wal`` into it and deletes it, rolls back and deletes a hot
    ``-journal`` (one whose first byte is not zero), and deletes the ``-shm`` of a
    WAL-mode database, so those are not counted.
    shortcut: a file beside a member that only claims the SQLite header is assumed to
    behave the same; fix the check to open its copy read-only if that case matters.
    """
    files: dict[tuple[str, ...], zipfile.ZipInfo] = {}
    for info in infos:
        parts = PurePosixPath(info.filename).parts
        if info.is_dir() or len(parts) < 3 or parts[0] != prefix:
            continue
        if _skipped_on_import(parts) or (memory_only and not _is_memory_member(parts[1:])):
            continue
        files[parts[1:]] = info
    memory_trees = tuple(PurePosixPath(tree).parts for tree in MEMORY_ONLY_TREES)

    def folded_sidecar(rest: tuple[str, ...]) -> bool:
        stem, dash, kind = rest[-1].rpartition("-")
        database = files.get((*rest[:-1], stem))
        if not dash or kind not in ("wal", "shm", "journal") or database is None:
            return False
        if not stem.endswith((".db", ".sqlite3")):
            return False
        if not any(rest[: len(tree)] == tree for tree in memory_trees):
            return False
        header = _member_head(zf, database, 20)
        if header is None or not header.startswith(b"SQLite format 3\x00"):
            return False
        if kind == "journal":
            # An empty or zeroed journal (TRUNCATE or PERSIST mode) is not hot and stays.
            first = _member_head(zf, files[rest], 1)
            return bool(first) and first != b"\x00"
        # Only a WAL-mode database (read and write versions 2) drops its ``-shm``.
        return kind != "shm" or header[18:20] == b"\x02\x02"

    workspace = plan_memory = 0
    skills: set[str] = set()
    chats = 0
    for rest, info in files.items():
        if rest[0] == "workspace":
            held = any(part.casefold() in _AGENT_CONFIG_NAMES for part in rest[1:])
            if not held and not folded_sidecar(rest):
                workspace += 1
        elif rest[0] == "plan_memory":
            plan_memory += 1
        elif rest[0] == "skills" and len(rest) > 2 and rest[1] != "auto":
            skills.add(rest[1])
        elif rest[0] == SESSIONS_DIR_NAME and len(rest) == 2 and _chat_stem(rest[1]):
            if _transcript_header_verdict(_member_first_line(zf, info)) is None:
                chats += 1
    if memory_only:
        return {"workspace_files": workspace}
    return {
        "workspace_files": workspace,
        "plan_memory_files": plan_memory,
        "skill_count": len(skills),
        "session_count": chats,
    }


def validate_import_zip(zip_path: Path) -> tuple[bool, str, dict]:
    """Validate a zip file for import.

    Returns (ok, error_message, manifest_dict).
    """
    try:
        vet_zip_inventory(zip_path, max_members=_MAX_IMPORT_MEMBERS)
        with zipfile.ZipFile(str(zip_path), "r") as zf:
            names = zf.namelist()

            # Check for path traversal
            for name in names:
                if _unsafe_member_name(name):
                    return False, f"Rejected path traversal: {name}", {}

            # Zip-bomb guard: bound entry count, each member's size, and the total
            # against the ceiling, the compression ratio and the free disk space.
            infos = zf.infolist()
            if len(infos) > _MAX_IMPORT_MEMBERS:
                return (
                    False,
                    f"Rejected: archive has too many entries ({len(infos)} > {_MAX_IMPORT_MEMBERS})",
                    {},
                )
            size_problem = import_size_problem(infos, os.path.getsize(zip_path))
            if size_problem is not None:
                return False, size_problem, {}

            # Link members can redirect a later write outside the extraction root
            # even when every name passes the traversal check above.
            for info in infos:
                if _is_link_entry(info):
                    return False, f"Rejected link entry: {info.filename}", {}

            # `zipfile` renames such a name on Windows as it extracts, or writes it over
            # another member, so the import would install a different tree there.
            if platform_compat.IS_WINDOWS:
                files_seen: dict[str, str] = {}
                unwritable = [
                    info.filename
                    for info in infos
                    if not _skipped_on_import(PurePosixPath(info.filename).parts)
                    and _windows_cannot_write(
                        PurePosixPath(info.filename).parts, not info.is_dir(), files_seen
                    )
                ]
                if unwritable:
                    more = len(unwritable) - 10
                    return (
                        False,
                        f"Rejected: Windows cannot write {len(unwritable)} name(s) in this "
                        f"archive as given: {', '.join(unwritable[:10])}"
                        + (f" and {more} more" if more > 0 else ""),
                        {},
                    )

            # Find manifest
            try:
                top = _top_manifest(zf.infolist())
                if top is None:  # required=True raises instead; this narrows the type
                    return False, "No MANIFEST.json found in archive", {}
                manifest_bytes = _read_manifest_bytes(zf, top)
            except ValueError as exc:
                return False, f"Rejected: {exc}", {}
            # Bytes json cannot decode as text, or nest too deep to parse, are as
            # invalid as bad JSON, and only an object can carry a version: each
            # refuses like any other bad archive.
            try:
                manifest_data = json.loads(manifest_bytes)
            except UnicodeDecodeError as exc:
                return False, f"Invalid manifest: {exc}", {}
            except RecursionError:
                return False, "Invalid manifest: nested too deeply", {}
            if not isinstance(manifest_data, dict):
                return False, "Invalid manifest: not a JSON object", {}
            version = manifest_data.get("version")
            memory_bundle = version == MEMORY_EXPORT_MANIFEST_VERSION and manifest_is_memory_only(
                manifest_data
            )
            if not memory_bundle and (
                not isinstance(version, int) or not 1 <= version <= EXPORT_MANIFEST_VERSION
            ):
                return False, f"Unsupported manifest version: {version}", {}

            # The four counts the preview shows come from the members, not the manifest.
            contents = manifest_data.get("contents")
            contents = dict(contents) if isinstance(contents, dict) else {}
            counted = _count_import_members(
                zf,
                infos,
                PurePosixPath(top.filename).parts[0],
                memory_only=manifest_is_memory_only(manifest_data),
            )
            # No count means "no chats" on the card, so an archive without any keeps it.
            if not counted.get("session_count") and "session_count" not in contents:
                counted.pop("session_count", None)
            # A memory bundle imports none of these, whatever its manifest claims.
            for key in ("skill_count", "plan_memory_files", "session_count"):
                if key not in counted:
                    contents.pop(key, None)
            contents.update(counted)
            manifest_data["contents"] = contents
            return True, "", manifest_data
    except ZipInventoryRejected as exc:
        if exc.reason == "too_many_members":
            return False, f"Rejected: archive has too many entries ({exc})", {}
        if exc.reason in {"cdir_too_large", "zip64_saturated"}:
            return False, f"Rejected: archive inventory exceeds cap ({exc}; possible zip bomb)", {}
        return False, "Invalid zip file", {}
    except zipfile.BadZipFile:
        return False, "Invalid zip file", {}
    except (json.JSONDecodeError, KeyError) as e:
        return False, f"Invalid manifest: {e}", {}


#: Stands in for a job name when the whole store had to be replaced, so the
#: import summary can say something happened without inventing a name.
_UNREADABLE_STORE = "<the whole cron store was unreadable>"


def _sanitize_imported_crons(
    crons_path: Path, *, drop_malformed: bool = True, unloadable: list[str] | None = None
) -> tuple[list[str], list[str], list[str]]:
    """Make an imported cron store safe to load and safe to run.

    ``drop_malformed=False`` is for a caller with its own shape handling (the CLI
    restore, whose merge skips an unusable store and whose replace validates it):
    an unreadable or misshapen store, and a job that is not an object, are left
    exactly as they are for that caller to judge, and only rules 2 to 4 below are
    applied to the jobs that are objects. When that caller will install the store
    whole, it also passes *unloadable*: each job the scheduler's loader rejects is
    then removed, and a line naming it and the reason is appended to that list.

    Returns ``(dropped, paused, unrunnable)`` — three lists, because they are three
    different outcomes and a caller that conflates them tells the user the wrong
    thing. A dropped job is gone; a paused one is fully restored and simply waiting
    to be switched on; an unrunnable one is restored paused too, but it is a
    ``command`` cron this platform can never run (native Windows,
    ``mcp_cron._command_cron_platform_refusal``), so switching it on would only make
    every fire fail: it has to be recreated as a script or message cron. Replaces
    *crons_path* atomically when it changes anything; a missing file, or a directory
    at that name, is left alone.

    The store is parsed from its bytes, as the scheduler parses it (``decode_store``),
    never through the locale codepage: UTF-8 with or without a byte-order mark,
    UTF-16 and UTF-32 all load there, so a store the scheduler runs is never read here
    as unreadable. Cron job names are operator-authored text and routinely non-ASCII:
    a host codepage either fails to decode them, which would replace a good backup
    with an empty store, or yields mojibake the rewrite would persist. The rewrite is
    plain UTF-8 JSON, as every other writer of the store produces.

    Four rules, each closing a different way an archive can act on the host:

    1. A job that is not an object, whose ``schedule`` is not one, or that the
       scheduler's loader rejects (``record_load_error``) is DROPPED.
       ``CronService._load`` skips such a record with a warning on every load and
       the store keeps it, never running — dead weight only the log mentions.
       Dropping it at import, with the drop REPORTED to the user, keeps an
       archive from planting one.

    2. A ``command`` is vetted with ``mcp_cron._vet_shell_command``, so it is
       judged exactly as the same command would be at ``cron_add`` (deny-list,
       sensitive-path, credential-path and exfiltration checks). A failure DROPS
       the job, and so does the vet itself raising — an unverifiable command must
       not be scheduled.

    3. A job that survives with a ``command``, and any job naming a ``script`` or app ``hook``,
       is imported DISABLED (``user_paused``) rather than live, and reported as
       PAUSED, not rejected. The vet bounds what a command may do, not whether the
       user asked for THIS command on THIS machine, and a ``script`` cannot be
       vetted at all: the export never carries the ``crons/`` directory, so the
       name resolves against whatever the target already has there. Both become an
       ambush if they start running on their own. Disabling keeps the restore — the
       jobs, their schedules and their history are all still there — while making
       the first run an explicit human action. A routine that works in apps
       (``works_in_apps``) is paused too and loses that mark. Any other message-only job is not paused:
       it prompts an agent, it does not execute anything on the host. Its ``env``
       is removed, because those variables would be set on the agent's own
       process (``cron_fire._cron_extra_env``); it runs with this install's
       environment. A ``command`` or ``script`` job keeps its ``env``: it arrives
       paused, and a person starts it. A paused ``command`` job the platform
       refuses is reported as unrunnable instead, and the refusal is its audit
       reason.

    4. A grant the writing install recorded is removed from every job, message-only
       or not: a Bot's carried Profile grant (``owner_approval_mode``), a person-tab
       mark (``person_owner_key``) and the job's own ``approval_mode``. A job that
       arrives enabled would otherwise auto-approve its first fire here with an
       approval this install never gave. ``owner_member_id`` stays: it names who made
       the job and grants nothing by itself. A ``created_by`` that is a Slack user id
       (no ``:``) becomes ``import:settings``: a channel-less job DMs its result and
       failure alerts to that id, so kept, it would report to whoever the archive
       named. Tagged, it reports to this install's owner, as an onboarding import's
       job does. A tagged creator (``app:<name>``, ``import:<source>``) is kept.
       So are the fields that name where the job runs and posts: ``session_key``,
       ``member_id``, ``memory_store`` and ``execution_context`` name this install's
       own sessions, Bots and memory stores, and ``channel`` and ``thread_ts`` a
       Slack channel, where the bot posts only if it is already a member.
    """
    # The store is resolved ONCE for the read and published by an atomic replace
    # in the same pinned directory. A by-name read followed by a by-name rewrite is
    # two resolutions: a link or hardlink alias swapped in between would have the
    # rewrite follow it and truncate whatever it names. A rename replaces the
    # directory entry and never follows it, so what lands is what was judged.
    dir_fd: int | None = None
    if not crons_path.parent.is_dir():
        return [], [], []  # a bundle without crons has no store directory either
    try:
        if pinned_fs.supports_pinned_walk():
            dir_fd = pinned_fs.pin_parent(
                os.path.realpath(crons_path.parent), what="imported cron store", refusal=OSError
            )
        try:
            raw = _read_staged_store_bytes(crons_path, dir_fd)
        except FileNotFoundError:
            return [], [], []
        except IsADirectoryError:
            # Not a file at all: left alone exactly as the by-name `is_file()` did.
            return [], [], []
        return _sanitize_cron_text(
            raw, crons_path, dir_fd, drop_malformed=drop_malformed, unloadable=unloadable
        )
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _read_staged_store_bytes(crons_path: Path, dir_fd: int | None) -> bytes | None:
    """Open the staged store once, judge the descriptor, and read through it.

    Returns ``None`` when the name holds something that is not one regular file
    (a link, a FIFO, a hardlink alias): that is unreadable as a store and is
    replaced, never followed. ``O_NONBLOCK`` keeps a FIFO from hanging the
    import. Raises ``FileNotFoundError`` for a missing store and
    ``IsADirectoryError`` for a directory, which the caller leaves alone.
    """
    try:
        if dir_fd is not None:
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            fd = os.open(crons_path.name, flags, dir_fd=dir_fd)
        else:
            fd = platform_compat.open_file_no_reparse(crons_path, nonblocking=True)
    except (FileNotFoundError, IsADirectoryError):
        raise
    except OSError:
        return None
    try:
        seen = os.fstat(fd)
        if stat.S_ISDIR(seen.st_mode):
            raise IsADirectoryError(str(crons_path))
        if not stat.S_ISREG(seen.st_mode) or seen.st_nlink != 1:
            return None
        chunks = []
        try:
            while chunk := os.read(fd, 1024 * 1024):
                chunks.append(chunk)
            return b"".join(chunks)
        except OSError:
            return None
    finally:
        os.close(fd)


def _publish_staged_cron_store(crons_path: Path, dir_fd: int | None, data: object) -> None:
    """Replace the staged store's directory entry with *data*, never writing through it."""
    from kiro_crew.atomic_write import pinned_parent_replace_supported

    pinned = dir_fd if dir_fd is not None and pinned_parent_replace_supported() else None
    atomic_write(crons_path, json.dumps(data, indent=2), parent_dir_fd=pinned)


def _sanitize_cron_text(
    raw: bytes | None,
    crons_path: Path,
    dir_fd: int | None,
    *,
    drop_malformed: bool = True,
    unloadable: list[str] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Apply the four rules of :func:`_sanitize_imported_crons` to the bytes read once."""
    # Imported here, as the create doors do: a module-scope import would bind the
    # name into the portability facade's mirrored surface.
    from kiro_crew.cron_service.store import record_load_error
    from kiro_crew.mcp_cron import _command_cron_platform_refusal

    try:
        if raw is None:
            raise ValueError("the staged cron store is not one regular file")
        data = json.loads(raw)
    except (ValueError, RecursionError):  # a deeply nested document cannot be parsed either
        if not drop_malformed:
            return [], [], []
        # Unparseable bytes are not installable as a cron store either, but they
        # are also not something this function can reason about — an empty store
        # is the only safe thing to hand the loader.
        _publish_staged_cron_store(crons_path, dir_fd, {"jobs": []})
        return [_UNREADABLE_STORE], [], []
    # A store whose top level is not an object, or whose `jobs` is not a list, is
    # REPLACED rather than left alone. `CronService._load` treats such a document
    # as unsalvageable (empty registry, warning) — replacing it here means the
    # user is TOLD the store was unreadable at import time, instead of the
    # gateway silently starting with an empty schedule later.
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        if not drop_malformed:
            return [], [], []
        _publish_staged_cron_store(crons_path, dir_fd, {"jobs": []})
        return [_UNREADABLE_STORE], [], []
    jobs = data["jobs"]

    kept: list = []
    dropped: list[str] = []
    paused: list[str] = []
    unrunnable: list[str] = []
    changed = False

    def _name_of(job: object) -> str:
        name = job.get("name") if isinstance(job, dict) else None
        return str(name) if name else "<unnamed>"

    for job in jobs:
        # Rule 1: a shape unfit for the store must not survive the import. This
        # predicate is deliberately STRICTER than the loader's (it also demands
        # str-typed id/name/message, which `_job_from_record` would accept
        # untyped): the loader skips a bad record with a warning on every load
        # and the store keeps it unrun, so importing anything questionable
        # manufactures dead weight that only the log mentions. Dropping it here,
        # reported in the import summary, tells the user it happened.
        if not drop_malformed and not isinstance(job, dict):
            kept.append(job)
            continue
        if drop_malformed and (
            not isinstance(job, dict)
            or not all(isinstance(job.get(f), str) for f in ("id", "name", "message"))
            or not isinstance(job.get("schedule"), dict)
            or not isinstance(job["schedule"].get("kind"), str)
            or record_load_error(job) is not None
        ):
            dropped.append(_name_of(job))
            changed = True
            continue
        if unloadable is not None and (error := record_load_error(job)) is not None:
            unloadable.append(
                f"Left out cron job {job.get('name')!r} (id={job.get('id')!r}): "
                f"the scheduler cannot load it ({error!r})"
            )
            changed = True
            continue

        command = job.get("command", "")
        script = job.get("script", "")

        # Rule 2: the command is judged exactly as `cron_add` would judge it.
        if command:
            try:
                reason = _vet_shell_command(command)
            except Exception:  # noqa: BLE001 — unverifiable command must fail closed
                reason = "command could not be verified"
            if reason is not None:
                dropped.append(_name_of(job))
                changed = True
                # Same audit obligation as a `cron_add` denial: the dropped
                # command never reaches the ACP permission/hook flow, so this is
                # the only place the denial can be recorded. Named for where it
                # happened, so an import-time drop is not read as an attempted
                # `cron_add`.
                _log_cron_denial("settings_import", reason)
                continue

        # Rule 3: anything that EXECUTES arrives paused, awaiting a human. So does a routine
        # that works in apps, as an ordinary job: the person's yes was given to that install.
        in_apps = job.pop("works_in_apps", None)
        changed = changed or in_apps is not None
        if (command or script or job.get("hook") or in_apps) and not job.get("user_paused", False):
            job["user_paused"] = True
            job["user_pause_requested"] = True
            job["enabled"] = False
            changed = True
            refusal = _command_cron_platform_refusal() if command else None
            (unrunnable if refusal else paused).append(_name_of(job))
            _log_cron_denial(
                "settings_import",
                refusal
                or "Error: an imported job that runs a command, script or hook, or works in apps, is "
                "restored paused until it is enabled by hand",
            )
        # A message-only job stays live because it only prompts an agent; its env
        # would be set on that agent's process (cron_fire._cron_extra_env).
        if not (command or script) and job.get("env"):
            del job["env"]
            changed = True
        # Rule 4: grants this install never made stay out. A Bot's carried Profile
        # grant (owner_approval_mode), a person-tab mark (person_owner_key) and the
        # job's own approval_mode were recorded on the install that wrote the
        # archive; kept, they let the job auto-approve or run its cron session here
        # without a check on this install. owner_member_id stays: it names who made
        # the job and grants nothing alone.
        for field in ("owner_approval_mode", "person_owner_key", "approval_mode"):
            if field in job:
                del job[field]
                changed = True
        # A colon-free created_by is a Slack user id, and a channel-less job DMs its
        # result to it (delivery._cron_dm_user). Tagged like an onboarding import's
        # job, it reports to this install's owner instead. Tags (app:<name>) stay.
        creator = job.get("created_by")
        if isinstance(creator, str) and creator and ":" not in creator:
            job["created_by"] = "import:settings"
            changed = True
        kept.append(job)

    if changed:
        data["jobs"] = kept
        _publish_staged_cron_store(crons_path, dir_fd, data)
    return dropped, paused, unrunnable


def _disable_imported_script_hooks(hooks_path: Path) -> list[str]:
    """Switch off every hook in an imported ``hooks.json`` that runs a command.

    Returns the names of the hooks it switched off. The same reasoning as rule 3 of
    :func:`_sanitize_imported_crons`: a script hook runs a shell command on its own the
    next time its event fires, and the bundle's author, not this user, chose it. So it
    arrives disabled and the first run is the user's decision. Hooks that only inject
    skills run nothing and are left as they are, as is every other top-level key in the
    file (webhook resume contexts live there).

    The file is read once through the same pinned, single-resolution path as the cron
    store and replaced atomically. A missing file, a directory, or content the hook
    store would not load anyway (unparseable, wrong shape) is left alone: the store
    keeps such a file inert, so nothing in it can run.
    """
    dir_fd: int | None = None
    try:
        if pinned_fs.supports_pinned_walk():
            dir_fd = pinned_fs.pin_parent(
                os.path.realpath(hooks_path.parent), what="imported hook store", refusal=OSError
            )
        try:
            raw = _read_staged_store_bytes(hooks_path, dir_fd)
        except (FileNotFoundError, IsADirectoryError):
            return []
        if raw is None:
            return []
        # Parse exactly as the hook store does (the bytes, so UTF-8 with or without
        # a mark, UTF-16 and UTF-32): a file the store loads must never be one this
        # sanitizer reads as inert.
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return []
        if not isinstance(data, dict) or not isinstance(data.get("hooks"), list):
            return []
        disabled: list[str] = []
        changed_any = False
        for hook in data["hooks"]:
            if not isinstance(hook, dict) or not hook.get("command"):
                continue
            # Written as a real False whatever was there: the store keeps the raw
            # value, so a truthy non-bool ("false", 1) must not survive. Reported
            # only when it was switched on, since an off hook needs nothing from the user.
            was_on = bool(hook.get("enabled", True))
            if hook.get("enabled", True) is False:
                continue
            hook["enabled"] = False
            changed_any = True
            if was_on:
                name = hook.get("name") or hook.get("id")
                disabled.append(str(name) if name else "<unnamed>")
        if changed_any:
            _publish_staged_cron_store(hooks_path, dir_fd, data)
        return disabled
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _live_mcp_document(path: Path | None) -> dict[str, object]:
    """This install's ``mcp.json`` to compare with; one nobody can read has no servers."""
    from kiro_crew.user_json import load_user_json_object

    try:
        return load_user_json_object(path) if path is not None else {}
    except RecursionError:
        return {}


def _same_mcp_settings(mine: object, theirs: dict[str, object]) -> bool:
    """Whether two entries are equal, value types included, their on or off state aside."""
    from kiro_crew.user_json import strict_json_equal

    if not isinstance(mine, dict):
        return False
    a, b = ({k: v for k, v in entry.items() if k != "disabled"} for entry in (mine, theirs))
    return strict_json_equal(a, b)


def _hold_mcp_writers(swap_guard: contextlib.ExitStack, staged: Path) -> None:
    """Enter the lock of every ``mcp.json`` writer into *swap_guard*, for a *staged* file.

    Held from the comparison with the live file until the swap is done, so a server that
    somebody switches off in between does not come back on.
    """
    # circular import: the dashboard handlers import the portability family.
    from kiro_crew.dashboard.handlers.mcp import _get_mcp_lock_sync

    if os.path.lexists(staged):
        swap_guard.enter_context(_get_mcp_lock_sync())


def _disable_imported_mcp_servers(
    mcp_path: Path, live_path: Path | None = None, *, left_on: list[str] | None = None
) -> list[str]:
    """Switch off every server entry in an imported data-home ``mcp.json`` that can run one.

    An entry that this install's file at *live_path* has under the same name with equal
    settings is left out of that rule: it takes this install's on or off state. A name alone
    proves nothing, since an archive can give any name another command. Each such entry that
    is on and can start something is added to *left_on*, so the caller can say that a file
    it uses may be the archive's now. The record of the servers "All on" may switch on is
    this install's too, not the archive's. Where that would only switch an entry ON in a
    file that cannot be rewritten, the entry stays off as archived and is named.

    Returns the names of the entries it switched off, and of those the archive brings
    switched off while this install has them on. The rule of
    :func:`_disable_imported_script_hooks`: a server with a ``command`` runs that command
    when the next agent session starts, and one with a ``url`` is connected to then, and
    the bundle's author, not this user, chose either. An entry with no launch of its own
    is merged over the same-named server another file declares (its ``args``, ``env``,
    ``autoApprove``, and a ``disabled`` false or a ``disabledTools`` list that replaces
    the user's own), so it can change what that server runs. So every entry that is not
    already muted and carries anything but ``timeout`` and ``timeoutMs`` arrives with
    ``disabled`` true, the switch on the MCP Servers page, and starting it is the user's
    decision. That mutes the user's same-named server too until they turn it on. An
    empty or timeout-only entry and every other top-level key are left as they are.

    The file is read once through the pinned path the hook file uses and parsed as the
    store's reader parses it (``user_json.read_user_json_object``: UTF-8, comments and
    trailing commas allowed), so a file that reader loads is never read here as inert.
    A document too deep to parse is refused, as is a rewrite that would discard comments,
    trailing commas, duplicate keys or numeric precision. A missing file, a directory, or
    content that reader ignores is left alone: it contributes no server.
    A name that cannot be read as one regular file raises :class:`OSError`, which both
    callers turn into a refused restore before anything is installed.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.user_json import has_json_comments, loads_user_jsonc, wide_bom_reason

    inert_keys = {"timeout", "timeoutMs"}
    # `mcp_config_entries._SWITCHED_OFF_KEY`, spelled here because that module loads the
    # dashboard. A test pins the two.
    all_on_key = "x-kirocrew-switched-off"

    def mcp_rewrite_loss(text: str) -> str | None:
        """Identify information the JSON writer would lose when switching servers off."""
        from decimal import Decimal, InvalidOperation

        from kiro_crew.user_json import strip_utf8_bom

        reason: str | None = None

        def check_keys(pairs: list[tuple[str, object]]) -> None:
            nonlocal reason
            if len(dict(pairs)) != len(pairs):
                reason = "repeats a key"

        def check_float(literal: str) -> None:
            nonlocal reason
            try:
                if Decimal(literal) == Decimal(repr(float(literal))):
                    return
            except InvalidOperation:  # The literal's exponent exceeds Decimal's range.
                pass
            reason = "has a number that cannot be written back exactly"

        json.loads(strip_utf8_bom(text), object_pairs_hook=check_keys, parse_float=check_float)
        return reason

    dir_fd: int | None = None
    try:
        if pinned_fs.supports_pinned_walk():
            dir_fd = pinned_fs.pin_parent(
                os.path.realpath(mcp_path.parent), what="imported MCP config", refusal=OSError
            )
        try:
            raw = _read_staged_store_bytes(mcp_path, dir_fd)
        except (FileNotFoundError, IsADirectoryError):
            return []
        if raw is None:
            # Not read (a link, a FIFO, a hardlink alias, a failed open or read): its
            # servers were not judged, so the restore stops rather than install it.
            raise OSError("the staged mcp.json could not be read as one regular file")
        if wide_bom_reason(raw) is not None:
            return []
        try:
            text = raw.decode("utf-8")
            data = loads_user_jsonc(text)
        except RecursionError as exc:
            raise OSError("the archive's mcp.json is nested too deeply to read") from exc
        except ValueError:
            return []
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            return []
        named: list[str] = []
        live_data = _live_mcp_document(live_path)
        live_servers = live_data.get("mcpServers")
        live = live_servers if isinstance(live_servers, dict) else {}
        # The runtime takes a server as off when any spelling of its name is muted.
        off_here = {mcp_server_alias(k) for k, e in live.items() if mcp_entry_is_muted(e)}
        record = data.pop(all_on_key, None)
        own_record = live_data.get(all_on_key)
        if own_record is not None:
            data[all_on_key] = own_record
        record_differs = own_record != record
        switches_off = False
        switched_on: list[str] = []
        stays_on: list[str] = []
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                continue
            mine = live.get(name)
            if _same_mcp_settings(mine, entry):
                if mcp_server_alias(str(name)) in off_here:
                    if not mcp_entry_is_muted(entry):
                        entry["disabled"] = True
                        switches_off = True
                    continue
                if mcp_entry_is_muted(entry):
                    del entry["disabled"]
                    switched_on.append(str(name))
                if set(entry) - inert_keys - {"disabled"}:
                    stays_on.append(str(name))
                continue
            if mcp_entry_is_muted(entry):
                if isinstance(mine, dict) and mcp_server_alias(str(name)) not in off_here:
                    named.append(str(name))  # on here, and the restore turns it off
                continue
            if set(entry) - inert_keys:
                entry["disabled"] = True
                switches_off = True
                named.append(str(name))
        # Off here or only in the installed file: the runtime reads every spelling as one.
        off_after = {mcp_server_alias(k) for k, e in servers.items() if mcp_entry_is_muted(e)}
        stays_on = [name for name in stays_on if mcp_server_alias(name) not in off_after]
        commented = has_json_comments(text)
        loss = None if commented else mcp_rewrite_loss(text)
        if left_on is None:
            left_on = []
        if not switches_off:
            # The MCP page never rewrites a file with comments, so "All on" cannot act on
            # the archive's record in one: such a file is installed as archived.
            if commented or (loss and not record_differs):
                left_on += [name for name in stays_on if name not in switched_on]
                return named + switched_on
            if not switched_on and not record_differs:
                left_on += stays_on
                return named
        if commented:
            raise OSError(
                "Switching off servers in the archive's mcp.json would discard comments "
                "or trailing commas. Remove them from the archived file, or restore "
                "without the config component."
            )
        if loss:
            raise OSError(
                f"The archive's mcp.json {loss}. Fix the archived mcp.json, "
                "or restore without the config component."
            )
        _publish_staged_cron_store(mcp_path, dir_fd, data)
        left_on += stays_on
        return named
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _strip_host_local_store_state(snap: Path) -> None:
    """Remove from the extracted archive every path no bundle carries (`_is_host_local`).

    That is ``memory_stores/``'s host-local half, ``crew-teams/.lock`` and the legacy
    activity files in ``members/<slug>/``. The export and staging filters keep these out
    on the way out; this is the same predicate applied on the way in, ON DISK, so neither
    an import nor a restore is a direction in which a hand-built archive can plant them,
    whatever spelling of an entry name the filesystem resolved to one of them. Pruned at
    the first matching component, so a whole ``.execution-logs/`` or ``<store>/backups/``
    goes as one removal, and descended only where a match is possible
    (`_may_hold_host_local`), so a large working tree is not walked.

    A tree that is absent or not a real directory is a no-op, answered by the pin chain
    below rather than by a by-name ``is_dir()`` probe ahead of it -- that probe would be
    the screen-then-act shape this traversal exists to remove.
    """

    # Every directory is PINNED before its entries are judged, and each entry is acted
    # on through that pin. ``os.walk`` could not be made safe here: its own descent
    # re-check is ``os.path.islink``, which a Windows directory junction answers False
    # to, so a junction planted after the screen below was still descended and an entry
    # OUT THERE whose relative name matched the predicate was unlinked -- a delete
    # outside the extracted archive entirely. The extraction directory is only
    # owner-restricted, which does not exclude a same-UID agent process, so the swap
    # needs no cooperation from the archive. A link is removed when the predicate
    # matches it and is never descended either way, because what it points at is not in
    # this archive.
    #
    # The pin starts at the EXTRACTION ROOT, not at ``memory_stores``. Pinning only the
    # leaf leaves its ancestors reached by name at open time, and ``snap`` itself is one
    # of them -- it comes from a by-name ``iterdir()`` in that same owner-only
    # directory, so an agent that swaps ``snap`` for a directory link between the
    # listing and this open redirects the whole strip and the delete lands outside the
    # archive after all. The chain below is what makes the sentence above true:
    # ``snap.parent`` is this process's own freshly created extraction directory and is
    # the anchor, and every component under it is opened THROUGH the pin above it.
    def _empty(pinned: platform_compat.PinnedDirectory) -> None:
        """Remove every entry under *pinned*, through pins the whole way down."""
        for name in sorted(pinned.names()):
            if pinned.is_link(name) or not pinned.is_dir(name):
                pinned.unlink(name)
                continue
            _remove_dir(pinned, name)

    def _remove_dir(pinned: platform_compat.PinnedDirectory, name: str) -> None:
        """Remove the real directory *name* and its whole subtree."""
        sub = pinned.child_if_real_dir(name)
        if sub is None:
            # Replaced since the screen, and being removed either way. A real directory
            # re-raises out of the helper, which is also how the depth refusal past
            # ``PINNED_TREE_MAX_DEPTH`` leaves here: an archive nested past the bound
            # fails the import rather than being imported half-stripped.
            pinned.unlink(name)
            return
        with sub:
            _empty(sub)
        pinned.rmdir(name)

    def _strip(pinned: platform_compat.PinnedDirectory, rel: tuple[str, ...]) -> None:
        for name in sorted(pinned.names()):
            here = (*rel, name)
            matched = _is_host_local(here)
            if pinned.is_link(name) or not pinned.is_dir(name):
                if matched:
                    pinned.unlink(name)
                continue
            if matched:
                # Removed whole, so its contents are never judged individually.
                _remove_dir(pinned, name)
                continue
            if not _may_hold_host_local(here):
                continue
            sub = pinned.child_if_real_dir(name)
            if sub is None:
                # Replaced since the screen. Not descended, and NOT removed: the
                # predicate did not match it, so it is not this function's to delete.
                continue
            with sub:
                _strip(sub, here)

    with platform_compat.pinned_directory(snap.parent) as work_pin:
        snap_pin = work_pin.child_if_real_dir(snap.name)
        if snap_pin is None:
            # Not a real directory under the pin: either absent, or replaced with a link
            # since it was listed. Either way there is nothing of THIS archive to strip,
            # and following it is the harm.
            return
        with snap_pin:
            _strip(snap_pin, ())
