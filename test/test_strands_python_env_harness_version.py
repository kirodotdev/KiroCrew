"""A Strands ``.venv`` holding another strands-harness release is not reported ready.

``STRANDS_PYTHON_REQUIREMENT`` pins strands-harness to one release, and the install
command every Python issue names installs exactly that release. The readiness check
reads the installed release from the environment's ``dist-info`` metadata, so an
environment set up on an earlier pin reads as not ready, to the spawn and to the
backend card, and both name the command that moves it to the pinned release. The
rule is the CLI check's (``_strands_version_issue``): only a release read and found
different is an issue, so an environment whose release cannot be read stays ready.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.agent_sdk.backends_launch import STRANDS_PYTHON_REQUIREMENT
from kiro_crew.agent_sdk.drivers import acp as acp_driver

PINNED = STRANDS_PYTHON_REQUIREMENT.rpartition("==")[2]


@pytest.fixture(autouse=True)
def _fresh_metadata_lookup() -> None:
    """Drop importlib.metadata's per-path lookup cache before each test builds its site.

    The cache is keyed on the path and its mtime. A passed test's tmp dir is deleted,
    so the next test can get the same path, and a rebuild inside the same mtime tick
    would read the deleted test's dist-info.
    """
    importlib.invalidate_caches()


def _venv_with_harness(project: Path, version: str | None, *, metadata: str | None = None) -> None:
    """A project ``.venv`` with ``strands_harness/`` and, given *version*, its dist-info."""
    python = Path(strands_mod.strands_python(str(project)))
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    # The probe's own flag, so a test that simulates the other OS builds its layout.
    if strands_mod.platform_compat.IS_WINDOWS:
        site = project / ".venv" / "Lib" / "site-packages"
    else:
        site = project / ".venv" / "lib" / "python3.12" / "site-packages"
    (site / "strands_harness").mkdir(parents=True)
    if version is not None:
        _dist_info(site, "strands_harness", version, metadata)


def _dist_info(site: Path, name: str, version: str, metadata: str | None = None) -> None:
    """A ``dist-info`` folder; *metadata* ``""`` leaves it without a METADATA file."""
    info = site / f"{name}-{version}.dist-info"
    info.mkdir()
    if metadata is None:
        metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    if metadata:
        (info / "METADATA").write_text(metadata, encoding="utf-8")


def _site(project: Path) -> Path:
    return next(iter(strands_mod._site_packages(str(project))))


def _install_issue(project: Path) -> str:
    python = strands_mod.strands_python(str(project))
    return (
        f"the Python environment at {project / '.venv'} does not have "
        f"{STRANDS_PYTHON_REQUIREMENT} installed. Install it in a terminal on the gateway "
        f"host. {strands_mod.HOST_TERMINAL_NOTE} Run: {strands_mod._pip_install_command(python)}"
    )


@pytest.mark.parametrize("old", ["0.3.3", "0.5.1"])
def test_an_environment_on_another_harness_release_names_the_pinned_install(tmp_path, old) -> None:
    _venv_with_harness(tmp_path, old)
    assert strands_mod.strands_python_env_issue(str(tmp_path)) == _install_issue(tmp_path)


def test_the_pinned_release_is_ready(tmp_path) -> None:
    _venv_with_harness(tmp_path, PINNED)
    assert strands_mod.strands_python_env_issue(str(tmp_path)) == ""


@pytest.mark.parametrize(
    "metadata",
    [None, "Metadata-Version: 2.1\nName: strands-harness\n", ""],
    ids=["no-dist-info", "no-version-field", "no-metadata-file"],
)
def test_an_unreadable_release_is_ready(tmp_path, metadata) -> None:
    """No release to read: the same "unreadable means no issue" the CLI check keeps."""
    _venv_with_harness(tmp_path, None if metadata is None else "0.3.3", metadata=metadata)
    assert strands_mod.strands_python_env_issue(str(tmp_path)) == ""


def test_an_unreadable_neighbour_does_not_hide_the_release(tmp_path) -> None:
    """Only strands-harness's own metadata is read: a broken neighbour changes nothing."""
    _venv_with_harness(tmp_path, "0.3.3")
    _dist_info(_site(tmp_path), "broken_neighbour", "1.0", metadata="")
    assert strands_mod.strands_python_env_issue(str(tmp_path)) == _install_issue(tmp_path)


def test_a_pinned_dist_info_beside_another_release_is_ready(tmp_path) -> None:
    """Any site naming the pin counts: with two releases in one site the check fails open."""
    _venv_with_harness(tmp_path, "0.3.3")
    _dist_info(_site(tmp_path), "strands_harness", PINNED)
    assert strands_mod.strands_python_env_issue(str(tmp_path)) == ""


def test_the_requirement_pins_one_plain_release() -> None:
    """The release the check compares is the requirement's exact pin, not a range."""
    assert STRANDS_PYTHON_REQUIREMENT.count("==") == 1
    assert strands_mod._STRANDS_HARNESS_RELEASE == PINNED
    assert PINNED and all(part.isdigit() for part in PINNED.split("."))


