"""A Bot's Heartbeat runs its page's own refresh scripts (dashboard.page_refresh)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from kiro_crew.dashboard import page_refresh


@dataclass
class _Job:
    id: str
    managed_by: str = ""
    member_id: str = "ada"
    script: str = "crons/ci.py:poll"
    enabled: bool = True


class _Crons:
    def __init__(self, jobs: list[_Job], busy: frozenset[str] = frozenset()) -> None:
        self.jobs = jobs
        self.busy = busy
        self.started: list[str] = []

    async def list_jobs_async(self) -> list[_Job]:
        return self.jobs

    def trigger_run(self, job_id: str) -> bool:
        if job_id in self.busy:
            return False
        self.started.append(job_id)
        return True


def test_only_the_pages_own_enabled_refresh_scripts_run() -> None:
    own = page_refresh.managed_key("ada-bot", "ci")
    crons = _Crons(
        [
            _Job("a1", managed_by=own),
            _Job("a2", managed_by=page_refresh.managed_key("ada-bot", "tickets")),
            _Job("user", managed_by=""),  # the user's own poll keeps its schedule
            _Job("other", managed_by=page_refresh.managed_key("bob-bot", "ci")),
            _Job("off", managed_by=own, enabled=False),
            _Job("msg", managed_by=own, script=""),
            _Job("someone", managed_by=own, member_id="bob"),
            _Job("busy", managed_by=own),
        ],
        busy=frozenset({"busy"}),
    )
    assert asyncio.run(page_refresh.run_for_heartbeat(crons, "ada-bot", "ada")) == 2
    assert crons.started == ["a1", "a2"]


def test_no_cron_service_or_an_unreadable_list_starts_nothing() -> None:
    assert asyncio.run(page_refresh.run_for_heartbeat(None, "ada-bot", "ada")) == 0

    class _Broken:
        async def list_jobs_async(self) -> Any:
            raise OSError("store unreadable")

    assert asyncio.run(page_refresh.run_for_heartbeat(_Broken(), "ada-bot", "ada")) == 0
