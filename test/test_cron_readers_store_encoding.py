"""The serviceless ``crons.json`` readers read a byte-order-marked store the way the scheduler does.

The scheduler decodes the store from bytes (``json.loads(raw_bytes)``), which accepts a
UTF-8 byte-order mark and UTF-16/32, the encodings a Windows editor or PowerShell 5.1
writes on a hand edit. The readers ``kirocrew doctor``, the dashboard status count, the
skill lifecycle, ``kirocrew restart`` and a Bot's Usage card use must see the same jobs.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import kiro_crew.cron as cron
from kiro_crew.cron import CronService
from kiro_crew.cron_service import readers


def _jobs() -> list[dict]:
    return [
        {
            "id": "a",
            "name": "deploy",
            "message": "run $deploy-helper",
            "schedule": {"kind": "every", "every_secs": 3600},
            "member_id": "m-1",
            "agent_id": "helper",
        },
        {
            "id": "b",
            "name": "digest",
            "message": "daily digest",
            "schedule": {"kind": "every", "every_secs": 86400},
            "member_id": "m-1",
        },
    ]


@pytest.mark.parametrize(
    "encode",
    [
        pytest.param(lambda text: b"\xef\xbb\xbf" + text.encode("utf-8"), id="utf-8-bom"),
        pytest.param(lambda text: text.encode("utf-16"), id="utf-16"),
    ],
)
def test_readers_see_the_jobs_the_scheduler_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, encode
) -> None:
    monkeypatch.setattr(cron, "config_dir", lambda: tmp_path)
    service = CronService(base_dir=tmp_path)
    service._path.parent.mkdir(parents=True, exist_ok=True)
    service._path.write_bytes(encode(json.dumps({"version": 3, "jobs": _jobs()})))

    ids = sorted(j["id"] for j in _jobs())

    # The running scheduler loads every job from these bytes.
    service._load()
    assert not service._load_failed
    assert sorted(j.id for j in service.list_jobs(include_disabled=True)) == ids

    # Every serviceless view must agree with it.
    assert service.count_enabled_from_disk() == len(ids)
    assert readers.enabled_count_from_disk(service._path) == (len(ids), True)
    assert "deploy-helper" in readers.referenced_skill_names()
    assert sorted(readers.job_schedules_from_disk()) == ids
    assert readers.member_job_ids_from_disk("m-1") == (set(ids), True)
    assert readers.job_agent_names_from_disk() == [("deploy", "helper")]
    auto_paused, errored, loadable = cron.unhealthy_jobs_from_disk()
    assert (auto_paused, errored, loadable) == ([], [], True)
