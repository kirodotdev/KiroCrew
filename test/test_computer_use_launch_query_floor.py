"""A launch query that is not an application name is refused before any driver sees it.

``floors.check_launch_query`` runs in ``service.launch_app``, ahead of every backend.
A native resolver refuses a path only because no catalog name matches one, and a
driver that reads its catalog another way would have no floor at all. The refusal is
the floor's own text, the one the upstream driver's users read.

Shell syntax is not a path: a native driver only compares the query with its
catalog's names, and an installed app's name can hold ``&``, so such a query reaches
the native backend. The downloaded driver's backend refuses it itself
(``test_computer_use_cua_backend.py``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import floors
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_LAUNCH_APP,
    ComputerUseError,
    DriverResult,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

# The dispatcher test swaps the process-wide registry, as the launch suite does.
pytestmark = pytest.mark.xdist_group("computer_use_launch")

_NOT_NAMES = (
    "/Applications/Calculator.app",
    "C:\\Windows\\notepad.exe",
    "https://example.invalid",
    "~/bin/x",
    "-e",
    ".hidden",
)
_NAMES = ("Calculator", "Visual Studio Code", "notepad.exe", "gnome-calculator")
#: Shell syntax and no path: an installed app's own name, and a command line that no
#: catalog name matches. Both are the native resolver's to judge.
_SHELL_SYNTAX = ("Brother iPrint&Scan", "notepad.exe; calc", "Who's There?")

_BACKENDS = {
    "macos": MacOSBackend,
    "windows": WindowsBackend,
    "linux-unsupported": LinuxBackend,
    "fake": FakeComputerUseBackend,
}


def _spied(monkeypatch: pytest.MonkeyPatch, kind: str) -> "tuple[ComputerUseBackend, list[str]]":
    """A real backend of *kind* whose ``launch_app`` only records the query it got."""
    backend = _BACKENDS[kind]()
    asked: list[str] = []

    def launch_app(query, *, permit=None, refuse_launched=None):  # type: ignore[no-untyped-def]
        asked.append(query)
        return DriverResult(ok=True, text="started")

    monkeypatch.setattr(backend, "launch_app", launch_app)
    return backend, asked


@pytest.mark.parametrize("kind", sorted(_BACKENDS))
@pytest.mark.parametrize("query", _NOT_NAMES)
def test_every_backend_is_spared_a_query_that_is_not_a_name(
    monkeypatch: pytest.MonkeyPatch, kind: str, query: str
) -> None:
    backend, asked = _spied(monkeypatch, kind)
    svc = cu_service.ComputerUseService(backend=backend, idx=SnapshotIndex())
    with pytest.raises(ComputerUseError) as raised:
        svc.launch_app(query)
    assert str(raised.value) == floors.ERR_LAUNCH_NOT_A_NAME.format(query=query[:64])
    assert asked == []


@pytest.mark.parametrize("kind", sorted(_BACKENDS))
@pytest.mark.parametrize("query", _NAMES)
def test_a_plain_name_still_reaches_the_backend(
    monkeypatch: pytest.MonkeyPatch, kind: str, query: str
) -> None:
    backend, asked = _spied(monkeypatch, kind)
    svc = cu_service.ComputerUseService(backend=backend, idx=SnapshotIndex())
    assert svc.launch_app(query) == ("started", None)
    assert asked == [query]


@pytest.mark.parametrize("kind", sorted(_BACKENDS))
@pytest.mark.parametrize("query", _SHELL_SYNTAX)
def test_shell_syntax_without_a_path_reaches_a_native_backend(
    monkeypatch: pytest.MonkeyPatch, kind: str, query: str
) -> None:
    backend, asked = _spied(monkeypatch, kind)
    svc = cu_service.ComputerUseService(backend=backend, idx=SnapshotIndex())
    assert svc.launch_app(query) == ("started", None)
    assert asked == [query]


def test_the_dispatcher_refuses_a_path_before_the_driver_is_called(
    keystone: Path, fake_backend: FakeComputerUseBackend
) -> None:
    _enable(keystone)
    out = _dispatch(TOOL_LAUNCH_APP, app="/Applications/Calculator.app")
    assert out.startswith(ERROR_PREFIX)
    assert "is not an application name" in out
    assert fake_backend.calls == []


def test_both_floors_keep_a_caller_outside_the_downloaded_driver() -> None:
    """A floor whose only caller lived in ``driver_runtime`` would be lost with that
    package, which the downloaded driver's retirement removes. Each helper is called
    from a module outside it."""
    package = Path(floors.__file__).resolve().parent
    sources = {
        path.name: path.read_text(encoding="utf-8")
        for path in package.glob("*.py")
        if path.name != "floors.py"
    }
    for helper in ("check_launch_query", "representative_window"):
        callers = sorted(name for name, text in sources.items() if f"floors.{helper}(" in text)
        assert callers, f"floors.{helper} has no caller outside driver_runtime"
