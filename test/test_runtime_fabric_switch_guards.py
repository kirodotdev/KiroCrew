"""Guards that hold "Runtime Fabric switch off = main" (``scripts/rf_switch_guards.py``).

The unit tests run each rule on tiny synthetic sources. The whole-tree tests run the
three guards on this tree; they stay xfail while ``DRAFT_RED`` is set in
``test/runtime_fabric_guard_data.py``, because the lanes are still reworking. A lane
checks its own files with the script (``--paths`` / ``--lane``).
"""

from __future__ import annotations

import importlib.util
import sys
import textwrap
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load_guards() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "rf_switch_guards", REPO / "scripts" / "rf_switch_guards.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("rf_switch_guards", module)
    spec.loader.exec_module(module)
    return module


g = _load_guards()
DATA = g.load_data()

FAKE = SimpleNamespace(
    FABRIC_ONLY={"kiro_crew.fab": "LX", "kiro_crew.pkg.fab2": "LX"},
    FABRIC_ONLY_PLANNED={},
)
SEAMS = frozenset({("kiro_crew.main_mod", "f"), ("kiro_crew.main_mod", "Box.m")})
REL = "src/kiro_crew/main_mod.py"


def _is_fabric(tmp_path: Path):
    return g.fabric_predicate(FAKE, src=tmp_path)


def _reads(source: str, tmp_path: Path, rel: str = REL) -> list:
    return g.scan_switch_reads(rel, textwrap.dedent(source), SEAMS, _is_fabric(tmp_path))


def _imports(source: str, tmp_path: Path, rel: str = REL) -> list:
    return g.scan_fabric_imports(rel, textwrap.dedent(source), _is_fabric(tmp_path))


def _rules(findings: list) -> list[tuple[int, str]]:
    return [(f.line, f.rule) for f in findings]


# ── Guard 1: switch reads ────────────────────────────────────────────────────────


