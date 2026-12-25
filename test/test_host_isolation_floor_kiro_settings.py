"""The floor refuses a test's write under the operator's own ``~/.kiro/settings``.

``kiro_home()`` is resolved per call and left to each test to move, so a test that forgets
writes the live agent's ``mcp.json``. Every path here lies under a folder that does not
exist, so a floor that let one through would fail with ``FileNotFoundError`` and write
nothing.
"""

from __future__ import annotations

import os
from pathlib import Path

import conftest_floor_determinism
import conftest_floor_home
import pytest

_GONE = "no-such-folder-of-the-isolation-floor-test"


@pytest.fixture
def refused(request):
    """Run a write the floor must refuse; the refusal's text, taken off the record that
    fails this very test at its end."""
    conftests = [p for p in request.config.pluginmanager.get_plugins() if hasattr(p, "_AUDIT")]
    (audit,) = {id(p._AUDIT): p._AUDIT for p in conftests if p._AUDIT.active}.values()

    def run(write) -> str:
        with pytest.raises(conftest_floor_determinism.RealKiroSettingsWrite) as caught:
            write()
        noted = [key for key in audit.seen if key[0] == "home" and _GONE in key[1]]
        assert noted, "a refusal the code under test swallows must still fail the test"
        for key in noted:
            del audit.seen[key]
        return str(caught.value)

    return run


@pytest.mark.parametrize(
    "write",
    [
        lambda path: open(path, "w"),
        lambda path: open(os.fsencode(path), "ab"),
        lambda path: os.open(path, os.O_CREAT | os.O_WRONLY),
        lambda path: Path(path).write_text("x"),
        lambda path: Path(path).mkdir(),
        lambda p: os.replace(Path(p).with_suffix(".tmp"), p),  # rename-ok: the floor refuses it
        lambda path: os.unlink(path),
    ],
    ids=["open", "bytes", "os.open", "write_text", "mkdir", "replace", "unlink"],
)
def test_a_write_to_the_real_settings_is_refused_and_names_the_test(write, refused, request):
    path = str(Path.home() / ".kiro" / "settings" / _GONE / "mcp.json")
    said = refused(lambda: write(path))
    assert request.node.name in said and "KIRO_HOME" in said


def test_the_accounts_own_home_is_fenced_behind_a_faked_one(refused, monkeypatch, tmp_path):
    real = conftest_floor_home._account_home() / ".kiro" / "settings" / _GONE / "mcp.json"
    monkeypatch.setenv("HOME", str(tmp_path))
    refused(lambda: open(real, "w"))


def test_a_read_and_a_tests_own_kiro_home_are_left_alone(tmp_path):
    with pytest.raises(FileNotFoundError):
        open(Path.home() / ".kiro" / "settings" / _GONE / "mcp.json")
    own = tmp_path / ".kiro" / "settings"
    own.mkdir(parents=True)
    (own / "mcp.json").write_text("{}", encoding="utf-8")


def test_a_swallowed_refusal_fails_the_test_at_its_end():
    verdict = conftest_floor_determinism._settings_write_error
    error = verdict({("home", "open /x/.kiro/settings/a"): 1}, "t.py::t")
    assert isinstance(error, AssertionError) and "t.py::t" in str(error)
    assert verdict({("network", "connect 1.2.3.4:80"): 1}, "t.py::t") is None


def test_a_sandbox_launchs_placeholder_for_an_absent_file_is_left_alone():
    """A test that builds a launch on a host with no such file would else fail there only."""
    from kiro_crew import sandbox_precreate

    prefix = conftest_floor_determinism._CEILING_TEMP_PREFIX
    assert prefix == sandbox_precreate._CEILING_TEMP_PREFIX
    folder = Path.home() / ".kiro" / "settings" / _GONE
    temp = folder / f"{prefix}x.tmp"
    for write in (
        lambda: open(temp, "w"),
        lambda: os.link(temp, folder / "cli.json"),
        lambda: os.unlink(temp),
    ):
        with pytest.raises(FileNotFoundError):
            write()
