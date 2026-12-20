"""Read a pinned main value live from main when the tree holds a main other than the pin.

CI runs the merge commit whose first parent is main's tip and second parent this PR's
head; a merge-queue commit has main as its first parent too, and a branch that merged
main past ``MAIN_BASE`` holds a newer main than the pin. A pin of main's value taken at
our last re-pin goes red in each of them whenever main changed that value since, though
nothing of ours did. So, when ``rf_switch_guards_merge.main_past_pin`` names that main, a
test compares our off value with main's value read there; otherwise (the tree holds the
pinned main) it keeps its hard-coded pin.

Landed mode (M1). After this PR lands, main holds the guard rows file and ``main_parent()``
returns None; off equals main by construction then, so a pin of main's value finds no bug
and would only fire on a legal later edit of main's. :func:`static_pin` skips a mismatch
naming the landing (``rf_switch_guards_merge.unnamed_main``), and likewise where the main
the tree holds cannot be named at all (no main ref). The contract:
docs/system-specs/modules/platform-context.md#runtime-fabric-switch.

git runs with ``GIT_NO_LAZY_FETCH=1``, so a test never reaches the network. In a
blobless clone (CI's new-test stability job checks out with ``filter: blob:none``) a
blob of main's that git cannot serve skips the test with that reason, as
``rf_switch_guards_settings.main_missing`` does for a shallow clone; any other git
failure stays red with git's stderr.

Written exception S16, widened: at a depth-1 checkout of CI's merge (CI's macOS job) the
first parent is not in the clone, so main cannot be read and a test falls back to its
pin while the tree holds main's newest value. There, and only there
(``rf_switch_guards_merge.merge_parent_missing``), a value that does not match its pin
is not judged (:func:`static_pin` skips it with the reason); an equal value passes, and
the depth-2 jobs (Linux, Windows) judge the rest.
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


def _merge_module():
    path = Path(__file__).resolve().parent.parent / "scripts" / "rf_switch_guards_merge.py"
    spec = importlib.util.spec_from_file_location("rf_switch_guards_merge", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pinned_main() -> str:
    """``MAIN_BASE`` from the guard data beside this module, read as text."""
    text = Path(__file__).with_name("runtime_fabric_guard_data.py").read_text(encoding="utf-8")
    found = re.search(r'^MAIN_BASE = "(\w+)"', text, re.M)
    assert found is not None
    return found.group(1)


def main_parent() -> str | None:
    """Main's sha when the tree holds a main other than ``MAIN_BASE`` (CI's merge of this
    PR into main, a merge-queue commit, a merge of main past the pin), else None."""
    return _merge_module().main_past_pin(REPO, _pinned_main())


def _shown(ours, pin) -> str:
    if isinstance(ours, dict) and isinstance(pin, dict):
        keys = sorted(k for k in ours.keys() | pin.keys() if ours.get(k) != pin.get(k))
        return f"keys {', '.join(map(str, keys))}"
    text = repr(ours)
    return text if len(text) <= 120 else text[:117] + "..."


def static_pin(ours, pin, what: str):
    """*pin*, the value a test compares *ours* with when :func:`main_parent` is None. A
    mismatch is not judged, and skips naming *what*, the value and the reason, at a
    depth-1 checkout of CI's merge (S16), once this PR has landed, and where the main the
    tree holds cannot be named (M1). Everywhere else the caller's assert judges it, and
    the failing test's captured output names the spec section."""
    if ours == pin:
        return pin
    merge = _merge_module()
    if (why := merge.merge_parent_missing(REPO)) is not None:
        pytest.skip(
            f"S16: {what} is {_shown(ours, pin)}, not its pin, and {why}: nothing in this "
            "clone tells main's edit from ours; the depth-2 jobs (Linux, Windows) judge it "
            f"({merge.SPEC})"
        )
    if (why := merge.unnamed_main(REPO, _pinned_main())) is not None:
        pytest.skip(
            f"{what} is {_shown(ours, pin)}, not its pin, and {why}: a pin of main's value "
            f"is not judged here ({merge.SPEC})"
        )
    # The caller's assert fails next; its report shows this captured line.
    print(f"static pin: {what} is {_shown(ours, pin)}, not its pin ({merge.SPEC})")
    return pin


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


def main_value(tmp_path: Path, script: str, pin: str, *args: str, ours: str, what: str) -> str:
    """*pin* outside CI's merge into main (through :func:`static_pin`, so a depth-1 merge
    skips a mismatch of *ours*); in it, *script*'s stripped stdout run on main's ``src``
    at that first parent (``run_python``)."""
    rev = main_parent()
    if rev is None:
        return static_pin(ours, pin, what)
    src = main_src(rev, tmp_path / "main_tree")
    return run_python(src, tmp_path / "main", script, *args).strip()
