"""A file-only ``kirocrew app`` command refuses in the sandbox before it changes anything.

With no gateway answering, enable, disable and uninstall register or remove the app's
cron jobs in the store, which a sandboxed process cannot write. The refusal has to come
first, so an app is never left enabled without its jobs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from cli_commands_coverage_helpers import _ns

from kiro_crew import cli_commands as cc


@pytest.fixture(autouse=True)
def _sandboxed_without_a_gateway() -> Any:
    with (
        patch("kiro_crew.cli_commands._run_app_action_through_gateway", return_value=False),
        patch("kiro_crew.cli_commands._set_folded_app_switch", return_value=False),
        patch("kiro_crew.sandbox_launch_mark.launched_in_sandbox", return_value=True),
    ):
        yield


def test_enable_of_an_app_with_crons_refuses_before_it_is_enabled(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(
            "kiro_crew.apps.bridges._admitted_app_cron_defs",
            return_value=([{"name": "tick"}], Path("/nonexistent")),
        ),
        patch("kiro_crew.cli_commands.enable_app") as enable,
        patch("kiro_crew.cli_commands.register_app") as register,
        patch("kiro_crew.cli_commands._register_app_crons_to_scheduler") as crons,
    ):
        with pytest.raises(SystemExit) as exc:
            cc._handle_app(_ns(app_action="enable", name="demo"))
    assert exc.value.code == 1
    assert "cannot run inside the agent sandbox" in capsys.readouterr().err
    enable.assert_not_called()
    register.assert_not_called()
    crons.assert_not_called()


@pytest.mark.parametrize("action", ["disable", "uninstall"])
def test_removal_of_an_app_that_owns_jobs_refuses_before_anything_changes(
    action: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with (
        patch(
            "kiro_crew.cron_service.store._read_job_records",
            return_value=([{"id": "a1", "created_by": "app:demo"}], True),
        ),
        patch("kiro_crew.cli_commands._cleanup_app_crons_from_scheduler") as cleanup,
        patch("kiro_crew.cli_commands.disable_app") as disable,
        patch("kiro_crew.cli_commands.deregister_app") as deregister,
    ):
        with pytest.raises(SystemExit) as exc:
            cc._handle_app(_ns(app_action=action, name="demo", purge_data=False))
    assert exc.value.code == 1
    assert "cannot run inside the agent sandbox" in capsys.readouterr().err
    cleanup.assert_not_called()
    disable.assert_not_called()
    deregister.assert_not_called()


def test_an_app_with_no_crons_is_not_refused() -> None:
    with (
        patch(
            "kiro_crew.apps.bridges._admitted_app_cron_defs",
            return_value=([], Path("/nonexistent")),
        ),
        patch("kiro_crew.cli_commands._register_unrecorded_builtin"),
        patch("kiro_crew.cli_commands.enable_app") as enable,
        patch("kiro_crew.cli_commands.register_app"),
        patch("kiro_crew.cli_commands._register_app_crons_to_scheduler"),
        patch("kiro_crew.cli_commands._warn_hooks_need_restart"),
        patch("kiro_crew.cli_commands.sel"),
    ):
        enable.return_value = type(
            "R", (), {"ok": True, "error": "", "error_code": "", "message": "enabled demo"}
        )()
        cc._handle_app(_ns(app_action="enable", name="demo"))
    enable.assert_called_once()
