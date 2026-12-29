"""``kirocrew doctor`` marks the cold-start widths it sized from its own host probe.

Doctor is its own process. With ``agent.session_start_concurrency = "auto"``, the
``"auto"`` cold-start widths it prints (``cold_start_concurrency`` and
``runtime_spawn_concurrency``) follow the session-start width it just probed in
that process, not the width the running gateway sized from its own reading (a
pod's ``CPUQuota=200%`` cgroup, a gateway that booted short of memory). The
session-start width carries ``[probed now; running gateway: gateway log]`` for that
reason; the cold-start widths sized from the same probe must carry it too.
Explicit widths, and ``"auto"`` widths that follow an explicit session-start
width, use no probe and stay unmarked.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew import cli_doctor, cold_start_sizing
from kiro_crew import session_start_sizing as sss
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.recovery import ladder as lad

MARK = "[probed now; running gateway: gateway log]"


@pytest.fixture(autouse=True)
def _doctor_host(_floor_monkeypatch: pytest.MonkeyPatch):
    """The doctor's own process sees a 64-core host with no quota and 200 GB free."""
    sss._reset_for_tests()
    lad._reset_default_ladder_for_tests()
    _floor_monkeypatch.setattr(sss, "affinity_cpu_count", lambda: 64)
    _floor_monkeypatch.setattr(sss, "cgroup_cpu_quota", lambda: None)
    _floor_monkeypatch.setattr(sss, "_read_available_gb", lambda: 200.0)
    yield
    sss._reset_for_tests()
    lad._reset_default_ladder_for_tests()


def _cold_start_part(cfg: KiroCrewConfig, capsys: pytest.CaptureFixture[str]) -> str:
    """The doctor's admission line, from ``cold_start_concurrency=`` up to ``spawn_gate=``."""
    cli_doctor._doctor_overload_resilience(cfg)
    out = capsys.readouterr().out
    line = next(row for row in out.splitlines() if "admission:" in row)
    found = re.search(r"cold_start_concurrency=.*?(?=spawn_gate=)", line)
    assert found is not None, line
    return found.group(0)


def test_auto_cold_start_widths_from_the_doctors_probe_are_marked(capsys) -> None:
    cfg = KiroCrewConfig()  # every width "auto"
    part = _cold_start_part(cfg, capsys)
    assert "cold_start_concurrency=16 (auto) runtime_spawn_concurrency=8 (auto)" in part
    assert MARK in part, (
        "doctor printed the cold-start widths it sized from its own host probe "
        f"(64 cores, 200 GB) unmarked: {part!r}"
    )


def test_the_mark_follows_the_auto_width_not_an_explicit_one(capsys) -> None:
    cfg = KiroCrewConfig()
    cfg.agent.runtime_spawn_concurrency = 5
    part = _cold_start_part(cfg, capsys)
    assert part.startswith(f"cold_start_concurrency=16 (auto) {MARK} runtime_spawn_concurrency=5 ")


def test_explicit_cold_start_widths_are_not_marked(capsys) -> None:
    cfg = KiroCrewConfig()
    cfg.agent.cold_start_concurrency = 12
    cfg.agent.runtime_spawn_concurrency = 5
    part = _cold_start_part(cfg, capsys)
    assert part.startswith("cold_start_concurrency=12 runtime_spawn_concurrency=5 ")
    assert "probed now" not in part


def test_auto_widths_that_follow_an_explicit_start_width_are_not_marked(capsys) -> None:
    cfg = KiroCrewConfig()
    cfg.agent.session_start_concurrency = 10
    part = _cold_start_part(cfg, capsys)
    assert part.startswith("cold_start_concurrency=10 (auto) runtime_spawn_concurrency=5 (auto) ")
    assert "probed now" not in part


def test_the_floors_after_an_unreadable_probe_are_marked(capsys, monkeypatch) -> None:
    def _unreadable(configured: object) -> sss.SessionStartSizing:
        raise OSError("host probe failed")

    monkeypatch.setattr(sss, "resolve_session_start_sizing", _unreadable)
    monkeypatch.setattr(cold_start_sizing, "effective_session_start_concurrency", _unreadable)
    cli_doctor._doctor_overload_resilience(KiroCrewConfig())
    line = next(row for row in capsys.readouterr().out.splitlines() if "admission:" in row)
    assert "session_start_concurrency=auto (unresolved)" in line
    assert f"cold_start_concurrency=4 (auto) runtime_spawn_concurrency=2 (auto) {MARK}" in line
