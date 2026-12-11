"""A script cron whose function is ``async def`` fails its run instead of reading as ok.

The launcher calls the function without awaiting it, so for an ``async def`` the call
only builds a coroutine and none of the body runs. The launcher refuses that shape
before the call, and the gateway records the error envelope as a failed run.

The case drives the real launcher in one interpreter child, the only child this
module starts, on its own worker.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import kiro_crew.cron_script as cron_script
from kiro_crew.config.paths import data_home
from kiro_crew.cron_script import run_script_sandboxed

pytestmark = pytest.mark.xdist_group(name="cron_script_async_function")


def test_an_async_def_function_is_a_failed_run_not_ok(monkeypatch):
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", src_dir + (os.pathsep + existing if existing else ""))
    monkeypatch.setattr(cron_script, "wrap_argv", lambda argv, **_k: (list(argv), None))
    crons = data_home() / "crons"
    crons.mkdir(parents=True, exist_ok=True)
    script = crons / "async_run.py"
    script.write_text(
        "async def run(ctx):\n    ctx.notify('never sent')\n",
        encoding="utf-8",
    )

    result = run_script_sandboxed(f"{script}:run", "async-function", "")

    assert result["status"] == "error", result
    assert result["error"] == "Function is async def; use a plain def"
