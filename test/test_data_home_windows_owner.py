"""The gateway start on a Windows data home folder another account owns.

Not under the POSIX-only skip of ``test_data_home_owner.py``: the owner read is
stubbed, so it runs on every CI platform.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import data_home_owner

_REMEDY = (
    "Move your data to a new folder your own account created, copying only files you "
    "trust, then start again.\n"
)


class _Security:
    """The fields of ``windows_acl.ComponentSecurity`` the refusal reads."""

    def __init__(self, owner_sid: str, null_dacl: bool, name: str) -> None:
        self.owner_sid = owner_sid
        self.owner_name = name
        self.null_dacl = null_dacl


def _windows_home(
    monkeypatch, tmp_path, leaf, owner, local, null_dacl=False, me="S-1-5-21-ME", name="HOST\\other"
):
    """Point the data home at *leaf* under *tmp_path* and stub the Windows owner read."""
    from kiro_crew import platform_compat, windows_acl

    def _describe(path: Path) -> _Security:
        if owner is None:
            raise windows_acl.AclUnavailable("cannot read the security descriptor (error 5)")
        return _Security(owner, null_dacl, name)

    home = tmp_path.joinpath(*leaf)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "profile"))
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(data_home_owner, "IS_WINDOWS", True, raising=False)
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: me)
    monkeypatch.setattr(windows_acl, "describe", _describe)
    monkeypatch.setattr(windows_acl, "volume_is_local", lambda path: local)
    return home


@pytest.mark.parametrize(
    ("leaf", "owner", "local", "null_dacl", "me", "refusal"),
    [
        (("relocated",), "S-1-5-21-OTHER", True, False, "S-1-5-21-ME", "unnamed account"),
        (("relocated",), "S-1-5-21-OTHER", True, False, "S-1-5-21-ME", "another account"),
        (("relocated",), "S-1-5-21-OTHER", True, True, "S-1-5-21-ME", "another account"),
        (("relocated",), "S-1-5-21-ME", True, False, None, "another account"),
        (("relocated",), None, True, False, "S-1-5-21-ME", "unreadable"),
        (("relocated",), "S-1-5-21-ME", True, False, "S-1-5-21-ME", ""),
        (("relocated",), "S-1-5-32-544", True, False, "S-1-5-21-ME", ""),
        (("relocated",), "S-1-1-0", True, True, "S-1-5-21-ME", ""),
        (("relocated",), "S-1-5-21-OTHER", False, False, "S-1-5-21-ME", ""),
        (("profile", ".kiro", "crew"), "S-1-5-21-OTHER", True, False, "S-1-5-21-ME", ""),
    ],
    ids=[
        "account without a name",
        "another account",
        "another account, no DACL",
        "own SID unreadable",
        "owner unreadable",
        "this account",
        "made elevated",
        "FAT or exFAT",
        "network share",
        "default home",
    ],
)
def test_the_gateway_refuses_a_home_another_account_owns(
    monkeypatch, capsys, tmp_path, leaf, owner, local, null_dacl, me, refusal
):
    from kiro_crew import cli

    name = "<unresolved>" if refusal == "unnamed account" else "HOST\\other"
    home = _windows_home(monkeypatch, tmp_path, leaf, owner, local, null_dacl, me, name)
    if not refusal:
        cli._refuse_unpersistable_data_home()
        assert capsys.readouterr().err == ""
        return
    with pytest.raises(SystemExit) as excinfo:
        cli._refuse_unpersistable_data_home()
    assert excinfo.value.code == 1
    reason = {
        "another account": "the folder belongs to another account (HOST\\other)",
        "unnamed account": "the folder belongs to another account (S-1-5-21-OTHER)",
        "unreadable": "this account can't read who owns the folder",
    }[refusal]
    assert capsys.readouterr().err == (
        f"❌ Kiro Crew will not start on {home.resolve()}: {reason}. {_REMEDY}"
    )


def test_the_refusal_stops_the_start_before_a_live_target_reexec(monkeypatch, capsys, tmp_path):
    from kiro_crew import cli

    home = _windows_home(monkeypatch, tmp_path, ("relocated",), "S-1-5-21-OTHER", True)
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: cls("/kc-no-markers/cwd")))
    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "gateway"])
    monkeypatch.setattr(
        cli.platform_compat, "limit_malloc_arenas", cli.platform_compat.MallocArenaCap
    )
    monkeypatch.setattr(cli, "maybe_reexec", lambda argv: pytest.fail("reached maybe_reexec"))
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert f"❌ Kiro Crew will not start on {home.resolve()}: the folder belongs to " in err
    assert "Traceback" not in err


# ── trust-root files already in the home ─────────────────────────────────────

_ME = "S-1-5-21-ME"
_OWNER_RIGHTS = "S-1-3-4"
_ALL = 0x1F01FF
#: What a file created inside the locked home carries: the folder's two grants, inherited.
_INHERITED_CLEAN = [(0, 0x10, _ALL, _OWNER_RIGHTS), (0, 0x10, _ALL, _ME)]
_EXPLICIT = [(0, 0, _ALL, "S-1-5-11"), *_INHERITED_CLEAN]


@pytest.mark.parametrize(
    ("aces", "clean"),
    [
        (_INHERITED_CLEAN, True),
        ([(0, 0, _ALL, _OWNER_RIGHTS), (0, 0, _ALL, _ME)], True),
        ([(1, 0, _ALL, "S-1-5-11"), *_INHERITED_CLEAN], True),
        (_EXPLICIT, False),
        ([*_INHERITED_CLEAN, (0, 0x10, 0x1200A9, "S-1-5-32-545")], False),
        ([*_INHERITED_CLEAN, (0, 0x0B, _ALL, "S-1-5-21-OTHER")], False),
        ([*_INHERITED_CLEAN, (9, 0, _ALL, "")], False),
    ],
    ids=[
        "inherited from the locked folder",
        "already locked",
        "a deny entry",
        "an explicit grant to Authenticated Users",
        "an inherited read grant to Users",
        "an inherit-only grant",
        "an entry type that is not read",
    ],
)
def test_a_trust_root_list_is_clean_only_when_it_grants_no_one_else(aces, clean):
    from kiro_crew import windows_acl

    assert windows_acl.dacl_grants_only(aces, (_OWNER_RIGHTS, _ME)) is clean


def _trust_root_home(monkeypatch, tmp_path, entries, home=None):
    """A home holding *entries*, with the Windows descriptor reads stubbed.

    *entries* maps a relative path (a trailing ``/`` makes a folder) to
    ``(owner_sid, aces, owner_name)``, where ``aces`` ``None`` is a NULL DACL, or to
    ``None`` for a descriptor this account cannot read. Returns the home and the
    list of the entries whose descriptor was read.
    """
    from kiro_crew import platform_compat, windows_acl

    home = home or tmp_path / "relocated"
    reads = {}
    for rel, value in entries.items():
        path = home / rel.rstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith("/"):
            path.mkdir()
        else:
            path.write_text("{}", encoding="utf-8")
        reads[path.resolve()] = value
    seen: list[str] = []

    def _entry(path):
        seen.append(Path(path).resolve().relative_to(home.resolve()).as_posix())
        value = reads[Path(path).resolve()]
        if value is None:
            raise windows_acl.AclUnavailable("cannot read the security descriptor (error 5)")
        return value

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "profile"))
    monkeypatch.setattr(data_home_owner, "IS_WINDOWS", True, raising=False)
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: _ME)
    monkeypatch.setattr(windows_acl, "read_owner_and_dacl", lambda path: _entry(path)[:2])
    monkeypatch.setattr(
        windows_acl,
        "describe",
        lambda path: (lambda e: _Security(e[0], e[1] is None, e[2]))(_entry(path)),
    )
    monkeypatch.setattr(windows_acl, "volume_is_local", lambda path: True)
    return home, seen


_LAYOUT = {
    "security_policy.json": (_ME, _EXPLICIT, "HOST\\me"),
    "denied_commands.json": (_ME, _INHERITED_CLEAN, "HOST\\me"),
    "config.json": (_ME, None, "HOST\\me"),
    "computer_use.json": ("S-1-5-32-544", _EXPLICIT, "BUILTIN\\Administrators"),
    "app_admission.json": ("S-1-5-18", _EXPLICIT, "NT AUTHORITY\\SYSTEM"),
    "admission_policy.json": ("S-1-5-21-B", _EXPLICIT, "HOST\\b"),
    "mcp.json": None,
    "profiles/": (_ME, _EXPLICIT, "HOST\\me"),
    "profiles/x.json": ("S-1-5-21-B", _INHERITED_CLEAN, "HOST\\b"),
    "profiles/y.json": (_ME, _EXPLICIT, "HOST\\me"),
    "profiles/z.json": (_ME, _INHERITED_CLEAN, "HOST\\me"),
}


def test_a_start_relocks_only_the_trust_root_entries_this_account_owns_that_grant_others(
    monkeypatch, tmp_path
):
    from kiro_crew import platform_compat

    layout = {**_LAYOUT, "notes.json": (_ME, _EXPLICIT, "HOST\\me"), "subagents/a.json": None}
    home, seen = _trust_root_home(monkeypatch, tmp_path, layout)
    written: list[str] = []
    monkeypatch.setattr(
        platform_compat, "restrict_to_owner", lambda p: written.append(f"file {p.name}")
    )
    monkeypatch.setattr(
        platform_compat, "restrict_dir_to_owner", lambda p: written.append(f"dir {p.name}")
    )

    data_home_owner.repair_trust_root_acls(home)

    assert written == [
        "file security_policy.json",
        "dir profiles",
        "file y.json",
        "file config.json",
    ]
    assert "notes.json" not in seen and "subagents/a.json" not in seen


def test_the_gateway_log_names_the_trust_root_files_another_account_owns(
    monkeypatch, caplog, tmp_path
):
    import logging

    home, _seen = _trust_root_home(monkeypatch, tmp_path, _LAYOUT)
    with caplog.at_level(logging.WARNING, logger=data_home_owner.__name__):
        data_home_owner.warn_if_data_home_not_owned(home)

    theirs = "it belongs to another account (HOST\\b), which can change it"
    real = home.resolve()
    assert [r.getMessage() for r in caplog.records if r.name == data_home_owner.__name__] == [
        f"Kiro Crew reads {path} as your own setting, but {reason}. {_REMEDY.strip()}"
        for path, reason in (
            (real / "admission_policy.json", theirs),
            (real / "profiles" / "x.json", theirs),
            (real / "mcp.json", "this account can't read who owns it"),
        )
    ]


@pytest.mark.parametrize("where", ["default home", "network share"])
def test_the_trust_root_report_skips_the_homes_the_folder_refusal_skips(
    monkeypatch, tmp_path, where
):
    from kiro_crew import windows_acl

    default = tmp_path / "profile" / ".kiro" / "crew"
    home, seen = _trust_root_home(
        monkeypatch, tmp_path, _LAYOUT, home=default if where == "default home" else None
    )
    if where == "network share":
        monkeypatch.setattr(windows_acl, "volume_is_local", lambda path: False)
    assert data_home_owner.foreign_trust_roots(home) == []
    assert seen == []


def test_doctor_warns_about_a_trust_root_file_another_account_owns(monkeypatch, capsys, tmp_path):
    from kiro_crew import cli_doctor, platform_compat
    from kiro_crew.doctor_checks import install

    home, _seen = _trust_root_home(
        monkeypatch, tmp_path, {"admission_policy.json": ("S-1-5-21-B", _EXPLICIT, "HOST\\b")}
    )
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(cli_doctor, "config_dir", lambda: home)
    issues: list[str] = []
    install._doctor_data_home_owner(issues)

    out = capsys.readouterr().out
    named = (
        f"               {home.resolve() / 'admission_policy.json'}: it belongs to another "
        "account (HOST\\b), which can change it\n"
    )
    assert out.startswith(
        "  owner:       ✅ this account can open its files\n"
        "  owner:       ⚠️  Kiro Crew reads these files as your own settings, but:\n" + named
    )
    assert " ".join(out[out.index(named) + len(named) :].split()) == _REMEDY.strip()
    assert issues == []


@pytest.mark.skipif(sys.platform != "win32", reason="needs a real Windows access list")
def test_a_start_relocks_a_policy_file_that_was_there_first_and_rewrites_nothing_after(
    monkeypatch, tmp_path
):
    from unittest import mock

    from kiro_crew import platform_compat, platform_owner_compat, windows_acl
    from kiro_crew.config import paths

    def icacls(path, *args):
        subprocess.run(["icacls", str(path), *args], check=True, capture_output=True)

    written: list[str] = []

    def real_lock(inherit):
        def lock(path):
            written.append(str(path))
            platform_owner_compat._apply_owner_only_dacl(path, inherit=inherit)

        return lock

    me = platform_compat.current_user_sid()
    home = tmp_path / "relocated"
    home.mkdir()
    policy = home / "security_policy.json"
    policy.write_text("{}", encoding="utf-8")
    # An elevated runner's new files are owned by Administrators; these are this account's.
    icacls(policy, "/setowner", f"*{me}")
    icacls(policy, "/grant", "*S-1-5-11:F")
    monkeypatch.setattr(paths, "config_dir", lambda: home)
    denied = home / "denied_commands.json"
    # conftest no-ops the lockdown on Windows; this test needs the real access lists.
    with (
        mock.patch.object(platform_owner_compat, "restrict_to_owner", real_lock(False)),
        mock.patch.object(platform_owner_compat, "restrict_dir_to_owner", real_lock(True)),
    ):
        paths.ensure_data_home()

        assert str(policy) in written
        assert windows_acl.read_owner_and_dacl(policy)[0] == me
        assert {sid for *_, sid in windows_acl.read_owner_and_dacl(policy)[1]} == {"S-1-3-4", me}
        denied.write_text("{}", encoding="utf-8")
        icacls(denied, "/setowner", f"*{me}")
        before = [windows_acl.read_carried_dacl(path) for path in (policy, denied)]
        written.clear()
        paths.ensure_data_home()

    assert str(policy) not in written and str(denied) not in written
    assert [windows_acl.read_carried_dacl(path) for path in (policy, denied)] == before


@pytest.mark.parametrize(
    ("me", "locked", "fix"),
    [
        (
            "S-1-5-21-ME",
            True,
            "run this once in a terminal opened as administrator, then start again:\n"
            '   icacls "{folder}" /grant "*S-1-5-21-ME:(OI)(CI)F" /T',
        ),
        (
            None,
            True,
            "give your account full control of it from a terminal opened as administrator, "
            "then start again.",
        ),
        ("S-1-5-21-ME", False, ""),
    ],
    ids=["named account", "own SID unreadable", "folder this account can open"],
)
def test_the_gateway_refuses_a_cron_store_folder_this_account_cannot_open(
    monkeypatch, capsys, tmp_path, me, locked, fix
):
    """A run as administrator of an earlier version made the folder with no entry for
    this account: the start stops at once, naming it and the fix, before any cron read."""
    from kiro_crew import cli

    home = _windows_home(
        monkeypatch, tmp_path, ("profile", ".kiro", "crew"), "S-1-5-21-ME", True, me=me
    )
    folder = home.resolve() / "cron-store"
    folder.mkdir(parents=True)
    real_scandir = os.scandir

    # os.scandir is patched process-wide, and tmp_path's own teardown lists folders by file
    # descriptor before this patch is undone: deny only this one folder by its path.
    def _scandir(path):
        if locked and path == folder:
            raise PermissionError(13, "Access is denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(data_home_owner.os, "scandir", _scandir)
    if not fix:
        cli._refuse_unpersistable_data_home()
        assert capsys.readouterr().err == ""
        return
    with pytest.raises(SystemExit) as excinfo:
        cli._refuse_unpersistable_data_home()
    assert excinfo.value.code == 1
    assert capsys.readouterr().err == (
        f"❌ Kiro Crew will not start on {home.resolve()}: this account can't open {folder}, "
        f"which a run as administrator of an earlier version made. To fix it, "
        f"{fix.format(folder=folder)}\n"
    )
