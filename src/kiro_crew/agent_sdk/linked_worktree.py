"""Which repository checkout a folder is, for carrying a per-folder project-config yes.

A run worktree (subagent ``isolate: "worktree"``, task runner, crewmate, code
channel) is a new folder each time, so a yes keyed by folder could never reach it.
:func:`checkout_of` names the repository a folder is a checkout of and where in it
the folder sits, so ``project_hooks_consent`` can let the owner's yes for one
checkout cover the same bytes in another checkout of the same repository (Claude
settings and skills, opencode / MiMo Code project config).

A ``.git`` file counts only when git's own back-link holds: a folder that ships a
hand-made ``.git`` file and ``commondir`` (an unpacked archive) cannot write inside
another repository's ``.git``, so it is never that repository here. Reads files
only; no git process runs.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.bounded_read import bounded_read_regular_file

__all__ = ["checkout_of"]

#: git writes one short line to each of these files; anything longer is not git's.
_MAX_POINTER_BYTES = 4096


def _pointer_line(path: Path) -> str:
    """The first line of git pointer file *path*, read only when it is a regular file.

    A symlink or a special file is never opened, so a ``.git`` entry pointing elsewhere
    makes the gateway read nothing outside the checkout. Raises ``OSError`` otherwise.
    """
    if path.is_symlink() or not path.is_file():
        raise OSError(f"{path.name} is not a regular file")
    raw = bounded_read_regular_file(str(path), _MAX_POINTER_BYTES + 1)
    if len(raw) > _MAX_POINTER_BYTES:
        raise OSError(f"{path.name} is too long to be git's")
    return raw.decode("utf-8").strip()


def _main_checkout(root: Path) -> Path | None:
    """The git common dir of the repository whose ``.git`` entry sits in *root*, or None.

    The common dir itself, not its parent: bare repositories side by side and
    ``--separate-git-dir`` stores share a parent folder, never a common dir. A ``.git``
    directory answers ``root / ".git"`` (*root* when ``.git`` is a symlink, so it borrows
    nothing from where it points). A ``.git`` file answers ``<common>`` only when it
    names ``<common>/worktrees/<name>``, that admin folder's ``commondir`` is
    ``<common>``, and its ``gitdir`` links back to *root*'s own ``.git`` path (not where
    a ``.git`` symlink resolves to). Anything else is None. Blocking.
    """
    dot_git = root / ".git"
    try:
        if dot_git.is_dir():
            # The repository is its git dir; a .git symlink keeps the folder itself.
            return root.resolve() if dot_git.is_symlink() else root.resolve() / ".git"
        line = _pointer_line(dot_git)
        if not line.startswith("gitdir:"):
            return None
        admin = (root / line[len("gitdir:") :].strip()).resolve()
        common = (admin / _pointer_line(admin / "commondir")).resolve()
        if admin.parent != common / "worktrees" or not common.is_dir():
            return None
        # Absolute by default; relative to the admin folder with worktree.useRelativePaths.
        back = (admin / _pointer_line(admin / "gitdir")).resolve()
        if back != root.resolve() / ".git":
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return common


def checkout_of(folder: str | Path) -> tuple[str, str] | None:
    """``(repository's git common dir, folder's path inside its checkout)``, or None.

    Every linked worktree of one repository answers the same common dir, and a
    folder at the same place in each answers the same inner path. None for a folder
    that is not an existing directory, sits in no repository, whose repository root is
    the home folder (its ``~/.claude`` is the user tier), or whose ``.git`` entry or
    back-link cannot be read. Blocking.
    """
    try:
        start = Path(folder).resolve()
        if not start.is_dir():
            return None
        home = Path.home().resolve()
        for root in (start, *start.parents):
            if (root / ".git").exists() or (root / ".git").is_symlink():
                if root == home:
                    return None
                main = _main_checkout(root)
                return None if main is None else (str(main), start.relative_to(root).as_posix())
    except (OSError, ValueError, RuntimeError):
        return None
    return None
