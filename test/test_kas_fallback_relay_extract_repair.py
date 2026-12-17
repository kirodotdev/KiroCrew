# SPDX-License-Identifier: Apache-2.0
"""The kiro-cli fallback start gets the broken-extract repair too.

A KAS start that the build default (a first switch) or the sharing preview put on
Crew's engine falls back to kiro-cli's relay once when the engine dies
(``runtime_spawn_entry._fell_back_from_preview_bundle``). That relay start reads
kiro-cli's unpacked KAS engine like any other, so when the extract is broken it dies
with ``failed to canonicalize KAS server path``. The spawn then does what it does
for every other relay start that prints that line: move the extract aside and start
once more, or, when it may not move it, raise with the fix-it message and hold the
warm pool. The tests count starts and revives and read the message and the pool hold;
the guard and the rename run for real on a ``tmp_path`` home.
"""

from __future__ import annotations

import asyncio
import functools
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_kas_extract_repair import _broken_extract, _marker, _server_path

from kiro_crew.acp import kas_build_default, kas_extract_repair, kas_route, runtime_spawn_entry
from kiro_crew.acp.session_handle import AcpRuntimeDead

_FALLBACK_REASONS = [kas_route.REASON_BUILD_DEFAULT, kas_route.REASON_SHARING_PREVIEW]


class _Runtime:
    """The runtime fields the KAS start path reads, with scripted start outcomes.

    Each outcome is ``"engine-dies"`` (Crew's engine exits during ``initialize``, on
    the bundle route), a kiro-cli stderr line (a relay start that exits with it), or
    ``"ok"``. The first start runs on the bundle, every later one on the relay, as
    the cooldown the fallback records makes ``resolve_spawn`` choose; each start
    re-resolves the route reason, as the harness does.
    """

    def __init__(self, reason: str, outcomes: list[str], revives: tuple[bool, ...] = ()) -> None:
        self._harness = SimpleNamespace(
            spawn_route_reason=reason,
            bundle_engine_version="0.66.104",
            engine_fallback_notice="",
            spawn_route=None,
        )
        self._remote_workspace = None
        self._kas_extract_server_path = ""
        self._kas_extract_broken_message = ""
        self._outcomes = outcomes
        self._revives_ok = list(revives)
        self.starts = 0
        self.revives = 0

    _broken_kas_server_path = runtime_spawn_entry._broken_kas_server_path

    async def _revive_after_failed_start(self) -> bool:
        self.revives += 1
        self._kas_extract_server_path = ""
        return self._revives_ok.pop(0) if self._revives_ok else True

    async def _spawn_admitted_rederiving_once(self) -> None:
        self.starts += 1
        on_bundle = self.starts == 1
        self._harness.spawn_route = kas_route.KasRoute(bundle=on_bundle)
        self._harness.bundle_engine_version = "0.66.104" if on_bundle else ""
        if not on_bundle:
            self._harness.spawn_route_reason = ""
        outcome = self._outcomes.pop(0)
        if outcome == "ok":
            return
        if outcome == "engine-dies":
            raise AcpRuntimeDead("node exited during initialize")
        self._kas_extract_server_path = kas_extract_repair.server_path_from_stderr(outcome) or ""
        raise AcpRuntimeDead("process exited (rc=1)")


