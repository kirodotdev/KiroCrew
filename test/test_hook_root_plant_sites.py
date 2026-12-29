"""A test module that plants a hook script plants it under an admitted root.

``kiro_hooks._validate_hook_command`` refuses a hook path that holds a space, ``(``,
``)``, ``~`` or other shell syntax, and a hook a test plants under pytest's ``tmp_path``
inherits every character of the run's ``TMPDIR``. Under such a ``TMPDIR`` the planted hook
never loads: a test that expects it loaded fails, and one that expects it refused passes
without reaching its branch. ``hook_root_helpers`` gives a module a ``tmp_path`` the class
admits and moves the default hooks folder inside it, through two fixtures the module
imports.

The scan reads every test module that makes a file executable (a ``chmod`` whose mode can
set an execute bit) and feeds the user-hook merge: it names one of the merge's entry
points or ``_DEFAULT_KIRO_HOOKS_DIR``, or holds a ``kiro_hooks`` or ``kiro_hooks_dir``
config key. Such a module must import both fixtures from ``hook_root_helpers`` at module
level, where pytest registers them for every test in it.

Candidates are narrowed by a NAME, ``chmod``; within a candidate the config keys are read
from the tree, so a key spelled with escapes or adjacent literals still counts. A module
that plants only through another module's helper makes no ``chmod`` of its own, so the
scan cannot see it.
"""

from __future__ import annotations

import ast
import tempfile
import textwrap
import unicodedata
from functools import lru_cache
from pathlib import Path

import hook_root_helpers
import pytest
import source_corpus
from hook_root_helpers import admitted_hook_root, admitted_tmp_path_fixture, hook_plant_root_fixture
from tmpdir_helpers import short_tmp_base

from kiro_crew import agent
from kiro_crew.agent_materialization import kiro_hooks

pytestmark = pytest.mark.xdist_group(name="tree_scan_hook_root_plant_sites")

THIS_FILE = Path(__file__).name
HELPERS = hook_root_helpers.__name__
#: The fixtures a hook-planting module imports, by the name it imports them under.
FIXTURES = frozenset({admitted_tmp_path_fixture.__name__, hook_plant_root_fixture.__name__})
#: What a test spells to hand the user-hook merge a hook: its entry points, the default
#: hooks folder autoimport scans, and the config keys the merge reads.
MERGE_NAMES = frozenset(
    {
        kiro_hooks._validate_hook_command.__name__,
        kiro_hooks._merge_kiro_hooks.__name__,
        kiro_hooks._autoimport_kiro_hooks.__name__,
        kiro_hooks._apply_user_kiro_hooks.__name__,
        "_DEFAULT_KIRO_HOOKS_DIR",
    }
)
CONFIG_KEYS = frozenset({"kiro_hooks", "kiro_hooks_dir"})


def _feeds_the_hook_merge(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in MERGE_NAMES:
            return True
        if isinstance(node, ast.Attribute) and node.attr in MERGE_NAMES:
            return True
        if isinstance(node, ast.alias) and node.name.rpartition(".")[2] in MERGE_NAMES:
            return True
        if isinstance(node, ast.Constant) and node.value in CONFIG_KEYS:
            return True
    return False


def _named(call: ast.Call, name: str) -> bool:
    func = call.func
    return (isinstance(func, ast.Name) and func.id == name) or (
        isinstance(func, ast.Attribute) and func.attr == name
    )


def _can_make_executable(call: ast.Call) -> bool:
    """Whether *call* is a ``chmod`` whose mode can set an execute bit."""
    if not _named(call, "chmod"):
        return False
    func = call.func
    takes_the_path = isinstance(func, ast.Name) or (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "os"
    )
    args = call.args[1:] if takes_the_path else call.args
    mode = args[0] if args else next((k.value for k in call.keywords if k.arg == "mode"), None)
    if mode is None:
        return False
    bits = [n.value for n in ast.walk(mode) if isinstance(n, ast.Constant) and type(n.value) is int]
    # A mode built from names alone (``st_mode | stat.S_IXUSR``) may set one.
    return not bits or any(bit & 0o111 for bit in bits)


def _first_plant(tree: ast.Module) -> int | None:
    """The line of the first ``chmod`` in *tree* that can make a file executable."""
    lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _can_make_executable(node)
    ]
    return min(lines, default=None)


