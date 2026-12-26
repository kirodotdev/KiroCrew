"""Phase-0 tests: auto-skill lifecycle (archive-not-delete, pin/cron exempt,
grace floor, max-N backstop) and archive dir pruning from discovery."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew.skills import AutoSkillProvenance, SkillsLoader


def _iso(days_ago: float) -> str:
    return (datetime.now(tz=timezone.utc) - timedelta(days=days_ago)).isoformat(timespec="seconds")


def _mk(loader: SkillsLoader, slug: str, *, created_days_ago: float, pinned: bool = False) -> str:
    prov = AutoSkillProvenance(session_key="s", created_at=_iso(created_days_ago), pinned=pinned)
    name = loader.create_auto_skill(
        slug,
        description=f"desc for {slug}",
        triggers=slug,
        procedure_md="## Steps\n\ndo the thing",
        provenance=prov,
    )
    assert name == f"auto/{slug}"
    return name


@pytest.fixture()
def loader(tmp_path):
    return SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)


def _run(loader: SkillsLoader, **kw):
    defaults = dict(max_auto_skills=100, stale_after_days=30, archive_after_days=90)
    defaults.update(kw)
    return loader.run_skill_lifecycle(**defaults)


def test_old_unused_skill_is_archived_not_deleted(loader):
    _mk(loader, "old-unused", created_days_ago=200)
    counts = _run(loader)
    assert counts["archived"] == 1
    # gone from live set...
    assert loader.list_auto_skills() == []
    # ...but recoverable in the archive.
    archived = loader.list_archived_auto_skills()
    assert [a["slug"] for a in archived] == ["old-unused"]


def test_never_used_recent_skill_survives_grace_floor(loader):
    _mk(loader, "fresh", created_days_ago=1)
    counts = _run(loader)
    assert counts["archived"] == 0
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/fresh"]


@pytest.mark.parametrize("last", ["gateway", "cli"])
def test_a_skill_only_another_process_used_survives(loader, tmp_path, last):
    """The pass counts a use ``kirocrew run`` wrote to the shared ledger."""
    for slug in ("cli-used", "gateway-used"):
        _mk(loader, slug, created_days_ago=150)
    cli = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    for ledger in (loader._usage, cli._usage):
        ledger._last_flush = float("inf")  # only the flushes below write
    cli._usage.record("auto/cli-used")
    loader._usage.record("auto/gateway-used")
    order = [cli._usage, loader._usage]  # the gateway's flush lands last
    for ledger in order if last == "gateway" else order[::-1]:
        assert ledger.flush() is True

    assert _run(loader)["archived"] == 0
    assert {s["key"] for s in loader.list_auto_skills()} == {"auto/cli-used", "auto/gateway-used"}


def test_recently_used_old_skill_survives(loader):
    _mk(loader, "used-old", created_days_ago=200)
    # Record a use → last_seen=now becomes the anchor, beating the old created_at.
    assert loader._usage is not None
    loader._usage.record("auto/used-old")
    counts = _run(loader)
    assert counts["archived"] == 0
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/used-old"]


def test_pinned_skill_is_exempt(loader):
    _mk(loader, "pinned-old", created_days_ago=200, pinned=True)
    counts = _run(loader)
    assert counts["archived"] == 0
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/pinned-old"]


@pytest.mark.parametrize("value", [b"yes", b"1", b"True"])
def test_hand_written_pinned_value_is_exempt(loader, value):
    """Every value the skill review carries forward as a pin keeps the skill live."""
    name = _mk(loader, "hand-pinned", created_days_ago=200)
    _edit_skill_bytes(
        loader, name, lambda raw: raw.replace(b"---\n", b"---\npinned: " + value + b"\n", 1)
    )

    counts = _run(loader)

    assert counts["archived"] == 0
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/hand-pinned"]


def test_unpinned_value_is_still_archived(loader):
    name = _mk(loader, "not-pinned", created_days_ago=200)
    _edit_skill_bytes(loader, name, lambda raw: raw.replace(b"---\n", b"---\npinned: no\n", 1))

    assert _run(loader)["archived"] == 1


def test_cron_referenced_skill_is_exempt(loader):
    _mk(loader, "cron-old", created_days_ago=200)
    counts = _run(loader, cron_referenced={"auto/cron-old"})
    assert counts["archived"] == 0
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/cron-old"]


def test_max_n_backstop_archives_lowest_ranked(loader):
    # Three recent, never-archived-by-age skills; cap at 2 → 1 archived.
    for slug in ("aaa", "bbb", "ccc"):
        _mk(loader, slug, created_days_ago=1)
    # Make 'aaa' hot so it survives the cap; bbb/ccc stay at 0 hits.
    loader._usage.record("auto/aaa")
    counts = _run(loader, max_auto_skills=2)
    assert counts["capped"] == 1
    live = {s["key"] for s in loader.list_auto_skills()}
    assert "auto/aaa" in live
    assert len(live) == 2


def test_pin_unpin_roundtrip(loader):
    name = _mk(loader, "toggle", created_days_ago=1)
    assert loader.set_pinned(name, True) is True
    meta = loader._cached_frontmatter  # noqa: F841 (ensure attr exists)
    import pathlib

    fm = loader._cached_frontmatter(pathlib.Path(loader._dir / name / "SKILL.md"), within=None)
    assert str(fm.get("pinned", "")).lower() == "true"
    assert loader.set_pinned(name, False) is True
    fm2 = loader._cached_frontmatter(pathlib.Path(loader._dir / name / "SKILL.md"), within=None)
    assert "pinned" not in fm2


def test_restore_roundtrip(loader):
    _mk(loader, "restore-me", created_days_ago=200)
    _run(loader)
    assert loader.list_auto_skills() == []
    restored = loader.restore_auto_skill("restore-me")
    assert restored == "auto/restore-me"
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/restore-me"]


def test_set_pinned_refuses_non_auto(loader):
    loader.create_skill("hand/authored", "---\nname: hand/authored\n---\nbody")
    assert loader.set_pinned("hand/authored", True) is False


def test_pin_write_failure_preserves_skill(loader, monkeypatch):
    """A pin write failure (e.g. full disk) must NOT truncate the live SKILL.md —
    atomic_write leaves the original content intact on error."""
    import pathlib

    import kiro_crew.skills as S

    name = _mk(loader, "keepme", created_days_ago=1)
    skill_file = pathlib.Path(loader._dir / name / "SKILL.md")
    before = skill_file.read_text(encoding="utf-8")

    def _boom(*a, **k):
        raise OSError("no space left on device")

    monkeypatch.setattr(S, "atomic_write", _boom)
    with pytest.raises(OSError):
        loader.set_pinned(name, True)
    assert skill_file.read_text(encoding="utf-8") == before  # untouched, not truncated


def test_update_skill_routes_windows_dacl_preservation_through_atomic_write(loader, monkeypatch):
    """A SKILL.md save keeps the file's own Windows DACL, like the other two overwrites."""
    import kiro_crew.skills as S

    loader.create_skill("hand/kept", "---\nname: hand/kept\n---\nbody")
    captured: dict[str, object] = {}
    original = S.atomic_write

    def recording(target, content, **kwargs):
        captured.update(kwargs)
        original(target, content, **kwargs)

    monkeypatch.setattr(S, "atomic_write", recording)
    assert loader.update_skill("hand/kept", "---\nname: hand/kept\n---\nnew") is True
    assert captured["preserve_windows_dacl"] is True


