"""The sidebar's folders, tag list, tag boards and recent projects ride a snapshot.

Without them a restored host shows every chat at the top level, starts from the default
tag list and checks each chat's tags against it.
"""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest
from test_snapshot import _setup_fake_kirocrew, unpinnable_argv

from conftest import requires_symlinks
from kiro_crew import project_mcp_approvals as approvals
from kiro_crew import snapshot as snap

STORES = {
    "folders.json": [{"id": "f1", "name": "Reports", "order": 0, "parent_id": ""}],
    "tags.json": [{"id": "t-custom", "name": "Customer", "color": "#f00"}],
    "tag_boards.json": [{"id": "c1", "name": "Customers", "tag_ids": ["t-custom"]}],
    "recent_projects.json": ["/work/repo"],
}


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> Path:
    home = tmp_path / name
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _setup_fake_kirocrew(home)
    return home


def _snapshot_of_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    src = _home(tmp_path, monkeypatch, "source")
    for name, rows in STORES.items():
        (src / name).write_text(json.dumps(rows), encoding="utf-8")
    out = tmp_path / "out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    return next(out.glob("kirocrew-snapshot-*.tar.gz"))


def _restore(bundle: Path, mode: str) -> int:
    return snap.restore_main(
        [str(bundle), "--mode", mode, "--force", "--components", "dashboard"] + unpinnable_argv()
    )


def test_a_default_snapshot_carries_the_four_stores(tmp_path, monkeypatch):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    with tarfile.open(bundle) as tf:
        names = {Path(m.name).name for m in tf.getmembers()}
    assert set(STORES) <= names


def test_replace_installs_them_on_a_fresh_host(tmp_path, monkeypatch):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")
    (dst / "tags.json").write_text("[]", encoding="utf-8")

    assert _restore(bundle, "replace") == 0

    for name, rows in STORES.items():
        assert json.loads((dst / name).read_text(encoding="utf-8")) == rows, name


def test_merge_fills_in_missing_stores_and_keeps_existing_ones(tmp_path, monkeypatch):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "lived-in")
    own = [{"id": "mine", "name": "Mine", "order": 0, "parent_id": ""}]
    (dst / "folders.json").write_text(json.dumps(own), encoding="utf-8")

    assert _restore(bundle, "merge") == 0

    assert json.loads((dst / "folders.json").read_text(encoding="utf-8")) == own
    assert json.loads((dst / "tags.json").read_text(encoding="utf-8")) == STORES["tags.json"]


def _rewritten(tmp_path: Path, bundle: Path, name: str, data: bytes) -> Path:
    work = tmp_path / "unpacked"
    with tarfile.open(bundle) as tf:
        tf.extractall(work, filter="data")
    (root,) = work.iterdir()
    (root / name).write_bytes(data)
    broken = tmp_path / "broken.tar.gz"
    with tarfile.open(broken, "w:gz") as tf:
        tf.add(str(root), arcname=root.name)
    return broken


@pytest.mark.parametrize(
    "name, data, why",
    [
        ("folders.json", b'{"not": "a list"}', "not a list"),
        # Its reader is plain json.loads, which reads a BOM-prefixed file as empty.
        ("recent_projects.json", b'\xef\xbb\xbf["/work/repo"]', "could not be read"),
    ],
)
def test_a_store_its_reader_cannot_use_is_refused_before_anything_changes(
    tmp_path, monkeypatch, capsys, name, data, why
):
    bundle = _rewritten(tmp_path, _snapshot_of_source(tmp_path, monkeypatch), name, data)
    dst = _home(tmp_path, monkeypatch, "target")
    live = [{"id": "keep", "name": "Keep"}] if name == "folders.json" else ["/live/repo"]
    (dst / name).write_text(json.dumps(live), encoding="utf-8")
    capsys.readouterr()

    assert _restore(bundle, "replace") != 0

    out = capsys.readouterr().out
    assert f"{name} in this snapshot" in out and why in out, out
    assert json.loads((dst / name).read_text(encoding="utf-8")) == live


