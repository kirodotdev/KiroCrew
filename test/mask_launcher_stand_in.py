"""A stand-in for the Windows harness mask's launcher, runnable on every platform.

It "labels" for a given time, writes the launcher's started line, then acts as the
child. In ``walks-again`` it then labels once more before it exits, as the keeper's
walk does when it runs while the child exits. :func:`install` points ``sandbox_windows.launches_mask`` at it.
"""

from __future__ import annotations

import sys

from kiro_crew import sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.sandbox_argv import _LAUNCHER_INTERPRETER_FLAGS

#: The launcher's started line as it reaches the gateway's reader.
STARTED_LINE = launcher.REFUSAL_PREFIX + "the harness started"

_SCRIPT = f"""
import sys, time
mode, labelling, output = sys.argv[1], float(sys.argv[2]), sys.argv[3]
time.sleep(labelling)
if mode == "refuse":
    sys.stderr.write({launcher.REFUSAL_PREFIX!r} + "1 hidden path(s) could not be protected\\n")
    sys.exit({launcher.EXIT_REFUSED})
if mode == "never-starts":
    time.sleep(300)
sys.stderr.write({STARTED_LINE!r} + "\\n")
sys.stderr.flush()
if mode == "hang":
    sys.stderr.write("child warning\\n")
    sys.stderr.flush()
    time.sleep(300)
sys.stderr.write("child warning\\n")
sys.stdout.write(output)
sys.stdout.flush()
if mode == "walks-again":
    time.sleep(labelling)
"""


def install(monkeypatch, folder):
    """Write the stand-in under *folder*; return a builder of its argv."""
    script = folder / "fake_launcher.py"
    script.write_text(_SCRIPT, encoding="utf-8")
    monkeypatch.setattr(sandbox_windows, "_launcher_path", lambda: str(script))

    def build(mode: str, *, output: str = "", labelling: float) -> list[str]:
        return [
            sys.executable,
            *_LAUNCHER_INTERPRETER_FLAGS,
            str(script),
            mode,
            str(labelling),
            output,
        ]

    return build
