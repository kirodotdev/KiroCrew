"""The member essentials facade keeps the patch seams the one module had.

``kiro_crew.member_essential_context`` is a mirror facade (:mod:`kiro_crew._facade_mirror`)
over ``member_essential_limits``, ``member_essential_roots`` and ``member_essential_notes``.
Its own code (the walks, the readers, the envelope) and the owners' code read the names
they share as plain module globals, so a patch through the facade reaches the owners only
because the mirror writes it into every module holding the name.

``test/test_facade_mirror_guards.py`` holds every mirrored facade to the shared rules (one
object per name, the manifest, owners never importing their facade, no shared global
rebound). These tests pin what is particular to this facade: every name the test trees
patch through it reaches every module holding it, and the scan finds the seams it is known
to have; the owners are its three siblings, lowest layer first; every name an owner
defines is still bound here, as its owner's object; a root table, a root spelling and the
path screen patched here reach the screen in its owner; and a moved error class still
reports this module as its own.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import facade_mirror_scan
import pytest
import source_corpus

from kiro_crew import _facade_mirror
from kiro_crew import member_essential_context as mec
from kiro_crew import member_essential_limits, member_essential_notes, member_essential_roots

pytestmark = pytest.mark.xdist_group(name="tree_scan_member_essential_context_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers; each is
#: the same for every facade, so it is written once there and parametrized per module.
SHARED_FACADE_CHECKS = ("known_seams", "corpus_gate")

FACADE = "kiro_crew.member_essential_context"
#: The owners, lowest layer first: the screen and the notes read the limits module.
OWNERS = (
    "kiro_crew.member_essential_limits",
    "kiro_crew.member_essential_roots",
    "kiro_crew.member_essential_notes",
)
_THIS_FILE = Path(__file__).resolve()

#: Names the test trees are known to patch through the facade, one from each kind of seam
#: it has: the root table the screen owner builds and this module's fence reads, a root
#: spelling only the screen owner reads, the path screen both read, a config helper only
#: the screen owner reads, and a cap the limits owner defines and this module reads. The
#: scan below must find all of them, so a scanner that stops matching goes red instead of
#: passing over nothing.
_KNOWN_SEAMS = frozenset(
    {
        "ESSENTIAL_MAX_CHARS",
        "_comparable_root",
        "_managed_root_table",
        "validate_file_path",
        "workspace_dir_for",
    }
)


def _index() -> _facade_mirror.MirrorIndex:
    return mec.__dict__[_facade_mirror.INDEX_ATTRIBUTE]


def _family() -> list[ModuleType]:
    return [mec, member_essential_limits, member_essential_roots, member_essential_notes]


def _test_tree_files() -> list[Path]:
    root = source_corpus.repo_root()
    out = []
    for path in source_corpus.repo_files_named(".py"):
        rel = path.relative_to(root).as_posix()
        if rel == "conftest.py" or rel.startswith("test/") or "/tests/" in rel:
            out.append(path)
    return out


@functools.lru_cache(maxsize=1)
def _corpus_patched_names() -> frozenset[str]:
    """Every name the test trees patch through the facade, scanned once per worker."""
    found: set[str] = set()
    for path in _test_tree_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        if "member_essential_context" not in text:
            continue
        try:
            found |= facade_mirror_scan.patched_names(text, {FACADE: FACADE}).get(FACADE, set())
        except SyntaxError:
            continue
    return frozenset(found)


class _Reached(BaseException):
    """Raised by a stub to prove the reader read the patched name."""


def _raiser(label: str) -> Callable[..., object]:
    def _stub(*_args: object, **_kwargs: object) -> object:
        raise _Reached(label)

    return _stub


def _imported(module: ModuleType) -> set[str]:
    assert module.__file__ is not None
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    return {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}


def test_the_test_tree_walk_reaches_this_file() -> None:
    walked = {path.resolve() for path in _test_tree_files()}
    assert _THIS_FILE in walked
    assert source_corpus.repo_root() / "test" / "test_member_essential_context_root_table.py" in (
        walked
    )


def test_a_facade_patch_of_every_scanned_name_reaches_every_module_holding_it() -> None:
    """The reach the unsplit module had: a write to ``member_essential_context.<name>`` was
    what every reader of that name read. Each module of the family that binds a patched name
    must see the patched object, and the undo must restore all of them."""
    family = _family()
    missed: dict[str, list[str]] = {}
    for name in sorted(_corpus_patched_names()):
        if not hasattr(mec, name):
            continue
        sentinel = object()
        holders = [module for module in family if name in vars(module)]
        before = {module.__name__: vars(module)[name] for module in holders}
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(mec, name, sentinel)
            stale = [m.__name__ for m in holders if vars(m).get(name) is not sentinel]
            if getattr(mec, name) is not sentinel:
                stale.append(FACADE)
        restored = {module.__name__: vars(module).get(name) for module in holders}
        if stale or restored != before:
            missed[name] = stale or ["undo"]
    assert missed == {}
    assert _index().divergent() == ()


def test_the_owners_are_the_three_siblings_lowest_layer_first() -> None:
    """The screen and the notes read the limits, never the reverse, and neither reads the
    other, so the limits owner is listed first and answers a read of a name both bind."""
    assert _index().owners == OWNERS
    limits, roots, notes = OWNERS
    assert not set(OWNERS) & _imported(member_essential_limits)
    assert set(OWNERS) & _imported(member_essential_roots) == {limits}
    assert set(OWNERS) & _imported(member_essential_notes) == {limits}
    assert FACADE not in set().union(*(_imported(m) for m in _family()[1:]))
    assert roots not in _imported(member_essential_notes)


def test_every_name_an_owner_defines_is_bound_here_as_its_object() -> None:
    """These names were this module's own before the split, so ``vars()`` still reads them
    here, and a ``mock.patch.object`` of one is undone by one write per holder."""
    unbound: dict[str, list[str]] = {}
    for owner in _family()[1:]:
        assert owner.__file__ is not None
        tree = ast.parse(Path(owner.__file__).read_text(encoding="utf-8"))
        defined = _facade_mirror._defined_names(tree)
        assert defined, f"{owner.__name__} defines nothing -- the scan read nothing"
        missing = sorted(name for name in defined if vars(mec).get(name) is not vars(owner)[name])
        if missing:
            unbound[owner.__name__] = missing
    assert unbound == {}


def test_a_root_table_patched_here_reaches_the_scope_and_the_screen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(mec, "_managed_root_table", _raiser("table"))
    assert vars(member_essential_roots)["_managed_root_table"] is mec._managed_root_table
    with pytest.raises(_Reached):
        with mec._managed_roots_scope():
            pass
    with pytest.raises(_Reached):
        mec._refuse_managed_source(tmp_path / "guide.md")


def test_a_root_spelling_patched_here_reaches_the_table_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mec, "_comparable_root", _raiser("root"))
    with pytest.raises(_Reached):
        mec._managed_root_table()


def test_the_path_screen_patched_here_reaches_the_screen_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(mec, "validate_file_path", _raiser("screen"))
    assert vars(member_essential_roots)["validate_file_path"] is mec.validate_file_path
    with pytest.raises(_Reached):
        mec._admitted_root(tmp_path)
    with pytest.raises(_Reached):
        mec._admitted_project_root(str(tmp_path))


def test_a_moved_error_still_reports_this_module() -> None:
    """A traceback renders a raised class as ``module.qualname``, and callers import these
    classes from this module."""
    classes = [
        value
        for name, value in vars(member_essential_limits).items()
        if isinstance(value, type) and issubclass(value, Exception) and not name.startswith("__")
    ]
    assert {cls.__qualname__ for cls in classes} >= {
        "MemberEssentialContextError",
        "_ManagedEssentialSourceError",
        "_OutsideRootEssentialSourceError",
        "_OversizedEssentialSourceError",
        "_UnreadableEssentialSourceError",
    }
    for cls in classes:
        assert cls.__module__ == FACADE, cls.__qualname__
        assert getattr(mec, cls.__qualname__) is cls
    error = mec._ManagedEssentialSourceError("managed", workspace_entry="memory")
    assert isinstance(error, mec.MemberEssentialContextError)
    assert error.workspace_entry == "memory"
