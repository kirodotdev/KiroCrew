"""Read a pinned main value live from main when CI tests the merge of this PR into main.

CI runs the merge commit whose first parent is main's tip and second parent this PR's
head. A pin of main's value taken at our last merge with main goes red there whenever
main changes that value after it, though nothing of ours did. So, when
``rf_switch_guards_merge.merge_main`` names that first parent, a test compares our off
value with main's value read from that parent; otherwise it keeps its hard-coded pin.
After this PR lands, main holds the guard rows file, ``main_parent()`` returns None, and
every pin is a plain ratchet again.

git runs with ``GIT_NO_LAZY_FETCH=1``, so a test never reaches the network. In a
blobless clone (CI's new-test stability job checks out with ``filter: blob:none``) a
blob of main's that git cannot serve skips the test with that reason, as
``rf_switch_guards_settings.main_missing`` does for a shallow clone; any other git
failure stays red with git's stderr.
"""

from __future__ import annotations

import importlib.util
import io
import os
import re
import subprocess
import tarfile
from pathlib import Path

import pytest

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


def _git(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )


#: git's two answers for a blob a partial clone lacks while lazy fetching is off:
#: ``archive`` names the object, ``show <rev>:<path>`` names the path.
_PROMISOR_MISS = re.compile(rb"could not fetch ([0-9a-f]{40,64}) from promisor remote")
_BAD_OBJECT = re.compile(rb"fatal: bad object (\S+:\S+)")


def _absent_blob(stderr: bytes) -> str | None:
    """The object id git could not read, when this is a partial clone whose tree names
    it and that lacks it; None for every other failure."""
    promisors = _git("config", "--get-regexp", r"^(extensions\.partialclone|remote\..*\.promisor)$")
    if not any(line and not line.endswith(b" false") for line in promisors.stdout.splitlines()):
        return None  # not a partial clone: a missing object is a real error
    if found := _PROMISOR_MISS.search(stderr):
        oid = found.group(1).decode("ascii")
    elif found := _BAD_OBJECT.search(stderr):
        named = _git("rev-parse", "--verify", "--quiet", found.group(1).decode("utf-8"))
        if named.returncode != 0:
            return None
        oid = named.stdout.decode("ascii").strip()
    else:
        return None
    return None if _git("cat-file", "-e", oid).returncode == 0 else oid


def _git_bytes(*args: str) -> bytes:
    done = _git(*args)
    if done.returncode == 0:
        return done.stdout
    if (oid := _absent_blob(done.stderr)) is not None:
        pytest.skip(
            f"main's blob {oid} is not in this blobless clone and lazy fetching is off "
            f"(git {args[0]}): main is not read"
        )
    raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout, done.stderr)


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
