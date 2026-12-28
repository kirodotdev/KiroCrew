"""On Windows the desktop app's own gateway leaves its restart to the app.

``execv`` starts a new process there and ends this one, so the app would lose the gateway it
stops at quit. Not a restart through a launcher an edition named: the app starts the version
it runs from, and that one can be an old version, or gone.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew import platform_compat as pc

_APP = 4321


class _Ended(BaseException):
    pass


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """The two ways out of a restart, recorded; neither ends the test process."""
    out: list[Any] = []

    def _exit(code: int) -> None:
        out.append(("exit", code))
        raise _Ended

    def _execv(path: str, _argv: list[str]) -> None:
        out.append(("exec", path))
        raise _Ended

    monkeypatch.setattr(pc, "hard_exit", _exit)
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setenv(pc.DESKTOP_RESTARTS_ENV, str(_APP))
    with (
        patch_on_this_thread("os.execv", side_effect=_execv),
        patch_on_this_thread("os.getppid", return_value=_APP),
    ):
        yield out


def test_the_apps_own_gateway_ends_with_the_code_the_app_starts_it_again_on(
    seams: list[Any],
) -> None:
    with pytest.raises(_Ended):
        pc.reexec_python_module("kiro_crew", ["gateway"])
    assert seams == [("exit", pc.DESKTOP_RESTART_EXIT_CODE)]


def test_a_restart_through_a_launcher_starts_what_the_launcher_says(seams: list[Any]) -> None:
    with pytest.raises(_Ended):
        pc.reexec_launcher(sys.executable, ["gateway"])
    assert seams == [("exec", sys.executable)]


@pytest.mark.parametrize("why", ["another gateway", "no desktop app", "not Windows"])
def test_every_other_gateway_restarts_itself(
    seams: list[Any], monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """A gateway an agent starts inherits the variable, and has nobody to start it again."""
    if why == "no desktop app":
        monkeypatch.delenv(pc.DESKTOP_RESTARTS_ENV)
    elif why == "not Windows":
        monkeypatch.setattr(pc, "IS_WINDOWS", False)
    parent = _APP + 1 if why == "another gateway" else _APP
    with patch_on_this_thread("os.getppid", return_value=parent), pytest.raises(_Ended):
        pc.reexec_python_module("kiro_crew", ["gateway"])
    assert [way for way, _ in seams] == ["exec"]


def test_the_app_mirrors_the_code_and_the_variable() -> None:
    supervisor = Path(__file__).resolve().parents[1] / "website/electron/gateway-supervisor.js"
    text = supervisor.read_text(encoding="utf-8")
    assert f"const RESTART_EXIT_CODE = {pc.DESKTOP_RESTART_EXIT_CODE};" in text
    assert f'const DESKTOP_RESTARTS_ENV = "{pc.DESKTOP_RESTARTS_ENV}";' in text
