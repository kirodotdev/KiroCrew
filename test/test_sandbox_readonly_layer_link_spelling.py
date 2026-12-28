"""An exception reached through a link below its read-only entry is refused, whatever spelling.

``operator_readonly_layer`` refuses an ``agent.sandbox_readonly_exceptions`` entry whose
canonical path is not its read-only entry's canonical path plus the same suffix: the
agent can write the exception's own name, so it can swap a directory for a link to a
read-only sibling. The entry holding the exception is found through either spelling of
the entry, so an entry named through a link (``/mnt/link`` -> ``/mnt/real``) still
judges an exception named by its real path. The probes are built by hand, so nothing
here touches the filesystem.
"""

from __future__ import annotations

import sys

import pytest
from test_sandbox_readonly_layer import BOTH, _host, _messages, _plan, _probe

from kiro_crew import sandbox_plan

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

LINK = "/mnt/link"
REAL = "/mnt/real"
SIBLING = f"{REAL}/ro_sibling"


def _swapped(entry: str, exceptions: str) -> sandbox_plan.PlanHost:
    """A read-only *entry*, a writable ``w`` inside it, and ``w/x`` swapped for a link to a
    read-only sibling, the entry spelled through *entry* and the exceptions through
    *exceptions*."""
    return _host(
        (_probe(entry, canonical=REAL),),
        (
            _probe(f"{exceptions}/w", canonical=f"{REAL}/w"),
            _probe(f"{exceptions}/w/x", canonical=SIBLING),
        ),
    )


def _link_refusals(plan: sandbox_plan.ConfinementPlan) -> list[str]:
    return [m for m in _messages(plan) if "passes through a symbolic link" in m]


@BOTH
@pytest.mark.parametrize(
    ("entry", "exceptions"),
    [(REAL, REAL), (LINK, LINK), (LINK, REAL)],
    ids=["all-real", "all-link", "entry-link-exceptions-real"],
)
def test_a_swapped_exception_is_refused_in_every_spelling(
    backend: str, entry: str, exceptions: str
) -> None:
    plan = _plan(backend, _swapped(entry, exceptions))

    assert SIBLING not in plan.operator_writable
    assert f"{REAL}/w" in plan.operator_writable
    assert _link_refusals(plan) == [
        "SECURITY: ignoring agent.sandbox_readonly_exceptions entry "
        f"{exceptions + '/w/x'!r}: it passes through a symbolic link below {entry!r}"
    ]


@BOTH
@pytest.mark.parametrize("deeper_first", [False, True], ids=["outer-first", "deeper-first"])
@pytest.mark.parametrize("swapped", [False, True], ids=["unchanged", "swapped"])
def test_deepest_entry_judges_the_exception(
    backend: str, deeper_first: bool, swapped: bool
) -> None:
    outer = _probe("/alias", canonical="/data")
    deeper = _probe("/data/media", canonical="/vol")
    entries = (deeper, outer) if deeper_first else (outer, deeper)
    canonical = "/vol/sibling" if swapped else "/vol/exports"
    exception = _probe("/data/media/exports", canonical=canonical)
    plan = _plan(backend, _host(entries, (exception,)))

    if swapped:
        assert not plan.operator_writable
        assert _link_refusals(plan) == [
            "SECURITY: ignoring agent.sandbox_readonly_exceptions entry "
            "'/data/media/exports': it passes through a symbolic link below '/data/media'"
        ]
    else:
        assert canonical in plan.operator_writable
        assert _link_refusals(plan) == []


def test_the_namespace_payload_never_lists_the_sibling_as_writable() -> None:
    """The launcher binds ``operator_writable_dirs`` read-write, so the sibling must not be there."""
    plan = _plan(sandbox_plan.BACKEND_NAMESPACE, _swapped(LINK, REAL))
    payload = sandbox_plan.namespace_payload(plan)

    assert payload["operator_readonly_dirs"] == [REAL]
    assert payload["operator_writable_dirs"] == [f"{REAL}/w"]


@BOTH
def test_an_exception_named_by_its_real_path_under_a_linked_entry_is_kept(backend: str) -> None:
    """The mixed spelling with no swap: the suffix matches, so nothing is refused."""
    plan = _plan(
        backend,
        _host((_probe(LINK, canonical=REAL),), (_probe(f"{REAL}/w"), _probe(f"{REAL}/w/y"))),
    )

    assert f"{REAL}/w" in plan.operator_writable
    assert f"{REAL}/w/y" in plan.operator_writable
    assert _link_refusals(plan) == []


@BOTH
def test_an_entry_under_a_symlinked_root_keeps_exceptions_in_its_real_spelling(
    backend: str,
) -> None:
    """``/tmp`` -> ``/private/tmp`` on macOS, the exception named by its real path."""
    plan = _plan(
        backend,
        _host(
            (_probe("/tmp/drive", canonical="/private/tmp/drive"),),
            (_probe("/private/tmp/drive/docs"),),
        ),
    )

    assert "/private/tmp/drive/docs" in plan.operator_writable
    assert _link_refusals(plan) == []
