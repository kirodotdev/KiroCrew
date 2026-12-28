"""``service install`` keeps a hand-written AppArmor profile with a name of its own.

Beside Kiro Crew's own profile for the same launcher the kernel applies neither, so
the service runs unconfined and every chat is refused (``host_sandbox_unavailable``).
A profile named by the path alone wins over Kiro Crew's, so Kiro Crew's is still
written beside it. Every case drives ``install`` with the profile directory in a temp
dir; nothing is loaded.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from kiro_crew.service import apparmor as aa

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the service profile is Linux-only")

_EXEC = "/opt/kirocrew-venv/bin/kirocrew"


@pytest.fixture
def profiles(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(aa, "should_install", lambda: (True, "restricted"))
    monkeypatch.setattr(aa, "parser_path", lambda: "/usr/sbin/apparmor_parser")
    monkeypatch.setattr(aa, "parser_version", lambda _p: (5, 0))
    monkeypatch.setattr(aa, "detect_abi", lambda: "4.0")
    monkeypatch.setattr(aa, "validate", lambda _p, _t: (True, ""))
    monkeypatch.setattr(aa, "verify_enforcement", lambda _c, _u, _g: (True, None))
    monkeypatch.setattr(aa, "validate_exec_path", lambda raw, expected_uid=None: (Path(raw), ""))
    monkeypatch.setattr(aa, "service_attachment", lambda r, expected_uid=None: "/opt/crew-venv*")
    monkeypatch.setattr(aa, "LAUNCHER_PROFILE_PATH", tmp_path / aa.LAUNCHER_PROFILE_NAME)
    monkeypatch.setattr(aa, "PROFILE_PATH", tmp_path / aa.PROFILE_NAME)
    return tmp_path


def _install():
    writes: list[str] = []
    runs: list[tuple[str, ...]] = []
    outcome = aa.install(
        lambda text, dest: writes.append(str(dest)),
        lambda *argv: runs.append(argv),
        lambda *_a: (0, ""),
        1000,
        1000,
        _EXEC,
    )
    return outcome, writes, runs


@pytest.mark.parametrize(
    "head",
    [
        f'profile my-crew "{_EXEC}" flags=(unconfined) {{',
        f"profile my-crew {_EXEC} {{",
        f"profile my-crew\n{_EXEC} {{",
        f'profile\nmy-crew\n"{_EXEC}" {{',
        f"include <tunables/global>\nprofile my-crew {_EXEC} {{",
        f"profile my-crew {_EXEC} flags=(attach_disconnected,unconfined) {{",
        f'profile my-crew "{_EXEC}" flags=(complain, attach_disconnected) {{',
    ],
)
def test_a_named_hand_written_profile_is_left_in_charge(profiles, head) -> None:
    (profiles / "my-crew").write_text(f"{head}\n  userns,\n}}\n", encoding="utf-8")

    outcome, writes, runs = _install()

    assert writes == [] and runs == []
    assert outcome.ok is False
    assert str(profiles / "my-crew") in outcome.message
    assert "enforcement is confirmed" not in outcome.message


def test_ours_left_beside_a_named_one_is_removed(profiles) -> None:
    """The reporter's host: an earlier install wrote ours beside the hand-written one."""
    (profiles / "my-crew").write_text(f'profile my-crew "{_EXEC}" {{\n}}\n', encoding="utf-8")
    aa.PROFILE_PATH.write_text("profile kirocrew-userns /opt/crew-venv* {}\n", encoding="utf-8")

    outcome, writes, runs = _install()

    assert writes == []
    assert ("/usr/sbin/apparmor_parser", "-R", str(aa.PROFILE_PATH)) in runs
    assert ("rm", "-f", str(aa.PROFILE_PATH)) in runs
    assert outcome.changed is True and outcome.ok is False
    assert "enforcement is confirmed" not in outcome.message


def test_ours_is_still_written_beside_one_named_by_the_path(profiles) -> None:
    """A guard: a profile named by the path alone wins over ours, as on main."""
    (profiles / "local").write_text(f"{_EXEC} flags=(unconfined) {{\n}}\n", encoding="utf-8")

    outcome, writes, _runs = _install()

    assert writes == [str(aa.PROFILE_PATH)]
    assert outcome.ok is True and "enforcement is confirmed" in outcome.message


def test_with_no_other_profile_the_install_is_as_on_main(profiles) -> None:
    """A guard."""
    outcome, writes, _runs = _install()

    assert writes == [str(aa.PROFILE_PATH)]
    assert outcome.ok is True and "enforcement is confirmed" in outcome.message


def test_a_named_head_whose_body_opens_on_its_line_is_found(profiles) -> None:
    body = f'profile my-crew "{_EXEC}" flags=(unconfined) {{ userns,\n}}\n'
    (profiles / "my-crew").write_text(body, encoding="utf-8")
    outcome, writes, _runs = _install()
    assert writes == [] and outcome.ok is False


def test_a_named_one_after_a_path_named_one_is_still_found(profiles) -> None:
    (profiles / "a-local").write_text(f"{_EXEC} {{\n}}\n", encoding="utf-8")
    (profiles / "my-crew").write_text(f"profile my-crew {_EXEC} {{\n}}\n", encoding="utf-8")
    outcome, writes, _runs = _install()
    assert writes == [] and str(profiles / "my-crew") in outcome.message


@pytest.mark.parametrize(
    "name, body",
    [
        ("other", f'profile other /usr/bin/x {{\n  "{_EXEC}" Px,\n}}\n'),
        ("notes", f"# profile old {_EXEC} {{\n"),
        ("my-crew.dpkg-old", f"profile my-crew {_EXEC} {{\n}}\n"),
        ("disabled", f"profile my-crew {_EXEC} {{\n}}\n"),
        ("similar", f"profile x {_EXEC}-foo {{\n}}\n"),
        (aa.LAUNCHER_PROFILE_NAME, f"profile {aa.LAUNCHER_PROFILE_NAME} {_EXEC} {{\n}}\n"),
        ("by-path", f"profile {_EXEC} {{\n}}\n"),
        ("by-quoted-path", f'profile "{_EXEC}" {{\n}}\n'),
        (".my-crew.swp", f"profile my-crew {_EXEC} {{\n}}\n"),
    ],
)
def test_what_loads_no_named_profile_on_the_launcher_writes_ours(profiles, name, body) -> None:
    """A guard: a rule, a comment, a backup, a disabled file, a longer path, our own,
    a profile named by its path, a dotfile."""
    (profiles / name).write_text(body, encoding="utf-8")
    (profiles / "disable").mkdir()
    (profiles / "disable" / "disabled").symlink_to(profiles / "disabled")
    outcome, writes, _runs = _install()
    assert writes == [str(aa.PROFILE_PATH)]
    assert outcome.ok is True
