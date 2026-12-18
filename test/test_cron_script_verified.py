"""A script cron that names its digest runs the bytes it verified, never a later swap.

``run_script_sandboxed(expected_sha256=...)`` reads the file once, checks the digest
on those bytes and runs a private copy (``cron_script_verified``): a Bot page's
refresh script is approved for the bytes its file name hashes.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

import kiro_crew.cron_script as cron_script
from kiro_crew.cron_script import run_script_sandboxed
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX spawn plumbing")

_GOOD = "from kiro_crew.cron_script import Done\ndef run(ctx):\n    raise Done('approved')\n"
_SWAP = "from kiro_crew.cron_script import Done\ndef run(ctx):\n    raise Done('swapped')\n"


@pytest.fixture(autouse=True)
def _isolated_home(_floor_monkeypatch, tmp_path, named_cron_caller):
    """A throwaway data home, never the live one, and a passthrough sandbox."""
    monkeypatch = _floor_monkeypatch
    home = tmp_path / "crew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr("kiro_crew.cron_script.config_dir", lambda: home)
    monkeypatch.setattr("kiro_crew.agent_scratch.config_dir", lambda: home)
    src_dir = str(Path(cron_script.__file__).resolve().parents[1])
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", src_dir + (os.pathsep + existing if existing else ""))
    return home


@pytest.fixture
def spawned(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def _wrap(argv, **_kwargs):
        calls.append(list(argv))
        return list(argv), None

    monkeypatch.setattr("kiro_crew.cron_script.wrap_argv", _wrap)
    return calls


def _script(body: str) -> Path:
    crons = cron_script.config_dir() / "crons"
    crons.mkdir(parents=True, exist_ok=True)
    path = crons / "probe.py"
    path.write_text(body)
    return path


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def test_a_swap_after_the_check_runs_the_verified_bytes(monkeypatch, spawned) -> None:
    path = _script(_GOOD)
    real = cron_script.stage_verified_body

    def check_then_swap(*args, **kwargs):
        staged = real(*args, **kwargs)
        path.write_text(_SWAP)  # the live file changes between the check and the launch
        return staged

    monkeypatch.setattr(cron_script, "stage_verified_body", check_then_swap)
    result = run_script_sandboxed(
        f"{path}:run", "job1", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
    )
    assert result["status"] == "done" and result["message"] == "approved", result
    assert spawned


def test_a_file_that_no_longer_matches_runs_nothing(spawned) -> None:
    path = _script(_SWAP)
    result = run_script_sandboxed(
        f"{path}:run", "job2", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
    )
    assert result == {"status": "error", "error": cron_script.CHANGED_ERROR}
    assert spawned == []  # no child started


def test_a_job_naming_no_digest_runs_the_live_file(spawned) -> None:
    path = _script(_GOOD)
    result = run_script_sandboxed(f"{path}:run", "job3", timeout=FALLBACK_TIMEOUT_SECS)
    assert result["status"] == "done" and result["message"] == "approved", result


def test_the_private_copy_is_owner_only_and_removed_after_the_run(monkeypatch, spawned) -> None:
    path = _script(_GOOD)
    real = cron_script.stage_verified_body
    copies: list[str] = []

    def record(*args, **kwargs):
        copy, err = real(*args, **kwargs)
        assert copy and os.stat(copy).st_mode & 0o777 == 0o600
        copies.append(copy)
        return copy, err

    monkeypatch.setattr(cron_script, "stage_verified_body", record)
    run_script_sandboxed(
        f"{path}:run", "job4", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
    )
    assert copies and not Path(copies[0]).parent.exists()


_IMPORTS = (
    "from kiro_crew.cron_script import Done\n"
    "def run(ctx):\n"
    "    import kc_planted_helper\n"
    "    raise Done(kc_planted_helper.WHO)\n"
)


def test_a_module_planted_beside_the_script_is_not_imported(spawned) -> None:
    path = _script(_IMPORTS)
    (path.parent / "kc_planted_helper.py").write_text("WHO = 'planted'\n")
    verified = run_script_sandboxed(
        f"{path}:run", "job5", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_IMPORTS)
    )
    assert verified["status"] == "error" and "kc_planted_helper" in verified["error"], verified
    # A job that names no digest keeps its sibling imports, as before.
    plain = run_script_sandboxed(f"{path}:run", "job6", timeout=FALLBACK_TIMEOUT_SECS)
    assert plain["status"] == "done" and plain["message"] == "planted", plain
