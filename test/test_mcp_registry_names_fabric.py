"""Runtime fabric: an MCP settings file is known by its name before anything is resolved.

``mcp_file_save.read_settled`` reads the two registries a Linux sandbox pins until two
reads agree, so before each read it asks whether the file is one of them. Main answers
from a map of every spelling of both, which it builds by resolving them. With the switch
on the spelled names are compared first, and the answer is the map's for every path.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import mcp_file_save
from kiro_crew.config.paths import kiro_home, peek_data_home
from kiro_crew.resolved_pass_fabric import is_registry

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture(autouse=True)
def home(tmp_path, _floor_monkeypatch) -> Path:
    """A home folder reached through a link, with a data home beside it."""
    (tmp_path / "real").mkdir()
    linked = tmp_path / "home"
    try:
        linked.symlink_to(tmp_path / "real", target_is_directory=True)
    except OSError:  # Windows without the privilege: a plain folder
        linked.mkdir()
    _floor_monkeypatch.setattr(Path, "home", staticmethod(lambda: linked))
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    _floor_monkeypatch.delenv("KIRO_HOME", raising=False)
    return linked


def _spellings(tmp_path: Path, home: Path, kiro: str | None) -> list[Path]:
    """Every spelling of both registries, and other files of that name."""
    folders = [peek_data_home(), home / ".kiro" / "settings", tmp_path, tmp_path / "project"]
    folders += [tmp_path / "project" / ".kiro" / "settings", home / "crew", tmp_path / "other"]
    if kiro is not None:
        folders += [Path(kiro) / "settings", Path(kiro).expanduser() / "settings"]
        folders += [kiro_home() / "settings", kiro_home()]
    files = [folder / "mcp.json" for folder in folders]
    files += [path.parent / ".." / path.parent.name / path.name for path in files]
    return files + [path.resolve() for path in files] + [peek_data_home() / "config.json"]


@pytest.mark.parametrize("kiro", [None, "kiro", "kiro/../kiro", "link-to-kiro", "link-to-itself"])
@pytest.mark.parametrize("spelled", ["home", "crew/../home"])
@requires_symlinks
def test_a_file_is_a_registry_when_main_says_so(spelled, kiro, tmp_path, monkeypatch):
    home = tmp_path / spelled
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    (tmp_path / "link-to-kiro").symlink_to(tmp_path / "kiro", target_is_directory=True)
    (tmp_path / "link-to-itself").symlink_to(tmp_path / "link-to-itself")
    if kiro is not None:
        monkeypatch.setenv("KIRO_HOME", kiro := str(tmp_path / kiro))
    try:
        files = _spellings(tmp_path, home, kiro)
    except RuntimeError:  # Python before 3.13 refuses to resolve a loop
        files = _spellings(tmp_path, home, None)
    answers = {path: path in mcp_file_save._sealed() for path in files}
    assert {path: is_registry(path) for path in files} == answers
    assert set(answers.values()) == {True, False}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has a home for any name")
def test_a_kiro_home_that_names_nobody_is_left_out_as_main_does(home, tmp_path, monkeypatch):
    monkeypatch.setenv("KIRO_HOME", "~nobody-of-this-name/kiro")
    with pytest.raises(RuntimeError):
        kiro_home()
    for path in _spellings(tmp_path, home, None):
        assert is_registry(path) is (path in mcp_file_save._sealed())


@pytest.mark.parametrize("kiro", [None, "kiro"])
def test_the_names_every_reader_uses_need_no_map(kiro, home, tmp_path, monkeypatch):
    if kiro is not None:
        monkeypatch.setenv("KIRO_HOME", str(tmp_path / kiro))
    names = [peek_data_home(), home / ".kiro" / "settings", kiro_home() / "settings"]
    monkeypatch.setattr(mcp_file_save, "_sealed", lambda: pytest.fail("the map was built"))
    for folder in names:
        assert is_registry(folder / "mcp.json")
    assert not peek_data_home().exists(), "a question made the data home"


@pytest.mark.skipif(sys.platform != "linux", reason="the file seal is Linux only")
def test_a_registry_is_read_until_two_reads_agree_and_another_file_once(
    home, tmp_path, monkeypatch
):
    def reads(path: Path) -> int:
        told = iter((b"{}", b"{ }", b"[]", b"[]", b"never asked"))
        taken: list[bytes] = []

        def read() -> bytes:
            taken.append(next(told))
            return taken[-1]

        assert mcp_file_save.read_settled(path, read) == taken[-1]
        return len(taken)

    registry = home / ".kiro" / "settings" / "mcp.json"
    built: list[dict[Path, Path]] = []
    real = mcp_file_save._sealed
    monkeypatch.setattr(mcp_file_save, "_sealed", lambda: built.append(real()) or built[-1])
    for path in (peek_data_home() / "mcp.json", registry):
        assert reads(path) == 4
    assert reads(peek_data_home() / "config.json") == 1
    assert built == []
    assert reads(registry.resolve()) == 4
    assert reads(tmp_path / "project" / "mcp.json") == 1
    assert len(built) == 2
