"""What ``kirocrew run`` prints of model-written text: the text, with no terminal control codes.

The run's fakes and fixture are the ones ``test_cli_server_more_coverage_lifecycle.py``
pins ``_run_task`` with.
"""

import argparse
import asyncio

import pytest
from test_cli_server_more_coverage_lifecycle import (  # noqa: F401 -- the fixture is requested by name
    _Result,
    _spec,
    taskrunner_env,
)

from kiro_crew import cli_server


def test_model_written_text_reaches_the_console_as_plain_text(
    taskrunner_env, tmp_path, capsys  # noqa: F811
) -> None:
    # A plan step title or a step's error is model-written: a clipboard write
    # (OSC 52), a colour code or a carriage return in it must not reach the console.
    osc52 = "\x1b]52;c;aGFybWxlc3MtdGVzdC1zdHJpbmc="
    error = f"Task 1 failed: {osc52}\x07boom\r\nsee the log"
    taskrunner_env["install_runner"](_Result("failed", error=error))
    args = argparse.Namespace(
        spec=str(_spec(tmp_path)), no_test=True, fresh=False, timeout=0, name=""
    )
    with pytest.raises(SystemExit):
        asyncio.run(cli_server._run_task(args))
    assert "\n❌ Task failed (demo): Task 1 failed: boom\nsee the log\n" in capsys.readouterr().err
    body = f"1 task(s):\n  1. Step one \x1b[31mRED\x1b[0m\rOVER\n  2. Step two {osc52}\x1b\\ ok"
    asyncio.run(taskrunner_env["runner_kwargs"]["on_notify"](f"Step one {osc52}\x07 done", body))
    assert capsys.readouterr().out == (
        "\nStep one  done\n  1 task(s):\n  1. Step one REDOVER\n  2. Step two  ok\n"
    )
