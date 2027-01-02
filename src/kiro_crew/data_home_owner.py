"""Whether the data home belongs to the account running Kiro Crew.

A run as root (``sudo kirocrew ...``, where sudo keeps ``HOME``) writes root-owned
files into the person's own data home. After that the normal account cannot read
``config.json`` or create a Bot, and every symptom is a generic permission error
far from the cause. Two helpers cover it:

* :func:`root_run_refusal` stops that run before it writes anything.
* :func:`check_data_home` finds the damage an earlier run left, so the gateway
  log, a refused gateway start, ``kirocrew doctor``, ``/api/status`` and the Bot
  create route can say what is wrong, who owns the files, and where the docs
  explain how to give them back. Kiro Crew never re-owns them itself: changing
  owners as root inside a folder an agent can write is a privilege boundary, so
  that step stays the person's own, taken while nothing else runs.

POSIX only. Windows has no root run of this shape, and its ACLs are reported
elsewhere, so both helpers answer "nothing wrong" there. ``kirocrew doctor``
asks :func:`unopenable_entries` there instead, which tries to open the same
entries, so its owner row does not pass without a check. On Windows the gateway
start asks :func:`foreign_owner_refusal` whether the home folder itself is
another account's, ``ensure_data_home`` re-locks the trust-root files this account
owns (:func:`repair_trust_root_acls`), and the gateway log and ``kirocrew doctor``
name the ones another account owns (:func:`foreign_trust_roots`).
:func:`locked_cron_store_refusal` stops the start when this account cannot open its
cron store folder.
"""

from __future__ import annotations

import logging
import os
import shlex
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from kiro_crew.platform_compat import IS_POSIX, IS_WINDOWS, effective_uid

logger = logging.getLogger(__name__)

#: The ``code`` the Bot create route answers with when this check fails.
DATA_HOME_NOT_OWNED = "data_home_not_owned"
#: The same answer when the files are fine and the disk they are on is read-only.
DATA_HOME_READ_ONLY = "data_home_read_only"

#: Commands that are meant to run as root and handle the invoking person
#: themselves: ``service`` installs the system unit for ``SUDO_USER``, and
#: ``stop`` is the documented remedy for a gateway another account started.
ROOT_ALLOWED_COMMANDS = frozenset({"service", "stop"})

#: Set for a POSIX root run of a :data:`ROOT_ALLOWED_COMMANDS` command whose
#: data home is still missing. ``config_dir()`` then returns the path without
#: creating it, so ``stop`` and ``service`` cannot leave a root-owned home in
#: the person's ``HOME``. The path recorded here stays write-blocked for the
#: rest of the invocation, even if the gateway creates the home meanwhile.
_skip_data_home_create = False
_skipped_data_home: Path | None = None

#: The section of the shipped docs that explains how a person gives the files
#: back to their own account by hand.
HELP_URL = (
    "https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/"
    "troubleshooting.md#kiro-crew-files-belong-to-another-account"
)


@dataclass(frozen=True)
class DataHomeAccess:
    """What :func:`check_data_home` found."""

    home: str
    #: Paths that exist but are owned by another account or not usable by this one.
    foreign: tuple[str, ...] = ()
    #: The account that owns them, or ``""`` when they are this account's own.
    owner: str = ""
    #: The files are this account's own, and the disk they are on is read-only.
    read_only_disk: bool = False

    @property
    def ok(self) -> bool:
        return not self.foreign

    def to_json(self) -> dict:
        return {
            "ok": self.ok,
            "home": self.home,
            "foreign": list(self.foreign),
            "owner": self.owner,
            "read_only_disk": self.read_only_disk,
            "help_url": HELP_URL,
        }

    def explain(self) -> str:
        """What is wrong and what to do, in plain words; ``""`` when nothing is."""
        if self.ok:
            return ""
        if self.read_only_disk:
            return (
                f"The disk that holds {self.home} is read-only, so Kiro Crew can't save "
                "anything. Make the disk writable again."
            )
        whose = f"belong to {self.owner}" if self.owner else "can't be used by this account"
        return (
            f"Some Kiro Crew files in {self.home} {whose}, so Kiro Crew can't read them: "
            f"{', '.join(self.foreign)}. Kiro Crew was probably started as root once, "
            "for example with sudo. Stop running it as root, then give the files back "
            f"to your own account: {HELP_URL}"
        )


