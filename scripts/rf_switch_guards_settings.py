"""Siblings of ``rf_switch_guards.py``: the ``off-settings`` guard, whether this clone
holds ``MAIN_BASE``, and which main each CLI arm reads.

``off-settings``: off, the served settings are main's plus the switch's own key.

The settings paths a switch-off interpreter at the head serves (``SCHEMA_REGISTRY``
filtered by ``config.schema.served``) against every path of main's ``SCHEMA_REGISTRY``
at the main the tree holds (``rf_switch_guards_merge.main_in_tree``), both read live, no
frozen list. They must differ by exactly ``OFF_SETTINGS_EXTRA`` (exception S1): one more
path, so a second one goes red.

``MAIN_BASE``: CI's backend-test checks out the merge with depth 2, so the pin is there
only when it is main's tip. A check of the pin asks :func:`main_present` first and, when
it is absent, says so (:func:`main_missing`) instead of passing or going red. git runs
with ``GIT_NO_LAZY_FETCH=1``: a promisor clone would otherwise try a network fetch for
each missing object.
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


def main_present(rev: str, repo: Path) -> bool:
    """True when this clone holds commit *rev*; False only when it lacks it and is a
    shallow clone (CI's depth-2 merge). Any other answer raises with git's stderr, so a
    git error is red, never a skip. No fetch."""

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=60,
            check=False,
        )

    if (found := git("cat-file", "-e", f"{rev}^{{commit}}")).returncode == 0:
        return True
    shallow = git("rev-parse", "--is-shallow-repository")
    if shallow.returncode == 0 and shallow.stdout.strip() == "true":
        return False
    raise RuntimeError(f"MAIN_BASE {rev} cannot be read here: {found.stderr}{shallow.stderr}")


def main_missing(rev: str) -> str:
    """The one line a check that reads main gives when *rev* is absent."""
    return (
        f"MAIN_BASE {rev} is not in this clone (a shallow checkout, such as CI's "
        "depth-2 merge, holds only the merge and its parents): main is not read"
    )


def refuse_without_main(rev: str, repo: Path, spec: str) -> int | None:
    """For a CLI arm that reads main: None when *rev* is here, else print one line (the
    shallow skip, or git's error, then the *spec* section) and give the exit code 2."""
    try:
        if main_present(rev, repo):
            return None
        print(f"{main_missing(rev)} ({spec})")
    except RuntimeError as exc:
        print(f"{exc} ({spec})")
    return 2


def reads_tree_main(guard: str, against_base: bool) -> bool:
    """Whether a CLI arm compares the tree with main, so reads the main the tree holds
    (``rf_switch_guards_merge.main_in_tree``) and refuses where it cannot be named."""
    return guard in {"off-settings", "main-tests"} or (guard == "off-start" and against_base)


def needs_main(guard: str, main: str | None, base: str) -> str | None:
    """The pinned sha a projection arm reads (``--main``, else MAIN_BASE *base*), or None
    for an arm that reads no pin."""
    return (main or base) if guard in {"off-projection", "pin"} else None


def off_settings_cli(
    src: Path, repo: Path, base: str, extra: frozenset[str], extract, spec: str
) -> int:
    """``off-settings``: main's src at *base* archived, both sides probed off. A red
    summary names the *spec* section."""
    import tempfile

    import rf_switch_guards_rows as rows  # the CLI put this folder on sys.path

    with tempfile.TemporaryDirectory(prefix="rf-guard-settings-") as tmp:
        (home := Path(tmp) / "home").mkdir()
        extract(base, Path(tmp), ["src"])
        head, main = off_setting_paths(src, home), off_setting_paths(Path(tmp) / "src", home)
    if head is None or main is None:
        lines = ["off-settings: a probe printed no settings paths"]
    else:
        lines = judge_off_settings(head, main, extra)
    lines_out = list(lines)
    if row := rows.off_settings_hint(repo, lines):
        lines_out.append(row)
    hint = f"; what this guard proves and how to clear it: {spec}" if lines else ""
    print("\n".join(lines_out) + f"\nGuard off-settings: {len(lines)} finding(s){hint}")
    return 1 if lines else 0


def off_setting_paths(src: Path, home: Path, timeout: float = 180.0) -> set[str] | None:
    """The settings paths a fresh switch-off interpreter on *src* serves; None when it
    printed nothing."""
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
    lines = proc.stdout.strip().splitlines()
    return set(json.loads(lines[-1])) if lines else None


def judge_off_settings(
    head_off: set[str], main_paths: set[str], extra: frozenset[str]
) -> list[str]:
    """One line per difference that is not exactly *extra* added."""
    out = [f"served off, not by main: {p}" for p in sorted(head_off - main_paths - extra)]
    out += [f"served by main, not off: {p}" for p in sorted(main_paths - head_off)]
    out += [f"ruled extra not served off: {p}" for p in sorted(extra - head_off)]
    out += [f"ruled extra already on main: {p}" for p in sorted(extra & main_paths)]
    return out
