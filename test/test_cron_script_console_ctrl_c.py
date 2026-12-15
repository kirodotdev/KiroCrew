"""A cron script child gets its own Windows process group, away from console Ctrl+C.

Windows ignores ``start_new_session``, so without ``CREATE_NEW_PROCESS_GROUP`` a
script child shares the gateway's console group and a Ctrl+C typed there kills it
with ``STATUS_CONTROL_C_EXIT``. The script spawn must pass the flag through
``popen_limited``; command crons never spawn on Windows. The flag is 0 on POSIX,
so the test pins a stand-in value to see it reach the spawn on every OS.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import cron_script, platform_compat
from kiro_crew.cron_script import run_script_sandboxed
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The real Windows value; any non-zero stand-in would do.
_FLAG = 0x200


@pytest.fixture
def windows_group_flag(monkeypatch):
    monkeypatch.setattr(platform_compat, "CREATE_NEW_PROCESS_GROUP", _FLAG)
    return _FLAG


def _fake_proc(stdout: str) -> MagicMock:
    proc = MagicMock()
    proc.returncode = 0
    proc.communicate.return_value = (stdout, "")
    return proc


def test_a_script_child_is_spawned_in_its_own_process_group(windows_group_flag):
    seen: dict[str, object] = {}

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return _fake_proc('__t__:{"status": "ok"}')

    with (
        patch.object(cron_script, "_new_envelope_tag", return_value="__t__:"),
        patch.object(cron_script, "resolve_script_path", return_value=("/f.py", "run")),
        patch.object(cron_script, "wrap_argv", return_value=(["true"], None)),
        patch.object(cron_script, "_resolve_internal_secret", return_value="s"),
        patch.object(cron_script, "popen_limited", side_effect=fake_popen),
    ):
        result = run_script_sandboxed("/f.py:run", "job-g", "", timeout=FALLBACK_TIMEOUT_SECS)

    assert result == {"status": "ok"}
    # The child is also created suspended on Windows, until it joins the agent job.
    assert seen.get("creationflags") == windows_group_flag | cron_script._suspended_creation_flag()
    assert seen.get("start_new_session") is True


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX value only")
def test_posix_spawns_pass_no_creation_flags():
    # Popen refuses a non-zero creationflags on POSIX, so the real value must be 0 there.
    assert platform_compat.CREATE_NEW_PROCESS_GROUP == 0