def on_read_only_disk(path: Path) -> bool:
    """Whether *path* is on a file system mounted read-only; False when that is unknown."""
    try:
        return bool(os.statvfs(path).f_flag & os.ST_RDONLY)
    except (AttributeError, OSError):
        return False


def _account_name(uid: int) -> str:
    try:
        import pwd

        return pwd.getpwuid(uid).pw_name
    except (ImportError, KeyError):
        return str(uid)


def _checked_paths(home: Path) -> tuple[Path, ...]:
    from kiro_crew.members import MEMBERS_DIR_NAME
    from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME

    return (
        home,
        home / "config.json",
        home / MEMBERS_DIR_NAME,
        home / MEMORY_STORES_DIR_NAME,
    )


def _usable(path: Path, uid: int) -> bool:
    """Whether *path* exists in a state this account can use; True when absent.

    A symlink is left alone: its target lies outside the data home, so it is not
    what an earlier root run left there. A file needs only to be this account's
    and readable, since config writes replace it through a sibling; a directory
    needs read, write and search.
    """
    try:
        st = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    need = os.R_OK | (os.W_OK | os.X_OK if stat.S_ISDIR(st.st_mode) else 0)
    return st.st_uid == uid and os.access(path, need)


def _other_owner(paths: list[Path], uid: int) -> str:
    """The account owning the first of *paths* that another account owns, or ``""``."""
    for path in paths:
        try:
            owner = path.lstat().st_uid
        except OSError:
            continue
        if owner != uid:
            return _account_name(owner)
    return ""


def check_data_home(home: Path) -> DataHomeAccess:
    """Report which of the data home's key entries this account cannot use.

    Checks the home itself, ``config.json`` and the Bot (members) and memory
    store directories: the entries every Bot create and every config read go
    through. A missing entry is fine; it is created on first use. Read-only.
    """
    if not IS_POSIX:
        return DataHomeAccess(home=str(home))
    uid = os.geteuid()
    # A linked home is checked, and reported, at the folder it points to.
    real = home.resolve()
    bad = [p for p in _checked_paths(real) if not _usable(p, uid)]
    owner = _other_owner(bad, uid)
    return DataHomeAccess(
        home=str(real),
        foreign=tuple(str(p) for p in bad),
        owner=owner,
        read_only_disk=bool(bad) and not owner and on_read_only_disk(real),
    )


def unopenable_entries(home: Path) -> tuple[str, ...]:
    """The entries :func:`check_data_home` checks that this account cannot open.

    For a platform with no uid to compare (Windows): each entry is opened the
    way Kiro Crew reads it, a folder by listing it and a file by opening it for
    reading. A missing entry or a symlink is skipped, as :func:`_usable` skips
    them. Read-only; only ``kirocrew doctor`` calls it.
    """
    bad: list[str] = []
    for path in _checked_paths(home.resolve()):
        try:
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode):
                continue
            if stat.S_ISDIR(st.st_mode):
                with os.scandir(path) as entries:
                    next(entries, None)
            else:
                with open(path, "rb"):
                    pass
        except FileNotFoundError:
            continue
        except OSError:
            bad.append(str(path))
    return tuple(bad)


def warn_if_data_home_not_owned(home: Path) -> None:
    """Log what :func:`check_data_home` and :func:`foreign_trust_roots` find; called after ready."""
    access = check_data_home(home)
    if not access.ok:
        logger.warning("%s", access.explain())
    for path, reason in foreign_trust_roots(home):
        logger.warning(
            "Kiro Crew reads %s as your own setting, but %s. %s", path, reason, FOREIGN_OWNER_REMEDY
        )


