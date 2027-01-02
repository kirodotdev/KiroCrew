"""Tests for the local gate's ``--tree-scans`` tier (``run_scoped_tests.tree_scan_tier``).

A guard over a whole tree names no changed file, so the related set never reaches it.
The tier adds those guards before a push: the whole-tree guards for any change outside
``website/``, for a ``test/`` change the gates CI's leaf-test lane runs beside a test
edit, and for a change under ``website/`` the frontend specs that list a directory
(``run_scoped_tests.frontend_tree_scan_tier``). These tests pin which guards each diff
shape brings, on both entry points (``local-gate.py --tree-scans`` and the prepare-pr
floor's backend and frontend gates).
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO_ROOT / "scripts" / "local-gate.py"


def _load_gate():
    spec = importlib.util.spec_from_file_location("local_gate", _SCRIPT)
    assert spec and spec.loader, "could not build an import spec for the gate"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gate():
    return _load_gate()


@pytest.fixture(autouse=True)
def _frontend_toolchain_present(gate, _floor_monkeypatch):
    """A plan under test must not depend on whether this host has Node or ran ``npm ci``."""
    _floor_monkeypatch.setattr(gate, "frontend_install_problem", lambda: None)
    _floor_monkeypatch.setattr(
        importlib.import_module("run_scoped_tests"),
        "_node_launcher",
        lambda name: f"/usr/bin/{name}",
    )


@pytest.fixture(autouse=True)
def _no_failure_history(_floor_monkeypatch):
    """The tier also brings tests that failed lately, a list that changes with every refresh."""
    _floor_monkeypatch.setattr(
        importlib.import_module("run_scoped_tests"), "past_failures", lambda _surface: {}
    )


def _args(**overrides):
    defaults = {
        "base": "origin/main",
        "dry_run": True,
        "full": False,
        "tree_scans": False,
        # The tier by name and reference, which a clone without CI's record runs.
        "no_record": True,
        "budget_minutes": "0",
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


@pytest.fixture
def collect_ignore_helpers():
    return importlib.import_module("platform_collect_ignore_helpers")


def test_the_tree_scan_set_is_read_from_how_a_test_reads_the_tree(
    tmp_path, monkeypatch, collect_ignore_helpers
) -> None:
    """A test reading ``src/`` through source_corpus or walking a ``src`` root is a
    whole-tree guard; a test that reads one named file is not."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    root = tmp_path / "repo"
    tests = {
        "test/test_corpus_guard.py": "from source_corpus import iter_source_texts\n",
        "test/test_words_guard.py": "files = source_corpus.texts_with('create=True')\n",
        "test/test_walk_guard.py": "SRC = ROOT / 'src'\nfiles = sorted(SRC.rglob('*.py'))\n",
        "test/test_one_file.py": "TEXT = (ROOT / 'src' / 'kiro_crew' / 'a.py').read_text()\n",
        "test/test_module_root_guard.py": (
            "import kiro_crew\nroot = Path(kiro_crew.__file__).parent\nfiles = list(root.rglob('*.py'))\n"
        ),
        "test/test_marked_guard.py": (
            "import pytest\nfrom scan_helpers import offenders\n"
            'pytestmark = pytest.mark.xdist_group(name="tree_scan_marked")\n'
        ),
    }
    for rel, text in tests.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    assert selector.tree_scan_targets(root) == [
        "test/test_corpus_guard.py",
        "test/test_marked_guard.py",
        "test/test_module_root_guard.py",
        "test/test_walk_guard.py",
        "test/test_words_guard.py",
    ]


