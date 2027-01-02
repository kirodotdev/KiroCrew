"""``from <module> import *`` of a module that answers names through a module
``__getattr__`` binds every name its ``__all__`` lists, with the runtime fabric off and on.

``test_runtime_fabric_switch_guards.py`` pins every off ``__all__`` against main's.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"


def _off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _modules_with_a_module_getattr() -> list[str]:
    """Every ``kiro_crew`` module that defines ``__getattr__`` at module level and binds
    ``__all__``, so a name it lists resolves only when that function answers it."""
    found = []
    for path in sorted((SRC / "kiro_crew").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "def __getattr__" not in text or "__all__" not in text:
            continue
        tree = ast.parse(text)
        if not any(
            isinstance(node, ast.FunctionDef) and node.name == "__getattr__" for node in tree.body
        ):
            continue
        parts = list(path.relative_to(SRC).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        if parts[-1] != "__main__" and "_vendor" not in parts:
            found.append(".".join(parts))
    return found


_LAZY = _modules_with_a_module_getattr()


def _unresolved(module: str) -> list[str]:
    mod = importlib.import_module(module)
    missing = []
    for name in getattr(mod, "__all__", None) or ():
        try:
            getattr(mod, name)
        except AttributeError as exc:
            missing.append(f"{module}.{name}: {exc}")
    return missing


def test_the_scan_finds_the_agent_sdk_sharing_facade():
    assert "kiro_crew.agent_sdk.chat_runtime_sharing_fabric" in _LAZY


@pytest.mark.parametrize("module", _LAZY)
def test_off_every_name_in_all_resolves(module, monkeypatch):
    _off(monkeypatch)
    assert _unresolved(module) == []


@pytest.mark.parametrize("module", _LAZY)
def test_on_every_name_in_all_resolves(module, runtime_fabric_on):
    assert _unresolved(module) == []
