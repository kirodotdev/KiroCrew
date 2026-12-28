"""The cloud UI's colour decision: ``TERM=dumb`` is plain text, an empty ``NO_COLOR`` is unset.

``ui._ENABLE_COLOR`` is bound at import, so each case imports it in a fresh child
whose stdout reports a POSIX terminal.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PROBE = (
    "import sys; sys.stdout.isatty = lambda: True\n"
    "import kiro_crew.platform_compat_runtime as r; r.IS_WINDOWS = False\n"
    "from kiro_crew.cloud import ui; print(ui._ENABLE_COLOR)"
)


def _color(env_extra: dict[str, str]) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("NO_COLOR", "TERM")}
    env.update(env_extra)
    out = subprocess.run(
        [sys.executable, "-c", _PROBE],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    return out.stdout.strip()


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "True"),
        ({"NO_COLOR": ""}, "True"),
        ({"NO_COLOR": "1"}, "False"),
        ({"TERM": "dumb"}, "False"),
        ({"TERM": "xterm-256color"}, "True"),
    ],
)
def test_color_follows_no_color_and_term(env, expected):
    assert _color(env) == expected
