"""``ctx.host_exports`` (seam level 41): redacted copies the gateway makes into the app's folder.

What is pinned, per ruling D8 A ("the snapshot is made by the gateway and redacted before it
is written into the app's data folder"): each export needs its own declared, approved and
enabled ``permissions.hostData`` entry; the snapshot is always redacted, whatever the
operator's upload switch says, and a redaction that cannot complete writes nothing; the
sessions walk follows no link, takes no hard link and redacts every file it archives; the
conversation tables are carried table-scoped and redacted under core's own audit, which
fails closed; and only the finished archive reaches ``<data_dir>/exports/``, through an
exclusive, no-follow create.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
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
    for entries in (["export.snapshot"], ["export.sessions"], ["export.conversations"]):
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
    assert bundle["argv"][1:] == ["--keep", "1"]
    # The snapshot's own staging tree is made inside this export's masked directory.
    assert bundle["scratch_was_dir"] and Path(bundle["scratch"]).parent == Path(bundle["argv"][0])
    (name,) = _exports(homes)
    assert name == result["name"] and name.startswith("snapshot-") and name.endswith(".tar.gz")
    exported = homes["app"] / out.EXPORTS_DIR / name
    assert exported.read_bytes() == b"redacted-bytes"
    assert result["size"] == len(b"redacted-bytes") and result["redactions"] == 3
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
    entries = ["export.snapshot", "export.sessions", "export.conversations"]
    summary = format_permissions_summary(_manifest(hostData=entries))
    assert "redacted snapshot" in summary and "chat sessions" in summary
    assert "kiro-cli's conversations" in summary
    disclosed = _disclosed_permissions_manifest({"permissions": {"hostData": entries}})
    assert disclosed["permissions"]["hostData"] == entries

    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    perms = {**repository_manifest()["permissions"], "hostData": ["export.snapshot"]}
    tree = write_tree(tmp_path / "declared", repository_manifest(permissions=perms))
    assert tool._seam_level_uses(tree)["app.json permissions.hostData"] == 41
    source = "def f(ctx):\n    return ctx.host_exports.snapshot()\n"
    tree = write_tree(tmp_path / "seam", repository_manifest(), {"backend/hooks.py": source})
    assert tool._seam_level_uses(tree)["ctx.host_exports"] == 41
