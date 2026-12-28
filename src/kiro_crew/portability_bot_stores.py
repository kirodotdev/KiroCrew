"""Install each imported Bot's own stores from an instance archive, add-only.

Three stores per Bot ride an instance export: the dashboard record directory
``members/<slug>/dashboard/``, the dashboard artifact directory of its carried pin
(``portability_bot_types.carried_pin``: the record's own, or for a record that runs its
template the newest retained version's; archive ``bot-artifacts/<P>/``, published to
the data home's ``artifacts/<P>/``),
and the single files ``briefing.md`` and ``welcome_claimed.json``. The record and
the single files ride under the archive's ``bot-members/<slug>/``
(``BOT_MEMBERS_DIR``) and install to the data home's ``members/<slug>/``.
The archive is untrusted, so every store is installed the same careful way:

1. built in a stage directory inside the import's private extraction directory,
   each admitted file copied through a pinned no-follow open of the extracted
   source and an exclusive create. Each Bot's stage is created by an exclusive
   owner-only ``mkdir`` under a random name (``.bot-stage-<hex>``), so neither its
   name nor its contents come from the archive, whose top directory names the
   extraction; an entry already at that name refuses the stores (``write_failed``);
2. published only once the build finished with every admitted file copied -- a
   directory by renaming it to a hidden sibling of its destination and then
   :func:`platform_compat.publish_dir_noreplace` (which claims the destination
   with an exclusive ``mkdir`` where the filesystem has no no-replace rename), a
   single file by an exclusive create -- so a store is installed whole or not at
   all;
3. never over a store the destination already has: that store is kept whole, and
   reported ``kept`` only when the entry is this Bot's own (``held_by_other_bot``
   otherwise).

The stage directory goes with the extraction directory, and the hourly staging
sweep reclaims it after a crash, so a failed build leaves nothing to clean up.

A carried artifact is checked in the stage, from the staged bytes, BEFORE it is
published, on what the artifact store will act on (:func:`_check_staged_artifact`):
its ``meta.json`` must name the package, must hold each of
:data:`REFUSED_META_FIELDS` (the fields that make the store read or write a file
outside the artifact's own directory) only as the store's own empty value of its
type, or not at all, and decode with them empty, and must be a
dashboard artifact in every version kind. Every file the package can serve is
checked: the package holds only ``meta.json``, ``current.html`` and
``versions/v<n>.html`` up to its version; ``current.html`` is a dashboard package
bound to ``crewmate:<slug>`` that equals the highest version or has its layout (the
store takes no version for a rebind); every version is a dashboard package, and one
bound elsewhere is not published; and the canonical bytes of the pinned page (the
pinned version, or the live content when the pin is at the highest version) hash to
the pinned digest. The store's ``comments.json``
(:data:`UNSTAGED_ARTIFACT_FILES`) is not staged. A package that passes has
:data:`STRIPPED_META_FIELDS` (its ties to remote copies) removed from the staged
``meta.json`` before it is published, so it installs unpublished. A package is never
published when it fails the gate, when the archive lacks it (checked first, before the
bound dashboards here are listed), or when the scan of the bound dashboards here
(:class:`BoundIndex`) cannot prove no other package is bound to the Bot; its record is
installed all the same and the part is ``page_not_rebuilt`` with the reason
(``artifact_rejected``, ``artifact_missing``, ``digest_mismatch``,
``another_package_of_this_bot`` or ``unreadable_record``). The record is not installed
only when it cannot be read, when it pins no well-formed package slug
(``artifact_rejected``), when the archive's own package binds it to another binding
(``held_by_other_bot``, whichever Bot the import installs first), or when the
``artifacts/<P>/`` it pins is already here and is not this Bot's own (``not_restored``
/ ``held_by_other_bot`` when it is bound to another binding, ``artifact_rejected`` when
it is no dashboard, a live pointer or bound to nothing, ``unreadable_record`` when it
cannot be read). It is this Bot's own only when both its live version (what
``scan_bound_dashboards`` reads: a copy with provenance, ``source_copy_only``, counts
as any package; a live pointer never) and the version the record pins are dashboards
bound to ``crewmate:<slug>``, or the pin is at the live version's number and the live
content is the pinned page (:func:`_owned_package`). When this Bot's
dashboard record is already here but the ``artifacts/<P>/`` it pins is not, a carried
package that passes the same gate against the destination record's pin is published
add-only. A kept record whose page or package could be brought back and was not is
``page_not_rebuilt`` with the reason; it stays ``kept`` only when nothing was missing
or the archive held nothing to restore it from.

The page that runs is not carried. It is rebuilt from the checked package (or, for
an ``artifacts/<P>/`` the destination already has, from this Bot's own package there
through the same gate, and only when no other package here is bound to the Bot) and
only then is the gateway-owned snapshot written, under the instance lock. So are the
pages of the record's retained versions that pin the carried package, through the same
judge (``portability_bot_stores_retained``); one that cannot be rebuilt is the Bot's
``older_pages_not_restored`` notice, never a not-whole part. A record that runs its
template has its carried package published add-only once the record is in place, and a
refusal there never changes the record's row.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable, Collection, Iterator, Sequence
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew import pinned_fs, platform_compat, portability_bot_types
from kiro_crew.atomic_write import (
    atomic_write,
    atomic_write_at,
    discard_replacement,
    fsync_dir,
    rename_with_retry,
    retry_read_sharing_window,
    stage_replacement,
)
from kiro_crew.members import BRIEFING_FILE_NAME, MEMBERS_DIR_NAME
from kiro_crew.owner_only_files import mkdirs_owner_only, publish_staged_once
from kiro_crew.portability_bot_stores_record import (  # noqa: F401 - _move_back is read from here
    _add_record,
    _holds_a_dashboard,
    _move_back,
    _publish_bound,
    _remove_leftovers,
)
from kiro_crew.portability_bot_stores_retained import (
    Retained,
    _installed_record_doc,
    _publish_template_package,
    _rebuild_retained_pages,
    _retained_version_docs,
)
from kiro_crew.portability_bot_types import (
    BOT_ARTIFACTS_DIR,
    BOT_MEMBERS_DIR,
    MAX_RECORD_BYTES,
    UNSTAGED_ARTIFACT_FILES,
    ImportedBot,
    PartOutcome,
    carried_member_file,
    read_fd_at_most,
    safe_path_component,
    version_file_number,
)

if TYPE_CHECKING:
    from kiro_crew.artifact_store.model import Artifact

logger = logging.getLogger(__name__)

#: The notice a Bot gets when some retained dashboard version has no page after the
#: import, so a rollback to it shows the template page. It does not make the Bot not
#: whole.
OLDER_PAGES_NOTICE = "older_pages_not_restored"

#: The prefix of each Bot's stage directory inside the import's private extraction
#: directory; :func:`_new_stage` appends a random suffix.
STAGE_DIRNAME = ".bot-stage"

#: ``meta.json`` fields that refuse a carried artifact unless each holds exactly the
#: empty value the store itself writes for it (:data:`REFUSED_META_EMPTY`): they change
#: what the LOCAL artifact serves. ``ArtifactStore.get`` (``artifacts.py``) reads the
#: current view from ``source_path`` through
#: ``artifacts_source_link._try_read_source_path`` unless ``source_copy_only`` is set,
#: and the writes in ``artifacts_writes.py`` mirror edits to it through
#: ``_try_write_source_path`` (``_is_live_pointer``). ``source_root`` widens the roots
#: that read and write are allowed under (``artifacts_source_link.allowed_source_roots``).
#: ``source_copy_only`` only qualifies ``source_path``, so a carried package sets none
#: of the three.
REFUSED_META_FIELDS: tuple[str, ...] = ("source_path", "source_root", "source_copy_only")

#: The one value each :data:`REFUSED_META_FIELDS` entry may hold, the empty value
#: ``records.encode_meta`` writes for an artifact that is no live pointer. Matched by
#: type as well as value: ``records.decode_meta`` turns a present ``source_path`` or
#: ``source_root`` into a string (``str(0)`` is ``"0"``, a path) and ``source_copy_only``
#: into a bool, so a falsy ``0``, ``false``, ``[]`` or ``{}`` in a path field is as much a
#: pointer as a real path, and the raw value must be the empty one of its type.
REFUSED_META_EMPTY: dict[str, str | bool] = {
    "source_path": "",
    "source_root": "",
    "source_copy_only": False,
}


#: ``meta.json`` fields removed from a carried artifact before it is published: they
#: point at REMOTE copies and never change what the local artifact serves.
#: ``publication`` is what ``publish_sync.py`` pushes new versions to and the
#: dashboard's publish and sharing handlers report; ``fork_metadata`` is the upstream
#: ``publish_sync.py`` pulls from; ``webapp_metadata`` describes a deployed web app
#: (its target and teardown handle). The archive's values name someone else's remote
#: state, so the package is installed unpublished.
STRIPPED_META_FIELDS: tuple[str, ...] = ("publication", "fork_metadata", "webapp_metadata")

#: The claimed-welcome marker below ``members/<slug>/``; the welcome owner names it
#: ``dashboard.mate_welcome.GREETING_MARKER_FILENAME`` (pinned equal by a test).
WELCOME_CLAIMED_FILE_NAME = "welcome_claimed.json"

#: The single files below ``members/<slug>/`` installed as the ``briefing`` part.
BRIEFING_FILES: tuple[str, ...] = (BRIEFING_FILE_NAME, WELCOME_CLAIMED_FILE_NAME)

#: Largest single file copied out of the archive; a bigger one fails its store.
MAX_FILE_BYTES = 64 * 1024 * 1024

#: Budgets for listing one archive store directory.
MAX_STORE_ENTRIES = 10_000
MAX_STORE_DEPTH = 8

_FILE_MODE = 0o600

#: A version file name the gate admits: ``v<n>.html`` with ``n`` written as the store
#: writes it (``versions/v{n}.html``), so no leading zero.
_VERSION_FILE_RE = re.compile(r"v([1-9][0-9]*)\.html")

_FAILURES: tuple[type[BaseException], ...] = (OSError, pinned_fs.PinnedPathRefusal, ValueError)

#: :data:`_FAILURES` and a document nested past the JSON decoder's limit: what a step
#: that decodes archive-supplied JSON answers as its own failure instead of raising.
_DECODE_FAILURES: tuple[type[BaseException], ...] = (*_FAILURES, RecursionError)

#: The reason a store entry here is another Bot's.
_HELD = "held_by_other_bot"

#: The reason a package may not serve this Bot: another package here is bound to it.
_OWN_OTHER = "another_package_of_this_bot"

#: The reason a store the archive holds at a Bot's slug is not installed: the archive's
#: own config does not name that Bot, so the store was carried for another one.
_FOR_OTHER = "carried_for_other_bot"


def _is_link(path: Path) -> bool:
    return platform_compat.is_link_or_junction(path)


def _entry_kind(directory: Path, name: str) -> str:
    """``dir``, ``file`` or ``""`` for *name* in *directory*, classified without following."""
    try:
        st = os.lstat(directory / name)
    except OSError:
        return ""
    if _is_link(directory / name):
        return ""
    if stat.S_ISDIR(st.st_mode):
        return "dir"
    if stat.S_ISREG(st.st_mode):
        return "file"
    return ""


def _open_by_name(path: Path) -> int:
    """Open *path* for reading without following a link, by name.

    On Windows a program that holds a new file for a moment (a scanner, an indexer) can
    have this open, or an unlink of the file, refused. Each of those steps of a store
    import goes through :func:`atomic_write.retry_read_sharing_window`, as its renames go
    through ``rename_with_retry``; a file still held after that fails the step.
    """
    return retry_read_sharing_window(
        lambda: platform_compat.open_file_no_reparse(path, nonblocking=True), path
    )


def _unlink_by_name(path: Path) -> None:
    """Remove the file at *path*, waiting out a hold as :func:`_open_by_name` does."""
    retry_read_sharing_window(lambda: os.unlink(path), path)


def _copy_file(src_root: Path, src_rel: PurePath, dst_root: Path, dst_rel: PurePath) -> None:
    """Copy one extracted file into the stage through :func:`pinned_fs.copy_file_pinned`.

    Every directory component below *src_root* and *dst_root* is pinned (the stage
    chain is created owner-only as it is pinned), the source is opened without
    following a link and the destination with ``O_EXCL``. A source that is a link,
    not a regular file, has a second hard link or is over :data:`MAX_FILE_BYTES`
    copies nothing and raises ``ValueError``; a destination already there raises
    ``FileExistsError``. Where the platform cannot pin a directory (Windows) the
    source is opened by :func:`_open_by_name` and handed over as a descriptor, and the
    stage file is created by name: the stage is this import's own private directory.
    """
    skipped: list[str] = []
    with contextlib.ExitStack() as held:
        src_parent = held.enter_context(
            pinned_fs.open_pinned_descendant_dir(
                src_root, src_rel.parts[:-1], what="imported Bot store"
            )
        )
        dst_parent = held.enter_context(
            pinned_fs.open_pinned_descendant_dir(
                dst_root, dst_rel.parts[:-1], what="Bot store stage", create=True
            )
        )
        src_fd = _open_by_name(src_root / src_rel) if src_parent is None else None
        copied = pinned_fs.copy_file_pinned(
            str(src_root / src_rel),
            str(dst_root / dst_rel),
            dir_fd=src_parent,
            name=src_rel.name if src_parent is not None else None,
            src_fd=src_fd,
            dst_dir_fd=dst_parent,
            dst_name=dst_rel.name if dst_parent is not None else None,
            force_mode=_FILE_MODE,
            max_bytes=MAX_FILE_BYTES,
            on_skip=lambda reason, _path: skipped.append(reason),
        )
    if not copied:
        reason = skipped[0] if skipped else "not copied"
        raise ValueError(f"imported Bot store file {src_rel.name!r} was refused: {reason}")


def _list_files(root: Path, rel: PurePath) -> list[tuple[str, ...]]:
    """Every regular file below ``root / rel`` as component tuples, links left out.

    A pinned scan where the platform can pin, else a by-name walk that refuses to
    descend a link. Over :data:`MAX_STORE_ENTRIES` or :data:`MAX_STORE_DEPTH` raises.
    """
    if pinned_fs.supports_pinned_walk():
        with pinned_fs.open_pinned_descendant_dir(root, rel.parts, what="imported Bot store") as fd:
            if fd is None:
                raise OSError("the pinned walk yielded no descriptor")
            tree = pinned_fs.scan_tree_pinned(
                fd,
                device=os.fstat(fd).st_dev,
                max_entries=MAX_STORE_ENTRIES,
                max_depth=MAX_STORE_DEPTH,
            )
        return sorted(tree.files)
    found: list[tuple[str, ...]] = []
    stack: list[tuple[str, ...]] = [()]
    while stack:
        here = stack.pop()
        if len(here) > MAX_STORE_DEPTH:
            raise OSError("refusing an imported Bot store over its depth limit")
        with os.scandir(root.joinpath(*rel.parts, *here)) as scan:
            for entry in scan:
                key = here + (entry.name,)
                if _is_link(Path(entry.path)):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(key)
                elif entry.is_file(follow_symlinks=False):
                    found.append(key)
                if len(found) + len(stack) > MAX_STORE_ENTRIES:
                    raise OSError("refusing an imported Bot store over its entry limit")
    return sorted(found)


@contextlib.contextmanager
def _pinned_dir(root: Path, parts: Sequence[str]) -> Iterator[int | None]:
    with pinned_fs.open_pinned_descendant_dir(root, tuple(parts), what="Bot store publish") as fd:
        yield fd


def _remove_sibling(parent_fd: int, name: str) -> None:
    """Remove the staged tree :func:`_rename_noreplace` parked at *name*; log a failure."""
    try:
        shutil.rmtree(name, dir_fd=parent_fd)
    except (OSError, NotImplementedError):
        logger.warning("import: a staged Bot store stayed at %r", name, exc_info=True)


def _refuse_a_moved_parent(parent: Path, pinned_fd: int) -> None:
    """Raise unless *parent*, which a publish names by path, is still the pinned folder."""
    here, pinned = os.stat(parent, follow_symlinks=False), os.fstat(pinned_fd)
    if (here.st_dev, here.st_ino) != (pinned.st_dev, pinned.st_ino):
        raise OSError(f"the Bot store parent {parent} changed during the publish")


def _rename_noreplace(
    src_root: Path,
    src_parts: Sequence[str],
    dst_root: Path,
    dst_parts: Sequence[str],
) -> None:
    """Move directory ``src_root/src_parts`` to an ABSENT ``dst_root/dst_parts``.

    Both parents are opened pinned. The staged directory is first renamed to a
    fresh hidden sibling of the destination (the same filesystem: the stage lives
    under the data home; a cross-device rename raises ``OSError``), then published
    by :func:`platform_compat.publish_dir_noreplace`, which falls back to an
    exclusive ``mkdir`` claim where the filesystem has no atomic no-replace rename.
    A destination that exists, or appears, raises :class:`FileExistsError`; no
    other step raises it. On any failure after the first rename the sibling is
    removed, so nothing is published. Where the platform cannot pin a directory
    (Windows) ``os.rename`` (through ``rename_with_retry``) already refuses an
    existing destination.
    """
    with (
        _pinned_dir(src_root, src_parts[:-1]) as src_fd,
        _pinned_dir(dst_root, dst_parts[:-1]) as dst_fd,
    ):
        if src_fd is None or dst_fd is None:
            rename_with_retry(src_root.joinpath(*src_parts), dst_root.joinpath(*dst_parts))
            return
        sibling = f".{dst_parts[-1]}.publish-{secrets.token_hex(8)}"
        try:
            os.rename(src_parts[-1], sibling, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
        except FileExistsError as exc:
            raise OSError(f"parking a staged Bot store failed: {exc.strerror}") from exc
        parent = dst_root.joinpath(*dst_parts[:-1])
        try:
            _refuse_a_moved_parent(parent, dst_fd)
            platform_compat.publish_dir_noreplace(parent / sibling, parent / dst_parts[-1])
        except BaseException:
            _remove_sibling(dst_fd, sibling)
            raise


def _read_staged(path: Path, cap: int) -> bytes:
    """Read a file this import staged, refusing one over *cap* bytes.

    Raises ``OSError`` when it cannot be opened and ``portability_bot_types.BoundedReadError``
    (a ``ValueError``) when it is too large or a read fails, both in :data:`_FAILURES`.
    """
    fd = _open_by_name(path)
    try:
        return read_fd_at_most(fd, cap)
    finally:
        os.close(fd)


def _publish_file(data: bytes, dst_root: Path, dst_parts: Sequence[str]) -> tuple[int, int]:
    """Create ``dst_root/dst_parts`` whole with *data*, never replacing an entry there.

    The bytes are written and synced under a hidden name in the same folder, then
    published. So a stop at any point leaves the name absent or the file complete, and a
    retry finds no torn one. A name that is taken raises ``FileExistsError``. Returns the
    file's ``(st_dev, st_ino)``, so a later rollback removes this file and nothing that
    took its name.

    Where the platform can pin a directory, the hidden file is created under the pinned
    parent (:func:`pinned_fs.write_new_file_pinned`), which must still be what the path
    names at the publish, by :func:`owner_only_files.publish_staged_once`. Elsewhere
    (Windows) the publish is ``os.rename`` (through ``rename_with_retry``), which refuses
    a taken name as in :func:`_rename_noreplace`. A link there would leave the file its
    hidden name for as long as another program holds it, and an export leaves out a file
    with two names.
    """
    target = dst_root.joinpath(*dst_parts)
    with _pinned_dir(dst_root, dst_parts[:-1]) as fd:
        if fd is None:
            staged = Path(stage_replacement(target, data, mode=_FILE_MODE))
        else:
            staged = target.with_name(f".{target.name}.publish-{secrets.token_hex(8)}")
            pinned_fs.write_new_file_pinned(fd, staged.name, data, mode=_FILE_MODE, fsync=True)
        try:
            if fd is not None:
                _refuse_a_moved_parent(target.parent, fd)
            st = os.stat(staged, follow_symlinks=False)
            if fd is None:
                rename_with_retry(staged, target)
            elif not publish_staged_once(staged, target):
                raise FileExistsError(f"something is at {target.name!r}")
            fsync_dir(target.parent, best_effort=True)
        finally:
            if fd is None:
                discard_replacement(str(staged))
            else:
                with contextlib.suppress(OSError):
                    os.unlink(staged.name, dir_fd=fd)
    return st.st_dev, st.st_ino


def _unlink_created(folder: Path, name: str, ident: tuple[int, int]) -> bool:
    """Remove ``folder/name`` while it is still *ident*, waiting as :func:`_open_by_name`."""

    def refused(exc: OSError) -> None:
        raise exc

    return retry_read_sharing_window(
        lambda: pinned_fs.unlink_verified_by_name(folder, name, ident, on_error=refused),
        folder / name,
    )


def _remove_created(
    dst_root: Path, created: Sequence[tuple[Sequence[str], tuple[int, int]]]
) -> None:
    """Remove each file this import created, only while its name still holds that file."""
    for parts, ident in created:
        try:
            with _pinned_dir(dst_root, parts[:-1]) as fd:
                if fd is not None:
                    removed = pinned_fs.unlink_verified(fd, parts[-1], ident)
                else:
                    removed = _unlink_created(dst_root.joinpath(*parts[:-1]), parts[-1], ident)
        except _FAILURES:
            removed = False
        if not removed:
            logger.warning("import: a partly installed Bot file stayed at %s", "/".join(parts))


def _ensure_real_dir(root: Path, parts: Sequence[str]) -> None:
    """Create ``root/parts`` owner-only when absent, refusing a link at any level."""
    current = root
    for part in parts:
        current = current / part
        if _is_link(current):
            raise pinned_fs.PinnedPathRefusal(f"refusing to install through a link at {part!r}")
    mkdirs_owner_only(root.joinpath(*parts))


def _new_stage(parent: Path) -> Path:
    """Create one Bot's stage directory below *parent*: exclusive, owner-only, random name.

    The name is never derived from the extraction (whose top directory the archive
    picks), so no archive entry can sit inside the stage. An entry already at the
    chosen name raises ``FileExistsError``: the stage is never reused.
    """
    name = f"{STAGE_DIRNAME}-{secrets.token_hex(16)}"
    with _pinned_dir(parent, ()) as fd:
        if fd is not None:
            os.mkdir(name, 0o700, dir_fd=fd)
        else:
            os.mkdir(parent / name, 0o700)
    return parent / name


def _staged_pin(stage_record: Path) -> tuple[str, int, str]:
    """``(package slug, version, digest)`` the staged ``instance.json`` pins, or empty.

    Empty when it is not a JSON object, one nested past the decoder's limit included:
    such a record is installed and its read-back refuses it (``unreadable_record``).
    """
    from kiro_crew.dashboard_templates import instance

    try:
        raw = json.loads(_read_staged(stage_record, MAX_RECORD_BYTES).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return "", 0, ""
    if not isinstance(raw, dict):
        return "", 0, ""
    slug, version, digest, _released = instance._package_field(raw)
    return slug, version, digest


def _artifact_store(mc: Path) -> Any:
    """The destination artifact store, rooted where the data home keeps it. A test seam."""
    from kiro_crew.artifacts import ArtifactStore

    return ArtifactStore(mc / "artifacts")


def _decoded(text: str) -> Any:
    """*text* decoded as a stored dashboard envelope, before any layout validation; ``None``."""
    from kiro_crew.artifact_store import dashboard_package
    from kiro_crew.artifact_store.model import ArtifactValidationError

    try:
        return dashboard_package._decode_package(text)
    except (ArtifactValidationError, ValueError, RecursionError):
        return None


def _page_of(raw: Any, slug: str, digest: str) -> tuple[str, str]:
    """``(reason, canonical content)`` for a decoded pinned page; ``""`` when it passes.

    *raw* must validate as a dashboard package bound to ``crewmate:<slug>`` whose
    canonical bytes hash to *digest* (the canonical form ``canonical_package_content``
    gives, from the envelope already decoded).
    """
    from kiro_crew.artifact_store import dashboard_package
    from kiro_crew.artifact_store.model import ArtifactValidationError
    from kiro_crew.dashboard_templates import instance

    try:
        package = dashboard_package.validate_package(raw)
        content = dashboard_package.dump_package(package)
    except (ArtifactValidationError, ValueError, RecursionError):
        return "artifact_rejected", ""
    if package.get("bound_to") != f"crewmate:{slug}":
        return "artifact_rejected", ""
    if instance._page_digest(content) != digest:
        return "digest_mismatch", ""
    return "", content


def _write_page(slug: str, content: str) -> str:
    """Write the checked page as *slug*'s gateway-owned snapshot; ``""`` or ``write_failed``."""
    from kiro_crew.dashboard_templates import instance

    try:
        with instance._locked(instance.instance_dir(slug)):
            instance._write_page_snapshot(slug, content)
    except (OSError, instance.InstanceError):
        logger.warning("import: %r's dashboard page was not rebuilt", slug, exc_info=True)
        return "write_failed"
    return ""