def print_if_data_home_not_owned(home: Path) -> None:
    """Print :func:`check_data_home`'s finding to stderr when the gateway refuses to start.

    A refused start never reaches the after-ready warning, so without this its last
    line is the lock or file error, not who owns the files. Only files another
    account owns are named: a read-only home of this account's own already has its
    cause in the refusal line. A home that cannot be resolved (a symlink loop:
    ``RuntimeError`` before Python 3.13, ``OSError`` from it) prints nothing, so
    the refusal line it decorates stays the last word.
    """
    try:
        access = check_data_home(home)
    except (OSError, RuntimeError):
        return
    if access.owner:
        print(access.explain(), file=sys.stderr)


def _nearest_owner(path: Path) -> int | None:
    """The uid owning *path*, or its closest existing parent."""
    for candidate in (path, *path.parents):
        try:
            return candidate.stat().st_uid
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return None


def posix_root_allowed_command(command: str | None) -> bool:
    """Whether this process is a POSIX root run of a command allowed as root."""
    return effective_uid() == 0 and command in ROOT_ALLOWED_COMMANDS


def set_data_home_create_skipped(skipped: bool) -> None:
    """Record whether this process must leave a missing data home uncreated."""
    global _skip_data_home_create, _skipped_data_home
    _skip_data_home_create = skipped
    if not skipped:
        _skipped_data_home = None
        return
    from kiro_crew.config.paths import peek_data_home

    _skipped_data_home = peek_data_home()


def data_home_create_skipped() -> bool:
    """Whether this process must not write the data home it found missing."""
    return _skip_data_home_create


def missing_data_home_blocks_mkdir(path: str | os.PathLike[str]) -> bool:
    """Whether creating *path* would write a data home this run must leave alone.

    True for the rest of the invocation once :func:`set_data_home_create_skipped`
    records a home that was missing at the start. Creating the home, a folder
    under it such as ``trust``, or a missing parent of it (``~/.kiro``) all
    count: a root ``service install`` can start the gateway, and that gateway
    may create the home before the installer writes its audit key.
    """
    if not _skip_data_home_create or _skipped_data_home is None:
        return False
    home_abs = Path(os.path.abspath(_skipped_data_home))
    target = Path(os.path.abspath(os.fspath(path)))
    if target == home_abs or home_abs in target.parents:
        return True
    return target in home_abs.parents and target != Path.home() and not target.exists()


def root_run_refusal(home: Path, command: str | None, argv: list[str]) -> str:
    """The sentence that stops a root run aimed at a person's data home, or ``""``.

    Refuses only when this process is root AND *home* (or the closest folder
    above it that exists) belongs to another account: that is the run that
    leaves root-owned files the person cannot read. Root working in
    root's own home writes nothing foreign and is left alone, as are the
    :data:`ROOT_ALLOWED_COMMANDS`.
    """
    if not IS_POSIX or os.geteuid() != 0 or command in ROOT_ALLOWED_COMMANDS:
        return ""
    owner = _nearest_owner(home)
    if owner is None or owner == 0:
        return ""
    again = " ".join(["kirocrew", *(shlex.quote(a) for a in argv)])
    return (
        f"Kiro Crew is running as root, but {home} belongs to {_account_name(owner)}. "
        f"Run it without sudo: {again}"
    )


#: ``Everyone``. Windows answers a security query on a volume with no access control
#: (FAT, exFAT) with this owner and no DACL; on NTFS a standard account cannot make it
#: a folder's owner.
_WORLD_SID = "S-1-1-0"


#: What to do about a home, or a file in it, that another account owns.
FOREIGN_OWNER_REMEDY = (
    "Move your data to a new folder your own account created, copying only files "
    "you trust, then start again."
)


