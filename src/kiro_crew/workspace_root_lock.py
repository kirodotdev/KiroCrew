"""Owner-only access list for an existing Windows workspace root outside the profile.

A root Kiro Crew creates outside the profile gets its own list in the create call
(``loader_locations._create_workspace_root``). A root that already exists keeps what its
parent gives, and a secondary NTFS drive gives ``Authenticated Users: Modify`` to it and to
the session folders, run folders and outbox made in it. :func:`lock_workspace_root` gives
such a root the same list as a new one: SYSTEM, Administrators, its owner and this user,
each inherited by what is in it that takes its parent's list and whose list this account may
change; anything else keeps what it had.

The gateway runs it once per process, past ``KIROCREW_READY`` and off the event loop
(``no-new-work-on-gateway-boot-path``), and nothing waits for it. The root is the one
``loader.workspace_root()`` resolves (a link configured as the root is followed there). A
``\\\\?\\X:\\`` root is opened as given, so a long path still opens, and is judged, recorded
and logged as ``X:\\``. The profile is told apart by folder identity, not by name: a folder
whose name differs from it only in case is not under it. The lock opens the root once
without following a link, so a link put in its place after that is left alone. The open's
final path must be that resolved root, so a root reached through a link put above it after
the lookup is left as it is, with a warning. The first time, Windows rewrites the inherited
entries of every object already in the root that takes its parent's list and whose list this
account may change (about 0.24 ms each); an object it has not reached yet keeps the access
it had. A finished first pass is recorded in the data home, one record per root, keyed by
its path as given (case kept) and holding that path and the folder's identity (volume serial
and file index). The record is removed before every write, so a pass that did not finish (a
stop, a crash, a write Windows refused) runs again in full at the next start, while a
recorded root whose list is unchanged costs one read. A recorded root whose list a person
changed afterwards (``icacls <root> /reset /t``, or a grant for another account) keeps that
change. Without its record (another data home, a lost record, a record that could not be
written, which is logged) a reset root is locked again; a grant on the root itself is kept
either way. A folder deleted and made again at that path is a new folder, and is locked.

Left as they are, with one warning: a root another account owns, a root whose own list
grants another account explicitly (a share someone set on purpose), a root whose list denies
an account some access or holds an entry of a kind this check cannot read (a conditional
grant; the new list would drop either), a root this account may not change the list of (an
Administrators-owned root that gives it no Full control, under a gateway that is not
elevated), a root on a network volume (its server sets its access), a root with no access
list (a FAT or exFAT drive), a drive root or Windows system folder, and every root when this
account's SID cannot be read. A root whose list was set by hand (it does not take its
parent's) and grants no other account and denies no account is already closed to them, and
is left as it is. A file or folder another account made in the root before the first pass
stays theirs: its owner can always rewrite its own list. The default root under the profile
and every POSIX root are unchanged.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from pathlib import Path

from kiro_crew import platform_compat, windows_acl
from kiro_crew.config import loader, paths

logger = logging.getLogger("kiro_crew.config.loader")

_SYSTEM_SID = "S-1-5-18"
_ADMINISTRATORS_SID = "S-1-5-32-544"
_OWNER_RIGHTS_SID = "S-1-3-4"
_INHERITED_ACE = 0x10
_DACL_PROTECTED = 0x1000  # SE_DACL_PROTECTED: the list does not take its parent's
_RECORDS = ("run", "workspace-root-lock")


def start_workspace_root_lock() -> None:
    """Run :func:`lock_workspace_root` in a daemon thread and return at once.

    Daemon, so a gateway that stops does not wait for a long first pass: the pass is
    cut, its record is not written, and the next start runs it again in full.
    """
    if not platform_compat.IS_POSIX:
        threading.Thread(
            target=lock_workspace_root, name="workspace-root-lock", daemon=True
        ).start()


def lock_workspace_root() -> None:
    """Give an existing Windows workspace root outside the profile its own list.

    Blocking, and the first pass is O(objects in the root): the gateway runs it through
    :func:`start_workspace_root_lock` past ``KIROCREW_READY``. Never raises.
    """
    if platform_compat.IS_POSIX:
        return
    try:
        _lock(loader.workspace_root())
    except Exception:  # a lock that fails must never take the gateway with it
        logger.warning("SECURITY: could not make the workspace root owner-only", exc_info=True)


def _under_profile(root: Path) -> bool:
    """Whether *root* is the profile folder or in it, by folder identity, not by name."""
    try:
        home = os.stat(Path.home())
    except (RuntimeError, OSError):  # no profile to read: nothing is under it
        return False
    for folder in (root, *root.parents):
        try:
            if os.path.samestat(home, os.stat(folder)):
                return True
        except OSError:
            continue
    return False


def _lock(spelled: Path) -> None:
    root = platform_compat.strip_extended_length_prefix(spelled)  # as the open's final path
    if _under_profile(spelled):
        return
    user = platform_compat.current_user_sid()
    reason: str | None = None
    if not user:
        reason = "this account's SID could not be read"
    elif paths._is_unsafe_home(root):
        reason = "it is a drive root or a Windows system folder"
    elif not windows_acl.volume_is_local(root):
        reason = "it is on a network volume, whose server sets its access"
    else:
        # Each account once: a gateway running as SYSTEM would otherwise write SYSTEM twice,
        # and a list with a repeated entry never reads as this list again.
        sids = tuple(dict.fromkeys((_SYSTEM_SID, _ADMINISTRATORS_SID, _OWNER_RIGHTS_SID, user)))
        key = str(root)
        # One record per root, holding the folder's identity: another root's pass leaves
        # it alone, and a folder deleted and made again at this path is not "recorded".
        record = paths.data_home().joinpath(
            *_RECORDS, hashlib.sha256(key.encode()).hexdigest()[:32]
        )
        identity = ""

        def judge(state: windows_acl.DirectoryState) -> bool:
            nonlocal reason, identity
            identity = state.identity
            try:
                finished = record.read_text(encoding="utf-8") == f"{identity} {key}"
            except (OSError, ValueError):  # unreadable, or cut inside a character: not recorded
                finished = False
            if state.aces is None:
                reason = "it has no access list (a FAT or exFAT drive, or one removed on purpose)"
            elif not windows_acl.owner_is_trusted_allocator(state.owner, True, user):
                reason = "another account owns it"
            elif not windows_acl.dacl_grants_only(
                [ace for ace in state.aces if not ace[1] & _INHERITED_ACE], sids
            ):
                reason = (
                    "its own access list grants another account, "
                    "or holds an entry this check cannot read"
                )
            elif windows_acl.owner_only_dacl_matches_parsed(
                control=state.control, aces=state.aces, inherit=True, sids=sids
            ):
                if finished:
                    return False
            elif finished:  # a person changed it after the pass: theirs to keep
                reason = "its access list was changed after it was made owner-only"
            elif any(ace[0] != windows_acl.ACCESS_ALLOWED_ACE_TYPE for ace in state.aces):
                reason = (
                    "its access list denies an account some access, or holds an entry "
                    "this check cannot read, which the new list would drop"
                )
            elif state.control & _DACL_PROTECTED:  # set by hand, and grants no other account
                return False
            if not reason and not state.writable:
                reason = "this account may not change its access list"
            if reason:
                return False
            record.unlink(missing_ok=True)  # trusted again only once this pass ends
            logger.info(
                "making the workspace root %s owner-only; the first time, this goes through "
                "every file already in it",
                root,
            )
            return True

        started = time.monotonic()
        try:
            # As given: the plain form of a long \\?\ path cannot be opened.
            wrote = windows_acl.lock_directory_owner_only(spelled, sids=sids, judge=judge)
        except windows_acl.AclWriteFailed as exc:  # the next start tries again in full
            reason = f"Windows could not give it and everything in it the new list ({exc})"
            wrote = False
        except windows_acl.AclUnavailable as exc:  # not the folder checked, or not opened or read
            reason = f"Windows could not open or read it as checked ({exc})"
            wrote = False
        if wrote:
            logger.info(
                "made the workspace root %s owner-only in %.1fs", root, time.monotonic() - started
            )
            try:
                record.parent.mkdir(parents=True, exist_ok=True)
                record.write_text(f"{identity} {key}", encoding="utf-8")
            except OSError as exc:  # the next start writes in full again: never less locked
                logger.warning(
                    "could not record that the workspace root %s was made owner-only (%s): the "
                    "next start makes it so again, over a reset of its list",
                    root,
                    exc,
                )
    if reason:
        logger.warning("SECURITY: left the workspace root %s as it is: %s", root, reason)
