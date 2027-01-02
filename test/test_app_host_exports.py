"""``ctx.host_exports`` (seam level 41): redacted copies the gateway makes into the app's folder.

What is pinned, per ruling D8 A ("the snapshot is made by the gateway and redacted before it
is written into the app's data folder"): each export needs its own declared, approved and
enabled ``permissions.hostData`` entry; the snapshot is always redacted, whatever the
operator's upload switch says, and a redaction that cannot complete writes nothing; the
sessions walk follows no link, takes no hard link and redacts every file it archives, and
every reader leaves out text the redactor cannot read (UTF-16 with no byte order mark); the
chat pictures (level 67) are carried byte for byte only when asked for under their own
entry, only for a session whose transcript the same call archived and may travel, a file
among them that reads as text redacted like a transcript, and are otherwise left out and
counted; the conversation tables are carried table-scoped and
redacted under core's own audit, which fails closed; and only the finished archive reaches
``<data_dir>/exports/``, through an exclusive, no-follow create.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import sqlite3
import struct
import sys
import tarfile
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_app_host_data as _host_data

from conftest import requires_symlinks
from kiro_crew import pinned_fs
from kiro_crew.apps import host_data_grants as grants
from kiro_crew.apps import host_export_conversations as conv
from kiro_crew.apps import host_export_output as out
from kiro_crew.apps import host_exports_sdk as ex
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.identity_stores import state_db_candidates
from kiro_crew.snapshot_left_out import LeftOut
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.synthetic_credentials import github_classic

APP = "cloud-app"
#: The manifest, refusal and fixtures the profile registry and library tests use.
_manifest = _host_data._manifest
_refused = _host_data._refused
granted = _host_data.granted
rows = _host_data.rows
SECRET = github_classic(seed=7)
#: The sessions and snapshot exports walk their trees through descriptors, and where the
#: platform cannot (Windows lists no directory by descriptor) both refuse instead of
#: walking by name; ``test_a_host_without_o_nofollow_refuses_the_sessions_export`` and
#: ``test_a_platform_without_the_pinned_walk_refuses`` pin that refusal on every platform.
_PINNED_WALK = pytest.mark.skipif(
    not pinned_fs.supports_pinned_tree_walk(),
    reason="the export refuses on a platform that cannot walk a tree through descriptors",
)


@pytest.fixture()
def homes(tmp_path, monkeypatch) -> dict[str, Path]:
    """A throwaway data home, kiro-cli sessions folder and app data folder."""
    data = tmp_path / "crew"
    (data / "sessions").mkdir(parents=True)
    cli = tmp_path / "kiro-sessions"
    cli.mkdir()
    app = data / "apps" / APP / "data"
    app.mkdir(parents=True)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: data)
    monkeypatch.setattr("kiro_crew.config.paths.kiro_sessions_dir", lambda: cli)
    return {"data": data, "cli": cli, "app": app}


def _sdk(homes: dict[str, Path]) -> ex.HostExportsSDK:
    return ex.HostExportsSDK(APP, homes["app"])


def _exports(homes: dict[str, Path]) -> list[str]:
    folder = homes["app"] / out.EXPORTS_DIR
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _members(path: str) -> dict[str, bytes]:
    with tarfile.open(path) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}


# ── the grant ───────────────────────────────────────────────────────────────


def test_the_context_carries_it_only_for_an_export_entry(tmp_path) -> None:
    for entries in (
        ["export.snapshot"],
        ["export.sessions"],
        ["export.conversations"],
        ["export.sessions", "export.sessions.attachments"],
    ):
        ctx = build_app_context(APP, tmp_path, permissions={"hostData": entries})
        assert isinstance(ctx.host_exports, ex.HostExportsSDK)
    for entries in (None, [], ["artifacts.read"], ["export.everything"]):
        ctx = build_app_context(APP, tmp_path, permissions={"hostData": entries})
        assert ctx.host_exports is None


def test_an_export_the_owner_approves_after_an_update_works_with_no_restart(
    granted, rows, homes, monkeypatch
) -> None:
    """The hook context keeps a seam for a held export entry; the approval reaches it."""
    from kiro_crew.apps.manager_records import approved_manifest_permissions

    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    granted["approved"] = set()
    info = {"name": APP, "manifest": {"permissions": {"hostData": ["export.sessions"]}}}
    perms = approved_manifest_permissions(info)
    assert perms["hostData"] == ["export.sessions"]
    ctx = build_app_context(APP, homes["app"], permissions=perms)
    assert isinstance(ctx.host_exports, ex.HostExportsSDK)
    with pytest.raises(grants.HostDataRefused) as raised:
        ctx.host_exports.sessions()
    assert raised.value.reason == grants.NOT_APPROVED
    granted["approved"] = {"export.sessions"}
    with pytest.raises(grants.HostDataRefused) as raised:
        ctx.host_exports.sessions()
    # Past the grant now: the call reaches the walk, which this host stubs as missing.
    assert raised.value.reason == ex.UNSUPPORTED_PLATFORM


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"entries": []}, grants.NOT_DECLARED),
        ({"approved": set()}, grants.NOT_APPROVED),
        ({"enabled": False}, grants.NOT_ENABLED),
    ],
)
def test_every_export_needs_the_grant(granted, rows, homes, change, reason) -> None:
    granted.update(change)
    for call in (_sdk(homes).snapshot, _sdk(homes).sessions):
        rows.clear()
        with pytest.raises(grants.HostDataRefused) as raised:
            call()
        assert raised.value.reason == reason
        _refused(rows, reason)
    assert _exports(homes) == []


@_PINNED_WALK
def test_the_conversations_need_their_own_entry(granted, rows, homes) -> None:
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    granted["approved"] = {"export.sessions"}
    assert _sdk(homes).sessions()["files"] == 1
    rows.clear()
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions(conversations=True)
    assert raised.value.reason == grants.NOT_APPROVED
    _refused(rows, grants.NOT_APPROVED)
    assert len(rows) == 1 and rows[0]["resources"] == "entry=export.conversations"
    assert len(_exports(homes)) == 1


# ── the snapshot ────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _snapshot_in_this_process(_floor_monkeypatch) -> None:
    """The tests below patch the snapshot module, which a spawned child would not see.

    The child itself runs in ``test_memory_db_descriptor_locks.py``.
    """
    from kiro_crew import snapshot

    _floor_monkeypatch.setattr(
        ex,
        "_snapshot_apart",
        lambda argv, scratch: snapshot.snapshot_main(argv, scratch_dir=scratch),
    )


@pytest.fixture()
def bundle(monkeypatch) -> dict[str, Any]:
    """``snapshot_main`` writes an unredacted bundle; the redaction pass is recorded."""
    from kiro_crew import snapshot, snapshot_redact

    seen: dict[str, Any] = {"redacted": []}

    def _main(argv, *, scratch_dir=None):
        seen["argv"] = list(argv)
        seen["scratch"] = scratch_dir
        seen["scratch_was_dir"] = scratch_dir is not None and Path(scratch_dir).is_dir()
        bundle = Path(argv[0]) / "kirocrew-snapshot-20261201-000000.tar.gz"
        with tarfile.open(bundle, "w:gz") as tar:
            body = f"token={SECRET}".encode()
            info = tarfile.TarInfo("snap/config.json")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
        return 0

    class _Report:
        total = 3
        left_out = LeftOut(["b.png", "a.png"])

    def _redact(outfile, workdir, *, for_app=False):
        seen["redacted"].append(Path(outfile).name)
        seen["for_app"] = for_app
        copy = Path(workdir) / "copy.redacted.tar.gz"
        copy.write_bytes(b"redacted-bytes")
        return copy, _Report()

    monkeypatch.setattr(snapshot, "snapshot_main", _main)
    monkeypatch.setattr(snapshot, "redacted_bundle_copy", _redact)
    # The operator's upload switch is off: the export must redact anyway.
    monkeypatch.setattr(snapshot_redact, "outbound_redaction_enabled", lambda: False)
    return seen


def test_the_snapshot_is_always_redacted_and_only_the_copy_reaches_the_app(
    granted, rows, homes, bundle
) -> None:
    result = _sdk(homes).snapshot()
    assert bundle["redacted"] == ["kirocrew-snapshot-20261201-000000.tar.gz"]
    assert bundle["for_app"] is True, "the app's copy runs the active credential policy"
    from kiro_crew import snapshot

    defaults = snapshot.resolve_components(None, snapshot.Purpose.BACKUP)
    carried = ",".join(c for c in defaults if c != snapshot.APP_DATA)
    assert bundle["argv"][1:] == ["--keep", "1", "--components", carried]
    # The snapshot's own staging tree is made inside this export's masked directory.
    assert bundle["scratch_was_dir"] and Path(bundle["scratch"]).parent == Path(bundle["argv"][0])
    (name,) = _exports(homes)
    assert name == result["name"] and name.startswith("snapshot-") and name.endswith(".tar.gz")
    exported = homes["app"] / out.EXPORTS_DIR / name
    assert exported.read_bytes() == b"redacted-bytes"
    assert result["size"] == len(b"redacted-bytes") and result["redactions"] == 3
    assert result["leftOut"] == 2
    assert result["leftOutNames"] == ["a.png", "b.png"]
    assert Path(result["path"]) == exported
    assert rows[-1]["outcome"] == "allowed" and rows[-1]["operation"] == "host_export_snapshot"
    staging = homes["data"] / "transfer-staging"
    assert not staging.exists() or list(staging.iterdir()) == [], "the build was removed"


def test_a_redaction_that_cannot_complete_exports_nothing(
    granted, rows, homes, bundle, monkeypatch
) -> None:
    from kiro_crew import snapshot

    def _fail(outfile, workdir, **_kwargs):
        raise snapshot.RedactionFailed(f"1 file(s) are not text: notes.bin {SECRET}")

    monkeypatch.setattr(snapshot, "redacted_bundle_copy", _fail)
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).snapshot()
    assert raised.value.reason == ex.REDACTION_FAILED
    assert SECRET not in str(raised.value)
    _refused(rows, ex.REDACTION_FAILED)
    assert _exports(homes) == []


def test_a_failed_snapshot_exports_nothing(granted, rows, homes, monkeypatch) -> None:
    from kiro_crew import snapshot

    def _raises(argv, **_kwargs):
        raise UnicodeEncodeError("charmap", "x", 0, 1, "a console that cannot print it")

    for build in (lambda argv, **_kwargs: 1, _raises):
        monkeypatch.setattr(snapshot, "snapshot_main", build)
        rows.clear()
        with pytest.raises(grants.HostDataRefused) as raised:
            _sdk(homes).snapshot()
        assert raised.value.reason == ex.SNAPSHOT_FAILED
        _refused(rows, ex.SNAPSHOT_FAILED)
        assert len(rows) == 1
    assert _exports(homes) == []


@_PINNED_WALK
def test_no_file_the_snapshot_export_makes_lands_outside_its_staging_directory(
    granted, rows, homes, monkeypatch
) -> None:
    """The real snapshot's unredacted tree is staged under the masked root, never ``staging/``.

    A sandboxed child can read the data home's ``staging`` leaf, so an export that staged
    there would hand it the copy before redaction.
    """
    from kiro_crew import snapshot, snapshot_scratch
    from kiro_crew.deploy.transfer_staging import STAGING_DIR_LEAF

    data = homes["data"]
    (data / "workspace").mkdir()
    (data / "workspace" / "note.md").write_text(f"token={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(snapshot, "_mc_dir", lambda: data)
    masked = (data / STAGING_DIR_LEAF).resolve()

    def _visible_staging():
        raise AssertionError("the export staged under the data home's visible staging leaf")

    made: list[Path] = []

    class _Recorded(tempfile.TemporaryDirectory):
        def __init__(self, *args, **kwargs):
            made.append(Path(kwargs["dir"]).resolve())
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(snapshot_scratch, "staging_dir", _visible_staging)
    monkeypatch.setattr(snapshot_scratch, "tempfile", SimpleNamespace(TemporaryDirectory=_Recorded))
    result = _sdk(homes).snapshot()
    assert made, "the snapshot staged nothing"
    assert all(m.is_relative_to(masked) for m in made), made
    assert not (data / "staging").exists()
    assert not masked.exists() or list(masked.iterdir()) == [], "the build was removed"
    exports = homes["app"] / out.EXPORTS_DIR
    for path in data.rglob("*"):
        if path.is_file() and not path.resolve().is_relative_to(exports.resolve()):
            assert (
                path == data / "workspace" / "note.md" or SECRET.encode() not in path.read_bytes()
            )
    assert all(SECRET.encode() not in body for body in _members(result["path"]).values())


@_PINNED_WALK
def test_app_snapshot_omits_session_favorites_from_both_config_files(
    granted, homes, monkeypatch
) -> None:
    from kiro_crew import snapshot

    data = homes["data"]
    monkeypatch.setattr(snapshot, "_mc_dir", lambda: data)
    config = {
        "dashboard": {
            "theme_color": "emerald",
            "session_favorites": [{"label": "Content-Length: review", "model": "m-small"}],
        },
        "note": SECRET,
    }
    leaves = ("config.json", "config.local.json")
    for leaf in leaves:
        (data / leaf).write_text(json.dumps(config), encoding="utf-8-sig")

    files = _members(_sdk(homes).snapshot()["path"])
    for leaf in leaves:
        exported = next(raw for name, raw in files.items() if name.endswith("/" + leaf))
        assert json.loads(exported)["dashboard"] == {"theme_color": "emerald"}
        assert SECRET.encode() not in exported
        assert json.loads((data / leaf).read_bytes()) == config


@_PINNED_WALK
@pytest.mark.parametrize("marker", ["Content-Length: review", "startxref"])
@pytest.mark.parametrize(
    "kept, dropped", [("config.json", "config.local.json"), ("config.local.json", "config.json")]
)
def test_app_snapshot_keeps_extent_text_when_only_favorites_are_removed(
    granted, homes, monkeypatch, marker, kept, dropped
) -> None:
    from kiro_crew import snapshot

    data = homes["data"]
    monkeypatch.setattr(snapshot, "_mc_dir", lambda: data)
    dashboard = {"user_role_other": marker, "session_favorites": [{"model": "m-small"}]}
    (data / kept).write_text(json.dumps({"dashboard": dashboard}), encoding="utf-8")
    with_secret = {"dashboard": dashboard, "note": SECRET}
    (data / dropped).write_text(json.dumps(with_secret), encoding="utf-8")

    files = {Path(name).name: raw for name, raw in _members(_sdk(homes).snapshot()["path"]).items()}
    assert json.loads(files[kept]) == {"dashboard": {"user_role_other": marker}}
    assert json.loads(files["MANIFEST.json"])["redaction"]["replacements"][kept] == 1
    assert dropped not in files
    assert all(SECRET.encode() not in raw for raw in files.values())


@_PINNED_WALK
@pytest.mark.parametrize(
    "source",
    [
        '{"dashboard":{"session_favorites":[{"label":"discarded","model":"m-small"}]},'
        '"dashboard":{"theme_color":"blue"}}',
        '{"dashboard":{"theme_color":"discarded","theme_color":"blue"}}',
    ],
    ids=["repeated-dashboard", "repeated-nested-key"],
)
def test_app_snapshot_keeps_effective_config_with_duplicate_keys(
    granted, homes, monkeypatch, source
) -> None:
    from kiro_crew import snapshot

    data = homes["data"]
    monkeypatch.setattr(snapshot, "_mc_dir", lambda: data)
    (data / "config.json").write_text(source, encoding="utf-8")
    untouched = b'\xef\xbb\xbf{\r\n  "dashboard" : { "theme_color" : "green" }\r\n}\r\n'
    (data / "config.local.json").write_bytes(untouched)

    files = {Path(name).name: raw for name, raw in _members(_sdk(homes).snapshot()["path"]).items()}
    assert json.loads(files["config.json"]) == {"dashboard": {"theme_color": "blue"}}
    assert b"discarded" not in files["config.json"]
    assert b"session_favorites" not in files["config.json"]
    assert files["config.local.json"] == untouched


@_PINNED_WALK
def test_a_snapshot_export_carries_no_apps_data_folder(granted, rows, homes, monkeypatch) -> None:
    """No app's data folder rides in an app's snapshot, so a second export still works."""
    from kiro_crew import snapshot

    data = homes["data"]
    other = data / "apps" / "other-app" / "data"
    other.mkdir(parents=True)
    (other / "notes.txt").write_text("another app's own notes\n", encoding="utf-8")
    monkeypatch.setattr(snapshot, "_mc_dir", lambda: data)
    first = _sdk(homes).snapshot()
    # The first export now sits in this app's own data folder, as a gzip file.
    second = _sdk(homes).snapshot()
    for result in (first, second):
        names = list(_members(result["path"]))
        assert names and not [n for n in names if "/apps/" in n], names


def test_an_export_whose_staging_cannot_be_made_still_writes_its_row(
    granted, rows, homes, monkeypatch
) -> None:
    """Every admitted export writes one row, even one that fails before it builds."""
    from kiro_crew.deploy import transfer_staging

    def _no_staging(prefix):
        raise PermissionError("staging root")

    monkeypatch.setattr(transfer_staging, "pinned_staging", _no_staging)
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: True)
    for call in (_sdk(homes).snapshot, _sdk(homes).sessions):
        rows.clear()
        with pytest.raises(PermissionError):
            call()
        assert len(rows) == 1, rows
        assert rows[0]["outcome"] == "error" and rows[0]["error"] == "PermissionError"
    assert _exports(homes) == []


def test_the_upload_switch_still_decides_the_cli_upload(monkeypatch, tmp_path) -> None:
    """The CLI's off-host copy keeps its switch; only the app's export ignores it."""
    from kiro_crew import snapshot, snapshot_redact

    calls: list[Path] = []
    monkeypatch.setattr(
        snapshot, "redacted_bundle_copy", lambda o, w, **_k: calls.append(o) or (o, None)
    )
    monkeypatch.setattr(snapshot_redact, "outbound_redaction_enabled", lambda: False)
    assert snapshot._redacted_upload_copy(tmp_path / "b.tar.gz", tmp_path) is None
    monkeypatch.setattr(snapshot_redact, "outbound_redaction_enabled", lambda: True)
    assert snapshot._redacted_upload_copy(tmp_path / "b.tar.gz", tmp_path) is not None
    assert calls == [tmp_path / "b.tar.gz"]


# ── the sessions ────────────────────────────────────────────────────────────


@_PINNED_WALK
def test_the_sessions_walk_redacts_and_follows_no_link(granted, homes, tmp_path) -> None:
    sessions = homes["data"] / "sessions"
    (sessions / "s1").mkdir()
    (sessions / "s1" / "a.jsonl").write_text(json.dumps({"text": f"key {SECRET}"}) + "\n")
    (sessions / "b.txt").write_text("plain notes\n")
    (sessions / "c.bin").write_bytes(b"\xff\xfe\x00binary")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside-bytes\n")
    (sessions / "link.txt").symlink_to(outside)
    os.link(outside, sessions / "hard.txt")
    (sessions / "dirlink").symlink_to(tmp_path, target_is_directory=True)
    (homes["cli"] / "x.json").write_text(f'{{"t": "{SECRET}"}}')
    # What this gateway is running now is no part of a copy, nor counted as left out.
    (sessions / ".turn-state").mkdir()
    (sessions / ".turn-state" / "a.json").write_text("{}")

    result = _sdk(homes).sessions()
    members = _members(result["path"])
    assert sorted(members) == ["crew/b.txt", "crew/s1/a.jsonl"]
    assert SECRET not in members["crew/s1/a.jsonl"].decode()
    assert members["crew/b.txt"] == b"plain notes\n"
    assert result["files"] == 2 and result["leftOut"] == 4
    assert all(b"outside-bytes" not in body for body in members.values())

    with_cli = _members(_sdk(homes).sessions(cli=True)["path"])
    assert "cli/x.json" in with_cli and SECRET not in with_cli["cli/x.json"].decode()
    assert len(_exports(homes)) == 2


@_PINNED_WALK
def test_a_member_name_the_redactor_would_change_is_left_out(granted, homes) -> None:
    (homes["data"] / "sessions" / f"{SECRET}.txt").write_text("x\n")
    (homes["data"] / "sessions" / "kept.txt").write_text("y\n")
    result = _sdk(homes).sessions()
    assert sorted(_members(result["path"])) == ["crew/kept.txt"]
    assert result["leftOut"] == 1


@_PINNED_WALK
def test_a_sessions_folder_that_cannot_be_opened_is_counted_left_out(
    granted, homes, monkeypatch
) -> None:
    """The app learns something is missing: an unreadable crew tree is never a silent gap."""
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    (homes["cli"] / "x.json").write_text("{}")
    crew = str(homes["data"] / "sessions")
    real_open = os.open

    def _denied(path, *args, **kwargs):
        if path == crew:
            raise PermissionError(13, "Permission denied", path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", _denied)
    # The stand-in keeps ``dir_fd``, so core's walk probe still counts it as that open.
    monkeypatch.setattr(os, "supports_dir_fd", {*os.supports_dir_fd, _denied})
    result = _sdk(homes).sessions(cli=True)
    assert sorted(_members(result["path"])) == ["cli/x.json"]
    assert result["leftOut"] == 1


@_PINNED_WALK
def test_a_folder_that_cannot_be_listed_is_counted_left_out(granted, homes, monkeypatch) -> None:
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    (homes["cli"] / "x.json").write_text("{}")
    real_listdir = os.listdir
    refused: list[int] = []

    def _unlistable(target=None):
        if isinstance(target, int) and not refused:
            refused.append(target)
            raise PermissionError(13, "Permission denied")
        return real_listdir(target)

    monkeypatch.setattr(os, "listdir", _unlistable)
    # The stand-in still lists a descriptor, so core's walk probe still counts it as that list.
    monkeypatch.setattr(os, "supports_fd", {*os.supports_fd, _unlistable})
    result = _sdk(homes).sessions(cli=True)
    assert sorted(_members(result["path"])) == ["cli/x.json"]
    assert result["leftOut"] == 1 and refused


@_PINNED_WALK
def test_a_file_that_grows_past_the_bound_while_read_is_left_out(
    granted, homes, monkeypatch
) -> None:
    """Inspected under the bound, read past it: the cut-off prefix is never archived."""
    import stat as _stat

    monkeypatch.setattr(ex, "MAX_FILE_BYTES", 8)
    (homes["data"] / "sessions" / "growing.jsonl").write_text('{"t": "' + "x" * 32 + '"}\n')
    (homes["data"] / "sessions" / "small.jsonl").write_text("{}\n")
    real_fstat = os.fstat

    def _inspected_small(fd):
        st = real_fstat(fd)
        if _stat.S_ISREG(st.st_mode) and st.st_size > 8:
            fields = list(st[:10])
            fields[6] = 4
            return os.stat_result(fields)
        return st

    monkeypatch.setattr(os, "fstat", _inspected_small)
    result = _sdk(homes).sessions()
    assert sorted(_members(result["path"])) == ["crew/small.jsonl"]
    assert result["leftOut"] == 1


@_PINNED_WALK
def test_a_symlinked_home_still_exports_its_sessions(granted, homes, tmp_path, monkeypatch) -> None:
    """The operator's own link on the way to the data home is followed, as the built-in did."""
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    alias = tmp_path / "alias-home"
    alias.symlink_to(homes["data"], target_is_directory=True)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: alias)
    assert _sdk(homes).sessions()["files"] == 1