def _scripts_in_force(slug: str) -> int | None:
    """How many refresh scripts the page in force for *slug* declares.

    ``None`` when the page record, or the page it pins, cannot be read: no pinned page
    is in force then. ``0`` for a Bot with no record, a template page and a page that
    declares none. Asks the function the gateway's page sync acts by
    (``dashboard.page_refresh.applied_refresh``), so the import and the sync read one
    answer.
    """
    from kiro_crew.dashboard.page_refresh import PageUnreadable, applied_refresh
    from kiro_crew.dashboard_templates import instance

    try:
        _version, entries = applied_refresh(slug)
    except (PageUnreadable, instance.InstanceError, OSError, ValueError, RecursionError):
        return None
    return len(entries)


def _note_page_scripts(bot: ImportedBot, counts: dict[str, int] | None) -> None:
    """Count the refresh scripts of the page now in force for *bot* into *counts*.

    Called where no page was in force before this step and the page's record or its
    package came from the archive. When none is in force after it either, nothing is
    counted. Which file this step wrote does not decide it: a page that was in force
    already is not counted, and a page a snapshot still here serves is. A page that
    declares none adds no entry.
    Nothing here runs a script or adds a cron job for one: the gateway's page sync
    (``dashboard.page_refresh``) adds a job, switched off, for a script that is new or
    changed here, and keeps the on or off state of a job that runs the same script.
    """
    if counts is None:
        return
    scripts = _scripts_in_force(bot.slug)
    if scripts:
        counts[bot.name] = scripts


