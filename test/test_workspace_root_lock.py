"""On Windows an existing workspace root outside the profile is made owner-only once.

The gateway runs ``workspace_root_lock.lock_workspace_root`` past ``KIROCREW_READY``.
The first three tests stub the descriptor read and the write; the next two drive the
by-handle lock through a stand-in open and fake DLL calls, so all five run on every host
(the third skips where the filesystem folds case); the last drives the real Windows calls.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat, windows_acl, workspace_root_lock
from kiro_crew.config import loader, paths
from kiro_crew.testing.links import make_dir_link

_USER = "S-1-5-21-1-2-3-1001"
_OTHER = "S-1-5-21-1-2-3-1002"
_AUTHENTICATED_USERS = "S-1-5-11"
_SYSTEM = "S-1-5-18"
_OURS = (_SYSTEM, "S-1-5-32-544", "S-1-3-4", _USER)
_FA = 0x001F01FF
_OICI = 0x03
_INHERITED = 0x10
_PROTECTED = 0x1000
_INHERITED_ONLY = (0, [(0, _OICI | _INHERITED, _FA, _AUTHENTICATED_USERS)])


_OURS_LIST = (_PROTECTED, [(0, _OICI, _FA, sid) for sid in _OURS])
_OURS_AS_SYSTEM_LIST = (_PROTECTED, [(0, _OICI, _FA, sid) for sid in _OURS[:3]])
_ID = "7:42"

# (case, owner, descriptor, record, writes, warning): *record* is what the root's record
# holds before the start ("ours": this folder's identity and path).
_CASES = [
    ("inherits its parent's list", _USER, _INHERITED_ONLY, None, True, None),
    ("our list, recorded", _USER, _OURS_LIST, "ours", False, None),
    ("our list, pass not recorded", _USER, _OURS_LIST, None, True, None),
    ("changed after the pass", _USER, _INHERITED_ONLY, "ours", False, "changed after"),
    ("made again at the same path", _USER, _INHERITED_ONLY, "6:41", True, None),
    ("a record cut mid-character", _USER, _INHERITED_ONLY, "cut", True, None),
    ("owned by another account", _OTHER, _INHERITED_ONLY, None, False, "another account owns"),
    (
        "shared on purpose",
        _USER,
        (0, [(0, _OICI, _FA, _OTHER), (0, _OICI | _INHERITED, _FA, _USER)]),
        None,
        False,
        "grants another account",
    ),
    (
        "an explicit entry of a type not read",
        _USER,
        (0, [(9, _OICI, _FA, ""), (0, _OICI | _INHERITED, _FA, _AUTHENTICATED_USERS)]),
        None,
        False,
        "grants another account",
    ),
    (
        "denies this account explicitly",
        _USER,
        (0, [(1, _OICI, 0x2, _USER), (0, _OICI | _INHERITED, _FA, _AUTHENTICATED_USERS)]),
        None,
        False,
        "denies",
    ),
    (
        "an inherited deny",
        _USER,
        (
            0,
            [
                (1, _OICI | _INHERITED, 0x10000, _AUTHENTICATED_USERS),
                (0, _OICI | _INHERITED, _FA, _AUTHENTICATED_USERS),
            ],
        ),
        None,
        False,
        "denies",
    ),
    ("set by hand, closed", _USER, (_PROTECTED, [(0, _OICI, _FA, _USER)]), None, False, None),
    (
        "set by hand, denies this account",
        _USER,
        (_PROTECTED, [(0, _OICI, _FA, _USER), (1, _OICI, 0x2, _USER)]),
        None,
        False,
        "denies",
    ),
    ("no access list", _USER, (0, None), None, False, "no access list"),
    ("this account may not change it", _USER, _INHERITED_ONLY, None, False, "may not change"),
    ("the write fails", _USER, _INHERITED_ONLY, None, False, "could not give it"),
    ("the record cannot be written", _USER, _INHERITED_ONLY, None, True, "could not record"),
    ("the open is refused", _USER, _INHERITED_ONLY, None, False, "could not open or read it"),
    ("no SID for this account", _USER, _INHERITED_ONLY, None, False, "SID could not be read"),
    ("under the profile", _USER, _INHERITED_ONLY, None, False, None),
    ("on a network volume", _USER, _INHERITED_ONLY, None, False, "network volume"),
    ("as SYSTEM, first start", _SYSTEM, _INHERITED_ONLY, None, True, None),
    ("as SYSTEM, recorded", _SYSTEM, _OURS_AS_SYSTEM_LIST, "ours", False, None),
]


@pytest.mark.parametrize(
    ("case", "owner", "descriptor", "record", "writes", "warning"),
    _CASES,
    ids=[case[0] for case in _CASES],
)
def test_an_existing_root_outside_the_profile_is_locked_once(
    case: str,
    owner: str,
    descriptor: tuple[int, list[tuple[int, int, int, str]] | None],
    record: str | None,
    writes: bool,
    warning: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "D" / "work"
    root.mkdir(parents=True)
    home = tmp_path / "home"
    key = str(root)
    records = home / "run" / "workspace-root-lock"
    mine = records / hashlib.sha256(key.encode()).hexdigest()[:32]
    other = records / ("0" * 32)  # another root's record: never read or removed here
    records.mkdir(parents=True)
    other.write_text("1:2 e:\\other", encoding="utf-8")
    if record == "cut":  # a write torn inside a non-ASCII path
        mine.write_bytes(f"{_ID} {key}".encode() + b"\xe5\xb7")
    elif record is not None:
        mine.write_text(f"{_ID if record == 'ours' else record} {key}", encoding="utf-8")
    written: list[tuple[str, ...]] = []

    def lock_directory_owner_only(path: Path, *, sids: tuple[str, ...], judge) -> bool:
        assert Path(path) == root
        if case == "the open is refused":
            raise windows_acl.AclUnavailable("cannot open the directory (error 5)")
        control, aces = descriptor
        state = windows_acl.DirectoryState(
            owner, control, aces, _ID, writable=case != "this account may not change it"
        )
        if not judge(state):
            return False
        assert not mine.exists()  # removed before the write, so a cut pass is redone
        if case == "the write fails":
            raise windows_acl.AclWriteFailed("SetSecurityInfo failed (error 5)")
        if case == "the record cannot be written":
            mine.mkdir()  # a folder in the record's place: the write raises OSError
        written.append(sids)
        return True

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    sid = None if case == "no SID for this account" else _USER
    if case.startswith("as SYSTEM"):
        sid = _SYSTEM
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: sid)
    monkeypatch.setattr(loader, "workspace_root", lambda: root)
    # raising=False: run against a module without the helper, the rows fail by assertion.
    monkeypatch.setattr(
        workspace_root_lock, "_under_profile", lambda _p: case == "under the profile", raising=False
    )
    monkeypatch.setattr(paths, "data_home", lambda: home)
    monkeypatch.setattr(windows_acl, "volume_is_local", lambda _p: case != "on a network volume")
    monkeypatch.setattr(windows_acl, "lock_directory_owner_only", lock_directory_owner_only)
    caplog.set_level(logging.INFO, logger=workspace_root_lock.logger.name)

    workspace_root_lock.lock_workspace_root()

    assert written == ([tuple(dict.fromkeys((*_OURS[:3], sid)))] if writes else [])
    if writes and warning is None:
        assert mine.read_text(encoding="utf-8") == f"{_ID} {key}"
    elif record is None and not writes:
        assert not mine.exists()
    assert other.read_text(encoding="utf-8") == "1:2 e:\\other"
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == workspace_root_lock.logger.name
        and r.levelno >= logging.WARNING
        and (str(root) in r.getMessage() or "could not make the workspace root" in r.getMessage())
    ]
    if warning is None:
        assert warnings == []
    else:
        assert len(warnings) == 1 and warning in warnings[0]


def test_case_distinct_roots_keep_their_own_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    upper, lower = tmp_path / "D" / "Work", tmp_path / "D" / "work"  # a case-sensitive parent
    home = tmp_path / "home"
    written: list[Path] = []

    def start(
        root: Path, descriptor: tuple[int, list[tuple[int, int, int, str]]], identity: str
    ) -> None:
        def lock_directory_owner_only(path: Path, *, sids: tuple[str, ...], judge) -> bool:
            control, aces = descriptor
            if not judge(windows_acl.DirectoryState(_USER, control, aces, identity, True)):
                return False
            written.append(Path(path))
            return True

        monkeypatch.setattr(loader, "workspace_root", lambda: root)
        monkeypatch.setattr(windows_acl, "lock_directory_owner_only", lock_directory_owner_only)
        workspace_root_lock.lock_workspace_root()

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: _USER)
    monkeypatch.setattr(workspace_root_lock, "_under_profile", lambda _p: False, raising=False)
    monkeypatch.setattr(paths, "data_home", lambda: home)
    monkeypatch.setattr(windows_acl, "volume_is_local", lambda _p: True)
    caplog.set_level(logging.INFO, logger=workspace_root_lock.logger.name)

    start(upper, _INHERITED_ONLY, "7:42")
    start(lower, _INHERITED_ONLY, "7:43")
    records = list((home / "run" / "workspace-root-lock").iterdir())
    assert sorted(r.read_text(encoding="utf-8") for r in records) == sorted(
        (f"7:42 {upper}", f"7:43 {lower}")
    )
    start(upper, _OURS_LIST, "7:42")  # the first again, its owner-only list recorded

    assert written == [upper, lower]
    assert [
        r
        for r in caplog.records
        if r.name == workspace_root_lock.logger.name
        and r.levelno >= logging.WARNING
        and "workspace root" in r.getMessage()  # the logger is shared with the config loader
    ] == []


def test_a_case_distinct_sibling_of_the_profile_is_not_under_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    profile, sibling = tmp_path / "Alice", tmp_path / "alice"
    profile.mkdir()
    sibling.mkdir(exist_ok=True)
    if os.path.samefile(profile, sibling):
        pytest.skip("this filesystem folds case: Alice and alice are one folder")
    (profile / "ws").mkdir()
    (sibling / "ws").mkdir()
    reached: list[str] = []
    written: list[str] = []

    def lock_directory_owner_only(path: Path, *, sids: tuple[str, ...], judge) -> bool:
        reached.append(os.fspath(path))
        control, aces = _INHERITED_ONLY
        if not judge(windows_acl.DirectoryState(_USER, control, aces, _ID, True)):
            return False
        written.append(os.fspath(path))
        return True

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: _USER)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: profile))
    monkeypatch.setattr(os.path, "normcase", str.lower)  # folds case, as on Windows
    monkeypatch.setattr(paths, "data_home", lambda: tmp_path / "home")
    monkeypatch.setattr(windows_acl, "volume_is_local", lambda _p: True)
    monkeypatch.setattr(windows_acl, "lock_directory_owner_only", lock_directory_owner_only)
    caplog.set_level(logging.INFO, logger=workspace_root_lock.logger.name)

    for root in (profile / "ws", sibling / "ws"):
        monkeypatch.setattr(loader, "workspace_root", lambda root=root: root)
        workspace_root_lock.lock_workspace_root()

    assert reached == written == [str(sibling / "ws")]  # the root in the profile is not touched
    assert [
        r
        for r in caplog.records
        if r.name == workspace_root_lock.logger.name
        and r.levelno >= logging.WARNING
        and "workspace root" in r.getMessage()  # the logger is shared with the config loader
    ] == []


class _FakeHandleDlls:
    """advapi32 and kernel32 stand-ins for ``windows_acl.lock_directory_owner_only``."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self._acl = windows_acl._ACL()

    def GetSecurityInfo(self, handle, _kind, _info, owner_ref, _group, dacl_ref, _sacl, sd_ref):
        self.calls.append(("get", handle))
        owner_ref._obj.value = 0x1000
        dacl_ref._obj.contents = self._acl
        sd_ref._obj.value = 0xBEEF
        return 0

    def GetSecurityDescriptorControl(self, _sd, control_ref, _revision_ref):
        control_ref._obj.value = 0
        return 1

    def ConvertSidToStringSidW(self, _psid, out_ref):
        out_ref._obj.value = _USER
        return 1

    def ConvertStringSidToSidW(self, _sid, out_ref):
        out_ref._obj.value = 0x2000
        return 1

    def GetLengthSid(self, _psid):
        return 12

    def InitializeAcl(self, _pacl, _size, _revision):
        return 1

    def AddAccessAllowedAceEx(self, _pacl, _revision, flags, _mask, _psid):
        self.calls.append(("ace", flags))
        return 1

    def SetSecurityInfo(self, handle, _kind, info, _owner, _group, _dacl, _sacl):
        self.calls.append(("set", handle, info))
        return 0

    def LocalFree(self, _pointer):
        return None


