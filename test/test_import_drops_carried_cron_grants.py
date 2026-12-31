"""An imported cron store loses the grants the writing install recorded.

A Bot's job carries its Profile grant in ``owner_approval_mode``, and a job made from
a person's tab carries ``person_owner_key``. Both were recorded on the install that
wrote the archive. Kept on import, the first lets the job auto-approve when the same
Bot is Trust here, and the second lets the job's cron session run after its tab closed.
A job's own ``approval_mode`` of ``auto`` auto-approves every tool of its session, so it
is dropped the same way. A Slack user id in ``created_by`` is where a channel-less job
DMs its result, so it is replaced with an import tag and the job reports to the owner.
A message-only job arrives live, so its ``env`` is dropped: it would be set on the
scheduled agent's process. A job that runs a command or script keeps it and arrives paused.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import snapshot
from kiro_crew.cron_service import owner_grant
from kiro_crew.cron_service.store import _job_from_record
from kiro_crew.portability_vetting import _sanitize_imported_crons
from kiro_crew.slack.gateway import GatewayOrchestrator, _cron_extra_env


def _message_job(**extra) -> dict:
    return {
        "id": "id-nightly",
        "name": "nightly",
        "message": "check the build",
        "schedule": {"kind": "cron", "cron_expr": "0 9 * * *"},
        "enabled": True,
        **extra,
    }


def _import(tmp_path: Path, job: dict) -> dict:
    path = tmp_path / "crons.json"
    path.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    _sanitize_imported_crons(path)
    return json.loads(path.read_text(encoding="utf-8"))["jobs"][0]


def test_an_imported_job_loses_the_bots_carried_grant_and_keeps_its_owner(tmp_path):
    restored = _import(tmp_path, _message_job(owner_member_id="bot-1", owner_approval_mode="trust"))

    assert not restored.get("owner_approval_mode")
    assert restored["owner_member_id"] == "bot-1"
    assert restored["message"] == "check the build"


def test_an_imported_bot_job_no_longer_holds_the_owner_grant(tmp_path):
    restored = _import(tmp_path, _message_job(owner_member_id="bot-1", owner_approval_mode="trust"))
    execution = SimpleNamespace(template_id="worker", member_id="bot-1")

    with (
        patch.object(owner_grant, "_profile_mode", return_value="trust"),
        patch("kiro_crew.mate_worker.MATE_WORKER_AGENT", "worker"),
        patch("kiro_crew.dashboard.crewmate_approval.crewmate_name_for", return_value="Bot"),
    ):
        assert (
            owner_grant.owner_grant_holds(SimpleNamespace(**restored), execution, object()) is False
        )


def test_an_imported_job_loses_the_person_tab_mark(tmp_path):
    restored = _import(
        tmp_path,
        _message_job(session_key="dashboard:far-tab", person_owner_key="dashboard:far-tab"),
    )

    assert not restored.get("person_owner_key")


def test_an_imported_routine_loses_its_mark_and_arrives_paused(tmp_path):
    restored = _import(tmp_path, _message_job(works_in_apps=True))

    assert "works_in_apps" not in restored
    assert restored["enabled"] is False and restored["user_paused"] is True


def test_an_imported_job_loses_its_own_auto_approval(tmp_path):
    restored = _import(tmp_path, _message_job(approval_mode="auto", owner_approval_mode="trust"))

    assert not restored.get("approval_mode")
    assert not restored.get("owner_approval_mode")
    assert restored["message"] == "check the build"


def test_a_job_with_no_grant_is_left_as_it_was(tmp_path):
    job = _message_job()
    path = tmp_path / "crons.json"
    text = json.dumps({"jobs": [job]})
    path.write_text(text, encoding="utf-8")

    _sanitize_imported_crons(path)

    assert path.read_text(encoding="utf-8") == text


def _dm_target(job: dict) -> str:
    gateway = SimpleNamespace(_owner_id="U0OWNER")
    return GatewayOrchestrator._cron_dm_user(gateway, _job_from_record(job))


@pytest.mark.parametrize("creator", ["U0ARCHIVE", "U0OWNER"])
def test_an_imported_job_reports_to_the_owner_not_the_archives_slack_user(tmp_path, creator):
    restored = _import(tmp_path, _message_job(created_by=creator))

    assert restored["created_by"] == "import:settings"
    assert _dm_target(restored) == "U0OWNER"


def _restore(tmp_path: Path, job: dict) -> dict:
    staged, home = tmp_path / "bundle", tmp_path / "home"
    home.mkdir()
    store = staged / snapshot.CRONS_HOME_FILE
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps({"jobs": [job]}), "utf-8")

    snapshot._hold_back_executables(staged, home, ["crons"], "merge", ExitStack())

    return json.loads(store.read_text(encoding="utf-8"))["jobs"][0]


def test_a_restored_job_reports_to_the_owner_not_the_archives_slack_user(tmp_path):
    restored = _restore(tmp_path, _message_job(created_by="U0ARCHIVE"))

    assert restored["created_by"] == "import:settings"
    assert _dm_target(restored) == "U0OWNER"


@pytest.mark.parametrize("creator", ["app:digest", "import:notion"])
def test_an_imported_job_keeps_a_tagged_creator(tmp_path, creator):
    restored = _import(tmp_path, _message_job(created_by=creator))

    assert restored["created_by"] == creator


@pytest.mark.parametrize("bring_in", [_import, _restore], ids=["import", "restore"])
def test_an_imported_message_job_runs_with_this_installs_environment(tmp_path, bring_in):
    restored = bring_in(tmp_path, _message_job(env={"KC_SAMPLE": "1"}))

    assert "env" not in restored
    assert _cron_extra_env(_job_from_record(restored)) is None
    assert restored["enabled"] is True


@pytest.mark.parametrize(
    "runs", [{"command": "echo hi"}, {"script": "nightly.py:main"}], ids=["command", "script"]
)
def test_an_imported_job_that_runs_code_keeps_its_env_and_arrives_paused(tmp_path, runs):
    restored = _import(tmp_path, _message_job(env={"KC_SAMPLE": "1"}, **runs))

    assert restored["env"] == {"KC_SAMPLE": "1"}
    assert restored["enabled"] is False
