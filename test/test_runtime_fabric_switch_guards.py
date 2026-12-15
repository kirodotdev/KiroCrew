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
#: The whole-tree tests below are red until the lanes land.
_DRAFT = pytest.mark.xfail(
    DATA.DRAFT_RED, reason="draft: red until every lane lands; set DRAFT_RED False then"
)


def _is_fabric(tmp_path: Path):
    return g.fabric_predicate(FAKE, src=tmp_path)


def _reads(source: str, tmp_path: Path, rel: str = REL) -> list:
    return g.scan_switch_reads(rel, textwrap.dedent(source), SEAMS, _is_fabric(tmp_path))


def _imports(source: str, tmp_path: Path, rel: str = REL) -> list:
    return g.scan_fabric_imports(rel, textwrap.dedent(source), _is_fabric(tmp_path))


def _rules(findings: list) -> list[tuple[int, str]]:
    return [(f.line, f.rule) for f in findings]


# ── Guard 1: switch reads ────────────────────────────────────────────────────────


def test_a_call_to_a_switch_proxy_is_a_switch_read(tmp_path: Path) -> None:
    proxies = {"_on": "kiro_crew.proxy_home"}
    src = """
    from kiro_crew import proxy_home as _home
    from kiro_crew.proxy_home import _on

    def h(a):
        return a if _home._on() else 0

    def k(a):
        return a if _on() else 0
    """
    found = g.scan_switch_reads(REL, textwrap.dedent(src), SEAMS, _is_fabric(tmp_path), proxies)
    assert [(x.rule, x.line) for x in found] == [("G1-not-a-seam", 6), ("G1-not-a-seam", 9)]


def test_every_switch_proxy_in_the_tree_is_listed() -> None:
    import ast

    found = {}
    for rel, src in g.iter_sources(None):
        if "runtime_fabric_on" not in src:
            continue
        for node in ast.parse(src).body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            body = [
                s
                for s in node.body
                if not isinstance(s, (ast.Import, ast.ImportFrom))
                and not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
            ]
            if (
                len(body) == 1
                and isinstance(body[0], ast.Return)
                and isinstance(body[0].value, ast.Call)
                and getattr(body[0].value.func, "id", getattr(body[0].value.func, "attr", ""))
                == "runtime_fabric_on"
            ):
                found[node.name] = g.module_of(rel)
    assert found == DATA.SWITCH_PROXIES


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


def test_an_import_under_a_listed_stored_copy_passes(tmp_path: Path) -> None:
    src = """
    class W:
        async def send(self):
            if not self._fabric:
                return 1
            from kiro_crew.fab import claim
        def idle(self):
            if self._holds:
                from kiro_crew.fab import give_back
    """
    copies = frozenset({"self._fabric", "self._holds"})
    assert g.scan_fabric_imports(REL, textwrap.dedent(src), _is_fabric(tmp_path), copies) == []
    assert len(_imports(src, tmp_path)) == 2


