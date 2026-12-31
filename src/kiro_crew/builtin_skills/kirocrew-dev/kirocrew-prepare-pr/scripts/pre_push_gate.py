#!/usr/bin/env python3
"""pre_push_gate.py - an optional, advisory pre-push gate runner.

Runs every check of ``gate_map.json`` the diff can fail, several at a time within the
memory and the processors that are free (``_gate_runs.py``), prints every failure at once,
and records a proof for the exact tree it checked: ``<git-dir>/
prepare-pr-gate-proof.json``. It prints the ``Gate proof:`` line a PR body may carry.
The whole output of a gate that did not pass is in ``<git-dir>/prepare-pr-gate-logs/``.

Nothing here refuses a push. No hook calls it, no CI job fails when its line is
absent. CI stays the authority: a local run cannot reproduce CI on every machine (a
tool that is not installed, another operating system, no network), so a skip is a
recorded fact with a code, never a refusal. The one check that can fail is a ``Gate proof:``
line that contradicts the recorded proof (``diff_signals.py --check-body``, exit 25).

Skip codes: ``tool-missing:<tool>``, ``unsupported-os`` and ``low-memory`` (written by
this runner), ``no-network``, ``red-on-base:<sha>``, and
``other:<30 or more characters>``. A skip is given with ``--skip GATE=CODE``.

The proof is written only when no gate failed and every gate that did not run has a
skip code. It names a committed tree, so the run refuses (51) while the working tree has
uncommitted changes, and writes nothing if HEAD or the tree changes during the run.
``--working-tree`` checks the uncommitted changes too and writes no proof; ``--only``
runs the named gates again after a fix and writes no proof.
Without a merge base every gate runs, not only those the diff touches.

Usage:  python3 pre_push_gate.py [--base B] [--skip GATE=CODE ...] [--jobs N]
        python3 pre_push_gate.py --working-tree [--only GATE ...]
        python3 pre_push_gate.py --list | --verify | --test
Exit:   0 proof written (or found), or every gate passed | 50 a gate failed | 51 a gate
        could not run and no skip covers it, or the tree is dirty or changed during the
        run | 52 --verify found no proof for this tree | 2 environment / usage
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
MAP_PATH = os.path.join(HERE, "gate_map.json")
PROOF_FILENAME = "prepare-pr-gate-proof.json"
LOG_DIRNAME = "prepare-pr-gate-logs"
PASSED_FILENAME = "prepare-pr-gate-passed.json"
PROOF_VERSION = 1

EXIT_OK = 0
EXIT_ENV = 2
EXIT_FAILED = 50
EXIT_UNRUNNABLE = 51
EXIT_NO_PROOF = 52

# One gate may run this long; a hung tool is a failure to report, not a wait.
GATE_TIMEOUT_S = 1800
# Lines of a failed gate's output kept in the report; its log has the rest.
_TAIL_LINES = 25
# The same when the output names the failed tests: those lines say more than the last ones.
_TAIL_LINES_NAMED = 8
# A per-file command longer than this runs on the whole tree instead: Windows refuses a
# command line of 32,767 characters.
_FILES_CHARS = 24_000
# A gate that passed in less time than this runs again on the same content: repeating it
# costs nothing, and what it reads beside the content (an installed package) can change.
_REUSE_SECONDS = 3
_INDEX_PREFIX = "prepare-pr-gate-index-"
_OLD_INDEX_SECONDS = 24 * 3600
# How pytest-xdist, black and vitest are told how many workers to start, each with the most it
# may get. vitest's is the `maxWorkers` of website/vite.config.ts, which the variable replaces.
_WORKER_CAPS = {
    "PYTEST_XDIST_AUTO_NUM_WORKERS": sys.maxsize,
    "BLACK_NUM_WORKERS": sys.maxsize,
    "VITEST_MAX_WORKERS": 3,
}


def _sibling(filename: str, name: str) -> Any:
    """``filename`` beside this script, loaded by path and without writing bytecode."""
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError("cannot import kirocrew-prepare-pr sibling " + filename)
    module = importlib.util.module_from_spec(spec)
    writes_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes_bytecode
    return module


# argv[0] resolution and the batch-launcher guard ``git_argv`` applies.
_tool_argv = _sibling("_tool_argv.py", "_prepare_pr_gate_tool_argv")
# How --base is read, the same in every prepare-pr script.
_base_ref = _sibling("_base_ref.py", "_prepare_pr_gate_base_ref")
# A timed run that a launcher's child cannot hold past its timeout on Windows.
_bounded_run = _sibling("_bounded_run.py", "_prepare_pr_gate_bounded_run")
# Which gates run at the same time.
_gate_runs = _sibling("_gate_runs.py", "_prepare_pr_gate_runs")

SKIP_CODE = re.compile(
    r"^(?:tool-missing:[\w.+-]+|no-network|unsupported-os|low-memory|red-on-base:[0-9a-f]{7,40}"
    r"|other:\S.{28,}\S)$"
)
# The capture ends on a non-space, so the trailing ``\s*`` is the only reader
# of the whitespace after it: a lazy capture beside ``\s*$`` rescanned that run
# once per captured character. A tail of whitespace alone still yields the one
# character the lazy form took, so every match is unchanged.
PROOF_LINE = re.compile(
    r"^Gate proof:\s*tree\s+(?P<tree>[0-9a-f]{12});\s*ran\s+(?P<ran>\d+);"
    r"\s*skipped\s+(?P<skipped>\S(?:.*\S)?|[^\S\n](?=\n*\Z))\s*$"
)


def run(
    args: list[str],
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    timeout: int = 0,
):
    """Run a command; return (rc, stdout, stderr). Never raises. Nothing it started
    outlives its timeout (``GATE_TIMEOUT_S`` when none is given) or an interrupted run."""
    timeout = timeout or GATE_TIMEOUT_S
    try:
        done = _bounded_run.run(
            args,
            tree=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=cwd,
            timeout=timeout,
        )
        return done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired as exc:
        parts: tuple[Any, Any] = (exc.stdout, exc.stderr)  # text here, whatever typeshed says
        written = "".join(part for part in parts if isinstance(part, str))
        return 124, written, "\ntimed out after {} s".format(timeout)
    except OSError as exc:
        return 127, "", "{}: {}".format(args[0], exc)


# Git config this runner must not inherit. Listing keys one by one leaks: the next key is
# always missing. So the answers do not rest on the overrides alone:
#   * every call runs ``git -C <toplevel>``, so the current directory (and with it
#     ``diff.relative``, which strips a subdirectory from paths) never matters;
#   * the changed paths come from ``diff-tree``, a plumbing command that reads no porcelain
#     display config, and the dirty check from ``status --porcelain=v1 -z``, whose format is
#     fixed (root-relative, never colored or quoted);
#   * ``-c`` on the command line beats every config file and an ancestor's ``git -c``, and
#     covers the keys that still reach those commands.
# test_prepare_pr_pre_push_gate.py (HOSTILE_GIT_CONFIG) pins this against the ``diff.*``,
# ``status.*`` and ``core.*`` keys of ``git help --config`` that can change the output. ``core.autocrlf`` is left alone on purpose: it decides whether a
# line-ending-only difference is a change, and git's own commit and status already agree.
# ``.git/info/exclude`` cannot be overridden: a file it hides is not seen as untracked.
_GIT_NEUTRAL = [
    "-c",
    "status.showUntrackedFiles=all",
    "-c",
    "status.renames=false",
    "-c",
    "status.relativePaths=false",
    "-c",
    "diff.renames=false",
    "-c",
    "diff.relative=false",
    "-c",
    "diff.ignoreSubmodules=none",
    "-c",
    "color.ui=never",
    "-c",
    "core.quotepath=true",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.untrackedCache=false",
    "-c",
    "core.ignoreStat=false",
    # Empty, not ``os.devnull``: git skips an excludes path it cannot open, on every OS, but
    # refuses a device file, and on Windows ``os.devnull`` is the ``nul`` device.
    "-c",
    "core.excludesFile=",
]
# Variables that point git at a different repository, index or object store. A pre-push hook
# sets some of them; a proof about the repository in the current directory must not use them.
_GIT_LOCATION_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)


def clean_environ() -> dict[str, str]:
    """This process's environment without the variables that retarget git."""
    return {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}


