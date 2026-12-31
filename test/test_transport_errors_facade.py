"""The ACP error taxonomy facade keeps the patch seams the one module had.

``kiro_crew.acp.transport_errors`` is a mirror facade (:mod:`kiro_crew._facade_mirror`)
over ``transport_errors_model`` and ``transport_errors_classification``. Its own code
(the exception classes, the formatter, the raise path) and the owners' code read the
names they share as plain module globals, so a patch through the facade reaches the
owners only because the mirror writes it into every module holding the name.

``test/test_facade_mirror_guards.py`` holds every mirrored facade to the shared rules (one
object per name, the manifest, owners never importing their facade, no shared global
rebound). These tests pin what is particular to this facade: every name the test trees
patch through it reaches every module holding it, and the scan finds the seams it is known
to have; the owners are its two siblings, lowest layer first; every name the
classification defines is still bound here, as its owner's object; one write of the
credential-propagation probe, made here or forwarded here from ``kiro_crew.acp.client``,
reaches both the formatter here and the classifier in its owner; a pattern and a model
helper patched here reach the owner that reads them; and a name only an owner binds is
served and patched there.
"""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import facade_mirror_scan
import pytest
import source_corpus

from kiro_crew import _facade_mirror
from kiro_crew.acp import client as acp_client
from kiro_crew.acp import (
    transport_errors,
    transport_errors_classification,
    transport_errors_model,
)

pytestmark = pytest.mark.xdist_group(name="tree_scan_transport_errors_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers; each is
#: the same for every facade, so it is written once there and parametrized per module.
SHARED_FACADE_CHECKS = ("known_seams", "corpus_gate")

FACADE = "kiro_crew.acp.transport_errors"
#: The owners, lowest layer first: the classification reads the model patterns.
OWNERS = ("kiro_crew.acp.transport_errors_model", "kiro_crew.acp.transport_errors_classification")
_THIS_FILE = Path(__file__).resolve()

#: Names the test trees are known to patch through the facade, one from each kind of seam
#: it has: the retry verdict the raise path reads, the probe the formatter and the
#: classifier both read, a pattern the classification owns, a helper the model owner
#: imports, and a pattern only the model owner binds. The scan below must find all of
#: them, so a scanner that stops matching goes red instead of passing over nothing.
_KNOWN_SEAMS = frozenset(
    {
        "_RE_AUTH",
        "_RE_KAS_INVALID_MODEL_TYPE",
        "_is_transient_raw_error",
        "is_credential_propagation_delay",
        "model_is_unusable",
    }
)

#: Text the formatter and the classifier both read past every earlier branch, so the
#: credential-propagation probe is the next thing either one asks.
_UNNAMED = "nothing the earlier patterns name"


def _index() -> _facade_mirror.MirrorIndex:
    return transport_errors.__dict__[_facade_mirror.INDEX_ATTRIBUTE]


def _family() -> list[ModuleType]:
    return [transport_errors, transport_errors_model, transport_errors_classification]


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
        if "transport_errors" not in text:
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


def test_the_test_tree_walk_reaches_this_file() -> None:
    walked = {path.resolve() for path in _test_tree_files()}
    assert _THIS_FILE in walked
    assert source_corpus.repo_root() / "test" / "test_acp_client_transient_errors.py" in walked


def test_a_facade_patch_of_every_scanned_name_reaches_every_module_holding_it() -> None:
    """The reach the unsplit module had: a write to ``transport_errors.<name>`` was what
    every reader of that name read. Each module of the family that binds a patched name
    must see the patched object, and the undo must restore all of them."""
    family = _family()
    missed: dict[str, list[str]] = {}
    for name in sorted(_corpus_patched_names()):
        if not hasattr(transport_errors, name):
            continue
        sentinel = object()
        holders = [module for module in family if name in vars(module)]
        before = {module.__name__: vars(module)[name] for module in holders}
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(transport_errors, name, sentinel)
            stale = [m.__name__ for m in holders if vars(m).get(name) is not sentinel]
            if getattr(transport_errors, name) is not sentinel:
                stale.append(FACADE)
        restored = {module.__name__: vars(module).get(name) for module in holders}
        if stale or restored != before:
            missed[name] = stale or ["undo"]
    assert missed == {}
    assert _index().divergent() == ()


def test_the_owners_are_the_two_siblings_lowest_layer_first() -> None:
    """The classification reads the model patterns, never the reverse, so the model owner
    is listed first and answers a read of a name both bind."""
    assert _index().owners == OWNERS

    def imported(module: ModuleType) -> set[str]:
        assert module.__file__ is not None
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        return {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}

    assert transport_errors_model.__name__ in imported(transport_errors_classification)
    assert not set(OWNERS) & imported(transport_errors_model)


def test_every_name_the_classification_defines_is_bound_here_as_its_object() -> None:
    """These names were this module's own before the split, so ``vars()`` still reads them
    here, and a ``mock.patch.object`` of one is undone by one write per holder."""
    assert transport_errors_classification.__file__ is not None
    tree = ast.parse(Path(transport_errors_classification.__file__).read_text(encoding="utf-8"))
    defined = _facade_mirror._defined_names(tree)
    assert defined, "the classification defines nothing -- the scan read nothing"
    unbound = sorted(
        name
        for name in defined
        if vars(transport_errors).get(name) is not vars(transport_errors_classification)[name]
    )
    assert unbound == []


def test_a_propagation_probe_patched_here_reaches_the_formatter_and_the_classifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transport_errors, "is_credential_propagation_delay", _raiser("probe"))
    with pytest.raises(_Reached):
        transport_errors._format_acp_error({"code": -32603, "message": "", "data": _UNNAMED})
    with pytest.raises(_Reached):
        transport_errors.classify_provider_error(_UNNAMED)


