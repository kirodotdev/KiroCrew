"""Remove the files an older release's downloaded desktop driver left in the data home.

Older releases could download a desktop driver into ``<data-home>/computer-use/``. No
release runs it now, so the gateway removes what it left, once per start, after the
listener binds (``maintenance._kick_driver_removal``).

**Only what Kiro Crew put there.** The list is closed: ``driver/``, while it holds
nothing but the version directories the installer made (:data:`VERSIONS`, every version a
release pinned) and its ``.staging-*`` directories; the driver's private ``home/``; and
the :data:`FILES` (the install record and the old setup progress, each with its
temporary). A ``driver/`` that holds anything else is left whole, and so is everything
else in the leaf: the native check's record (``desktop-check.json``) and the leaf, which
the sandbox keeps sealed. The keystone ``computer_use.json`` lives elsewhere in the data
home and is never opened here.

**Never under an older gateway.** Every release that could download the driver holds
``<data-home>/gateway.lock`` for the gateway's whole life, so two gateways never share a
data home. A pass removes something only while this very process holds that lock
(``gateway_lock.held_by_this_process``); otherwise every file stays for the next start.
An older install's ``kirocrew computer call`` takes no lock: started beside this gateway,
its next call answers that the driver is not installed.

Every segment below the data home is read with ``lstat`` before it is used. A link or
a Windows junction at the leaf or at a listed entry is refused and left in place, never
followed; so is an entry whose kind is not what the installer wrote. A tree goes through
:func:`kiro_crew.platform_compat.rmtree_force`, which adds the owner's write bit back to
the read-only directories the installer sealed without following links, and on POSIX
refuses a tree whose root is not the directory this pass read. An entry that cannot be
removed, such as a file another process holds open on Windows, stays and is tried again
at the next start; there is no marker, so a pass with nothing to remove costs a few
``lstat`` calls. Each pass that finds something logs one WARNING line.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import stat
from pathlib import Path

from kiro_crew import gateway_lock, platform_compat
from kiro_crew.computer_use import check_record

logger = logging.getLogger(__name__)

#: The directory that held the installed versions, and what the installer made in it: a
#: directory per version (every version a release pinned) and its staging directories.
DRIVER_DIR = "driver"
VERSIONS = ("0.47.8",)
STAGING_PREFIX = ".staging-"
#: The driver's own private home, which only the driver wrote to.
PRIVATE_HOME = "home"
TREES = (DRIVER_DIR, PRIVATE_HOME)
#: The files it wrote there: the install record and the old setup progress.
FILES = ("install.json", "install.tmp", "setup-state.json", "setup-state.tmp")


@dataclasses.dataclass(frozen=True)
class Removal:
    """What one pass did, by entry name under the leaf."""

    removed: tuple[str, ...] = ()
    #: A link, a junction, or an entry of another kind: left, never followed.
    refused: tuple[str, ...] = ()
    #: Could not be removed now (a held file, say): tried again at the next start.
    left: tuple[str, ...] = ()
    #: Files are there, but this process does not hold the data home's lock: none touched.
    not_sole_gateway: bool = False

    def summary(self) -> str:
        parts: list[str] = []
        if self.not_sole_gateway:
            parts.append(
                "left for the next start: this process does not hold the data home's gateway lock"
            )
        if self.removed:
            parts.append("removed " + ", ".join(self.removed))
        if self.refused:
            parts.append(
                "left in place (a link, or not only what the installer wrote) "
                + ", ".join(self.refused)
            )
        if self.left:
            parts.append("left for the next start " + ", ".join(self.left))
        return "; ".join(parts)


def _is_link(info: os.stat_result) -> bool:
    """A symlink, or on Windows a junction or another link to a different name."""
    return stat.S_ISLNK(info.st_mode) or platform_compat.lstat_is_name_surrogate(info)


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _remove_tree(path: Path, info: os.stat_result) -> bool:
    # ``failures`` takes what stays, so the pass logs its own one line instead.
    return platform_compat.rmtree_force(path, failures=[], expect=(info.st_dev, info.st_ino))


def _remove_file(path: Path) -> bool:
    try:
        os.unlink(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _is_installers_dir(entry: os.stat_result) -> bool:
    return stat.S_ISDIR(entry.st_mode) and not _is_link(entry)


def _only_the_installers(driver: Path) -> bool:
    """Whether ``driver/`` holds nothing but the directories the installer makes there."""
    for name in os.listdir(driver):
        entry = _lstat(driver / name)
        if entry is None:
            continue
        if not _is_installers_dir(entry):
            return False
        if name not in VERSIONS and not name.startswith(STAGING_PREFIX):
            return False
    return True


def remove_downloaded_driver_files(home: str | os.PathLike[str]) -> Removal:
    """Remove the closed list under ``<home>/computer-use/``; see the module docstring."""
    leaf = check_record.leaf_dir(home)
    info = _lstat(leaf)
    if info is None:
        return Removal()
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        return Removal(refused=(check_record.LEAF,))
    found = [
        (name, entry) for name in (*TREES, *FILES) if (entry := _lstat(leaf / name)) is not None
    ]
    if not found:
        return Removal()
    if not gateway_lock.held_by_this_process(Path(home)):
        return Removal(not_sole_gateway=True)
    removed: list[str] = []
    refused: list[str] = []
    left: list[str] = []
    for name, entry in found:
        path = leaf / name
        if name in TREES:
            if not _is_installers_dir(entry):
                refused.append(name)
                continue
            try:
                ours = name != DRIVER_DIR or _only_the_installers(path)
            except OSError:
                left.append(name)
                continue
            if not ours:
                refused.append(name)
                continue
            # Bound to the directory ``entry`` read, however the name changed since.
            gone = _remove_tree(path, entry)
        elif _is_link(entry) or not stat.S_ISREG(entry.st_mode):
            refused.append(name)
            continue
        else:
            gone = _remove_file(path)
        (removed if gone else left).append(name)
    return Removal(removed=tuple(removed), refused=tuple(refused), left=tuple(left))


def run(home: str | os.PathLike[str]) -> Removal:
    """One pass, with its WARNING line when it found anything. Never raises an ``OSError``.

    WARNING, not INFO: the gateway logs at WARNING by default, and the guide promises
    the person one line saying what was removed, refused or left.
    """
    try:
        outcome = remove_downloaded_driver_files(home)
    except OSError as exc:
        outcome = Removal(left=(f"{check_record.LEAF} ({type(exc).__name__})",))
    if outcome.summary():
        logger.warning("computer use: the downloaded driver's old files: %s", outcome.summary())
    return outcome


__all__ = ["FILES", "TREES", "VERSIONS", "Removal", "remove_downloaded_driver_files", "run"]
