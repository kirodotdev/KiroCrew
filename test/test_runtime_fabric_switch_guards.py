"""Guards that hold "Runtime Fabric switch off = main" (``scripts/rf_switch_guards.py``).

The unit tests run each rule on tiny synthetic sources. The whole-tree tests run the
three guards on this tree; they stay xfail while ``DRAFT_RED`` is set in
``test/runtime_fabric_guard_data.py``, because the lanes are still reworking. A lane
checks its own files with the script (``--paths`` / ``--lane``).
"""

from __future__ import annotations

import ast
import importlib.util
import os
import sys
import textwrap
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from guard_child_bound import _children_end_first  # noqa: F401 -- autouse, by import

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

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


def _load_settings_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "rf_switch_guards_settings", REPO / "scripts" / "rf_switch_guards_settings.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gs = _load_settings_guard()


def _red(found: Iterable[object]) -> str:
    """A real-tree guard's failure text: each finding, then the spec section that says
    what the guard proves and how to clear it (M4)."""
    return (
        "\n".join(map(str, found)) + f"\n(what this guard proves and how to clear it: {g._gm.SPEC})"
    )


def _need_main() -> None:
    """For a check of the PIN (main's side of a row at MAIN_BASE): skip, naming MAIN_BASE,
    when this clone lacks it (CI's depth-2 merge holds it only while it is main's tip). It
    reads no tree, so any clone that holds MAIN_BASE gives CI's answer. Once this PR has
    landed the pins at MAIN_BASE guard nothing, so it skips naming the landing (M1)."""
    if (why := g._gm.landed(REPO, DATA.MAIN_BASE)) is not None:
        pytest.skip(why)
    if not gs.main_present(DATA.MAIN_BASE, REPO):
        pytest.skip(gs.main_missing(DATA.MAIN_BASE))


def _main_here() -> str:
    """For a check of the TREE against main: the main commit this tree holds (CI's first
    parent, else the newer of the merge-base with main and the main merged in), never
    the pin, so a merge of main past MAIN_BASE does not count main's edits as ours. Skips
    naming why it cannot be named."""
    held, why = g._gm.main_in_tree(REPO, DATA.MAIN_BASE)
    if held is None:
        pytest.skip(f"the main this tree holds is not named here: {why}")
    return held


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


def _is_switch_call(node: ast.AST, proxies: Mapping[str, str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    name = getattr(node.func, "id", getattr(node.func, "attr", ""))
    return name == "runtime_fabric_on" or name in proxies


def _carries_switch(
    value: ast.AST, proxies: Mapping[str, str], local: frozenset[str] = frozenset()
) -> bool:
    """*value* is the switch, or the switch in an ``and``/``or``/``not``/``bool()``, the
    test of an ``x if ... else y``, or a local assigned one of those (*local*)."""
    if _is_switch_call(value, proxies) or (isinstance(value, ast.Name) and value.id in local):
        return True
    if isinstance(value, ast.BoolOp):
        return any(_carries_switch(v, proxies, local) for v in value.values)
    if isinstance(value, ast.UnaryOp) and isinstance(value.op, ast.Not):
        return _carries_switch(value.operand, proxies, local)
    if isinstance(value, ast.IfExp):
        return _carries_switch(value.test, proxies, local)
    if isinstance(value, ast.Call) and getattr(value.func, "id", "") == "bool" and value.args:
        return _carries_switch(value.args[0], proxies, local)
    return False


def _switch_locals(fn: ast.AST, proxies: Mapping[str, str]) -> frozenset[str]:
    """Names *fn* assigns a switch-carrying value (``v = runtime_fabric_on() and x``)."""
    return frozenset(
        t.id
        for n in ast.walk(fn)
        if isinstance(n, ast.Assign) and _carries_switch(n.value, proxies)
        for t in n.targets
        if isinstance(t, ast.Name)
    )


def _switch_returners(
    module: str, src: str, proxies: Mapping[str, str]
) -> tuple[dict[str, str], set[tuple[str, str]]]:
    """(exact module-level proxies by name, every other function whose returned value
    carries the switch) in one source: methods and nested functions included."""
    exact: dict[str, str] = {}
    valued: set[tuple[str, str]] = set()
    tree = ast.parse(src)

    def walk(body: list[ast.stmt], prefix: str, top: bool) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, f"{prefix}{node.name}.", False)
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            qual = prefix + node.name
            rest = [
                s
                for s in node.body
                if not isinstance(s, (ast.Import, ast.ImportFrom))
                and not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
            ]
            if (
                top
                and len(rest) == 1
                and isinstance(rest[0], ast.Return)
                and rest[0].value is not None
                and _is_switch_call(rest[0].value, {})
            ):
                exact[node.name] = module
            elif top and _returns_none_off(rest):
                exact[node.name] = module  # ``runtime_fabric_gate``: None off, else a module
            elif any(
                isinstance(r, ast.Return)
                and r.value is not None
                and _carries_switch(r.value, proxies, _switch_locals(node, proxies))
                for r in ast.walk(node)
            ):
                valued.add((module, qual))
            walk(node.body, f"{qual}.", False)

    walk(tree.body, "", True)
    return exact, valued


def _returns_none_off(rest: list[ast.stmt]) -> bool:
    """``if runtime_fabric_on(): from x import m; return m`` then ``return None``: the
    module on, None off (``edition_locks.runtime_fabric_gate``), nothing else."""
    if len(rest) != 2 or not isinstance(rest[0], ast.If) or rest[0].orelse:
        return False
    on, last = rest[0], rest[1]
    if len(on.body) != 2 or not isinstance(on.body[0], ast.ImportFrom):
        return False
    bound = {a.asname or a.name for a in on.body[0].names}
    ret = on.body[1]
    return (
        _is_switch_call(on.test, {})
        and isinstance(ret, ast.Return)
        and isinstance(ret.value, ast.Name)
        and ret.value.id in bound
        and isinstance(last, ast.Return)
        and isinstance(last.value, ast.Constant)
        and last.value.value is None
    )


def _callers_by_name(name: str, is_fabric: Callable[[str], bool]) -> set[tuple[str, str]]:
    """Every main-module function that calls *name* (a bare name or an attribute)."""
    found: set[tuple[str, str]] = set()
    for rel, src in g.iter_sources(None):
        module = g.module_of(rel)
        if name not in src or is_fabric(module):
            continue
        tree = ast.parse(src)
        parents = g._parents(tree)
        names = {name} | {  # ``from m import name as alias``
            a.asname
            for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom)
            for a in n.names
            if a.name == name and a.asname
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", "")) in names
            ):
                found.add((module, g._qualname(g._scope_chain(node, parents))))
    return found


