"""The permanent private parent of pending and active memory generations."""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.sandbox_plan import SandboxRequest


_PARENT = "memory-generation"


def require_generation_publication_platform() -> None:
    """Require the fixed Crew mask on this host; call before staging and activation.

    This is a check of the host as it is now, made when a load starts, and it
    writes nothing. A refusal here costs the owner nothing: nothing is staged.
    It is not repeated at a later spawn. An agent that runs without the mask
    can already read and write every file in the home, the original layout's
    memory included, so refusing its launch after a load would stop a working
    Crew and protect nothing.
    """
    from kiro_crew import sandbox
    from kiro_crew.sandbox_seals import SandboxCeilingUnsealable

    if (
        sys.platform not in {"linux", "darwin"}
        or sandbox.spawn_delegates_masking()
        or not sandbox.credential_mask_applies(sandbox.configured_sandbox_mode())
    ):
        raise SandboxCeilingUnsealable(
            "Memory generation publication requires Crew's native Linux namespace or macOS "
            "Seatbelt sandbox. A delegated or unconfined launch cannot protect its contents."
        )


def _euid() -> int:
    # getattr: os.geteuid is absent on Windows; -1 owns no file, so the check refuses there.
    return getattr(os, "geteuid", lambda: -1)()


@contextmanager
def pinned_generation_parent() -> Iterator[int]:
    """Create or open the fixed parent in the live app home, for the trusted publisher.

    Keep this pin while staging and publishing children with fd-relative operations.
    Never remove or replace the parent: running namespace masks cover its inode. This
    checks the host's sandbox as configured now, not that every running child is
    confined, and leaves no record that a later launch would be judged by.
    """
    from kiro_crew.config.paths import data_home
    from kiro_crew.platform_compat import pin_directory, pinned_dir_flags

    require_generation_publication_platform()
    home = pin_directory(data_home().resolve(strict=True))
    try:
        try:
            os.mkdir(_PARENT, 0o700, dir_fd=home)
        except FileExistsError:
            pass
        parent = os.open(_PARENT, pinned_dir_flags(), dir_fd=home)
        try:
            info = os.fstat(parent)
            if info.st_uid != _euid():
                raise PermissionError(
                    "The memory generation parent must belong to the gateway user."
                )
            if stat.S_IMODE(info.st_mode) != 0o700:
                with os.scandir(parent) as entries:
                    if next(entries, None) is not None:
                        raise PermissionError("Refusing a populated non-private generation parent.")
                # 0o700 is owner-only, the tightest mode a directory its owner lists can have.
                # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
                os.fchmod(parent, 0o700)
            # The namespace precreator may have made the parent without syncing
            # the stable home. Persist the name before a publisher relies on it.
            os.fsync(home)
            yield parent
        finally:
            os.close(parent)
    finally:
        os.close(home)


def refuse_generation_grants(request: SandboxRequest, home: str, pod_home: str | None) -> None:
    """No spawn may copy or re-open private generation data through an explicit grant.

    The normal fixed mask tables handle every spawn, even on an empty installation.
    Only trusted callers asking for an exception need this additional check. A bind
    can also expose a parent through a different spelling. Visibility lifts and
    individual file copies, in contrast, do not rebind an enclosing directory.
    """
    names = (*request.extra_visible_dirs, *request.extra_expose_files)
    binds = (
        *request.extra_private_dirs,
        *request.extra_readonly_windows,
        *request.extra_writable_dirs,
    )

    if not (names or binds):
        return

    from kiro_crew.config.paths import config_dir
    from kiro_crew.sandbox_leaves import _CREW_HOME_PREFIXES
    from kiro_crew.sandbox_seals import SandboxCeilingUnsealable

    def spellings(path: Path) -> set[Path]:
        paths = {Path(os.path.abspath(path)), path.resolve()}
        if sys.platform == "darwin":
            paths = {Path(str(p).casefold()) for p in paths}
        return paths

    try:
        homes = (
            config_dir(),
            *(
                Path(base) / prefix
                for base in (home, pod_home)
                if base
                for prefix in _CREW_HOME_PREFIXES
            ),
        )
        # Resolve home aliases, never follow the protected entry itself.
        roots = {spelling / _PARENT for base in homes for spelling in spellings(base)}
        for name in (*names, *binds):
            for grant in spellings(Path(name)):
                if any(
                    grant.is_relative_to(root) or (name in binds and root.is_relative_to(grant))
                    for root in roots
                ):
                    raise SandboxCeilingUnsealable(
                        "cannot open a sandbox window onto the memory generation"
                    )
    except SandboxCeilingUnsealable:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise SandboxCeilingUnsealable("could not verify the memory generation window") from exc
