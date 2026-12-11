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
    (src / "apps" / "tracker" / "app.json").write_text("{}", encoding="utf-8")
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


_MASKS_RECORD = "apps/.tracker-credential-masks.json"


def _members(bundle: Path) -> tuple[set[str], dict]:
    with tarfile.open(bundle) as tf:
        names = {"/".join(Path(m.name).parts[1:]) for m in tf.getmembers()}
        manifest = json.loads(
            tf.extractfile(next(m for m in tf.getmembers() if m.name.endswith("MANIFEST.json")))
            .read()
            .decode()
        )
    return names, manifest


def test_a_redacted_copy_carries_no_app_data_and_does_not_declare_it(tmp_path, monkeypatch):
    """An app keeps whatever it was given, so no copy leaving the host carries it."""
    bundle = _source(tmp_path, monkeypatch)
    work = tmp_path / "redact"
    work.mkdir()

    redacted, report = snap.redacted_bundle_copy(bundle, work)

    names, manifest = _members(redacted)
    assert not any(n == "apps" or n.startswith("apps/") for n in names)
    # A restore of this copy must not read it as carrying app data it does not hold.
    assert "app-data" not in manifest["components"]
    assert "apps/" in report.dropped
    # The local bundle still carries it.
    assert "apps/tracker/data/settings.json" in _members(bundle)[0]


def test_an_apps_own_export_does_not_refuse_its_next_export(tmp_path, monkeypatch):
    """A previous export is a gzip in the app's data; the copy for the app leaves it out."""
    _source(tmp_path, monkeypatch)
    exports = tmp_path / "source" / "apps" / "tracker" / "data" / "exports"
    exports.mkdir()
    (exports / "snapshot-1.tar.gz").write_bytes(b"\x1f\x8b\x08\x00" + bytes(range(256)))
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    work = tmp_path / "redact"
    work.mkdir()

    redacted, _ = snap.redacted_bundle_copy(
        next(out.glob("kirocrew-snapshot-*.tar.gz")), work, for_app=True
    )

    assert not any(n.startswith("apps/") for n in _members(redacted)[0])


def _write_masks(home: Path, *entries: str) -> Path:
    record = home / _MASKS_RECORD
    record.write_text(
        json.dumps({"name": "tracker", "credentialMasks": list(entries)}), encoding="utf-8"
    )
    return record


def test_a_snapshot_carries_each_apps_credential_masks_record(tmp_path, monkeypatch):
    _source(tmp_path, monkeypatch)
    _write_masks(tmp_path / "source", "secrets.json")
    out = tmp_path / "out2"

    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0

    assert _MASKS_RECORD in _members(next(out.glob("kirocrew-snapshot-*.tar.gz")))[0]