def _page_missing(slug: str, digest: str) -> bool:
    """Whether *slug* has no page snapshot for *digest*; ``False`` when that cannot be told."""
    from kiro_crew.dashboard_templates import instance

    try:
        return not os.path.lexists(instance._page_snapshot_path(slug, digest))
    except (OSError, instance.InstanceError):
        return False


def _is_store_empty(raw: dict[str, Any], name: str) -> bool:
    """Whether *raw* lacks *name* or holds exactly its :data:`REFUSED_META_EMPTY` value."""
    if name not in raw:
        return True
    value, empty = raw[name], REFUSED_META_EMPTY[name]
    return type(value) is type(empty) and value == empty


def admitted_package_meta(raw: object, meta_path: Path, package: str) -> Artifact | None:
    """Package *package*'s metadata decoded from its raw ``meta.json`` document *raw*, or ``None``.

    The whole metadata rule for a carried package, the one entry point both sides
    call on the document they read: the import's staged gate
    (:func:`_check_staged_artifact`) and the export's carry decision for a template
    record's package (``portability_bot_export._live_binding_is``), so the export
    never carries a package the import refuses for its metadata. *raw* is what
    ``json.loads`` gave for the file at *meta_path* (named by the decoder's errors).
    It is admitted only when all of these hold:

    * ``records.decode_meta`` decodes it (any failure, one nested past the decoder's
      limit included, refuses) and its ``slug`` is *package*, the directory it is in;
    * each :data:`REFUSED_META_FIELDS` key is absent or holds exactly the store's own
      empty value of its type (:data:`REFUSED_META_EMPTY`: the decoder turns any other
      ``source_path`` or ``source_root`` value into a non-empty string, so ``0`` or
      ``[]`` there would still be a live pointer), and the decoded
      fields are empty too, so neither a live pointer nor a copy with provenance passes;
    * ``kind`` and EVERY ``version_kinds`` value are ``dashboard_package.DASHBOARD_KIND``.
    """
    from kiro_crew.artifact_store import dashboard_package, records
    from kiro_crew.artifact_store.model import ArtifactError

    if not isinstance(raw, dict):  # what decode_meta refuses too
        return None
    try:
        meta = records.decode_meta(raw, meta_path)
    except (ArtifactError, TypeError, ValueError, RecursionError):
        return None
    if meta.slug != package or not all(_is_store_empty(raw, name) for name in REFUSED_META_FIELDS):
        return None
    if any(getattr(meta, name) for name in REFUSED_META_FIELDS):
        return None
    if {meta.kind, *meta.version_kinds.values()} != {dashboard_package.DASHBOARD_KIND}:
        return None
    return meta


def _store_text(data: bytes) -> str:
    """*data* decoded the way the artifact store reads a file: UTF-8, universal newlines."""
    return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()


def _package_file_cap() -> int:
    """The most bytes of a staged package page (``current.html``, a version) the gate reads.

    The package decoder refuses text over ``dashboard_package.MAX_PACKAGE_BYTES``, and
    a file decodes to at least half its bytes (the store reads with universal newlines,
    so a CR LF pair is one character). A larger file is therefore no package whatever it
    holds, and reading more of it would only spend memory on a refusal.
    """
    from kiro_crew.artifact_store import dashboard_package

    return min(MAX_FILE_BYTES, 2 * dashboard_package.MAX_PACKAGE_BYTES)


def _same_layout(saved: str, live: str) -> bool:
    """Whether *live* is a valid package with the layout of the valid package *saved*.

    The store's own rule (``dashboard_package.layout_changed``, asked on every dashboard
    write): it takes a version only when the layout changes, so the live content always
    has its highest version's layout and differs from it at most outside the layout, as
    after a rebind. ``False`` when either text is no valid package.
    """
    from kiro_crew.artifact_store import dashboard_package
    from kiro_crew.artifact_store.model import ArtifactValidationError

    try:
        return not dashboard_package.layout_changed(saved, live)
    except (ArtifactValidationError, ValueError, RecursionError):
        return False


