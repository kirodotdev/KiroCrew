"""On WSL a Windows 8.3 short name on a Windows profile path meets the floor as its long name.

DrvFs opens ``AWS~1`` as the ``.aws`` folder the profile lists, and Linux ``realpath``
keeps the short spelling. For the deny-side checks the resolver spells each such name as its
folder lists it, so both file-tool gates refuse a protected leaf whichever name on its path is
short, and a short name of an unprotected folder still passes. The allow-side checks keep the
spelling ``realpath`` gives. No Linux filesystem in CI opens a name its folder does not list,
so ``os.lstat`` and ``os.readlink`` stand in for DrvFs here: they open each short name in
``_SHORT`` as its long name, while the folder listings stay the real ones.
"""

from __future__ import annotations

import contextlib
import os
import platform
import sys
import weakref
from pathlib import Path

import pytest

from kiro_crew import hooks, sandbox_probe, security
from kiro_crew.security import paths as security_paths

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="WSL paths are POSIX")

#: Each short name DrvFs would open, and the long name its folder lists.
_SHORT = {
    "ALICES~1": "AliceSmith",
    "AWS~1": ".aws",
    "SSH~1": ".ssh",
    "KIRO~1": ".kiro",
    "LOCAL_~1": ".local_secret",
    "DOCUME~1": "Documents",
}


def _drvfs_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A WSL users folder with a profile whose name is longer than eight characters."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    users = tmp_path / "Users"
    profile = users / "AliceSmith"
    for leaf in (".aws/credentials", ".ssh/id_ed25519", ".kiro/crew/.local_secret"):
        (profile / leaf).parent.mkdir(parents=True, exist_ok=True)
        (profile / leaf).write_text("", encoding="utf-8")
    (profile / "Documents").mkdir()
    (profile / "Documents" / "notes.txt").write_text("", encoding="utf-8")

    def drvfs(real):  # type: ignore[no-untyped-def]
        def opened(path, *args, **kwargs):  # type: ignore[no-untyped-def]
            if isinstance(path, str) and path.startswith(str(users)):
                path = "/".join(_SHORT.get(name, name) for name in path.split("/"))
            return real(path, *args, **kwargs)

        return opened

    monkeypatch.setattr(os, "lstat", drvfs(os.lstat))
    monkeypatch.setattr(os, "readlink", drvfs(os.readlink))  # realpath reads a link as reached
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    # Through the facade, which reaches the owner that holds the name.
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", str(users), raising=False)
    # In this process, where the stand-in reaches; the child runs the same spelling.
    monkeypatch.setattr(
        security_paths, "_resolved_spellings", security_paths._resolved_spellings_inline
    )
    security._home_targets_cache.clear()
    return profile


@pytest.mark.parametrize(
    "spelled",
    [
        "AliceSmith/AWS~1/credentials",
        "AliceSmith/SSH~1/id_ed25519",
        "AliceSmith/KIRO~1/crew/.env",  # a leaf that does not exist yet, below a short folder
        "AliceSmith/.kiro/crew/LOCAL_~1",
        "ALICES~1/.aws/credentials",
        "ALICES~1/AWS~1/credentials",
    ],
)
def test_a_short_name_on_a_protected_profile_path_is_refused_as_its_long_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spelled: str
) -> None:
    profile = _drvfs_profile(monkeypatch, tmp_path)
    path = str(profile.parent / spelled)
    assert security.sensitive_path_refusal(path) is not None
    assert security.is_sensitive_write_path(path) is True
    # A short name of an unprotected folder in the same profile still passes.
    for open_path in ("ALICES~1/DOCUME~1/notes.txt", "AliceSmith/DOCUME~1/notes.txt"):
        assert security.sensitive_path_refusal(str(profile.parent / open_path)) is None
        assert security.is_sensitive_write_path(str(profile.parent / open_path)) is False