def test_archive_refuses_non_auto(loader):
    loader.create_skill("hand/authored", "---\nname: hand/authored\n---\nbody")
    assert loader.archive_auto_skill("hand/authored") is False


def test_refused_rename_leaves_the_skill_in_one_place(loader, monkeypatch):
    """A refused archive or restore rename moves nothing: no copy lands in the other place."""
    _mk(loader, "held", created_days_ago=1)
    live = loader._dir / "auto" / "held"
    archived = loader._archive_root() / "held"
    refused: set[Path] = {live}
    rename = os.rename

    def held(src, dst, *a, **k):
        if Path(src) in refused:
            raise PermissionError(13, "a file in the skill is held open", str(src))
        return rename(src, dst, *a, **k)

    monkeypatch.setattr(os, "rename", held)
    assert loader.archive_auto_skill("auto/held") is False
    assert (live / "SKILL.md").exists() and not archived.exists()

    refused.clear()
    assert loader.archive_auto_skill("auto/held") is True
    refused.add(archived)
    assert loader.restore_auto_skill("held") is None
    assert (archived / "SKILL.md").exists() and not live.exists()


def test_archive_collision_preserves_prior_archive(loader):
    """Archiving a re-created same-slug skill must not destroy the earlier
    archived copy (GPT HIGH: version the dest instead of rmtree)."""
    _mk(loader, "dup-skill", created_days_ago=1)
    assert loader.archive_auto_skill("auto/dup-skill") is True
    # Re-create the slug (its live path is now free) and archive again.
    _mk(loader, "dup-skill", created_days_ago=0)
    assert loader.archive_auto_skill("auto/dup-skill") is True
    slugs = {a["slug"] for a in loader.list_archived_auto_skills()}
    # Both copies survive — the original was not clobbered.
    assert "dup-skill" in slugs
    assert "dup-skill-2" in slugs


def test_lifecycle_exempts_named_skill_from_cap(loader):
    """A skill named in `exempt` survives the max-N backstop even when it is
    brand-new and zero-hit (GPT MEDIUM: approve must not evict its own skill)."""
    for i in range(3):
        _mk(loader, f"cap-{i}", created_days_ago=0)
    res = _run(loader, max_auto_skills=2, exempt={"auto/cap-0"})
    live = {s["key"] for s in loader.list_auto_skills()}
    assert "auto/cap-0" in live
    assert res["capped"] >= 1


def _edit_skill_bytes(loader: SkillsLoader, name: str, edit) -> Path:
    skill_file = Path(loader._dir / name / "SKILL.md")
    # The writer uses the platform line ending (CRLF on Windows); start every
    # edit from LF so each test controls the bytes it asserts on.
    skill_file.write_bytes(edit(skill_file.read_bytes().replace(b"\r\n", b"\n")))
    return skill_file