def test_a_walrus_switch_read_guards_its_branch_in_guards_2_and_4(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    def f(self, x):
        if fabric_on := runtime_fabric_on():
            from kiro_crew.fab import D
        fabric = D(self) if fabric_on else None
        if fabric and fabric.q(x):
            return 1
        return x + 1
    """
    assert _imports(src, tmp_path) == []
    assert (
        g.project(textwrap.dedent(src), "kiro_crew.main_mod", "f")
        == "def f(self, x):\n    return x + 1"
    )


def test_a_none_local_read_for_more_than_its_truth_is_kept() -> None:
    src = """
    def f(x):
        held = None
        if held is not None:
            held.close()
        return x
    """
    assert "held = None" in g.project(textwrap.dedent(src), "kiro_crew.m", "f")


def test_the_fabric_prefix_counts_like_the_suffix_but_not_for_main_code(tmp_path: Path) -> None:
    (tmp_path / "kiro_crew").mkdir()
    for name in ("fabric_wire", "fabric_texts"):
        (tmp_path / "kiro_crew" / f"{name}.py").write_text("")
    is_fabric = g.fabric_predicate(
        SimpleNamespace(
            FABRIC_ONLY={}, FABRIC_ONLY_PLANNED={}, SEAM_STUBS={"kiro_crew.fabric_texts": "L2"}
        ),
        src=tmp_path,
    )
    assert is_fabric("kiro_crew.fabric_wire") and not is_fabric("kiro_crew.fabric_texts")
    assert not is_fabric("kiro_crew.fabric_absent")


def test_an_exception_row_quiets_one_import_and_no_other(tmp_path: Path) -> None:
    src = """
    def wait(aw, busy=None):
        if busy is not None:
            from kiro_crew.fab import await_busy
    def other():
        from kiro_crew.fab import await_busy
    """
    rows = [("kiro_crew.main_mod", "wait", "kiro_crew.fab")]
    found = g.scan_fabric_imports(
        REL, textwrap.dedent(src), _is_fabric(tmp_path), frozenset(), rows
    )
    assert _rules(found) == [(6, "G2-unguarded-import")]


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


def test_main_tests_skips_source_paths_and_files_main_does_not_have() -> None:
    keep, skipped = g.runnable_main_tests(
        [
            "src/kiro_crew/cli.py",
            "test/conftest.py",
            "test/test_runtime_fabric_switch_guards.py",
            "test/test_cli.py",
        ],
        DATA.MAIN_BASE,
    )
    assert keep == ["test/test_cli.py"]
    assert [why.split(":")[0] for _, why in skipped] == [
        "not a test/**/test_*.py file",
        "not a test/**/test_*.py file",
        f"not on main at {DATA.MAIN_BASE}",
    ]


def test_judge_main_tests_sorts_ids_against_the_reviewed_list() -> None:
    known = (
        ("test/t.py::a", "OFF-BEHAVIOUR", "L1", "x"),
        ("test/t.py::b", "MOVED-SEAM", "L1", "patch target moved"),
        ("test/t.py::c", "UNKNOWN", "L2", "y"),
        ("test/other.py::d", "UNKNOWN", "L2", "not run"),
        ("test/t.py::e", "COPY-NAME", "L10", "renamed copy"),
    )
    out = g.judge_main_tests(
        {"test/t.py::a", "test/t.py::b", "test/t.py::new", "test/t.py::e"},
        {"test/t.py"},
        known,
        frozenset({"OFF-BEHAVIOUR", "UNKNOWN"}),
    )
    assert out == {
        "must_be_zero": ["test/t.py::a [L1 OFF-BEHAVIOUR]"],
        "new": ["test/t.py::new"],
        "allowed": ["test/t.py::b [L1 MOVED-SEAM: patch target moved]"],
        "now_pass": ["test/t.py::c [L2]"],
        "artifact": ["test/t.py::e"],
    }


def test_the_reviewed_list_gives_every_id_a_class_and_a_lane() -> None:
    classes = {"OFF-BEHAVIOUR", "UNKNOWN", "MOVED-SEAM", "HELPER", "RULED", "COPY-NAME"}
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


def test_the_switch_is_read_only_at_listed_seams() -> None:
    is_fabric = g.fabric_predicate(DATA)
    found = [
        f
        for rel, src in g.iter_sources(None)
        for f in g.scan_switch_reads(rel, src, DATA.SWITCH_SEAMS, is_fabric, DATA.SWITCH_PROXIES)
    ]
    found += g.stale_seams(DATA.SWITCH_SEAMS)
    assert not found, "\n".join(map(str, found))


def test_no_main_module_imports_a_fabric_module_off_the_on_branch() -> None:
    is_fabric = g.fabric_predicate(DATA)
    found = [
        f
        for rel, src in g.iter_sources(None)
        for f in g.scan_fabric_imports(
            rel,
            src,
            is_fabric,
            DATA.SWITCH_COPIES.get(g.module_of(rel), frozenset()),
            DATA.G2_EXCEPTIONS,
        )
    ]
    assert not found, "\n".join(map(str, found))


def test_a_switch_off_start_loads_no_fabric_module(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    loaded = g.off_start_modules(g.SRC, DATA.OFF_START_ENTRIES, home)
    found = g.judge_off_start(loaded, g.fabric_predicate(DATA))
    assert not found, "\n".join(map(str, found))


# ── Guard 4: the off projection ──────────────────────────────────────────────────

SEAM_SRC = '''
from kiro_crew.edition_locks import runtime_fabric_on


def f(a):
    """Doc."""
    if runtime_fabric_on():
        from kiro_crew.fab import f_on

        return f_on(a)
    return a + 1
'''
MAIN_SRC = 'def f(a):\n    """Main\'s doc."""\n    return a + 1\n'
G4 = SimpleNamespace(SWITCH_COPIES={})


def _tree(tmp_path: Path, source: str, name: str = "main_mod") -> Path:
    pkg = tmp_path / "src" / "kiro_crew"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / f"{name}.py").write_text(textwrap.dedent(source))
    return tmp_path