@_PINNED_WALK
def test_a_link_at_the_sessions_folder_adds_nothing(granted, rows, homes, tmp_path) -> None:
    sessions = homes["data"] / "sessions"
    sessions.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.jsonl").write_text("{}\n")
    sessions.symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions()
    assert raised.value.reason == ex.NOTHING_TO_EXPORT


@_PINNED_WALK
def test_a_sessions_build_that_raises_hands_over_nothing(granted, rows, homes, monkeypatch) -> None:
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")

    def _boom(*_a, **_k):
        raise RuntimeError("redactor failed")

    monkeypatch.setattr("kiro_crew.security.redact", _boom)
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions()
    assert raised.value.reason == ex.BUILD_FAILED
    _refused(rows, ex.BUILD_FAILED)
    assert _exports(homes) == []


def test_an_empty_sessions_folder_exports_nothing(granted, rows, homes, monkeypatch) -> None:
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: True)
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions()
    assert raised.value.reason == ex.NOTHING_TO_EXPORT
    assert _exports(homes) == []


def test_a_host_without_o_nofollow_refuses_the_sessions_export(
    granted, rows, homes, monkeypatch
) -> None:
    """Core's probe counts ``O_NOFOLLOW`` as part of the walk, so a host without it refuses."""
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions()
    assert raised.value.reason == ex.UNSUPPORTED_PLATFORM
    _refused(rows, ex.UNSUPPORTED_PLATFORM)
    assert len(rows) == 1 and _exports(homes) == []