def _imports_the_fixtures(tree: ast.Module) -> bool:
    """Whether a module-level import binds both fixtures from ``hook_root_helpers``.

    pytest registers an imported fixture under its own fixture name, so an alias still
    counts. An import inside a function or class registers nothing for the module.
    """
    imported = {
        alias.name
        for statement in tree.body
        if isinstance(statement, ast.ImportFrom) and statement.module == HELPERS
        for alias in statement.names
    }
    return FIXTURES <= imported


def _can_plant(source: str) -> bool:
    return "chmod" in unicodedata.normalize("NFKC", source)


def _hook_plant(tree: ast.Module) -> int | None:
    """The first plant's line when *tree* plants a hook for the merge, else ``None``."""
    plant = _first_plant(tree)
    return plant if plant is not None and _feeds_the_hook_merge(tree) else None


def uncovered_plant(source: str) -> int | None:
    """The first plant's line when *source* plants a hook without the fixtures, else ``None``."""
    if not _can_plant(source):
        return None
    tree = ast.parse(source)
    plant = _hook_plant(tree)
    return None if plant is None or _imports_the_fixtures(tree) else plant


def _is_test_module(rel: str) -> bool:
    if rel.startswith("test/"):
        return True
    return rel.startswith("src/kiro_crew/apps/builtins/") and "/tests/" in rel


@lru_cache(maxsize=1)
def tree_scan() -> tuple[tuple[tuple[str, int], ...], int]:
    """The hook-planting modules without the fixtures, and how many such modules were read."""
    root = source_corpus.repo_root()
    found: list[tuple[str, int]] = []
    readers = 0
    with source_corpus.untraced():
        for path in source_corpus.repo_files_named(".py"):
            rel = path.relative_to(root).as_posix()
            # This module's planted sources are violations on purpose.
            if not _is_test_module(rel) or path.name == THIS_FILE:
                continue
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if not _can_plant(source):
                continue
            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue
            plant = _hook_plant(tree)
            if plant is None:
                continue
            readers += 1
            if not _imports_the_fixtures(tree):
                found.append((rel, plant))
    return tuple(found), readers


def test_every_hook_planting_module_plants_under_an_admitted_root() -> None:
    uncovered, _readers = tree_scan()
    offenders = [f"{rel}:{line}" for rel, line in uncovered]
    assert not offenders, (
        "these test modules plant a hook script for the user-hook merge under pytest's "
        "tmp_path, so under a TMPDIR whose path holds a character the hook-path class "
        "refuses the hook can never load. Import both fixtures at module level: "
        "from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture"
        "  # noqa: F401\n" + "\n".join(offenders)
    )


def test_the_scan_reads_the_hook_tests_of_the_tree() -> None:
    """A scan that matched no module would pass while reading nothing."""
    _uncovered, readers = tree_scan()
    assert readers >= 3


_IMPORT = "from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture\n"
_PLANTS = textwrap.dedent("""\
    from kiro_crew.agent import _apply_user_kiro_hooks

    def _hook(tmp_path):
        script = tmp_path / "hooks" / "hook.sh"
        script.chmod(0o755)
""")


def test_a_module_that_plants_without_the_fixtures_is_flagged_at_its_first_plant() -> None:
    assert uncovered_plant(_PLANTS) == 5


def test_a_module_that_imports_both_fixtures_is_covered() -> None:
    assert uncovered_plant(_IMPORT + _PLANTS) is None
    aliased = _IMPORT.replace("fixture\n", "fixture as plant_root\n")
    assert uncovered_plant(aliased + _PLANTS) is None


@pytest.mark.parametrize(
    "imports",
    [
        pytest.param(
            "from hook_root_helpers import hook_plant_root_fixture\n", id="one-fixture-only"
        ),
        pytest.param(_IMPORT.replace("hook_root_helpers", "agent_helpers"), id="other-module"),
        pytest.param("def _late():\n    " + _IMPORT, id="inside-a-function"),
        pytest.param("class TestX:\n    " + _IMPORT, id="inside-a-class"),
        pytest.param("import hook_root_helpers\n", id="module-import"),
    ],
)
def test_an_import_that_registers_no_module_fixture_does_not_count(imports: str) -> None:
    source = imports + "\n\n" + _PLANTS
    assert uncovered_plant(source) == source.splitlines().index("    script.chmod(0o755)") + 1