class _Version(NamedTuple):
    """One staged version file, as :func:`_staged_version` judged it."""

    #: Its envelope is bound to this Bot.
    own: bool
    #: For the pinned version: why it is not the page (``""``: ``page`` is the page).
    reason: str
    page: str
    #: For the highest version: the live content is the same file, or has its layout.
    live: bool


def _staged_version(
    path: Path, binding: str, slug: str, digest: str | None, live: tuple[bytes, str] | None
) -> _Version | None:
    """Read and judge ONE staged version file; ``None`` when it is no dashboard envelope.

    Whose it is (``own``) is read off the decoded envelope, before any layout
    validation, the way the dashboard's ownership readers read a stored record
    (``dashboard_package.resolve_bound_slug``, ``stored_package_binding``): a version the
    validator would reject still names an owner there. For the pinned version (*digest*
    given) the verdict is :func:`_page_of`'s when the version is this Bot's, else
    ``artifact_rejected``. For the highest version (*live* given: the bytes and the text
    of ``current.html``) ``live`` says whether the live content is that version: the
    same bytes, or the same layout (:func:`_same_layout`).

    The file's bytes, its text and its decoded envelope are local to this call, so a
    history is judged one version at a time and none of it is held while the next is
    read. Raises one of :data:`_FAILURES` when the file cannot be read or is over
    :func:`_package_file_cap`.
    """
    data = _read_staged(path, _package_file_cap())
    text = _store_text(data)
    raw, target = _envelope(text)
    if raw is None:
        return None
    own = target == binding
    reason, page = "artifact_rejected", ""
    if own and digest is not None:
        reason, page = _page_of(raw, slug, digest)
    matches = live is not None and (data == live[0] or _same_layout(text, live[1]))
    return _Version(own, reason, page, matches)


def _unpublish_foreign(art_dir: Path, foreign: Sequence[int], highest: int, live: bytes) -> None:
    """Take the staged version files that are not this Bot's out of the package.

    A numbered version whose envelope names another binding, or none, was saved while
    the package was bound elsewhere: a rebind leaves it behind, because it takes no
    version. It is not published. When the highest version goes, the live content takes
    its number: it has that version's layout (the gate checked) under this Bot's
    binding, which is what the store's revert to it would write. So the published
    package has the shape the store, this gate and the export expect, ``current.html``
    equal to its highest version. Raises one of :data:`_FAILURES`.
    """
    for number in foreign:
        name = f"v{number}.html"
        _unlink_by_name(art_dir / "versions" / name)
        if number == highest:
            _publish_file(live, art_dir, ("versions", name))


def _staged_versions(art_dir: Path, highest: int) -> list[int] | None:
    """The version numbers the staged package holds, or ``None`` when it holds more.

    Every file below *art_dir* must be ``meta.json``, ``current.html`` or
    ``versions/v<n>.html`` (``n`` written without a leading zero, ``1 <= n <=``
    *highest*), and both ``current.html`` and ``versions/v<highest>.html`` must be
    there; anything else is a file the store could serve or act on that this gate
    never read.
    """
    versions: list[int] = []
    present: set[tuple[str, ...]] = set()
    for key in _list_files(art_dir, PurePath()):
        present.add(key)
        if key in (("meta.json",), ("current.html",)):
            continue
        match = (
            _VERSION_FILE_RE.fullmatch(key[1]) if len(key) == 2 and key[0] == "versions" else None
        )
        if match is None or not 1 <= int(match.group(1)) <= highest:
            return None
        versions.append(int(match.group(1)))
    if ("current.html",) not in present or ("versions", f"v{highest}.html") not in present:
        return None
    return sorted(versions)


def _check_staged_artifact(
    art_dir: Path, package: str, slug: str, version: int, digest: str
) -> tuple[str, str]:
    """Gate a staged artifact directory before it is published, from its staged bytes.

    Returns ``(reason, canonical page)``; the reason is ``""`` when the package may
    be published. The gate decides on what the artifact store will act on, so every
    file the package can serve is checked:

    * ``meta.json``, read once as JSON, passes the whole metadata rule
      :func:`admitted_package_meta` (it decodes, names *package*, sets no
      :data:`REFUSED_META_FIELDS` field and is a dashboard in every version kind),
      the function the export's carry decision calls too; anything else, a file that
      does not read or parse included, is ``artifact_rejected``. *version* must be in
      ``1..meta.version`` (``artifact_missing`` otherwise).
    * The package holds nothing but ``meta.json``, ``current.html`` and
      ``versions/v<n>.html`` for ``n`` in ``1..meta.version``
      (:func:`_staged_versions`).
    * ``current.html``, the live content, is a dashboard package bound to
      ``crewmate:<slug>``, read off its envelope. It is byte-equal to the highest
      version's file, or it is a valid package with that version's layout
      (:func:`_same_layout`): the store takes a version only when the layout changes,
      so a rebind leaves the two different.
    * EVERY version file is a dashboard package envelope (:func:`_staged_version`). One
      bound to another binding, or to none, was saved while the package was bound
      elsewhere; it is not published, and the live content takes the highest version's
      number when that one goes (:func:`_unpublish_foreign`).
    * The page is the pinned version's when that version is this Bot's and passes
      :func:`_page_of` (validated, canonical bytes hashing to *digest*). Otherwise it
      is the live content's when the pin is at the highest version and the live content
      passes :func:`_page_of`: applying after a rebind pins the live content under the
      unchanged number. Any other pin is refused with the pinned version's reason
      (the live content's when that version is not this Bot's).

    The file rules (every point after the first) are the import's alone: the export
    applies only the metadata rule, so a package can still be carried and then refused
    for its files.

    Each file is decoded the way the store reads it (UTF-8 text, universal newlines),
    and none is read past :func:`_package_file_cap`. The live content is read first and
    held; the versions are then judged one at a time (:func:`_staged_version`), and
    what outlives a version is the pinned one's verdict and checked page. So the length
    of a package's history costs time and never memory.
    A package that passes has its :data:`STRIPPED_META_FIELDS` removed from the staged
    ``meta.json`` (``write_failed`` when that rewrite, or taking a version out, fails).
    """
    meta_path = art_dir / "meta.json"
    try:
        raw = json.loads(_read_staged(meta_path, MAX_RECORD_BYTES).decode("utf-8"))
    except _DECODE_FAILURES:
        return "artifact_rejected", ""
    meta = admitted_package_meta(raw, meta_path, package)
    if meta is None:
        return "artifact_rejected", ""
    if not 1 <= version <= meta.version:
        return "artifact_missing", ""
    binding = f"crewmate:{slug}"
    reason, content = "artifact_rejected", ""
    foreign: list[int] = []
    try:
        versions = _staged_versions(art_dir, meta.version)
        if versions is None or version not in versions:
            return "artifact_rejected", ""
        live = _read_staged(art_dir / "current.html", _package_file_cap())
        live_text = _store_text(live)
        live_raw, live_target = _envelope(live_text)
        if live_target != binding:
            return "artifact_rejected", ""
        for number in versions:
            highest = number == meta.version
            judged = _staged_version(
                art_dir / "versions" / f"v{number}.html",
                binding,
                slug,
                digest if number == version else None,
                (live, live_text) if highest else None,
            )
            if judged is None or (highest and not judged.live):
                return "artifact_rejected", ""
            if not judged.own:
                foreign.append(number)
            if number == version:
                reason, content = judged.reason, judged.page
    except _FAILURES:
        return "artifact_rejected", ""
    if reason and version == meta.version:
        # A write that changes no layout (a rebind) takes no version, and applying
        # pins the live content under the unchanged number: the pin is the live page.
        live_reason, live_page = _page_of(live_raw, slug, digest)
        if not live_reason or version in foreign:
            reason, content = live_reason, live_page
    if reason:
        return reason, ""
    try:
        _unpublish_foreign(art_dir, foreign, meta.version, live)
        if any(raw.get(name) is not None for name in STRIPPED_META_FIELDS):
            _rewrite_staged(meta_path, _stripped_meta(meta))
    except _DECODE_FAILURES:
        logger.warning("import: %r's staged package was not cleaned", package, exc_info=True)
        return "write_failed", ""
    return "", content


def _stripped_meta(meta: Any) -> bytes:
    """*meta* encoded by the store's own ``records.encode_meta``, remote ties removed."""
    from kiro_crew.artifact_store import records

    doc = json.loads(records.encode_meta(meta))
    for name in STRIPPED_META_FIELDS:
        doc.pop(name, None)
    return json.dumps(doc, indent=2, sort_keys=True).encode("utf-8")


def _rewrite_staged(path: Path, data: bytes) -> None:
    """Replace a file this import staged with *data* (UTF-8 text), synced to disk.

    Under its pinned parent through :func:`atomic_write.atomic_write_at` (the writer
    :func:`pinned_fs.write_file_pinned` publishes with): an
    ``O_EXCL|O_NOFOLLOW`` sibling written, fsynced and renamed over the leaf relative to
    the same descriptor. Where the platform cannot pin a directory (Windows), through
    :func:`atomic_write.atomic_write` by name, also fsynced; the stage is this import's
    own private directory.
    """
    with _pinned_dir(path.parent, ()) as fd:
        if fd is not None:
            atomic_write_at(fd, path.name, data.decode("utf-8"), fsync=True, mode=_FILE_MODE)
            return
    atomic_write(path, data, fsync=True, mode=_FILE_MODE)


def _archive_carries(snap: Path, package: str, version: int) -> bool:
    """Whether the archive carries ``bot-artifacts/<package>/`` with the pinned version's file.

    Read without following a link, before anything else is consulted for the package,
    and by the same name filter :func:`_stage_artifact` stages by, so a carried package
    always stages its pinned version; :func:`_stage_artifact` copies it through the
    pinned walk all the same.
    """
    from kiro_crew import portability

    carried = snap / BOT_ARTIFACTS_DIR / package
    pinned = PurePath("artifacts", package, "versions", f"v{version}.html")
    return (
        _entry_kind(snap / BOT_ARTIFACTS_DIR, package) == "dir"
        and _entry_kind(carried, "versions") == "dir"
        and _entry_kind(carried / "versions", f"v{version}.html") == "file"
        and portability._keep_for_export(pinned)
    )


