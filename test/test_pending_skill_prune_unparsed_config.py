"""The pending-skill prune removes no candidate by age while a config file does not parse.

``KiroCrewConfig.load()`` answers a ``config.json`` or ``config.local.json`` that is
present but does not read or parse with the declared defaults, where
``skills.pending_ttl_days`` is 30. Two callers prune the review queue by that setting:
the review-list read and the hourly lifecycle step of a consolidation pass. Both go
through ``kiro_crew.skills.prune_pending_by_ttl``. The owner's TTL below is 365 days and
the staged candidate is 100 days old, so a prune by the defaults would remove it.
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

from kiro_crew.dashboard.handlers import prompts as H
from kiro_crew.skills import AutoSkillProvenance, SkillsLoader

_DAY = 86400
_OWNER_TTL = 365
_AGE_DAYS = 100
_PHRASE = "a config file does not read or parse"
_CALLERS = ["review-list", "hourly-step"]


def _point_home_at(
    monkeypatch: pytest.MonkeyPatch, home: Path, base: str, local: str | None
) -> None:
    """Make *home* the data home with *base* as ``config.json`` and *local* as the overlay."""
    import kiro_crew.config.paths as paths
    from kiro_crew import memory_stores
    from kiro_crew.config.loader import _invalidate_config_cache

    home = home.resolve()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(base, encoding="utf-8", newline="\n")
    if local is not None:
        (home / "config.local.json").write_text(local, encoding="utf-8", newline="\n")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None)
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    monkeypatch.setattr(memory_stores, "_DECLARED_MEMO", None)
    _invalidate_config_cache()


def _ttl(days: int) -> str:
    return json.dumps({"skills": {"pending_ttl_days": days}})


def _torn(text: str) -> str:
    return text[:-1] + ",}"


@pytest.fixture()
def loader(tmp_path: Path) -> SkillsLoader:
    made = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    made.stage_skill_candidate(
        "old-cand",
        description="made-up candidate",
        triggers="made-up",
        procedure_md="## Steps\n\nrun it",
        provenance=AutoSkillProvenance(session_key="s", created_at="2026-01-01T00:00:00+00:00"),
    )
    # A just-staged directory's own mtime stands for "now", so no test clock is read.
    pdir = made._pending_root() / "old-cand"
    aged = pdir.lstat().st_mtime - _AGE_DAYS * _DAY
    os.utime(pdir, (aged, aged))
    return made


def _pending(loader: SkillsLoader) -> list[str]:
    return sorted(p["slug"] for p in loader.list_pending_skills())


def _on_disk(loader: SkillsLoader) -> list[str]:
    return sorted(p.name for p in loader._pending_root().iterdir())


async def _call(caller: str, loader: SkillsLoader, tmp_path: Path) -> None:
    """Run one prune through *caller*: the review-list read or the hourly step."""
    if caller == "review-list":
        state = SimpleNamespace(context_builder=SimpleNamespace(skills=loader))
        request = SimpleNamespace(app={"state": state}, match_info={}, query={})
        assert (await H.api_skills_pending(request)).status == 200
        return
    log = _seed_log(tmp_path)
    consolidator = _make_consolidator(log, skills_loader=loader)
    with (
        patch.object(consolidator, "_call_llm", AsyncMock(return_value={"history_entry": "done"})),
        patch.object(consolidator, "_run_skill_detection", AsyncMock()),
    ):
        await consolidator._consolidate(KEY)


def _kept(loader: SkillsLoader) -> bool:
    return _pending(loader) == ["old-cand"] and _on_disk(loader) == ["old-cand"]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", _CALLERS)
@pytest.mark.parametrize("torn_file", ["config.json", "config.local.json"])
async def test_an_old_candidate_stays_while_a_config_file_does_not_parse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    loader: SkillsLoader,
    caller: str,
    torn_file: str,
) -> None:
    owner = _ttl(_OWNER_TTL)
    layers = (_torn(owner), None) if torn_file == "config.json" else ("{}", _torn(owner))
    _point_home_at(monkeypatch, tmp_path / "home", *layers)

    await _call(caller, loader, tmp_path)

    assert _kept(loader)


@pytest.mark.asyncio
async def test_the_review_list_read_keeps_an_old_candidate_while_config_local_json_does_not_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader
) -> None:
    _point_home_at(monkeypatch, tmp_path / "home", "{}", _torn(_ttl(_OWNER_TTL)))

    await _call("review-list", loader, tmp_path)

    assert _kept(loader)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", _CALLERS)
@pytest.mark.parametrize(("days", "kept"), [(_OWNER_TTL, True), (30, False)])
async def test_control_a_parseable_config_decides_the_prune(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    loader: SkillsLoader,
    caller: str,
    days: int,
    kept: bool,
) -> None:
    _point_home_at(monkeypatch, tmp_path / "home", _ttl(days), None)

    await _call(caller, loader, tmp_path)

    assert _kept(loader) is kept
    assert (_pending(loader) == []) is (not kept)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", _CALLERS)
async def test_control_a_home_with_no_config_file_prunes_by_the_default_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader, caller: str
) -> None:
    home = tmp_path / "home"
    _point_home_at(monkeypatch, home, "{}", None)
    (home.resolve() / "config.json").unlink()

    await _call(caller, loader, tmp_path)

    assert _pending(loader) == []
    assert _on_disk(loader) == []


def test_control_the_loader_prunes_by_the_ttl_its_caller_gives_in_an_unparsed_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader
) -> None:
    _point_home_at(monkeypatch, tmp_path / "home", _torn(_ttl(_OWNER_TTL)), None)

    assert loader.prune_pending(30) == 1

    assert _on_disk(loader) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", _CALLERS)
async def test_the_prune_runs_again_once_the_file_is_fixed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader, caller: str
) -> None:
    home = tmp_path / "home"
    _point_home_at(monkeypatch, home, "{}", _torn(_ttl(30)))

    await _call(caller, loader, tmp_path)
    assert _kept(loader)

    (home / "config.local.json").write_text(_ttl(30), encoding="utf-8", newline="\n")
    await _call(caller, loader, tmp_path)

    assert _pending(loader) == []
    assert _on_disk(loader) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", _CALLERS)
async def test_a_torn_overlay_holds_the_prune_even_when_config_json_has_the_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader, caller: str
) -> None:
    _point_home_at(monkeypatch, tmp_path / "home", _ttl(30), _torn(_ttl(_OWNER_TTL)))

    await _call(caller, loader, tmp_path)

    assert _kept(loader)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", _CALLERS)
async def test_a_config_local_json_that_links_to_no_file_keeps_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader, caller: str
) -> None:
    from kiro_crew.testing.links import make_dir_link

    home = tmp_path / "home"
    _point_home_at(monkeypatch, home, _ttl(30), None)
    target = home.resolve() / "moved-away"
    target.mkdir()
    make_dir_link(home.resolve() / "config.local.json", target)
    target.rmdir()
    assert os.path.lexists(home / "config.local.json") and not (home / "config.local.json").exists()

    await _call(caller, loader, tmp_path)

    assert _kept(loader)


def test_prune_pending_by_ttl_prunes_nothing_and_skips_the_loader_on_an_unparsed_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader
) -> None:
    from kiro_crew.skills import prune_pending_by_ttl

    _point_home_at(monkeypatch, tmp_path / "home", _torn(_ttl(_OWNER_TTL)), None)
    prune = MagicMock(wraps=loader.prune_pending)
    monkeypatch.setattr(loader, "prune_pending", prune)

    assert prune_pending_by_ttl(loader) == 0

    prune.assert_not_called()
    assert _kept(loader)


@pytest.mark.parametrize(("days", "count"), [(_OWNER_TTL, 0), (30, 1)])
def test_prune_pending_by_ttl_hands_the_configured_ttl_to_the_loader_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader, days: int, count: int
) -> None:
    from kiro_crew.skills import prune_pending_by_ttl

    _point_home_at(monkeypatch, tmp_path / "home", _ttl(days), None)
    prune = MagicMock(wraps=loader.prune_pending)
    monkeypatch.setattr(loader, "prune_pending", prune)

    assert prune_pending_by_ttl(loader) == count

    prune.assert_called_once_with(days)


def test_prune_pending_by_ttl_logs_one_info_line_when_it_prunes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader, caplog
) -> None:
    from kiro_crew.skills import prune_pending_by_ttl

    _point_home_at(monkeypatch, tmp_path / "home", _torn(_ttl(_OWNER_TTL)), None)
    with caplog.at_level(logging.INFO, logger="kiro_crew.skills"):
        prune_pending_by_ttl(loader)

    named = [r for r in caplog.records if r.name == "kiro_crew.skills" and _PHRASE in r.message]
    assert [r.levelno for r in named] == [logging.INFO]


def test_prune_pending_by_ttl_logs_nothing_about_the_config_when_it_parses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: SkillsLoader, caplog
) -> None:
    from kiro_crew.skills import prune_pending_by_ttl

    _point_home_at(monkeypatch, tmp_path / "home", _ttl(30), None)
    with caplog.at_level(logging.INFO, logger="kiro_crew.skills"):
        prune_pending_by_ttl(loader)

    assert not [r for r in caplog.records if _PHRASE in r.message]
