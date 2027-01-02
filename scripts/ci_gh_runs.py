"""What a finished CI run says, read with `gh`: its jobs, their logs, the tests that failed.

Read only. `ci_test_selection_ledger.py` reads every run through this module, and replaces
the three functions that call `gh` (`_run`, `_gh_json`, `_gh_bytes`) to count and pace them.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

REPO_ROOT = Path(__file__).resolve().parent.parent

REPO = "kirodotdev/KiroCrew"
# ci.yml's Linux matrix job, `Backend Tests (3.12, 4)`; not the Windows or IPv6 lanes.
LINUX_BACKEND_JOB = re.compile(r"Backend Tests \(3\.\d+, \d+\)")
TIMEOUT = 120
# A backend shard's log is a few megabytes. One a pull request made larger than
# this is not read: it is cut off at the limit, never held whole.
MAX_LOG_BYTES = 64 * 1024 * 1024


@functools.cache
def watch_module() -> Any:
    """`main_red_nodeids`, the module main-red-watch.yml already uses."""
    path = REPO_ROOT / ".github" / "scripts" / "main_red_nodeids.py"
    spec = importlib.util.spec_from_file_location("main_red_nodeids", path)
    if spec is None or spec.loader is None:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _nodeid_parser() -> Callable[[str], dict[str, str]]:
    parse: Callable[[str], dict[str, str]] = watch_module().parse_failures
    return parse


def _run(argv: list[str], root: Path) -> str:
    return subprocess.run(
        argv,
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT,
    ).stdout


def _gh_json(args: list[str], root: Path) -> Any:
    return json.loads(_run(["gh", *args], root))


def capped(stream: IO[bytes], most: int) -> bytes | None:
    """What `stream` holds, or None when it holds more than `most` bytes.

    One byte past the limit is the most that is ever kept: a job log and an
    artifact are as large as the pull request that made them chose.
    """
    held = stream.read(most + 1)
    return None if len(held) > most else held


def _gh_bytes(argv: list[str], root: Path, most: int) -> bytes | None:
    """What one `gh` call prints, undecoded; None when it prints more than `most` bytes.

    The output is read as it comes and the call is ended at the limit, so no
    more than the limit is ever held. Raises as `_run` does when the call fails.
    """
    with tempfile.TemporaryFile() as said:
        call = subprocess.Popen(  # noqa: S603  (fixed argv, no shell)
            argv, cwd=root, stdout=subprocess.PIPE, stderr=said
        )
        deadline = threading.Timer(TIMEOUT, call.kill)
        deadline.start()
        try:
            assert call.stdout is not None  # noqa: S101  (PIPE was asked for)
            held = capped(call.stdout, most)
            if held is None:
                call.kill()
            code = call.wait()
        finally:
            deadline.cancel()
            if call.stdout is not None:
                call.stdout.close()
        if held is None:
            return None
        if code:
            said.seek(0)
            error = said.read(4096).decode("utf-8", errors="replace")
            raise subprocess.CalledProcessError(code, argv, stderr=error)
    return held


def failing_test_files(failures: dict[str, str]) -> list[str]:
    """Node ids -> the distinct test files they live in."""
    return sorted({nodeid.split("::", 1)[0] for nodeid in failures})


#: Jobs a page of an attempt's job listing asks for.
ATTEMPT_PAGE = 100
#: The page an attempt's listing is read again at after GitHub answers HTTP 502. On a
#: re-run's newest attempt a 100-job page can outlast GitHub's gateway every time (502
#: after 10-11 s), while a 50-job page of the same attempt returns in 6-7 s. Only that
#: listing pays for smaller pages: an attempt holds about 60 jobs, so 50 a page is two
#: calls where 100 is one.
ATTEMPT_RETRY_PAGE = 50


def attempt_jobs(run_id: int, attempt: int, root: Path) -> list[dict[str, Any]]:
    """Every job of one run attempt. Raises when `gh` fails, with what it said.

    A listing GitHub refuses with HTTP 502 is read once more at `ATTEMPT_RETRY_PAGE`;
    any other failure, or a second 502, raises.
    """
    try:
        return _listed_jobs(run_id, attempt, root, ATTEMPT_PAGE)
    except subprocess.CalledProcessError as error:
        if "HTTP 502" not in (error.stderr or ""):
            raise
        return _listed_jobs(run_id, attempt, root, ATTEMPT_RETRY_PAGE)


def _listed_jobs(run_id: int, attempt: int, root: Path, per_page: int) -> list[dict[str, Any]]:
    """Every job of one run attempt, read `per_page` at a time."""
    jobs: list[dict[str, Any]] = []
    page = 1
    while True:
        doc = _gh_json(
            [
                "api",
                f"repos/{REPO}/actions/runs/{run_id}/attempts/{attempt}"
                f"/jobs?per_page={per_page}&page={page}",
            ],
            root,
        )
        jobs += doc["jobs"]
        if not doc["jobs"] or len(jobs) >= doc["total_count"]:
            break
        page += 1
    return jobs


def job_log(job: dict[str, Any], root: Path) -> str | None:
    """One job's log, None when it is larger than `MAX_LOG_BYTES`. Raises when `gh` fails."""
    argv = ["gh", "api", "--allow-escape-sequences", f"repos/{REPO}/actions/jobs/{job['id']}/logs"]
    raw = _gh_bytes(argv, root, MAX_LOG_BYTES)
    return None if raw is None else raw.decode("utf-8", errors="replace")
