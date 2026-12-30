"""The import preview counts what the archive holds, not what its manifest claims.

Each case builds an archive by hand, reads ``validate_import_zip``'s counts, then runs
``apply_import_zip(mode="merge")`` into an empty home and counts what it wrote. The two
must agree, whatever the manifest says. A Merge holds back every skill, so the skills are
counted from a Replace of the same archive.
"""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from kiro_crew.history import TRANSCRIPT_HEADER_MAX_BYTES
from kiro_crew.portability import EXPORT_MANIFEST_VERSION, apply_import_zip, validate_import_zip

ZERO = {"workspace_files": 0, "skill_count": 0, "session_count": 0, "plan_memory_files": 0}
TRUE_COUNTS = {"workspace_files": 2, "skill_count": 2, "plan_memory_files": 1}
PERSISTENT = json.dumps({"_type": "metadata", "title": "chat", "memory_mode": "persistent"})
INCOGNITO = json.dumps({"_type": "metadata", "title": "chat", "memory_mode": "incognito"})


def _archive(
    tmp_path: Path, members: dict[str, str | bytes | None], contents=ZERO, **manifest
) -> Path:
    """A zip under ``export/``: *members* maps a name to its text, ``None`` for a folder."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        body = {"version": EXPORT_MANIFEST_VERSION, "contents": contents, **manifest}
        zf.writestr("export/MANIFEST.json", json.dumps(body))
        for name, text in members.items():
            if text is None:
                zf.writestr(zipfile.ZipInfo(f"export/{name}/"), "")
            else:
                zf.writestr(f"export/{name}", text)
    path = tmp_path / "archive.zip"
    path.write_bytes(buf.getvalue())
    return path


def _written(home: Path) -> dict[str, int]:
    """What an import left in *home*, counted the way the preview names it."""

    def files(tree: str) -> list[Path]:
        root = home / tree
        return [p for p in root.rglob("*") if p.is_file()] if root.is_dir() else []

    skills = {p.relative_to(home / "skills").parts[0] for p in files("skills")}
    skills = {s for s in skills if (home / "skills" / s).is_dir() and s != "auto"}
    return {
        "workspace_files": len(files("workspace")),
        "skill_count": len(skills),
        "plan_memory_files": len(files("plan_memory")),
        "session_count": (
            len(list((home / "sessions").glob("dashboard_*.jsonl")))
            if (home / "sessions").is_dir()
            else 0
        ),
    }


def _imported(tmp_path, monkeypatch, zip_path: Path, mode: str) -> dict[str, int]:
    home = tmp_path / f"home-{mode}"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    apply_import_zip(zip_path, mode=mode)
    return _written(home)


def _preview_and_merge(tmp_path, monkeypatch, zip_path: Path) -> tuple[dict, dict]:
    ok, error, manifest = validate_import_zip(zip_path)
    assert ok, error
    preview = manifest["contents"]
    written = _imported(tmp_path, monkeypatch, zip_path, "merge")
    assert written["skill_count"] == 0
    if "skill_count" in preview:  # a memory bundle carries none, and has no Replace
        replaced = _imported(tmp_path, monkeypatch, zip_path, "replace")
        written["skill_count"] = replaced["skill_count"]
    return preview, written


def _assert_match(
    preview: dict, written: dict, keys=("workspace_files", "skill_count", "plan_memory_files")
) -> None:
    for key in keys:
        assert preview[key] == written[key], (key, preview, written)


REPRO = {
    "workspace/a.txt": "a",
    "workspace/b.txt": "b",
    "skills/s1/SKILL.md": "---\nname: s1\n---\n",
    "skills/s2/SKILL.md": "---\nname: s2\n---\n",
    "plan_memory/p.md": "plan",
}


def test_issue_repro_manifest_says_zero(tmp_path, monkeypatch):
    """The issue's archive: the manifest says 0 of everything, the archive holds 2/2/1."""
    preview, written = _preview_and_merge(tmp_path, monkeypatch, _archive(tmp_path, REPRO))
    assert {k: preview[k] for k in TRUE_COUNTS} == TRUE_COUNTS
    _assert_match(preview, written)


def test_manifest_overcount_is_replaced(tmp_path, monkeypatch):
    claims = {
        "workspace_files": 900,
        "skill_count": 40,
        "plan_memory_files": 7,
        "session_count": 12,
    }
    zip_path = _archive(tmp_path, REPRO, contents=claims)
    preview, written = _preview_and_merge(tmp_path, monkeypatch, zip_path)
    assert {k: preview[k] for k in TRUE_COUNTS} == TRUE_COUNTS
    # The manifest claimed chats the archive lacks: the row stays, at 0.
    assert preview["session_count"] == 0 == written["session_count"]
    _assert_match(preview, written)


