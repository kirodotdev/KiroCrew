"""Which project ``.codex/config.toml`` layers codex loads for a session folder.

Pure path logic, no parsing: the folders codex walks (cwd up to the nearest
``.git``), and which of them its project trust lets load; per folder, the names of
the Crew servers a held layer kept out of the last session start; and the refusal of
a start whose held layer carries more than MCP servers.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

__all__ = [
    "_codex_loaded_project_layers",
    "_held_left_out_names",
    "_record_held_left_out",
    "_codex_main_checkout",
    "_codex_project_config_files",
    "_codex_trust_key",
    "_linked_main_checkout",
    "refuse_unconsented_folder",
]


def _codex_project_config_files(work_dir: str | Path | None) -> list[Path]:
    """The project ``.codex/config.toml`` files codex layers for *work_dir*, root first.

    codex walks up from the session's cwd to the nearest directory holding
    ``.git`` (its default ``project_root_markers``) and reads
    ``.codex/config.toml`` in every directory from there down to the cwd; with no
    marker it reads the cwd's alone. Blocking: call it through ``asyncio.to_thread``.

    shortcut: reads the spawn's *work_dir* only, so a session started in another
    cwd on the same process keeps that folder's project servers; walk each
    session's cwd if a helper ever runs outside its spawn folder.
    """
    if work_dir is None:
        return []
    try:
        cwd = Path(work_dir).resolve()
    except OSError:
        return []
    chain = [cwd, *cwd.parents]
    for depth, folder in enumerate(chain):
        with contextlib.suppress(OSError):
            if (folder / ".git").exists():
                chain = chain[: depth + 1]
                break
    else:
        chain = [cwd]
    return [folder / ".codex" / "config.toml" for folder in reversed(chain)]


def _codex_trust_key(path: Path) -> str:
    """*path* spelled as a trust key is compared: resolved, case-folded where the OS is."""
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        path = path.resolve()
    return os.path.normcase(str(path))


def _codex_main_checkout(project_root: Path) -> Path | None:
    """The repository root codex checks trust against for *project_root*, or ``None``.

    *project_root* itself when its ``.git`` is a directory; for a linked worktree
    (a ``.git`` file whose ``gitdir:`` names ``<common>/worktrees/<name>``) the
    main checkout, the parent of the ``commondir`` that admin folder names. codex
    reads these files without running git, and so does this. Blocking.
    """
    dot_git = project_root / ".git"
    try:
        if dot_git.is_dir():
            return project_root
        line = dot_git.read_text(encoding="utf-8").strip()
        if not line.startswith("gitdir:"):
            return None
        admin = (project_root / line[len("gitdir:") :].strip()).resolve()
        if admin.parent.name != "worktrees":
            return None
        common = (admin / (admin / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    return common.parent


def _linked_main_checkout(project_root: Path) -> Path | None:
    """The git common dir of the repository *project_root* is a checkout of, or ``None``.

    The common dir itself, not its parent as :func:`_codex_main_checkout` answers: bare
    repositories side by side and ``--separate-git-dir`` stores share a parent folder,
    never a common dir. A ``.git`` directory answers ``project_root / ".git"``
    (*project_root* when ``.git`` is a symlink, so it borrows nothing from where it
    points). A ``.git`` file counts only when git's back-link holds: a linked worktree's
    ``.git`` file names ``<common>/worktrees/<name>``, and git writes that admin folder's
    ``gitdir`` file back at the worktree's ``.git``. A folder that only carries a ``.git``
    file and ``commondir`` of its own (an unpacked archive) cannot write inside another
    repository's ``.git``, so it is its own repository here, never the one it names.
    ``None`` when the ``.git`` file or admin folder cannot be read. Blocking.
    """
    dot_git = project_root / ".git"
    try:
        if dot_git.is_dir():
            root = project_root.resolve()
            return root if dot_git.is_symlink() else root / ".git"
        line = dot_git.read_text(encoding="utf-8").strip()
        if not line.startswith("gitdir:"):
            return None
        admin = (project_root / line[len("gitdir:") :].strip()).resolve()
        common = (admin / (admin / "commondir").read_text(encoding="utf-8").strip()).resolve()
        if admin.parent != common / "worktrees" or not common.is_dir():
            return None
        # Absolute by default; relative to the admin folder with worktree.useRelativePaths.
        back = (admin / (admin / "gitdir").read_text(encoding="utf-8").strip()).resolve()
        # Compare with this folder's own ``.git`` path, not where it resolves to: a
        # ``.git`` symlink to a real worktree's ``.git`` file must not pass.
        if back != project_root.resolve() / ".git":
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return common


def _codex_loaded_project_layers(
    user_config: Mapping[str, Any] | None, project_files: list[Path]
) -> list[Path]:
    """The project layers among *project_files* (root first) that codex loads.

    codex loads a project ``.codex/`` layer only for a trusted project: one whose
    own folder, project root or repository root (:func:`_codex_main_checkout`) has
    ``trust_level = "trusted"`` under the user config's ``[projects]``. codex-acp
    marks each session's own folder trusted, so the cwd's layer always loads.
    *user_config* ``None`` (a user file stdlib TOML cannot parse) counts every layer
    as loaded.
    """
    if not project_files:
        return []
    if user_config is None:
        return list(project_files)
    projects = user_config.get("projects")
    trusted = {
        _codex_trust_key(Path(key))
        for key, entry in (projects.items() if isinstance(projects, dict) else ())
        if isinstance(entry, dict) and entry.get("trust_level") == "trusted"
    }
    root = project_files[0].parent.parent
    trusted.add(_codex_trust_key(project_files[-1].parent.parent))
    shared = [root, _codex_main_checkout(root)]
    return [
        config_file
        for config_file in project_files
        if any(
            folder is not None and _codex_trust_key(folder) in trusted
            for folder in (config_file.parent.parent, *shared)
        )
    ]


#: ``{folder trust key: names}`` of the Crew session servers the last session start in
#: that folder left out because a held project layer defines them
#: (``codex.drop_config_transport_clashes``), for the held-folder card to name. Names
#: only; bounded to :data:`_HELD_LEFT_OUT_MAX` folders, oldest dropped first.
_HELD_LEFT_OUT: dict[str, tuple[str, ...]] = {}
_HELD_LEFT_OUT_MAX = 64


async def refuse_unconsented_folder(
    work_dir: str | Path | None, user_home: Path | None = None
) -> None:
    """Refuse a Codex start in a held folder whose layer carries more than MCP servers.

    ``project_config_gate.refuse_unless_consented`` decides. Raised as the same
    non-retryable, user-worded error ``AcpClient`` raises for a refused opencode start,
    with the gate's refusal as its cause, so the chat shows the project-config card.
    *user_home* is the session's ``CODEX_HOME``: its files are the user's, not the folder's.
    """
    from kiro_crew.acp.transport_errors import AcpHeldProjectConfig
    from kiro_crew.acp.types import ACP_BACKEND_CODEX
    from kiro_crew.agent_sdk import project_config_gate as gate

    try:
        await asyncio.to_thread(
            gate.refuse_unless_consented, work_dir, ACP_BACKEND_CODEX, user_home
        )
    except gate.ProjectConfigConsentRequired as exc:
        raise AcpHeldProjectConfig(str(exc), transient=False, user_worded=True) from exc


def _record_held_left_out(work_dir: str | Path, names: list[str]) -> None:
    key = _codex_trust_key(Path(work_dir))
    _HELD_LEFT_OUT.pop(key, None)
    if names:
        _HELD_LEFT_OUT[key] = tuple(names)
        while len(_HELD_LEFT_OUT) > _HELD_LEFT_OUT_MAX:
            _HELD_LEFT_OUT.pop(next(iter(_HELD_LEFT_OUT)))


def _held_left_out_names(work_dir: str | Path) -> tuple[str, ...]:
    """The names :func:`_record_held_left_out` last recorded for *work_dir*."""
    return _HELD_LEFT_OUT.get(_codex_trust_key(Path(work_dir)), ())