def test_every_switch_proxy_in_the_tree_is_listed() -> None:
    exact: dict[str, str] = {}
    valued: set[tuple[str, str]] = set()
    for rel, src in g.iter_sources(None):
        if "runtime_fabric_on" in src or any(p in src for p in DATA.SWITCH_PROXIES):
            e, v = _switch_returners(g.module_of(rel), src, DATA.SWITCH_PROXIES)
            exact.update(e)
            valued |= v
    # On it answers more than the switch; off it is False, as the fold reads it
    # (``test_mains_code_asks_one_entry_for_named_limits_and_off_reads_nothing``).
    exact["limit_lifted"] = "kiro_crew.edition_locks"
    assert exact == DATA.SWITCH_PROXIES, _red([f"{exact=}"])
    assert valued == DATA.SWITCH_VALUE_PROXIES, _red([f"{valued=}"])


def test_every_caller_of_a_switch_valued_function_is_pinned() -> None:
    """A function whose returned value is the switch AND something (``launch_hint``,
    ``tool_off``) is no proxy Guard 1 reads, so each main-module caller of it is a seam
    or an ``OFF_PINNED`` entry: Guard 4 then pins the caller's off projection. A fabric
    module's own is called from fabric modules only (Guard 2)."""
    is_fabric = g.fabric_predicate(DATA)
    pinned = set(DATA.SWITCH_SEAMS) | set(DATA.OFF_PINNED)
    loose = {
        (fn, caller)
        for home, fn in DATA.SWITCH_VALUE_PROXIES
        if not is_fabric(home)
        for caller in _callers_by_name(fn.rpartition(".")[2], is_fabric)
        if caller not in pinned
    }
    assert not loose, _red(
        f"{fn} is called in {module}:{qual}\n{g._rows.seam_hint(module, qual)}"
        for fn, (module, qual) in sorted(loose)
    )