def test_a_platform_without_the_pinned_walk_refuses(granted, rows, homes, monkeypatch) -> None:
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions()
    assert raised.value.reason == ex.UNSUPPORTED_PLATFORM
    _refused(rows, ex.UNSUPPORTED_PLATFORM)


# ── the chat pictures ───────────────────────────────────────────────────────

#: A picture's bytes: PNG's signature, then bytes that are not UTF-8, so no text walk reads it.
PNG = b"\x89PNG\r\n\x1a\n\x00\xff" + bytes(range(256))
#: A picture that is text, holding a credential: redacted like a transcript.
SVG = f'<svg xmlns="http://www.w3.org/2000/svg"><desc>{SECRET}</desc></svg>'.encode()


def _session(
    homes: dict[str, Path], stem: str, pictures: dict[str, bytes], *, mode: str | None = None
) -> Path:
    """A transcript with a metadata header and its pictures folder, as the chat lays them out."""
    sessions = homes["data"] / "sessions"
    header: dict[str, Any] = {"_type": "metadata"}
    if mode is not None:
        header["memory_mode"] = mode
    row = {"role": "user", "content": f"![shot](picture) key {SECRET}"}
    (sessions / f"{stem}.jsonl").write_text(json.dumps(header) + "\n" + json.dumps(row) + "\n")
    folder = sessions / f"{stem}.attachments"
    folder.mkdir()
    for name, body in pictures.items():
        (folder / name).write_bytes(body)
    return folder


