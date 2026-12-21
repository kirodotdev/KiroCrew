"""The ``kiro_crew.agent_sdk`` facade loads each re-exported name on first use.

Importing the facade runs none of its submodules but the backend registry (every chat
helper server imports it and most never use the driver), and each name it re-exports is
still the very object its submodule defines, reached the way a consumer reaches it.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest
from test_mcp_slim_entry import _child_env

import kiro_crew.agent_sdk as sdk
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_FACADE = Path(sdk.__file__)

# Interpreter cold starts on one worker, and the module-scoped probe readings shared.
pytestmark = pytest.mark.xdist_group(name="agent_sdk_lazy_facade")


def _type_checking_imports() -> dict[str, tuple[str, ...]]:
    """The facade's ``if TYPE_CHECKING:`` re-exports, as ``{submodule: names}``."""
    tree = ast.parse(_FACADE.read_text(encoding="utf-8"))
    found: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        if isinstance(node, ast.If) and getattr(node.test, "id", None) == "TYPE_CHECKING":
            for stmt in node.body:
                module = getattr(stmt, "module", None) or ""
                if module.startswith("kiro_crew.agent_sdk."):
                    found[module[len("kiro_crew.agent_sdk.") :]] = tuple(
                        alias.name for alias in stmt.names
                    )
    return found


def test_the_type_checker_sees_the_names_the_facade_loads() -> None:
    assert _type_checking_imports() == sdk._LAZY_EXPORTS


def test_every_lazy_name_is_exported_and_is_its_submodules_object() -> None:
    import importlib

    assert set(sdk._LAZY_MODULE) <= set(sdk.__all__)
    for name, module in sdk._LAZY_MODULE.items():
        defined = getattr(importlib.import_module(f"kiro_crew.agent_sdk.{module}"), name)
        assert getattr(sdk, name) is defined, name


def test_dir_lists_every_lazy_name() -> None:
    assert set(sdk._LAZY_MODULE) <= set(dir(sdk))


def test_an_unknown_name_is_an_attribute_error() -> None:
    with pytest.raises(AttributeError, match="no_such_name"):
        sdk.no_such_name  # noqa: B018 - the access is the check
    with pytest.raises(ImportError):
        from kiro_crew.agent_sdk import no_such_name  # noqa: F401


#: The registry's split-out modules, each of which imports ``backends`` back at load.
_REGISTRY_PARTS = sorted(p.stem for p in _FACADE.parent.glob("backends_*.py"))

_FACADE_PROBE = (
    "import sys, kiro_crew.agent_sdk\n"
    "print(sorted(m for m in sys.modules if m.startswith('kiro_crew.agent_sdk.')))\n"
    "from kiro_crew.agent_sdk import kas_session_spec, card_payload\n"
    "print('kiro_crew.agent_sdk.drivers.acp' in sys.modules)\n"
)


@pytest.fixture(scope="module")
def fresh_imports(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    """Each probe's stdout, from one fresh interpreter per probe, run one after another."""
    tmp_path = tmp_path_factory.mktemp("lazy_facade")
    probes = {"facade": _FACADE_PROBE}
    probes.update({m: f"import kiro_crew.agent_sdk.{m}\nprint('ok')" for m in _REGISTRY_PARTS})
    return {
        name: subprocess.run(
            [sys.executable, "-c", probe],
            env=_child_env(tmp_path),
            cwd=str(tmp_path),
            capture_output=True,
            check=True,
            timeout=FALLBACK_TIMEOUT_SECS,
            **UTF8_TEXT,
        ).stdout.splitlines()
        for name, probe in probes.items()
    }


def test_importing_the_facade_loads_only_the_backend_registry(
    fresh_imports: dict[str, list[str]],
) -> None:
    first, used = fresh_imports["facade"]
    loaded = ast.literal_eval(first)
    assert "kiro_crew.agent_sdk.backends" in loaded
    assert [m for m in loaded if not m.startswith("kiro_crew.agent_sdk.backends")] == []
    assert used == "True"


@pytest.mark.parametrize("module", _REGISTRY_PARTS)
def test_each_registry_part_imports_first_in_a_fresh_process(
    module: str, fresh_imports: dict[str, list[str]]
) -> None:
    """A caller may import a part before anything else; the facade loads the registry first."""
    assert fresh_imports[module] == ["ok"]
