"""Archive import and snapshot restore read ``crons.json`` the way the scheduler does.

The scheduler parses the store's bytes with ``json.loads`` (``decode_store``), which takes
UTF-8 with or without a byte-order mark, UTF-16 and UTF-32: what a Windows editor or
PowerShell 5.1 writes on a hand edit. The import sanitizer, the restore's merge and the
restore's install check must read such a store too, and each rewrite must come out as
plain UTF-8 JSON.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import snapshot_merge
from kiro_crew.cron_service.store import _STORE_VERSION
from kiro_crew.portability_vetting import _UNREADABLE_STORE, _sanitize_imported_crons
from kiro_crew.snapshot_restore import _refuse_unless_json_object

# What the scheduler loads besides plain UTF-8.
_ENCODINGS = ["utf-8-sig", "utf-16", "utf-16-le", "utf-32"]


def _job(name: str, **extra) -> dict:
    return {
        "id": f"id-{name}",
        "name": name,
        "message": "check the build",
        "schedule": {"kind": "cron", "cron_expr": "0 9 * * *"},
        "timezone": "UTC",
        **extra,
    }


def _store(*jobs: dict) -> dict:
    return {"version": _STORE_VERSION, "jobs": list(jobs)}


def _write(path: Path, document: dict, encoding: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(document).encode(encoding))


def _plain_utf8(path: Path) -> dict:
    raw = path.read_bytes()
    assert not raw.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")), raw[:4]
    return json.loads(raw.decode("utf-8"))


@pytest.mark.parametrize("encoding", _ENCODINGS)
def test_import_vets_a_store_the_scheduler_loads(tmp_path, encoding, command_crons_run_here):
    path = tmp_path / "crons.json"
    _write(path, _store(_job("nightly", command="echo hi")), encoding)

    dropped, paused, _unrunnable = _sanitize_imported_crons(path)

    assert _UNREADABLE_STORE not in dropped
    jobs = _plain_utf8(path)["jobs"]
    assert [job["name"] for job in jobs] == ["nightly"]
    assert paused == ["nightly"] and jobs[0]["user_paused"] is True


@pytest.mark.parametrize("encoding", _ENCODINGS)
def test_restore_vetting_pauses_a_command_job_in_such_a_store(
    tmp_path, encoding, command_crons_run_here
):
    path = tmp_path / "crons.json"
    _write(path, _store(_job("nightly", command="echo hi")), encoding)

    _dropped, paused, _unrunnable = _sanitize_imported_crons(path, drop_malformed=False)

    assert paused == ["nightly"]
    assert _plain_utf8(path)["jobs"][0]["user_paused"] is True


def test_import_still_refuses_bytes_the_scheduler_cannot_load(tmp_path):
    path = tmp_path / "crons.json"
    path.write_bytes(b'{"jobs": [\xff\xfe')

    dropped, _paused, _unrunnable = _sanitize_imported_crons(path)

    assert dropped == [_UNREADABLE_STORE]
    assert _plain_utf8(path) == {"jobs": []}


@pytest.mark.parametrize("encoding", _ENCODINGS)
def test_merge_reads_a_bundle_and_a_live_store_the_scheduler_loads(tmp_path, encoding):
    src, dst = tmp_path / "bundle" / "crons.json", tmp_path / "home" / "crons.json"
    _write(src, _store(_job("from-bundle")), encoding)
    _write(dst, _store(_job("live")), encoding)

    assert snapshot_merge._merge_crons(src, dst)

    assert sorted(job["name"] for job in _plain_utf8(dst)["jobs"]) == ["from-bundle", "live"]


@pytest.mark.parametrize("encoding", _ENCODINGS)
def test_replace_installs_a_store_the_scheduler_loads(tmp_path, encoding):
    path = tmp_path / "crons.json"
    _write(path, _store(_job("nightly")), encoding)

    _refuse_unless_json_object(path, "crons.json", installed=True)