_PICTURES = {"0123456789abcdef-shot.png": PNG, "fedcba9876543210-chart.svg": SVG}


@_PINNED_WALK
def test_the_granted_export_carries_the_pictures_byte_for_byte(granted, rows, homes) -> None:
    _session(homes, "s1", _PICTURES)
    result = _sdk(homes).sessions(attachments=True)
    members = _members(result["path"])
    assert members["crew/s1.attachments/0123456789abcdef-shot.png"] == PNG
    assert SECRET.encode() not in members["crew/s1.attachments/fedcba9876543210-chart.svg"]
    assert SECRET.encode() not in members["crew/s1.jsonl"], "the transcript is still redacted"
    assert result["attachments"] == 2 and result["files"] == 3 and result["leftOut"] == 0
    assert rows[-1]["outcome"] == "allowed" and "attachments=2" in rows[-1]["resources"]


@_PINNED_WALK
def test_a_picture_that_is_text_is_redacted_like_a_transcript(granted, homes) -> None:
    """A picture's type is its name, not its format, so a file that reads as text is redacted.

    An SVG is XML, and a ``.png`` can hold plain text: each carries the credential only as
    the text pass leaves it. Bytes that are not UTF-8 and open as a PNG are an image,
    carried as they are.
    """
    note = f"plain text under a picture's name {SECRET}".encode()
    _session(
        homes,
        "s1",
        {
            "fedcba9876543210-chart.svg": SVG,
            "0123456789abcdef-note.png": note,
            "1111111111111111-shot.png": PNG,
        },
    )
    result = _sdk(homes).sessions(attachments=True)
    members = _members(result["path"])
    svg = members["crew/s1.attachments/fedcba9876543210-chart.svg"]
    assert svg.startswith(b"<svg ") and SECRET.encode() not in svg
    text = members["crew/s1.attachments/0123456789abcdef-note.png"]
    assert text.startswith(b"plain text under a picture's name ") and SECRET.encode() not in text
    assert members["crew/s1.attachments/1111111111111111-shot.png"] == PNG
    with pytest.raises(UnicodeDecodeError):
        PNG.decode("utf-8")
    assert SECRET.encode() not in gzip.decompress(Path(result["path"]).read_bytes())
    assert result["attachments"] == 3 and result["leftOut"] == 0


#: Bytes that are not UTF-8, so only a format's own opening bytes let a picture go as it is.
_NOT_UTF8 = b"\x00\xff\xfe" + bytes(range(256))
#: A picture in each raster format the chat stores, each opening with that format's signature.
_RASTERS = {
    "0000000000000000-a.png": PNG,
    "1111111111111111-b.jpg": b"\xff\xd8\xff\xe0" + _NOT_UTF8,
    "2222222222222222-c.gif": b"GIF87a" + _NOT_UTF8,
    "3333333333333333-d.gif": b"GIF89a" + _NOT_UTF8,
    "4444444444444444-e.webp": b"RIFF\x24\x01\x00\x00WEBPVP8 " + _NOT_UTF8,
    "5555555555555555-f.bmp": b"BM\x36\x01\x00\x00" + _NOT_UTF8,
    # A tiny GIF of bytes below 0x80 is valid UTF-8 around its NULs, and still a picture.
    "6666666666666666-g.gif": b"GIF89a\x01\x00\x01\x00\x00\x00\x00;\x00",
}


@_PINNED_WALK
def test_each_raster_format_the_chat_stores_goes_byte_for_byte(granted, homes) -> None:
    _session(homes, "s1", _RASTERS)
    result = _sdk(homes).sessions(attachments=True)
    members = _members(result["path"])
    for name, body in _RASTERS.items():
        assert members[f"crew/s1.attachments/{name}"] == body, name
    assert result["attachments"] == len(_RASTERS) and result["leftOut"] == 0


@_PINNED_WALK
def test_bytes_that_are_not_an_image_are_left_out_and_counted(granted, homes) -> None:
    """UTF-16 text, with a byte order mark or none, and bytes of no image format stay out.

    The redactor reads UTF-8 alone, so carrying them would carry the credential they hold.
    """
    note = f"plain text under a picture's name {SECRET}"
    _session(
        homes,
        "s1",
        {
            "0000000000000000-a.svg": SVG.decode().encode("utf-16"),
            "1111111111111111-b.png": note.encode("utf-16-le"),
            "2222222222222222-c.png": b"\xfe\xed\xfa\xce" + SECRET.encode() + b"\xff",
            "3333333333333333-d.png": PNG,
        },
    )
    result = _sdk(homes).sessions(attachments=True)
    carried = sorted(n for n in _members(result["path"]) if ".attachments/" in n)
    assert carried == ["crew/s1.attachments/3333333333333333-d.png"]
    assert result["attachments"] == 1 and result["leftOut"] == 3
    archive = gzip.decompress(Path(result["path"]).read_bytes())
    for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
        assert SECRET.encode(encoding) not in archive, encoding


@_PINNED_WALK
@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_wide_text_is_left_out_by_every_reader(granted, homes, encoding) -> None:
    """UTF-16 text with no byte order mark is left out and counted by every reader.

    It decodes as UTF-8 around its NULs, yet no redactor reads a credential spread across
    them: the chat sessions walk, kiro-cli's session files and the pictures each leave it
    out, while UTF-8 text beside it is still redacted and carried.
    """
    note = f"notes {SECRET}\n"
    wide = note.encode(encoding)
    assert "\x00" in wide.decode("utf-8"), "a UTF-8 decode lets it through"
    sessions = homes["data"] / "sessions"
    (sessions / "wide.txt").write_bytes(wide)
    (sessions / "plain.txt").write_text(note)
    (homes["cli"] / "wide.json").write_bytes(wide)
    (homes["cli"] / "plain.json").write_text(note)
    _session(homes, "s1", {"0000000000000000-a.png": wide, "1111111111111111-b.png": PNG})

    result = _sdk(homes).sessions(cli=True, attachments=True)
    members = _members(result["path"])
    assert sorted(members) == [
        "cli/plain.json",
        "crew/plain.txt",
        "crew/s1.attachments/1111111111111111-b.png",
        "crew/s1.jsonl",
    ]
    for name in ("crew/plain.txt", "cli/plain.json"):
        assert members[name].startswith(b"notes ") and SECRET.encode() not in members[name]
    assert result["files"] == 4 and result["attachments"] == 1 and result["leftOut"] == 3
    archive = gzip.decompress(Path(result["path"]).read_bytes())
    for spelling in ("utf-8", "utf-16-le", "utf-16-be"):
        assert SECRET.encode(spelling) not in archive, spelling