def _pinned(tmp_path: Path, source: str = SEAM_SRC, kind: str = "main", reason: str = "") -> dict:
    digest = g.digest_of(g.project(textwrap.dedent(source), "kiro_crew.main_mod", "f"))
    return {
        ("kiro_crew.main_mod", "f"): g.Row(
            "kiro_crew.main_mod", "f", digest, kind, "LX", reason, ""
        )
    }


def _g4(tmp_path: Path, source: str, rows: dict) -> list[tuple[str, str]]:
    found = g.check_projection({("kiro_crew.main_mod", "f")}, rows, G4, _tree(tmp_path, source))
    return [(f.rule, f.detail.split(":", 2)[1].strip()) for f in found]


def test_the_off_projection_of_a_seam_equals_mains_function() -> None:
    head = g.project(textwrap.dedent(SEAM_SRC), "kiro_crew.main_mod", "f")
    assert head == g.project(MAIN_SRC, "kiro_crew.main_mod", "f") == "def f(a):\n    return a + 1"


def test_a_pinned_seam_with_its_digest_passes(tmp_path: Path) -> None:
    assert _g4(tmp_path, SEAM_SRC, _pinned(tmp_path)) == []


def test_the_switch_read_forced_true_is_drift(tmp_path: Path) -> None:
    forced = SEAM_SRC.replace("if runtime_fabric_on():", "if True:")
    assert [r for r, _ in _g4(tmp_path, forced, _pinned(tmp_path))] == ["G4-drift"]


def test_the_switch_read_removed_is_drift(tmp_path: Path) -> None:
    removed = SEAM_SRC.replace("if runtime_fabric_on():", "if a:")
    assert [r for r, _ in _g4(tmp_path, removed, _pinned(tmp_path))] == ["G4-drift"]


def test_a_line_added_outside_the_on_branch_is_drift(tmp_path: Path) -> None:
    added = SEAM_SRC.replace("    return a + 1", "    a = a * 2\n    return a + 1")
    assert [r for r, _ in _g4(tmp_path, added, _pinned(tmp_path))] == ["G4-drift"]


def test_a_change_inside_the_on_branch_is_not_drift(tmp_path: Path) -> None:
    changed = SEAM_SRC.replace("return f_on(a)", "x = f_on(a, rank=2)\n        return x")
    assert _g4(tmp_path, changed, _pinned(tmp_path)) == []


def test_a_renamed_function_is_stale_and_a_seam_with_no_row_is_unpinned(tmp_path: Path) -> None:
    renamed = SEAM_SRC.replace("def f(a):", "def g(a):")
    assert [r for r, _ in _g4(tmp_path, renamed, _pinned(tmp_path))] == ["G4-stale"]
    assert [r for r, _ in _g4(tmp_path / "b", SEAM_SRC, {})] == ["G4-unpinned"]