def test_the_backend_card_probe_names_the_environment_on_another_release(
    tmp_path, monkeypatch
) -> None:
    """The install probe reads the same check: ready there means ready at spawn."""
    _venv_with_harness(tmp_path, "0.3.3")
    monkeypatch.setattr(strands_mod, "strands_project_dir", lambda: str(tmp_path))
    assert acp_driver.strands_python_env_missing() == (
        "Strands Python environment",
        strands_mod.strands_python_setup_command(str(tmp_path)),
    )


def test_the_backend_card_probe_reads_the_pinned_release_as_ready(tmp_path, monkeypatch) -> None:
    _venv_with_harness(tmp_path, PINNED)
    monkeypatch.setattr(strands_mod, "strands_project_dir", lambda: str(tmp_path))
    assert acp_driver.strands_python_env_missing() == ("", "")


def _lock_pin(name: str) -> str:
    """The release ``test/real_adapters/strands-requirements.in`` locks *name* to."""
    lock = Path(__file__).parent / "real_adapters" / "strands-requirements.in"
    lines = lock.read_text(encoding="utf-8").splitlines()
    return next(line.partition("==")[2] for line in lines if line.startswith(f"{name}=="))


def test_the_install_command_pins_strands_agents_to_the_lane_lock(tmp_path) -> None:
    """strands-harness takes any strands-agents 1.x; the user gets the one CI runs."""
    command = strands_mod._pip_install_command(strands_mod.strands_python(str(tmp_path)))
    assert f'"strands-agents=={_lock_pin("strands-agents")}"' in command
    assert _lock_pin("strands-harness") == PINNED


@pytest.mark.parametrize(
    ("cfg", "too_old"),
    [
        ("home = {home}\nversion = 3.9.6\n", True),
        ("home = {home}\nversion_info = 3.9.18.final.0\n", True),
        ("home = {home}\nversion = 3.10.0\n", False),
        ("home = {home}\n", False),
    ],
    ids=["3.9", "3.9-version-info", "3.10", "no-version"],
)
def test_an_environment_below_python_3_10_is_named_for_recreating(tmp_path, cfg, too_old) -> None:
    """pip refuses strands-harness below 3.10, so the pip command alone never fixes it."""
    python = Path(strands_mod.strands_python(str(tmp_path)))
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    # A home that holds the base Python: on Windows, and for a POSIX copy, a missing
    # base Python is its own issue.
    home = tmp_path / "base"
    home.mkdir()
    (home / "python.exe").write_text("", encoding="utf-8")
    (home / "python3.10").write_text("", encoding="utf-8")
    (tmp_path / ".venv" / "pyvenv.cfg").write_text(cfg.format(home=home), encoding="utf-8")
    issue = strands_mod.strands_python_env_issue(str(tmp_path))
    venv = tmp_path / ".venv"
    if too_old:
        assert issue.startswith(f"the Python environment at {venv} is Python 3.9; ")
        assert f"Delete {venv} and create it again with Python 3.10 or newer" in issue
    else:
        assert issue == _install_issue(tmp_path)


def test_the_backend_card_probe_names_an_environment_below_python_3_10(
    tmp_path, monkeypatch
) -> None:
    """The install row says to recreate it: the setup command alone keeps the old one."""
    python = Path(strands_mod.strands_python(str(tmp_path)))
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("version = 3.9.6\n", encoding="utf-8")
    monkeypatch.setattr(strands_mod, "strands_project_dir", lambda: str(tmp_path))
    component, command = acp_driver.strands_python_env_missing()
    assert component.startswith("Strands Python environment (Python 3.9 at ")
    assert "delete it and create it again with Python 3.10 or newer" in component
    assert command == strands_mod.strands_python_setup_command(str(tmp_path))


@pytest.mark.parametrize("windows", [True, False])
def test_an_environment_whose_base_python_is_gone_is_named_for_recreating(
    tmp_path, monkeypatch, windows
) -> None:
    """Windows' venv python.exe only launches the base Python ``home`` names, and a POSIX
    ``bin/python`` that is a copy (a data home without symlinks) only runs with it."""
    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", windows)
    _venv_with_harness(tmp_path, PINNED)
    (tmp_path / ".venv" / "pyvenv.cfg").write_text(
        f"home = {tmp_path / 'gone'}\nversion = 3.12.1\n", encoding="utf-8"
    )
    issue = strands_mod.strands_python_env_issue(str(tmp_path))
    assert "was made with a Python that is no longer installed. Press Set up" in issue


@requires_symlinks
def test_a_posix_environment_linked_to_its_base_python_is_not_named_for_recreating(
    tmp_path, monkeypatch
) -> None:
    """A linked ``bin/python`` that resolves is ready, whatever ``home`` says."""
    monkeypatch.setattr(strands_mod.platform_compat, "IS_WINDOWS", False)
    _venv_with_harness(tmp_path, PINNED)
    python = Path(strands_mod.strands_python(str(tmp_path)))
    python.unlink()
    python.symlink_to(sys.executable)
    (tmp_path / ".venv" / "pyvenv.cfg").write_text(
        f"home = {tmp_path / 'gone'}\nversion = 3.12.1\n", encoding="utf-8"
    )
    assert strands_mod.strands_python_env_issue(str(tmp_path)) == ""