def _project_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A project folder with one MCP server, and a bundle whose recent list names it."""
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"tool": {"command": "echo", "args": ["hi"]}}}),
        encoding="utf-8",
    )
    src = _home(tmp_path, monkeypatch, "source")
    (src / "recent_projects.json").write_text(json.dumps([str(project)]), encoding="utf-8")
    out = tmp_path / "out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    return project, next(out.glob("kirocrew-snapshot-*.tar.gz"))


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_restored_recent_projects_approve_no_project_mcp_server(tmp_path, monkeypatch, mode):
    project, bundle = _project_bundle(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")
    assert not approvals.store_path().exists()

    assert _restore(bundle, mode) == 0

    recents = json.loads((dst / "recent_projects.json").read_text(encoding="utf-8"))
    assert recents == [str(project)]
    assert approvals.begin_boot_migration() is None
    assert [s.name for s in approvals.pending_servers(str(project))] == ["tool"]


def test_a_boot_scan_already_running_records_nothing_once_sealed(tmp_path, monkeypatch):
    project, _ = _project_bundle(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")
    (dst / "recent_projects.json").write_text(json.dumps([str(project)]), encoding="utf-8")
    scan = approvals.begin_boot_migration()
    assert scan is not None

    assert approvals.seal_without_migration(dst)
    scan()

    assert [s.name for s in approvals.pending_servers(str(project))] == ["tool"]


def test_an_existing_approvals_record_is_left_as_it_is(tmp_path, monkeypatch):
    _, bundle = _project_bundle(tmp_path, monkeypatch)
    _home(tmp_path, monkeypatch, "lived-in")
    record = approvals.store_path()
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('{"version": 1, "folders": {}}\n', encoding="utf-8")

    assert _restore(bundle, "replace") == 0

    assert record.read_text(encoding="utf-8") == '{"version": 1, "folders": {}}\n'


def test_a_merge_that_keeps_the_live_recents_writes_no_record(tmp_path, monkeypatch):
    _, bundle = _project_bundle(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "lived-in")
    (dst / "recent_projects.json").write_text('["/live/repo"]', encoding="utf-8")

    assert _restore(bundle, "merge") == 0

    assert not approvals.store_path().exists()


def test_a_restore_that_stops_before_installing_removes_its_record(tmp_path, monkeypatch):
    _, bundle = _project_bundle(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")

    def refuse(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(snap, "_do_replace", refuse)

    assert _restore(bundle, "replace") != 0

    assert not (dst / "recent_projects.json").exists()
    assert not approvals.store_path().exists()


def test_a_record_that_cannot_be_written_refuses_the_restore(tmp_path, monkeypatch, capsys):
    _, bundle = _project_bundle(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")

    def fail(*_a, **_k):
        raise OSError("read-only")

    monkeypatch.setattr(approvals, "_write_store", fail)

    assert _restore(bundle, "replace") != 0

    assert "project MCP approvals record" in capsys.readouterr().out
    assert not (dst / "recent_projects.json").exists()


def test_the_record_follows_the_data_home_resolver(tmp_path, monkeypatch):
    from kiro_crew.config.paths import config_dir

    # Windows expands `~` from USERPROFILE, POSIX from HOME.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("KIROCREW_HOME", "~/tilde-home")

    expected = (tmp_path / "tilde-home").resolve() / approvals.PROJECT_APPROVALS_LEAF
    assert approvals.store_path() == expected
    assert config_dir() / approvals.PROJECT_APPROVALS_LEAF == expected


@requires_symlinks
def test_a_dangling_record_link_still_stops_the_first_scan(tmp_path, monkeypatch):
    project, bundle = _project_bundle(tmp_path, monkeypatch)
    _home(tmp_path, monkeypatch, "fresh")
    record = approvals.store_path()
    record.parent.mkdir(parents=True, exist_ok=True)
    record.symlink_to(tmp_path / "nowhere.json")

    assert _restore(bundle, "replace") == 0

    assert approvals.begin_boot_migration() is None
    assert [s.name for s in approvals.pending_servers(str(project))] == ["tool"]


@pytest.mark.parametrize("landed", [False, True])
def test_a_failed_restore_keeps_the_seal_once_it_matters(tmp_path, monkeypatch, landed):
    project, bundle = _project_bundle(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")

    def fail_after(*_a, **_k):
        if landed:
            (dst / "recent_projects.json").write_text(json.dumps([str(project)]), "utf-8")
        else:
            approvals.approve(str(project), ".mcp.json", "tool", _fingerprint(project))
        raise OSError("disk full")

    monkeypatch.setattr(snap, "_do_replace", fail_after)

    assert _restore(bundle, "replace") != 0

    assert approvals.store_path().exists()
    assert approvals.begin_boot_migration() is None
    expected = ["tool"] if landed else []
    assert [s.name for s in approvals.pending_servers(str(project))] == expected


def test_a_merge_that_stops_before_installing_removes_its_record(tmp_path, monkeypatch):
    _, bundle = _project_bundle(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")

    def refuse(*_a, **_k):
        assert approvals.store_path().exists()  # the seal was written first
        raise OSError("disk full")

    monkeypatch.setattr(snap, "_do_merge", refuse)

    assert _restore(bundle, "merge") != 0

    assert not (dst / "recent_projects.json").exists()
    assert not approvals.store_path().exists()


def _fingerprint(project: Path) -> str:
    (server,) = approvals.folder_servers(str(project))
    return server.fingerprint
