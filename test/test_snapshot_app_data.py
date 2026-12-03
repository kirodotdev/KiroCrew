"""Each app's ``apps/<name>/data/`` rides a snapshot, and its chats stay its own (#46767).

Without the data an app starts blank on the restored host. Its cron, installed there with
a new id, must still reach the chats it opened before the move: a restore rewrites their
``created_by: cron:<source id>`` to the app and job the bundle's ``crons.json`` names.
"""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest
from snapshot_helpers import unpinnable_argv
from test_snapshot import _setup_fake_kirocrew

from kiro_crew import snapshot as snap
from kiro_crew.history import ConversationLog

_SOURCE_JOB = {
    "id": "aaaa1111",
    "name": "coordinator",
    "message": "tick",
    "created_by": "app:tracker",
    "enabled": True,
    "schedule": {"kind": "every", "every_secs": 60},
}
_USER_JOB = {
    "id": "bbbb2222",
    "name": "nightly",
    "message": "digest",
    "created_by": "",
    "enabled": True,
    "schedule": {"kind": "every", "every_secs": 3600},
}
_APP_CHAT = "dashboard:tracker-coordinator"
_APP_IDENTITY = "cron:app:tracker/coordinator"
_USER_CHAT = "dashboard:nightly-digest"


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> Path:
    home = tmp_path / name
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _setup_fake_kirocrew(home)
    return home


def _source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host with one app holding data, and the crons whose ids its chats record."""
    src = _home(tmp_path, monkeypatch, "source")
    data = src / "apps" / "tracker" / "data"
    (data / "items").mkdir(parents=True)
    (data / "items" / "one.json").write_text('{"id": 1}', encoding="utf-8")
    (data / "settings.json").write_text('{"source": true}', encoding="utf-8")
    (src / "apps" / "tracker" / "app.json").write_text("{}", encoding="utf-8")
    (src / "crons.json").write_text(
        json.dumps({"version": 2, "jobs": [_SOURCE_JOB, _USER_JOB]}), encoding="utf-8"
    )
    out = tmp_path / "out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    return next(out.glob("kirocrew-snapshot-*.tar.gz"))


def _restore(bundle: Path, mode: str, *components: str) -> int:
    argv = [str(bundle), "--mode", mode, "--force", *unpinnable_argv()]
    if components:
        argv += ["--components", ",".join(components)]
    return snap.restore_main(argv)


def test_a_default_snapshot_carries_each_apps_data_and_not_its_code(tmp_path, monkeypatch):
    bundle = _source(tmp_path, monkeypatch)
    with tarfile.open(bundle) as tf:
        names = {"/".join(Path(m.name).parts[1:]) for m in tf.getmembers()}
        manifest = json.loads(
            tf.extractfile(next(m for m in tf.getmembers() if m.name.endswith("MANIFEST.json")))
            .read()
            .decode()
        )
    assert "apps/tracker/data/items/one.json" in names
    assert "apps/tracker/data/settings.json" in names
    assert "apps/tracker/app.json" not in names
    assert "app-data" in manifest["components"]


def test_replace_installs_the_data_on_a_fresh_host_and_keeps_the_app(tmp_path, monkeypatch):
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")
    app = dst / "apps" / "tracker"
    (app / "data").mkdir(parents=True)
    (app / "data" / "settings.json").write_text('{"blank": true}', encoding="utf-8")
    (app / "app.json").write_text('{"installed": "here"}', encoding="utf-8")

    assert _restore(bundle, "replace", "app-data") == 0

    assert json.loads((app / "data" / "settings.json").read_text()) == {"source": True}
    assert (app / "data" / "items" / "one.json").is_file()
    assert json.loads((app / "app.json").read_text()) == {"installed": "here"}


def test_replace_keeps_the_data_of_an_app_the_target_has_not_installed(tmp_path, monkeypatch):
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "bare")

    assert _restore(bundle, "replace", "app-data") == 0

    assert (dst / "apps" / "tracker" / "data" / "items" / "one.json").is_file()


def test_merge_fills_in_missing_files_and_keeps_the_hosts_own(tmp_path, monkeypatch):
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "lived-in")
    data = dst / "apps" / "tracker" / "data"
    data.mkdir(parents=True)
    (data / "settings.json").write_text('{"mine": true}', encoding="utf-8")

    assert _restore(bundle, "merge", "app-data") == 0

    assert json.loads((data / "settings.json").read_text()) == {"mine": True}
    assert (data / "items" / "one.json").is_file()


def _chat(home: Path, key: str, created_by: str) -> ConversationLog:
    log = ConversationLog(home / "sessions")
    log.update_metadata(key, {"created_by": created_by, "title": key})
    return log


def _creator(home: Path, key: str) -> str:
    return str(ConversationLog(home / "sessions").get_metadata(key).get("created_by") or "")


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_restore_rewrites_an_app_jobs_chats_to_the_app_and_job(tmp_path, monkeypatch, mode):
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    # The sessions archive, unpacked by hand before the restore.
    _chat(dst, _APP_CHAT, "cron:aaaa1111")
    _chat(dst, _USER_CHAT, "cron:bbbb2222")

    # Whichever components ride: the rewrite reads the bundle's own crons.json.
    assert _restore(bundle, mode, "crons") == 0

    assert _creator(dst, _APP_CHAT) == _APP_IDENTITY
    # A job no app owns keeps its id: its id is the same on every host it is restored to.
    assert _creator(dst, _USER_CHAT) == "cron:bbbb2222"


def test_a_restore_that_leaves_the_crons_behind_rewrites_no_chat(tmp_path, monkeypatch):
    """The bundle's job ids are trusted only by a restore that installs its crons."""
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    _chat(dst, _APP_CHAT, "cron:aaaa1111")

    assert _restore(bundle, "replace", "app-data") == 0

    assert _creator(dst, _APP_CHAT) == "cron:aaaa1111"


