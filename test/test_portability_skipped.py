"""The whole-install export and import record each item they leave out.

The export's ``MANIFEST.json`` and the import's summary carry a ``skipped`` list of
``{"reason", "path"}`` records, the shape a snapshot manifest writes. By-name exclusions
are one record per rule with a ``count``. A record names a path, never what the file
holds, and an archive without the list still imports.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import zipfile
from pathlib import Path

import pytest

from kiro_crew import portability
from kiro_crew.portability import apply_import_zip, create_export_zip

_SECRET = "skip-record-must-not-carry-this"


def _chat(mc: Path, stem: str) -> None:
    sessions = mc / "sessions"
    sessions.mkdir(exist_ok=True)
    header = json.dumps({"_type": "metadata", "title": "chat", "memory_mode": "persistent"})
    row = json.dumps({"role": "user", "content": "hi", "ts": "2026-01-01T00:00:00"})
    (sessions / f"{stem}.jsonl").write_text(f"{header}\n{row}\n", encoding="utf-8")


@pytest.fixture
def home(tmp_path, monkeypatch):
    mc = tmp_path / "source"
    (mc / "workspace").mkdir(parents=True)
    (mc / "config.json").write_text("{}", encoding="utf-8")
    (mc / "workspace" / "notes.md").write_text("kept", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(mc))
    return mc


def _members(zip_bytes: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        return [name.split("/", 1)[1] for name in zf.namelist()]


def _manifest_in(zip_bytes: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        name = next(n for n in zf.namelist() if n.endswith("/MANIFEST.json"))
        return json.loads(zf.read(name))


def test_export_records_a_link_a_refused_file_and_a_chat_over_the_budget(home, monkeypatch):
    workspace = home / "workspace"
    (home / "elsewhere.md").write_text(_SECRET, encoding="utf-8")
    try:
        os.symlink(home / "elsewhere.md", workspace / "linked.md")
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot make a symlink")
    # A second name for one file is refused at open (`_open_verified`): the file is
    # there and the export does not carry it.
    (workspace / "held.md").write_text(_SECRET, encoding="utf-8")
    os.link(workspace / "held.md", home / "held-alias.md")
    _chat(home, "dashboard_big")
    baseline, _ = create_export_zip()
    # No room for one more member: the chat is left out for the import budget.
    monkeypatch.setattr(portability, "_MAX_IMPORT_MEMBERS", len(_members(baseline)))

    zip_bytes, manifest = create_export_zip(include_sessions=True)

    expected = [
        {"reason": "unreadable_entry", "path": "workspace/held.md"},
        {"reason": "symlink", "path": "workspace/linked.md"},
        {"reason": "over_import_budget", "path": "sessions/dashboard_big.jsonl"},
    ]
    assert manifest.get("skipped") == expected
    assert _manifest_in(zip_bytes).get("skipped") == expected
    assert manifest["contents"]["sessions_skipped_size"] == 1
    assert "workspace/notes.md" in _members(zip_bytes)
    assert _SECRET not in json.dumps(manifest)


def test_export_counts_a_by_name_rule_once(home):
    cache = home / "workspace" / "tool" / "__pycache__"
    cache.mkdir(parents=True)
    for name in ("a.pyc", "b.pyc", "c.pyc"):
        (cache / name).write_text(_SECRET, encoding="utf-8")
    (home / "workspace" / ".env").write_text(_SECRET, encoding="utf-8")
    (home / "workspace" / "app" / "node_modules").mkdir(parents=True)
    (home / "workspace" / "app" / "node_modules" / "x.js").write_text(_SECRET, encoding="utf-8")

    _zip_bytes, manifest = create_export_zip()

    assert manifest.get("skipped") == [
        {"reason": "excluded_by_name", "path": ".env", "count": 1},
        {"reason": "excluded_by_name", "path": "__pycache__", "count": 3},
        {"reason": "excluded_by_name", "path": "node_modules", "count": 1},
    ]
    assert _SECRET not in json.dumps(manifest)


def test_export_with_nothing_left_out_writes_an_empty_list(home):
    _zip_bytes, manifest = create_export_zip()
    assert manifest.get("skipped") == []
    assert "skipped_past_cap" not in manifest


def _archive(path: Path, extra: dict[str, str] | None = None, *, link: bool = False) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/workspace/notes.md", "kept")
        for name, body in (extra or {}).items():
            zf.writestr(name, body)
        if link:
            info = zipfile.ZipInfo("snap/workspace/link")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/somewhere")
    return path


def _import(zip_path: Path, target: Path, monkeypatch) -> dict:
    target.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(target))
    return apply_import_zip(zip_path, mode="merge")


def test_import_records_a_link_entry_an_unsafe_name_and_a_rule(tmp_path, monkeypatch):
    zip_path = _archive(
        tmp_path / "in.zip",
        {
            "snap/../escape.txt": _SECRET,
            "snap/workspace/app/node_modules/x.js": _SECRET,
            "__MACOSX/snap/._notes.md": _SECRET,
        },
        link=True,
    )

    summary = _import(zip_path, tmp_path / "target", monkeypatch)

    assert summary.get("skipped") == [
        {"reason": "unsafe_name", "path": "snap/../escape.txt"},
        {"reason": "symlink", "path": "workspace/link"},
        {"reason": "excluded_by_name", "path": "__MACOSX", "count": 1},
        {"reason": "excluded_by_name", "path": "node_modules", "count": 1},
    ]
    assert (tmp_path / "target" / "workspace" / "notes.md").read_text() == "kept"
    assert _SECRET not in json.dumps(summary)


def test_import_with_nothing_left_out_keeps_its_items_text(tmp_path, monkeypatch):
    plain = _import(_archive(tmp_path / "plain.zip"), tmp_path / "a", monkeypatch)
    skipping = _import(
        _archive(tmp_path / "skip.zip", {"__MACOSX/snap/._x": "x"}, link=True),
        tmp_path / "b",
        monkeypatch,
    )

    assert plain.get("skipped") == []
    # The text lines are unchanged by a skip: the list is where a skip goes.
    assert skipping["items"] == plain["items"]


def test_a_refused_setting_is_recorded_by_code_not_by_its_error_text(tmp_path, monkeypatch):
    zip_path = _archive(tmp_path / "bad.zip", {"snap/ui-prefs.json": '{"x": "' + _SECRET})

    summary = _import(zip_path, tmp_path / "target", monkeypatch)

    assert {"reason": "invalid_setting", "path": "ui-prefs"} in summary.get("skipped", [])
    assert _SECRET not in json.dumps(summary.get("skipped", []))


def test_a_setting_this_install_cannot_write_is_not_called_invalid(tmp_path, monkeypatch):
    prefs = json.dumps({"prefs": {"mc-terminal-font": '{"fontSize":15}'}})
    zip_path = _archive(tmp_path / "prefs.zip", {"snap/ui-prefs.json": prefs})

    def _refuse(_patch):
        raise OSError("disk full")

    monkeypatch.setattr(portability.ui_prefs, "install_imported_ui_prefs", _refuse)
    summary = _import(zip_path, tmp_path / "target", monkeypatch)

    assert {"reason": "not_installed", "path": "ui-prefs"} in summary.get("skipped", [])
    assert {"reason": "invalid_setting", "path": "ui-prefs"} not in summary.get("skipped", [])


def test_export_records_a_linked_tree_and_a_linked_settings_file(home, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "skills" / "s").mkdir(parents=True)
    (elsewhere / "skills" / "s" / "SKILL.md").write_text(_SECRET, encoding="utf-8")
    (elsewhere / "hooks.json").write_text("{}", encoding="utf-8")
    try:
        os.symlink(elsewhere / "skills", home / "skills", target_is_directory=True)
        os.symlink(elsewhere / "hooks.json", home / "hooks.json")
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot make a symlink")

    _zip_bytes, manifest = create_export_zip()

    skipped = manifest.get("skipped") or []
    assert {"reason": "symlink", "path": "skills"} in skipped
    assert {"reason": "symlink", "path": "hooks.json"} in skipped
    # An optional tree that is simply absent is not a skip.
    assert not any(r["path"] in ("plan_memory", "memory_stores") for r in skipped)


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="needs POSIX permission bits that this user cannot bypass",
)
def test_export_records_a_listed_folder_it_cannot_enter(home):
    locked = home / "workspace" / "locked"
    (locked / "sub").mkdir(parents=True)
    (locked / "sub" / "deep.md").write_text("x", encoding="utf-8")
    # Listable but not searchable: its children are named and cannot be opened.
    locked.chmod(stat.S_IRUSR)
    try:
        _zip_bytes, manifest = create_export_zip()
    finally:
        locked.chmod(stat.S_IRWXU)

    assert {"reason": "unreadable_entry", "path": "workspace/locked/sub"} in (
        manifest.get("skipped") or []
    )


def test_export_counts_a_transcript_it_cannot_reopen_without_naming_it(home, monkeypatch):
    _chat(home, "dashboard_kept")
    _chat(home, "dashboard_secret")
    real_open = portability._open_contained_file

    @contextlib.contextmanager
    def _gone_for_secret(root_real, rel):
        if rel.name == "dashboard_secret.jsonl":
            yield None
            return
        with real_open(root_real, rel) as fd:
            yield fd

    monkeypatch.setattr(portability, "_open_contained_file", _gone_for_secret)
    _zip_bytes, manifest = create_export_zip(include_sessions=True)

    assert manifest.get("skipped") == [
        {"reason": "unreadable_entry", "path": "sessions", "count": 1}
    ]
    assert "dashboard_secret" not in json.dumps(manifest)
    assert manifest["contents"]["session_count"] == 1


def test_a_file_named_like_an_excluded_folder_is_counted_under_that_rule(home):
    (home / "workspace" / "project").mkdir()
    (home / "workspace" / "project" / "uploads").write_text("x", encoding="utf-8")

    _zip_bytes, manifest = create_export_zip()

    assert manifest.get("skipped") == [
        {"reason": "excluded_by_name", "path": "uploads", "count": 1}
    ]


def test_an_archive_without_the_list_still_imports(home, tmp_path, monkeypatch):
    zip_bytes, _ = create_export_zip()
    old = tmp_path / "old.zip"
    with (
        zipfile.ZipFile(io.BytesIO(zip_bytes)) as src,
        zipfile.ZipFile(old, "w") as dst,
    ):
        for info in src.infolist():
            data = src.read(info)
            if info.filename.endswith("/MANIFEST.json"):
                manifest = json.loads(data)
                manifest.pop("skipped", None)
                data = json.dumps(manifest).encode("utf-8")
            dst.writestr(info, data)
    assert portability.validate_import_zip(old)[0] is True

    summary = _import(old, tmp_path / "target", monkeypatch)

    assert (tmp_path / "target" / "workspace" / "notes.md").read_text() == "kept"
    assert summary.get("skipped") == []


def test_the_list_is_bounded_and_counts_the_overflow():
    skip_log = getattr(portability, "SkipLog", None)
    assert skip_log is not None
    log = skip_log()
    for i in range(portability.MAX_SKIP_RECORDS + 5):
        log.add("symlink", f"workspace/{i}")
    doc: dict = {}
    log.write_into(doc)
    assert len(doc["skipped"]) == portability.MAX_SKIP_RECORDS
    assert doc["skipped_past_cap"] == 5


def test_a_counted_row_and_a_late_record_spend_the_same_bound():
    log = portability.SkipLog()
    for i in range(portability.MAX_SKIP_RECORDS):
        log.add("symlink", f"workspace/{i}")
    log.exclude("node_modules")
    doc: dict = {}
    log.write_into(doc)
    portability._append_skip(doc, "invalid_setting", "ui-prefs")

    assert len(doc["skipped"]) == portability.MAX_SKIP_RECORDS
    assert doc["skipped_past_cap"] == 2


def test_the_list_fits_its_byte_bound_whatever_the_path_lengths():
    skip_log = getattr(portability, "SkipLog", None)
    assert skip_log is not None
    log = skip_log()
    for i in range(portability.MAX_SKIP_RECORDS):
        log.add("symlink", f"{i}" + "雪" * 5000)
    doc: dict = {}
    log.write_into(doc)
    encoded = json.dumps(doc, indent=2).encode("utf-8")
    assert len(encoded) <= portability.MAX_SKIP_BYTES
    assert doc["skipped_past_cap"] > 0
    assert all(len(record["path"]) <= 1024 for record in doc["skipped"])