def test_true_counts_stay_unchanged(tmp_path, monkeypatch):
    """An archive whose manifest is right previews the same numbers as before."""
    zip_path = _archive(tmp_path, REPRO, contents={**TRUE_COUNTS, "config.json": 12})
    preview, written = _preview_and_merge(tmp_path, monkeypatch, zip_path)
    assert preview == {**TRUE_COUNTS, "config.json": 12}
    _assert_match(preview, written)


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({"skills/auto/learned/SKILL.md": "x"}, id="skills_auto"),
        pytest.param({"workspace/proj/node_modules/pkg/index.js": "x"}, id="rebuildable"),
        pytest.param({"workspace/proj/.venv/lib/x.py": "x"}, id="rebuildable_venv"),
        pytest.param({"workspace/.claude/settings.json": "{}"}, id="held_agent_config_dir"),
        pytest.param({"workspace/proj/.mcp.json": "{}"}, id="held_agent_config_file"),
        pytest.param({"workspace/proj/.KIRO/x.md": "x"}, id="held_agent_config_case"),
        pytest.param({"workspace/empty": None, "skills/empty-skill": None}, id="directories"),
        pytest.param({"skills/loose.md": "x"}, id="file_directly_in_skills"),
        pytest.param({}, id="nothing_extra"),
    ],
)
def test_members_import_skips_are_not_counted(tmp_path, monkeypatch, extra):
    members = {**REPRO, **extra}
    preview, written = _preview_and_merge(tmp_path, monkeypatch, _archive(tmp_path, members))
    assert {k: preview[k] for k in TRUE_COUNTS} == TRUE_COUNTS
    _assert_match(preview, written)


def test_macosx_members_are_not_counted(tmp_path, monkeypatch):
    zip_path = _archive(tmp_path, REPRO)
    with zipfile.ZipFile(zip_path, "a") as zf:
        zf.writestr("__MACOSX/export/workspace/._a.txt", "x")
        zf.writestr("__MACOSX/export/skills/s3/._SKILL.md", "x")
    preview, written = _preview_and_merge(tmp_path, monkeypatch, zip_path)
    assert {k: preview[k] for k in TRUE_COUNTS} == TRUE_COUNTS
    _assert_match(preview, written)


def test_a_name_given_twice_is_one_file(tmp_path, monkeypatch):
    zip_path = _archive(tmp_path, REPRO)
    with zipfile.ZipFile(zip_path, "a") as zf, pytest.warns(UserWarning, match="Duplicate"):
        zf.writestr("export/workspace/a.txt", "again")
    preview, written = _preview_and_merge(tmp_path, monkeypatch, zip_path)
    assert preview["workspace_files"] == 2
    _assert_match(preview, written)


def test_sessions_count_only_chats_the_merge_accepts(tmp_path, monkeypatch):
    members = {
        **REPRO,
        "sessions/dashboard_one.jsonl": PERSISTENT + "\n",
        "sessions/dashboard_two.jsonl": PERSISTENT + "\n",
        "sessions/dashboard_private.jsonl": INCOGNITO + "\n",
        "sessions/dashboard_bad.jsonl": "{not json\n",
        "sessions/cron_job.jsonl": PERSISTENT + "\n",
        "sessions/.threads/dashboard_one.json": "{}",
        "sessions/archive/dashboard_one__1.jsonl": "{}\n",
    }
    preview, written = _preview_and_merge(tmp_path, monkeypatch, _archive(tmp_path, members))
    assert preview["session_count"] == 2 == written["session_count"]
    _assert_match(preview, written)


def test_no_chats_keeps_the_no_chats_row(tmp_path, monkeypatch):
    """With no chat in the archive and none claimed, ``session_count`` stays absent."""
    zip_path = _archive(tmp_path, REPRO, contents={})
    ok, _, manifest = validate_import_zip(zip_path)
    assert ok
    assert "session_count" not in manifest["contents"]


def test_contents_not_an_object_is_replaced(tmp_path):
    ok, _, manifest = validate_import_zip(_archive(tmp_path, REPRO, contents=[1, 2]))
    assert ok
    assert {k: manifest["contents"][k] for k in TRUE_COUNTS} == TRUE_COUNTS


def test_memory_bundle_counts_only_memory_files(tmp_path, monkeypatch):
    members = {
        **REPRO,
        "workspace/memory/preferences.md": "x",
        "workspace/knowledge/notes.md": "x",
    }
    zip_path = _archive(
        tmp_path, members, contents={"workspace_files": 0}, version=1001, components=["memory"]
    )
    preview, written = _preview_and_merge(tmp_path, monkeypatch, zip_path)
    assert preview == {"workspace_files": 2}
    assert written["workspace_files"] == 2
    assert written["skill_count"] == 0 == written["plan_memory_files"]


def test_memory_bundle_drops_claims_it_does_not_import(tmp_path, monkeypatch):
    claims = {"workspace_files": 0, "skill_count": 40, "plan_memory_files": 7, "session_count": 3}
    zip_path = _archive(tmp_path, REPRO, contents=claims, version=1001, components=["memory"])
    preview, written = _preview_and_merge(tmp_path, monkeypatch, zip_path)
    assert preview == {"workspace_files": 0}
    assert written == {**ZERO}


