"""The ``off-settings`` guard of ``rf_switch_guards.py``: off, the served settings are
main's plus the switch's own key.

The settings paths a switch-off interpreter at the head serves (``SCHEMA_REGISTRY``
filtered by ``config.schema.served``) against every path of main's ``SCHEMA_REGISTRY``
at ``MAIN_BASE``, both read live, no frozen list. They must differ by exactly
``OFF_SETTINGS_EXTRA`` (exception S1): one more path, so a second one goes red.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_PROBE = """
import json, sys
from kiro_crew.config.schema import SCHEMA_REGISTRY
try:
    from kiro_crew.config.schema import served
except ImportError:  # main's schema serves every entry
    served = None
print(json.dumps(sorted(e.path for e in SCHEMA_REGISTRY if served is None or served(e.path))))
"""


def off_setting_paths(src: Path, home: Path, timeout: float = 180.0) -> set[str]:
    """The settings paths a fresh switch-off interpreter on *src* serves."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    env.update(
        {
            "KIROCREW_HOME": str(home),
            "KIROCREW_RUNTIME_FABRIC": "0",
            "PYTHONPATH": str(src),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(home),
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"off-settings probe exited {proc.returncode}: {proc.stderr[-2000:]}")
    return set(json.loads(proc.stdout.strip().splitlines()[-1]))


def judge_off_settings(
    head_off: set[str], main_paths: set[str], extra: frozenset[str]
) -> list[str]:
    """One line per difference that is not exactly *extra* added."""
    out = [f"served off, not by main: {p}" for p in sorted(head_off - main_paths - extra)]
    out += [f"served by main, not off: {p}" for p in sorted(main_paths - head_off)]
    out += [f"ruled extra not served off: {p}" for p in sorted(extra - head_off)]
    out += [f"ruled extra already on main: {p}" for p in sorted(extra & main_paths)]
    return out