def _stage_artifact(snap: Path, stage: Path, package: str) -> None:
    """Copy the archive's ``bot-artifacts/<package>/`` into the stage.

    Called only once :func:`_archive_carries` said the archive carries it; the gate
    (:func:`_check_staged_artifact`) judges what was staged. A failed copy raises one
    of :data:`_FAILURES`.
    """
    from kiro_crew import portability

    src_art = PurePath(snap.name, BOT_ARTIFACTS_DIR, package)
    files = [
        key
        for key in _list_files(snap.parent, src_art)
        if key not in UNSTAGED_ARTIFACT_FILES
        and portability._keep_for_export(PurePath("artifacts", package, *key))
    ]
    for key in files:
        _copy_file(snap.parent, src_art.joinpath(*key), stage, PurePath("artifacts", package, *key))


def _staged_held(art_dir: Path, slug: str) -> str:
    """``held_by_other_bot`` when the staged package's live page is bound to another binding.

    The archive itself gives the package to that binding, so a record of *slug*
    pinning it is not this Bot's, whichever of the two is installed first. ``""``
    otherwise; the gate (:func:`_check_staged_artifact`) judges the rest.
    """
    try:
        text = _store_text(_read_staged(art_dir / "current.html", _package_file_cap()))
    except _FAILURES:
        return ""
    target = _envelope(text)[1]
    return _HELD if target is not None and target != f"crewmate:{slug}" else ""


def _publish_artifact(stage: Path, mc: Path, package: str) -> str:
    """Publish the checked staged package to ``artifacts/<package>``, add-only.

    ``""`` when published, ``exists`` when the destination has (or gained) that
    directory, ``write_failed`` otherwise.
    """
    try:
        _ensure_real_dir(mc, ("artifacts",))
    except _FAILURES:
        # A FileExistsError here is a non-directory at ``artifacts``.
        logger.warning("import: no artifact directory for %r", package, exc_info=True)
        return "write_failed"
    try:
        _rename_noreplace(
            stage.parent, (stage.name, "artifacts", package), mc, ("artifacts", package)
        )
    except FileExistsError:
        return "exists"
    except _FAILURES:
        logger.warning("import: dashboard artifact %r was not installed", package, exc_info=True)
        return "write_failed"
    return ""


def _record_state_ok(slug: str) -> bool:
    from kiro_crew.dashboard_templates import instance

    try:
        return instance.read(slug).state != instance.STATE_ERROR
    except (OSError, ValueError, RecursionError, instance.InstanceError):
        return False


def _template_served(slug: str) -> bool:
    """Whether the installed unpinned record's template is one this install will run.

    A record naming no template is the empty state and counts as served. Otherwise the
    rule is the dashboard tab's own (``member_dashboard._trusted_page``): the catalog
    serves the id, it loads, and its origin matches the record's ``source``.
    """
    from kiro_crew.dashboard.handlers.member_dashboard import _trusted_page
    from kiro_crew.dashboard_templates import instance

    try:
        record = instance.read(slug)
    except (OSError, ValueError, RecursionError, instance.InstanceError):
        return False
    if not str(getattr(record, "template_id", "") or ""):
        return True
    return _trusted_page(slug, record) is not None


def _present(bot: ImportedBot, part: str, owned: bool) -> PartOutcome:
    """The row for a store the destination already has: kept when it is this Bot's own."""
    if owned:
        return PartOutcome(bot.name, part, "kept")
    return PartOutcome(bot.name, part, "not_restored", _HELD)


def _not_a_bound_dashboard(art: Any) -> bool:
    """Whether stored artifact *art* (its metadata is enough) can be no Bot's dashboard.

    It is not a dashboard, or it is a live pointer (``ArtifactStore._is_live_pointer``,
    the store's own rule and the one ``scan_bound_dashboards`` skips a record by): its
    bytes are a file's elsewhere, so no binding it names is held. A copy with provenance
    (``source_copy_only``) owns its bytes and is read as any dashboard.
    """
    from kiro_crew.artifact_store import dashboard_package
    from kiro_crew.artifacts import ArtifactStore

    return art.kind != dashboard_package.DASHBOARD_KIND or ArtifactStore._is_live_pointer(art)


def _envelope(text: str) -> tuple[Any, str | None]:
    """Dashboard envelope *text* decoded, and the ``bound_to`` string it names.

    ``(None, None)`` when it is no dashboard envelope; the binding is ``None`` when it
    names none. Read off the decoded envelope, before any layout validation, the way
    ``scan_bound_dashboards`` reads a stored record.
    """
    from kiro_crew.artifact_store import dashboard_package

    raw = _decoded(text)
    if not isinstance(raw, dict) or raw.get("kind") != dashboard_package.DASHBOARD_KIND:
        return None, None
    target = raw.get("bound_to")
    return raw, target if isinstance(target, str) else None


def _binding_owner(target: str | None, binding: str) -> str:
    """``""`` when *target* is *binding*, ``held_by_other_bot`` when it is another one.

    ``artifact_rejected`` when there is none: no Bot holds such a package, so it is
    no other Bot's, and it is not this one's to take either.
    """
    if target is None:
        return "artifact_rejected"
    return "" if target == binding else _HELD


class _Owned:
    """Whether ``artifacts/<P>`` here is this Bot's, and the page it would serve.

    ``owner``: ``""`` when it is this Bot's; ``held_by_other_bot`` when it is another
    binding's, ``artifact_rejected`` when it is no bound dashboard at all, or
    ``unreadable_record`` when it cannot be read. ``page``: why no page can be built
    from it although it is this Bot's (``""``: ``content`` is the checked page).
    """

    def __init__(self, owner: str = "", page: str = "", content: str = "") -> None:
        self.owner, self.page, self.content = owner, page, content


def _owned_package(
    mc: Path, package: str, slug: str, version: int, digest: str, index: "BoundIndex"
) -> _Owned:
    """Judge the destination's ``artifacts/<package>`` for *slug* and check its pinned page.

    Its metadata is read first, alone: a package that is no dashboard, or is a live
    pointer (:func:`_not_a_bound_dashboard`), is ``artifact_rejected`` before any of its
    content is read. It is this Bot's only when BOTH its live version (what
    ``scan_bound_dashboards`` and ``resolve_bound_slug`` read, taken from *index* when
    its complete scan read the package, else read here) and the PINNED *version* (what
    the record would serve) are dashboards bound to ``crewmate:<slug>``
    (:func:`_binding_owner`). A rebind writes a new ``bound_to`` without a new version,
    so the pinned version alone does not say whose the package is now. The pinned
    version is read and decoded once, and its envelope is the page checked by
    :func:`_page_of`. A package of this Bot's lacking the pinned version has page
    ``artifact_missing``.

    One case is this Bot's although the pinned version is not: applying after a
    rebind pins the LIVE content under the unchanged number, and the snapshot at that
    number still names the binding the layout was saved under. So when the pinned
    version names another binding (or none), or is not the pinned page, and the pin is
    at the live version's number, the live content is checked, and when it passes
    :func:`_page_of` it is the page. A live content that does not pass, or cannot be
    read, leaves the pinned version's verdict.

    Each of the first three reads (the metadata, the live version, the pinned version)
    answers any of the store's read failures (``artifacts.STORED_READ_FAILURES``) with
    ``unreadable_record``.
    """
    from kiro_crew.artifact_store.model import ArtifactNotFoundError
    from kiro_crew.artifacts import STORED_READ_FAILURES

    store = _artifact_store(mc)
    binding = f"crewmate:{slug}"
    try:
        meta = store._load_meta(package)
    except STORED_READ_FAILURES:
        # Whose a directory with no readable record is cannot be told.
        return _Owned("unreadable_record")
    if _not_a_bound_dashboard(meta):
        return _Owned("artifact_rejected")
    target = index.live_binding(package)
    if target is None:
        from kiro_crew.artifact_store import dashboard_package

        # Read by the scan's own rule (dashboard_package.live_binding_of), so a
        # complete and an incomplete scan judge one package the same way.
        try:
            live = store.get(package)
            target = dashboard_package.live_binding_of(live.content or "")
        except STORED_READ_FAILURES:
            return _Owned("unreadable_record")
    owner = _binding_owner(target, binding)
    if owner:
        return _Owned(owner)
    try:
        pinned = store.get(package, version=version)
    except ArtifactNotFoundError:
        return _Owned(page="artifact_missing")
    except STORED_READ_FAILURES:
        return _Owned("unreadable_record")
    if _not_a_bound_dashboard(pinned):
        return _Owned("artifact_rejected")
    raw, target = _envelope(pinned.content or "")
    owner = _binding_owner(target, binding)
    page, content = ("", "") if owner else _page_of(raw, slug, digest)
    if (owner or page) and version == meta.version:
        # A write that changes no layout (a rebind) takes no version, and applying
        # pins the live content under the unchanged number. The live content that
        # passes the pin's check is then the page, whatever the snapshot at that
        # number still names. A live content that does not leaves the verdict as it is.
        try:
            live_raw, _live_target = _envelope(store.get(package).content or "")
        except STORED_READ_FAILURES:
            live_raw = None
        if live_raw is not None:
            live_page, live_content = _page_of(live_raw, slug, digest)
            if not live_page:
                return _Owned(content=live_content)
    return _Owned(owner, page, content)


