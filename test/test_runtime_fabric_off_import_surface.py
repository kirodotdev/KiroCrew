"""``from <module> import *`` of a module that answers names through a module
``__getattr__`` binds every name its ``__all__`` lists, with the runtime fabric off and on.

The agent_sdk sharing facade lists main's four names off and adds the fabric's with it
on. ``test_runtime_fabric_switch_guards.py`` pins every off ``__all__`` against main's.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"

#: Main's ``__all__`` of ``kiro_crew.agent_sdk.chat_runtime_sharing``.
_MAIN_SHARING_ALL = [
    "chat_runtime_sharing_enabled",
    "engine_shares_chats",
    "set_share_tree_placement_reader",
    "share_tree_placement_of",
]


def _star(module: str, tmp_path: Path) -> dict[str, object]:
    """What ``from <module> import *`` binds, in a module file of its own."""
    user = tmp_path / "star_user.py"
    user.write_text(f"from {module} import *\n", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("star_user", user)
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    before = set(vars(loaded))
    spec.loader.exec_module(loaded)
    return {k: v for k, v in vars(loaded).items() if k not in before and k != "__builtins__"}


def _off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def test_off_the_agent_sdk_sharing_facade_lists_mains_names_and_star_imports(monkeypatch, tmp_path):
    _off(monkeypatch)
    from kiro_crew.agent_sdk import chat_runtime_sharing as facade

    assert facade.__all__ == _MAIN_SHARING_ALL
    assert sorted(_star(facade.__name__, tmp_path)) == sorted(_MAIN_SHARING_ALL)
    with pytest.raises(AttributeError, match=f"module '{facade.__name__}' has no attribute"):
        facade.SHAREABLE_ORIGINS  # noqa: B018 - main's module lacks it too


def test_on_the_agent_sdk_sharing_facade_adds_the_fabric_names_and_star_imports(
    runtime_fabric_on, tmp_path
):
    from kiro_crew.acp import chat_runtime_sharing_fabric as fabric
    from kiro_crew.agent_sdk import chat_runtime_sharing as facade

    names = facade.__all__
    assert names[: len(_MAIN_SHARING_ALL)] == _MAIN_SHARING_ALL
    assert set(names) == set(_MAIN_SHARING_ALL) | set(facade._OWNED)
    star = _star(facade.__name__, tmp_path)
    assert star["SHAREABLE_ORIGINS"] is fabric.SHAREABLE_ORIGINS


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
    assert "kiro_crew.agent_sdk.chat_runtime_sharing" in _LAZY


@pytest.mark.parametrize("module", _LAZY)
def test_off_every_name_in_all_resolves(module, monkeypatch):
    _off(monkeypatch)
    assert _unresolved(module) == []


@pytest.mark.parametrize("module", _LAZY)
def test_on_every_name_in_all_resolves(module, runtime_fabric_on):
    assert _unresolved(module) == []