def test_a_guard_that_hands_its_walk_to_a_helper_is_in_the_tree_scan_set(
    monkeypatch, collect_ignore_helpers
) -> None:
    """``test_core_auto_research_decoupling.py`` scans ``src/`` through
    ``core_app_independence``, so its own text neither walks nor reads the corpus;
    its ``tree_scan_*`` xdist group is what names it a whole-tree guard."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    assert "test/test_core_auto_research_decoupling.py" in selector.tree_scan_targets()


def test_a_src_change_brings_the_import_boundary_guard_into_the_tree_scan_tier(
    gate, monkeypatch, collect_ignore_helpers
) -> None:
    """The reported shape, on the real tree: a new import in
    ``cron_script_mcp.py`` broke ``test_hooks_composition_contract.py``, which scans
    every source file and names none of them. With ``--tree-scans`` any ``src/``
    change runs it; without the flag the plan is unchanged."""
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    guard = "test/test_hooks_composition_contract.py"
    monkeypatch.setattr(gate, "changed_files", lambda base: ["src/kiro_crew/cron_script_mcp.py"])
    plan = gate.build_plan(_args(tree_scans=True))
    # Prefix match: a set past ``ARGV_CHAR_LIMIT`` runs as "<label> 1/2", "<label> 2/2".
    tier = [cmd for label, cmd, _cwd in plan.commands if label.startswith("backend (tree scans)")]
    related = [cmd for label, cmd, _cwd in plan.commands if label.startswith("backend (related)")]
    assert any(guard in cmd for cmd in tier + related)
    assert not any(guard in cmd for cmd in related), "the guard is not expected in the related set"
    plain = gate.build_plan(_args())
    assert not any(label.startswith("backend (tree scans)") for label, _cmd, _cwd in plain.commands)


@pytest.fixture
def leaf_lane():
    """CI's leaf-test selector, with its checkout index dropped afterwards, as
    ``test_leaf_test_scope.py`` drops it, so the worker does not keep it."""
    leaf = importlib.import_module("leaf_test_scope")
    yield leaf
    leaf._checkout_index.cache_clear()


def _tree_scan_commands(plan) -> list[list[str]]:
    return [cmd for label, cmd, _cwd in plan.commands if label.startswith("backend (tree scans)")]


@pytest.mark.xdist_group(name="tree_scan_local_gate_test_tree")
def test_a_test_only_change_brings_the_conftest_patch_guard_into_the_tree_scan_tier(
    gate, monkeypatch, collect_ignore_helpers, leaf_lane
) -> None:
    """A diff of a conftest part, a test and a doc, on the real tree: the tier holds
    ``test_conftest_parts_reach.py``, which reads every test-tree file and names none of
    them, and the related set does not."""
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    guard = "test/test_conftest_parts_reach.py"
    diff = [
        "docs/system-specs/common/testing-conventions.md",
        "test/conftest_floor_determinism.py",
        "test/test_package_attr_floor_imports.py",
    ]
    monkeypatch.setattr(gate, "changed_files", lambda base: diff)
    plan = gate.build_plan(_args(tree_scans=True))
    related = [cmd for label, cmd, _cwd in plan.commands if label.startswith("backend (related)")]
    assert any(guard in cmd for cmd in _tree_scan_commands(plan)), plan.notes
    assert not any(guard in cmd for cmd in related), "the guard is not expected in the related set"


@pytest.mark.xdist_group(name="tree_scan_local_gate_test_tree")
def test_the_tree_scan_tier_runs_every_gate_ci_runs_beside_a_leaf_test_edit(
    monkeypatch, collect_ignore_helpers, leaf_lane
) -> None:
    """CI answers a modify-only edit of a leaf test with the edit and ``leaf_test_scope``'s
    gates, not the suite. The tier for that diff holds every gate the related set lacks, so
    the local gate cannot pass a leaf edit that CI's leaf lane then fails."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    gates = set(leaf_lane.corpus_gates(leaf_lane.REPO_ROOT))
    edit = next(
        (
            f"test/{path.name}"
            for path in sorted((_REPO_ROOT / "test").glob("test_*.py"))
            if f"test/{path.name}" not in gates
            and not leaf_lane.importers_of({path.stem}, leaf_lane.REPO_ROOT)
            and not leaf_lane.mentions_of({path.stem}, leaf_lane.REPO_ROOT)
        ),
        None,
    )
    assert edit, "no leaf test in this repo that CI's leaf lane accepts an edit of"
    verdict, reason = leaf_lane.classify({edit: "M"})
    assert verdict is not None, reason
    _changed, ci_gates = verdict
    related, _verdict = selector.related_targets("backend", [edit])
    tier, _note = selector.tree_scan_tier([edit], related)
    assert set(ci_gates) - set(related) <= set(tier)


