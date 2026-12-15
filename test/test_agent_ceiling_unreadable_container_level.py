"""A slice-bound memory figure keeps its "Agent memory" name beside an unmeasured cgroup level.

A cgroup level in the gateway's own ancestry can carry a finite ``memory.max`` whose
``memory.current`` cannot be read. ``resource_status.probe`` then builds its posture from
the measured readings only (``_read_posture_available_gb``): that level is left out, so a
tight figure is the tighter of host ``MemAvailable`` and what the agents slice has left
under its ceiling. When the slice is what bound, every advisory must say so, as it does
when every level is readable.

Every kernel input is fabricated under ``tmp_path`` and the real ``probe`` reads it.
"""

from __future__ import annotations

import builtins
import sys
from pathlib import Path, PurePosixPath
from unittest.mock import MagicMock

import pytest

import kiro_crew.resource_status as rs
import kiro_crew.sandbox as sb
import kiro_crew.subagent as sa
from kiro_crew.notifications.bus import NotificationBus
from kiro_crew.notifications.resource_pressure import (
    SUSTAINED_TIGHT_SECS,
    ResourcePressureNotifier,
)

GIB = 1024**3
#: The agents slice's ``memory.high`` in every case.
SLICE_CEILING_GB = 16
#: A level whose usage file cannot be read.
UNREADABLE = None

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="the agents slice and cgroup probes are Linux-only"
)


def _cfg() -> MagicMock:
    cfg = MagicMock()
    cfg.agent.resource_pressure_gb = 4.0
    cfg.agent.resource_critical_gb = 2.0
    cfg.agent.admission_gate = True
    return cfg


def _write_gb(path: Path, gb: float) -> None:
    path.write_text(f"{int(gb * GIB)}\n", encoding="utf-8")