def _wal_database(tmp_path: Path) -> dict[str, bytes]:
    """A WAL-mode database copied with its ``-wal`` and ``-shm`` while still open."""
    src = tmp_path / "db-src"
    src.mkdir()
    conn = sqlite3.connect(src / "a.db")
    try:
        conn.execute("PRAGMA journal_mode=wal")
        conn.execute("CREATE TABLE t (x)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
        found = {p.name: p.read_bytes() for p in src.iterdir()}
    finally:
        conn.close()
    assert sorted(found) == ["a.db", "a.db-shm", "a.db-wal"]
    return found


def test_wal_sidecars_the_import_folds_are_not_counted(tmp_path, monkeypatch):
    """Inside the memory trees the import's database check deletes the pair; elsewhere not."""
    db = _wal_database(tmp_path)
    members = {}
    for tree in ("workspace/knowledge", "workspace/memory", "workspace/proj", "plan_memory"):
        members.update({f"{tree}/{name}": data for name, data in db.items()})
    preview, written = _preview_and_merge(tmp_path, monkeypatch, _archive(tmp_path, members))
    assert preview["workspace_files"] == 5 == written["workspace_files"]
    assert preview["plan_memory_files"] == 3 == written["plan_memory_files"]


def test_rollback_journal_the_import_folds_is_not_counted(tmp_path, monkeypatch):
    src = tmp_path / "rb.db"
    conn = sqlite3.connect(src)
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    conn.close()
    members = {"workspace/memory/a.db": src.read_bytes(), "workspace/memory/a.db-journal": "x"}
    preview, written = _preview_and_merge(tmp_path, monkeypatch, _archive(tmp_path, members))
    assert preview["workspace_files"] == 1 == written["workspace_files"]


def test_an_unreadable_chat_is_not_counted_and_does_not_refuse(tmp_path):
    """A bad CRC in one chat leaves it uncounted; the archive still validates."""
    marker = PERSISTENT.replace("chat", "CORRUPTME")
    members = {
        **REPRO,
        "sessions/dashboard_ok.jsonl": PERSISTENT + "\n",
        "sessions/dashboard_bad.jsonl": marker + "\n",
    }
    zip_path = _archive(tmp_path, members)
    raw = zip_path.read_bytes()
    assert raw.count(b"CORRUPTME") == 1  # stored, so the bytes sit in the file as written
    zip_path.write_bytes(raw.replace(b"CORRUPTME", b"CORRUPTED"))
    ok, error, manifest = validate_import_zip(zip_path)
    assert ok, error
    assert manifest["contents"]["session_count"] == 1


def test_a_header_past_the_cap_is_not_counted(tmp_path):
    big = json.dumps({"_type": "metadata", "title": "x" * (TRANSCRIPT_HEADER_MAX_BYTES + 1)})
    members = {**REPRO, "sessions/dashboard_big.jsonl": big + "\n"}
    ok, error, manifest = validate_import_zip(_archive(tmp_path, members))
    assert ok, error
    assert manifest["contents"]["session_count"] == 0


def test_shm_beside_a_rollback_database_is_counted(tmp_path, monkeypatch):
    """Only a WAL-mode database drops its ``-shm``; a rollback one keeps it."""
    src = tmp_path / "rb.db"
    conn = sqlite3.connect(src)
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    conn.close()
    members = {"workspace/memory/a.db": src.read_bytes(), "workspace/memory/a.db-shm": "x"}
    preview, written = _preview_and_merge(tmp_path, monkeypatch, _archive(tmp_path, members))
    assert preview["workspace_files"] == 2 == written["workspace_files"]


def test_a_chat_in_another_codec_is_not_read(tmp_path):
    """Only STORED and DEFLATE members are read; an LZMA chat is left uncounted."""
    zip_path = _archive(tmp_path, REPRO)
    with zipfile.ZipFile(zip_path, "a") as zf:
        zf.writestr(
            "export/sessions/dashboard_lzma.jsonl",
            PERSISTENT + "\n",
            compress_type=zipfile.ZIP_LZMA,
        )
    ok, error, manifest = validate_import_zip(zip_path)
    assert ok, error
    assert manifest["contents"].get("session_count", 0) == 0


@pytest.mark.parametrize("mode", ["truncate", "persist"])
def test_a_journal_that_is_not_hot_is_counted(tmp_path, monkeypatch, mode):
    """TRUNCATE and PERSIST leave an empty or zeroed journal, which the check keeps."""
    src = tmp_path / "j"
    src.mkdir()
    conn = sqlite3.connect(src / "a.db")
    conn.execute(f"PRAGMA journal_mode={mode}")
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    conn.close()
    members = {f"workspace/memory/{p.name}": p.read_bytes() for p in src.iterdir()}
    assert len(members) == 2
    preview, written = _preview_and_merge(tmp_path, monkeypatch, _archive(tmp_path, members))
    assert preview["workspace_files"] == 2 == written["workspace_files"]
