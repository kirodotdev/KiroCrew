"""The gateway start on a Windows data home folder another account owns.

Not under the POSIX-only skip of ``test_data_home_owner.py``: the owner read is
stubbed, so it runs on every CI platform.
"""

from __future__ import annotations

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