def test_a_read_at_a_listed_seam_passes(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on

    def f(a):
        if runtime_fabric_on():
            from kiro_crew.fab import f_on
            return f_on(a)
        return a

    class Box:
        def m(self):
            return 2048 if runtime_fabric_on() else 128
    """
    assert _reads(src, tmp_path) == []


def test_a_read_in_a_function_off_the_list_names_file_line_and_rule(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on

    def g():
        return runtime_fabric_on()
    """
    (finding,) = _reads(src, tmp_path)
    assert (finding.path, finding.line, finding.rule) == (REL, 5, "G1-not-a-seam")
    assert "kiro_crew.main_mod:g" in str(finding)


def test_a_module_level_cache_is_refused(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    _ON = runtime_fabric_on()
    """
    assert _rules(_reads(src, tmp_path)) == [(3, "G1-import-time")]


def test_a_read_in_a_class_body_is_import_time(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    class Box:
        ON = runtime_fabric_on()
    """
    assert _rules(_reads(src, tmp_path)) == [(4, "G1-import-time")]


@pytest.mark.parametrize(
    "decorator", ["functools.lru_cache(maxsize=1)", "functools.cache", "lru_cache"]
)
def test_a_cached_read_is_refused_even_at_a_seam(tmp_path: Path, decorator: str) -> None:
    src = f"""
    import functools
    from functools import lru_cache
    from kiro_crew.edition_locks import runtime_fabric_on

    @{decorator}
    def f():
        return runtime_fabric_on()
    """
    assert _rules(_reads(src, tmp_path)) == [(8, "G1-memo")]


def test_a_first_call_memo_into_a_global_is_refused_even_at_a_seam(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    _ON = None

    def f():
        global _ON
        if _ON is None:
            _ON = runtime_fabric_on()
        return _ON
    """
    assert _rules(_reads(src, tmp_path)) == [(8, "G1-memo")]


def test_every_spelling_of_the_switch_counts_as_a_read(tmp_path: Path) -> None:
    src = """
    import os
    import kiro_crew.edition_locks as el
    from kiro_crew import edition_locks
    from kiro_crew.edition_locks import RUNTIME_FABRIC, RUNTIME_FABRIC_ENV, preview_on, runtime_fabric_on as on
    second = on

    def g():
        '''Mentions KIROCREW_RUNTIME_FABRIC in prose only.'''
        return el.runtime_fabric_on(), edition_locks.runtime_fabric_on(), on()

    def h(cfg):
        return os.environ.get("KIROCREW_RUNTIME_FABRIC"), os.environ[RUNTIME_FABRIC_ENV], second()

    def k(cfg):
        return preview_on(RUNTIME_FABRIC, cfg) or preview_on(el.RUNTIME_FABRIC, cfg)
    """
    found = _reads(src, tmp_path)
    assert (
        _rules(found)
        == [(6, "G1-import-time")]
        + [(10, "G1-not-a-seam")] * 3
        + [(13, "G1-not-a-seam")] * 3
        + [(16, "G1-not-a-seam")] * 2
    )
    assert "RUNTIME_FABRIC read in kiro_crew.main_mod:k" in str(found[-1])


def test_fabric_only_modules_and_edition_locks_may_read_anywhere(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    _ON = runtime_fabric_on()
    """
    assert _reads(src, tmp_path, rel="src/kiro_crew/fab.py") == []
    assert _reads(src, tmp_path, rel="src/kiro_crew/edition_locks.py") == []


def test_a_seam_that_no_longer_exists_is_reported(tmp_path: Path) -> None:
    (tmp_path / "src" / "kiro_crew").mkdir(parents=True)
    (tmp_path / "src" / "kiro_crew" / "main_mod.py").write_text(
        "class Box:\n    def m(self):\n        pass\n"
    )
    assert g.stale_seams(SEAMS, root=tmp_path) == ["kiro_crew.main_mod:f: function not found"]


# ── Guard 2 (i): fabric imports ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body",
    [
        "if runtime_fabric_on():\n        from kiro_crew.fab import x\n        return x",
        "if not runtime_fabric_on():\n        return 1\n    from kiro_crew.fab import x\n    return x",
        "if not runtime_fabric_on():\n        return 1\n    else:\n        from kiro_crew.fab import x",
        "fabric = runtime_fabric_on()\n    if fabric and a:\n        from kiro_crew import fab",
        "if runtime_fabric_on():\n        import importlib\n        importlib.import_module('kiro_crew.fab')",
    ],
)
def test_an_import_in_the_on_branch_passes(tmp_path: Path, body: str) -> None:
    src = (
        "from kiro_crew.edition_locks import runtime_fabric_on\n\ndef f(a=None):\n    "
        + body
        + "\n"
    )
    assert _imports(src, tmp_path) == []


def test_a_type_checking_import_passes(tmp_path: Path) -> None:
    src = """
    from typing import TYPE_CHECKING
    if TYPE_CHECKING:
        from kiro_crew.fab import x
    """
    assert _imports(src, tmp_path) == []


def test_an_unguarded_lazy_import_is_refused(tmp_path: Path) -> None:
    src = """
    def f():
        from kiro_crew.fab import x
        return x
    """
    (finding,) = _imports(src, tmp_path)
    assert (finding.path, finding.line, finding.rule) == (REL, 3, "G2-unguarded-import")
    assert "kiro_crew.fab" in finding.detail


def test_an_import_after_a_switch_read_that_does_not_return_is_refused(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    def f():
        if not runtime_fabric_on():
            log()
        import kiro_crew.fab
    """
    assert _rules(_imports(src, tmp_path)) == [(6, "G2-unguarded-import")]


def test_a_top_level_import_is_refused_even_under_a_switch_read(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.pkg import fab2
    if runtime_fabric_on():
        from kiro_crew import fab
    """
    assert _rules(_imports(src, tmp_path)) == [
        (3, "G2-top-level-import"),
        (5, "G2-top-level-import"),
    ]


def test_a_relative_import_resolves_to_the_fabric_module(tmp_path: Path) -> None:
    src = "from .fab2 import x\n"
    assert _rules(_imports(src, tmp_path, rel="src/kiro_crew/pkg/main_mod.py")) == [
        (1, "G2-top-level-import")
    ]


def test_an_owner_table_naming_a_fabric_module_is_refused(tmp_path: Path) -> None:
    src = """
    '''Facade. Names kiro_crew.fab in prose, which is fine.'''
    _OWNERS = ("kiro_crew.main_parts", "kiro_crew.fab")
    """
    assert _rules(_imports(src, tmp_path)) == [(3, "G2-owner-table")]


def test_the_fabric_suffix_counts_only_for_a_module_that_exists(tmp_path: Path) -> None:
    (tmp_path / "kiro_crew").mkdir()
    (tmp_path / "kiro_crew" / "main_mod_fabric.py").write_text("")
    src = """
    from kiro_crew.edition_locks import freeze_runtime_fabric
    from kiro_crew import main_mod_fabric
    """
    assert _rules(_imports(src, tmp_path)) == [(3, "G2-top-level-import")]


# ── Guard 2 (ii): nothing fabric loads off ───────────────────────────────────────


def test_judge_off_start_names_fabric_and_unlisted_new_modules() -> None:
    is_fabric = g.fabric_predicate(FAKE, src=REPO / "src")
    found = g.judge_off_start(
        ["kiro_crew.a", "kiro_crew.fab", "kiro_crew.moved", "kiro_crew.new"],
        is_fabric,
        base_loaded=["kiro_crew.a"],
        allowed=frozenset({"kiro_crew.moved"}),
    )
    assert [(f.path, f.rule) for f in found] == [
        ("kiro_crew.fab", "G2-loaded-off"),
        ("kiro_crew.new", "G2-new-off"),
    ]


def test_the_off_start_probe_reports_what_a_fresh_interpreter_loaded(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "kiro_crew"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "fab.py").write_text("")
    (pkg / "entry.py").write_text(
        "import os\nif os.environ.get('KIROCREW_RUNTIME_FABRIC') != '0':\n    import kiro_crew.fab\n"
    )
    home = tmp_path / "home"
    home.mkdir()
    loaded = g.off_start_modules(tmp_path / "src", ["kiro_crew.entry"], home)
    assert loaded == ["kiro_crew", "kiro_crew.entry"]


# ── Guard 3: main's tests off ────────────────────────────────────────────────────


def test_main_copy_ids_map_back_to_the_original_file() -> None:
    copy = g.main_copy_name("test/metrics/test_x.py")
    assert copy == "test/metrics/test_x__on_main.py"
    assert g.original_id(f"{copy}::TestA::test_b[1]") == "test/metrics/test_x.py::TestA::test_b[1]"


def test_failed_ids_reads_junit_with_classes_and_dirs(tmp_path: Path) -> None:
    (tmp_path / "test" / "metrics").mkdir(parents=True)
    (tmp_path / "test" / "metrics" / "test_x__on_main.py").write_text("")
    junit = tmp_path / "j.xml"
    junit.write_text(
        "<testsuites><testsuite>"
        '<testcase classname="test.metrics.test_x__on_main.TestA" name="test_b[1]"><failure/></testcase>'
        '<testcase classname="test.metrics.test_x__on_main" name="test_c@some_group"><error/></testcase>'
        '<testcase classname="test.metrics.test_x__on_main" name="test_d[a@b]@grp"><failure/></testcase>'
        '<testcase classname="test.metrics.test_x__on_main" name="test_ok"/>'
        "</testsuite></testsuites>"
    )
    assert g.failed_ids(junit, root=tmp_path) == {
        "test/metrics/test_x.py::TestA::test_b[1]",
        "test/metrics/test_x.py::test_c",
        "test/metrics/test_x.py::test_d[a@b]",
    }


def test_judge_main_tests_sorts_ids_against_the_reviewed_list() -> None:
    known = (
        ("test/t.py::a", "OFF-BEHAVIOUR", "L1", "x"),
        ("test/t.py::b", "MOVED-SEAM", "L1", "patch target moved"),
        ("test/t.py::c", "UNKNOWN", "L2", "y"),
        ("test/other.py::d", "UNKNOWN", "L2", "not run"),
    )
    out = g.judge_main_tests(
        {"test/t.py::a", "test/t.py::b", "test/t.py::new"},
        {"test/t.py"},
        known,
        frozenset({"OFF-BEHAVIOUR", "UNKNOWN"}),
    )
    assert out == {
        "must_be_zero": ["test/t.py::a [L1 OFF-BEHAVIOUR]"],
        "new": ["test/t.py::new"],
        "allowed": ["test/t.py::b [L1 MOVED-SEAM: patch target moved]"],
        "now_pass": ["test/t.py::c [L2]"],
    }


def test_the_reviewed_list_gives_every_id_a_class_and_a_lane() -> None:
    classes = {"OFF-BEHAVIOUR", "UNKNOWN", "MOVED-SEAM", "HELPER"}
    assert DATA.MUST_BE_ZERO < classes
    for tid, cls, lane, why in DATA.GUARD3_KNOWN:
        assert "::" in tid and cls in classes and lane.startswith("L") and why, tid
    assert len({k[0] for k in DATA.GUARD3_KNOWN}) == len(DATA.GUARD3_KNOWN)


def test_the_module_lists_are_disjoint_and_exist() -> None:
    fabric, moved, stubs = set(DATA.FABRIC_ONLY), set(DATA.BYTE_MOVE), set(DATA.SEAM_STUBS)
    assert not (fabric & moved) and not (fabric & stubs) and not (moved & stubs)
    for name in fabric | moved | stubs:
        path = REPO / "src" / Path(*name.split("."))
        assert path.with_suffix(".py").is_file() or (path / "__init__.py").is_file(), name
    assert not (DATA.OFF_LOAD_ALLOWED & fabric)


# ── The guards on this tree (red until the lanes land) ───────────────────────────

_DRAFT = pytest.mark.xfail(
    DATA.DRAFT_RED, reason="draft: red until every lane lands; set DRAFT_RED False then"
)


@_DRAFT
def test_the_switch_is_read_only_at_listed_seams() -> None:
    is_fabric = g.fabric_predicate(DATA)
    found = [
        f
        for rel, src in g.iter_sources(None)
        for f in g.scan_switch_reads(rel, src, DATA.SWITCH_SEAMS, is_fabric)
    ]
    found += g.stale_seams(DATA.SWITCH_SEAMS)
    assert not found, "\n".join(map(str, found))


@_DRAFT
def test_no_main_module_imports_a_fabric_module_off_the_on_branch() -> None:
    is_fabric = g.fabric_predicate(DATA)
    found = [
        f for rel, src in g.iter_sources(None) for f in g.scan_fabric_imports(rel, src, is_fabric)
    ]
    assert not found, "\n".join(map(str, found))


@_DRAFT
def test_a_switch_off_start_loads_no_fabric_module(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    loaded = g.off_start_modules(g.SRC, DATA.OFF_START_ENTRIES, home)
    found = g.judge_off_start(loaded, g.fabric_predicate(DATA))
    assert not found, "\n".join(map(str, found))
