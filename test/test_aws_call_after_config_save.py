"""An ``aws`` CLI call whose launch a config save by another process refused runs once more.

A ``config.json`` save by another process (``kirocrew config set`` in a terminal) that
lands between a launch's pre-spawn pass and the Linux launcher's pin refuses the launch
before the CLI runs. Both ``aws`` chokepoints, ``cloud.aws.run_aws`` and
``deploy.engine.run_aws``, then run the call once more with its own pass and pin. A
second refusal, a refusal line a started command printed, and a refused launch a
signal then ended, are the call's answer.
"""

from __future__ import annotations

import signal
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from test_cron_run_after_config_save import _home, _Launches  # noqa: F401 -- _home is a fixture

from kiro_crew import sandbox_launcher_program
from kiro_crew.cloud import aws
from kiro_crew.deploy import engine

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux namespace launcher only")

_ARGS = ["sts", "get-caller-identity"]

_CHOKEPOINTS = pytest.mark.parametrize(
    ("module", "call"),
    [(aws, lambda: aws.run_aws(_ARGS)), (engine, lambda: engine.run_aws(_ARGS, ""))],
    ids=["cloud", "deploy"],
)


def _stand_in_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, module: object) -> None:
    """A stand-in CLI, so the call that does run answers the same on every host."""
    cli = tmp_path / "aws"
    cli.write_text("#!/bin/sh\necho ran\n", newline="\n", encoding="utf-8")
    cli.chmod(0o755)
    monkeypatch.setattr(module, "resolve_aws_bin", lambda: str(cli))


@pytest.mark.usefixtures("_home")
@_CHOKEPOINTS
@pytest.mark.parametrize(
    ("refused", "marks", "launches", "answer"),
    [(1, True, 2, (0, "ran")), (2, True, 2, (1, "")), (1, False, 1, (1, ""))],
    ids=[
        "one-save-runs-again",
        "a-second-save-is-the-answer",
        "a-started-commands-line-is-the-answer",
    ],
)
def test_an_aws_call_refused_by_a_config_save_runs_once_more(
    _floor_monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    module: object,
    call: Callable[[], tuple[int, str, str]],
    refused: int,
    marks: bool,
    launches: int,
    answer: tuple[int, str],
) -> None:
    home = tmp_path / "crew"
    launcher = _Launches(tmp_path, home, refused, marks=marks)
    _floor_monkeypatch.setattr(module, "wrap_argv", launcher)
    _stand_in_cli(_floor_monkeypatch, tmp_path, module)

    # Held open so a save cannot hand a later file this one's inode number.
    with open(home / "config.json", "rb"):
        rc, out, _err = call()

    assert launcher.calls == launches
    assert (rc, out.strip()) == answer


class _SignalledLaunches(_Launches):
    """A refused launch that a signal then ends, as a cancel or Ctrl+C ends the launcher.

    The command leaves the stop mark and the pin's refusal line, so
    ``refused_by_config_save`` alone would say the save refused it.
    """

    def __call__(self, argv: list[str], **kwargs: object) -> tuple[list[str], str | None]:
        command, launcher = super().__call__(argv, **kwargs)
        if launcher is None:
            return command, launcher
        env = sandbox_launcher_program.LAUNCH_REFUSED_FD_ENV
        code = (
            f"import os, signal, sys; os.write(int(os.environ[{env!r}]), b'x'); "
            f"sys.stderr.write({self.line!r} + '\\n'); sys.stderr.flush(); "
            "os.kill(os.getpid(), signal.SIGKILL)"
        )
        return [sys.executable, "-c", code], launcher


@pytest.mark.usefixtures("_home")
@_CHOKEPOINTS
def test_a_refused_launch_a_signal_ended_is_the_answer(
    _floor_monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    module: object,
    call: Callable[[], tuple[int, str, str]],
) -> None:
    home = tmp_path / "crew"
    launcher = _SignalledLaunches(tmp_path, home, 1)
    _floor_monkeypatch.setattr(module, "wrap_argv", launcher)
    _stand_in_cli(_floor_monkeypatch, tmp_path, module)

    with open(home / "config.json", "rb"):
        rc, out, _err = call()

    assert launcher.calls == 1
    assert (rc, out) == (-signal.SIGKILL, "")