def test_a_shaped_row_needs_a_reason(tmp_path: Path) -> None:
    rows = _pinned(tmp_path, kind="shaped", reason=g.TODO_REASON)
    assert [r for r, _ in _g4(tmp_path, SEAM_SRC, rows)] == ["G4-no-reason"]


def test_local_aliases_and_stored_copies_fold_off() -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    class Pool:
        def __init__(self):
            self._fabric = runtime_fabric_on()
            self.n = 1
        def run(self, a):
            fabric = runtime_fabric_on()
            if fabric or self._fabric:
                return None
            return a if not self._fabric else 0
    """
    copies = frozenset({"self._fabric"})
    assert (
        g.project(textwrap.dedent(src), "kiro_crew.m", "Pool.run", copies)
        == "def run(self, a):\n    return a"
    )
    assert (
        g.project(textwrap.dedent(src), "kiro_crew.m", "Pool.__init__", copies)
        == "def __init__(self):\n    self.n = 1"
    )


def test_a_finally_that_folds_away_leaves_the_try_body() -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    def f():
        try:
            work()
        finally:
            if runtime_fabric_on():
                release()
        done()
    """
    assert g.project(textwrap.dedent(src), "kiro_crew.m", "f") == "def f():\n    work()\n    done()"


def test_an_operand_before_the_switch_still_runs_off() -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    def f(x, slot):
        if save(slot) and runtime_fabric_on():
            share(slot)
        if x is not None and runtime_fabric_on():
            share(x)
        return x and runtime_fabric_on()
    """
    assert g.project(textwrap.dedent(src), "kiro_crew.m", "f") == (
        "def f(x, slot):\n    save(slot)\n    return x and False"
    )


def test_pin_keeps_a_shaped_reason_and_prints_a_main_row_that_stopped_being_main(
    tmp_path: Path, monkeypatch
) -> None:
    root = _tree(tmp_path, SEAM_SRC)
    main_now = {"text": MAIN_SRC}

    def fake_main(rev, module, qual, want=""):
        return f"{module}:{qual}", g.project(main_now["text"], module, qual)

    monkeypatch.setattr(g, "main_projection", fake_main)
    seams = {("kiro_crew.main_mod", "f")}
    rows, log = g.pin(seams, {}, G4, "m1", root)
    assert rows[("kiro_crew.main_mod", "f")].kind == "main" and log[0].startswith("new main")
    main_now["text"] = MAIN_SRC.replace("a + 1", "a + 2")
    rows, log = g.pin(seams, rows, G4, "m2", root)
    assert rows[("kiro_crew.main_mod", "f")].kind == "shaped"
    assert log == ["main -> shaped kiro_crew.main_mod:f: no longer main's at m2"]
    rows[("kiro_crew.main_mod", "f")].reason = "a ruled reason"
    main_now["text"] = MAIN_SRC
    rows, log = g.pin(seams, rows, G4, "m3", root)
    assert rows[("kiro_crew.main_mod", "f")].reason == "a ruled reason"
    assert rows[("kiro_crew.main_mod", "f")].kind == "shaped" and log[0].startswith(
        "shaped -> main?"
    )


def test_rows_round_trip_through_the_tsv(tmp_path: Path) -> None:
    rows = _pinned(tmp_path, kind="shaped", reason="why")
    g.write_rows(rows, tmp_path / "rows.tsv")
    assert g.read_rows(tmp_path / "rows.tsv") == rows


@_DRAFT
def test_every_seam_keeps_its_pinned_off_projection() -> None:
    seams = g.guard4_seams(REPO, DATA)
    found = g.check_projection(seams, g.read_rows(), DATA, REPO, DATA.MAIN_BASE)
    assert not found, "\n".join(map(str, found))
