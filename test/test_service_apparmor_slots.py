"""Two accounts on one computer each keep their own AppArmor profile.

An account that finds the plain profile name taken by another account's program gets the
name with its uid, and never writes to or removes the other one's file.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from service_helpers import durable_dir_fixture  # noqa: F401 -- fixture found by name

from kiro_crew.service import apparmor as aa

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX path semantics; the feature is Linux-only"
)

_OTHERS = "/home/other/Apps/kirocrew.AppImage"


@pytest.fixture
def etc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty ``/etc/apparmor.d``, and :data:`_OTHERS` in a home closed to this account."""
    monkeypatch.setattr(aa, "PROFILE_PATH", tmp_path / aa.PROFILE_NAME)
    monkeypatch.setattr(aa, "LAUNCHER_PROFILE_PATH", tmp_path / aa.LAUNCHER_PROFILE_NAME)
    real = os.stat

    def stat(path, *a, **k):
        if str(path).startswith("/home/other/"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **k)

    monkeypatch.setattr(aa.os, "stat", stat)
    return tmp_path


@pytest.fixture
def mine(tmp_path: Path) -> Path:
    app = tmp_path / "mine" / "crew-venv-1" / "bin" / "kirocrew"
    app.parent.mkdir(parents=True)
    app.write_text("#!/bin/sh\n", encoding="utf-8")
    return app


def test_the_first_account_gets_the_plain_name(etc: Path, mine: Path) -> None:
    assert aa.service_profile(mine) == (aa.PROFILE_PATH, aa.PROFILE_NAME)
    assert aa.launcher_profile(mine) == (aa.LAUNCHER_PROFILE_PATH, aa.LAUNCHER_PROFILE_NAME)


@pytest.mark.parametrize("glob", [False, True], ids=["exact", "every-version"])
def test_a_reinstall_keeps_the_accounts_own_plain_name(etc: Path, mine: Path, glob: bool) -> None:
    attached = str(mine).replace("crew-venv-1", "crew-venv{,-*}") if glob else str(mine)
    aa.PROFILE_PATH.write_text(aa.render_profile(None, attached), encoding="utf-8")
    assert aa.service_profile(mine) == (aa.PROFILE_PATH, aa.PROFILE_NAME)


def test_a_name_another_account_holds_is_left_to_it(etc: Path, mine: Path) -> None:
    aa.PROFILE_PATH.write_text(aa.render_profile(None, _OTHERS), encoding="utf-8")
    name = f"{aa.PROFILE_NAME}-{mine.stat().st_uid}"
    assert aa.service_profile(mine) == (etc / name, name)
    # It keeps that one after the other account's is gone.
    (etc / name).write_text(aa.render_profile(None, mine, name), encoding="utf-8")
    aa.PROFILE_PATH.unlink()
    assert aa.service_profile(mine) == (etc / name, name)
    assert aa.installed_attachment(etc / name, name) == str(mine)


def test_the_name_of_an_app_that_is_gone_is_free(etc: Path, mine: Path) -> None:
    gone = etc / "gone" / "kirocrew.AppImage"
    aa.LAUNCHER_PROFILE_PATH.write_text(aa.render_launcher_profile(None, gone), encoding="utf-8")
    assert aa.launcher_profile(mine)[0] == aa.LAUNCHER_PROFILE_PATH


def test_a_program_of_another_uid_takes_a_name_of_its_own(etc: Path, mine: Path) -> None:
    from kiro_crew.service import apparmor_slots as slots

    uid = mine.stat().st_uid
    owned = slots.own_profile(aa.PROFILE_PATH, aa.PROFILE_NAME, str(mine), uid + 1)
    assert owned[1] == f"{aa.PROFILE_NAME}-{uid + 1}"


def test_removing_a_profile_leaves_another_accounts(
    etc: Path, mine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(aa, "parser_path", lambda: None)
    monkeypatch.setattr(aa.os, "getuid", lambda: mine.stat().st_uid or 1000)
    aa.PROFILE_PATH.write_text(aa.render_profile(None, _OTHERS), encoding="utf-8")
    aa.LAUNCHER_PROFILE_PATH.write_text(
        aa.render_launcher_profile(None, Path(_OTHERS)), encoding="utf-8"
    )
    ran: list[tuple[str, ...]] = []
    aa.uninstall(lambda *argv: ran.append(argv), str(mine))
    aa.uninstall_launcher(lambda *argv: ran.append(argv))
    assert ran == []


@pytest.mark.usefixtures("etc")
def test_an_install_writes_loads_and_checks_the_accounts_own_profile(
    monkeypatch: pytest.MonkeyPatch, durable_dir: Path
) -> None:
    app = durable_dir / "kirocrew.AppImage"
    app.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
    monkeypatch.setattr(aa, "parser_path", lambda: "/sbin/apparmor_parser")
    monkeypatch.setattr(aa, "validate", lambda _p, _t: (True, ""))
    monkeypatch.setattr(aa, "validate_exec_path", lambda _p, **_k: (app, ""))
    checked: list[str] = []
    monkeypatch.setattr(
        aa, "verify_enforcement", lambda _c, _u, _g, name: checked.append(name) or (True, None)
    )
    others = aa.render_launcher_profile(None, Path(_OTHERS))
    aa.LAUNCHER_PROFILE_PATH.write_text(others, encoding="utf-8")
    loaded: list[tuple[str, ...]] = []

    outcome = aa.install_launcher(
        lambda text, dest: dest.write_text(text, encoding="utf-8"),
        lambda *argv: loaded.append(argv),
        None,
        1,
        1,
        str(app),
    )

    name = f"{aa.LAUNCHER_PROFILE_NAME}-{app.stat().st_uid}"
    own = aa.LAUNCHER_PROFILE_PATH.with_name(name)
    assert outcome.ok and checked == [name] and loaded[0][-1] == str(own)
    assert aa.installed_attachment(own, name) == str(app)
    assert aa.LAUNCHER_PROFILE_PATH.read_text(encoding="utf-8") == others
    # The profile an account wrote before is no conflict with its next install.
    assert aa.conflicting_attachment(app) is None
