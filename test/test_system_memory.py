"""Tests for macOS system-memory accounting in dashboard.handlers_system.

The dashboard's live ``mem_used_gb`` / ``mem_free_gb`` must read the spawn
floor's own available figure (``subagent._macos_available_memory_gb``, the one
``memory_pressure`` prints), so the header's MEM gauge does not count
reclaimable file cache as used. See ``_macos_memory_gb``.
"""

from __future__ import annotations

from kiro_crew.dashboard.handlers_system import _macos_memory_gb

GIB = 1024**3
TOTAL_32GB = 32 * GIB


class TestMacosMemoryGb:
    def test_free_is_the_available_figure(self) -> None:
        used, free = _macos_memory_gb(TOTAL_32GB, 25.0)
        assert free == 25.0
        assert used == 7.0

    def test_used_plus_free_equals_total(self) -> None:
        used, free = _macos_memory_gb(TOTAL_32GB, 19.83)
        assert round(used + free, 1) == 32.0

    def test_free_never_exceeds_total(self) -> None:
        """A probe reading above physical memory must not report more than it."""
        used, free = _macos_memory_gb(4 * GIB, 25.0)
        assert free == 4.0
        assert used == 0.0
