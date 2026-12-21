"""The ``POST /v1/responses`` facade keeps the patch seams the one module had.

``kiro_crew.dashboard.crew_api_responses`` is a mirror facade (:mod:`kiro_crew._facade_mirror`)
over the ``kiro_crew.dashboard.crew_api_response_answer`` owner, and keeps the route, its
request parsing, the conversation context and the turn's records itself. Callers, tests
and documents still reach every name as ``kiro_crew.dashboard.crew_api_responses.<name>``,
and the moved code reads its names as plain module globals, so a patch through the facade
reaches that code only because the mirror writes it into every module holding the name.

``test/test_facade_mirror_guards.py`` holds every mirrored facade to the shared rules.
These tests pin what is particular to this facade: every name the test trees patch
through it reaches every module holding it; the owner list is the answer module alone;
the code the facade keeps stays bound on it; the family logs under the facade's name;
and the moved exception classes keep the facade's module.
"""

from __future__ import annotations

import functools
import importlib
import sys
from pathlib import Path
from types import ModuleType

import facade_mirror_scan
import pytest
import source_corpus

from kiro_crew import _facade_mirror
from kiro_crew.dashboard import crew_api_responses

pytestmark = pytest.mark.xdist_group(name="tree_scan_crew_api_responses_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers; each is
#: the same for every facade, so it is written once there and parametrized per module.
SHARED_FACADE_CHECKS = ("known_seams", "corpus_gate")

FACADE = "kiro_crew.dashboard.crew_api_responses"
OWNERS = ("kiro_crew.dashboard.crew_api_response_answer",)
_THIS_FILE = Path(__file__).resolve()

#: Names the test trees are known to patch through the facade, one of each seam it has:
#: the answer the route awaits, the reader's wake and its lost-caller probe, the Stop and
#: the stream write the answer module calls, and the engine entry the route keeps. The
#: scan below must find all of them, so a scanner that stops matching goes red instead of
#: passing over nothing.
_KNOWN_SEAMS = frozenset(
    {
        "_answer",
        "WAKE_SECS",
        "_client_gone",
        "stop_slot_turn",
        "write_sse_or_abort",
        "_run_chat",
    }
)

#: Code the facade keeps for itself: bound on it, never served from an owner.
_KEPT = frozenset({"logger", "parse_request", "_TurnStream", "_respond", "_run", "api_responses"})

#: Moved classes whose module shows in tracebacks and reprs: they keep the facade's.
_FACADE_MODULE_CLASSES = ("Refusal", "CallerGone")


def _index() -> _facade_mirror.MirrorIndex:
    return crew_api_responses.__dict__[_facade_mirror.INDEX_ATTRIBUTE]


def _family() -> list[ModuleType]:
    return [crew_api_responses, *(sys.modules[name] for name in _index().owners)]


def _test_tree_files() -> list[Path]:
    root = source_corpus.repo_root()
    tests = root / "test"
    out = []
    for path in source_corpus.repo_files_named(".py"):
        rel = path.relative_to(root).as_posix()
        if rel == "conftest.py" or path.is_relative_to(tests) or "/tests/" in rel:
            out.append(path)
    return out


@functools.lru_cache(maxsize=1)
def _corpus_patched_names() -> frozenset[str]:
    """Every name the test trees patch through the facade, scanned once per worker."""
    found: set[str] = set()
    for path in _test_tree_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        if "crew_api_responses" not in text:
            continue
        names = facade_mirror_scan.patched_names(text, {FACADE: FACADE})
        found |= names.get(FACADE, set())
    return frozenset(found)


def test_a_facade_patch_of_every_scanned_name_reaches_every_module_holding_it() -> None:
    """The reach the unsplit module had: a write to ``crew_api_responses.<name>`` was what
    every reader of that name read. Each module of the family that binds a patched name
    must see the patched object, and the undo must restore all of them."""
    family = _family()
    missed: dict[str, list[str]] = {}
    for name in sorted(_corpus_patched_names()):
        if not hasattr(crew_api_responses, name):
            continue
        sentinel = object()
        holders = [module for module in family if name in vars(module)]
        originals = {module.__name__: vars(module)[name] for module in holders}
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(crew_api_responses, name, sentinel)
            stale = [m.__name__ for m in holders if vars(m).get(name) is not sentinel]
            if getattr(crew_api_responses, name) is not sentinel:
                stale.append(FACADE)
        stale += [
            f"{m.__name__} (undo)"
            for m in holders
            if vars(m).get(name) is not originals[m.__name__]
        ]
        if stale:
            missed[name] = stale
    assert missed == {}
    assert _index().divergent() == ()


def test_the_owners_are_the_answer_module_alone() -> None:
    """The facade loads one owner, and the default read path serves every moved name."""
    index = _index()
    assert index.owners == OWNERS
    assert index.forward_reads == "sys_modules_first"
    assert dict(index.forwards) == {}
    assert dict(index.served) == dict(index.exports)


def test_the_facade_binds_the_code_it_keeps_for_itself() -> None:
    """The kept code stays defined in ``crew_api_responses.py``: bound there, served by no
    owner."""
    assert sorted(_KEPT - set(vars(crew_api_responses))) == []
    assert sorted(_KEPT & set(_index().exports)) == []
    defined = {
        getattr(vars(crew_api_responses)[name], "__module__", FACADE)
        for name in _KEPT - {"logger", "api_responses"}
    }
    assert defined == {FACADE}


def test_the_family_logs_under_the_facade_name() -> None:
    """One logger, still named for the facade module, held by every module that logs."""
    assert crew_api_responses.logger.name == FACADE
    others = [
        m.__name__
        for m in _family()
        if vars(m).get("logger", crew_api_responses.logger) is not crew_api_responses.logger
    ]
    assert others == []


def test_the_moved_classes_keep_the_facade_module() -> None:
    """A moved class still names the facade as its module, and that name resolves to it."""
    for name in _FACADE_MODULE_CLASSES:
        cls = getattr(crew_api_responses, name)
        assert cls.__module__ == FACADE, name
        assert getattr(importlib.import_module(cls.__module__), cls.__qualname__) is cls


def test_the_test_tree_walk_reaches_this_file() -> None:
    walked = {path.resolve() for path in _test_tree_files()}
    assert _THIS_FILE in walked
    assert source_corpus.repo_root() / "test" / "test_crew_api_responses.py" in walked
