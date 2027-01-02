"""Which machines start the agent's browser before its first use, with Runtime Fabric on.

A machine with 16 GiB of memory or less installs what is missing and starts no browser; a
larger one, and one whose memory cannot be read, starts it as main does.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_browser_harness_autoinstall import (  # noqa: F401
    _GATEWAY_ENV,
    _current,
    _FakeSupervisor,
    _State,
    installs,
)

from kiro_crew import embeddings_settings, platform_compat
from kiro_crew.dashboard.handlers import browser_harness_status as routes

_LIMIT_MIB = 16 * 1024


def _memory(monkeypatch: pytest.MonkeyPatch, mib: int | None) -> None:
    """This machine has *mib* of memory; ``None`` when it cannot be read."""

    def _total() -> int:
        if mib is None:
            raise OSError("no memory total")
        return mib

    monkeypatch.setattr(platform_compat, "host_total_mib", _total)
    monkeypatch.setattr(embeddings_settings, "_small_host_cache", [])


async def _gateway_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, _FakeSupervisor]:
    """A gateway's startup setup with the engine out of date and a headless Chromium to start."""
    _current(monkeypatch, False)
    sup = _FakeSupervisor(
        tmp_path, kind="kiro_chromium", headless=True, installed=True, chromium=True
    )
    outcome = await routes.auto_setup_browser_harness(
        _State(), supervisor=sup, environ=_GATEWAY_ENV
    )
    return outcome, sup


@pytest.mark.parametrize("mib", [_LIMIT_MIB, 4 * 1024])
@pytest.mark.asyncio
async def test_a_small_machine_installs_but_starts_no_browser(
    tmp_path, installs, monkeypatch, runtime_fabric_on, mib  # noqa: F811
) -> None:
    _memory(monkeypatch, mib)
    outcome, sup = await _gateway_starts(tmp_path, monkeypatch)
    assert outcome == routes.AUTO_READY and sup.tested == []
    assert installs == [("harness",)]


@pytest.mark.parametrize("mib", [_LIMIT_MIB + 1, 0, None])
@pytest.mark.asyncio
async def test_a_larger_machine_or_one_of_unknown_size_starts_it(
    tmp_path, installs, monkeypatch, runtime_fabric_on, mib  # noqa: F811
) -> None:
    _memory(monkeypatch, mib)
    outcome, sup = await _gateway_starts(tmp_path, monkeypatch)
    assert outcome == routes.AUTO_WARMED and len(sup.tested) == 1


@pytest.mark.asyncio
async def test_with_the_switch_off_a_small_machine_starts_it_too(
    tmp_path, installs, monkeypatch, runtime_fabric_off  # noqa: F811
) -> None:
    _memory(monkeypatch, 4 * 1024)
    outcome, sup = await _gateway_starts(tmp_path, monkeypatch)
    assert outcome == routes.AUTO_WARMED and len(sup.tested) == 1