@_PINNED_WALK
@pytest.mark.parametrize("opening", [b"BM", b"GIF89a"])
@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_the_session_walks_leave_out_any_file_holding_a_nul(
    granted, homes, opening, encoding
) -> None:
    """The ``crew/`` and ``cli/`` walks never carry an image, so a raster opening exempts nothing.

    UTF-16 text behind a BMP or GIF signature still decodes as UTF-8 around its NULs, and is
    still text no redactor reads: both walks leave it out and count it.
    """
    body = opening + f"notes {SECRET}\n".encode(encoding)
    assert "\x00" in body.decode("utf-8"), "a UTF-8 decode lets it through"
    sessions = homes["data"] / "sessions"
    (sessions / "wide.txt").write_bytes(body)
    (sessions / "plain.txt").write_text("plain notes\n")
    (homes["cli"] / "wide.json").write_bytes(body)
    (homes["cli"] / "plain.json").write_text("plain notes\n")

    result = _sdk(homes).sessions(cli=True)
    assert sorted(_members(result["path"])) == ["cli/plain.json", "crew/plain.txt"]
    assert result["files"] == 2 and result["leftOut"] == 2
    archive = gzip.decompress(Path(result["path"]).read_bytes())
    for spelling in ("utf-8", "utf-16-le", "utf-16-be"):
        assert SECRET.encode(spelling) not in archive, spelling


def _bmp24(pixels: bytes) -> bytes:
    """A one-row, 24-bit BMP of *pixels* (three bytes each), its header bytes all below 0x80."""
    row = pixels + b"\x00" * (-len(pixels) % 4)
    header = b"BM" + struct.pack("<IHHI", 54 + len(row), 0, 0, 54)
    info = struct.pack("<IiiHHIIiiII", 40, len(pixels) // 3, 1, 1, 24, 0, len(row), 0, 0, 0, 0)
    return header + info + row


@_PINNED_WALK
def test_a_picture_whose_bytes_read_as_text_goes_whole_or_not_at_all(granted, homes) -> None:
    """A raster image that also decodes as UTF-8 is never cut short by the redactor.

    It goes as it is when the redactor would change nothing in it, and is left out when it
    would, so a credential its bytes spell never travels and no picture arrives truncated.
    Text that opens with BMP's ``BM`` is such a file too.
    """
    from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime

    clean = _bmp24(b"\x10\x20\x30" * 14)
    spelled = _bmp24(SECRET.encode() + b"\x01" * (-len(SECRET) % 3))
    for bmp in (clean, spelled):
        assert sniff_raster_mime(bmp[:SNIFF_BYTES]) == "image/bmp" and bmp.decode("utf-8")
    _session(
        homes,
        "s1",
        {
            "0000000000000000-a.bmp": clean,
            "1111111111111111-b.bmp": spelled,
            "2222222222222222-c.bmp": f"BM opens this note {SECRET}".encode(),
        },
    )
    result = _sdk(homes).sessions(attachments=True)
    members = _members(result["path"])
    carried = sorted(n for n in members if ".attachments/" in n)
    assert carried == ["crew/s1.attachments/0000000000000000-a.bmp"]
    assert members[carried[0]] == clean
    assert result["attachments"] == 1 and result["leftOut"] == 2
    assert SECRET.encode() not in gzip.decompress(Path(result["path"]).read_bytes())


@_PINNED_WALK
def test_pictures_not_asked_for_are_left_out_and_counted(granted, homes) -> None:
    """Without ``attachments=True`` no entry of a pictures folder is archived, text or not."""
    folder = _session(homes, "s1", _PICTURES)
    (folder / "nested").mkdir()
    result = _sdk(homes).sessions()
    assert sorted(_members(result["path"])) == ["crew/s1.jsonl"]
    assert result["attachments"] == 0 and result["leftOut"] == 3


@_PINNED_WALK
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"entries": ["export.sessions"]}, grants.NOT_DECLARED),
        ({"approved": {"export.sessions"}}, grants.NOT_APPROVED),
    ],
)
def test_asking_for_the_pictures_needs_their_own_entry(
    granted, rows, homes, change, reason
) -> None:
    """``export.sessions`` alone never implies the pictures; the refusal writes nothing."""
    _session(homes, "s1", _PICTURES)
    granted.update(change)
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions(attachments=True)
    assert raised.value.reason == reason
    _refused(rows, reason)
    assert len(rows) == 1 and rows[0]["resources"] == "entry=export.sessions.attachments"
    assert _exports(homes) == []
    rows.clear()
    assert _sdk(homes).sessions()["attachments"] == 0
    assert rows[-1]["outcome"] == "allowed"


@_PINNED_WALK
@pytest.mark.parametrize("value", [None, 0, ""])
def test_no_value_an_app_passes_reads_the_pictures_as_text(granted, homes, value) -> None:
    """A falsy *attachments* is not asking, so the pictures folder stays out, not walked.

    The grant check and the walk read the same value the same way: nothing an app passes
    skips the entry's check and still reaches the pictures, of a private chat or not.
    """
    _session(homes, "s1", _PICTURES)
    _session(homes, "p1", _PICTURES, mode="incognito")
    granted["entries"] = ["export.sessions"]
    result = _sdk(homes).sessions(attachments=value)
    assert not [n for n in _members(result["path"]) if ".attachments/" in n]
    assert result["attachments"] == 0 and result["leftOut"] == 4


def test_asking_for_the_pictures_while_disabled_is_refused(granted, rows, homes) -> None:
    granted["enabled"] = False
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions(attachments=True)
    assert raised.value.reason == grants.NOT_ENABLED
    _refused(rows, grants.NOT_ENABLED)
    assert len(rows) == 1 and _exports(homes) == []


def test_an_update_that_adds_the_pictures_holds_them_for_the_owner(granted, rows) -> None:
    granted["approved"] = {"export.sessions"}
    manifest = {"permissions": {"hostData": ["export.sessions", "export.sessions.attachments"]}}
    assert grants.host_data_grant_row(APP, manifest) == {
        "hostDataGrant": {
            "approved": ["export.sessions"],
            "staged": ["export.sessions.attachments"],
        }
    }
    assert grants.grant_refusal(APP, grants.EXPORT_SESSIONS_ATTACHMENTS) == grants.NOT_APPROVED
    granted["approved"] = {"export.sessions", "export.sessions.attachments"}
    assert grants.grant_refusal(APP, grants.EXPORT_SESSIONS_ATTACHMENTS) == ""


def test_the_pictures_entry_is_declared_only_beside_the_sessions_entry() -> None:
    (error,) = grants.host_data_errors(["export.sessions.attachments"])
    assert "'export.sessions.attachments' needs 'export.sessions'" in error
    assert grants.host_data_errors(["export.sessions", "export.sessions.attachments"]) == []
    assert grants.declared_host_data(["export.sessions.attachments", "export.sessions"]) == [
        "export.sessions",
        "export.sessions.attachments",
    ]


@_PINNED_WALK
@pytest.mark.parametrize("mode", ["incognito", "temporary", "Incognito", "unknown-mode"])
def test_a_private_sessions_pictures_stay_out(granted, homes, mode) -> None:
    """The verdict the person's own export applies: only a persistent chat's pictures go."""
    _session(homes, "private", _PICTURES, mode=mode)
    _session(homes, "kept", {"0123456789abcdef-shot.png": PNG})
    result = _sdk(homes).sessions(attachments=True)
    members = _members(result["path"])
    assert not any(n.startswith("crew/private.attachments/") for n in members)
    assert members["crew/kept.attachments/0123456789abcdef-shot.png"] == PNG
    assert result["attachments"] == 1 and result["leftOut"] == 2


@_PINNED_WALK
def test_pictures_go_only_with_a_transcript_the_same_call_archived(granted, homes) -> None:
    """A folder with no transcript, or one whose transcript was left out, carries nothing."""
    sessions = homes["data"] / "sessions"
    _session(homes, "kept", {"0123456789abcdef-shot.png": PNG})
    orphan = sessions / "gone.attachments"
    orphan.mkdir()
    (orphan / "0123456789abcdef-shot.png").write_bytes(PNG)
    # A hard-linked transcript is left out by the text walk, and so are its pictures.
    _session(homes, "linked", {"0123456789abcdef-shot.png": PNG})
    os.link(sessions / "linked.jsonl", homes["data"] / "linked-copy.jsonl")
    result = _sdk(homes).sessions(attachments=True)
    members = _members(result["path"])
    assert sorted(n for n in members if ".attachments/" in n) == [
        "crew/kept.attachments/0123456789abcdef-shot.png"
    ]
    assert "crew/linked.jsonl" not in members
    assert result["attachments"] == 1 and result["leftOut"] == 3


