"""Expired pending skill candidates leave the queue on the periodic consolidation pass.

``skills.pending_ttl_days`` bounds the auto-skill review queue. The review-list read
prunes it, but a queue nobody opens would grow without bound, so the hourly lifecycle
step of a consolidation pass prunes it too. A candidate is aged by its directory mtime,
never by its ``created_at``.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from history_consolidation_retry_helpers import KEY, _make_consolidator, _seed_log

from kiro_crew import history as history_mod
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard.handlers import prompts as H
from kiro_crew.skills import AutoSkillProvenance, SkillsLoader

_DAY = 86400


@pytest.fixture()
def loader(tmp_path):
    return SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)


def _stage(loader, slug, age_days, *, created_at="2026-01-01T00:00:00+00:00"):
    loader.stage_skill_candidate(
        slug,
        description=f"desc {slug}",
        triggers=slug,
        procedure_md="## Steps\n\nrun it",
        provenance=AutoSkillProvenance(session_key="s", created_at=created_at),
    )
    # A just-staged directory's own mtime stands for "now", so no test clock is read.
    pdir = loader._pending_root() / slug
    aged = pdir.lstat().st_mtime - age_days * _DAY
    os.utime(pdir, (aged, aged))


def _pending(loader):
    return sorted(p["slug"] for p in loader.list_pending_skills())


def _write_config(skills: dict) -> None:
    (config_dir() / "config.json").write_text(json.dumps({"skills": skills}), encoding="utf-8")


async def _consolidate(consolidator, log):
    with (
        patch.object(consolidator, "_call_llm", AsyncMock(return_value={"history_entry": "done"})),
        patch.object(consolidator, "_run_skill_detection", AsyncMock()),
    ):
        await consolidator._consolidate(KEY)
    assert log.unconsolidated_count(KEY) == 0


async def _run_pass(loader, tmp_path, **kw):
    log = _seed_log(tmp_path)
    consolidator = _make_consolidator(log, skills_loader=loader, **kw)
    await _consolidate(consolidator, log)
    return consolidator, log


@pytest.mark.asyncio
@pytest.mark.parametrize("auto_create", [False, True])
async def test_the_periodic_pass_prunes_an_expired_candidate_and_keeps_a_young_one(
    loader, tmp_path, auto_create
):
    _stage(loader, "expired-cand", 31)
    _stage(loader, "young-cand", 29)
    await _run_pass(loader, tmp_path, auto_skills_enabled=auto_create)
    assert _pending(loader) == ["young-cand"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ttl", "kept_days", "pruned_days"),
    [
        (7, 5, 8),
        # Below 1 the config clamps to 1 day, so a fresh candidate is never removed.
        (0, 0, 2),
        (-3, 0, 2),
        # A value that is not a number reads as the default, 30.
        ("soon", 29, 31),
    ],
)
async def test_the_periodic_pass_reads_the_configured_ttl(
    loader, tmp_path, ttl, kept_days, pruned_days
):
    _write_config({"pending_ttl_days": ttl})
    _stage(loader, "kept-cand", kept_days)
    _stage(loader, "pruned-cand", pruned_days)
    await _run_pass(loader, tmp_path)
    assert _pending(loader) == ["kept-cand"]


@pytest.mark.asyncio
@pytest.mark.parametrize("created_at", ["", "not-a-date", "1970-01-01T00:00:00+00:00"])
async def test_created_at_does_not_age_a_candidate(loader, tmp_path, created_at):
    _stage(loader, "fresh-cand", 0, created_at=created_at)
    _stage(loader, "expired-cand", 31, created_at=created_at)
    await _run_pass(loader, tmp_path)
    assert _pending(loader) == ["fresh-cand"]


@pytest.mark.asyncio
async def test_an_empty_queue_is_a_quiet_pass(loader, tmp_path):
    await _run_pass(loader, tmp_path)
    assert _pending(loader) == []


@pytest.mark.asyncio
async def test_the_prune_runs_with_the_hourly_lifecycle_step_only(loader, tmp_path, monkeypatch):
    prune = MagicMock(wraps=loader.prune_pending)
    monkeypatch.setattr(loader, "prune_pending", prune)
    consolidator, log = await _run_pass(loader, tmp_path)
    with history_mod.allow_on_loop_persist():
        log.append(KEY, "user", "one more")
    await _consolidate(consolidator, log)
    assert prune.call_count == 1


@pytest.mark.asyncio
async def test_a_prune_that_raises_does_not_fail_the_pass(loader, tmp_path, monkeypatch):
    prune = MagicMock(side_effect=OSError("disk gone"))
    monkeypatch.setattr(loader, "prune_pending", prune)
    await _run_pass(loader, tmp_path)
    prune.assert_called_once_with(30)


@pytest.mark.asyncio
async def test_the_pass_skips_a_candidate_it_cannot_remove(loader, tmp_path, monkeypatch, caplog):
    from kiro_crew.skill_runtime import auto_skills

    for slug in ("aaa-first", "zzz-second"):
        _stage(loader, slug, 31)
    real_rmtree = auto_skills.shutil.rmtree

    def _rmtree(path, *args, **kwargs):
        if Path(path).name == "aaa-first":
            raise PermissionError(13, "Permission denied", str(path))
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(auto_skills.shutil, "rmtree", _rmtree)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.skills"):
        await _run_pass(loader, tmp_path)
    assert _pending(loader) == ["aaa-first"]
    assert "Could not prune expired pending skill aaa-first: PermissionError" in caplog.text


@pytest.mark.asyncio
async def test_a_candidate_approved_after_the_listing_is_left_alone(loader, tmp_path, monkeypatch):
    _stage(loader, "approved-cand", 31, created_at=AutoSkillProvenance.now_iso())
    listed = loader.list_pending_skills()
    assert loader.approve_pending_skill_checked("approved-cand") == "auto/approved-cand"
    # The pass lists the queue, then the reviewer's approve lands before its removal.
    monkeypatch.setattr(loader, "list_pending_skills", lambda: listed)
    await _run_pass(loader, tmp_path)
    assert (loader._dir / "auto" / "approved-cand" / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_the_review_list_read_still_prunes(loader):
    _stage(loader, "expired-cand", 31)
    _stage(loader, "young-cand", 1)
    state = SimpleNamespace(context_builder=SimpleNamespace(skills=loader))
    request = SimpleNamespace(app={"state": state}, match_info={}, query={})
    resp = await H.api_skills_pending(request)
    assert [p["slug"] for p in json.loads(resp.body.decode())["pending"]] == ["young-cand"]