_DIR = 0x10
_LINK = 0x400
_RC = 0x00020000
_RC_WD = 0x00020000 | 0x00040000


@pytest.mark.parametrize(
    ("attributes", "denied", "answer", "written"),
    [
        (_DIR, False, True, True),
        (_DIR, False, False, False),
        (_DIR, True, False, False),
        (_DIR, True, True, "refused"),
        (_DIR | _LINK, False, True, "unavailable"),
        (_DIR, False, True, "elsewhere"),
    ],
    ids=[
        "a directory, judged yes",
        "a directory, judged no",
        "read only, judged no",
        "read only, judged yes",
        "a link",
        "reached through a link above it",
    ],
)
def test_the_lock_reads_and_writes_through_one_handle(
    attributes: int,
    denied: bool,
    answer: bool,
    written: bool | str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeHandleDlls()
    aces = [(0, _OICI | _INHERITED, _FA, _AUTHENTICATED_USERS)]
    monkeypatch.setattr(windows_acl, "_load", lambda: (fake, fake))
    monkeypatch.setattr(windows_acl, "_dacl_entries", lambda *_a: aces)
    opened: list[tuple[str, int]] = []
    fds: list[int] = []
    stand_in = tmp_path / "stand-in"  # a file: Windows refuses os.open on a directory
    stand_in.touch()

    def open_directory(path: str, access: int) -> tuple[int, SimpleNamespace]:
        opened.append((path, access))
        if denied and access & 0x00040000:
            raise PermissionError(13, "Access is denied")
        fds.append(os.open(stand_in, os.O_RDONLY))
        return fds[-1], SimpleNamespace(st_file_attributes=attributes, st_dev=7, st_ino=42)

    monkeypatch.setattr(windows_acl, "_open_directory", open_directory)
    monkeypatch.setattr(windows_acl, "_os_handle", lambda fd: 9)
    finals: list[int] = []

    def final_path(fd: int) -> str:
        finals.append(fd)
        return "E:\\elsewhere\\work" if written == "elsewhere" else "D:\\work"

    # raising=False: run against a module without the check, the rows fail by assertion.
    monkeypatch.setattr(windows_acl, "_final_path", final_path, raising=False)
    closed: list[int] = []

    class _Os:  # the module's own os binding: other threads keep the real close
        def __getattr__(self, attr: str) -> object:
            return getattr(os, attr)

        def close(self, fd: int) -> None:
            closed.append(fd)
            os.close(fd)

    monkeypatch.setattr(windows_acl, "os", _Os())
    seen: list[windows_acl.DirectoryState] = []

    def judge(state: windows_acl.DirectoryState) -> bool:
        seen.append(state)
        return answer

    def lock() -> bool:
        return windows_acl.lock_directory_owner_only("D:\\work", sids=_OURS, judge=judge)

    if written in ("unavailable", "elsewhere"):
        with pytest.raises(windows_acl.AclUnavailable):
            lock()
        assert seen == []
    elif written == "refused":
        with pytest.raises(windows_acl.AclWriteFailed):
            lock()
    else:
        assert lock() == written
    if written not in ("unavailable", "elsewhere"):
        assert seen == [windows_acl.DirectoryState(_USER, 0, aces, "7:42", writable=not denied)]
    assert finals == ([] if written == "unavailable" else fds)  # the opened handle's path
    if written == "elsewhere":
        assert fake.calls == []  # neither read nor written
    assert opened == (
        [("D:\\work", _RC_WD), ("D:\\work", _RC)] if denied else [("D:\\work", _RC_WD)]
    )
    sets = [call for call in fake.calls if call[0] == "set"]
    assert sets == ([("set", 9, 0x80000004)] if written is True else [])
    assert [c[1] for c in fake.calls if c[0] == "ace"] == ([_OICI] * 4 if written is True else [])
    assert closed == fds  # the descriptor was closed, once


def test_an_extended_length_root_is_checked_in_its_plain_form_and_opened_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake = _FakeHandleDlls()
    aces = [(0, _OICI | _INHERITED, _FA, _AUTHENTICATED_USERS)]
    seen: list[str] = []  # the path each check and the open were given
    stand_in = tmp_path / "stand-in"  # a file: Windows refuses os.open on a directory
    stand_in.touch()
    fds: list[int] = []
    closed: list[int] = []

    def check(answer: bool) -> Callable[[Path], bool]:
        def answering(path: Path) -> bool:
            seen.append(os.fspath(path))
            return answer

        return answering

    def open_directory(path: Path, access: int) -> tuple[int, SimpleNamespace]:
        seen.append(os.fspath(path))
        fds.append(os.open(stand_in, os.O_RDONLY))
        return fds[-1], SimpleNamespace(st_file_attributes=_DIR, st_dev=7, st_ino=42)

    class _Os:  # the module's own os binding: other threads keep the real close
        def __getattr__(self, attr: str) -> object:
            return getattr(os, attr)

        def close(self, fd: int) -> None:
            closed.append(fd)
            os.close(fd)

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: _USER)
    monkeypatch.setattr(loader, "workspace_root", lambda: Path("\\\\?\\D:\\work"))
    monkeypatch.setattr(workspace_root_lock, "_under_profile", check(False), raising=False)
    monkeypatch.setattr(paths, "_is_unsafe_home", check(False))
    monkeypatch.setattr(paths, "data_home", lambda: tmp_path / "home")
    monkeypatch.setattr(windows_acl, "volume_is_local", check(True))
    monkeypatch.setattr(windows_acl, "_load", lambda: (fake, fake))
    monkeypatch.setattr(windows_acl, "_dacl_entries", lambda *_a: aces)
    monkeypatch.setattr(windows_acl, "_open_directory", open_directory)
    monkeypatch.setattr(windows_acl, "_os_handle", lambda fd: 9)
    monkeypatch.setattr(windows_acl, "_final_path", lambda fd: "D:\\work")
    monkeypatch.setattr(windows_acl, "os", _Os())
    caplog.set_level(logging.INFO, logger=workspace_root_lock.logger.name)

    workspace_root_lock.lock_workspace_root()

    # The profile check (by folder identity) and the open get it as given; the system-folder
    # and network checks get the plain form.
    assert seen == ["\\\\?\\D:\\work", "D:\\work", "D:\\work", "\\\\?\\D:\\work"]
    assert [call for call in fake.calls if call[0] == "set"] == [("set", 9, 0x80000004)]
    assert closed == fds
    records = list((tmp_path / "home" / "run" / "workspace-root-lock").iterdir())
    assert [r.read_text(encoding="utf-8") for r in records] == ["7:42 D:\\work"]
    assert [
        r
        for r in caplog.records
        if r.name == workspace_root_lock.logger.name
        and r.levelno >= logging.WARNING
        and "workspace root" in r.getMessage()  # the logger is shared with the config loader
    ] == []


@pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows access lists")
def test_the_real_lock_goes_through_the_handle_and_refuses_a_link(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "session").mkdir(parents=True)
    (root / "session" / "note.md").write_text("x", encoding="utf-8")
    user = platform_compat.current_user_sid()
    assert user
    sids = tuple(dict.fromkeys((_SYSTEM, "S-1-5-32-544", "S-1-3-4", user)))  # SYSTEM once

    states: list[windows_acl.DirectoryState] = []
    assert windows_acl.lock_directory_owner_only(
        root, sids=sids, judge=lambda state: states.append(state) is None
    )
    assert states[0].writable and states[0].owner in (user, "S-1-5-32-544")

    assert windows_acl.owner_only_dacl_matches(root, inherit=True, sids=sids)
    for child in (root / "session", root / "session" / "note.md"):
        _owner, aces = windows_acl.read_owner_and_dacl(child)
        assert aces and {sid for _t, _f, _m, sid in aces} == set(sids)
        assert all(flags & _INHERITED for _t, flags, _m, _s in aces)
    link = tmp_path / "link"
    make_dir_link(link, root)
    with pytest.raises(windows_acl.AclUnavailable):
        windows_acl.lock_directory_owner_only(link, sids=sids, judge=lambda _state: True)
    (tmp_path / "real" / "work").mkdir(parents=True)
    make_dir_link(tmp_path / "via", tmp_path / "real")  # a link above it: another final path
    with pytest.raises(windows_acl.AclUnavailable, match="not at this path"):
        windows_acl.lock_directory_owner_only(
            tmp_path / "via" / "work", sids=sids, judge=lambda _state: True
        )