class BoundIndex:
    """The destination's dashboard artifacts by the binding they name, one read per publish.

    One ``dashboard_package.scan_bound_dashboards`` of the destination store, the scan
    ``dashboard_package.resolve_bound_slug`` answers one binding from, kept for every
    Bot of the import. A record that cannot be read, a library over the cap, or a
    scan that raises leaves an answer unproven (:meth:`refusal` gives
    ``unreadable_record``) unless the scan already read two packages bound to that
    Bot (``another_package_of_this_bot``). It is read again after each package this
    import publishes (:func:`_publish_bound`), so what another writer created meanwhile
    is seen.
    """

    def __init__(self, mc: Path) -> None:
        self._mc = mc
        self._bound: dict[str, list[str]] | None = None
        self._incomplete = False
        self._listed = 0
        #: A line for each package that should have left again and did not
        #: (:func:`_publish_bound`); the caller lists them under the Bot.
        self.stays: list[str] = []

    def _load(self) -> dict[str, list[str]]:
        if self._bound is not None:
            return self._bound
        from kiro_crew.artifact_store import dashboard_package

        bound: dict[str, list[str]] = {}
        try:
            scan = dashboard_package.scan_bound_dashboards(_artifact_store(self._mc))
            bound, self._incomplete = scan.bound, not scan.complete
            self._listed = scan.listed
        except Exception:  # noqa: BLE001 - unproven: nothing is published next to it
            logger.warning("import: the bound dashboards could not be listed", exc_info=True)
            self._incomplete = True
        self._bound = bound
        return bound

    def refusal(self, package: str, slug: str) -> str:
        """Why *package* must not be published for *slug*: another artifact is bound to it.

        ``""`` when no dashboard artifact here is bound to ``crewmate:<slug>`` (or the
        one bound is *package* itself); ``another_package_of_this_bot`` when another
        one is, or more than one is (each is bound to this same Bot: the index is keyed
        by its binding); ``unreadable_record`` when the scan could not prove either, or
        when a new record would pass the ``MAX_BINDING_SCAN`` records it opens, past
        which no binding resolves. Publishing, or serving a page from *package*, would
        leave two packages bound to one Bot, and the dashboard would answer neither.
        """
        from kiro_crew.artifact_store import dashboard_package

        found = self._load().get(f"crewmate:{slug}", [])
        if len(found) > 1:
            return _OWN_OTHER
        if self._incomplete:
            return "unreadable_record"
        if found == [package]:
            return ""
        if found:
            return _OWN_OTHER
        full = self._listed >= dashboard_package.MAX_BINDING_SCAN
        return "unreadable_record" if full else ""

    def forget(self) -> None:
        """Drop what was read, so the next question reads the store again."""
        self._bound, self._incomplete = None, False

    def live_binding(self, package: str) -> str | None:
        """The binding *package*'s live version names, as the scan read it.

        ``None`` when the scan is not complete or did not read *package* bound to
        anything (it may have appeared since): the caller reads it itself.
        """
        bound = self._load()
        if self._incomplete:
            return None
        return next((target for target, found in bound.items() if package in found), None)


def _retained_pages(
    snap: Path,
    mc: Path,
    bot: ImportedBot,
    stage: Path,
    index: BoundIndex,
    pin: tuple[str, int, str],
    *,
    owned: bool,
    notices: dict[str, list[str]] | None,
) -> bool:
    """Bring back the pages of the installed record's retained versions; True when any came.

    Runs once the record is in place, and for a record that pins a package only once
    its current page is. *pin* is that record's own ``(package, version, digest)``, or
    empty for a record that runs its template. The newest retained version files are
    read once (:func:`_retained_version_docs`) for both consumers: the carried pin
    (``portability_bot_types.carried_pin``) and the rebuild
    (:func:`_rebuild_retained_pages`). A pinned record's carried package is its own. A
    template record's is published add-only first (:func:`_publish_template_package`),
    and its retained pages come only from it when that left it installed and this
    Bot's. When some retained pin could not be rebuilt the Bot gets
    :data:`OLDER_PAGES_NOTICE` in *notices*. True when a page was rebuilt or the
    template record's package was published.
    """
    retained: Retained = _retained_version_docs(bot.slug)
    published = False
    carried, current = pin[0], pin[2]
    if not carried:
        found = portability_bot_types.carried_pin(_installed_record_doc(bot.slug), retained[0])
        if found is None:
            return False
        reason, published = _publish_template_package(
            snap, mc, bot, stage, index, found, owned=owned
        )
        carried = "" if reason else found[0]
    rebuilt, missed = _rebuild_retained_pages(mc, bot, index, carried, current, retained)
    if missed and notices is not None and OLDER_PAGES_NOTICE not in notices.get(bot.name, []):
        notices.setdefault(bot.name, []).append(OLDER_PAGES_NOTICE)
    return published or rebuilt > 0


def _restore_kept_records_artifact(
    snap: Path,
    mc: Path,
    bot: ImportedBot,
    stage: Path,
    index: BoundIndex,
    notices: dict[str, list[str]] | None = None,
    page_scripts: dict[str, int] | None = None,
) -> PartOutcome:
    """This Bot's dashboard record is kept; bring back the artifact it pins if absent.

    The pin is the DESTINATION record's. When ``artifacts/<P>/`` is here but the
    page snapshot it pins is missing, the page is rebuilt from that artifact only when
    it is this Bot's and its pinned page passes the gate (:func:`_owned_package`) and
    no other package here is bound to the Bot (:meth:`BoundIndex.refusal`, the check
    the publish path makes). When ``artifacts/<P>/`` is missing and the archive carries
    ``bot-artifacts/<P>/`` with the pinned version, it is published only when the
    archive does not bind it to another binding (:func:`_staged_held`) and that same
    check passes: the carried package is staged, gated by :func:`_check_staged_artifact`
    against that pin, and published add-only; the page snapshot is then written from
    the checked bytes. An ``artifacts/<P>/`` that appears before the publish is judged
    as one already here. A page or package brought back is ``restored``. One that could
    not be brought back for any reason (a refusal, a gate, a failed write, a page
    write failing after its package was published) leaves the part not whole:
    ``page_not_rebuilt`` with that reason. ``kept`` with no reason only when there was
    nothing to bring back: the page is in place, or the package is missing and the
    archive holds nothing to restore it from. A kept record that cannot be read (one
    nested past the decoder's limit included), or reads in the error state, stays as
    it is and the part is ``not_restored`` / ``unreadable_record``.

    Once the current page is in place, the retained versions' pages are brought back
    too (:func:`_retained_pages`); a kept record that runs its template gets its
    carried package published add-only. A ``kept`` row becomes ``restored`` when either
    brought something back. A retained page that could not be is only the
    ``older_pages_not_restored`` notice.

    A current page that the package the archive carried put in force (none was in force
    before it) has its refresh scripts counted into *page_scripts*
    (:func:`_note_page_scripts`); a page that was in force already, a page rebuilt from
    an ``artifacts/<P>/`` already here, and a retained version's page, are not.
    """
    from kiro_crew.artifacts import slug_is_well_formed
    from kiro_crew.dashboard_templates import instance

    kept = PartOutcome(bot.name, "dashboard", "kept")
    # A kept record that cannot be read (or reads as an error) is left as it is, add-only,
    # but the dashboard does not open, so the part is not whole.
    unreadable = PartOutcome(bot.name, "dashboard", "not_restored", "unreadable_record")
    try:
        record = instance.read(bot.slug)
    except (OSError, ValueError, RecursionError, instance.InstanceError):
        return unreadable
    if record.state == instance.STATE_ERROR:
        return unreadable
    package, version, digest = record.package_slug, record.package_version, record.package_digest
    if not package:
        came_back = _retained_pages(
            snap, mc, bot, stage, index, ("", 0, ""), owned=True, notices=notices
        )
        return PartOutcome(bot.name, "dashboard", "restored") if came_back else kept
    if not digest or not slug_is_well_formed(package):
        return kept
    pin = (package, version, digest)
    found = _kept_pinned_record(snap, mc, bot, stage, index, pin, page_scripts)
    page_in_place = found.status == "restored" or (
        found.status == "kept" and not _page_missing(bot.slug, digest)
    )
    if page_in_place and _retained_pages(
        snap, mc, bot, stage, index, pin, owned=True, notices=notices
    ):
        return PartOutcome(bot.name, "dashboard", "restored")
    return found


def _kept_pinned_record(
    snap: Path,
    mc: Path,
    bot: ImportedBot,
    stage: Path,
    index: BoundIndex,
    pin: tuple[str, int, str],
    page_scripts: dict[str, int] | None = None,
) -> PartOutcome:
    """The kept record pinning *pin*: bring back its package, or its page, when missing.

    The page is counted into *page_scripts* (:func:`_note_page_scripts`) only when the
    package the archive carried put it in force: no page was in force before that
    package was published, and one is after.
    """
    package, version, digest = pin
    kept = PartOutcome(bot.name, "dashboard", "kept")

    def outcome(reason: str) -> PartOutcome:
        if reason:
            return PartOutcome(bot.name, "dashboard", "page_not_rebuilt", reason)
        return PartOutcome(bot.name, "dashboard", "restored")

    def from_here() -> PartOutcome:
        if not _page_missing(bot.slug, digest):
            return kept
        here = _judge_here(mc, bot, (package, version, digest), index, owned=True)
        return outcome(here.refusal or here.page or _write_page(bot.slug, here.here))

    if os.path.lexists(mc / "artifacts" / package):
        return from_here()
    if not _archive_carries(snap, package, version):
        return kept
    # Asked before the package is published: a page in force already is not this step's.
    was_in_force = _scripts_in_force(bot.slug) is not None
    art_dir = stage / "artifacts" / package
    try:
        _stage_artifact(snap, stage, package)
    except _FAILURES:
        logger.warning("import: %r's dashboard artifact was not staged", bot.slug, exc_info=True)
        return outcome("write_failed")
    reason = _staged_held(art_dir, bot.slug) or index.refusal(package, bot.slug)
    content = ""
    if not reason:
        reason, content = _check_staged_artifact(art_dir, package, bot.slug, version, digest)
    if not reason:
        reason = _publish_bound(stage, mc, package, bot.slug, index)
        if reason == "exists":
            # An artifacts/<P> appeared since there was none: judged as one here.
            return from_here()
    reason = reason or _write_page(bot.slug, content)
    if not was_in_force:
        # No page was in force before. One that is now came with the archive's package.
        _note_page_scripts(bot, page_scripts)
    return outcome(reason)


class _Staged:
    """What :func:`_stage_dashboard` decided for one record and the package it pins.

    ``refusal``: why the record is not installed (``""``: it is). ``pin``: the
    record's ``(package, version, digest)``. ``checked``: the gated page of a staged
    package to publish, ``""`` when there is none. ``here``: the checked page of this
    Bot's own ``artifacts/<P>`` already here. ``page``: why the record's page cannot be
    rebuilt although the record installs (``""``: it can, from ``checked`` or ``here``).
    """

    def __init__(
        self,
        refusal: str = "",
        pin: tuple[str, int, str] = ("", 0, ""),
        checked: str = "",
        page: str = "",
        here: str = "",
    ) -> None:
        self.refusal, self.pin, self.checked, self.page = refusal, pin, checked, page
        self.here = here