@_PINNED_WALK
def test_a_link_or_hard_link_among_the_pictures_is_left_out_and_counted(
    granted, homes, tmp_path
) -> None:
    folder = _session(homes, "s1", {"0123456789abcdef-shot.png": PNG})
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside-bytes")
    (folder / "1111111111111111-link.png").symlink_to(outside)
    os.link(outside, folder / "2222222222222222-hard.png")
    (folder / "3333333333333333-dir.png").symlink_to(tmp_path, target_is_directory=True)
    result = _sdk(homes).sessions(attachments=True)
    members = _members(result["path"])
    assert sorted(n for n in members if ".attachments/" in n) == [
        "crew/s1.attachments/0123456789abcdef-shot.png"
    ]
    assert all(b"outside-bytes" not in body for body in members.values())
    assert result["attachments"] == 1 and result["leftOut"] == 3


@_PINNED_WALK
def test_a_linked_pictures_folder_carries_nothing(granted, homes, tmp_path) -> None:
    sessions = homes["data"] / "sessions"
    _session(homes, "s1", {})
    (sessions / "s1.attachments").rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "0123456789abcdef-shot.png").write_bytes(PNG)
    (sessions / "s1.attachments").symlink_to(elsewhere, target_is_directory=True)
    result = _sdk(homes).sessions(attachments=True)
    assert sorted(_members(result["path"])) == ["crew/s1.jsonl"]
    assert result["attachments"] == 0 and result["leftOut"] == 1


@_PINNED_WALK
def test_only_the_folders_own_pictures_inside_both_bounds_are_carried(
    granted, homes, monkeypatch
) -> None:
    """A file of another type, a subfolder, and a picture past either bound stay out."""
    from kiro_crew import chat_attachments

    monkeypatch.setattr(chat_attachments, "MAX_ATTACHMENT_BYTES", 300)
    monkeypatch.setattr(ex, "MAX_ATTACHMENTS_BYTES", 2 * len(PNG) + 10)
    folder = _session(
        homes,
        "s1",
        {
            "0000000000000000-a.png": PNG,
            "1111111111111111-b.PNG": PNG,
            "2222222222222222-c.png": PNG,
            "3333333333333333-big.png": b"\x00" * 301,
            "notes.txt": b"not a picture",
        },
    )
    (folder / "4444444444444444-sub.png").mkdir()
    result = _sdk(homes).sessions(attachments=True)
    carried = sorted(n for n in _members(result["path"]) if ".attachments/" in n)
    assert carried == [
        "crew/s1.attachments/0000000000000000-a.png",
        "crew/s1.attachments/1111111111111111-b.PNG",
    ]
    assert result["attachments"] == 2 and result["leftOut"] == 4


@_PINNED_WALK
def test_a_picture_that_grows_past_the_bound_while_read_is_left_out(
    granted, homes, monkeypatch
) -> None:
    import stat as _stat

    from kiro_crew import chat_attachments

    monkeypatch.setattr(chat_attachments, "MAX_ATTACHMENT_BYTES", 300)
    _session(homes, "s1", {"0000000000000000-a.png": b"\x00" * 400})
    real_fstat = os.fstat

    def _inspected_small(fd):
        st = real_fstat(fd)
        if _stat.S_ISREG(st.st_mode) and st.st_size == 400:
            fields = list(st[:10])
            fields[6] = 4
            return os.stat_result(fields)
        return st

    monkeypatch.setattr(os, "fstat", _inspected_small)
    result = _sdk(homes).sessions(attachments=True)
    assert sorted(_members(result["path"])) == ["crew/s1.jsonl"]
    assert result["attachments"] == 0 and result["leftOut"] == 1


def test_the_archive_bound_holds_four_sessions_at_the_chats_ceiling() -> None:
    from kiro_crew import chat_attachments

    assert ex.MAX_ATTACHMENTS_BYTES >= 4 * chat_attachments.MAX_ATTACHMENT_BYTES_PER_SESSION


# ── the conversation store ──────────────────────────────────────────────────


# ── the credential pass every app text takes ────────────────────────────────

#: A credential only a companion policy knows: the baseline redactor leaves it alone.
COMPANION = "CORPKEY-ALPHA-BRAVO-7731"


@pytest.fixture()
def companion(monkeypatch) -> dict[str, Any]:
    """A loaded companion policy that also masks :data:`COMPANION`; switchable to fail."""
    import re

    import kiro_crew.platform as crew_platform
    from kiro_crew import security
    from kiro_crew.platform.context import PlatformCompositionError

    state: dict[str, Any] = {"broken": False}
    pattern = re.compile(r"CORPKEY-[A-Z]+-[A-Z]+-[0-9]{4}")

    def _composed(text: str) -> str:
        if state["broken"]:
            raise PlatformCompositionError("the host's credential policy did not compose")
        return pattern.sub("[REDACTED:corp]", security.redact(text))

    monkeypatch.setattr(crew_platform, "redact_via_context", _composed)
    assert security.redact(COMPANION) == COMPANION, "the baseline alone misses it"
    return state


@_PINNED_WALK
def test_a_companion_only_credential_is_masked_in_the_sessions_export(
    granted, homes, companion
) -> None:
    (homes["data"] / "sessions" / "a.jsonl").write_text(f"ref {COMPANION}\n")
    (homes["cli"] / "x.json").write_text(f'{{"t": "{COMPANION}"}}')
    members = _members(_sdk(homes).sessions(cli=True)["path"])
    assert sorted(members) == ["cli/x.json", "crew/a.jsonl"]
    assert all(COMPANION.encode() not in body for body in members.values())
    assert b"[REDACTED:corp]" in members["crew/a.jsonl"]


@_PINNED_WALK
def test_a_member_name_only_the_companion_recognizes_is_left_out(granted, homes, companion) -> None:
    (homes["data"] / "sessions" / f"{COMPANION}.jsonl").write_text("{}\n")
    (homes["data"] / "sessions" / "b.jsonl").write_text("{}\n")
    result = _sdk(homes).sessions()
    assert sorted(_members(result["path"])) == ["crew/b.jsonl"] and result["leftOut"] == 1


@_PINNED_WALK
def test_a_companion_only_credential_is_masked_in_the_conversation_tables(
    granted, homes, store, companion, tmp_path
) -> None:
    with sqlite3.connect(store["db"]) as c:
        c.execute("UPDATE conversations_v2 SET value = ?", (f"said {COMPANION}",))
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    members = _members(_sdk(homes).sessions(conversations=True)["path"])
    copy = tmp_path / "copy.sqlite3"
    copy.write_bytes(members[conv.DB_ARCNAME])
    with sqlite3.connect(copy) as c:
        (value,) = c.execute("SELECT value FROM conversations_v2").fetchone()
    assert COMPANION not in value and "[REDACTED:corp]" in value


@_PINNED_WALK
def test_a_companion_only_credential_is_masked_in_the_snapshot_export(
    granted, rows, homes, companion, monkeypatch
) -> None:
    """The real snapshot and its egress pass, with the app's credential policy on top."""
    from kiro_crew import snapshot

    data = homes["data"]
    (data / "workspace").mkdir()
    (data / "workspace" / "note.md").write_text(f"ticket {COMPANION}\n", encoding="utf-8")
    monkeypatch.setattr(snapshot, "_mc_dir", lambda: data)
    result = _sdk(homes).snapshot()
    members = _members(result["path"])
    assert all(COMPANION.encode() not in body for body in members.values())
    assert any(b"[REDACTED:corp]" in body for body in members.values())


@_PINNED_WALK
def test_a_credential_policy_that_cannot_compose_exports_nothing(
    granted, rows, homes, store, companion, monkeypatch
) -> None:
    """Fail closed on every sink: no copy, and no unmasked text, leaves for the app."""
    from kiro_crew import snapshot

    data = homes["data"]
    (data / "sessions" / "a.jsonl").write_text(f"ref {COMPANION}\n")
    (data / "workspace").mkdir()
    (data / "workspace" / "note.md").write_text("notes\n", encoding="utf-8")
    monkeypatch.setattr(snapshot, "_mc_dir", lambda: data)
    companion["broken"] = True
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).sessions(conversations=True)
    assert raised.value.reason == ex.BUILD_FAILED
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).snapshot()
    assert raised.value.reason == ex.REDACTION_FAILED
    assert _exports(homes) == []


