"""A merge restore gives every cron job it imports an id no other job in the store holds.

``_write_merged_crons`` re-ids each imported job with an id derived from its name.
``add_job`` does not make names unique (one "Daily standup" per Bot is ordinary), so
two bundle jobs with one name, or a bundle job whose name matches what an earlier
merge imported and the person renamed since, would land under an id another job
already holds. The scheduler addresses a job by id (remove, pause, edit, Run now,
run history, the ``cron:<id>`` session), so removing one of them would remove both.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from kiro_crew import snapshot_merge
from kiro_crew.cron import CronService
from kiro_crew.cron_service.store import _STORE_VERSION


def _job(job_id: object, name: str, agent: str) -> dict:
    return {
        "id": job_id,
        "name": name,
        "message": f"standup for {agent}",
        "schedule": {"kind": "cron", "cron_expr": "0 9 * * 1-5"},
        "timezone": "UTC",
        "agent_id": agent,
    }


def _write(path: Path, *jobs: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": _STORE_VERSION, "jobs": list(jobs)}), encoding="utf-8")


def _merge(tmp_path: Path, bundle_jobs: list[dict], live_jobs: list[dict]) -> Path:
    src = tmp_path / "bundle" / "crons.json"
    home = tmp_path / "home"
    _write(src, *bundle_jobs)
    _write(home / "crons.json", *live_jobs)
    assert snapshot_merge._merge_crons(src, home / "crons.json") is True
    return home


def _ids(home: Path) -> list[object]:
    return [job["id"] for job in json.loads((home / "crons.json").read_text("utf-8"))["jobs"]]


def _name_id(name: str) -> str:
    return hashlib.md5(f"{name}-imported".encode(), usedforsecurity=False).hexdigest()[:8]


def test_two_bundle_jobs_with_one_name_get_two_ids(tmp_path: Path) -> None:
    home = _merge(
        tmp_path,
        [_job("a1b2c3d4", "Daily standup", "alice"), _job("e5f6a7b8", "Daily standup", "bob")],
        [_job("0000live", "Inbox sweep", "carol")],
    )
    ids = _ids(home)
    assert len(set(ids)) == len(ids) == 3, f"imported jobs share an id: {ids}"
    # The first job of a name keeps the id its name gives it.
    assert ids[1] == _name_id("Daily standup")

    # What the person sees: deleting Alice's standup leaves Bob's.
    service = CronService(base_dir=home)
    alice = next(j for j in service.list_jobs(include_disabled=True) if j.agent_id == "alice")
    assert service.remove_job(alice.id, actor="person", source="test") is True
    left = sorted(j.agent_id for j in service.list_jobs(include_disabled=True))
    assert left == ["bob", "carol"]


def test_a_third_job_of_one_name_gets_an_id_of_its_own(tmp_path: Path) -> None:
    # The second job's id is taken by then too, so the third needs the next one.
    bundle = [
        _job("a1b2c3d4", "Daily standup", "alice"),
        _job("e5f6a7b8", "Daily standup", "bob"),
        _job("c9d0e1f2", "Daily standup", "dave"),
    ]
    home = _merge(tmp_path, bundle, [])
    ids = _ids(home)
    assert len(set(ids)) == len(ids) == 3, f"imported jobs share an id: {ids}"


def test_an_import_does_not_take_the_id_of_a_renamed_earlier_import(tmp_path: Path) -> None:
    # An earlier merge imported "Daily standup"; the person renamed it since.
    first = _merge(tmp_path / "first", [_job("a1b2c3d4", "Daily standup", "alice")], [])
    earlier = json.loads((first / "crons.json").read_text("utf-8"))["jobs"][0]
    earlier["name"] = "Daily standup (old team)"

    home = _merge(tmp_path / "second", [_job("e5f6a7b8", "Daily standup", "bob")], [earlier])
    ids = _ids(home)
    assert len(set(ids)) == len(ids) == 2, f"the import took the renamed job's id: {ids}"


def test_a_re_merge_still_imports_nothing_twice(tmp_path: Path) -> None:
    bundle = [_job("a1b2c3d4", "Daily standup", "alice"), _job("e5f6a7b8", "Daily standup", "bob")]
    home = _merge(tmp_path, bundle, [])
    once = _ids(home)
    assert snapshot_merge._merge_crons(tmp_path / "bundle" / "crons.json", home / "crons.json")
    assert _ids(home) == once


def test_a_live_record_whose_id_is_not_a_string_does_not_stop_the_merge(tmp_path: Path) -> None:
    home = _merge(
        tmp_path,
        [_job("a1b2c3d4", "Daily standup", "alice")],
        [_job(["not", "an", "id"], "Broken row", "carol")],
    )
    assert _ids(home) == [["not", "an", "id"], _name_id("Daily standup")]