def _relocated_local_home(home: Path) -> bool:
    """Whether *home* is not the default ``~/.kiro/crew`` and sits on a local volume."""
    from kiro_crew import windows_acl
    from kiro_crew.config.paths import CONFIG_DIR_LEAF, KIRO_BASE_DIR_NAME

    if home.resolve() == (Path.home() / KIRO_BASE_DIR_NAME / CONFIG_DIR_LEAF).resolve():
        return False
    return windows_acl.volume_is_local(home)


def foreign_owner_refusal(home: Path) -> str:
    """The sentence that stops a Windows gateway on a data home another account owns, or ``""``.

    The owner-only lock grants whoever owns the folder full control, so a relocated
    home another account created stays in that account's hands. Judges only a folder
    that is not the default ``~/.kiro/crew`` and sits on a local volume, and refuses it
    when its owner is neither this account nor the local Administrators group (a folder
    an elevated session of this account made), the trust rule the relocated scratch
    root uses, or when this account cannot read its owner at all. A FAT/exFAT volume,
    which reports the owner Everyone and no access list, and a network share, where
    the owner names the file server's account, start as before.
    """
    if not IS_WINDOWS:
        return ""
    from kiro_crew import platform_compat, windows_acl

    if not _relocated_local_home(home):
        return ""
    try:
        security = windows_acl.describe(home)
    except windows_acl.AclUnavailable:
        return (
            f"Kiro Crew will not start on {home}: this account can't read who owns the "
            f"folder. {FOREIGN_OWNER_REMEDY}"
        )
    if security.owner_sid == _WORLD_SID and security.null_dacl:
        return ""
    me = platform_compat.current_user_sid() or ""
    if windows_acl.owner_is_trusted_allocator(security.owner_sid, True, me):
        return ""
    owner = security.owner_sid if security.owner_name.startswith("<") else security.owner_name
    return (
        f"Kiro Crew will not start on {home}: the folder belongs to another account "
        f"({owner}). {FOREIGN_OWNER_REMEDY}"
    )


#: The one trust-root folder whose files are judged too. Every other folder on the
#: sandbox's read-only list holds data that grows with use, so it is not walked.
_PROFILES_LEAF = "profiles"


def _trust_root_entries(home: Path) -> list[tuple[Path, bool]]:
    """The trust-root entries directly in *home*, as ``(path, is_dir)``.

    The files named on the sandbox's read-only list (``sandbox_leaves``), which the
    gateway reads as the owner's own policy, consent and settings records, plus the
    ``profiles`` folder and the files in it. A link or junction is left alone, as
    :func:`_usable` leaves a symlink, and so is a name that is absent.
    """
    from kiro_crew.sandbox_leaves import _CREW_READONLY_LEAVES

    def _kind(path: Path) -> str:
        try:
            st = path.lstat()
        except OSError:
            return ""
        if getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            return ""
        if stat.S_ISREG(st.st_mode):
            return "file"
        if stat.S_ISDIR(st.st_mode):
            return "dir"
        return ""

    entries: list[tuple[Path, bool]] = []
    for name in _CREW_READONLY_LEAVES:
        path = home / name
        kind = "" if "/" in name else _kind(path)
        if kind == "file":
            entries.append((path, False))
        elif kind == "dir" and name == _PROFILES_LEAF:
            entries.append((path, True))
            try:
                children = sorted(path.iterdir())
            except OSError:
                children = []
            entries.extend((child, False) for child in children if _kind(child) == "file")
    return entries


