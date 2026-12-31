"""A folder comparison's stall is charged to the mounts of both spellings.

The resolver child looks up both spellings in one request and is killed at the deadline
before it can say which one it was on, so each spelling's stall prefix is admitted,
charged and cleared like a single lookup's.
"""

from __future__ import annotations

import sys

import pytest

from kiro_crew.security import paths as security_paths
from kiro_crew.subprocess_pool import SubprocessPoolTimeout

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

_HEALTHY, _HUNG = "/KcMount/Share/hooks", "/kcmount/share/hooks"


def _fresh_resolver_state(monkeypatch: pytest.MonkeyPatch, degraded: dict) -> None:
    monkeypatch.setattr(security_paths, "_path_resolve_degraded", degraded)
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})


@_POSIX_ONLY
def test_a_comparison_that_stalls_charges_the_mounts_of_both_spellings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The child is killed before it can say which spelling it was on, so a stall charges
    the mount of each, and a later comparison naming the second one is not asked again."""
    _fresh_resolver_state(monkeypatch, {})
    syscall = min(security_paths._FS_BLOCKING_SYSCALLS or {6})
    requests: list[int] = []

    class _WedgedChild:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            requests.append(op)
            raise SubprocessPoolTimeout("stub child wedged", child_syscall=str(syscall).encode())

        def note_filesystem_stall(self) -> None:
            """Kept off the real pool."""

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _WedgedChild())

    with pytest.raises(security_paths.PathResolutionStalled):
        security_paths._same_folder_on_disk(_HEALTHY, _HUNG, candidate=False)
    with pytest.raises(security_paths.PathResolutionStalled) as again:
        security_paths._same_folder_on_disk("/KcOther/Share/hooks", _HUNG, candidate=False)

    charged = security_paths._path_resolve_degraded
    assert security_paths._stall_prefix(_HUNG) in charged
    assert security_paths._stall_prefix(_HEALTHY) in charged
    assert again.value.cause == security_paths.StallCause.COOLDOWN_OPEN
    assert len(requests) == 1


@_POSIX_ONLY
def test_a_second_spelling_that_stalled_before_is_re_probed_like_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once its cooldown lapses, a second spelling that stalled is not re-probed on the
    pool's last child, and an answer clears its history so the next stall starts afresh."""
    stalled_before = security_paths._stall_prefix(_HUNG)
    _fresh_resolver_state(monkeypatch, {stalled_before: (0.0, 3)})
    requests: list[int] = []

    class _AnsweringChild:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            requests.append(op)
            return b"1"

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _AnsweringChild())
    monkeypatch.setattr(security_paths, "_pool_down_to_last_child", lambda: True)

    with pytest.raises(security_paths.PathResolutionStalled) as deferred:
        security_paths._same_folder_on_disk(_HEALTHY, _HUNG, candidate=False)
    assert deferred.value.cause == security_paths.StallCause.REPROBE_DEFERRED
    assert requests == []

    _fresh_resolver_state(monkeypatch, {stalled_before: (0.0, 3)})
    monkeypatch.setattr(security_paths, "_pool_down_to_last_child", lambda: False)
    assert security_paths._same_folder_on_disk(_HEALTHY, _HUNG, candidate=False)
    assert stalled_before not in security_paths._path_resolve_degraded


@_POSIX_ONLY
def test_an_answer_keeps_a_stall_another_request_charged_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A history is cleared only as the answering request found it: a charge another
    request recorded while this one ran is newer evidence of a hung mount."""
    stalled_before = security_paths._stall_prefix(_HUNG)
    _fresh_resolver_state(monkeypatch, {stalled_before: (0.0, 3)})
    newer = (float("inf"), 4)

    class _AnswerAfterAnotherStall:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            security_paths._path_resolve_degraded[stalled_before] = newer
            return b"1"

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _AnswerAfterAnotherStall())
    monkeypatch.setattr(security_paths, "_pool_down_to_last_child", lambda: False)

    assert security_paths._same_folder_on_disk(_HEALTHY, _HUNG, candidate=False)
    assert security_paths._path_resolve_degraded[stalled_before] == newer


@_POSIX_ONLY
def test_an_answer_clears_histories_extended_while_it_was_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A last-child deferral that extends expired histories before an answer returns
    does not make that answer preserve either spelling's history."""
    prefixes = {
        security_paths._stall_prefix(_HEALTHY),
        security_paths._stall_prefix(_HUNG),
    }
    _fresh_resolver_state(monkeypatch, {prefix: (0.0, 3) for prefix in prefixes})

    class _AnswerAfterExtensions:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            for prefix in prefixes:
                security_paths._extend_cooldown(prefix)
            return b"1"

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _AnswerAfterExtensions())
    monkeypatch.setattr(security_paths, "_pool_down_to_last_child", lambda: False)

    assert security_paths._same_folder_on_disk(_HEALTHY, _HUNG, candidate=False)
    assert prefixes.isdisjoint(security_paths._path_resolve_degraded)


@_POSIX_ONLY
def test_an_extension_after_an_answer_does_not_recreate_cleared_histories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A last-child deferral using an expired snapshot cannot restore histories that
    a concurrent answer already cleared."""
    prefixes = {
        security_paths._stall_prefix(_HEALTHY),
        security_paths._stall_prefix(_HUNG),
    }
    _fresh_resolver_state(monkeypatch, {prefix: (0.0, 3) for prefix in prefixes})

    class _AnsweringChild:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            return b"1"

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _AnsweringChild())
    monkeypatch.setattr(security_paths, "_pool_down_to_last_child", lambda: False)

    assert security_paths._same_folder_on_disk(_HEALTHY, _HUNG, candidate=False)
    for prefix in prefixes:
        security_paths._extend_cooldown(prefix)
    assert prefixes.isdisjoint(security_paths._path_resolve_degraded)