@pytest.mark.parametrize(
    "spelled", ["AliceSmith/AWS~1/credentials", "ALICES~1/.kiro/crew/LOCAL_~1"]
)
def test_a_caller_canonical_short_spelling_is_refused_as_its_long_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spelled: str
) -> None:
    """A reader that canonicalises the path itself gets the spelling its realpath kept."""
    profile = _drvfs_profile(monkeypatch, tmp_path)
    path = str(profile.parent / spelled)
    assert os.path.realpath(path, strict=True) == path  # realpath keeps the short name
    assert hooks.validate_file_path(path) is None
    assert security.is_sensitive_resolved_path(path) is True
    open_path = str(profile.parent / "ALICES~1/DOCUME~1/notes.txt")
    assert hooks.validate_file_path(open_path) == open_path
    assert security.is_sensitive_resolved_path(open_path) is False


@pytest.mark.parametrize("spelled", ["AliceSmith/AWS~1/credentials", "ALICES~1/.aws/credentials"])
def test_a_link_reached_through_a_short_name_is_refused_as_its_long_spelling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spelled: str
) -> None:
    """A link in a protected folder resolves out of it, so the path as given, spelled long,
    is matched, as the long spelling of the same path is."""
    from kiro_crew.security import _child_realpath

    profile = _drvfs_profile(monkeypatch, tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("", encoding="utf-8")
    link = profile / ".aws" / "credentials"
    link.unlink()
    link.symlink_to(outside)
    path, long = str(profile.parent / spelled), str(link)
    assert os.path.realpath(path) == str(outside)
    assert security.is_sensitive_write_path(str(outside)) is False
    assert security.is_sensitive_write_path(long) is True
    assert security.is_sensitive_write_path(path) is True
    assert security.sensitive_path_refusal(path) is not None
    assert os.fsencode(long) in _child_realpath.long_name_spellings(os.fsencode(path))


def test_a_listed_entry_that_cannot_be_read_is_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An entry gone between the listing and its lstat does not stop the lookup."""
    from kiro_crew.security._child_realpath import long_name_spelling

    profile = _drvfs_profile(monkeypatch, tmp_path)

    class _Gone:
        name = "aws-gone"  # named like the short name, so it is read before ``.aws``

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            raise FileNotFoundError("gone")

    real_scandir = os.scandir

    @contextlib.contextmanager
    def listing_with_a_gone_entry(folder):  # type: ignore[no-untyped-def]
        with real_scandir(folder) as entries:
            yield iter([_Gone(), *entries])

    with monkeypatch.context() as listing:  # tmp_path's own cleanup lists folders too
        listing.setattr(os, "scandir", listing_with_a_gone_entry)
        spelled = long_name_spelling(str(profile / "AWS~1/credentials"))
    assert spelled == str(profile / ".aws/credentials")


def test_the_lookup_reads_likely_entries_first_and_holds_no_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Entries named like the short name are read first, from listings read one entry at a time."""
    from kiro_crew.security._child_realpath import long_name_spelling

    profile = _drvfs_profile(monkeypatch, tmp_path)
    reads: list[tuple[str, int]] = []

    class _Entry:
        def __init__(self, folder: str, name: str) -> None:
            self.path, self.name = os.path.join(folder, name), name
            alive.add(self)

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            reads.append((self.name, len(alive)))
            return os.lstat(self.path)

    alive: weakref.WeakSet[_Entry] = weakref.WeakSet()

    @contextlib.contextmanager
    def streamed(folder):  # type: ignore[no-untyped-def]
        names = [f"filler{i}" for i in range(50)] + os.listdir(folder)
        yield (_Entry(folder, name) for name in names)

    with monkeypatch.context() as listing:  # tmp_path's own cleanup lists folders too
        listing.setattr(os, "scandir", streamed)
        spelled = long_name_spelling(str(profile / "AWS~1/credentials"))
    assert spelled == str(profile / ".aws/credentials")
    assert all(held <= 2 for _, held in reads), reads  # no listing kept
    assert [name for name, _ in reads] == [".aws"]  # only the entry named like the short name


def test_the_allow_side_checks_keep_the_spelling_realpath_gives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A short-spelled grant and work dir are judged as ``realpath`` spells them, as off WSL."""
    from kiro_crew.apps import agent_turn_unattended

    profile = _drvfs_profile(monkeypatch, tmp_path)
    target = str(profile / "DOCUME~1" / "notes.txt")
    grant = [f"{profile.parent}/*/DOCUME~1/**"]
    assert hooks._write_target_uncovered(target, grant, str(profile)) is None
    work = str(profile / "DOCUME~1")
    assert agent_turn_unattended._real_forms(work) == {os.path.realpath(work)}


@pytest.mark.parametrize("wsl", [True, False])
def test_the_child_spells_short_names_on_wsl_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wsl: bool
) -> None:
    # Imported here, so the file still collects where the op does not exist.
    from kiro_crew.subprocess_pool import OP_LONG_NAME_SPELLINGS, OP_REALPATH_SPELLINGS

    ops: list[int] = []
    real_request = security_paths._child_request

    def recording_request(op: int, payload: bytes) -> bytes | None:
        ops.append(op)
        return real_request(op, payload)

    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: wsl)
    monkeypatch.setattr(
        security_paths, "_WSL_WINDOWS_USERS", str(tmp_path / "Users"), raising=False
    )
    monkeypatch.setattr(security_paths, "_child_request", recording_request)
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(str(tmp_path / "notes.txt")) is None
    expected = OP_LONG_NAME_SPELLINGS if wsl else OP_REALPATH_SPELLINGS
    assert expected in ops
    assert ({OP_LONG_NAME_SPELLINGS, OP_REALPATH_SPELLINGS} - {expected}).isdisjoint(ops)


@pytest.mark.parametrize(
    ("name", "shaped"),
    [
        ("AWS~1", True),
        ("ALICES~1", True),
        ("ALICE~10", True),
        ("CONFIG~1.JSO", True),
        ("TE021F~1.PDF", True),
        ("notes.txt.~1~", False),  # an Emacs numbered backup
        ("rules_cc~0.0.9", False),
        ("LONGNAME~1", False),  # a base longer than eight
        ("REPORT~1.HTML", False),  # an extension longer than three
        ("~1", False),
        (".aws", False),
    ],
)
def test_only_a_name_shaped_like_an_8dot3_short_name_is_looked_up(name: str, shaped: bool) -> None:
    from kiro_crew.security._child_realpath import has_short_name

    assert has_short_name(f"/mnt/c/Users/{name}/x") is shaped


@pytest.mark.parametrize(
    ("long_names", "name"), [(True, "AWS~1"), (True, ".aws"), (False, "AWS~1")]
)
def test_a_folder_call_at_the_deadline_takes_the_load_arm_in_every_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, long_names: bool, name: str
) -> None:
    """A child killed in a folder listing takes the load arm in every request, as any call
    outside the stat table does."""
    from kiro_crew.security.paths_resolver import StallCause
    from kiro_crew.subprocess_pool import SubprocessPoolTimeout

    getdents64 = {"x86_64": b"217", "aarch64": b"61"}.get(platform.machine())
    if getdents64 is None:
        pytest.skip(f"no syscall numbers mapped for {platform.machine()}")

    def killed_in_a_folder_listing(expanded: str, **_kwargs: bool) -> set[str]:
        raise SubprocessPoolTimeout("killed at its deadline", child_syscall=getdents64)

    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    monkeypatch.setattr(security_paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_resolved_spellings", killed_in_a_folder_listing)
    path = str(tmp_path / name / "credentials")
    with pytest.raises(security.PathResolutionStalled) as stalled:
        security_paths._resolved_forms_bounded(path, long_names=long_names)
    assert security_paths._stall_prefix(path) not in security_paths._path_resolve_degraded
    assert stalled.value.cause == StallCause.UNDER_LOAD