def test_a_refusal_message_is_masked_for_the_app(
    granted, rows, homes, bundle, companion, monkeypatch
) -> None:
    from kiro_crew import snapshot

    def _fail(outfile, workdir, **_kwargs):
        raise snapshot.RedactionFailed(f"1 file(s) are not text: notes-{COMPANION}.bin")

    monkeypatch.setattr(snapshot, "redacted_bundle_copy", _fail)
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).snapshot()
    assert raised.value.reason == ex.REDACTION_FAILED
    assert COMPANION not in str(raised.value) and "notes-" in str(raised.value)
    companion["broken"] = True
    with pytest.raises(grants.HostDataRefused) as raised:
        _sdk(homes).snapshot()
    assert COMPANION not in str(raised.value), "an unmaskable message is left out"


@pytest.fixture()
def store(tmp_path, monkeypatch) -> dict[str, Any]:
    """A kiro-cli store at the one fixed candidate, with a token table beside the chats."""
    db = tmp_path / "kiro-cli" / "data.sqlite3"
    db.parent.mkdir()
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE conversations_v2 (key TEXT, conversation_id TEXT, value TEXT)")
        c.execute("INSERT INTO conversations_v2 VALUES ('k', 'c1', ?)", (f"said {SECRET}",))
        c.execute("CREATE TABLE auth_kv (key TEXT, value TEXT)")
        c.execute("INSERT INTO auth_kv VALUES ('token', 'live-bearer-token')")
    state: dict[str, Any] = {"db": db, "relocated": False, "audits": [], "audit_ok": True}

    def _candidates(platform, home, environ):
        if environ and state["relocated"]:
            return (tmp_path / "elsewhere" / "data.sqlite3",)
        return (state["db"],)

    def _audit(read_id, outcome):
        state["audits"].append((read_id, outcome))
        return state["audit_ok"]

    monkeypatch.setattr("kiro_crew.identity_stores.state_db_candidates", _candidates)
    monkeypatch.setattr("kiro_crew.hooks.emit_internal_read_audit", _audit)
    return state


@_PINNED_WALK
def test_the_conversation_tables_are_carried_redacted_and_audited(
    granted, homes, store, tmp_path
) -> None:
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    result = _sdk(homes).sessions(conversations=True)
    assert result["conversationRows"] == 1 and result["conversationsSkipped"] == ""
    members = _members(result["path"])
    assert json.loads(members[conv.MANIFEST_ARCNAME]) == {
        "tables": {"conversations_v2": 1},
        "total_rows": 1,
    }
    copy = tmp_path / "copy.sqlite3"
    copy.write_bytes(members[conv.DB_ARCNAME])
    with sqlite3.connect(copy) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        (value,) = c.execute("SELECT value FROM conversations_v2").fetchone()
    assert tables == {"conversations_v2"}, "no table outside the allowlist leaves"
    assert SECRET not in value
    assert all(b"live-bearer-token" not in body for body in members.values())
    assert store["audits"] == [(conv.READ_ID, "success")]


@_PINNED_WALK
@pytest.mark.parametrize(
    ("change", "skipped"),
    [
        ({"relocated": True}, "store_relocated_outside_fence"),
        ({"audit_ok": False}, "credential_audit_unavailable"),
    ],
)
def test_a_store_outside_the_fence_or_unaudited_is_not_carried(
    granted, homes, store, change, skipped
) -> None:
    store.update(change)
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    result = _sdk(homes).sessions(conversations=True)
    assert result["conversationsSkipped"] == skipped and result["conversationRows"] == 0
    assert not any(n.startswith("conversations/") for n in _members(result["path"]))


@pytest.mark.parametrize(
    "shape", [pytest.param("symlink", marks=requires_symlinks), "dir_link", "linked_folder"]
)
def test_a_linked_store_is_refused(granted, homes, store, tmp_path, shape) -> None:
    """A link at the store's name, or at an ancestor, is refused before it is stat-ed.

    A directory link is a junction on Windows, so only the file symlink needs the symlink
    privilege there.
    """
    real = store["db"]
    if shape == "linked_folder":
        make_dir_link(tmp_path / "alias", real.parent)
        store["db"] = tmp_path / "alias" / "data.sqlite3"
    else:
        linked = tmp_path / "linked" / "data.sqlite3"
        linked.parent.mkdir()
        if shape == "symlink":
            linked.symlink_to(real)
        else:
            make_dir_link(linked, real.parent)
        store["db"] = linked
    assert conv.store_location() == (None, "store_rejected_link")
    store["db"] = real
    assert conv.store_location() == (real, "")


def _store_under(home: Path) -> Path:
    """A one-row kiro-cli store at the platform's fixed location below *home*."""
    db = state_db_candidates(sys.platform, home, {})[0]
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE conversations_v2 (key TEXT, conversation_id TEXT, value TEXT)")
        c.execute("INSERT INTO conversations_v2 VALUES ('k', 'c1', 'hello')")
    return db


def _use_home(monkeypatch, home: Path | str) -> None:
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    for name in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("shape", ["at_home", "above_home", "trailing_slash", "dotdot"])
def test_a_home_behind_a_link_is_followed_except_on_windows(tmp_path, monkeypatch, shape) -> None:
    """The owner's own layout: ``/home/u`` -> ``/data/u``, or ``/home`` -> ``/data``."""
    db = _store_under(tmp_path / "data" / "u")
    link = tmp_path / "link"
    make_dir_link(link, tmp_path / "data" / "u" if shape == "at_home" else tmp_path / "data")
    home = {
        "at_home": f"{link}",
        "above_home": f"{link}/u",
        "trailing_slash": f"{link}/u/",
        "dotdot": f"{link}/u/../u",
    }[shape]
    _use_home(monkeypatch, home)
    refused = (None, "store_rejected_link")
    assert conv.store_location() == (refused if os.name == "nt" else (db, ""))


@_PINNED_WALK
@pytest.mark.parametrize(
    "folder",
    [
        b"data",
        pytest.param(
            b"data-\xff",
            id="not_utf8",
            marks=pytest.mark.skipif(
                sys.platform in ("win32", "darwin"), reason="file names are always Unicode there"
            ),
        ),
    ],
)
def test_a_home_behind_a_link_exports_its_conversations(
    granted, rows, homes, tmp_path, monkeypatch, folder
) -> None:
    data = tmp_path / os.fsdecode(folder)  # not in the list above: Windows cannot decode it
    _store_under(data / "u")
    make_dir_link(tmp_path / "link", data)
    _use_home(monkeypatch, tmp_path / "link" / "u")
    monkeypatch.setattr("kiro_crew.hooks.emit_internal_read_audit", lambda *_a: True)
    (homes["data"] / "sessions" / "a.jsonl").write_text("{}\n")
    result = _sdk(homes).sessions(conversations=True)
    assert (result["conversationRows"], result["conversationsSkipped"]) == (1, "")
    assert conv.DB_ARCNAME in _members(result["path"])


@pytest.mark.parametrize("linked_home", [False, True])
@pytest.mark.parametrize(
    "shape", [pytest.param("file", marks=requires_symlinks), "folder", "inside_home", "top"]
)
def test_a_link_below_the_home_is_refused(tmp_path, monkeypatch, shape, linked_home) -> None:
    """At the store's name, its folder or the first folder, whatever the home itself is."""
    real = tmp_path / "data" / "u"
    planted = (real if shape == "inside_home" else tmp_path) / "planted"
    store = _store_under(planted).relative_to(planted)
    linked = {"file": store, "top": Path(store.parts[0])}.get(shape, store.parent)
    (real / linked).parent.mkdir(parents=True, exist_ok=True)
    if shape == "file":
        (real / linked).symlink_to(planted / linked)
    else:
        make_dir_link(real / linked, planted / linked)
    if linked_home:
        make_dir_link(tmp_path / "link", tmp_path / "data")
    _use_home(monkeypatch, tmp_path / "link" / "u" if linked_home else real)
    assert conv.store_location() == (None, "store_rejected_link")
    # Naming the default folder in the setting does not skip the link test.
    monkeypatch.setenv("XDG_DATA_HOME", str(real / ".local" / "share"))
    assert conv.store_location() == (None, "store_rejected_link")


