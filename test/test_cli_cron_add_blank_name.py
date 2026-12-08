"""``kirocrew cron add`` refuses a blank job name, as the cron_add tool and the REST route do."""

from __future__ import annotations

import argparse
import json
from unittest.mock import patch

import pytest

from kiro_crew.cli_commands import _cron
from kiro_crew.config.loader import config_dir
from kiro_crew.cron_service.store_location import store_path


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (config_dir() / "crons").mkdir(parents=True)
    with patch("kiro_crew.cli_commands.sel"):
        yield


def _add(**overrides) -> argparse.Namespace:
    base = dict(
        cron_action="add",
        name="daily",
        message="check the version",
        every=3600,
        cron_expr=None,
        at=None,
        timezone="",
        channel=None,
        agent="",
        script="",
        shell_command="",
        timeout=None,
        timeout_secs=None,
        model="",
        persistent_session=True,
        minimal_context=False,
        hide_in_chat=False,
        silent=False,
        folder="",
        approval_mode="",
        managed_by=None,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _stored_names() -> list[str]:
    path = store_path(config_dir())
    if not path.exists():
        return []
    return [row["name"] for row in json.loads(path.read_text(encoding="utf-8"))["jobs"]]


@pytest.mark.parametrize("name", ["", "   ", "\t", "\u200b"])
def test_blank_name_is_refused_and_nothing_is_written(home, capsys, name):
    with pytest.raises(SystemExit) as exc:
        _cron(_add(name=name))
    assert exc.value.code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("Error: name is required")
    assert _stored_names() == []


@pytest.mark.parametrize("name", ["daily", "日報", "Año Nuevo", "two words"])
def test_named_job_is_still_added(home, capsys, name):
    _cron(_add(name=name))
    assert capsys.readouterr().out.startswith("Added job: ")
    assert _stored_names() == [name]


def test_blank_name_on_a_command_job_is_refused_too(home, capsys):
    with pytest.raises(SystemExit) as exc:
        _cron(_add(name="", message="", shell_command="echo hi"))
    assert exc.value.code == 1
    assert capsys.readouterr().err.startswith("Error: name is required")
    assert _stored_names() == []
