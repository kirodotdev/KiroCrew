"""Read a pinned main value live from main when CI tests the merge of this PR into main.

CI runs the merge commit whose first parent is main's tip and second parent this PR's
head. A pin of main's value taken at our last merge with main goes red there whenever
main changes that value after it, though nothing of ours did. So, when
``rf_switch_guards_merge.merge_main`` names that first parent, a test compares our off
value with main's value read from that parent; otherwise it keeps its hard-coded pin.
After this PR lands, main holds the guard rows file, ``main_parent()`` returns None, and
every pin is a plain ratchet again.
"""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import tarfile
from pathlib import Path

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO = Path(__file__).resolve().parent.parent


def main_parent() -> str | None:
    """Main's sha when HEAD is CI's merge of this PR into main, else None."""
    path = REPO / "scripts" / "rf_switch_guards_merge.py"
    spec = importlib.util.spec_from_file_location("rf_switch_guards_merge", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.merge_main(REPO)


def _git_bytes(*args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout


def main_file(rev: str, rel: str) -> bytes:
    """The bytes of *rel* (a repo path) in main's tree at *rev*."""
    return _git_bytes("show", f"{rev}:{rel}")


def main_src(rev: str, dest: Path) -> Path:
    """Main's ``src/kiro_crew`` at *rev* unpacked under *dest* (its built web assets
    left out); returns the folder to put on ``PYTHONPATH``."""
    data = _git_bytes("archive", "--format=tar", rev, "src/kiro_crew", ":!src/kiro_crew/static")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")
    return dest / "src"


def run_python(src: Path, tmp_path: Path, script: str, *args: str) -> str:
    """*script*'s stdout with *src* on ``PYTHONPATH``, as a fresh process on a fresh
    home runs it: ``HOME`` and ``KIROCREW_HOME`` empty folders under *tmp_path*, no
    other ``KIROCREW_*``, ``KIRO_HOME`` or ``XDG_*`` from this process."""
    import sys

    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    for name in ("KIRO_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        env.pop(name, None)
    home = tmp_path / "person"
    home.mkdir(parents=True)
    env["HOME"] = env["USERPROFILE"] = str(home)
    env["KIROCREW_HOME"] = str(tmp_path / "crew")
    env["PYTHONPATH"] = str(src)
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout


def main_value(tmp_path: Path, script: str, pin: str, *args: str) -> str:
    """*pin* outside CI's merge into main; in it, *script*'s stripped stdout run on main's
    ``src`` at that first parent (``run_python``)."""
    rev = main_parent()
    if rev is None:
        return pin
    src = main_src(rev, tmp_path / "main_tree")
    return run_python(src, tmp_path / "main", script, *args).strip()
