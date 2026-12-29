"""Phase-0/1 test: cron.referenced_skill_names + lifecycle cron exemption."""

from __future__ import annotations

import json
import time

import pytest

from kiro_crew import cron as cron_mod
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.skills import SkillsLoader


def test_referenced_skill_names_reads_dollar_tokens(tmp_path, monkeypatch):
    monkeypatch.setattr(cron_mod, "config_dir", lambda: tmp_path)
    (tmp_path / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / _CRONS_FILE).write_text(
        json.dumps(
            {
                "version": 1,
                "jobs": [
                    {"id": "1", "name": "j1", "message": "run $deploy-helper now"},
                    {"id": "2", "name": "j2", "message": "$plan\u0301 $planReview $plan\u00e9"},
                    {"id": "3", "name": "j3", "message": "use $auto/rotate-logs please"},
                ],
            }
        ),
        encoding="utf-8",
    )
    refs = cron_mod.referenced_skill_names()
    assert "deploy-helper" in refs
    assert "auto/rotate-logs" in refs and "rotate-logs" in refs
    assert "plan" not in refs, "a longer word names no skill"


def test_referenced_skill_names_missing_file_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(cron_mod, "config_dir", lambda: tmp_path)
    assert cron_mod.referenced_skill_names() == set()


def test_referenced_skill_names_survives_every_corruption_class(tmp_path, monkeypatch):
    """Corrupt stores must not raise into the skill lifecycle.

    This reader shares `_read_job_records` with the doctor scan, so each call site
    asserts the corruption classes itself. The positive control first makes a later
    empty set the guard, not a token-matching regression.
    """
    monkeypatch.setattr(cron_mod, "config_dir", lambda: tmp_path)
    store = tmp_path / _CRONS_FILE
    store.parent.mkdir(parents=True, exist_ok=True)

    store.write_text(
        json.dumps({"jobs": [{"id": "1", "name": "j", "message": "run $deploy-helper"}]}),
        encoding="utf-8",
    )
    assert "deploy-helper" in cron_mod.referenced_skill_names(), "positive control"

    for payload in (
        b"not json",
        b"[]",
        b'{"jobs": null}',
        b'{"jobs": ["junk", 3]}',
        b'{"jobs": [{"id": "a", "message": "\xff\xfe"}]}',
        ("[" * 100_000 + "]" * 100_000).encode(),
    ):
        store.write_bytes(payload)
        assert cron_mod.referenced_skill_names() == set(), f"raised/leaked on {payload[:24]!r}"


def test_a_record_with_a_non_text_message_does_not_drop_other_jobs_skills(tmp_path, monkeypatch):
    """The store keeps a malformed record; it must not empty the protected-skill set."""
    monkeypatch.setattr(cron_mod, "config_dir", lambda: tmp_path)
    jobs = [
        {"id": "bad", "name": "b", "message": 5},
        {"id": "1", "name": "j", "message": "run $deploy-helper"},
    ]
    (tmp_path / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / _CRONS_FILE).write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
    assert "deploy-helper" in cron_mod.referenced_skill_names()


@pytest.mark.parametrize(("message", "kept"), [("run $handoff", True), ("run $other", False)])
def test_a_job_that_names_a_skill_by_its_own_name_keeps_it(tmp_path, monkeypatch, message, kept):
    monkeypatch.setattr(cron_mod, "config_dir", lambda: tmp_path)
    (tmp_path / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
    jobs = {"version": 1, "jobs": [{"id": "1", "name": "j", "message": message}]}
    (tmp_path / _CRONS_FILE).write_text(json.dumps(jobs), encoding="utf-8")
    skill = tmp_path / "skills" / "auto" / "nightly-report" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: Handoff\ndescription: d\nsource: auto\n"
        "created_at: 2020-01-01T00:00:00+00:00\n---\nbody\n",
        encoding="utf-8",
    )
    loader = SkillsLoader(tmp_path / "skills", install_builtins=False)
    try:
        assert bool(loader.resolve_dollar_skills(message)) is kept
        loader.run_skill_lifecycle(
            max_auto_skills=0,
            stale_after_days=1,
            archive_after_days=2,
            now=time.time() + 90 * 86400,
        )
        assert skill.exists() is kept
    finally:
        loader.close()
