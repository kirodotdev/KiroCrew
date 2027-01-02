"""Guard: data-home paths must never be resolved at import time.

``config_dir()``, ``kiro_sessions_dir()`` and friends read
``KIROCREW_HOME`` on *every* call. Binding one of them to a module-level constant
freezes whichever home happened to be active when that module was first
imported, which silently breaks:

* **pod isolation** -- a pod exports its own ``KIROCREW_HOME``;
* **the lazy default-home resolution** (``~/.kiro/crew``), which is deliberately
  resolved late and cached;
* **test isolation** -- the autouse ``_isolate_kirocrew_home`` fixture in
  ``conftest.py`` runs *after* collection has already imported the module under
  test, so it cannot reach a frozen constant. That hole is how a local test run
  wrote 2128 fixture rows and 362 fixture cron records into an operator's real
  data home.

The failure mode is silent: no error, no warning, plausible-looking behaviour,
with the damage only surfacing later as fabricated numbers in an aggregation.
A reviewer cannot be expected to catch the 17th occurrence by eye, so this is
enforced structurally instead.

The fix pattern (see ``dashboard/handlers/usage_store.py`` for the reference, and
``instances/registry.py`` / ``sel.py`` / ``history_files.py`` for prior art)::

    _SOME_DIR: Path | None = None          # explicit override hook, None = live

    def _some_dir() -> Path:
        return _SOME_DIR if _SOME_DIR is not None else config_dir() / "some"

Keeping the module-level name means existing ``monkeypatch.setattr(mod,
"_SOME_DIR", tmp)`` call sites keep working unchanged.
"""

from __future__ import annotations

import ast
import os
import stat
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

import file_facts
import pytest
import source_corpus

from conftest import requires_symlinks

# One xdist worker for the whole module: every test here derives from ONE module-cached
# scan of src/ (rglob + ast.parse, ~30s). Under `--dist loadgroup` an unmarked module is
# spread across workers and each worker re-pays that scan -- measured at 5 workers x 40-75s
# per full run for this file alone. Grouping keeps the cache single-copy per run.
pytestmark = pytest.mark.xdist_group(name="tree_scan_test_lazy_data_home_paths")

SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
PATHS_MODULE = SRC / "config" / "paths.py"


def _path_factories() -> frozenset[str]:
    """Names of the **Path-returning** helpers declared in ``config/paths.py``.

    Derived from the module rather than hardcoded so a newly added factory is
    covered automatically -- hardcoding is how the original sweep for #874 missed
    ``kiro_sessions_dir`` and ``kiro_agents_dir`` and under-reported the scope as
    one site instead of sixteen.

    Restricted to functions whose return annotation mentions ``Path``, which is
    the precision half of the same problem: ``paths.py`` also exports helpers
    like ``_safe_dir_name() -> str`` and
    ``_is_unsafe_home() -> bool``. Since the detector matches a bare call name
    (and an attribute call of the same name), including those would make the
    guard flag unrelated module-level calls repo-wide as ``paths.py`` grows --
    and a guard that cries wolf gets weakened or deleted, which costs more than
    the bug it was written to stop.
    """
    return _path_factories_for(PATHS_MODULE)