@pytest.mark.parametrize(
    "plant",
    [
        pytest.param("os.chmod(tmp_path / 'a.sh', 0o700)", id="os-chmod"),
        pytest.param("(tmp_path / 'b.sh').chmod(mode=0o750 if True else 0o640)", id="mode-kw"),
        pytest.param("script.chmod(script.stat().st_mode | stat.S_IXUSR)", id="name-built-mode"),
    ],
)
def test_each_way_of_making_a_file_executable_is_a_plant(plant: str) -> None:
    source = f"import os\nimport stat\nROOT = agent._DEFAULT_KIRO_HOOKS_DIR\n\n{plant}\n"
    assert uncovered_plant(source) == 5


@pytest.mark.parametrize(
    "feed",
    [
        pytest.param("from kiro_crew.agent import _merge_kiro_hooks", id="entry-import"),
        pytest.param("CONFIG = {'kiro\\x5fhooks': {}}", id="escaped-config-key"),
        pytest.param("CONFIG = {'kiro_' 'hooks_dir': '/srv'}", id="adjacent-config-key"),
        pytest.param("ROOT = agent._DEFAULT_KIRO_HOOKS_DIR", id="hooks-dir-attribute"),
    ],
)
def test_each_way_a_module_feeds_the_merge_is_read(feed: str) -> None:
    assert uncovered_plant(f"{feed}\n\ndef _hook(path):\n    path.chmod(0o755)\n") == 4


def test_a_module_that_feeds_no_hook_merge_or_makes_nothing_executable_is_not_read() -> None:
    assert uncovered_plant("def _fake_cli(path):\n    path.chmod(0o755)\n") is None
    read_only = "from kiro_crew.agent import _apply_user_kiro_hooks\n\n"
    read_only += "def _data(path):\n    path.chmod(0o644)\n"
    assert uncovered_plant(read_only) is None


def _short_base() -> Path:
    """Where ``admitted_hook_root`` makes its directory: ``mkdtemp``'s own fallback included."""
    return Path(short_tmp_base() or tempfile.gettempdir()).resolve()


def test_this_module_plants_and_scans_under_its_admitted_root(
    tmp_path: Path, hook_plant_root: Path
) -> None:
    """The fixtures hold under whatever TMPDIR runs this, the reason they exist."""
    assert tmp_path == hook_plant_root
    assert tmp_path.is_dir()
    assert kiro_hooks._SAFE_PATH_RE.match(str(tmp_path))
    assert _short_base() in tmp_path.parents
    assert agent._DEFAULT_KIRO_HOOKS_DIR == tmp_path / ".kiro" / "hooks"


def test_the_default_hooks_folder_moves_for_a_test_that_asks_for_no_fixture() -> None:
    """``hook_plant_root`` is autouse: a rescan test plants there without asking for it."""
    hooks = agent._DEFAULT_KIRO_HOOKS_DIR
    assert (hooks.parent.name, hooks.name) == (".kiro", "hooks")
    assert _short_base() in hooks.parents
    assert kiro_hooks._SAFE_PATH_RE.match(str(hooks))


def test_the_admitted_root_is_removed_on_exit() -> None:
    with admitted_hook_root() as root:
        (root / "hooks").mkdir()
        (root / "hooks" / "hook.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    assert not root.exists()


def test_a_root_the_class_refuses_fails_the_test_naming_the_character(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = tmp_path / "a(b"
    refused.mkdir()
    monkeypatch.setattr(hook_root_helpers, "short_tmp_base", lambda: str(refused))
    with pytest.raises(pytest.fail.Exception) as failed:
        with admitted_hook_root():
            pytest.fail("the body ran under a refused root")
    message = str(failed.value)
    assert "refuses '(' (U+0028)" in message
    assert f"made under {refused}" in message
    assert list(refused.iterdir()) == []