def test_a_merge_leaves_the_chats_of_this_hosts_own_job_of_that_id(tmp_path, monkeypatch):
    """A merge keeps this host's job of a colliding id, and that job keeps its chats."""
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    mine = dict(_USER_JOB, id="aaaa1111", name="mine")
    (dst / "crons.json").write_text(json.dumps({"version": 2, "jobs": [mine]}), encoding="utf-8")
    _chat(dst, _APP_CHAT, "cron:aaaa1111")

    assert _restore(bundle, "merge", "crons") == 0

    assert _creator(dst, _APP_CHAT) == "cron:aaaa1111"


def test_a_merge_that_skips_the_app_job_by_name_rewrites_no_chat(tmp_path, monkeypatch):
    """The host's job of that name is not the app's, so the bundle's was never taken."""
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    mine = dict(_USER_JOB, id="ffff6666", name="coordinator")
    (dst / "crons.json").write_text(json.dumps({"version": 2, "jobs": [mine]}), encoding="utf-8")
    _chat(dst, _APP_CHAT, "cron:aaaa1111")

    assert _restore(bundle, "merge", "crons") == 0

    assert _creator(dst, _APP_CHAT) == "cron:aaaa1111"


def test_a_merge_onto_a_host_with_the_app_installed_gives_the_chat_back(tmp_path, monkeypatch):
    """The ordinary move: the host's install made the app's job under a new id."""
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    installed = dict(_SOURCE_JOB, id="cccc3333")
    (dst / "crons.json").write_text(
        json.dumps({"version": 2, "jobs": [installed]}), encoding="utf-8"
    )
    _chat(dst, _APP_CHAT, "cron:aaaa1111")

    assert _restore(bundle, "merge", "crons") == 0

    assert _creator(dst, _APP_CHAT) == _APP_IDENTITY


def test_app_cron_creator_names_only_an_app_job():
    from kiro_crew.cron_service.identity import app_cron_creator

    assert app_cron_creator("app:tracker", "coordinator") == _APP_IDENTITY
    assert app_cron_creator("U123", "coordinator") == ""
    assert app_cron_creator("app:", "coordinator") == ""
    assert app_cron_creator("app:tracker", "") == ""