@lru_cache(maxsize=None)
def _path_factories_for(paths_module: Path) -> frozenset[str]:
    """Cached by the actual module path, so a monkeypatched ``PATHS_MODULE``
    (see ``TestNoImportTimePathResolution``'s fake-tree tests) gets its own
    cache entry instead of silently reusing the real tree's result. A fake tree
    lives under a ``tmp_path_factory.mktemp`` directory for that reason: pytest
    hands a passing test's removed ``tmp_path`` to a later test, whose fake tree
    would then be answered from this cache."""
    tree = ast.parse(paths_module.read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name.startswith("__") or node.returns is None:
            continue
        # covers `Path`, `Path | None`, `Optional[Path]`, `list[Path]`
        if "Path" in ast.unparse(node.returns):
            out.add(node.name)
    return frozenset(out)


def _transitive_path_factories() -> frozenset[str]:
    """Transitive closure: Path-returning functions that resolve through a paths.py factory.

    Extends the root set (functions declared in ``paths.py``) with every
    ``Path``-returning function elsewhere in ``src/kiro_crew/`` that calls
    (directly or transitively) any member of the set. This closes the gap where
    accessors like ``kiro_agents_dir_path()`` or ``_subagents_dir()`` resolve
    through ``kiro_agents_dir()`` or ``data_home()`` without being members of the
    forbidden set themselves, which would let ``FROZEN = kiro_agents_dir_path()``
    sit at module level without tripping the guard.

    Precision constraints:
    - Only ``Path``-returning functions are candidates (same restriction as the
      root set -- avoids false-positives on generically-named helpers).
    - A function must CALL a member of the growing set, not merely share a name
      with one (the match is on call-expression names within the function body).
    - Functions whose body contains no call to any set member are never added,
      even if they return a Path -- this excludes functions that merely
      manipulate a caller-supplied Path argument.
    """
    return _transitive_path_factories_for(SRC, PATHS_MODULE)


def _iter_source(src: Path, require_substring: str | None = None) -> Iterator[tuple[Path, str]]:
    """Yield ``(path, text)`` for every module under ``src``, one at a time.

    ``require_substring`` drops a file before it is even read into the caller's
    working set for a *cheap* reason: an AST node this scan is looking for
    (a ``Path`` return annotation, a call to a named factory) can only exist in
    a file whose raw text already contains that literal, so a file lacking it
    is never a false negative to skip.

    Deliberately does not retain or return parsed trees between files (unlike
    an ``lru_cache`` of the whole tree): ``source_corpus.py`` measured that
    holding ~1300 parsed ASTs live for the caller inflates the interpreter's own
    generational GC cost enough to make the SUM of two never-retaining passes
    faster than one retaining pass over the same tree, because every later
    collection has to trace the retained set. Each file is read, optionally
    parsed by the caller, and then eligible for collection before the next one.
    """
    for py in sorted(src.rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        text = py.read_text(encoding="utf-8")
        if require_substring is not None and require_substring not in text:
            continue
        yield py, text


@file_facts.per_text
def _path_function_calls(text: str) -> dict[str, set[str]]:
    """What each Path-returning function of a module calls."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    calls: dict[str, set[str]] = {}
    for node in source_corpus.iter_statements(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name.startswith("__") or node.returns is None:
            continue
        if "Path" not in ast.unparse(node.returns):
            continue
        called = _called_names(node)
        if called:
            calls.setdefault(node.name, set()).update(called)
    return calls


@lru_cache(maxsize=None)
def _transitive_path_factories_for(src: Path, paths_module: Path) -> frozenset[str]:
    """Cached by the actual (src, paths_module) pair, for the same monkeypatch
    reason as ``_path_factories_for``."""
    roots = _path_factories_for(paths_module)

    # Build a map: function_name -> set of names it calls, for every
    # Path-returning function in the tree. We only need function names (not
    # qualified paths) because the guard's detector matches bare call names.
    #
    # `require_substring="Path"`: a function can only carry a return
    # annotation containing "Path" if that literal is somewhere in the file's
    # raw text, so a file without it is never a Path-returning-function source.
    candidates: dict[str, set[str]] = {}  # name -> called names
    for _py, text in _iter_source(src, require_substring="Path"):
        # Merge: same-named functions across files union their callees.
        for name, called in _path_function_calls(text).items():
            candidates.setdefault(name, set()).update(called)

    # Fixed-point: expand the set until stable.
    forbidden = set(roots)
    changed = True
    while changed:
        changed = False
        for name, calls in candidates.items():
            if name in forbidden:
                continue
            if calls & forbidden:
                forbidden.add(name)
                changed = True

    return frozenset(forbidden)


def _called_names(node: ast.AST) -> set[str]:
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            name = getattr(sub.func, "id", None) or getattr(sub.func, "attr", None)
            if name:
                out.add(name)
    return out


@file_facts.per_text
def _import_time_calls(text: str) -> list[tuple[int, str, str, set[str]]]:
    """``(line, kind, target, called names)`` of each value a module computes at import."""
    try:
        tree = ast.parse(text)
    except SyntaxError:  # pragma: no cover - syntax is enforced elsewhere
        return []
    found: list[tuple[int, str, str, set[str]]] = []
    # The module, its classes and its functions are the only nodes read below.
    for node in (tree, *source_corpus.iter_statements(tree)):
        # module-level and class-body assignments
        if isinstance(node, (ast.Module, ast.ClassDef)):
            kind = "module" if isinstance(node, ast.Module) else "class-body"
            for stmt in node.body:
                if not isinstance(stmt, (ast.Assign, ast.AnnAssign)) or stmt.value is None:
                    continue
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                names = ",".join(getattr(t, "id", "?") for t in targets)
                found.append((stmt.lineno, kind, names, _called_names(stmt.value)))
        # function default arguments (evaluated once, at def time)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in (*node.args.defaults, *node.args.kw_defaults):
                if d is not None:
                    found.append(
                        (d.lineno, "def-default", f"{node.name}() default", _called_names(d))
                    )
    return [row for row in found if row[3]]


def _frozen_path_constants() -> tuple[str, ...]:
    """Every import-time evaluation of a path factory (transitively).

    Three shapes freeze identically at import and all three are covered:

    * a module-level assignment -- ``X = config_dir() / "a"``;
    * a **class-body** assignment -- ``class C: X = config_dir()`` (the class
      body executes when the module is imported);
    * a **function default argument** -- ``def f(d=config_dir())`` (defaults are
      evaluated once, at definition time).

    Walking only ``tree.body`` would miss the last two, which is how a guard can
    document a stronger invariant than it enforces.

    Uses the TRANSITIVE factory set so accessors that resolve through a
    paths.py factory (e.g. ``kiro_agents_dir_path()``, ``_subagents_dir()``)
    are also forbidden at module level.
    """
    return _frozen_path_constants_for(SRC, PATHS_MODULE)


@lru_cache(maxsize=None)
def _frozen_path_constants_for(src: Path, paths_module: Path) -> tuple[str, ...]:
    """Cached by the actual (src, paths_module) pair, for the same monkeypatch
    reason as ``_path_factories_for``."""
    factories = _transitive_path_factories_for(src, paths_module)
    offenders: list[str] = []
    for py, text in _iter_source(src):
        # App-internal test harnesses legitimately capture the real data-home
        # path before monkeypatching.
        if "tests" in py.parts:
            continue
        for line, kind, target, called in _import_time_calls(text):
            used = called & factories
            if used:
                offenders.append(
                    f"{py.relative_to(src)}:{line}  [{kind}] {target} = ...{sorted(used)[0]}()"
                )
    return tuple(offenders)


class TestNoImportTimePathResolution:
    def test_no_module_level_path_constants(self) -> None:
        with source_corpus.untraced():
            offenders = _frozen_path_constants()
        assert not offenders, (
            "Data-home path resolved at import time. Convert each to "
            "an override hook + accessor -- see the module docstring of this file "
            "for the pattern:\n  " + "\n  ".join(offenders)
        )

    def test_guard_can_actually_fail(self) -> None:
        """Negative control: the detector must flag a known-bad construct.

        An assertion that cannot fail is worthless, so prove the AST walk really
        catches the shape it exists to forbid.
        """
        bad = ast.parse("X = config_dir() / 'usage'")
        node = bad.body[0]
        assert isinstance(node, ast.Assign)
        assert "config_dir" in _called_names(node.value)
        assert "config_dir" in _path_factories()

    def test_annotated_and_nested_forms_are_detected(self) -> None:
        """An annotated or nested assignment is still a module-level capture."""
        annotated = ast.parse("X: Path = kiro_agents_dir() / 'a'").body[0]
        nested = ast.parse("X = (kiro_sessions_dir() / 'a').resolve()").body[0]
        for node in (annotated, nested):
            assert _called_names(node.value) & _path_factories()

    def test_transitive_accessor_is_detected(self) -> None:
        """A module-level call to an accessor (not just a paths.py factory) must
        be detected.

        Capturing ``kiro_agents_dir_path()`` at module level freezes the path, and
        the transitive closure is what lets the guard see it.
        """
        factories = _transitive_path_factories()
        # Simulate the offending pattern: X = kiro_agents_dir_path()
        bad = ast.parse("X = kiro_agents_dir_path()").body[0]
        assert isinstance(bad, ast.Assign)
        called = _called_names(bad.value)
        assert called & factories, "kiro_agents_dir_path should be in the transitive factory set"
        # Also for _subagents_dir
        bad2 = ast.parse("X = _subagents_dir()").body[0]
        assert _called_names(bad2.value) & factories

    def test_factory_set_excludes_non_path_helpers(self) -> None:
        """Precision control: only Path-returning helpers may be factories.

        ``paths.py`` also exports generically-named helpers that return other
        types. If those entered the factory set, the detector -- which matches a
        bare call name -- would flag unrelated module-level calls anywhere in the
        tree, and a guard that cries wolf gets weakened or deleted.
        """
        factories = _path_factories()
        assert {"config_dir", "kiro_sessions_dir", "kiro_agents_dir"} <= factories
        # non-Path returners in the same module must NOT be treated as factories
        for name in (
            "_safe_dir_name",  # -> str
            "_is_unsafe_home",  # -> bool
            "_in_linked_git_worktree",  # -> bool
        ):
            assert name not in factories, name
        # a Path | None returner still counts
        assert "_valid_override_home" in factories

    def test_transitive_closure_covers_accessors(self) -> None:
        """The transitive set must include accessors that resolve through paths.py."""
        factories = _transitive_path_factories()
        # Root factories from paths.py must be present
        assert {"config_dir", "kiro_sessions_dir", "kiro_agents_dir", "data_home"} <= factories
        # Accessors that call paths.py factories transitively must also be present
        assert "kiro_agents_dir_path" in factories, "kiro_agents_dir_path calls kiro_agents_dir"
        assert "_subagents_dir" in factories, "_subagents_dir calls data_home"
        assert "_token_usage_dir" in factories, "_token_usage_dir calls data_home"
        assert "_upload_dir" in factories, "_upload_dir calls data_home"
        assert "_screenshot_dir" in factories, "_screenshot_dir calls data_home"
        # Non-Path returners must still be excluded
        for name in (
            "_safe_dir_name",
            "_is_unsafe_home",
        ):
            assert name not in factories, name

    def test_detector_covers_class_body_and_default_args(
        self, tmp_path_factory, monkeypatch
    ) -> None:
        """Negative control for the two shapes a ``tree.body``-only walk misses.

        Both freeze at import exactly like a module constant: a class body runs
        on import, and a default argument is evaluated once at ``def`` time.
        Planted in a temp tree so the real source is untouched.
        """
        import sys

        mod = sys.modules[__name__]

        fake_src = tmp_path_factory.mktemp("fake-src") / "kiro_crew"
        (fake_src / "config").mkdir(parents=True)
        (fake_src / "config" / "paths.py").write_text(
            "from pathlib import Path\n\n\ndef config_dir() -> Path:\n    return Path('.')\n",
            encoding="utf-8",
        )
        (fake_src / "in_class.py").write_text(
            "class C:\n    DIR = config_dir() / 'a'\n", encoding="utf-8"
        )
        (fake_src / "in_default.py").write_text(
            "def f(d=config_dir()):\n    return d\n", encoding="utf-8"
        )
        monkeypatch.setattr(mod, "SRC", fake_src)
        monkeypatch.setattr(mod, "PATHS_MODULE", fake_src / "config" / "paths.py")

        found = _frozen_path_constants()
        kinds = {f.split("[")[1].split("]")[0] for f in found if "[" in f}
        assert "class-body" in kinds, found
        assert "def-default" in kinds, found

    def test_detector_covers_transitive_accessor(self, tmp_path_factory, monkeypatch) -> None:
        """A module-level call to an accessor that transitively calls a paths.py
        factory must be flagged.
        """
        import sys

        mod = sys.modules[__name__]

        fake_src = tmp_path_factory.mktemp("fake-src") / "kiro_crew"
        (fake_src / "config").mkdir(parents=True)
        (fake_src / "config" / "paths.py").write_text(
            "from pathlib import Path\n\n\ndef data_home() -> Path:\n    return Path('.')\n",
            encoding="utf-8",
        )
        # An accessor that calls data_home()
        (fake_src / "accessor.py").write_text(
            "from pathlib import Path\n\n"
            "def _subagents_dir() -> Path:\n"
            "    return data_home() / 'subagents'\n",
            encoding="utf-8",
        )
        # A module that freezes the accessor at import time
        (fake_src / "bad_module.py").write_text("FROZEN = _subagents_dir()\n", encoding="utf-8")
        monkeypatch.setattr(mod, "SRC", fake_src)
        monkeypatch.setattr(mod, "PATHS_MODULE", fake_src / "config" / "paths.py")

        found = _frozen_path_constants()
        assert any(
            "_subagents_dir" in f for f in found
        ), f"Transitive accessor not detected: {found}"


# (module import path, override constant, accessor) for every accessor that
# resolves through ``config_dir()``. The structural test above is the exhaustive
# half; this table is the behavioural half -- it proves the accessors actually
# FOLLOW a home change rather than merely not being constants.
#
# The override constant is listed so each case can be reset to ``None`` first:
# ``conftest.py``'s autouse ``_isolate_subagents_dir`` pins
# ``_SUBAGENTS_DIR`` to a tmp dir, and an override legitimately outranks the
# environment -- without the reset this test would assert the fixture, not the
# live-resolution branch it exists to cover.
_CONFIG_DIR_ACCESSORS = [
    ("kiro_crew.dashboard.handlers.usage", "_TOKEN_USAGE_DIR", "_token_usage_dir"),
    ("kiro_crew.cron", "_DEFAULT_DIR", "_default_dir"),
    ("kiro_crew.subagent_persistence", "_SUBAGENTS_DIR", "_subagents_dir"),
    ("kiro_crew.dashboard.handlers.files", "_UPLOAD_DIR", "_upload_dir"),
    ("kiro_crew.dashboard.handlers.files", "_SCREENSHOT_DIR", "_screenshot_dir"),
    ("kiro_crew.dashboard.handlers.hooks", "_HOOK_STORE_PATH", "_hook_store_path"),
    ("kiro_crew.dashboard.handlers.mcp", "_KIROCREW_MCP_JSON", "_kirocrew_mcp_json"),
    ("kiro_crew.slack.sessions_view", "_SESSIONS_DIR", "_sessions_dir"),
]


class TestAccessorsFollowTheLiveHome:
    """A post-import ``KIROCREW_HOME`` change must redirect every accessor.

    ``config_dir()`` returns a ``$KIROCREW_HOME`` override immediately, ahead of
    the cached default-home resolution branch, so the override path is live on
    every call. These modules are imported at collection time -- long before the
    env var below is set -- which is exactly the sequence that strands a
    module-level capture on the operator's real home.
    """

    def test_every_accessor_follows_a_post_import_home_change(self, tmp_path, monkeypatch):
        import importlib

        home = tmp_path / "home-a"
        monkeypatch.setenv("KIROCREW_HOME", str(home))

        stranded = []
        for mod_path, const, attr in _CONFIG_DIR_ACCESSORS:
            mod = importlib.import_module(mod_path)
            monkeypatch.setattr(mod, const, None)
            resolved = Path(getattr(mod, attr)())
            if not resolved.resolve().is_relative_to(home.resolve()):
                stranded.append(f"{mod_path}.{attr}() -> {resolved}")
        assert (
            not stranded
        ), "accessor did not follow KIROCREW_HOME set after import:\n  " + "\n  ".join(stranded)

    def test_accessor_tracks_a_second_change(self, tmp_path, monkeypatch):
        """Not merely read-once-late: it must re-resolve on every call."""
        import importlib

        mod = importlib.import_module("kiro_crew.dashboard.handlers.usage")
        first = tmp_path / "home-1"
        monkeypatch.setenv("KIROCREW_HOME", str(first))
        one = mod._token_usage_dir()
        second = tmp_path / "home-2"
        monkeypatch.setenv("KIROCREW_HOME", str(second))
        two = mod._token_usage_dir()
        assert one != two
        assert one.resolve().is_relative_to(first.resolve())
        assert two.resolve().is_relative_to(second.resolve())

    def test_override_hook_still_wins(self, tmp_path, monkeypatch):
        """The kept module-level name must still override, so the dozens of
        existing ``monkeypatch.setattr(mod, "_X", tmp)`` call sites keep working.
        """
        import importlib

        mod = importlib.import_module("kiro_crew.dashboard.handlers.usage")
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "ignored-home"))
        pinned = tmp_path / "pinned"
        monkeypatch.setattr(mod, "_TOKEN_USAGE_DIR", pinned)
        assert mod._token_usage_dir() == pinned


class TestResolutionDoesNotRepeatStartupMaintenance:
    """``data_home()`` must not re-run start-of-process maintenance per call.

    ``config_dir()`` is resolve + maintain: it also mkdirs the home and refreshes
    the recovery breadcrumb (a stat + a read). Resolving per call (the #874 fix)
    would otherwise put that on every caller -- including request handlers, where
    the breadcrumb refresh would run on the event loop as a side effect of asking
    where a directory is.

    Each assertion is paired with its negative control: the test proves
    ``config_dir()`` DOES perform the work, so a passing ``data_home()``
    assertion cannot be explained by the maintenance simply being dead.
    """

    def _count_maintenance(self, monkeypatch):
        from kiro_crew.config import paths

        calls: list[int] = []
        monkeypatch.setattr(paths, "_write_recovery_breadcrumb", lambda d: calls.append(1))
        return calls

    def test_repeat_calls_skip_maintenance_but_config_dir_still_runs_it(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.config import paths

        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        home = tmp_path / "resolved"
        home.mkdir()
        monkeypatch.setattr(paths, "_resolved_home", home)
        calls = self._count_maintenance(monkeypatch)

        assert paths.data_home() == home
        assert paths.data_home() == home
        assert calls == [], "data_home() re-ran start-of-process maintenance"

        # negative control: the maintenance is NOT dead -- config_dir() does it
        paths.config_dir()
        assert calls, "config_dir() no longer performs maintenance; test is vacuous"

    def test_first_resolution_still_performs_maintenance(self, tmp_path, monkeypatch):
        """Per START, not per call -- the breadcrumb refresh runs once per process."""
        from kiro_crew.config import paths

        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setattr(paths, "_resolved_home", None)
        monkeypatch.setattr(paths, "_resolve_default_home", lambda: tmp_path / "fresh")
        calls = self._count_maintenance(monkeypatch)

        paths.data_home()
        assert calls, "the first resolution in a process must still perform maintenance"

    def test_override_is_never_cached(self, tmp_path, monkeypatch):
        """A KIROCREW_HOME set after import must still be honoured.

        Caching would be cheaper but would freeze the home again, so the override
        branch deliberately delegates on every call.
        """
        from kiro_crew.config import paths

        monkeypatch.setattr(paths, "_resolved_home", tmp_path / "stale-default")
        first = tmp_path / "ov-1"
        monkeypatch.setenv("KIROCREW_HOME", str(first))
        assert paths.data_home().resolve() == first.resolve()
        second = tmp_path / "ov-2"
        monkeypatch.setenv("KIROCREW_HOME", str(second))
        assert paths.data_home().resolve() == second.resolve()

    def test_invalid_override_does_not_reopen_the_maintenance_path(self, tmp_path, monkeypatch):
        """An override naming a system dir must NOT re-run maintenance per call.

        ``config_dir()`` gates the override branch on ``_valid_override_home()``
        (set AND safe); an override like ``/usr`` is rejected there and
        resolution falls through to the default home, which mkdirs and refreshes
        the breadcrumb. So ``data_home()`` must gate on the
        SAME predicate -- testing merely "is the env var set" would send every
        call down the maintenance path and put the breadcrumb refresh back on the
        request path for anyone with a bad override.
        """
        from kiro_crew.config import paths

        home = tmp_path / "resolved"
        home.mkdir()
        monkeypatch.setattr(paths, "_resolved_home", home)

        # The filesystem/drive ROOT is rejected on every platform -- do NOT
        # hardcode a POSIX system dir like "/usr": on Windows that resolves to
        # ``D:/usr``, which is a perfectly ordinary path, so the override would
        # be ACCEPTED and this test would assert nothing. (CI on Windows caught
        # exactly that.) ``tmp_path.anchor`` is "/" on POSIX and "C:\\" (or the
        # runner's drive) on Windows.
        monkeypatch.setenv("KIROCREW_HOME", tmp_path.anchor)
        assert paths._valid_override_home() is None, "precondition: override rejected"

        calls = self._count_maintenance(monkeypatch)
        assert paths.data_home() == home
        assert paths.data_home() == home
        assert calls == [], "invalid override re-ran maintenance on every call"

    def test_valid_override_still_delegates(self, tmp_path, monkeypatch):
        """Negative control for the test above: a VALID override must delegate.

        Otherwise the previous test could pass simply because the override
        branch stopped working altogether.
        """
        from kiro_crew.config import paths

        monkeypatch.setattr(paths, "_resolved_home", tmp_path / "stale-default")
        good = tmp_path / "good-override"
        monkeypatch.setenv("KIROCREW_HOME", str(good))
        assert paths._valid_override_home() is not None
        assert paths.data_home().resolve() == good.resolve()


class TestConfigDirMemoIsNotServedAfterTheHomeIsCleared:
    """A ``config_dir()`` memo entry must not outlive the home it was built from.

    The entry is keyed on ``(raw KIROCREW_HOME, resolved home)`` and the suite's
    autouse isolation fixture clears ``_resolved_home`` per test precisely so a
    home resolved by one test can never be served to the next. That invalidation
    only holds if the default path keys the entry on the home it RETURNED. Keying
    it on a re-read of the global records ``(None, None, <that test's dir>)``
    whenever the resolution bypassed the global — a stubbed resolver, or a reset
    of the global landing between the resolve and the store — and then every
    later "no override, home not yet resolved" call, which is exactly the state
    the fixture recreates, hits that entry and gets the unrelated directory.

    MEASURED: with the key re-read from the global, running
    ``test_first_resolution_still_performs_maintenance`` (it stubs the resolver)
    before ``test/test_mcp_core.py::TestSpawnRunSessionKeyRouting::
    test_falls_back_to_pid_file`` in one process made the latter fail — the MCP
    session-key fallback looked for its ``session_pid_*.txt`` under the earlier
    test's tmp dir. Under ``-n auto`` whether the two share a worker varies per
    run, which is what made it an intermittent CI failure rather than a
    reproducible one.
    """

    def test_entry_from_a_bypassed_resolution_is_not_served_later(self, tmp_path, monkeypatch):
        from kiro_crew.config import paths

        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        stubbed = tmp_path / "stubbed"
        # The breadcrumb is incidental to what this test asserts, and it is the
        # one part of the default path that writes OUTSIDE the resolved home:
        # ``_write_recovery_breadcrumb`` targets ``Path.home()`` directly, so the
        # first phase below -- which resolves through a stubbed resolver, before
        # ``Path.home`` is patched -- would drop a real
        # ``~/.kirocrew.breadcrumb`` on the machine running the suite.
        monkeypatch.setattr(paths, "_write_recovery_breadcrumb", lambda _d: None)

        # A resolution that never writes ``_resolved_home`` (what a stubbed
        # resolver does, and what a concurrent reset of the global does).
        with monkeypatch.context() as m:
            m.setattr(paths, "_resolved_home", None)
            m.setattr(paths, "_resolve_default_home", lambda: stubbed)
            assert paths.config_dir() == stubbed
            assert paths._resolved_home is None, "precondition: global left unset"

        # The next caller's state: no override, resolution cache clear.
        monkeypatch.setattr(paths, "_resolved_home", None)
        real_home = tmp_path / "real-home"
        with patch("pathlib.Path.home", return_value=real_home):
            resolved = paths.config_dir()

        assert (
            resolved == real_home / ".kiro" / "crew"
        ), f"config_dir() served a memo entry from a foreign home: {resolved}"

    def test_the_memo_still_caches_a_normal_default_resolution(self, tmp_path, monkeypatch):
        """Negative control: the fix must not turn the memo off.

        Two consecutive default-path calls must hit the entry, which is what keeps
        the breadcrumb refresh once-per-process instead of once-per-call.
        """
        from kiro_crew.config import paths

        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setattr(paths, "_resolved_home", None)
        calls: list[int] = []
        monkeypatch.setattr(paths, "_write_recovery_breadcrumb", lambda d: calls.append(1))

        with patch("pathlib.Path.home", return_value=tmp_path / "home"):
            first = paths.config_dir()
            second = paths.config_dir()

        assert first == second == tmp_path / "home" / ".kiro" / "crew"
        assert calls == [1], f"memo did not serve the second call: {calls}"


class TestRecoveryBreadcrumb:
    @requires_symlinks
    def test_symlinked_breadcrumb_is_replaced_and_its_target_untouched(
        self, tmp_path: Path
    ) -> None:
        """A planted symlink can never redirect the write onto its target.

        The atomic rename replaces the directory entry at the breadcrumb path
        without following it: the symlink is consumed (a regular breadcrumb
        takes its place) and the file it pointed at keeps its exact content.
        """
        from kiro_crew.config import paths

        data_home = tmp_path / "data-home"
        crumb = tmp_path / paths.RECOVERY_BREADCRUMB_NAME
        target = tmp_path / "target"
        target.write_text("leave this untouched", encoding="utf-8")
        os.symlink(target, crumb)

        with patch("pathlib.Path.home", return_value=tmp_path):
            paths._write_recovery_breadcrumb(data_home)

        assert target.read_text(encoding="utf-8") == "leave this untouched"
        assert crumb.is_file() and not crumb.is_symlink()
        assert str(data_home) in crumb.read_text(encoding="utf-8")

    def test_normal_breadcrumb_write_is_private_and_contains_the_data_home(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.config import paths

        data_home = tmp_path / "data-home"
        crumb = tmp_path / paths.RECOVERY_BREADCRUMB_NAME

        with patch("pathlib.Path.home", return_value=tmp_path):
            paths._write_recovery_breadcrumb(data_home)

        assert str(data_home) in crumb.read_text(encoding="utf-8")
        if os.name == "posix":
            # Windows has no POSIX permission bits; st_mode reads 0o666 there.
            assert stat.S_IMODE(crumb.stat().st_mode) == 0o600

    def test_existing_breadcrumb_that_contains_the_data_home_is_unchanged(
        self, tmp_path: Path
    ) -> None:
        """Up-to-date breadcrumbs are not churned - where the safe read exists.

        The idempotence read is gated on ``O_NOFOLLOW``: platforms that have it
        (POSIX) skip the rewrite when the recorded path is current; platforms
        that lack it (Windows) deliberately rewrite every start, so there the
        assertion is that the rewrite lands a valid breadcrumb.
        """
        from kiro_crew.config import paths

        data_home = tmp_path / "data-home"
        crumb = tmp_path / paths.RECOVERY_BREADCRUMB_NAME
        existing_content = f"existing pointer: {data_home}\n"
        crumb.write_text(existing_content, encoding="utf-8")

        with patch("pathlib.Path.home", return_value=tmp_path):
            paths._write_recovery_breadcrumb(data_home)

        if hasattr(os, "O_NOFOLLOW"):
            assert crumb.read_text(encoding="utf-8") == existing_content
        else:
            assert str(data_home) in crumb.read_text(encoding="utf-8")

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
    def test_fifo_at_breadcrumb_path_neither_hangs_nor_survives(self, tmp_path: Path) -> None:
        """A non-regular file at the breadcrumb path must not stall startup.

        The old idempotence check called ``read_text`` after a ``is_symlink``
        re-check; a FIFO (or a symlink swapped in after the check) would make
        that read block forever or follow the swap. The read now goes through a
        no-follow, non-blocking descriptor gated on ``S_ISREG``, so a FIFO is
        skipped and atomically replaced by the real breadcrumb.
        """
        from kiro_crew.config import paths

        data_home = tmp_path / "data-home"
        crumb = tmp_path / paths.RECOVERY_BREADCRUMB_NAME
        os.mkfifo(crumb)

        with patch("pathlib.Path.home", return_value=tmp_path):
            paths._write_recovery_breadcrumb(data_home)

        assert crumb.is_file() and not crumb.is_symlink()
        assert str(data_home) in crumb.read_text(encoding="utf-8")

    def test_without_o_nofollow_the_read_is_skipped_and_write_still_lands(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Platforms lacking O_NOFOLLOW (Windows) must skip the idempotence read.

        An open without O_NOFOLLOW would follow a raced symlink (e.g. to an
        unreachable UNC path, stalling startup), so the function goes straight
        to the atomic rewrite there. Startup must not crash and the breadcrumb
        must still land correctly.
        """
        from kiro_crew.config import paths

        data_home = tmp_path / "data-home"
        crumb = tmp_path / paths.RECOVERY_BREADCRUMB_NAME
        crumb.write_text(f"already points at {data_home}\n", encoding="utf-8")
        monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)

        with patch("pathlib.Path.home", return_value=tmp_path):
            paths._write_recovery_breadcrumb(data_home)

        assert crumb.is_file() and not crumb.is_symlink()
        assert str(data_home) in crumb.read_text(encoding="utf-8")
