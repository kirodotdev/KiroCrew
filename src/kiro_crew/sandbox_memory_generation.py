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

    The publisher must also exclude in-flight launches and children predating
    this mask. A host capability check cannot retroactively confine a child.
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


def _admit(parent: int, policy: bytes) -> None:
    """Choose native publication OR unmasked execution, once for this home.

    A check for an empty parent alone races a launch already on its way to
    exec. The exclusive create decides which caller won even across restart.
    A torn marker is a refusal, never permission to admit the other caller.
    """
    from kiro_crew.sandbox_seals import SandboxCeilingUnsealable

    name = ".launch-policy"
    try:
        fd = os.open(
            name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=parent
        )
    except FileExistsError:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
                or os.read(fd, 32) != policy
            ):
                raise SandboxCeilingUnsealable(
                    "Incompatible launch policy for private memory generation."
                )
        finally:
            os.close(fd)
    else:
        try:
            if os.write(fd, policy) != len(policy):
                raise OSError("Incomplete home admission")
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(parent)


def require_empty_generation_for_unmasked_launch() -> None:
    """Only an absent or empty private parent is safe without the fixed mask."""
    from kiro_crew.config.paths import peek_data_home
    from kiro_crew.platform_compat import pinned_directory
    from kiro_crew.sandbox_leaves import _CREW_HOME_PREFIXES
    from kiro_crew.sandbox_seals import SandboxCeilingUnsealable

    bases = [Path.home()]
    if os.environ.get("KIROCREW_POD") == "1" and (pod := os.environ.get("KIROCREW_OS_HOME")):
        bases.append(Path(pod))
    homes = {peek_data_home(), *(base / prefix for base in bases for prefix in _CREW_HOME_PREFIXES)}
    for home in homes:
        parent = home / _PARENT
        try:
            if home == peek_data_home() and os.name == "posix" and home.is_dir():
                with pinned_directory(home) as home_pin:
                    try:
                        os.mkdir(_PARENT, 0o700, dir_fd=home_pin.fileno())
                        os.fsync(home_pin.fileno())
                    except FileExistsError:
                        pass
            try:
                info = parent.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(info.st_mode) and not getattr(info, "st_reparse_tag", 0):
                with pinned_directory(parent) as pin:
                    # A pin is a dir_fd on POSIX; it prevents renames on Windows.
                    with os.scandir(pin.fileno() if os.name == "posix" else parent) as entries:
                        if not any(entry.name != ".launch-policy" for entry in entries):
                            if os.name == "posix":
                                _admit(pin.fileno(), b"unmasked")
                            continue
        except OSError as exc:
            raise SandboxCeilingUnsealable(
                "Cannot verify the private memory generation for an unmasked launch."
            ) from exc
        raise SandboxCeilingUnsealable(
            "Cannot launch without Crew's native sandbox while a private memory generation exists."
        )


@contextmanager
def pinned_generation_parent() -> Iterator[int]:
    """Create or open the fixed parent in the live app home, for the trusted publisher.

    Keep this pin while staging and publishing children with fd-relative operations.
    Never remove or replace the parent: running namespace masks cover its inode. This
    checks the current launch policy, not that every running child is confined.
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
            if info.st_uid != os.geteuid():
                raise PermissionError(
                    "The memory generation parent must belong to the gateway user."
                )
            if stat.S_IMODE(info.st_mode) != 0o700:
                with os.scandir(parent) as entries:
                    if next(entries, None) is not None:
                        raise PermissionError("Refusing a populated non-private generation parent.")
                os.fchmod(parent, 0o700)
            # The namespace precreator may have made the parent without syncing
            # the stable home. Persist the name before a publisher relies on it.
            os.fsync(home)
            _admit(parent, b"native-only")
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
