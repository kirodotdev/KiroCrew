"""What the plugin import route and its change card both check, in one place.

:func:`contained_source` is the folder rule: a plugin folder is imported only from
inside the asking chat's folder, so an agent cannot point a card at a package outside
it. A link is followed and judged by its real target, which must be inside the folder
too; a link swapped after the preview changes the digest the press compares.
:func:`stage` converts
the package into a fresh temporary folder (:func:`kiro_crew.apps.plugin_import.
convert_plugin_package`) and digests what it wrote, so a card's preview and the
route's install compare the same app (``expected_digest``). The temporary folder is
one another process can write, so ``install_app`` digests its installed copy again
(``expected_tree``) and installs nothing when it is not the tree digested here. The
digest is of everything that decides what runs: each file's contents and run bit,
and each link. The converter writes no link, so a stage holding one is refused.

Blocking: callers run these off the event loop.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.apps.plugin_import import (
    ImportReport,
    PluginImportError,
    convert_plugin_package,
)
from kiro_crew.platform_compat import lstat_is_name_surrogate, open_file_no_reparse

#: The name of the converted app's folder inside a stage.
_STAGED_APP = "app"


def _below(path: str, root: str) -> str | None:
    """*path* relative to *root* when it is *root* or below it, else ``None``."""
    try:
        rel = os.path.relpath(path, root)
    except ValueError:  # another drive on Windows
        return None
    if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        return None
    return rel


def contained_source(source_path: str, workspace: str) -> str:
    """The real path of *source_path*, a folder inside *workspace* as spelled and as resolved.

    A relative *source_path* is read from *workspace*, and either spelling of the
    workspace (as given, or its real path) is accepted. Raises ``PluginImportError``
    with ``no_chat_folder``, ``outside_chat_folder`` or ``not_a_folder``.
    """
    if not workspace or not os.path.isabs(workspace):
        raise PluginImportError("no_chat_folder", "this chat has no folder to import from")
    base = os.path.normpath(os.path.abspath(workspace))
    base_real = os.path.realpath(base)
    lexical = os.path.normpath(
        source_path if os.path.isabs(source_path) else os.path.join(base, source_path)
    )
    real = os.path.realpath(lexical)
    lexical_rel = _below(lexical, base)
    if lexical_rel is None:
        lexical_rel = _below(lexical, base_real)
    real_rel = _below(real, base_real)
    if lexical_rel is None or real_rel is None:
        raise PluginImportError(
            "outside_chat_folder", f"{source_path} is not inside this chat's folder"
        )
    if not os.path.isdir(real):
        raise PluginImportError("not_a_folder", f"{source_path} is not a folder")
    return real


#: The kind of each row :func:`tree_digest` hashes.
_FILE, _LINK, _OTHER = "file", "link", "other"
_READ_CHUNK = 1 << 20


class TreeEntryChanged(OSError):
    """An entry changed what it is between its one look and its read; nothing is digested."""


def _tree_rows(root: Path, skip: Callable[[str], bool] | None) -> list[list[str]]:
    """One row per entry below *root* that decides what runs, sorted by path.

    A file is its relative path, its run bit and the sha256 of its contents; a link
    or junction is its path and the sha256 of where it points, and it is not
    followed; anything else (a pipe, a device) is its path alone. Directories are
    walked, and an entry whose name *skip* answers true for is left out at any depth.
    Each entry is looked at once (:func:`_row`), so the look that sorts a folder
    from a link is the one the digest records.
    """
    rows: list[list[str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        walked = []
        for name in sorted(dirnames):
            if skip is not None and skip(name):
                continue
            row = _row(root, here / name)
            if row is None:
                walked.append(name)
            else:
                rows.append(row)
        dirnames[:] = walked
        for name in filenames:
            if skip is not None and skip(name):
                continue
            row = _row(root, here / name)
            if row is None:  # listed as a file, a folder by the time it was looked at
                raise TreeEntryChanged(f"{here / name} became a folder while it was read")
            rows.append(row)
    return sorted(rows)


def _row(root: Path, path: Path) -> list[str] | None:
    """*path*'s row from ONE ``lstat``; ``None`` for a folder to walk.

    A link is read with ``readlink``, which follows nothing. A file is read only
    through a descriptor opened without following a link at its name, and only while
    that descriptor is the file the look saw. An entry that is not what the look saw
    raises :class:`TreeEntryChanged`, so a link or another file put in its place
    between the two never reaches the digest.
    """
    rel = path.relative_to(root).as_posix()
    seen = os.lstat(path)
    if stat.S_ISLNK(seen.st_mode) or lstat_is_name_surrogate(seen):
        try:
            target = os.readlink(path)
        except OSError as exc:
            raise TreeEntryChanged(f"{path} is no longer a link") from exc
        return [rel, _LINK, "", hashlib.sha256(os.fsencode(target)).hexdigest()]
    if stat.S_ISDIR(seen.st_mode):
        return None
    if not stat.S_ISREG(seen.st_mode):
        return [rel, _OTHER, "", ""]
    try:
        fd = open_file_no_reparse(path, nonblocking=True, links_only=True)
    except OSError as exc:
        raise TreeEntryChanged(f"{path} is no longer the file it was") from exc
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(seen, opened):
            raise TreeEntryChanged(f"{path} is no longer the file it was")
        digest = hashlib.sha256()
        while chunk := os.read(fd, _READ_CHUNK):
            digest.update(chunk)
    finally:
        os.close(fd)
    runs = "x" if opened.st_mode & stat.S_IXUSR else "-"
    return [rel, _FILE, runs, digest.hexdigest()]


def _rows_digest(rows: list[list[str]]) -> str:
    return hashlib.sha256(json.dumps(rows).encode("ascii")).hexdigest()


def tree_digest(root: Path, skip: Callable[[str], bool] | None = None) -> str:
    """sha256 over every entry below *root* that decides what runs (:func:`_tree_rows`).

    Also the installed skill folder's fingerprint a ``skill.install`` card's Undo and
    a ``skill.remove`` card's press are guarded by (``skill_card_readers``).
    """
    return _rows_digest(_tree_rows(root, skip))


def install_digest(root: Path) -> str:
    """:func:`tree_digest` of the app tree an install copies from or to *root*.

    It leaves out the names the install's copy leaves out, so a converted plugin's
    digest and its installed copy's agree (``install_app``'s ``expected_tree``).
    """
    # The facade, not the owner: only the manager family imports its owners.
    from kiro_crew.apps.manager import copy_skips_name

    return tree_digest(root, copy_skips_name)


def _staged_digest(app_dir: Path) -> str:
    """The install digest of a converted tree, refusing one that holds a link.

    The converter copies no link (``_copy_tree_without_links``), so a link here was
    written by another process after the conversion.
    """
    from kiro_crew.apps.manager import copy_skips_name

    rows = _tree_rows(app_dir, copy_skips_name)
    if link := next((row[0] for row in rows if row[1] == _LINK), None):
        raise PluginImportError(
            "converted_tree_has_link",
            f"{link} in the converted plugin is a link, which the conversion never writes;"
            " the temporary folder was changed after it, so nothing is imported",
        )
    return _rows_digest(rows)


@dataclass
class Stage:
    """A package converted into a temporary folder: remove it with :meth:`close`."""

    folder: Path
    app_dir: Path
    report: ImportReport
    digest: str
    manifest: dict[str, Any]

    def close(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def stage(source: str, name: str | None = None) -> Stage:
    """Convert the package at *source* into a new temporary folder. Raises ``PluginImportError``."""
    folder = Path(tempfile.mkdtemp(prefix="kirocrew-plugin-import-"))
    try:
        app_dir = folder / _STAGED_APP
        report = convert_plugin_package(Path(source), app_dir, name_override=name or None)
        manifest = json.loads((app_dir / "app.json").read_text(encoding="utf-8"))
        return Stage(folder, app_dir, report, _staged_digest(app_dir), manifest)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


__all__ = [
    "Stage",
    "TreeEntryChanged",
    "contained_source",
    "install_digest",
    "stage",
    "tree_digest",
]