@pytest.fixture(autouse=True)
def _no_recorded_block(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(kas_extract_repair, "_BLOCKED", None)


def _repair_under(monkeypatch: pytest.MonkeyPatch, home: Path, *, enabled: bool) -> None:
    monkeypatch.setattr(
        kas_extract_repair,
        "repair",
        functools.partial(kas_extract_repair.repair, enabled=enabled, home=home, environ={}),
    )


@pytest.fixture
def first_switch_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A host the engine never ran on, with kiro-cli's relay usable, and the repair on."""
    monkeypatch.setattr(kas_build_default, "already_on_engine", lambda: False)
    monkeypatch.setattr(kas_build_default, "note_first_switch_failed", lambda _why: None)
    monkeypatch.setattr(kas_build_default, "remember_engine_ran", lambda: None)
    monkeypatch.setattr(kas_route, "note_preview_bundle_failed", lambda _why: None)
    _repair_under(monkeypatch, tmp_path, enabled=True)

    async def _no_wait(_secs: float) -> None:
        return None

    monkeypatch.setattr(runtime_spawn_entry, "_retry_wait", _no_wait)
    return tmp_path


def _spawn(rt: _Runtime) -> None:
    asyncio.run(runtime_spawn_entry._spawn_admitted_repairing_kas_extract(rt))


@pytest.mark.parametrize("reason", _FALLBACK_REASONS)
def test_a_fallback_relay_start_on_a_broken_extract_is_repaired_and_started(
    first_switch_host: Path, reason: str
) -> None:
    version_dir = _broken_extract(first_switch_host)
    rt = _Runtime(reason, ["engine-dies", _marker(_server_path(version_dir)), "ok"])

    _spawn(rt)

    # Engine start, kiro-cli fallback, and the one start after the move.
    assert (rt.starts, rt.revives) == (3, 2)
    assert not version_dir.exists()  # moved aside, so kiro-cli unpacks a fresh copy
    assert rt._kas_extract_broken_message == ""
    assert kas_extract_repair._BLOCKED is None
    # The chat runs on kiro-cli, so a first switch says so as a plain fallback does.
    expected = (
        kas_build_default.ENGINE_FALLBACK_NOTICE if reason == kas_route.REASON_BUILD_DEFAULT else ""
    )
    assert rt._harness.engine_fallback_notice == expected


@pytest.mark.parametrize("reason", _FALLBACK_REASONS)
def test_a_fallback_relay_start_on_an_extract_it_may_not_move_names_the_fix(
    first_switch_host: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    version_dir = _broken_extract(first_switch_host)
    _repair_under(monkeypatch, first_switch_host, enabled=False)
    rt = _Runtime(reason, ["engine-dies", _marker(_server_path(version_dir))])

    with pytest.raises(AcpRuntimeDead, match="rc=1"):
        _spawn(rt)

    assert (rt.starts, rt.revives) == (2, 1)
    assert version_dir.is_dir()  # the switch is off: nothing moved
    # The provider turns this into AcpKasExtractBroken naming the directory and the command.
    assert str(version_dir) in rt._kas_extract_broken_message
    assert "mv " in rt._kas_extract_broken_message
    assert kas_extract_repair._BLOCKED is not None  # the warm pool stops respawning on it
    assert rt._harness.engine_fallback_notice == ""


@pytest.mark.parametrize("reason", _FALLBACK_REASONS)
def test_a_fallback_relay_start_still_broken_after_the_move_names_the_fix(
    first_switch_host: Path, reason: str
) -> None:
    version_dir = _broken_extract(first_switch_host)
    marker = _marker(_server_path(version_dir))
    rt = _Runtime(reason, ["engine-dies", marker, marker])

    with pytest.raises(AcpRuntimeDead, match="rc=1"):
        _spawn(rt)

    assert (rt.starts, rt.revives) == (3, 2)  # one start after the move, no more
    assert not version_dir.exists()
    assert "mv " in rt._kas_extract_broken_message
    assert kas_extract_repair._BLOCKED is not None
    assert rt._harness.engine_fallback_notice == ""


@pytest.mark.parametrize("reason", _FALLBACK_REASONS)
def test_a_refused_revive_after_the_fallback_move_raises_the_relay_error_plainly(
    first_switch_host: Path, reason: str
) -> None:
    version_dir = _broken_extract(first_switch_host)
    rt = _Runtime(reason, ["engine-dies", _marker(_server_path(version_dir))], (True, False))

    with pytest.raises(AcpRuntimeDead, match="rc=1") as raised:
        _spawn(rt)

    assert (rt.starts, rt.revives) == (2, 2)
    # Moved, so the next handle unpacks a fresh copy: no fix-it message, no pool hold.
    assert not version_dir.exists()
    assert rt._kas_extract_broken_message == ""
    assert kas_extract_repair._BLOCKED is None
    # The relay start's own error, carrying the engine death that led to it.
    assert "initialize" in str(raised.value.__context__)


@pytest.mark.parametrize("reason", _FALLBACK_REASONS)
def test_a_fallback_relay_start_that_fails_otherwise_is_untouched(
    first_switch_host: Path, reason: str
) -> None:
    version_dir = _broken_extract(first_switch_host)
    rt = _Runtime(reason, ["engine-dies", "error: something else"])

    with pytest.raises(AcpRuntimeDead, match="rc=1"):
        _spawn(rt)

    assert (rt.starts, rt.revives) == (2, 1)
    assert version_dir.is_dir()
    assert rt._kas_extract_broken_message == ""
    assert kas_extract_repair._BLOCKED is None


@pytest.mark.parametrize("reason", _FALLBACK_REASONS)
def test_a_fallback_relay_start_that_succeeds_is_unchanged(
    first_switch_host: Path, reason: str
) -> None:
    version_dir = _broken_extract(first_switch_host)
    rt = _Runtime(reason, ["engine-dies", "ok"])

    _spawn(rt)

    assert (rt.starts, rt.revives) == (2, 1)
    assert version_dir.is_dir()
    expected = (
        kas_build_default.ENGINE_FALLBACK_NOTICE if reason == kas_route.REASON_BUILD_DEFAULT else ""
    )
    assert rt._harness.engine_fallback_notice == expected
