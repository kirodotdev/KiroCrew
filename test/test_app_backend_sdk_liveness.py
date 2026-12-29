"""The backend SDK's identity-keyed liveness of a process a record names (seam level 27).

A former built-in that writes a run marker naming its worker told a live writer from a
dead one with the gateway's own ``(pid, pid_domain, start_id)`` key, read by private
name. What is pinned: both names are the gateway's own readers, looked up at call time
and published at level 27; the calling process reads as alive under its own key and as
unknowable under another domain's; and a malformed key is refused before anything is
probed.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import liveness
from kiro_crew.dashboard import crash_dump_store


def test_both_readers_are_published_at_seam_level_twenty_seven() -> None:
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "liveness"}
    assert routed == set(liveness.__all__) == {"current_process_identity", "pid_identity_alive"}
    for name in liveness.__all__:
        assert name in sdk.__all__ and name in dir(sdk), name
        assert sdk._EXPORT_LEVELS[name] == 27 <= sdk.SDK_LEVEL, name


def test_the_identity_is_the_one_the_gateway_records() -> None:
    domain, start = sdk.current_process_identity()
    assert (domain, start) == crash_dump_store.current_process_identity()
    assert isinstance(domain, str) and domain
    assert start is None or isinstance(start, str)


def test_control_the_calling_process_is_alive_under_its_own_key() -> None:
    domain, start = sdk.current_process_identity()
    assert sdk.pid_identity_alive(os.getpid(), domain, start) is True


def test_a_pid_from_another_domain_is_unknowable_here() -> None:
    _domain, start = sdk.current_process_identity()
    assert sdk.pid_identity_alive(os.getpid(), "another-host/pid:[1]", start) is None


def test_the_answer_is_the_gateways_reader_at_call_time(monkeypatch) -> None:
    asked: list[tuple[Any, ...]] = []

    def _alive(pid: int, pid_domain: str | None, start_id: str | None) -> bool | None:
        asked.append((pid, pid_domain, start_id))
        return False

    monkeypatch.setattr(crash_dump_store, "pid_identity_alive", _alive)
    assert sdk.pid_identity_alive(4242, "host/ns", "start-1") is False
    assert sdk.pid_identity_alive(4242, None, None) is False
    assert asked == [(4242, "host/ns", "start-1"), (4242, None, None)]


@pytest.mark.parametrize(
    ("pid", "domain", "start", "error"),
    [
        (True, None, None, TypeError),
        ("42", None, None, TypeError),
        (4.2, None, None, TypeError),
        (0, None, None, ValueError),
        (-1, None, None, ValueError),
        (42, 7, None, TypeError),
        (42, None, b"start", TypeError),
    ],
)
def test_a_malformed_key_is_refused_before_anything_is_probed(
    monkeypatch, pid: Any, domain: Any, start: Any, error: type[Exception]
) -> None:
    probed: list[Any] = []
    monkeypatch.setattr(crash_dump_store, "pid_identity_alive", lambda *a: probed.append(a))
    with pytest.raises(error):
        sdk.pid_identity_alive(pid, domain, start)
    assert probed == []