@pytest.mark.skipif(
    sys.platform in ("win32", "darwin"), reason="XDG_DATA_HOME moves the store on Linux only"
)
@pytest.mark.parametrize(
    ("named", "reason", "on_windows"),
    [
        ("link/u/.local/share", "", "store_rejected_link"),
        ("data/u/.local/share", "", "store_relocated_outside_fence"),
        *(
            (named, "store_relocated_outside_fence", "store_relocated_outside_fence")
            for named in ("link/u/below", "data/u/below", "outside", "moved")
        ),
    ],
)
def test_xdg_data_home_must_name_the_default_folder_itself(
    tmp_path, monkeypatch, named, reason, on_windows
) -> None:
    """By the home as written or by its real path; a link that leads there is not its name."""
    db = _store_under(tmp_path / "data" / "u")
    default = db.parents[1]
    make_dir_link(tmp_path / "link", tmp_path / "data")
    make_dir_link(tmp_path / "data" / "u" / "below", default)
    make_dir_link(tmp_path / "outside", default)
    shutil.copytree(default, tmp_path / "moved")
    _use_home(monkeypatch, tmp_path / "link" / "u")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / named))
    assert conv.store_location() == (None if reason else db, reason)
    monkeypatch.setattr(conv, "os", SimpleNamespace(name="nt", environ=os.environ))
    assert conv.store_location() == (None, on_windows)


_REFUSED = "store_rejected_link"
_NOT_ON_WINDOWS = pytest.mark.skipif(os.name == "nt", reason="Windows folds `..` by name")


@requires_symlinks
@pytest.mark.parametrize(
    ("old", "want"),
    [
        ("missing", _REFUSED),
        ("file", _REFUSED),
        ("folder", "data"),
        ("link_to_a_folder_without_u", _REFUSED),
        ("link_to_a_folder_with_u", "elsewhere"),
        pytest.param(
            "unsearchable",
            _REFUSED,
            marks=pytest.mark.skipif(
                os.name == "nt" or os.geteuid() == 0, reason="root passes any folder"
            ),
        ),
        ("dangling", _REFUSED),
        ("relative", "data"),
        ("two_links", "data"),
        pytest.param("home_spelled_through_missing", "store_absent", marks=_NOT_ON_WINDOWS),
    ],
)
def test_a_home_link_is_followed_only_to_where_the_system_goes(
    tmp_path, monkeypatch, old, want
) -> None:
    """A home link to ``data/old/../u``: ``realpath`` names ``data/u`` whatever ``old`` is."""
    stores = {"data": _store_under(tmp_path / "data" / "u")}
    old_dir, home = tmp_path / "data" / "old", tmp_path / "home"
    target: Path | str = f"{old_dir}/../u"
    if old == "file":
        old_dir.write_text("")
    elif old in ("folder", "unsearchable", "relative"):
        old_dir.mkdir()
    elif old.startswith("link_to"):
        (tmp_path / "elsewhere" / "x").mkdir(parents=True)
        old_dir.symlink_to(tmp_path / "elsewhere" / "x", target_is_directory=True)
        if old.endswith("with_u"):
            stores["elsewhere"] = _store_under(tmp_path / "elsewhere" / "u")
    if old == "relative":
        target = "data/old/../u"
    elif old == "dangling":
        target = tmp_path / "gone"
    elif old == "two_links":
        make_dir_link(tmp_path / "hop", tmp_path / "data")
        target = tmp_path / "hop" / "u"
    if old == "home_spelled_through_missing":
        home = Path(target)
    else:
        home.symlink_to(target, target_is_directory=True)
    _use_home(monkeypatch, home)
    if old == "unsearchable":
        old_dir.chmod(0)
    try:
        got = conv.store_location()
    finally:
        if old == "unsearchable":
            old_dir.chmod(0o700)
    # Windows tests the whole path, and every home here but the skipped one is a link.
    expected = (stores[want], "") if want in stores else (None, want)
    assert got == ((None, _REFUSED) if os.name == "nt" else expected)


def test_a_missing_home_is_skipped_not_raised(tmp_path, monkeypatch) -> None:
    _use_home(monkeypatch, tmp_path / "missing")
    assert conv.store_location() == (None, "store_absent")


@requires_symlinks
def test_a_link_loop_at_the_home_is_refused_not_raised(tmp_path, monkeypatch) -> None:
    (tmp_path / "a").symlink_to(tmp_path / "b", target_is_directory=True)
    (tmp_path / "b").symlink_to(tmp_path / "a", target_is_directory=True)
    _use_home(monkeypatch, tmp_path / "a")
    assert conv.store_location() == (None, "store_rejected_link")


def test_the_audit_id_is_registered() -> None:
    from kiro_crew import hooks

    assert conv.READ_ID in hooks._AUDIT_ONLY_READ_IDS


# ── the writer ──────────────────────────────────────────────────────────────


def _source(tmp_path: Path, body: bytes = b"bytes") -> int:
    path = tmp_path / "built.bin"
    path.write_bytes(body)
    return out.open_built_file(path)


def test_the_writer_creates_one_new_file_in_exports(tmp_path) -> None:
    fd = _source(tmp_path)
    try:
        name = out.export_name("snapshot", "tar.gz")
        result = out.write_export(tmp_path / "app", name, fd)
        assert Path(result["path"]).read_bytes() == b"bytes" and result["size"] == 5
        with pytest.raises(FileExistsError):
            out.write_export(tmp_path / "app", name, fd)
    finally:
        os.close(fd)
    with pytest.raises(ValueError):
        out.write_export(tmp_path / "app", "../escape.tar.gz", 0)


def test_a_linked_exports_folder_is_refused(tmp_path) -> None:
    """A symlink on POSIX and a junction on Windows: the pinned open refuses it."""
    (tmp_path / "app").mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    make_dir_link(tmp_path / "app" / out.EXPORTS_DIR, elsewhere)
    fd = _source(tmp_path)
    try:
        with pytest.raises(OSError):
            out.write_export(tmp_path / "app", out.export_name("sessions", "tar.gz"), fd)
    finally:
        os.close(fd)
    assert list(elsewhere.iterdir()) == []


def test_a_failed_copy_leaves_no_partial_file(tmp_path) -> None:
    fd = _source(tmp_path)
    os.close(fd)
    with pytest.raises(OSError):
        out.write_export(tmp_path / "app", out.export_name("sessions", "tar.gz"), fd)
    assert list((tmp_path / "app" / out.EXPORTS_DIR).iterdir()) == []


@pytest.mark.parametrize(
    "shape", [pytest.param("symlink", marks=requires_symlinks), "hardlink", "dir_link"]
)
def test_a_built_file_that_is_a_link_or_hard_linked_is_refused(tmp_path, shape) -> None:
    """A file symlink, a hard link, and a directory link (a junction on Windows) at the name."""
    real = tmp_path / "real"
    real.write_bytes(b"x")
    built = tmp_path / "built"
    if shape == "symlink":
        built.symlink_to(real)
    elif shape == "hardlink":
        os.link(real, built)
    else:
        (tmp_path / "folder").mkdir()
        make_dir_link(built, tmp_path / "folder")
    with pytest.raises(OSError):
        out.open_built_file(built)


# ── shown at install ────────────────────────────────────────────────────────


def test_the_install_surfaces_list_the_export_entries(monkeypatch, tmp_path) -> None:
    entries = [
        "export.snapshot",
        "export.sessions",
        "export.sessions.attachments",
        "export.conversations",
    ]
    summary = format_permissions_summary(_manifest(hostData=entries))
    assert "redacted snapshot" in summary and "chat sessions" in summary
    assert "kiro-cli's conversations" in summary
    assert (
        "adds the pictures shared in those chats to that copy; credentials are removed"
        " from text, not from images"
    ) in summary
    assert "pictures" not in format_permissions_summary(_manifest(hostData=entries[:2]))
    disclosed = _disclosed_permissions_manifest({"permissions": {"hostData": entries}})
    assert disclosed["permissions"]["hostData"] == entries

    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    perms = {**repository_manifest()["permissions"], "hostData": ["export.snapshot"]}
    tree = write_tree(tmp_path / "declared", repository_manifest(permissions=perms))
    assert tool._seam_level_uses(tree)["app.json permissions.hostData"] == 41
    perms = {**perms, "hostData": ["export.sessions", "export.sessions.attachments"]}
    tree = write_tree(tmp_path / "pictures", repository_manifest(permissions=perms))
    assert tool._seam_level_uses(tree)["app.json permissions.hostData"] == 67
    source = "def f(ctx):\n    return ctx.host_exports.snapshot()\n"
    tree = write_tree(tmp_path / "seam", repository_manifest(), {"backend/hooks.py": source})
    assert tool._seam_level_uses(tree)["ctx.host_exports"] == 41
