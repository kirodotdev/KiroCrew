"""What the ``mcp-dashboard`` handler module loads, in a fresh interpreter.

Every chat starts ``mcp-dashboard`` and loads its handlers right after the list, so
whatever they import is paid once per chat. The ``kiro_crew.validation`` facade imports
every one of its owners: the cron schemas with ``croniter``, ``pytz`` and ``dateutil``
(about 2.7 MB RSS). The handlers read the few names they need from the owners.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_mcp_listing_import_budget import _HANDLER_PROBE, _MARK
from test_mcp_slim_entry import _child_env

from kiro_crew import mcp_entry
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.xdist_group(name="mcp_listing_import_budget")

FORBIDDEN_IN_THE_DASHBOARD_HANDLERS = ("kiro_crew.validation", "croniter", "pytz", "dateutil")


def test_the_dashboard_handlers_do_not_load_the_validation_facade(tmp_path: Path) -> None:
    handler_module, _ = mcp_entry.SLIM_SERVERS["mcp-dashboard"]
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", _HANDLER_PROBE, handler_module],
        env=_child_env(tmp_path, KIROCREW_PROJECT_DIR=str(tmp_path)),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stderr.splitlines() if line.startswith(_MARK)]
    assert done.returncode == 0 and marked, done.stderr[-4000:]
    modules = set(json.loads(marked[-1][len(_MARK) :]))
    # The module that read the facade before is loaded, so the check reaches it.
    assert {handler_module, "kiro_crew.mcp_session_read_fit"} <= modules
    assert sorted(set(FORBIDDEN_IN_THE_DASHBOARD_HANDLERS) & modules) == []