def _judge_here(
    mc: Path, bot: ImportedBot, pin: tuple[str, int, str], index: BoundIndex, *, owned: bool
) -> _Staged:
    """The decision for a record whose pinned ``artifacts/<P>`` is already here.

    Only this Bot's own package (:func:`_owned_package`) lets the record install; one
    that is no bound dashboard is ``artifact_rejected``, one whose record cannot be read
    is ``unreadable_record``, and any other package an unowned slug pins is
    ``held_by_other_bot``. Its page is rebuilt from it only when
    it passes the gate and no other package here is bound to the Bot
    (:meth:`BoundIndex.refusal`); otherwise that is the page's reason.
    """
    package, version, digest = pin
    here = _owned_package(mc, package, bot.slug, version, digest, index)
    if here.owner or not owned:
        return _Staged(here.owner or _HELD, pin)
    page = here.page or index.refusal(package, bot.slug)
    return _Staged(pin=pin, page=page, here="" if page else here.content)


def _newest_versions(keys: Sequence[tuple[str, ...]]) -> set[tuple[str, ...]]:
    """The ``versions/<n>.json`` keys a record stages: the newest ``MAX_RETAINED_VERSIONS``.

    Chosen by NAME (``portability_bot_types.version_file_number``), in
    ``instance._prune_versions``'s order (by ``(n, name)``), the set
    the source keeps after every commit and the set the export read its carried pin
    from, before any file is parsed. An older file of a hand-built archive is not
    installed, so no version a rollback could reach is left unjudged and unnamed.
    """
    from kiro_crew.dashboard_templates import instance

    found = sorted(
        (n, key)
        for key in keys
        if key[0] == "versions" and (n := version_file_number(key[1])) is not None
    )
    return {key for _n, key in found[-instance.MAX_RETAINED_VERSIONS :]}


def _drop_unparsed_version(staged: Path) -> None:
    """Remove a staged version file that is not a JSON object within ``MAX_RECORD_BYTES``.

    A rollback to it would raise rather than serve a page, and the page prune of every
    later apply would stall on it, so it is not installed (and never named).
    """
    try:
        doc = json.loads(_read_staged(staged, MAX_RECORD_BYTES).decode("utf-8"))
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict):
        logger.warning("import: a dashboard version file %r does not parse", staged.name)
        _unlink_by_name(staged)


def _stage_dashboard(
    snap: Path, mc: Path, bot: ImportedBot, stage: Path, index: BoundIndex, *, owned: bool
) -> _Staged:
    """Stage the record and the package it pins, and decide what each may do.

    The record installs unless it cannot be read, pins no well-formed package slug, or
    pins an ``artifacts/<P>`` here that is not this Bot's own (:func:`_judge_here`).
    When no ``artifacts/<P>`` is here, the archive must carry ``bot-artifacts/<P>/``
    with the pinned version (``artifact_missing`` otherwise, before the bound
    dashboards here are listed). A carried package whose live page the archive binds to
    another binding keeps the record out (``held_by_other_bot``, :func:`_staged_held`),
    so two archive Bots pinning one package end the same in either order. Otherwise
    :meth:`BoundIndex.refusal` must prove no other package is bound to the Bot, and the
    staged package must pass the gate; whatever keeps it from being published is the
    page's reason, not the record's. Of the record's version files only the newest
    names are staged (:func:`_newest_versions`), and of those only the ones that parse
    (:func:`_drop_unparsed_version`). Raises one of :data:`_FAILURES` when staging fails.
    """
    from kiro_crew.artifacts import slug_is_well_formed

    src_dash = PurePath(snap.name, BOT_MEMBERS_DIR, bot.slug, "dashboard")
    admitted = [
        key
        for key in _list_files(snap.parent, src_dash)
        if carried_member_file(("dashboard",) + key)
    ]
    if ("instance.json",) not in admitted:
        return _Staged("unreadable_record")
    newest = _newest_versions(admitted)
    for key in admitted:
        if key[0] == "versions" and key not in newest:
            continue
        _copy_file(snap.parent, src_dash.joinpath(*key), stage, PurePath("dashboard", *key))
        if key in newest:
            _drop_unparsed_version(stage.joinpath("dashboard", *key))
    pin = package, version, digest = _staged_pin(stage / "dashboard" / "instance.json")
    if not package:
        return _Staged(pin=pin)
    # The archive names P; the store's own validator decides it is a slug before any
    # ``artifacts/<P>`` path is built from it.
    if not slug_is_well_formed(package):
        return _Staged("artifact_rejected", pin)
    if os.path.lexists(mc / "artifacts" / package):
        return _judge_here(mc, bot, pin, index, owned=owned)
    if not _archive_carries(snap, package, version):
        return _Staged(pin=pin, page="artifact_missing")
    art_dir = stage / "artifacts" / package
    _stage_artifact(snap, stage, package)
    held = _staged_held(art_dir, bot.slug)
    if held:
        return _Staged(held, pin)
    reason = index.refusal(package, bot.slug)
    if reason:
        return _Staged(pin=pin, page=reason)
    reason, checked = _check_staged_artifact(art_dir, package, bot.slug, version, digest)
    return _Staged(pin=pin, checked=checked, page=reason)


def _install_dashboard(
    snap: Path,
    mc: Path,
    bot: ImportedBot,
    stage: Path,
    index: BoundIndex,
    *,
    owned: bool,
    notices: dict[str, list[str]] | None = None,
    page_scripts: dict[str, int] | None = None,
    notes: dict[str, list[str]] | None = None,
) -> PartOutcome:
    """Install the record, and the package it pins when that one may be published.

    Order: the record and its package are staged and the package gated
    (:func:`_stage_dashboard`); the package is published when it passed; then the
    record; then the page is written. A record pinning an ``artifacts/<P>`` here that is
    not this Bot's is ``not_restored`` (its reason). A package that cannot be published
    (missing from the archive, refused by the gate, its binding's uniqueness unproven)
    never is, but the record still installs and the part is ``page_not_rebuilt`` with
    that reason; so is a record whose page cannot be rebuilt from this Bot's own
    ``artifacts/<P>`` here (``artifact_missing`` when it lacks the pinned version).
    A package published here is taken back only at once and only as it was published,
    when the second read of the library refuses it (:func:`_publish_bound`); after that
    it stays, because a record saved meanwhile may pin it. The record goes into the
    dashboard folder, new or here already, under the instance's lock
    (:func:`_add_record`). One that fails to install or does not read back is not left
    there: the part is ``not_restored`` with that reason, and
    ``page_not_rebuilt`` / ``unreadable_record`` only when the record cannot be moved
    out again. A dashboard found at the name, a record that appeared meanwhile
    included, is reported as a store already here (:func:`_present`). *notes*, when
    given, gets the Bot's lines for what was set aside or left in place.

    Once the record is in place (and, for a record that pins a package, its page),
    the retained versions' pages are brought back from the carried package
    (:func:`_retained_pages`); for a record that runs its template that package is
    published add-only first. Neither changes the row; a page that could not be
    brought back is the Bot's ``older_pages_not_restored`` notice.

    A page that the installed record puts in force has its refresh scripts counted into
    *page_scripts* (:func:`_note_page_scripts`): the record came from the archive and
    none was here before it, whichever package the page was written from, and also when
    the page was not rebuilt and a snapshot still here serves it. A kept record is
    counted as :func:`_restore_kept_records_artifact` says.
    """
    slug = bot.slug
    dest_member = (MEMBERS_DIR_NAME, slug)
    dest_dash = (*dest_member, "dashboard")

    def row(status: str, reason: str = "") -> PartOutcome:
        return PartOutcome(bot.name, "dashboard", status, reason)

    # A save leaves the folder and its lock file before any record, so the folder
    # alone is no dashboard.
    if _holds_a_dashboard(mc.joinpath(*dest_dash), owned=owned):
        if not owned:
            return _present(bot, "dashboard", owned)
        return _restore_kept_records_artifact(snap, mc, bot, stage, index, notices, page_scripts)
    try:
        staged = _stage_dashboard(snap, mc, bot, stage, index, owned=owned)
    except _FAILURES:
        logger.warning("import: %r's dashboard was not staged", slug, exc_info=True)
        return row("not_restored", "write_failed")
    if staged.refusal:
        return row("not_restored", staged.refusal)
    package = staged.pin[0]
    # A package published here stays, whatever the record does: by then a record
    # another writer saves may pin it.
    if staged.checked:
        result = _publish_bound(stage, mc, package, slug, index)
        if result == "exists":
            # An artifacts/<P> appeared since the stage judged there was none.
            staged = _judge_here(mc, bot, staged.pin, index, owned=owned)
            if staged.refusal:
                return row("not_restored", staged.refusal)
        elif result:
            staged.checked, staged.page = "", result
    try:
        _ensure_real_dir(mc, dest_member)
    except _FAILURES:
        # A FileExistsError here is a non-directory at ``members/<slug>``, not a record.
        logger.warning("import: no member directory for %r", slug, exc_info=True)
        return row("not_restored", "write_failed")
    lines: list[str] = []
    result = _add_record(mc, slug, stage, owned=owned, notes=lines)
    if lines and notes is not None:
        notes.setdefault(bot.name, []).extend(lines)
    if result == "here":
        return _present(bot, "dashboard", owned)
    if result == "stuck":
        return row("page_not_rebuilt", "unreadable_record")
    if result:
        return row("not_restored", result)
    if not package:
        # An unpinned record runs a catalog template: the archive never carries one, so
        # it is whole only when this install serves that template.
        served = _template_served(slug)
        _retained_pages(snap, mc, bot, stage, index, staged.pin, owned=owned, notices=notices)
        return row("restored") if served else row("page_not_rebuilt", "artifact_missing")
    content = staged.checked or staged.here
    page = staged.page or _write_page(slug, content)
    # No record was here before this one, so no page was in force. One that is now came
    # with the record, also when this step could not rebuild the page: a snapshot of it
    # that was still here serves it.
    _note_page_scripts(bot, page_scripts)
    if page:
        return row("page_not_rebuilt", page)
    _retained_pages(snap, mc, bot, stage, index, staged.pin, owned=owned, notices=notices)
    return row("restored")