#: Stand-ins for the guard sets, so each diff shape's tier is read without a tree walk.
_TREE_GUARD = "test/test_tree_guard.py"
_TEST_TREE_GATE = "test/test_test_tree_gate.py"
_UNCOLLECTED_GATE = "test/test_uncollected_gate.py"


@pytest.fixture
def guard_sets(monkeypatch, collect_ignore_helpers):
    """One whole-tree guard and two leaf-lane gates (one the platform does not collect)
    stand in for the real sets; the list it returns records the paths of each gate call."""
    selector = importlib.import_module("run_scoped_tests")
    leaf = importlib.import_module("leaf_test_scope")
    asked: list[list[str]] = []

    def gates_for(paths: list[str]) -> list[str]:
        asked.append(list(paths))
        return [_TEST_TREE_GATE, _UNCOLLECTED_GATE]

    monkeypatch.setattr(selector, "tree_scan_targets", lambda: [_TREE_GUARD])
    monkeypatch.setattr(leaf, "gates_for", gates_for)
    monkeypatch.setattr(
        collect_ignore_helpers, "PLATFORM_IGNORED", frozenset({_UNCOLLECTED_GATE[len("test/") :]})
    )
    return selector, asked


@pytest.mark.parametrize(
    ("diff", "tier", "asked", "note"),
    [
        pytest.param(
            ["src/kiro_crew/session.py"], [_TREE_GUARD], [], "1 whole-tree guard", id="src"
        ),
        pytest.param(
            ["test/test_session.py"],
            [_TEST_TREE_GATE, _TREE_GUARD],
            [["test/test_session.py"]],
            "with the gates CI's leaf-test lane runs",
            id="test-only",
        ),
        pytest.param(["docs/README.md"], [_TREE_GUARD], [], "1 whole-tree guard", id="docs-only"),
        pytest.param(
            [".github/workflows/ci.yml"], [_TREE_GUARD], [], "1 whole-tree guard", id="meta"
        ),
        pytest.param(
            ["src/kiro_crew/session.py", "test/fixtures/x.json", "website/src/App.tsx"],
            [_TEST_TREE_GATE, _TREE_GUARD],
            [["test/fixtures/x.json"]],
            "with the gates CI's leaf-test lane runs",
            id="src-test-and-frontend",
        ),
        pytest.param(["website/src/App.tsx"], [], [], "none needed", id="frontend-only"),
        pytest.param(["temp-screenshots/a/shot.png"], [], [], "none needed", id="evidence-only"),
    ],
)
def test_each_diff_shape_brings_the_guards_that_read_what_it_changed(
    guard_sets, diff, tier, asked, note
) -> None:
    """A whole-tree guard reads the whole checkout or the test trees, not only ``src/``, so
    every path outside ``website/`` brings the guards, and only ``test/`` paths ask for the
    leaf-lane gates. A frontend-only diff brings neither: CI then runs only its
    cross-surface set on the backend, which the related set already holds."""
    selector, gates_asked = guard_sets
    got, got_note = selector.tree_scan_tier(diff, related=[])
    assert got == tier
    assert gates_asked == asked
    assert note in got_note


def test_the_tree_scan_tier_leaves_out_what_the_related_set_runs(guard_sets) -> None:
    selector, _asked = guard_sets
    tier, note = selector.tree_scan_tier(["test/test_session.py"], related=[_TREE_GUARD])
    assert tier == [_TEST_TREE_GATE]
    assert note.startswith("tree scans: 1 whole-tree guard file(s) not already related")


def test_a_corpus_gate_scan_that_finds_nothing_fails_the_tier_closed(
    guard_sets, monkeypatch
) -> None:
    """No corpus gate at all means the derivation broke, so the tier refuses to run
    rather than quietly dropping every gate CI's leaf lane runs."""
    selector, _asked = guard_sets
    monkeypatch.setattr(importlib.import_module("leaf_test_scope"), "gates_for", lambda paths: None)
    with pytest.raises(selector.SelectionUntrustworthy, match="corpus-gate derivation"):
        selector.tree_scan_tier(["test/test_session.py"], related=[])


