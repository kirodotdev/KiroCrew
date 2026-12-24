"""A restore never installs a cron job the scheduler cannot load while reporting success.

Every way in leaves the entry out, says which, and restores the rest: replace (and merge
into a home with no cron store) takes it out of the staged store it installs whole, merge
into an existing store skips it job by job, and the dashboard import drops and reports it.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest
from snapshot_helpers import unpinnable_argv

from kiro_crew.cron_service.store import _CRONS_FILE, record_load_error
from kiro_crew.portability import _sanitize_imported_crons
from kiro_crew.snapshot import restore_main


def _job(jid: str, name: str, **extra) -> dict:
    return {
        "id": jid,
        "name": name,
        "message": "check the build",
        "schedule": {"kind": "cron", "cron_expr": "0 9 * * *"},
        "enabled": True,
        **extra,
    }


# A schedule written as a bare string: the loader subscripts it and raises TypeError.
BAD = _job("bad1", "broken", schedule="0 9 * * *")
GOOD = _job("ok1", "fine")


def _bundle(tmp_path: Path, jobs: list[dict]) -> Path:
    root = "kirocrew-snapshot-20260101T000000Z"
    manifest = {"version": 4, "purpose": "backup", "components": {"crons": "unresolved"}}
    members = {"MANIFEST.json": json.dumps(manifest), "crons.json": json.dumps({"jobs": jobs})}
    path = tmp_path / "bundle.tar.gz"
    with tarfile.open(str(path), "w:gz") as tar:
        d = tarfile.TarInfo(root)
        d.type = tarfile.DIRTYPE
        d.mode = 0o700
        tar.addfile(d)
        for name, text in members.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(data)
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
    return path


def _restore(bundle: Path, home: Path, monkeypatch, mode: str) -> int:
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return restore_main([str(bundle), "--force", "--mode", mode] + unpinnable_argv())


def _seed_live_store(home: Path) -> None:
    store = home / _CRONS_FILE
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"jobs": [_job("l1", "local")]}))


def test_record_load_error_names_why_and_passes_a_good_job():
    assert record_load_error(GOOD) is None
    assert isinstance(record_load_error(BAD), TypeError)
    assert isinstance(record_load_error({}), KeyError)


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_store_installed_whole_leaves_the_unloadable_job_out(tmp_path, monkeypatch, capsys, mode):
    home = tmp_path / "home"
    home.mkdir()
    if mode == "replace":  # a merge installs the store whole only where there is none
        _seed_live_store(home)
    assert _restore(_bundle(tmp_path, [GOOD, BAD]), home, monkeypatch, mode) == 0
    out = capsys.readouterr().out
    assert "Left out cron job 'broken' (id='bad1'): the scheduler cannot load it (TypeError" in out
    assert "'fine'" not in out
    assert [j["id"] for j in json.loads((home / _CRONS_FILE).read_text())["jobs"]] == ["ok1"]


def test_merge_into_a_store_leaves_the_unloadable_job_out(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    _seed_live_store(home)
    nameless = {k: v for k, v in _job("n1", "").items() if k != "name"}
    # Its name is the live job's, but it is unreadable, not a duplicate.
    same_name = _job("bad3", "local", schedule="0 9 * * *")
    jobs = [GOOD, BAD, nameless, same_name, _job("e1", ""), _job("l2", "local")]
    assert _restore(_bundle(tmp_path, jobs), home, monkeypatch, "merge") == 0
    names = {j["name"] for j in json.loads((home / _CRONS_FILE).read_text())["jobs"]}
    assert names == {"local", "fine"}
    out = capsys.readouterr().out
    assert "Left out cron job 'broken' (id='bad1')" in out
    assert "Left out cron job None (id='n1')" in out
    assert "Left out cron job 'local' (id='bad3')" in out
    # The scheduler could load this one, but the merge has no name to import it under.
    assert "Left out cron job '' (id='e1'): it has no name" in out
    assert "Cron jobs imported: 1 (skipped 1 duplicates)" in out


def test_dashboard_import_drops_and_reports_a_job_only_the_loader_rejects(tmp_path):
    store = tmp_path / "crons.json"
    bad = _job("bad2", "bad interval", schedule={"kind": "every", "every_secs": "60"})
    store.write_text(json.dumps({"jobs": [GOOD, bad]}))
    assert _sanitize_imported_crons(store) == (["bad interval"], [], [])
    assert [j["name"] for j in json.loads(store.read_text())["jobs"]] == ["fine"]