def _install_briefing(
    snap: Path, mc: Path, bot: ImportedBot, stage: Path, names: Sequence[str], *, owned: bool
) -> PartOutcome:
    """Install the carried single files all or nothing; any failure fails the part.

    Every file the destination lacks is staged first, and none is published unless
    all of them staged. When a publish then fails, each file this import already
    published for the part is removed again. A file the destination has is kept when
    the entry is this Bot's own. When it is not, nothing of the part is written next
    to it: the part is ``held_by_other_bot``.
    """
    slug = bot.slug
    if not owned and any(os.path.lexists(mc / MEMBERS_DIR_NAME / slug / n) for n in names):
        return _present(bot, "briefing", owned)
    pending: list[tuple[tuple[str, ...], bytes]] = []
    for name in names:
        dest = (MEMBERS_DIR_NAME, slug, name)
        if os.path.lexists(mc.joinpath(*dest)):
            continue
        try:
            staged = PurePath("briefing", name)
            _copy_file(snap.parent, PurePath(snap.name, BOT_MEMBERS_DIR, slug, name), stage, staged)
            pending.append((dest, _read_staged(stage / staged, MAX_FILE_BYTES)))
            _ensure_real_dir(mc, dest[:-1])
        except _FAILURES:
            # A FileExistsError here is a leftover stage entry, not a live file.
            logger.warning("import: %r's %s was not staged", slug, name, exc_info=True)
            return PartOutcome(bot.name, "briefing", "not_restored", "write_failed")
    created: list[tuple[Sequence[str], tuple[int, int]]] = []
    for target, data in pending:
        try:
            created.append((target, _publish_file(data, mc, target)))
        except FileExistsError:
            if owned:
                continue
            _remove_created(mc, created)
            return _present(bot, "briefing", owned)
        except _FAILURES:
            logger.warning("import: %r's %s was not installed", slug, target[-1], exc_info=True)
            _remove_created(mc, created)
            return PartOutcome(bot.name, "briefing", "not_restored", "write_failed")
    return PartOutcome(bot.name, "briefing", "restored" if created else "kept")


def _carried(snap: Path, slug: str) -> tuple[bool, list[str]]:
    """Whether the archive carries *slug*'s dashboard, and which briefing files."""
    if not safe_path_component(slug) or _entry_kind(snap / BOT_MEMBERS_DIR, slug) != "dir":
        return False, []
    src_member = snap / BOT_MEMBERS_DIR / slug
    has_dash = _entry_kind(src_member, "dashboard") == "dir"
    return has_dash, [n for n in BRIEFING_FILES if _entry_kind(src_member, n) == "file"]


def _absent(
    mc: Path, bot: ImportedBot, part: str, *, owned: bool, not_carried: bool
) -> PartOutcome:
    """The row of a store the archive does not hold for *bot*.

    ``none``: the Bot had no such store to carry. Unless the archive says its export
    carried no Bot's member stores (*not_carried*, the manifest's
    ``portability_bot_types.MEMBER_STORES_NOT_CARRIED``): what the Bot had is then not
    known, so the store is whole only when this install has it
    (:func:`_here_or`, ``not_restored`` / ``not_carried`` otherwise).
    """
    if not not_carried:
        return PartOutcome(bot.name, part, "none")
    return _here_or(mc, bot, part, "not_carried", owned=owned)


def _here_or(mc: Path, bot: ImportedBot, part: str, reason: str, *, owned: bool) -> PartOutcome:
    """The row of a store the import brings nothing for: whole only when it is here.

    A store this install has is reported as any store already here (:func:`_present`:
    ``kept`` when it is this Bot's own); one it lacks is ``not_restored`` / *reason*.
    What makes a dashboard here is :func:`_holds_a_dashboard`'s rule.
    """
    member = mc / MEMBERS_DIR_NAME / bot.slug
    if safe_path_component(bot.slug):
        if part == "dashboard":
            here = _holds_a_dashboard(member / "dashboard", owned=owned)
        else:
            here = any(os.path.lexists(member / n) for n in BRIEFING_FILES)
        if here:
            return _present(bot, part, owned)
    return PartOutcome(bot.name, part, "not_restored", reason)


def _failed_rows(
    bot: ImportedBot,
    has_dash: bool,
    briefs: Sequence[str],
    absent: Callable[[str], PartOutcome],
) -> list[PartOutcome]:
    return [
        PartOutcome(bot.name, part, "not_restored", "write_failed") if carried else absent(part)
        for part, carried in (("dashboard", has_dash), ("briefing", bool(briefs)))
    ]


def _install_one(
    snap: Path,
    mc: Path,
    bot: ImportedBot,
    index: BoundIndex,
    *,
    refused: bool,
    owned: bool,
    for_this_bot: bool = True,
    not_carried: bool = False,
    notices: dict[str, list[str]] | None = None,
    page_scripts: dict[str, int] | None = None,
    notes: dict[str, list[str]] | None = None,
) -> list[PartOutcome]:
    def absent(part: str) -> PartOutcome:
        return _absent(mc, bot, part, owned=owned, not_carried=not_carried)

    has_dash, briefs = _carried(snap, bot.slug)
    if not for_this_bot:
        # The archive's folder at this slug was carried for another Bot: it is listed
        # to say so, and none of its files is opened or installed.
        return [
            _here_or(mc, bot, part, _FOR_OTHER, owned=owned) if held else absent(part)
            for part, held in (("dashboard", has_dash), ("briefing", bool(briefs)))
        ]
    if refused or not (has_dash or briefs):
        return _failed_rows(bot, has_dash, briefs, absent)
    try:
        stage = _new_stage(snap.parent)
    except _FAILURES:
        logger.warning("import: no stage for %r's stores", bot.slug, exc_info=True)
        return _failed_rows(bot, has_dash, briefs, absent)
    _remove_leftovers(mc, bot.slug)
    dashboard = (
        _install_dashboard(
            snap,
            mc,
            bot,
            stage,
            index,
            owned=owned,
            notices=notices,
            page_scripts=page_scripts,
            notes=notes,
        )
        if has_dash
        else absent("dashboard")
    )
    briefing = (
        _install_briefing(snap, mc, bot, stage, briefs, owned=owned)
        if briefs
        else absent("briefing")
    )
    return [dashboard, briefing]


def install_bot_stores(
    snap: Path,
    mc: Path,
    bots: Sequence[ImportedBot],
    *,
    allow_unpinned: bool,
    owned_slugs: frozenset[str] | None = None,
    notices: dict[str, list[str]] | None = None,
    page_scripts: dict[str, int] | None = None,
    not_carried: bool = False,
    carried_slugs: frozenset[str] | None = None,
    withheld_for: Collection[str] = (),
    not_carried_for: Collection[str] = (),
    notes: dict[str, list[str]] | None = None,
) -> list[PartOutcome]:
    """Install every imported Bot's dashboard and briefing stores; one row per part.

    Add-only in both import modes: a store the destination has is never written
    over. When the entry is this Bot's own -- *owned_slugs* is ``None`` or holds the
    Bot's slug -- a dashboard store is reported as its
    record decides (:func:`_restore_kept_records_artifact`): ``kept``, ``restored``,
    ``page_not_rebuilt`` with a reason, or ``not_restored`` / ``unreadable_record``.
    Otherwise either is ``not_restored`` / ``held_by_other_bot``. The same rule
    decides whether the page is rebuilt from an
    ``artifacts/<P>`` the destination already has. Each store is all or nothing.
    Never raises for one Bot: a failure is that Bot's row.

    The archive names a Bot's stores by slug alone (``bot-members/<slug>/``), so what it
    holds at a slug is installed only for the Bot it was carried for: *carried_slugs*
    is ``None`` (the caller vouches for every Bot) or holds the Bot's slug
    (``portability_bots.PreparedBots.carried_slugs``: the archive's own config names
    this same Bot). For any other Bot no file of that folder is opened, and each store
    it holds is ``not_restored`` / ``carried_for_other_bot`` unless this install
    already has that store, which is then reported as one already here
    (:func:`_here_or`).

    *withheld_for* names Bots that are given nothing of the archive's folder at their
    slug, as a Bot whose slug is not carried (``portability_bots`` passes the names
    the archive lists in ``bot_declarations_not_carried``: that folder was carried
    for the Bot the source ran, and the archive's settings declare another).
    *not_carried_for* names Bots for which a store the archive does not hold is
    judged as under *not_carried*.

    A store the archive does not hold for a Bot is ``none``: the Bot had none. With
    *not_carried* (the archive's manifest says its export carried no Bot's member
    stores, ``portability_bot_types.MEMBER_STORES_NOT_CARRIED``) that is not known, so
    such a store is reported as one already here when this install has it and
    ``not_restored`` / ``not_carried`` when it does not (:func:`_absent`).

    *notices*, when given, is filled by Bot name with the notices this step raises
    (:data:`OLDER_PAGES_NOTICE` when a retained dashboard version's page could not be
    brought back); the caller merges them into each row.

    *page_scripts*, when given, is filled by Bot name with the number of refresh
    scripts the dashboard page this step put in force declares, for a page whose
    record or package came from the archive (:func:`_note_page_scripts`); a Bot whose
    page declares none has no entry. The caller reports it as the ``page_scripts_off``
    notice.

    *notes*, when given, is filled by Bot name with lines naming what a dashboard step
    set aside or had to leave in place (:func:`_add_record`, :func:`_publish_bound`);
    the caller lists them.
    """
    from kiro_crew.snapshot import _staging_is_pinned

    try:
        _staging_is_pinned(allow_unpinned=allow_unpinned, what="Bot store import")
        refused = False
    except pinned_fs.PinnedPathRefusal:
        refused = True
    out: list[PartOutcome] = []
    # Which dashboard artifacts here are bound to which Bot, listed once for all Bots.
    index = BoundIndex(mc)
    for bot in bots:
        try:
            owned = owned_slugs is None or bot.slug in owned_slugs
            carried = carried_slugs is None or bot.slug in carried_slugs
            out.extend(
                _install_one(
                    snap,
                    mc,
                    bot,
                    index,
                    refused=refused,
                    owned=owned,
                    for_this_bot=carried and bot.name not in withheld_for,
                    not_carried=not_carried or bot.name in not_carried_for,
                    notices=notices,
                    page_scripts=page_scripts,
                    notes=notes,
                )
            )
        except Exception:
            logger.warning("import: %r's stores were not installed", bot.slug, exc_info=True)
            out.extend(
                PartOutcome(bot.name, part, "not_restored", "write_failed")
                for part in ("dashboard", "briefing")
            )
        if index.stays and notes is not None:
            notes.setdefault(bot.name, []).extend(index.stays)
        index.stays = []
    return out