def git_argv(args: list[str], top: str | None = None) -> list[str]:
    """``git -C <top>`` with the config overrides above, then ``args``.

    git is resolved by ``_tool_argv.resolve``; OSError when it must not run.
    """
    argv, refused = _tool_argv.resolve(["git", *(["-C", top] if top else []), *_GIT_NEUTRAL, *args])
    if refused:
        raise OSError(refused[2])
    return argv


def _git_stdout(args: list[str], top: str | None) -> bytes:
    try:
        done = _bounded_run.run(
            git_argv(args, top), capture_output=True, timeout=GATE_TIMEOUT_S, env=clean_environ()
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("git {} could not run: {}".format(args[0], exc)) from exc
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip()
        raise ValueError("git {} failed ({}): {}".format(args[0], done.returncode, detail))
    return done.stdout


def toplevel() -> str:
    """The work tree's root, asked from the current directory: the one call without ``-C``."""
    return os.fsdecode(_git_stdout(["rev-parse", "--show-toplevel"], None)).removesuffix("\n")


def git_bytes(args: list[str], top: str | None = None) -> bytes:
    """Stdout of ``git -C <toplevel> <args>`` as bytes; a failing git is an error.

    Run from the work tree's root whatever the current directory is. Paths come back as bytes
    because a file name is not text: git quotes a non-ASCII name unless the listing is
    NUL-separated (``-z``), and a name may hold spaces or newlines.

    ``top`` is the root one run of ``main`` asked for, handed down so each read is one git
    start; without it the root is asked from the current directory. It is an argument and
    never a module value: one process may run ``main`` in two repositories.
    """
    return _git_stdout(args, top or toplevel())


def git_line(args: list[str], top: str | None = None) -> str:
    """One value git prints (a sha, a directory): only the final newline is removed."""
    return os.fsdecode(git_bytes(args, top)).removesuffix("\n")


def git_paths(args: list[str], top: str | None = None) -> list[str]:
    """Paths from a ``-z`` listing, split on NUL and decoded the way the OS names files."""
    return [os.fsdecode(name) for name in git_bytes(args, top).split(b"\0") if name]


def load_map(path: str | None = None) -> dict[str, Any]:
    """The gate map, checked for the fields the runner and the CI pin rely on."""
    with open(path or MAP_PATH, encoding="utf-8") as handle:
        data = json.load(handle)
    ids = set()
    for gate in data["gates"]:
        for key in ("id", "cmd", "ci"):
            if key not in gate:
                raise ValueError("gate {!r} has no {!r}".format(gate.get("id"), key))
        if gate["id"] in ids:
            raise ValueError("gate id {!r} is listed twice".format(gate["id"]))
        if "needs" in gate and gate["needs"] not in ids:
            # In list order, so two gates cannot wait for each other.
            raise ValueError(
                "gate {!r} needs {!r}, which is not listed before it".format(
                    gate["id"], gate["needs"]
                )
            )
        ids.add(gate["id"])
    alone = {gate["id"] for gate in data["gates"] if gate.get("alone")}
    if any(gate.get("needs") in alone for gate in data["gates"]):
        # It starts when every other gate has ended, so nothing can wait for it.
        raise ValueError("a gate needs one that runs alone")
    for entry in data["ci_only"]:
        if not entry.get("reason") or not entry.get("needle"):
            raise ValueError("ci_only {!r} needs a needle and a reason".format(entry.get("id")))
    return data


def select(gates: list[dict[str, Any]], paths: list[str] | None) -> list[dict[str, Any]]:
    """Gates whose path patterns match a changed path; a gate with none always runs.

    ``paths`` of None means the changed paths are unknown: every gate is chosen.
    """
    chosen = []
    for gate in gates:
        patterns = gate.get("paths")
        if (
            paths is None
            or not patterns
            or any(re.search(p, path) for p in patterns for path in paths)
        ):
            chosen.append(gate)
    return chosen


def unavailable(gate: dict[str, Any], paths: list[str] | None = None, top: str = "") -> str:
    """A skip code this runner writes for a gate it cannot run here, or ''."""
    systems = gate.get("os")
    if systems and not any(sys.platform.startswith(s) for s in systems):
        return "unsupported-os"
    if gate.get("arch") and platform.machine() not in gate["arch"]:
        return "unsupported-os"
    tool = gate.get("tool")
    if tool and shutil.which(tool) is None:
        return "tool-missing:" + tool
    install = gate.get("install")
    if install and not os.path.isdir(os.path.join(top, install["dir"])):
        # A diff the install is for has to have it, so there the gate runs and says so.
        if not any(re.search(install["required_for"], path) for path in paths or ()):
            return "tool-missing:" + os.path.basename(install["dir"])
    return ""


def wrong_module(gate: dict[str, Any], top: str) -> str:
    """Why this interpreter cannot give CI's answer for a Python tool, or ''.

    A missing one is not a skip: the usual cause is the wrong interpreter, which has none
    of them, and a run that skipped every linter and every test would still be green.
    Another version of black, isort, flake8 or mypy reports what CI does not, and misses
    what CI does.
    """
    module = gate.get("module", "")
    if module and importlib.util.find_spec(module) is None:
        return (
            "{} is not installed for {}. Start this script with the Python of your "
            "development environment, or install the tools there: uv pip install --group dev"
        ).format(module, sys.executable)
    if not gate.get("pinned"):
        return ""
    try:
        with open(os.path.join(top, "pyproject.toml"), encoding="utf-8") as handle:
            pin = re.search(r'"{}==([^"\s;]+)'.format(re.escape(module)), handle.read())
        installed = importlib.metadata.version(module)
    except (OSError, importlib.metadata.PackageNotFoundError):
        return ""
    if pin is None or pin[1] == installed:
        return ""
    return "{} {} is installed and this repository pins {}: uv pip install --group dev".format(
        module, installed, pin[1]
    )


def _argv(tokens: list[str], values: dict[str, str], files: list[str] | None = None) -> list[str]:
    """``tokens`` with ``{py}``, ``{base}``, ``{threads}`` and ``{files}`` filled in."""
    argv: list[str] = []
    for token in tokens:
        if token == "{files}":
            argv += files or []
        else:
            argv.append(values.get(token, token))
    return argv


# Colour codes, and the two blocks pytest prints after the reason a run failed.
_COLOUR_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_NOISE_RE = re.compile(
    r"^=+ (?:warnings summary|slowest \d+ durations).*\n(?:(?!=+ ).*\n)*", re.MULTILINE
)


# How pytest and vitest name a failed test. A gate that runs both ends with only one's.
_FAILED_TEST_RE = re.compile(r"^(?:FAILED|ERROR) \S+(?:::| - )| FAIL  \S")
# Pytest's own lines for what an assertion found: a ratchet names the file only there.
_REASON_RE = re.compile(r"^E {3,}\S")
_REASON_LINES = 12


def _tail(text: str) -> str:
    """What says why a gate failed: pytest's first reasons, the tests it names, then the last
    lines. Its log has the rest."""
    plain = _NOISE_RE.sub("", _COLOUR_RE.sub("", text.rstrip() + "\n"))
    lines = plain.rstrip().splitlines()
    names = any(_FAILED_TEST_RE.match(line) for line in lines)
    last = lines[-(_TAIL_LINES_NAMED if names else _TAIL_LINES) :]
    named = [line for line in dict.fromkeys(lines[: -len(last)]) if _FAILED_TEST_RE.match(line)]
    more = len(named) - _TAIL_LINES
    if more > 0:
        named = named[:_TAIL_LINES] + ["... and {} more".format(more)]
    reasons = [line for line in lines[: -len(last)] if _REASON_RE.match(line)]
    return "\n".join(reasons[:_REASON_LINES] + named + last)


def changed_files(gate: dict[str, Any], paths: list[str] | None, top: str) -> list[str] | None:
    """The changed files a per-file gate has to read, or None when it must read the tree.

    flake8, isort and eslint judge one file at a time, and the base passed them, so a
    finding can only be in a changed file. That stops being true when the diff changes
    what the tool reads as its rules (``whole``), or when the changed paths are unknown.
    """
    spec = gate.get("files")
    if spec is None or paths is None:
        return None
    if any(re.search(p, path) for p in spec["whole"] for path in paths):
        return None
    folder = gate["cwd"] + "/" if gate.get("cwd") else ""
    names = [
        path.removeprefix(folder)
        for path in paths
        if path.startswith(folder)
        and any(re.search(p, path) for p in spec["match"])
        and os.path.isfile(os.path.join(top, path))
    ]
    return names if sum(map(len, names)) <= _FILES_CHARS else None


# What a check that reads `git diff` text needs, whatever the developer's git config says: a
# colour code or another prefix before each line, and its patterns match nothing.
_GATE_GIT_CONFIG = (
    ("color.ui", "never"),
    ("color.diff", "never"),
    ("color.grep", "never"),
    ("core.quotePath", "true"),
    ("diff.algorithm", "default"),
    ("diff.mnemonicPrefix", "false"),
    ("diff.noprefix", "false"),
    ("diff.renames", "true"),
)


def _with_git_config(env: dict[str, str]) -> dict[str, str]:
    """``env`` with those keys behind the ones it already passes to git."""
    inherited = env.get("GIT_CONFIG_COUNT", "")
    first = int(inherited) if inherited.isdigit() else 0
    env = {**env, "GIT_CONFIG_COUNT": str(first + len(_GATE_GIT_CONFIG))}
    for number, (key, value) in enumerate(_GATE_GIT_CONFIG, first):
        env["GIT_CONFIG_KEY_{}".format(number)] = key
        env["GIT_CONFIG_VALUE_{}".format(number)] = value
    return env


def _gate_env(
    gate: dict[str, Any], base_sha: str, threads: int, base_name: str = ""
) -> dict[str, str]:
    env = clean_environ()
    if base_name:
        # Several checks find their own base, from the variable CI sets.
        env["GITHUB_BASE_REF"] = base_name
    # The developer's own diff tool prints no hunks, so a check would find no added line.
    env.pop("GIT_EXTERNAL_DIFF", None)
    env.pop("GIT_DIFF_OPTS", None)
    if gate.get("module") != "pytest":
        # Python on Windows writes to a pipe in the ANSI code page, and a check that prints
        # the symbol it found ends with a UnicodeEncodeError instead of its answer.
        env["PYTHONIOENCODING"] = "utf-8"
    if gate.get("base_env"):
        env[gate["base_env"]] = base_sha
    if "threads" in gate:
        for name, most in _WORKER_CAPS.items():
            # A tighter cap the caller set stays.
            inherited, cap = env.get(name, ""), min(threads, most)
            keep = inherited.isdigit() and 1 <= int(inherited) <= cap
            env[name] = inherited if keep else str(cap)
    return env


def _reads_base(gate: dict[str, Any]) -> bool:
    """Whether the gate compares with the merge base: by variable, by argument, or by
    finding it on its own (``reads_base``)."""
    commands = gate["cmd"] if isinstance(gate["cmd"][0], list) else [gate["cmd"]]
    told = gate.get("base_env") or gate.get("reads_base")
    return bool(told) or any("{base}" in command for command in commands)


def seed_cache(gate: dict[str, Any], top: str) -> None:
    """Give a work tree without a tool's cache the newest one of its sibling work trees.

    A cold mypy run takes minutes and 4.5 GB, and a new work tree has no cache. mypy
    checks each entry against its source file, so another tree's cache is only a start.
    ``copy2`` keeps the times mypy compares.
    """
    name = gate.get("seed")
    if not name or os.path.exists(os.path.join(top, name)):
        return
    try:
        listing = git_paths(["worktree", "list", "--porcelain", "-z"], top)
        folders = [line[len("worktree ") :] for line in listing if line.startswith("worktree ")]
        found = [
            (max(entry.stat().st_mtime for entry in os.scandir(path)), path)
            for path in (os.path.join(folder, name) for folder in folders)
            if os.path.isdir(path) and os.listdir(path)
        ]
        if not found:
            return
        with tempfile.TemporaryDirectory(prefix=name + "-seed-", dir=top) as tmp:
            # Other gates read `git status` while this copy runs.
            with open(os.path.join(tmp, ".gitignore"), "w", encoding="utf-8") as handle:
                handle.write("*\n")
            copied = os.path.join(tmp, "copy")
            shutil.copytree(max(found)[1], copied, copy_function=shutil.copy2)
            os.rename(copied, os.path.join(top, name))  # rename-ok: only this call has it open
    except (OSError, ValueError, shutil.Error):
        return  # the tool then starts cold, as it did before


def _remove_old_indexes(git_dir: str) -> None:
    """Delete the index copies a killed run left, once no run can still be reading them."""
    for name in os.listdir(git_dir):
        path = os.path.join(git_dir, name)
        with contextlib.suppress(OSError):
            old = time.time() - os.path.getmtime(path) > _OLD_INDEX_SECONDS
            if name.startswith(_INDEX_PREFIX) and old:
                os.remove(path)


def _new_files_index(git_dir: str, top: str) -> str:
    """A copy of the index that also holds the uncommitted work.

    The checks that list files with `git ls-files` or diff against the base do not see a
    new file until it is added, and this runner never touches the developer's own index.
    Raises when git cannot make it: those checks would pass what they did not see.
    """
    handle, path = tempfile.mkstemp(prefix=_INDEX_PREFIX, dir=git_dir)
    os.close(handle)
    try:
        shutil.copy2(os.path.join(top, git_line(["rev-parse", "--git-path", "index"], top)), path)
        done = run(git_argv(["add", "-A"], top), env={**clean_environ(), "GIT_INDEX_FILE": path})
    except (OSError, ValueError) as exc:
        done = (1, "", str(exc))
    if done[0] == 0:
        return path
    os.remove(path)
    raise ValueError(
        "git cannot add the uncommitted work to a copy of the index, so the checks would not "
        "see it. Move away what git names here, or commit and run again:\n" + done[2].strip()
    )


def _remove_worktrees(folder: str, top: str) -> None:
    """Take the git worktrees under ``folder``, which is gone, off this repository's list."""
    with contextlib.suppress(OSError, ValueError):
        for line in git_paths(["worktree", "list", "--porcelain", "-z"], top):
            path = line.removeprefix("worktree ")
            if path != line and os.path.realpath(path).startswith(folder + os.sep):
                # Twice: git holds a lock on a worktree it had not finished adding.
                git_bytes(["worktree", "remove", "--force", "--force", path], top)


@contextlib.contextmanager
def _own_worktree(gate: dict[str, Any], env: dict[str, str], top: str) -> Iterator[dict[str, str]]:
    """``env`` for a gate that adds a git worktree for its baseline (``own_index`` in the map).

    Adding one fills the index it is given with the base commit, while the other gates read
    the shared copy. A gate that is stopped never removes it, so it goes in a folder that
    is removed here.
    """
    if not gate.get("own_index"):
        yield env
        return
    folder = os.path.realpath(tempfile.mkdtemp(prefix="prepare-pr-gate-"))
    try:
        env = {**env, "TMPDIR": folder}
        if "GIT_INDEX_FILE" in env:
            env["GIT_INDEX_FILE"] = shutil.copy2(
                env["GIT_INDEX_FILE"], os.path.join(folder, "index")
            )
        yield env
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        _remove_worktrees(folder, top)


_HOW_TO_SKIP = (
    "\nexit {0}: the check itself could not run, it found nothing. Fix what it says, or give the "
    "reason: --skip {1}=no-network, {1}=tool-missing:<tool>\n"
)


def run_gate(
    gate: dict[str, Any],
    base_sha: str,
    top: str,
    *,
    paths: list[str] | None = None,
    threads: int = 1,
    log_dir: str = "",
    index: str = "",
    base_name: str = "",
) -> tuple[str, str]:
    """Run a gate (its self-test first); return ("pass" | "fail" | "cannot", output tail).

    A pass returns only the lines the gate's ``shows`` names: what it did not check.
    """
    shown: list[str] = []
    values = {"{py}": sys.executable, "{base}": base_sha, "{threads}": str(threads)}
    env = _gate_env(gate, base_sha, threads, base_name)
    seed_cache(gate, top)
    if gate.get("probe"):
        argv, refused = _tool_argv.resolve(gate["probe"])
        rc, out, err = refused or run(argv, env=env, cwd=top)
        if rc != 0:
            return "cannot", _tail(out + err) + _HOW_TO_SKIP.format(rc, gate["id"])
    # ``cmd`` is one command, or a list of commands that run in order.
    commands = gate["cmd"] if isinstance(gate["cmd"][0], list) else [gate["cmd"]]
    files = changed_files(gate, paths, top)
    if files is not None:
        commands = [gate["files"]["cmd"]] if files else []
    test = gate.get("self_test")
    if test:
        commands = [gate["cmd"] + ["--test"] if test is True else test, *commands]
    for tokens in commands:
        argv, refused = _tool_argv.resolve(_argv(tokens, values, files))
        cwd = os.path.join(top, gate.get("cwd", ""))
        # Tests and self-tests make repositories of their own, which must not read this one's.
        own = gate.get("module") == "pytest" or "--test" in tokens or tokens is test
        sees = env if own else _with_git_config(env)
        if index and not own:
            sees["GIT_INDEX_FILE"] = index
        with _own_worktree(gate, sees, top) as sees:
            limit = gate.get("timeout_s", GATE_TIMEOUT_S)
            rc, out, err = refused or run(argv, env=sees, cwd=cwd, timeout=limit)
        if rc == 0:
            if gate.get("shows"):
                lines = (out + err).splitlines()
                shown += [line.strip() for line in lines if re.search(gate["shows"], line)]
            continue
        status = "cannot" if rc in (_tool_argv.RC_NOT_FOUND, _tool_argv.RC_REFUSED) else "fail"
        if rc != gate.get("finding_rc", rc):
            status = "cannot"
            err += _HOW_TO_SKIP.format(rc, gate["id"])
        note = _write_log(log_dir, gate["id"], argv or tokens, out + err)
        return status, _tail(out + err) + note
    return "pass", "\n".join(shown)


def _write_log(log_dir: str, gate_id: str, argv: list[str], text: str) -> str:
    """Keep a gate's whole output; return the line that names the file, or ''."""
    if not log_dir:
        return ""
    path = os.path.normpath(os.path.join(log_dir, gate_id + ".log"))
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8", errors="replace") as handle:
            handle.write("$ {}\n{}".format(" ".join(argv), text))
    except OSError:
        return ""
    return "\nwhole output: " + path


def proof_line(proof: dict[str, Any]) -> str:
    skipped = ", ".join("{}={}".format(s["gate"], s["code"]) for s in proof["skipped"])
    return "Gate proof: tree {}; ran {}; skipped {}".format(
        proof["tree"][:12], len(proof["ran"]), skipped or "none"
    )


def proof_path(git_dir: str) -> str:
    return os.path.join(git_dir, PROOF_FILENAME)


def head_tree(top: str | None = None) -> str:
    return git_line(["rev-parse", "HEAD:"], top)


def read_proof(git_dir: str, tree: str) -> dict[str, Any] | None:
    """The recorded proof, only when it is a well-formed one for ``tree``."""
    try:
        with open(proof_path(git_dir), encoding="utf-8") as handle:
            proof = json.load(handle)
    except (OSError, ValueError):
        return None
    if (
        not isinstance(proof, dict)
        or proof.get("version") != PROOF_VERSION
        or proof.get("tree") != tree
        or not isinstance(proof.get("ran"), list)
        or not isinstance(proof.get("skipped"), list)
    ):
        return None
    return proof


def contradiction(body: str, git_dir: str, tree: str) -> str:
    """Why a ``Gate proof:`` line in ``body`` is not true, or '' when it is or is absent.

    An absent line is never a problem: the proof is optional. A present line is a
    claim, and only a claim that disagrees with the recorded proof is reported.
    """
    lines = [ln.strip() for ln in body.splitlines() if ln.strip().startswith("Gate proof:")]
    if not lines:
        return ""
    proof = read_proof(git_dir, tree)
    if proof is None:
        return "the body has a Gate proof: line, but there is no recorded proof for this tree"
    expected = proof_line(proof)
    for line in lines:
        if PROOF_LINE.match(line) is None:
            return "the Gate proof: line is not in the form `{}`".format(expected)
        if line != expected:
            return "the Gate proof: line says `{}`; the recorded proof says `{}`".format(
                line, expected
            )
    return ""


def _check_skips(values: list[str], known: set[str]) -> dict[str, str]:
    skips = {}
    for value in values:
        gate, _, code = value.partition("=")
        if gate not in known:
            raise ValueError("--skip {!r}: no gate with that id".format(value))
        if not SKIP_CODE.match(code):
            raise ValueError(
                "--skip {!r}: the code must be tool-missing:<tool>, no-network, "
                "unsupported-os, red-on-base:<sha> or other:<30+ characters>".format(value)
            )
        skips[gate] = code
    return skips


def _base_name(base: str, top: str | None = None) -> str:
    """``--base``, or the branch origin/HEAD names."""
    if not base:
        # The full target: ``--short`` prints ``remotes/origin/<base>`` once
        # another ref named ``origin/<base>`` makes the short name ambiguous.
        symbolic = git_argv(["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], top)
        sym = run(symbolic, env=clean_environ())[1].strip()
        base = _base_ref.base_branch(sym) if sym.startswith(_base_ref.ORIGIN_REFS) else "main"
    return base


def _base_sha(base: str, top: str | None = None) -> str:
    """The merge base with the base branch; '' without one.

    A fork's ``origin`` can be months behind, and then every commit merged since counts as
    this branch's own. So the newer of ``origin`` and ``upstream`` is taken, as
    ``scripts/ratchet_scope.py`` does.
    """
    top = top or toplevel()
    base = _base_name(base, top)
    env = clean_environ()
    found = ""
    for refs in (_base_ref.ORIGIN_REFS, "refs/remotes/upstream/"):
        sha = run(git_argv(["merge-base", "HEAD", refs + base], top), env=env)[1].strip()
        newer = ["merge-base", "--is-ancestor", found, sha]
        if sha and (not found or run(git_argv(newer, top), env=env)[0] == 0):
            found = sha
    return found


def _changed(base_sha: str, top: str | None = None) -> list[str] | None:
    """Paths changed since the merge base, or None when git cannot say."""
    if not base_sha:
        return None
    # diff-tree: plumbing, root-relative, no porcelain display config. -z: NUL-separated, never
    # quoted. --no-renames: a rename lists both its old and new path. The work tree is clean
    # here (a run refuses while it is not), so HEAD's tree is the tree the gates checked.
    try:
        return sorted(
            git_paths(
                ["diff-tree", "-r", "--name-only", "--no-renames", "-z", base_sha, "HEAD"], top
            )
        )
    except ValueError:
        return None


def _worktree_state(top: str | None = None) -> tuple[str, str, list[str]]:
    """(HEAD sha, HEAD tree, dirty entries): what a proof can be about.

    The sha and the tree come from one ``rev-parse``, one name a line. A dirty entry is one
    ``git status --porcelain=v1 -z`` record, "XY path" with the path unquoted. A git that
    fails raises, so a broken status is never read as a clean tree.
    """
    top = top or toplevel()
    names = git_line(["rev-parse", "HEAD", "HEAD:"], top).split("\n")
    if len(names) != 2:
        raise ValueError("git rev-parse printed {} names for HEAD and its tree".format(len(names)))
    head, tree = names
    dirty = git_paths(
        ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"],
        top,
    )
    return head, tree, dirty


def _verify(git_dir: str, top: str) -> int:
    proof = read_proof(git_dir, head_tree(top))
    if proof is None:
        print("NO PROOF: nothing recorded for this tree. Optional: python3 pre_push_gate.py")
        return EXIT_NO_PROOF
    print(proof_line(proof))
    return EXIT_OK


def _refuse_dirty(dirty: list[str]) -> int:
    print(
        "REFUSED: uncommitted changes. The gates check the working tree and a proof names "
        "a committed tree, so a proof would certify code that was never checked. Commit "
        "first, then run again; --working-tree checks them without a proof."
    )
    print("\n".join("    " + entry for entry in dirty[:_TAIL_LINES]))
    return EXIT_UNRUNNABLE


def _old_python(needs: str, top: str) -> str:
    """Why this interpreter is too old to run the gates, or ''.

    An older one cannot parse the code, so gates report findings that are not there.
    """
    if not needs or sys.version_info[:2] >= tuple(int(part) for part in needs.split(".")):
        return ""
    folder = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    own = os.path.join(top, ".venv", *folder)
    return (
        "REFUSED: this is Python {} ({}) and the gates need {} or newer. "
        "Start this script with {}.".format(
            platform.python_version(),
            sys.executable,
            needs,
            own if os.path.exists(own) else "the Python of your development environment",
        )
    )


def _free_mb(top: str) -> int | None:
    """Memory the gates can take in MiB, or None when unknown.

    macOS and Windows have no ``/proc``; there the checkout's own probe answers, in a
    child so that this process imports nothing of the product.
    """
    free = _gate_runs.free_mb()
    if free is not None:
        return free
    code = "from kiro_crew import platform_compat as p; print(p.host_available_mib())"
    env = {**clean_environ(), "PYTHONPATH": os.path.join(top, "src")}
    rc, out, _ = run([sys.executable, "-c", code], env=env, cwd=top)
    # 0 is the probe's "unknown".
    return int(out) or None if rc == 0 and out.strip().isdigit() else None


def _content_tree(git_dir: str, top: str, index: str) -> str:
    """The tree a commit of everything in the checkout would have, or ''."""
    env = {**clean_environ(), "GIT_INDEX_FILE": index}
    rc, out, _ = run(git_argv(["write-tree"], top), env=env)
    return out.strip() if rc == 0 else ""


def _passed_key(tree: str, base_sha: str) -> str:
    """What a gate's pass depends on: the content, the base, the gates and the Python."""
    with open(MAP_PATH, "rb") as handle:
        gates = hashlib.sha256(handle.read()).hexdigest()
    return " ".join([str(PROOF_VERSION), tree, base_sha, gates, sys.executable, sys.version])


def _read_passed(git_dir: str, key: str) -> list[str]:
    try:
        with open(os.path.join(git_dir, PASSED_FILENAME), encoding="utf-8") as handle:
            found = json.load(handle)
        return list(found["gates"]) if found["key"] == key else []
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _write_passed(
    git_dir: str, top: str, working_tree: bool, tree: str, key: str, passed: list[str]
) -> None:
    """Keep the slow gates that passed, so the run after the commit does not repeat them.

    Nothing is kept when the content changed during the run.
    """
    if working_tree:
        try:
            index = _new_files_index(git_dir, top)
        except ValueError:
            return
        now = _content_tree(git_dir, top, index)
        os.remove(index)
    else:
        _, now, dirty = _worktree_state(top)
        now = "" if dirty else now
    if not key or now != tree:
        return
    with open(os.path.join(git_dir, PASSED_FILENAME), "w", encoding="utf-8") as handle:
        json.dump({"key": key, "gates": passed}, handle)


def _run_chosen(
    chosen: list[dict[str, Any]],
    skips: dict[str, str],
    args: argparse.Namespace,
    base_sha: str,
    changed: list[str] | None,
    top: str,
    git_dir: str,
    tree: str,
) -> tuple[dict[str, list[str]], list[dict[str, str]]]:
    """Run the gates that can run; return (gate ids by outcome, the skipped with codes)."""
    codes: dict[str, str] = {}
    outcome: dict[str, list[str]] = {"pass": [], "fail": [], "cannot": [], "blocked": []}
    _remove_old_indexes(git_dir)
    index = _new_files_index(git_dir, top) if args.working_tree else ""
    if args.working_tree:
        tree = _content_tree(git_dir, top, index)
    key = _passed_key(tree, base_sha) if tree else ""
    passed = [] if args.no_reuse else _read_passed(git_dir, key)
    runnable = []
    for gate in chosen:
        gid = gate["id"]
        code = skips.get(gid) or codes.get(gate.get("needs", "")) or unavailable(gate, changed, top)
        if code:
            codes[gid] = code
            print("SKIP  {} ({})".format(gid, code))
        elif wrong_module(gate, top):
            outcome["cannot"].append(gid)
            print("CANNOT RUN  {} ({})".format(gid, wrong_module(gate, top)))
        elif _reads_base(gate) and not base_sha:
            outcome["cannot"].append(gid)
            print("CANNOT RUN  {} (no merge base with origin; skip it with a code)".format(gid))
        elif gid in passed:
            outcome["pass"].append(gid)
            print("PASS  {} (it passed on this same content before)".format(gid))
        else:
            runnable.append(gate)
    log_dir = os.path.join(git_dir, LOG_DIRNAME)
    for gate in runnable:  # the others keep theirs: a run of one gate, or another run now
        with contextlib.suppress(OSError):
            os.remove(os.path.join(log_dir, gate["id"] + ".log"))

    def report(gate: dict[str, Any], done: Any) -> None:
        gid = gate["id"]
        if done.status == "low-memory":
            codes[gid] = "low-memory"
            print("SKIP  {} (low-memory: {})".format(gid, done.tail), flush=True)
            return
        outcome[done.status].append(gid)
        keeps = done.seconds >= _REUSE_SECONDS and not (gate.get("own_reuse") or gate.get("online"))
        if done.status == "pass" and keeps:
            passed.append(gid)
        print("{}  {} ({:.0f} s)".format(done.status.upper(), gid, done.seconds), flush=True)
        if done.tail:
            print("\n".join("    " + line for line in done.tail.splitlines()), flush=True)

    def one(gate: dict[str, Any], threads: int) -> tuple[str, str]:
        if gate.get("alone") and args.jobs:
            # It sizes its own workers, and the number the caller gave holds for them too.
            gate, threads = {**gate, "threads": args.jobs}, args.jobs
        if gate.get("own_reuse") and args.no_reuse:
            gate = {**gate, "cmd": [*gate["cmd"], "--no-reuse"]}
        return run_gate(
            gate,
            base_sha,
            top,
            paths=changed,
            threads=threads,
            log_dir=log_dir,
            index=index,
            base_name=base_name,
        )

    base_name = _base_name(args.base, top)
    try:
        _gate_runs.run_all(
            runnable,
            one,
            report,
            slots=args.jobs or None,
            free=lambda: _free_mb(top),
            stop=_bounded_run.end_all,
        )
    finally:
        if index:
            os.remove(index)
    _write_passed(git_dir, top, args.working_tree, tree, key, passed)
    order = {gate["id"]: i for i, gate in enumerate(chosen)}
    for ids in outcome.values():
        ids.sort(key=order.__getitem__)
    skipped = [{"gate": gid, "code": codes[gid]} for gid in sorted(codes, key=order.__getitem__)]
    return outcome, skipped


def _gate_run(args: argparse.Namespace, git_dir: str, top: str) -> int:
    data = load_map()
    refusal = _old_python(data.get("python", ""), top)
    if refusal:
        print(refusal)
        return EXIT_UNRUNNABLE
    gates = data["gates"]
    known = {g["id"] for g in gates}
    skips = _check_skips(args.skip, known)
    unknown = sorted(set(args.only) - known)
    if unknown:
        raise ValueError("--only {}: no gate with that id".format(", ".join(unknown)))
    head, tree, dirty = _worktree_state(top)
    if dirty and not args.working_tree:
        return _refuse_dirty(dirty)
    base_sha = _base_sha(args.base, top)
    changed = _changed(base_sha, top)
    if changed is None:
        print(
            "NOTE: no merge base with origin/<base>; running every gate, "
            "not only those the diff touches"
        )
    else:
        # A porcelain record is "XY path"; with renames off a move is two records.
        changed = sorted({*changed, *(entry[3:] for entry in dirty)})
    chosen = select(gates, changed)
    if args.only:
        wanted = set(args.only)
        wanted |= {g["needs"] for g in gates if g["id"] in wanted and "needs" in g}
        chosen = [g for g in gates if g["id"] in wanted]
    if dirty:
        for gate in chosen:
            if gate.get("committed"):
                skips.setdefault(gate["id"], "other: it reads commits; run it again once committed")
    outcome, skipped = _run_chosen(chosen, skips, args, base_sha, changed, top, git_dir, tree)
    ran, failed = outcome["pass"], outcome["fail"]
    unrunnable = outcome["cannot"] + outcome["blocked"]
    print(
        "{} ran, {} skipped, {} failed, {} could not run".format(
            len(ran), len(skipped), len(failed), len(unrunnable)
        )
    )
    if failed:
        print("failed: {}".format(", ".join(failed)))
        print("fix them all, then run these again with --working-tree --only <gate>")
        print("one that fails on the base too is not yours: --skip <gate>=red-on-base:<sha>")
        return EXIT_FAILED
    left = [entry["gate"] for entry in skipped if entry["gate"] in args.only]
    if left:
        print("not run, so not checked: {}".format(", ".join(left)))
    if unrunnable or left:
        return EXIT_UNRUNNABLE
    if args.working_tree or args.only:
        print("NOTE: no proof written; it needs a run without --working-tree and --only")
        return EXIT_OK
    if _worktree_state(top) != (head, tree, []):
        print("REFUSED: HEAD or the working tree changed while the gates ran; no proof written.")
        return EXIT_UNRUNNABLE
    proof = {
        "version": PROOF_VERSION,
        "tree": tree,
        "base": base_sha,
        "ran": ran,
        "skipped": skipped,
    }
    with open(proof_path(git_dir), "w", encoding="utf-8") as handle:
        json.dump(proof, handle, indent=2)
        handle.write("\n")
    print(proof_line(proof))
    return EXIT_OK


def _list_gates() -> int:
    """Every gate and its commands, to run one by hand."""
    for gate in load_map()["gates"]:
        commands = gate["cmd"] if isinstance(gate["cmd"][0], list) else [gate["cmd"]]
        note = " [in {}]".format(gate["cwd"]) if gate.get("cwd") else ""
        print("{}{}".format(gate["id"], note))
        for command in commands:
            print("    " + " ".join(command))
    return EXIT_OK


def _selftest() -> int:
    """The pure parts, against a throwaway git directory."""
    tree = "a" * 40
    proof = {"version": 1, "tree": tree, "ran": ["x", "y"], "skipped": []}
    line = proof_line(proof)
    assert PROOF_LINE.match(line), line
    assert SKIP_CODE.match("tool-missing:uv") and not SKIP_CODE.match("other:too short")
    assert [g["id"] for g in select([{"id": "a"}, {"id": "b", "paths": [r"\.md$"]}], ["x.py"])] == [
        "a"
    ]
    with tempfile.TemporaryDirectory() as git_dir:
        assert contradiction("no line here", git_dir, tree) == ""
        assert contradiction(line, git_dir, tree), "a line with no proof must contradict"
        with open(proof_path(git_dir), "w", encoding="utf-8") as handle:
            json.dump(proof, handle)
        assert (
            contradiction("Gate proof: tree " + tree[:12] + "; ran 2; skipped none", git_dir, tree)
            == ""
        )
        assert contradiction(
            "Gate proof: tree " + tree[:12] + "; ran 9; skipped none", git_dir, tree
        )
    load_map()
    print("pre_push_gate.py self-test: ok")
    return EXIT_OK


def _stop_on(number: int, _frame: Any) -> None:
    """A signal that would end this process alone, turned into a Ctrl-C."""
    raise KeyboardInterrupt(number)


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        # A Windows pipe is cp1252, and one character a tool printed would end the report.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="Optional, advisory pre-push gate runner.")
    parser.add_argument(
        "--base",
        default="",
        help="Base branch name (default: origin/HEAD); a leading origin/ or "
        "refs/remotes/origin/ is dropped.",
    )
    parser.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="GATE=CODE",
        help="Do not run GATE; record CODE (tool-missing:<tool>, no-network, "
        "unsupported-os, red-on-base:<sha>, other:<30+ characters>).",
    )
    parser.add_argument(
        "--verify", action="store_true", help="Exit 52 unless this tree has a proof."
    )
    parser.add_argument(
        "--working-tree",
        action="store_true",
        help="Check the uncommitted changes too; writes no proof.",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="GATE",
        help="Run this gate (and the one it needs) whatever the diff touches; writes no proof.",
    )
    parser.add_argument(
        "--no-reuse",
        action="store_true",
        help="Run the slow gates again that already passed on this same content.",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=0,
        metavar="N",
        help="Processors the gates may keep busy (default: half of them, 2 to {}).".format(
            _gate_runs.MAX_SLOTS
        ),
    )
    parser.add_argument("--list", action="store_true", help="Print every gate's command.")
    parser.add_argument("--test", action="store_true", help="Run the self-test.")
    try:
        args = parser.parse_args(argv[1:])
    except SystemExit as exc:
        return EXIT_ENV if exc.code else 0
    args.base = _base_ref.base_branch(args.base)
    if args.jobs < 0:
        sys.stderr.write("ERROR: --jobs must be 1 or more\n")
        return EXIT_ENV
    if args.test:
        return _selftest()
    if args.list:
        return _list_gates()
    try:
        # Two calls, and only the final newline removed: a directory name may end in a space.
        top = toplevel()
        git_dir = git_line(["rev-parse", "--absolute-git-dir"], top)
    except ValueError:
        sys.stderr.write("ERROR: not inside a git repository.\n")
        return EXIT_ENV
    try:
        if args.verify:
            return _verify(git_dir, top)
        return _gate_run(args, git_dir, top)
    except (OSError, ValueError, KeyError) as exc:
        sys.stderr.write("ERROR: {}\n".format(exc))
        return EXIT_ENV


if __name__ == "__main__":
    for _name in ("SIGTERM", "SIGHUP"):
        # One that is ignored stays so: `nohup` starts a run that way.
        if hasattr(signal, _name) and signal.getsignal(getattr(signal, _name)) == signal.SIG_DFL:
            signal.signal(getattr(signal, _name), _stop_on)
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        print("STOPPED: the running gates were ended; nothing is recorded.")
        sys.exit(130)