def _bundle_with_masks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _source(tmp_path, monkeypatch)
    _write_masks(tmp_path / "source", "secrets.json")
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    return next(out.glob("kirocrew-snapshot-*.tar.gz"))


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_restore_installs_the_masks_record_before_the_data(tmp_path, monkeypatch, mode):
    """The data may hold the credential the record masks, so the mask lands first."""
    bundle = _bundle_with_masks(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    seen: list[bool] = []
    name = "_do_replace" if mode == "replace" else "_do_merge"
    real = getattr(snap, name)

    def _spy(snap_dir, mc, *args, **kwargs):
        seen.append((mc / _MASKS_RECORD).is_file())
        return real(snap_dir, mc, *args, **kwargs)

    monkeypatch.setattr(snap, name, _spy)

    assert _restore(bundle, mode, "app-data") == 0

    assert seen == [True]
    record = json.loads((dst / _MASKS_RECORD).read_text(encoding="utf-8"))
    assert record == {"name": "tracker", "credentialMasks": ["secrets.json"]}
    assert (dst / "apps" / "tracker" / "data" / "settings.json").is_file()


def test_a_restore_keeps_the_hosts_own_masks_as_well(tmp_path, monkeypatch):
    """A record only ever adds masks: the host's own entries stay beside the bundle's."""
    bundle = _bundle_with_masks(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    (dst / "apps").mkdir(exist_ok=True)
    _write_masks(dst, "local.json")

    assert _restore(bundle, "replace", "app-data") == 0

    record = json.loads((dst / _MASKS_RECORD).read_text(encoding="utf-8"))
    assert record["credentialMasks"] == ["local.json", "secrets.json"]


def test_a_restore_leaves_an_unreadable_live_masks_record_alone(tmp_path, monkeypatch):
    """An unreadable record fences the app's whole data folder; a list would narrow it."""
    bundle = _bundle_with_masks(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    (dst / "apps").mkdir(exist_ok=True)
    (dst / _MASKS_RECORD).write_text("{not json", encoding="utf-8")

    assert _restore(bundle, "replace", "app-data") == 0

    assert (dst / _MASKS_RECORD).read_text(encoding="utf-8") == "{not json"


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_bundle_masks_record_that_does_not_read_cleanly_refuses_the_restore(
    tmp_path, monkeypatch, mode
):
    """On its source host that record fences the whole data folder; restoring the data
    without any fence would leave its credentials open, so nothing is restored."""
    _source(tmp_path, monkeypatch)
    (tmp_path / "source" / _MASKS_RECORD).write_text("{not json", encoding="utf-8")
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    dst = _home(tmp_path, monkeypatch, "target")

    assert _restore(bundle, mode, "app-data") == 1

    assert not (dst / "apps" / "tracker" / "data").exists()


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_masks_record_the_snapshot_could_not_carry_refuses_the_restore(
    tmp_path, monkeypatch, mode
):
    """A record that is not a regular file fences the data on its source host, and rides
    in no bundle; the bundle must not restore that data without it."""
    _source(tmp_path, monkeypatch)
    (tmp_path / "source" / _MASKS_RECORD).mkdir()
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    dst = _home(tmp_path, monkeypatch, "target")

    assert _restore(bundle, mode, "app-data") == 1

    assert not (dst / "apps" / "tracker" / "data").exists()


@pytest.mark.parametrize("staging", ["pinned", "by-name"])
@pytest.mark.parametrize("kind", ["directory", "link"])
def test_each_staging_path_records_a_masks_record_it_could_not_carry(
    tmp_path, monkeypatch, staging, kind
):
    """Both staging walks leave the record out and say so, and the restore refuses."""
    from kiro_crew import pinned_fs

    if staging == "pinned" and not pinned_fs.supports_pinned_tree_walk():
        pytest.skip("this platform has no pinned staging walk")
    _source(tmp_path, monkeypatch)
    record = tmp_path / "source" / _MASKS_RECORD
    if kind == "directory":
        record.mkdir()
    else:
        target = tmp_path / "elsewhere.json"
        target.write_text(
            json.dumps({"name": "tracker", "credentialMasks": ["secrets.json"]}),
            encoding="utf-8",
        )
        record.symlink_to(target)
    argv: list[str] = []
    if staging == "by-name":
        monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
        argv = ["--allow-unpinned-staging"]
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *argv]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    names, manifest = _members(bundle)
    assert _MASKS_RECORD not in names
    assert _MASKS_RECORD in {s["path"] for s in manifest["skipped"]}
    dst = _home(tmp_path, monkeypatch, "target")

    assert _restore(bundle, "replace", "app-data") == 1

    assert not (dst / "apps" / "tracker" / "data").exists()


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_bundle_masks_record_naming_another_app_refuses_the_restore(
    tmp_path, monkeypatch, mode
):
    """A record for `tracker` that says it is `other`'s does not read cleanly."""
    _source(tmp_path, monkeypatch)
    (tmp_path / "source" / _MASKS_RECORD).write_text(
        json.dumps({"name": "other", "credentialMasks": ["secrets.json"]}), encoding="utf-8"
    )
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    dst = _home(tmp_path, monkeypatch, "target")

    assert _restore(bundle, mode, "app-data") == 1

    assert not (dst / "apps" / "tracker" / "data").exists()
    assert not (dst / _MASKS_RECORD).exists()


def test_a_redacted_copy_lists_no_app_path_as_skipped(tmp_path, monkeypatch):
    """The copy leaves app data out, so its skip list names no app path either."""
    _source(tmp_path, monkeypatch)
    (tmp_path / "source" / _MASKS_RECORD).mkdir()
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    assert any(s["path"].startswith("apps/") for s in _members(bundle)[1]["skipped"])
    work = tmp_path / "redact"
    work.mkdir()

    redacted, _ = snap.redacted_bundle_copy(bundle, work)

    skipped = _members(redacted)[1].get("skipped") or []
    assert not any(str(s.get("path", "")).startswith("apps/") for s in skipped)


def test_a_restore_merges_an_overlapping_mask_into_a_record_that_reads_cleanly(
    tmp_path, monkeypatch
):
    """A file entry the bundle's directory entry covers is dropped, not written beside it."""
    from kiro_crew.apps.credential_masks import declaration_errors

    _source(tmp_path, monkeypatch)
    _write_masks(tmp_path / "source", "secrets/")
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    dst = _home(tmp_path, monkeypatch, "target")
    (dst / "apps").mkdir(exist_ok=True)
    _write_masks(dst, "secrets/a.json")

    assert _restore(bundle, "replace", "app-data") == 0

    record = json.loads((dst / _MASKS_RECORD).read_text(encoding="utf-8"))
    assert record["credentialMasks"] == ["secrets/"]
    assert declaration_errors(record["credentialMasks"]) == []


def test_a_restore_refuses_a_merged_masks_record_past_the_entry_cap(tmp_path, monkeypatch):
    """A record over the cap declares nothing to the sandbox, so it is never written."""
    _source(tmp_path, monkeypatch)
    _write_masks(tmp_path / "source", *(f"b{i}.json" for i in range(20)))
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    dst = _home(tmp_path, monkeypatch, "target")
    (dst / "apps").mkdir(exist_ok=True)
    live = _write_masks(dst, *(f"a{i}.json" for i in range(20)))
    before = live.read_text(encoding="utf-8")

    assert _restore(bundle, "replace", "app-data") == 1

    assert live.read_text(encoding="utf-8") == before
    assert not (dst / "apps" / "tracker" / "data").exists()


def test_a_restore_onto_the_same_masks_counts_each_entry_once(tmp_path, monkeypatch):
    """Twenty masks here and the same twenty in the bundle are twenty, not forty."""
    entries = [f"b{i}.json" for i in range(20)]
    _source(tmp_path, monkeypatch)
    _write_masks(tmp_path / "source", *entries)
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    dst = _home(tmp_path, monkeypatch, "target")
    (dst / "apps").mkdir(exist_ok=True)
    _write_masks(dst, *entries)

    assert _restore(bundle, "replace", "app-data") == 0

    record = json.loads((dst / _MASKS_RECORD).read_text(encoding="utf-8"))
    assert record["credentialMasks"] == entries


def test_a_bundle_directory_mask_absorbs_the_entries_it_covers_before_the_cap(
    tmp_path, monkeypatch
):
    """Thirty-two files here under the bundle's `secrets/` merge into that one entry."""
    _source(tmp_path, monkeypatch)
    _write_masks(tmp_path / "source", "secrets/")
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    dst = _home(tmp_path, monkeypatch, "target")
    (dst / "apps").mkdir(exist_ok=True)
    _write_masks(dst, *(f"secrets/k{i}.json" for i in range(32)))

    assert _restore(bundle, "replace", "app-data") == 0

    record = json.loads((dst / _MASKS_RECORD).read_text(encoding="utf-8"))
    assert record["credentialMasks"] == ["secrets/"]


def test_a_live_masks_record_that_is_not_a_file_refuses_the_restore(tmp_path, monkeypatch):
    """A directory at the record's name fences nothing here, so the data must not land."""
    bundle = _bundle_with_masks(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")
    (dst / _MASKS_RECORD).mkdir(parents=True)

    assert _restore(bundle, "replace", "app-data") == 1

    assert not (dst / "apps" / "tracker" / "data").exists()


@pytest.mark.parametrize("bundle_masks", ["absent", "empty"])
def test_a_live_masks_record_that_is_not_a_file_refuses_whatever_the_bundle_holds(
    tmp_path, monkeypatch, bundle_masks
):
    """The host's record fences nothing whether or not the bundle brings masks."""
    _source(tmp_path, monkeypatch)
    if bundle_masks == "empty":
        _write_masks(tmp_path / "source")
    out = tmp_path / "out2"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))
    dst = _home(tmp_path, monkeypatch, "target")
    (dst / _MASKS_RECORD).mkdir(parents=True)

    assert _restore(bundle, "replace", "app-data") == 1

    assert not (dst / "apps" / "tracker" / "data").exists()


def test_a_restore_without_app_data_installs_no_masks_record(tmp_path, monkeypatch):
    bundle = _bundle_with_masks(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "target")

    assert _restore(bundle, "replace", "crons") == 0

    assert not (dst / _MASKS_RECORD).exists()


def test_app_cron_creator_names_only_an_app_job():
    from kiro_crew.cron_service.identity import app_cron_creator

    assert app_cron_creator("app:tracker", "coordinator") == _APP_IDENTITY
    assert app_cron_creator("U123", "coordinator") == ""
    assert app_cron_creator("app:", "coordinator") == ""
    assert app_cron_creator("app:tracker", "") == ""