def test_the_backend_gate_adds_the_tree_scan_tier_it_is_asked_for(
    monkeypatch, collect_ignore_helpers
) -> None:
    """``run_scoped_tests.py --surface backend --tree-scans`` is the prepare-pr floor's
    backend gate. A change to ``cron_turn.py`` alone never selects the guard that pins
    the names code outside the messaging pipeline imports from it, so only the tier
    runs it, after the related set."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(collect_ignore_helpers, "PLATFORM_IGNORED", frozenset())
    monkeypatch.setattr(selector, "resolve_base", lambda base: base)
    changed = ["src/kiro_crew/slack/gateway_runtime/cron_turn.py"]
    monkeypatch.setattr(selector, "changed_files", lambda base: changed)
    guard = "test/test_channel_turn_structure.py"
    related, _verdict = selector.plan("backend", "origin/main")
    targets, verdict = selector.plan("backend", "origin/main", tree_scans=True)
    assert guard not in related
    assert guard in targets
    assert targets[: len(related)] == related
    assert "whole-tree guard file(s) not already related" in verdict


def test_the_backend_gate_adds_the_leaf_lane_gates_for_a_test_only_diff(
    guard_sets, monkeypatch
) -> None:
    """The prepare-pr floor's backend gate reads the same tier, after the related set."""
    selector, asked = guard_sets
    monkeypatch.setattr(selector, "resolve_base", lambda base: base)
    monkeypatch.setattr(selector, "changed_files", lambda base: ["test/test_session.py"])
    monkeypatch.setattr(
        selector,
        "related_targets",
        lambda surface, paths: (["test/test_session.py"], "related: 1 test file(s)"),
    )
    targets, verdict = selector.plan("backend", "origin/main", tree_scans=True)
    assert targets == ["test/test_session.py", _TEST_TREE_GATE, _TREE_GUARD]
    assert asked == [["test/test_session.py"]]
    assert "; tree scans: 2 whole-tree guard file(s) not already related" in verdict


def test_the_frontend_tree_scan_set_is_read_from_how_a_spec_reads_the_tree(tmp_path) -> None:
    """A spec that lists a directory, or imports a ``website/`` module that does (a test
    helper or a build script), reads files it never names; a spec that reads one named
    file does not, and neither does one that imports a product module whose comment
    mentions a glob, or anything in the Electron shell's package."""
    selector = importlib.import_module("run_scoped_tests")
    root = tmp_path / "repo"
    files = {
        "website/src/test/walk.test.ts": "import { readdirSync } from 'node:fs'\nreaddirSync(SRC)\n",
        "website/src/i18n/globbed.test.ts": "const all = import.meta.glob('./locales/*.json')\n",
        "website/src/test/tree.ts": (
            "import { readdirSync } from 'node:fs'\nexport const pages = () => readdirSync(DIR)\n"
        ),
        "website/src/pages/Page.owners.test.tsx": "import { pages } from '../test/tree'\n",
        "website/src/pages/Aliased.test.ts": "import { pages } from '@/test/tree.ts'\n",
        "website/src/test/oneFile.test.ts": (
            "import { readFileSync } from 'node:fs'\nreadFileSync(join(SRC, 'App.tsx'))\n"
        ),
        "website/src/lib/lazy.ts": "// loads `import.meta.glob('./x/*.json')` lazily\n",
        "website/src/lib/lazy.test.ts": "import { load } from './lazy'\n",
        "website/src/test/plain.test.tsx": "import { render } from '@testing-library/react'\n",
        "website/scripts/extract.ts": (
            "import fs from 'node:fs'\nexport const rows = (dir) => fs.readdirSync(dir)\n"
        ),
        "website/src/test/registry.test.ts": "import { rows } from '../../scripts/extract'\n",
        "website/electron/walk.js": "const fs = require('fs')\nfs.readdirSync(DIR)\n",
        "website/src/test/shell.test.ts": "import { x } from '../../electron/walk'\n",
    }
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    assert selector.frontend_tree_scan_targets(root) == [
        "src/i18n/globbed.test.ts",
        "src/pages/Aliased.test.ts",
        "src/pages/Page.owners.test.tsx",
        "src/test/registry.test.ts",
        "src/test/walk.test.ts",
    ]


#: A stand-in for the directory-listing spec set, so a diff shape is read without a tree walk.
_LISTING_SPEC = "src/test/listing.test.ts"