def test_pin_keeps_an_indented_pinned_line_inside_a_block_scalar(loader):
    """Only the top-level key is the setting; an indented line is the author's prose."""
    name = _mk(loader, "prose", created_days_ago=1)
    prose = b"description: |\n  Steps for a skill.\n  pinned: keeps it out of the archive\n"
    skill_file = _edit_skill_bytes(
        loader, name, lambda raw: raw.replace(b"---\n", b"---\n" + prose, 1)
    )

    assert loader.set_pinned(name, True) is True

    raw = skill_file.read_bytes()
    assert b"  pinned: keeps it out of the archive\n" in raw
    assert raw.count(b"\npinned: true") == 1


def test_pin_keeps_crlf_line_endings(loader):
    name = _mk(loader, "crlf", created_days_ago=1)
    skill_file = _edit_skill_bytes(
        loader, name, lambda raw: raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    )

    assert loader.set_pinned(name, True) is True

    raw = skill_file.read_bytes()
    assert b"pinned: true\r\n" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")


@pytest.mark.parametrize("nl", [b"\n", b"\r\n"])
def test_pin_reads_a_file_with_a_byte_order_mark(loader, nl):
    name = _mk(loader, "bom", created_days_ago=1)
    skill_file = _edit_skill_bytes(
        loader, name, lambda raw: b"\xef\xbb\xbf" + raw.replace(b"\n", nl)
    )

    assert loader.set_pinned(name, True) is True

    raw = skill_file.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf---" + nl)
    assert nl + b"pinned: true" + nl in raw


def test_restart_keeps_a_use_past_the_ranking_ttl(loader, tmp_path):
    """A use 31-89 days old still holds off archival after a restart."""
    import json
    import time

    from kiro_crew.skill_usage import SkillUsageLedger

    _mk(loader, "monthly-close", created_days_ago=200)
    _mk(loader, "long-idle", created_days_ago=200)
    now = time.time()
    path = tmp_path / "skill-usage.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "keys": {},
                "last_used": {
                    "auto/monthly-close": now - 45 * 86400,
                    "auto/long-idle": now - 100 * 86400,
                },
            }
        )
    )
    # A fresh ledger over the file stands in for a gateway restart.
    loader._usage = SkillUsageLedger(path)
    counts = _run(loader)
    assert counts["archived"] == 1
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/monthly-close"]


def test_a_recreated_skill_is_not_aged_by_an_older_use(loader, tmp_path):
    """A use recorded before the skill's own creation does not anchor it."""
    import json
    import time

    from kiro_crew.skill_usage import SkillUsageLedger

    _mk(loader, "recreated", created_days_ago=1)
    path = tmp_path / "skill-usage.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "keys": {},
                "last_used": {"auto/recreated": time.time() - 200 * 86400},
            }
        )
    )
    loader._usage = SkillUsageLedger(path)
    counts = _run(loader)
    assert counts["archived"] == 0
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/recreated"]


def test_a_pass_on_a_still_building_catalog_archives_nothing(loader, monkeypatch):
    _mk(loader, "old-unused", created_days_ago=200)
    status = {"value": "building"}
    monkeypatch.setattr(loader, "catalog_status", lambda project_dir=None: status["value"])
    counts = _run(loader)
    assert counts["catalog_incomplete"] is True
    assert counts["archived"] == 0 and counts["checked"] == 0
    assert [s["key"] for s in loader.list_auto_skills()] == ["auto/old-unused"]

    status["value"] = "complete"
    counts = _run(loader)
    assert counts["catalog_incomplete"] is False
    assert counts["archived"] == 1


def test_a_build_that_publishes_after_an_empty_listing_is_listed_again(loader, monkeypatch):
    _mk(loader, "old-unused", created_days_ago=200)
    real = loader.list_auto_skills
    answers = [[]]
    monkeypatch.setattr(loader, "list_auto_skills", lambda: answers.pop() if answers else real())
    counts = _run(loader)
    assert counts["catalog_incomplete"] is False
    assert counts["checked"] == 1 and counts["archived"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("incomplete", [False, True])
async def test_the_hourly_pass_retries_soon_after_a_cold_catalog(tmp_path, monkeypatch, incomplete):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch

    from history_consolidation_retry_helpers import KEY, _make_consolidator, _seed_log

    from kiro_crew import history_consolidation

    # Every name of the time module, with a fixed wall clock; patched through the facade.
    clock = SimpleNamespace(**{**vars(time), "time": lambda: 1_000_000.0})
    monkeypatch.setattr(history_consolidation, "_time", clock)
    loader = MagicMock()
    loader.run_skill_lifecycle.return_value = {"archived": 0, "catalog_incomplete": incomplete}
    consolidator = _make_consolidator(_seed_log(tmp_path), skills_loader=loader)
    with patch.object(consolidator, "_call_llm", AsyncMock(return_value={"history_entry": "x"})):
        await consolidator._consolidate(KEY)
    assert loader.run_skill_lifecycle.call_count == 1
    assert consolidator._last_lifecycle == 1_000_000.0 - (3600 - 300 if incomplete else 0)