def test_the_returner_scan_finds_a_method_and_the_boolean_shapes() -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on

    def proxy():
        return runtime_fabric_on()

    def hint(k):
        return runtime_fabric_on() and k in KEYS

    def neg():
        return not proxy()

    class Box:
        def on(self):
            return runtime_fabric_on()

        def wrapped(self):
            return bool(runtime_fabric_on() or self.x)

    def plain():
        return 1 if runtime_fabric_on() else 0

    def kept():
        v = runtime_fabric_on() and x
        return v

    def other():
        return 1 if ready else 0
    """
    exact, valued = _switch_returners("kiro_crew.m", textwrap.dedent(src), {"proxy": "m"})
    assert exact == {"proxy": "kiro_crew.m"}
    assert valued == {
        ("kiro_crew.m", "hint"),
        ("kiro_crew.m", "neg"),
        ("kiro_crew.m", "Box.on"),
        ("kiro_crew.m", "Box.wrapped"),
        ("kiro_crew.m", "plain"),
        ("kiro_crew.m", "kept"),
    }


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
    "head", ["def f(on=runtime_fabric_on()):", "@keep(runtime_fabric_on())\n    def f():"]
)
def test_a_read_in_a_seams_default_or_decorator_is_import_time(tmp_path: Path, head: str) -> None:
    src = f"""
    from kiro_crew.edition_locks import runtime_fabric_on
    {head}
        return on
    """
    assert _rules(_reads(src, tmp_path)) == [(3, "G1-import-time")]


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


def _small_checkout(root: Path) -> Path:
    """A checkout with a committed test file edited since, a staged file, an untracked
    file and an ignored one."""
    (root / "test").mkdir(parents=True)
    _git(root, "init", "-q")
    (root / ".gitignore").write_text("*.log\n")
    (root / "test" / "test_a.py").write_text("A = 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    (root / "test" / "test_a.py").write_text("A = 2\n")
    (root / "staged.txt").write_text("staged\n")
    _git(root, "add", "staged.txt")
    (root / "new.txt").write_text("new\n")
    (root / "ignored.log").write_text("ignored\n")
    return root


def test_guard3s_private_tree_holds_the_working_tree_and_writes_nothing_back(
    tmp_path: Path,
) -> None:
    """Main's copies are written into a private checkout: it holds the working tree as it
    stands (an uncommitted edit, a staged and an untracked file, no ignored one), with the
    same status, and a file written there never reaches the checkout. Nothing is left."""
    repo = _small_checkout(tmp_path / "repo")
    with g._g3.private_tree(repo) as tree:
        assert (tree / "test" / "test_a.py").read_text() == "A = 2\n"
        assert (tree / "staged.txt").is_file() and (tree / "new.txt").is_file()
        assert not (tree / "ignored.log").exists()
        # A second link would make the fenced readers refuse the checkout's own specs.
        assert (repo / "test" / "test_a.py").stat().st_nlink == 1
        assert _git(tree, "status", "--porcelain") == _git(repo, "status", "--porcelain")
        (tree / "test" / "test_a__on_main.py").write_text("B = 1\n")
        assert not (repo / "test" / "test_a__on_main.py").exists()
    assert not tree.exists()
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert (repo / "test" / "test_a.py").read_text() == "A = 2\n"


def test_guard3s_cleanup_keeps_another_worktrees_entry(tmp_path: Path) -> None:
    """A worktree whose folder is out of reach now (an unmounted volume) keeps its git
    entry when the private checkout is removed."""
    repo = _small_checkout(tmp_path / "repo")
    other = tmp_path / "volume" / "other"
    _git(repo, "worktree", "add", "-q", "--detach", str(other), "HEAD")
    rename_with_retry(other.parent, tmp_path / "unmounted")
    with g._g3.private_tree(repo) as tree:
        pass
    rename_with_retry(tmp_path / "unmounted", other.parent)
    assert _git(other, "status", "--porcelain") == ""
    assert not tree.exists()
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 2


@pytest.mark.parametrize("linked", [False, True], ids=["real_temp", "linked_temp"])
def test_guard3s_checkout_is_removed_when_git_times_out(
    tmp_path: Path, monkeypatch, linked: bool
) -> None:
    """``git worktree remove`` that hangs once leaves no files and no entry behind, also
    where the temp dir is a link (``/tmp`` on macOS): git knows the entry by its real path."""
    repo = _small_checkout(tmp_path / "repo")
    temp = tmp_path / "temp"
    temp.mkdir()
    if linked:
        temp = tmp_path / "link"
        try:
            temp.symlink_to(tmp_path / "temp", target_is_directory=True)
        except OSError:
            pytest.skip("this host cannot create a symlink")
    monkeypatch.setattr(g._g3.tempfile, "tempdir", str(temp))
    subprocess = g._g3.subprocess
    real, hung = subprocess.run, []

    def run(cmd, *args, **kwargs):
        if "remove" in cmd and not hung:
            hung.append(cmd)
            raise subprocess.TimeoutExpired(cmd, 300)
        return real(cmd, *args, **kwargs)

    with g._g3.private_tree(repo) as tree:
        monkeypatch.setattr(subprocess, "run", run)
    assert hung and not tree.parent.exists()
    assert _git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_guard3_runs_mains_copies_outside_the_checkout(tmp_path: Path, monkeypatch) -> None:
    """While main's copy runs, the checkout holds no copy for another run in it to read
    (a scan of ``test/`` there went red on one)."""
    repo = _small_checkout(tmp_path / "repo")
    in_checkout = repo / "test" / g.main_copy_name("test/test_a.py").split("/")[-1]
    mains = textwrap.dedent(f"""
        from pathlib import Path


        def test_the_copy_runs_outside_the_checkout():
            assert not Path({str(in_checkout)!r}).exists()
            assert Path(__file__).resolve().parents[1] != Path({str(repo)!r}).resolve()
        """)

    def extract(rev: str, dest: Path, paths: list[str]) -> None:
        for rel in paths:
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(mains)

    monkeypatch.setattr(g, "REPO", repo)
    monkeypatch.setattr(g, "extract_base", extract)
    report, code = g.run_main_tests(["test/test_a.py"], "HEAD", "0", [], tmp_path / "out")
    assert code == 0 and report is not None
    # Read while the private checkout still held the copy: its one test is counted.
    assert (report.failing, report.ran) == ({}, {"test/test_a.py": 1})
    assert not in_checkout.exists()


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
    held = _main_here()
    keep, skipped = g.runnable_main_tests(
        [
            "src/kiro_crew/cli.py",
            "test/conftest.py",
            "test/test_runtime_fabric_switch_guards.py",
            "test/test_cli.py",
        ],
        held,
    )
    assert keep == ["test/test_cli.py"]
    assert [why.split(":")[0] for _, why in skipped] == [
        "not a test/**/test_*.py file",
        "not a test/**/test_*.py file",
        f"not on main at {held}",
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


def test_a_family_row_holds_whichever_index_of_its_test_fails() -> None:
    """A ``[*]`` row names every parametrize index of one test: the census fails in the
    part that holds the head's own file, and which part that is moves with the tree."""
    known = (("test/t.py::census[*]", "COPY-NAME", "L10", 'copy; failure text: "unresolved"'),)
    zero = frozenset({"OFF-BEHAVIOUR", "UNKNOWN"})
    out = g.judge_main_tests({"test/t.py::census[2]": "E unresolved"}, {"test/t.py"}, known, zero)
    assert out["artifact"] == ["test/t.py::census[2]"] and not out["new"] and not out["now_pass"]
    out = g.judge_main_tests({"test/t.py::census[0]": "E other"}, {"test/t.py"}, known, zero)
    assert out["new"] and out["new"][0].startswith("test/t.py::census[0] [COPY-NAME")
    out = g.judge_main_tests(
        {"test/t.py::census_more[1]": "E unresolved"}, {"test/t.py"}, known, zero
    )
    assert out["new"] == ["test/t.py::census_more[1]"] and out["now_pass"]
    out = g.judge_main_tests({}, {"test/t.py"}, known, zero)
    assert out["now_pass"] == ["test/t.py::census[*] [L10]"]


@pytest.mark.parametrize(
    ("key", "red"),
    [
        ("must_be_zero", True),
        ("new", True),
        ("now_pass", True),
        ("allowed", False),
        ("artifact", False),
    ],
)
def test_main_tests_is_red_while_a_reviewed_id_passes_now(key: str, red: bool) -> None:
    """A reviewed id that passes now is a row to drop: left in, a later real red under the
    same id would be ``allowed`` with no signal."""
    verdict: dict[str, list[str]] = {
        k: [] for k in ("must_be_zero", "new", "allowed", "now_pass", "artifact")
    }
    verdict[key] = ["test/t.py::a"]
    assert g.main_tests_red(verdict) is red