@pytest.mark.parametrize(
    ("diff", "tier", "note"),
    [
        pytest.param(
            ["website/src/App.tsx"], [_LISTING_SPEC], "1 directory-listing spec", id="frontend"
        ),
        pytest.param(
            ["website/src/App.tsx", "src/kiro_crew/session.py"],
            [_LISTING_SPEC],
            "1 directory-listing spec",
            id="both-surfaces",
        ),
        pytest.param(["src/kiro_crew/session.py"], [], "none needed", id="backend-only"),
        pytest.param([".github/workflows/ci.yml"], [], "none needed", id="meta-only"),
    ],
)
def test_each_diff_shape_brings_the_frontend_specs_that_list_what_it_changed(
    monkeypatch, diff, tier, note
) -> None:
    """Only a change under ``website/`` brings the directory-listing specs: a diff with
    nothing there is run on the frontend through CI's cross-surface set alone."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(selector, "frontend_tree_scan_targets", lambda: [_LISTING_SPEC])
    got, got_note = selector.frontend_tree_scan_tier(diff, related=[])
    assert got == tier
    assert got_note.startswith("frontend tree scans: ")
    assert note in got_note


def test_the_frontend_tree_scan_tier_leaves_out_what_the_related_set_runs(monkeypatch) -> None:
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(selector, "frontend_tree_scan_targets", lambda: [_LISTING_SPEC])
    tier, note = selector.frontend_tree_scan_tier(["website/src/App.tsx"], related=[_LISTING_SPEC])
    assert tier == []
    assert "0 directory-listing spec file(s) not already related" in note


def test_a_panel_change_brings_the_settings_config_key_ratchet_into_the_tree_scan_tier(
    gate, monkeypatch
) -> None:
    """The reported shape, on the real tree: a new unkeyed ``SettingsToggle`` in
    ``ComputerUsePanel.tsx`` failed ``settingsConfigKey.test.ts`` in CI after the local
    gate passed. That spec lists every ``.tsx`` under ``website/src`` and imports no
    panel, so only the tier runs it; without the flag the plan is unchanged. The same
    diff also breaks ``settingsRegistry.test.ts``, which reaches every settings panel
    through ``website/scripts/settingsExtract.ts``."""
    specs = [
        "src/test/settingsConfigKey.test.ts",
        "src/components/commandPalette/providers/settingsRegistry.test.ts",
    ]
    diff = ["website/src/pages/settings/ComputerUsePanel.tsx"]
    monkeypatch.setattr(gate, "changed_files", lambda base: diff)
    plan = gate.build_plan(_args(tree_scans=True))
    tier = [cmd for label, cmd, _cwd in plan.commands if label.startswith("frontend (tree scans)")]
    related = [cmd for label, cmd, _cwd in plan.commands if label.startswith("frontend (related)")]
    for spec in specs:
        assert any(spec in cmd for cmd in tier), (spec, plan.notes)
        assert not any(spec in cmd for cmd in related), f"{spec} is not expected in the related set"
    plain = gate.build_plan(_args())
    assert not any(
        label.startswith("frontend (tree scans)") for label, _cmd, _cwd in plain.commands
    )


def test_the_frontend_gate_adds_the_tree_scan_tier_it_is_asked_for(monkeypatch) -> None:
    """``run_scoped_tests.py --surface frontend --tree-scans`` is the prepare-pr floor's
    frontend gate. It reads the frontend tier, after the related set."""
    selector = importlib.import_module("run_scoped_tests")
    monkeypatch.setattr(selector, "resolve_base", lambda base: base)
    monkeypatch.setattr(selector, "changed_files", lambda base: ["website/src/App.tsx"])
    monkeypatch.setattr(
        selector,
        "related_targets",
        lambda surface, paths: (["src/test/App.test.tsx"], "related: 1 test file(s)"),
    )
    monkeypatch.setattr(selector, "frontend_tree_scan_targets", lambda: [_LISTING_SPEC])
    targets, verdict = selector.plan("frontend", "origin/main", tree_scans=True)
    assert targets == ["src/test/App.test.tsx", _LISTING_SPEC]
    assert "; frontend tree scans: 1 directory-listing spec file(s) not already related" in verdict