def _lay_out_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    host_gb: float,
    slice_left_gb: float,
    levels: tuple[tuple[float, float | None], ...],
) -> None:
    """Host ``MemAvailable``, the agents slice and the gateway's own cgroup levels.

    *levels* runs from the mount down to the gateway's own group, each a finite
    ``memory.max`` and a ``memory.current`` (``UNREADABLE`` leaves that file out).
    """
    slice_dir = tmp_path / "user" / "kirocrew.slice" / sb._CGROUP_AGENTS_SLICE
    slice_dir.mkdir(parents=True)
    _write_gb(slice_dir / "memory.high", SLICE_CEILING_GB)
    (slice_dir / "memory.max").write_text("max\n", encoding="utf-8")
    _write_gb(slice_dir / "memory.current", SLICE_CEILING_GB - slice_left_gb)
    (slice_dir / "memory.stat").write_text(
        "anon 0\nfile 0\nactive_file 0\ninactive_file 0\nshmem 0\nfile_dirty 0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sb, "_USER_MANAGER_CGROUP_BASE", str(tmp_path / "user"))

    mount = directory = tmp_path / "own"
    for depth, (limit_gb, usage_gb) in enumerate(levels):
        if depth:
            directory = directory / f"level{depth}"
        directory.mkdir()
        _write_gb(directory / "memory.max", limit_gb)
        if usage_gb is not UNREADABLE:
            _write_gb(directory / "memory.current", usage_gb)
    roots = [(PurePosixPath(directory), PurePosixPath(mount), True)]
    monkeypatch.setattr(sa, "_cgroup_memory_roots", lambda: roots)

    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemAvailable: {int(host_gb * 1024 * 1024)} kB\n", encoding="utf-8")
    real_open = builtins.open

    def _open(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if str(path) == "/proc/meminfo":
            path = meminfo
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(sa, "open", _open, raising=False)
    monkeypatch.setattr(rs.platform_compat, "IS_LINUX", True, raising=False)
    monkeypatch.setattr(rs.platform_compat, "host_available_mib", lambda: int(host_gb * 1024))
    # The machine's own cgroup view decides nothing here.
    monkeypatch.setattr(rs, "_memory_limit_out_of_view", lambda: False)


def _notes(status: rs.ResourceStatus) -> list[dict]:
    """The bell notes a posture that holds for the sustained-tight window raises."""
    notes: list[dict] = []
    notifier = ResourcePressureNotifier(NotificationBus(sink=notes.append))
    notifier.observe(status, now=0.0)
    notifier.observe(status, now=SUSTAINED_TIGHT_SECS)
    return notes


CEILING = rs.AgentCeiling(ceiling_gb=SLICE_CEILING_GB, host_available_gb=40.0, shmem_gb=0.0)


def test_a_tight_slice_beside_an_unmeasured_level_is_named_agent_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lay_out_host(tmp_path, monkeypatch, host_gb=40, slice_left_gb=3, levels=((64, UNREADABLE),))

    status = rs.probe(_cfg())

    # The figure is the slice's 3 GB, measured; the 64 GB level is left out of it.
    assert status.available_gb == pytest.approx(3.0)
    assert status.posture == rs.POSTURE_TIGHT
    assert status.agent_ceiling == CEILING
    line = status.context_line()
    assert line.startswith("[RESOURCES] Agent memory is tight ("), line
    assert "~3.0 GB left under the 16 GB agent memory ceiling, ~40 GB free on the host" in line
    assert (
        "  Measured against the agent memory ceiling (16 GB); the host has 40.0 GB available"
        in status.summary_lines()
    )
    titles = [note["title"] for note in _notes(status)]
    assert titles == ["Agent memory tight for 10 minutes"]


def test_a_critical_slice_beside_an_unmeasured_level_is_named_agent_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lay_out_host(tmp_path, monkeypatch, host_gb=40, slice_left_gb=1, levels=((64, UNREADABLE),))

    status = rs.probe(_cfg())

    assert status.posture == rs.POSTURE_CRITICAL
    assert status.agent_ceiling == CEILING
    assert status.context_line().startswith("[RESOURCES] Agent memory is CRITICALLY low (")
    decision = rs.admission_check(_cfg())
    assert decision.reason.startswith(
        "agent memory is critical (~1.0 GB left under the 16 GB agent memory ceiling, "
        "~40 GB free on the host, critical ≤ 2 GB)"
    ), decision.reason
    note = _notes(status)[0]
    assert note["title"] == "Agent memory critically low"
    assert note["body"].startswith("Agent processes have 1.0 GB left under their 16 GB")
    assert "The host itself still has 40 GB available" in note["body"]


#: A 64 GB level of the gateway's own cgroup whose usage cannot be read.
UNMEASURED = (64, UNREADABLE)
#: An 8 GB level with 2.5 GB left.
SMALL = (8, 5.5)
AGENT, HOST = "Agent memory", "Host memory"

#: id -> (the gateway's cgroup levels from the mount down, host GB, slice GB left,
#: then the posture, the figure and the subject the advisories name). An unknown
#: posture admits with no figure, as any unmeasured ample reading does.
_INPUTS = {
    "unmeasured-level-slice-tight": ((UNMEASURED,), 40, 3, rs.POSTURE_TIGHT, 3.0, AGENT),
    "unmeasured-level-slice-critical": ((UNMEASURED,), 40, 1, rs.POSTURE_CRITICAL, 1.0, AGENT),
    "unmeasured-level-host-tighter": ((UNMEASURED,), 3, 10, rs.POSTURE_TIGHT, 3.0, HOST),
    "readable-level-below-it-tighter": ((UNMEASURED, SMALL), 40, 3.5, rs.POSTURE_TIGHT, 2.5, HOST),
    "unmeasured-level-measured-ample": ((UNMEASURED,), 40, 10, rs.POSTURE_UNKNOWN, -1.0, HOST),
    "readable-level-slice-tight": (((64, 1),), 40, 3, rs.POSTURE_TIGHT, 3.0, AGENT),
    "readable-level-tighter-than-the-slice": ((SMALL,), 40, 3.5, rs.POSTURE_TIGHT, 2.5, HOST),
}


@pytest.mark.parametrize(
    ("levels", "host_gb", "slice_left_gb", "posture", "available_gb", "subject"),
    list(_INPUTS.values()),
    ids=list(_INPUTS),
)
def test_only_the_wording_follows_which_ceiling_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    levels: tuple[tuple[float, float | None], ...],
    host_gb: float,
    slice_left_gb: float,
    posture: str,
    available_gb: float,
    subject: str,
) -> None:
    _lay_out_host(
        tmp_path, monkeypatch, host_gb=host_gb, slice_left_gb=slice_left_gb, levels=levels
    )

    status = rs.probe(_cfg())
    decision = rs.admission_check(_cfg())

    # The figure and every decision read from it are the same whichever ceiling is named.
    assert (status.posture, status.decision_posture) == (posture, posture)
    assert status.available_gb == pytest.approx(available_gb)
    assert (decision.admitted, decision.posture) == (posture != rs.POSTURE_CRITICAL, posture)
    assert decision.available_gb == pytest.approx(available_gb)
    assert status.memory_subject == subject