def test_main_tests_cli_exits_one_on_a_reviewed_id_that_passes_now(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    known = (("test/t.py::gone", "MOVED-SEAM", "L1", "patch target moved"),)
    ran = g.JunitReport({}, {"test/t.py": 1}, {})
    monkeypatch.setattr(g, "runnable_main_tests", lambda files, held: (list(files), []))
    monkeypatch.setattr(g, "run_main_tests", lambda files, rev, workers, extra, out: (ran, 0))
    monkeypatch.setattr(g._g3, "artifact_dir", lambda root, main: tmp_path / "evidence")
    data = SimpleNamespace(**{**vars(DATA), "GUARD3_KNOWN": known})
    monkeypatch.setattr(g, "load_data", lambda: data)
    monkeypatch.setattr(g._gm, "main_in_tree", lambda root, base: (DATA.MAIN_BASE, "pinned"))
    code = g.main(["main-tests", "--paths", "test/t.py"])
    out = capsys.readouterr().out
    assert "now_pass: test/t.py::gone [L1]" in out
    assert code == 1


def test_the_reviewed_list_gives_every_id_a_class_and_a_lane() -> None:
    classes = {"OFF-BEHAVIOUR", "UNKNOWN", "MOVED-SEAM", "HELPER", "RULED", "COPY-NAME"}
    assert DATA.MUST_BE_ZERO < classes
    for tid, cls, lane, why in DATA.GUARD3_KNOWN:
        assert "::" in tid and cls in classes and lane.startswith("L") and why, tid
    assert len({k[0] for k in DATA.GUARD3_KNOWN}) == len(DATA.GUARD3_KNOWN)


def test_every_reviewed_id_names_a_test_this_tree_holds() -> None:
    """A row keyed by a test main moved to another file matches no run and leaves the
    moved test unlisted: each id's file holds its class and function."""
    missing = []
    for tid, *_ in DATA.GUARD3_KNOWN:
        rel, *names = tid.split("::")
        path = REPO / rel
        tree = ast.parse(path.read_text(encoding="utf-8")) if path.is_file() else None
        scope = tree.body if tree is not None else []
        for name in (*names[:-1], names[-1].split("[", 1)[0]):
            node = next((n for n in scope if getattr(n, "name", None) == name), None)
            scope = getattr(node, "body", [])
            if node is None:
                missing.append(tid)
                break
    assert missing == [], _red(missing)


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
    assert not found, _red(found)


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
    assert not found, _red(found)


def test_a_switch_off_start_loads_no_fabric_module(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    loaded = g.off_start_modules(g.SRC, DATA.OFF_START_ENTRIES, home)
    found = g.judge_off_start(loaded, g.fabric_predicate(DATA))
    assert not found, _red(found)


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


def test_pin_keeps_a_reason_until_mains_function_changes_and_prints_a_main_row_that_left(
    tmp_path: Path, monkeypatch
) -> None:
    """A shaped row's reason is about our lines against main's function: ``pin`` keeps it
    while main's function is the one it was read against, and puts ``TODO_REASON`` back
    once main's function changes, so ``G4-no-reason`` asks a person to read it again (D6)."""
    root = _tree(tmp_path, SEAM_SRC)
    main_now = {"text": MAIN_SRC}

    def fake_main(rev, module, qual, want=""):
        return f"{module}:{qual}", g.project(main_now["text"], module, qual)

    monkeypatch.setattr(g, "main_projection", fake_main)
    seams = {("kiro_crew.main_mod", "f")}
    key = ("kiro_crew.main_mod", "f")
    rows, log = g.pin(seams, {}, G4, "m1", root)
    assert rows[key].kind == "main" and log[0].startswith("new main")
    main_now["text"] = MAIN_SRC.replace("a + 1", "a + 2")
    rows, log = g.pin(seams, rows, G4, "m2", root)
    assert rows[key].kind == "shaped"
    assert log == ["main -> shaped kiro_crew.main_mod:f: no longer main's at m2"]
    rows[key].reason = "a ruled reason"
    rows, log = g.pin(seams, rows, G4, "m3", root)
    assert rows[key].reason == "a ruled reason" and log == []
    main_now["text"] = MAIN_SRC
    rows, log = g.pin(seams, rows, G4, "m4", root)
    assert rows[key].reason == g.TODO_REASON and rows[key].kind == "shaped"
    assert log[0] == "reason reset kiro_crew.main_mod:f: main's function changed at m4"
    assert log[1].startswith("shaped -> main?")
    assert [r for r, _ in _g4(tmp_path / "b", SEAM_SRC, rows)] == ["G4-no-reason"]


def test_pin_resets_an_ungated_reason_once_mains_function_changes(
    tmp_path: Path, monkeypatch
) -> None:
    """An ungated row's reason reads our edit against main's function too: the same reset,
    and the same ``G4-no-reason`` while it reads ``TODO``."""
    root = _tree(tmp_path, SEAM_SRC)
    main_now = {"text": MAIN_SRC.replace("a + 1", "a + 2")}

    def fake_main(rev, module, qual, want=""):
        return f"{module}:{qual}", g.project(main_now["text"], module, qual)

    monkeypatch.setattr(g, "main_projection", fake_main)
    seams = {("kiro_crew.main_mod", "f")}
    key = ("kiro_crew.main_mod", "f")
    rows, _ = g.pin(seams, {}, G4, "m1", root)
    rows[key].kind, rows[key].reason = "ungated", "our edit, read"
    assert _g4(tmp_path / "b", SEAM_SRC, rows) == []
    rows, log = g.pin(seams, rows, G4, "m2", root)
    assert rows[key].reason == "our edit, read" and log == []
    main_now["text"] = MAIN_SRC.replace("a + 1", "a + 3")
    rows, log = g.pin(seams, rows, G4, "m3", root)
    assert rows[key].kind == "ungated" and rows[key].reason == g.TODO_REASON
    assert log == ["reason reset kiro_crew.main_mod:f: main's function changed at m3"]
    assert [r for r, _ in _g4(tmp_path / "c", SEAM_SRC, rows)] == ["G4-no-reason"]


def test_rows_round_trip_through_the_tsv(tmp_path: Path) -> None:
    rows = _pinned(tmp_path, kind="shaped", reason="why")
    g.write_rows(rows, tmp_path / "rows.tsv")
    assert g.read_rows(tmp_path / "rows.tsv") == rows


def _as_printed(projection: str, text: str) -> str:
    """*projection* with its text printed as *text* and its tree kept."""
    other = g.Projection(text, projection.canon)  # type: ignore[attr-defined]
    vars(other).update(vars(projection))
    return other


def test_a_delta_does_not_move_with_the_printers_quotes() -> None:
    """A row's ``delta`` is taken over the projected tree, as its digest is: CPython before
    3.12.9 prints ``f"{d['k']}"`` as ``f'{d['k']}'``, which moved every delta holding such
    a line on Ubuntu 24.04's Python 3.12.3. Which block a statement sits in still counts."""
    main = g.project("def f(d):\n    return 1\n", "kiro_crew.m", "f")
    ours = g.project("def f(d):\n    x = f\"{d['k']}\"\n    return 1\n", "kiro_crew.m", "f")
    spellings = {"f\"{d['k']}\"", "f'{d['k']}'"}  # 3.12.9 and later, before 3.12.9
    here = next(q for q in spellings if q in ours)
    (there,) = spellings - {here}
    other_printer = _as_printed(ours, str(ours).replace(here, there))
    assert str(other_printer) != str(ours)
    assert g._gm.delta_digest(main, other_printer) == g._gm.delta_digest(main, ours)
    assert g._gm.delta_digest(main, ours) != g._gm.delta_digest(main, main)
    branch = "def f(a):\n    if a:\n        x()\n    else:\n        y()\n"
    after = "def f(a):\n    if a:\n        x()\n        y()\n"
    base = g.project("def f(a):\n    pass\n", "kiro_crew.m", "f")
    assert g._gm.delta_digest(base, g.project(branch, "kiro_crew.m", "f")) != g._gm.delta_digest(
        base, g.project(after, "kiro_crew.m", "f")
    )


@_DRAFT
def test_every_seam_keeps_its_pinned_off_projection() -> None:
    """Tree and data only, so it runs at any clone depth: every row, kind main too,
    holds its off projection's digest. On CI's merge (first parent main without this PR)
    a digest that is only main's edit merged passes. The same holds on a tree that merged
    main past MAIN_BASE (``main_past_pin``). The drift this clone cannot judge is set
    aside and named in the skip (``drift_aside``): S16's depth-1 merge, and once the PR
    has landed every G4-drift (M1); every other finding still fails."""
    rows = g.read_rows()
    rest, aside, why = g.judge_tree(REPO, DATA, rows, g.guard4_seams(REPO, DATA), DATA.MAIN_BASE)
    assert not rest, _red(rest)
    if aside:
        pytest.skip(f"{len(aside)} G4-drift row(s) not judged here: {why}")


@_DRAFT
def test_every_main_row_is_mains_function_at_main_base() -> None:
    _need_main()
    seams = g.guard4_seams(REPO, DATA)
    found = g.check_projection(seams, g.read_rows(), DATA, REPO, DATA.MAIN_BASE)
    assert not [f for f in found if f.rule == "G4-not-main"], _red(found)


#: Two git blobs read and parsed per row give the same answer everywhere, and process
#: starts make it outlast the test timeout on a Windows runner.
_ONE_PLATFORM = pytest.mark.skipif(os.name == "nt", reason="judged on the Linux shards")


def _main_rows(rev: str, ours_too: bool) -> Iterator[tuple[Any, Any, Any, str | None]]:
    """Each row that stores a ``main_digest`` or ``delta``, with main's off projection at
    *rev* (None when main there has no such function) and, with *ours_too*, the tree's."""
    copies = getattr(DATA, "SWITCH_COPIES", {})
    ours_at: dict = {}
    mains_at: dict = {}
    for (module, qual), row in sorted(g.read_rows().items()):
        if not (row.main_digest or row.delta):
            continue
        if module not in mains_at:
            ours_at[module] = g._source_at(REPO, None, module) if ours_too else None
            mains_at[module] = g._source_at(None, rev, module)
        ours, mains = ours_at[module], mains_at[module]
        assert mains and (ours or not ours_too), f"{module}:{qual}: module missing at {rev}"
        try:
            main_text = g.project(mains[0], module, qual, is_package=mains[1])
        except KeyError:
            main_text = None
        mine = frozenset(copies.get(module, ()))
        our_text = g.project(ours[0], module, qual, mine, ours[1]) if ours_too else None
        yield row, main_text, our_text, f"{module}:{qual}"


@_ONE_PLATFORM
@_DRAFT
def test_every_row_keeps_the_main_digest_pin_writes() -> None:
    """The column no digest check reads: a row that stores it holds main's function at
    MAIN_BASE (``main_digest``) exactly as ``pin`` writes it, so a hand-edited or stale
    value goes red. A check of the pin: it reads no tree.
    shortcut: a row with both columns empty (our own function, or one main moved to
    another module) is not checked, since proving it empty needs a search of all of main;
    upgrade when a row's empty columns hide a stale main."""
    _need_main()
    bad = [
        f"{where}: main_digest {row.main_digest!r}, pin writes {g.digest_of(main_text)!r}"
        for row, main_text, _, where in _main_rows(DATA.MAIN_BASE, ours_too=False)
        if main_text is None or row.main_digest != g.digest_of(main_text)
    ]
    assert not bad, _red(bad)


@_ONE_PLATFORM
@_DRAFT
def test_every_row_keeps_its_delta_against_the_main_the_tree_holds() -> None:
    """Our ordered ``-``/``+`` lines against main's function (``delta``), which Guard 4's
    merge leniency compares, hold against the main this tree holds: main's own edits
    merged since MAIN_BASE leave them as ``pin`` wrote them, and an edit of ours or one of
    main's on our lines goes red (re-pin with MAIN_BASE moved to that main)."""
    held = _main_here()
    bad = [
        f"{where}: delta {row.delta!r}, {held[:11]} gives "
        + (repr(g._gm.delta_digest(main_text, our_text)) if main_text else "no main function")
        for row, main_text, our_text, where in _main_rows(held, ours_too=True)
        if main_text is None or row.delta != g._gm.delta_digest(main_text, our_text)
    ]
    assert not bad, _red(bad)


def test_a_red_guard_summary_names_the_spec_section(capsys) -> None:
    """Every guard's red summary line ends with the spec section that says what the
    guard proves and how to clear it (M4); a green one does not."""
    data = SimpleNamespace(FILE_LANE={REL: "L1"})
    assert g._report([g.Finding(REL, 3, "G1-not-a-seam", "x")], data, "Guard 1") == 1
    red = capsys.readouterr().out.splitlines()[-1]
    assert red.startswith("Guard 1: 1 finding(s)") and red.endswith(g._gm.SPEC), red
    assert g._report([], data, "Guard 1") == 0
    assert g._gm.SPEC not in capsys.readouterr().out
    assert gs.refuse_without_main("0" * 40, REPO, g._gm.SPEC) == 2
    assert capsys.readouterr().out.rstrip().endswith(f"({g._gm.SPEC})")


def test_off_settings_passes_exactly_the_ruled_extra_path() -> None:
    main = {"a.x", "b.y"}
    extra = frozenset({"dashboard.feature_previews.runtime_fabric"})
    assert gs.judge_off_settings(main | extra, main, extra) == []
    assert gs.judge_off_settings(main | extra | {"c.z"}, main, extra) == [
        "served off, not by main: c.z"
    ]
    assert gs.judge_off_settings({"a.x"} | extra, main, extra) == ["served by main, not off: b.y"]


def _git(repo: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    ).stdout.strip()


def _two_commits(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "full"
    repo.mkdir()
    _git(repo, "init", "-q")
    for n in ("a", "b"):
        (repo / n).write_text(n, encoding="utf-8")
        _git(repo, "add", n)
        _git(repo, "commit", "-q", "-m", n)
    return repo, _git(repo, "rev-parse", "HEAD~1"), _git(repo, "rev-parse", "HEAD")


def test_main_present_is_true_when_the_commit_is_here(tmp_path: Path) -> None:
    repo, first, _ = _two_commits(tmp_path)
    assert gs.main_present(first, repo) is True


def test_main_present_is_false_only_in_a_shallow_clone_that_lacks_it(tmp_path: Path) -> None:
    repo, first, _ = _two_commits(tmp_path)
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow))
    assert gs.main_present(first, shallow) is False


def test_main_present_raises_when_a_full_clone_cannot_read_it(tmp_path: Path) -> None:
    repo, _, _ = _two_commits(tmp_path)
    with pytest.raises(RuntimeError, match="cannot be read here"):
        gs.main_present("0" * 40, repo)


def _load_ungated() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "rf_switch_guards_ungated", REPO / "scripts" / "rf_switch_guards_ungated.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gu = _load_ungated()


def test_a_switch_name_that_may_hold_another_value_guards_no_import(tmp_path: Path) -> None:
    src = """
    from kiro_crew.edition_locks import runtime_fabric_on
    def f(fallback):
        on = runtime_fabric_on()
        if fallback:
            on = True
        if on:
            import kiro_crew.MODULE
    """
    module = "channel_fabric"
    found = g.scan_fabric_imports(
        REL,
        textwrap.dedent(src).replace("MODULE", module),
        lambda name: name.endswith(module),
    )
    assert [f.line for f in found] == [8]


def test_a_def_made_async_is_an_edit() -> None:
    ours, theirs = (gu._functions(f"{kind}def f(a):\n    return a\n") for kind in ("async ", ""))
    assert ours["f"] != theirs["f"]


def test_every_ungated_row_carries_a_reason() -> None:
    rows = [r for r in g.read_rows().values() if r.kind == gu.UNGATED]
    assert rows and all(r.reason for r in rows), _red(r.function for r in rows if not r.reason)
    # Every row has a reading: "unread" is no class.
    assert [r.function for r in rows if r.reason.startswith("unread")] == [], _red(
        r.function for r in rows if r.reason.startswith("unread")
    )


def test_every_main_function_this_branch_edits_is_a_pinned_row() -> None:
    """A function main owns at the main this tree holds whose body this tree changed and
    that no seam, OFF_PINNED entry or copy reader pins: exactly the ``ungated`` rows, so a
    new edit of a main function goes red until a row (and its reason) names it. Main's
    own edits merged past MAIN_BASE are main's (``_main_here``)."""
    found = gu.edited_main_functions(g, DATA, REPO, _main_here())
    rows = {k: r.digest for k, r in g.read_rows().items() if r.kind == gu.UNGATED}
    unpinned, gone = sorted(set(found) - set(rows)), sorted(set(rows) - set(found))
    rows_to_add = [g._rows.guard4_hint(g, DATA, *key, REPO, gu.UNGATED) for key in unpinned]
    assert unpinned == [] and gone == [], _red(
        [f"no row: {unpinned}", *rows_to_add, f"no edit: {gone}"]
    )


def test_every_main_docstring_the_branch_rewords_is_a_row() -> None:
    """A docstring main owns at the main this tree holds that this tree words otherwise is
    a row of ``runtime_fabric_main_docstrings.tsv``, and every row is such a docstring. So
    a new note on switch-on behaviour written into main's prose goes red (it belongs on the
    fabric side), and a docstring put back to main's drops its row."""
    found = gu.edited_main_docstrings(REPO, _main_here())
    rows = gu.read_docstring_rows()
    reworded, gone = sorted(found - rows), sorted(rows - found)
    assert reworded == [] and gone == [], _red([f"no row: {reworded}", f"main's again: {gone}"])


def test_a_docstring_row_is_any_reworded_docstring_of_mains() -> None:
    main = (
        '"""Main\'s module."""\n\n\nclass A:\n    """A."""\n\n    def m(self):\n        """M."""\n'
    )
    ours = main.replace('"""M."""', '"""M, and on."""').replace("Main's module.", "Ours.")
    assert gu._docstrings(main) == {"<module>": "Main's module.", "A": "A.", "A.m": "M."}
    mine = gu._docstrings(ours)
    assert sorted(q for q, d in gu._docstrings(main).items() if mine.get(q) != d) == [
        "<module>",
        "A.m",
    ]


def test_a_copy_name_id_is_an_artifact_only_with_its_failure_text() -> None:
    known = (
        ("test/t.py::e", "COPY-NAME", "L10", 'renamed copy; failure text: "frame names the copy"'),
    )
    seen = {"test/t.py::e": "AssertionError: frame names the copy (t__on_main.py)"}
    assert g.judge_main_tests(seen, {"test/t.py"}, known, DATA.MUST_BE_ZERO)["artifact"] == [
        "test/t.py::e"
    ]
    other = {"test/t.py::e": "KeyError: 'owner' in a real capture"}
    out = g.judge_main_tests(other, {"test/t.py"}, known, DATA.MUST_BE_ZERO)
    assert out["artifact"] == [] and out["new"][0].startswith("test/t.py::e [COPY-NAME")


@pytest.fixture(scope="module")
def held_main(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """The ``src`` tree of the main this tree holds, and a home for a switch-off probe."""
    held = _main_here()
    root = tmp_path_factory.mktemp("held-main")
    g.extract_base(held, root, ["src"])
    (home := root / "home").mkdir()
    return root / "src", home


def test_a_switch_off_start_loads_only_what_mains_start_loads(
    held_main: tuple[Path, Path],
) -> None:
    """Guard 2 ii against main (``off-start --against-base``): a switch-off interpreter on
    this tree loads, past ``OFF_START_ENTRIES``, the modules the main it holds loads plus
    ``OFF_LOAD_ALLOWED`` and nothing else."""
    main_src, home = held_main
    loaded = g.off_start_modules(g.SRC, DATA.OFF_START_ENTRIES, home)
    main = g.off_start_modules(main_src, DATA.OFF_START_ENTRIES, home)
    found = g.judge_off_start(loaded, g.fabric_predicate(DATA), main, DATA.OFF_LOAD_ALLOWED)
    assert not found, _red(found)


def test_each_switch_off_process_loads_only_what_mains_loads(
    held_main: tuple[Path, Path],
) -> None:
    """Guard 2 ii per process: each of ``OFF_PROCESS_ENTRIES``, alone in a switch-off
    interpreter, loads what it loads on the main this tree holds plus ``OFF_LOAD_ALLOWED``.
    The start entries load most of the package on main, so a module-scope import that a
    small process (the MCP stub, the STT decoder) gains shows only here."""
    main_src, home = held_main
    found = []
    for entry in DATA.OFF_PROCESS_ENTRIES:
        loaded = g.off_start_modules(g.SRC, [entry], home)
        main = g.off_start_modules(main_src, [entry], home)
        judged = g.judge_off_start(loaded, g.fabric_predicate(DATA), main, DATA.OFF_LOAD_ALLOWED)
        found += [f"{entry}: {finding}" for finding in judged]
    assert not found, _red(found)


def _modules_naming_all(src: Path) -> dict[str, bool]:
    """Each ``kiro_crew`` module under *src*, by dotted name: whether its source names
    ``__all__``."""
    found = {}
    for path in (src / "kiro_crew").rglob("*.py"):
        parts = list(path.relative_to(src).with_suffix("").parts)
        if parts[-1] == "__main__" or "_vendor" in parts:
            continue
        name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        found[name] = "__all__" in path.read_text(encoding="utf-8", errors="replace")
    return found


def test_off_all_is_mains_plus_the_written_additions(held_main: tuple[Path, Path]) -> None:
    """Switch off, for every module both trees hold that names ``__all__``: this tree's
    ``__all__`` lists main's names in main's order plus exactly ``OFF_ALL_ADDED``, each
    listed name resolves unless it does not on main either, and a module imports alone
    where main's does."""
    main_src, home = held_main
    ours_named, mains_named = _modules_naming_all(g.SRC), _modules_naming_all(main_src)
    modules = sorted(
        n for n in set(ours_named) & set(mains_named) if ours_named[n] or mains_named[n]
    )
    head, main = g.off_all_listings(g.SRC, modules, home), g.off_all_listings(
        main_src, modules, home
    )
    found, added = [], {}
    for name in modules:
        ours, theirs = head.get(name, {}), main.get(name, {})
        if ours.get("error") != theirs.get("error"):
            found.append(
                f"{name}: imports {ours.get('error', 'ok')}, main {theirs.get('error', 'ok')}"
            )
            continue
        if ("all" in ours) != ("all" in theirs):
            found.append(f"{name}: has __all__ {'all' in ours}, main {'all' in theirs}")
            continue
        unresolved = set(ours.get("unresolved", [])) - set(theirs.get("unresolved", []))
        found += [f"{name}: lists {n!r}, which does not resolve" for n in sorted(unresolved)]
        mine, mains = ours.get("all") or [], theirs.get("all") or []
        if [n for n in mine if n in mains] != mains:
            found.append(f"{name}: lacks or reorders main's names {sorted(set(mains) - set(mine))}")
        if extra := set(mine) - set(mains):
            added[name] = frozenset(extra)
    found += [
        f"{name}: adds {sorted(added.get(name, ()))}, written {sorted(DATA.OFF_ALL_ADDED.get(name, ()))}"
        + (f"\n{g._rows.off_all_hint(name, added[name])}" if name in added else "")
        for name in sorted(set(added) | set(DATA.OFF_ALL_ADDED))
        if added.get(name) != DATA.OFF_ALL_ADDED.get(name)
    ]
    assert not found, _red(found)


def test_off_the_served_settings_are_mains_plus_the_switchs_key(tmp_path: Path) -> None:
    """S1 live: a switch-off interpreter on this tree serves the settings paths of the main
    it holds plus ``OFF_SETTINGS_EXTRA`` and nothing else (``off-settings``)."""
    held = _main_here()
    (home := tmp_path / "home").mkdir()
    g.extract_base(held, tmp_path, ["src"])
    head = gs.off_setting_paths(g.SRC, home)
    main = gs.off_setting_paths(tmp_path / "src", home)
    assert head is not None and main is not None
    assert not (off := gs.judge_off_settings(head, main, DATA.OFF_SETTINGS_EXTRA)), _red(off)


def test_main_projection_finds_a_byte_moved_function_through_git_grep() -> None:
    """``push_slot_patch`` lives in slots_patch.py here and in slots_push.py on main: the
    same-module read misses, and the ``git grep`` fallback finds main's function."""
    _need_main()
    row = g.read_rows()[("kiro_crew.dashboard.state_parts.slots_patch", "push_slot_patch")]
    hit = g.main_projection(DATA.MAIN_BASE, row.module, row.function, row.digest)
    assert hit is not None and hit[0] == row.main_at and g.digest_of(hit[1]) == row.digest


def test_main_projection_finds_a_byte_moved_function_at_any_clone_depth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``git grep`` fallback on a repo of its own, so no MAIN_BASE is needed: main's
    ``moved`` is found in the module it moved to. The pattern is a plain literal under
    git's own ``-w`` word match, because Apple's git ERE rejects the GNU ``\\b``
    extension: there a ``\\b`` pattern finds nothing and reads every byte-moved row as
    new."""
    import subprocess

    repo = tmp_path / "main"
    (pkg := repo / "src" / "kiro_crew").mkdir(parents=True)
    body = "def moved(a):\n    return a + 1\n"
    (pkg / "new_home.py").write_text(body, encoding="utf-8")
    (pkg / "longer.py").write_text(body.replace("moved", "moved_more"), encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "src")
    _git(repo, "commit", "-q", "-m", "main")
    monkeypatch.setattr(g, "REPO", repo)
    patterns: list[list[str]] = []
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        if "grep" in cmd:
            patterns.append(cmd[cmd.index("grep") + 1 : cmd.index("HEAD")])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(g.subprocess, "run", run)
    want = g.digest_of(g.project(body, "kiro_crew.old_home", "moved"))
    hit = g.main_projection("HEAD", "kiro_crew.old_home", "moved", want)
    assert hit is not None and hit[0] == "kiro_crew.new_home:moved"
    assert patterns == [["-l", "-w", "-E", "def moved"]]


def test_main_projection_raises_on_a_git_grep_error() -> None:
    with pytest.raises(RuntimeError, match="git grep at"):
        g.main_projection("0" * 40, "kiro_crew.no_such_module", "no_such_function")


def _gate_tiers_off(src: str) -> list[str]:
    """``hooks.GATE_TIERS`` row by row, each ``lambda *a: runtime_fabric_tier(f, ...)``
    folded back to ``f`` (the switch off); any other lambda is kept, so it differs."""

    class _Off(ast.NodeTransformer):
        def visit_Lambda(self, node: ast.Lambda) -> ast.AST:
            call = node.body
            named = isinstance(call, ast.Call) and getattr(call.func, "id", "")
            return call.args[0] if named == "runtime_fabric_tier" and call.args else node

    table = next(
        n.value
        for n in ast.parse(src).body
        if isinstance(n, (ast.Assign, ast.AnnAssign))
        and "GATE_TIERS"
        in {getattr(t, "id", "") for t in (n.targets if isinstance(n, ast.Assign) else [n.target])}
    )
    assert isinstance(table, ast.Tuple)
    return [ast.dump(_Off().visit(row)) for row in table.elts]


def test_off_the_gate_tier_table_is_mains_row_by_row() -> None:
    """Our seam in ``hooks.GATE_TIERS`` is a module-level lambda no other guard reads:
    folded off, the table equals that of the main this tree holds, same rows in the same
    order."""
    held = _main_here()
    found = g._source_at(None, held, "kiro_crew.hooks")
    assert found is not None, f"main {held} has no kiro_crew.hooks"
    ours = _gate_tiers_off((REPO / "src/kiro_crew/hooks.py").read_text(encoding="utf-8"))
    mains = _gate_tiers_off(found[0])
    assert len(ours) == len(mains), (len(ours), len(mains))
    assert (rows := [i for i, (a, b) in enumerate(zip(ours, mains)) if a != b]) == [], _red(rows)
