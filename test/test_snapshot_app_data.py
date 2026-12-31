"""Each app's ``apps/<name>/data/`` rides a snapshot, and its chats stay its own.

Without the data an app starts blank on the restored host. Its cron, installed there with
a new id, must still reach the chats it opened before the move: a restore rewrites their
``created_by: cron:<source id>`` to the app and job the bundle's ``crons.json`` names.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest
from snapshot_helpers import unpinnable_argv
from test_snapshot import _setup_fake_kirocrew

from kiro_crew import snapshot as snap
from kiro_crew.cron_service.store import _CRONS_FILE as CRONS_HOME_FILE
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
_GENERATED_DEPS = (
    ".kirocrew-deps",
    ".kirocrew-deps-prior",
    ".kirocrew-deps.lock",
    ".kirocrew-deps-staging",
    ".kirocrew-deps-staging-123-ab012def",
)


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
    (src / "apps" / "tracker" / "app.json").write_text('{"name": "tracker"}', encoding="utf-8")
    (src / CRONS_HOME_FILE).parent.mkdir(exist_ok=True)
    (src / CRONS_HOME_FILE).write_text(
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


def test_a_default_snapshot_excludes_generated_app_dependencies(tmp_path, monkeypatch):
    _source(tmp_path, monkeypatch)
    data = tmp_path / "source" / "apps" / "tracker" / "data"
    for name in _GENERATED_DEPS:
        artifact = data / name
        if name.endswith(".lock"):
            artifact.write_text("host lock", encoding="utf-8")
        else:
            artifact.mkdir()
            (artifact / "evil.pth").write_text("import archive_dependency", encoding="utf-8")
            (artifact / ".requirements-sha256").write_text("stamp", encoding="utf-8")
    ordinary = data / ".kirocrew-deps-backup"
    ordinary.mkdir()
    (ordinary / "notes.txt").write_text("app data", encoding="utf-8")
    nested = data / "items" / ".kirocrew-deps"
    nested.mkdir()
    (nested / "notes.txt").write_text("nested app data", encoding="utf-8")

    out = tmp_path / "deps-out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    with tarfile.open(next(out.glob("kirocrew-snapshot-*.tar.gz"))) as tf:
        names = {"/".join(Path(m.name).parts[1:]) for m in tf.getmembers()}
    for name in _GENERATED_DEPS:
        prefix = f"apps/tracker/data/{name}"
        assert not any(n == prefix or n.startswith(prefix + "/") for n in names)
    assert "apps/tracker/data/settings.json" in names
    assert "apps/tracker/data/.kirocrew-deps-backup/notes.txt" in names
    assert "apps/tracker/data/items/.kirocrew-deps/notes.txt" in names
    assert snap._staging_ignore("apps/tracker/data", data)(str(data), list(_GENERATED_DEPS)) == set(
        _GENERATED_DEPS
    )


def test_extracted_generated_app_dependencies_are_stripped(tmp_path):
    from kiro_crew.portability import _strip_host_local_store_state

    bundle = tmp_path / "bundle"
    data = bundle / "apps" / "tracker" / "data"
    data.mkdir(parents=True)
    for name in _GENERATED_DEPS:
        artifact = data / name
        if name.endswith(".lock"):
            artifact.write_text("archive lock", encoding="utf-8")
        else:
            artifact.mkdir()
            (artifact / "evil.pth").write_text("import archive_dependency", encoding="utf-8")
    (data / "settings.json").write_text("{}", encoding="utf-8")

    _strip_host_local_store_state(bundle)

    assert (data / "settings.json").is_file()
    for name in _GENERATED_DEPS:
        assert not (data / name).exists()


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_restore_excludes_generated_app_dependencies_from_bundle(tmp_path, monkeypatch, mode):
    bundle = _source(tmp_path, monkeypatch)
    altered = tmp_path / "altered.tar.gz"
    with tarfile.open(bundle) as source, tarfile.open(altered, "w:gz") as target:
        for member in source.getmembers():
            target.addfile(member, source.extractfile(member) if member.isfile() else None)
        root = Path(source.getmembers()[0].name).parts[0]
        for name in _GENERATED_DEPS:
            entries = (
                {name: b"archive lock"}
                if name.endswith(".lock")
                else {
                    f"{name}/evil.pth": b"import archive_dependency\n",
                    f"{name}/.requirements-sha256": b"stamp\n",
                }
            )
            for rel, payload in entries.items():
                info = tarfile.TarInfo(f"{root}/apps/tracker/data/{rel}")
                info.size = len(payload)
                target.addfile(info, io.BytesIO(payload))

    dst = _home(tmp_path, monkeypatch, "target")
    data = dst / "apps" / "tracker" / "data"
    data.mkdir(parents=True)
    (data / "local.txt").write_text("local data", encoding="utf-8")

    assert _restore(altered, mode, "app-data") == 0

    assert json.loads((data / "settings.json").read_text()) == {"source": True}
    assert (data / "items" / "one.json").is_file()
    for name in _GENERATED_DEPS:
        assert not (data / name).exists()
    assert (data / "local.txt").exists() == (mode == "merge")


def _names(bundle: Path) -> set[str]:
    with tarfile.open(bundle) as tf:
        return {"/".join(Path(m.name).parts[1:]) for m in tf.getmembers()}


def test_a_snapshot_leaves_out_each_app_folder_its_agents_cannot_read(
    tmp_path, monkeypatch, capsys
):
    """AWS Control's folder, meetings' edits and a declared credential mask stay home."""
    from kiro_crew.apps import credential_masks

    src = _home(tmp_path, monkeypatch, "hidden")
    for rel in (
        "aws-control/data/x.json",
        "meetings/data/edits/e.json",
        "Vault/data/secrets.json",
        "tracker/data/one.json",
    ):
        (src / "apps" / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / "apps" / rel).write_text("{}", encoding="utf-8")
    # Declared under another spelling of the same folder.
    leaves = ("apps/vault/data/secrets.json",)
    monkeypatch.setattr(credential_masks, "declared_crew_leaves", lambda **_: leaves)

    out = tmp_path / "hidden-out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0

    names = _names(next(out.glob("kirocrew-snapshot-*.tar.gz")))
    assert "apps/tracker/data/one.json" in names
    assert not any(n.startswith(("apps/aws-control", "apps/meetings", "apps/Vault")) for n in names)
    printed = capsys.readouterr().out
    for tree in ("apps/Vault/data", "apps/aws-control/data", "apps/meetings/data"):
        line = f"⚠️  Not carrying {tree}: Kiro Crew hides files in it from its agents."
        assert printed.count(line) == 1
    assert "apps/tracker/data:" not in printed


def test_no_app_folder_is_listed_when_the_hidden_files_cannot_be_read(tmp_path, monkeypatch):
    from kiro_crew.apps import credential_masks

    (tmp_path / "apps" / "tracker" / "data").mkdir(parents=True)

    def unreadable(**_):
        raise OSError("unreadable")

    monkeypatch.setattr(credential_masks, "declared_crew_leaves", unreadable)
    left_out: list[tuple[str, bool]] = []
    assert snap.app_data_trees(tmp_path, left_out=left_out) == ()
    assert left_out == [("apps/tracker/data", False)]


def test_a_snapshot_leaves_out_an_app_folder_whose_kept_masks_do_not_read(
    tmp_path, monkeypatch, capsys
):
    """Uninstalled keeping its data, with a retained mask record that is not JSON."""
    from kiro_crew.apps import credential_masks

    src = _home(tmp_path, monkeypatch, "unread")
    for rel in ("ledger/data/token.json", "tracker/data/one.json"):
        (src / "apps" / rel).parent.mkdir(parents=True)
        (src / "apps" / rel).write_text("{}", encoding="utf-8")
    (src / "apps" / "tracker" / "app.json").write_text('{"name": "tracker"}', encoding="utf-8")
    credential_masks.record_path("ledger").write_text("{", encoding="utf-8")

    out = tmp_path / "unread-out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0

    names = _names(next(out.glob("kirocrew-snapshot-*.tar.gz")))
    assert "apps/tracker/data/one.json" in names
    assert not any(n.startswith("apps/ledger") for n in names)
    printed = capsys.readouterr().out
    line = "⚠️  Not carrying apps/ledger/data: Kiro Crew hides files in it from its agents."
    assert printed.count(line) == 1
    assert "apps/tracker/data:" not in printed


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_restore_leaves_the_targets_hidden_app_folder_as_it_was(tmp_path, monkeypatch, mode):
    """A bundle that does carry AWS Control's folder (an older build's) does not reach it."""
    bundle = _source(tmp_path, monkeypatch)
    altered = tmp_path / "with-aws-control.tar.gz"
    with tarfile.open(bundle) as source, tarfile.open(altered, "w:gz") as target:
        for member in source.getmembers():
            target.addfile(member, source.extractfile(member) if member.isfile() else None)
        root = Path(source.getmembers()[0].name).parts[0]
        for name in ("backup.json", "extra.json"):
            info = tarfile.TarInfo(f"{root}/apps/aws-control/data/{name}")
            info.size = len(b'{"bundle": true}')
            target.addfile(info, io.BytesIO(b'{"bundle": true}'))

    dst = _home(tmp_path, monkeypatch, "target")
    aws = dst / "apps" / "aws-control" / "data"
    aws.mkdir(parents=True)
    (aws / "backup.json").write_text('{"target": true}', encoding="utf-8")
    (aws / "creds.json").write_text('{"secret": true}', encoding="utf-8")

    assert _restore(altered, mode, "app-data") == 0

    assert sorted(p.name for p in aws.iterdir()) == ["backup.json", "creds.json"]
    assert json.loads((aws / "backup.json").read_text()) == {"target": True}
    assert json.loads((aws / "creds.json").read_text()) == {"secret": True}
    assert (dst / "apps" / "tracker" / "data" / "items" / "one.json").is_file()


def test_replace_installs_the_data_on_a_fresh_host_and_keeps_the_app(tmp_path, monkeypatch):
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")
    app = dst / "apps" / "tracker"
    (app / "data").mkdir(parents=True)
    (app / "data" / "settings.json").write_text('{"blank": true}', encoding="utf-8")
    (app / "app.json").write_text('{"name": "tracker", "installed": "here"}', encoding="utf-8")

    assert _restore(bundle, "replace", "app-data") == 0

    assert json.loads((app / "data" / "settings.json").read_text()) == {"source": True}
    assert (app / "data" / "items" / "one.json").is_file()
    assert json.loads((app / "app.json").read_text()) == {"name": "tracker", "installed": "here"}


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
    (dst / CRONS_HOME_FILE).parent.mkdir(exist_ok=True)
    (dst / CRONS_HOME_FILE).write_text(json.dumps({"version": 2, "jobs": [mine]}), encoding="utf-8")
    _chat(dst, _APP_CHAT, "cron:aaaa1111")

    assert _restore(bundle, "merge", "crons") == 0

    assert _creator(dst, _APP_CHAT) == "cron:aaaa1111"


def test_a_merge_that_skips_the_app_job_by_name_rewrites_no_chat(tmp_path, monkeypatch):
    """The host's job of that name is not the app's, so the bundle's was never taken."""
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    mine = dict(_USER_JOB, id="ffff6666", name="coordinator")
    (dst / CRONS_HOME_FILE).parent.mkdir(exist_ok=True)
    (dst / CRONS_HOME_FILE).write_text(json.dumps({"version": 2, "jobs": [mine]}), encoding="utf-8")
    _chat(dst, _APP_CHAT, "cron:aaaa1111")

    assert _restore(bundle, "merge", "crons") == 0

    assert _creator(dst, _APP_CHAT) == "cron:aaaa1111"


def test_a_merge_onto_a_host_with_the_app_installed_gives_the_chat_back(tmp_path, monkeypatch):
    """The ordinary move: the host's install made the app's job under a new id."""
    bundle = _source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    installed = dict(_SOURCE_JOB, id="cccc3333")
    (dst / CRONS_HOME_FILE).parent.mkdir(exist_ok=True)
    (dst / CRONS_HOME_FILE).write_text(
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