def test_a_propagation_probe_forwarded_from_the_client_reaches_both_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client forwards the probe to this module, so one client write lands here and,
    through the mirror, in the classification as well."""
    assert acp_client._EXPORTS["is_credential_propagation_delay"] == FACADE
    stub = _raiser("probe")
    monkeypatch.setattr(acp_client, "is_credential_propagation_delay", stub)
    assert vars(transport_errors)["is_credential_propagation_delay"] is stub
    assert vars(transport_errors_classification)["is_credential_propagation_delay"] is stub
    with pytest.raises(_Reached):
        transport_errors._format_acp_error({"code": -32603, "message": "", "data": _UNNAMED})
    with pytest.raises(_Reached):
        transport_errors.classify_provider_error(_UNNAMED)


def test_an_auth_pattern_patched_here_reaches_the_owner_that_reads_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    word = "sentinel-auth-word"
    assert transport_errors.is_auth_failure_output(word) is False
    pattern = re.compile(word)
    monkeypatch.setattr(transport_errors, "_RE_AUTH", pattern)
    assert vars(transport_errors)["_RE_AUTH"] is pattern
    assert vars(transport_errors_classification)["_RE_AUTH"] is pattern
    assert transport_errors.is_auth_failure_output(word) is True
    verdict = transport_errors.classify_provider_error(word)
    assert verdict.kind == transport_errors.PROVIDER_ERROR_AUTH
    assert verdict.retryable is False


def test_a_model_helper_patched_here_reaches_the_model_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _raiser("model_is_unusable")
    monkeypatch.setattr(transport_errors, "model_is_unusable", stub)
    assert vars(transport_errors)["model_is_unusable"] is stub
    assert vars(transport_errors_model)["model_is_unusable"] is stub
    with pytest.raises(_Reached):
        transport_errors._auto_remedy(None)


def test_a_name_only_an_owner_binds_is_served_and_patched_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "_RE_KAS_INVALID_MODEL_TYPE"
    assert name not in vars(transport_errors)
    assert _index().exports[name] == transport_errors_model.__name__
    assert getattr(transport_errors, name) is vars(transport_errors_model)[name]
    pattern = re.compile("sentinel-model-type")
    monkeypatch.setattr(transport_errors, "_RE_KAS_INVALID_MODEL_TYPE", pattern)
    assert vars(transport_errors_model)[name] is pattern
    assert name not in vars(transport_errors)