def repair_trust_root_acls(home: Path) -> None:
    """Give the trust-root entries this account owns the owner-only access list. Windows only.

    The home's own lock (``restrict_dir_to_owner``) covers what is created from then
    on; an entry that was there first keeps its own access list, and Windows lets any
    account reach it by full path through the locked folder. So each entry this
    account owns whose list grants anyone but Owner Rights and this account gets the
    list a new file gets. An entry whose only grants are the ones it inherits from the
    locked folder is already right and is not written, so a start with nothing to
    repair writes nothing. An entry another account owns is left as it is (the
    gateway log and ``kirocrew doctor`` name it: :func:`foreign_trust_roots`), and so
    is one whose descriptor cannot be read. Never raises: ``ensure_data_home`` runs it
    in every CLI command and server start.
    """
    if not IS_WINDOWS:
        return
    from kiro_crew import platform_compat, windows_acl

    me = platform_compat.current_user_sid()
    if not me:
        return
    allowed = (platform_compat._OWNER_RIGHTS_SID, me)
    for path, is_dir in _trust_root_entries(home):
        try:
            owner, aces = windows_acl.read_owner_and_dacl(path)
        except windows_acl.AclUnavailable:
            logger.debug("Cannot read the access list of %s; left as it is", path, exc_info=True)
            continue
        if owner != me or (aces is not None and windows_acl.dacl_grants_only(aces, allowed)):
            continue
        try:
            if is_dir:
                platform_compat.restrict_dir_to_owner(path)
            else:
                platform_compat.restrict_to_owner(path)
        except OSError:
            logger.warning(
                "Cannot restrict %s to owner-only; it may be readable by other users",
                path,
                exc_info=True,
            )


def foreign_trust_roots(home: Path) -> list[tuple[str, str]]:
    """The trust-root entries of a relocated Windows home that another account owns.

    Each as ``(path, reason)``: who owns it, or that this account cannot read who
    does. Judges only the homes :func:`foreign_owner_refusal` judges, with its owner
    rule, except that SYSTEM and TrustedInstaller count as this host's own too
    (:data:`windows_acl.WELL_KNOWN_TRUSTED_SIDS`): a policy file IT placed is kept,
    not reported. Read-only; the entries are left as they are.
    """
    if not IS_WINDOWS:
        return []
    from kiro_crew import platform_compat, windows_acl

    if not _relocated_local_home(home):
        return []
    me = platform_compat.current_user_sid() or ""
    found: list[tuple[str, str]] = []
    for path, _is_dir in _trust_root_entries(home.resolve()):
        try:
            security = windows_acl.describe(path)
        except windows_acl.AclUnavailable:
            found.append((str(path), "this account can't read who owns it"))
            continue
        owner_sid = security.owner_sid
        if owner_sid == _WORLD_SID and security.null_dacl:
            continue
        if owner_sid == me or owner_sid in windows_acl.WELL_KNOWN_TRUSTED_SIDS:
            continue
        owner = owner_sid if security.owner_name.startswith("<") else security.owner_name
        found.append((str(path), f"it belongs to another account ({owner}), which can change it"))
    return found


def locked_cron_store_refusal(home: Path) -> str:
    """The sentence that stops a Windows start whose cron store folder can't be opened, or ``""``.

    A run as administrator of a build from before that folder named its user made it with
    only SYSTEM, Administrators and its owner, Administrators, on its list, so a normal
    start of the same user matches no entry and can't change the list either. Its first
    read of the store then failed with access denied, and with the layout marker gone the
    marker write waited without end (``tempfile`` takes an access-denied create as a name
    clash and tries again). Only an elevated process can add the entry, so the sentence
    names the folder and the command to run once. A missing folder starts as before: the
    first write makes it.
    """
    if not IS_WINDOWS:
        return ""
    from kiro_crew import platform_compat
    from kiro_crew.cron_service.store import STORE_DIR

    folder = home / STORE_DIR
    try:
        with os.scandir(folder):
            return ""
    except PermissionError:
        pass
    except OSError:
        return ""
    cause = (
        f"Kiro Crew will not start on {home}: this account can't open {folder}, which a run "
        "as administrator of an earlier version made. To fix it, "
    )
    sid = platform_compat.current_user_sid()
    if not sid:
        return cause + (
            "give your account full control of it from a terminal opened as administrator, "
            "then start again."
        )
    # On a line of its own with nothing after it, as the signing-key refusal prints its
    # repair, so a copied line is the whole command.
    return cause + (
        "run this once in a terminal opened as administrator, then start again:\n"
        f'   icacls "{folder}" /grant "*{sid}:(OI)(CI)F" /T'
    )
