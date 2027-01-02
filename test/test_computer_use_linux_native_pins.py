"""Structural pins on the built-in Linux computer-use driver and its modules.

Each pin is a rule a reviewer would otherwise have to re-check by hand on every
change to these files: no native-library binding, no environment writes, no
``Properties.GetAll``, no regex, a size cap, lazy platform imports, and the
session codes the setup document shares.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import dbus_client, platform_compat
from kiro_crew.computer_use import linux_session, setup
from kiro_crew.computer_use.backend import (
    DRIVER_IMPORT_REASON,
    UnsupportedBackend,
    select_default_backend,
)
from kiro_crew.computer_use.types import PLATFORM_LINUX
from kiro_crew.testing.wait import default_timeout

SRC = Path(__file__).resolve().parents[1] / "src"
PACKAGE = SRC / "kiro_crew"

#: The driver itself: its import path, then the owners it binds its members from.
DRIVER_MODULES: tuple[str, ...] = (
    "computer_use/linux_driver.py",
    "computer_use/linux_driver_texts.py",
    "computer_use/linux_driver_apps.py",
    "computer_use/linux_driver_keys.py",
    "computer_use/linux_driver_pointer.py",
    "computer_use/linux_driver_elements.py",
)
#: Every module the built-in Linux driver runs, the D-Bus layer it reads AT-SPI through included.
NEW_MODULES: tuple[str, ...] = (
    *DRIVER_MODULES,
    "computer_use/linux_session.py",
    "computer_use/linux_wayland.py",
    "computer_use/snapshot_linux.py",
    "computer_use/x11_wire.py",
    "computer_use/x11_windows.py",
    "computer_use/x11_capture.py",
    "computer_use/x11_input.py",
    "computer_use/x11_discovery.py",
    "computer_use/desktop_peer.py",
    "computer_use/atspi_bus.py",
    "computer_use/atspi_tree.py",
    "computer_use/atspi_tree_errors.py",
    "computer_use/atspi_rects.py",
    "computer_use/atspi_unseen.py",
    "computer_use/atspi_actions.py",
    "computer_use/atspi_select.py",
    "dbus_wire.py",
    "dbus_client.py",
)


def _module_name(path: str) -> str:
    return "kiro_crew." + path[: -len(".py")].replace("/", ".")


#: The platform modules the driver's modules must import only inside its methods.
PLATFORM_MODULES: tuple[str, ...] = tuple(
    _module_name(path) for path in NEW_MODULES if path not in DRIVER_MODULES
)
#: The only top-level imports from this package any of the driver's modules may make.
DRIVER_TOP_LEVEL = frozenset(
    {
        "kiro_crew._facade_bindings",
        "kiro_crew._facade_mirror",
        "kiro_crew.computer_use.backend",
        "kiro_crew.computer_use.types",
        "kiro_crew.computer_use.floors",
        "kiro_crew.computer_use.keymap",
        "kiro_crew.computer_use.cursor_motion",
        # Platform-free, and ``floors`` imports it already.
        "kiro_crew.computer_use.enable_state",
        *(_module_name(path) for path in DRIVER_MODULES[1:]),
    }
)
MAX_LINES = 1600


def _source(path: str) -> str:
    return (PACKAGE / path).read_text(encoding="utf-8")


def _tree(path: str) -> ast.Module:
    return ast.parse(_source(path), filename=path)


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


@pytest.mark.parametrize("path", NEW_MODULES)
def test_no_module_binds_a_native_library(path: str) -> None:
    assert "ctypes" not in _source(path)


@pytest.mark.parametrize("path", NEW_MODULES)
def test_no_module_writes_the_environment(path: str) -> None:
    writes = []
    for node in ast.walk(_tree(path)):
        targets: list[ast.AST] = []
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if isinstance(node, ast.Delete):
            targets = list(node.targets)
        for target in targets:
            if isinstance(target, ast.Subscript) and _dotted(target.value) == "os.environ":
                writes.append(node.lineno)
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name in ("os.putenv", "os.unsetenv") or (
                name.startswith("os.environ.")
                and name.rsplit(".", 1)[1] in ("update", "setdefault", "pop", "popitem", "clear")
            ):
                writes.append(node.lineno)
    assert writes == [], f"{path} writes the environment at lines {writes}"


@pytest.mark.parametrize("path", NEW_MODULES)
def test_get_all_is_never_sent(path: str) -> None:
    # The string may appear only where dbus_client refuses to send it.
    found = [
        node.lineno
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Constant) and node.value == "GetAll"
    ]
    if path == "dbus_client.py":
        refuser = next(
            n
            for n in _tree(path).body
            if isinstance(n, ast.FunctionDef) and n.name == "_refuse_banned"
        )
        inside = range(refuser.lineno, (refuser.end_lineno or refuser.lineno) + 1)
        assert found and all(line in inside for line in found), found
    else:
        assert found == [], f"{path} names GetAll at lines {found}"


def test_the_client_refuses_get_all() -> None:
    with pytest.raises(ValueError):
        dbus_client._refuse_banned(dbus_client.PROPERTIES_INTERFACE, "GetAll", ("x",))


@pytest.mark.parametrize("path", NEW_MODULES)
def test_no_module_uses_a_regex(path: str) -> None:
    imported = []
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names if a.name == "re" or a.name.startswith("re.")]
        if isinstance(node, ast.ImportFrom) and node.module == "re":
            imported.append("re")
    assert imported == []


@pytest.mark.parametrize("path", NEW_MODULES)
def test_every_module_stays_under_the_split_size(path: str) -> None:
    assert len(_source(path).splitlines()) < MAX_LINES


@pytest.mark.parametrize("path", DRIVER_MODULES)
def test_the_driver_imports_its_platform_modules_lazily(path: str) -> None:
    top = set()
    for node in _tree(path).body:
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("kiro_crew"):
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                top.add(full if full in DRIVER_TOP_LEVEL else node.module)
        if isinstance(node, ast.Import):
            top.update(a.name for a in node.names if a.name.startswith("kiro_crew"))
    assert top <= DRIVER_TOP_LEVEL, sorted(top - DRIVER_TOP_LEVEL)


def test_importing_the_driver_loads_no_x11_or_dbus_module(tmp_path: Path) -> None:
    code = (
        "import json, sys\n"
        "import kiro_crew.computer_use.linux_driver as driver\n"
        "driver.LinuxBackend(env={})\n"
        f"loaded = sorted(m for m in {list(PLATFORM_MODULES)!r} if m in sys.modules)\n"
        f"unread = sorted(m for m in {list(map(_module_name, DRIVER_MODULES))!r}"
        " if m not in sys.modules)\n"
        "print(json.dumps([loaded, unread]))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    result = subprocess.run(
        [sys.executable, "-P", "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        check=False,
        env=env,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    # No platform module is loaded, and every owner was, so the check covered each one.
    assert json.loads(result.stdout.strip().splitlines()[-1]) == [[], []]


def test_the_session_codes_are_the_setup_problem_codes() -> None:
    assert linux_session.CODE_UNSUPPORTED_SESSION == setup.PROBLEM_UNSUPPORTED_SESSION
    assert linux_session.CODE_NO_DESKTOP_SESSION == setup.PROBLEM_NO_DESKTOP_SESSION
    assert {linux_session.CODE_UNSUPPORTED_SESSION, linux_session.CODE_NO_DESKTOP_SESSION} <= set(
        setup.PROBLEM_CODES
    )


def test_a_driver_that_will_not_import_degrades_to_a_typed_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    # A None entry makes the next import of the module raise ImportError.
    monkeypatch.setitem(sys.modules, "kiro_crew.computer_use.linux_driver", None)
    driver = select_default_backend()
    assert isinstance(driver, UnsupportedBackend)
    assert driver.platform_id == PLATFORM_LINUX
    assert driver.reason.startswith(DRIVER_IMPORT_REASON.split("{", 1)[0])
