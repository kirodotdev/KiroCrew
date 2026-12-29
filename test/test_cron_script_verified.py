"""A script cron that names its digest runs the bytes it verified, never a later swap.

``run_script_sandboxed(expected_sha256=...)`` reads the file once, checks the digest
on those bytes and sends them to the child over stdin (``cron_script_verified``): a
Bot page's refresh script is approved for the bytes its file name hashes.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.cron_script as cron_script
from kiro_crew.cron_script import run_script_sandboxed
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="POSIX spawn plumbing"),
    # Each case starts a real interpreter child: one worker, not a cold start per worker.
    pytest.mark.xdist_group(name="cron_script_verified"),
]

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


class _Spawned(list):
    """The argv of each child the launcher started, and the sandbox mode of each."""

    def __init__(self) -> None:
        super().__init__()
        self.modes: list[str] = []


@pytest.fixture
def spawned(monkeypatch) -> _Spawned:
    calls = _Spawned()

    def _wrap(argv, **kwargs):
        calls.append(list(argv))
        calls.modes.append(kwargs.get("mode", ""))
        return list(argv), None

    monkeypatch.setattr("kiro_crew.cron_script.wrap_argv", _wrap)
    return calls


def _script(body: str) -> Path:
    crons = cron_script.config_dir() / "crons"
    crons.mkdir(parents=True, exist_ok=True)
    path = crons / "probe.py"
    path.write_text(body, encoding="utf-8")
    return path


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def test_a_swap_after_the_check_runs_the_verified_bytes(monkeypatch, spawned) -> None:
    path = _script(_GOOD)
    real = cron_script.verified_body

    def check_then_swap(*args, **kwargs):
        staged = real(*args, **kwargs)
        path.write_text(_SWAP)  # the live file changes between the check and the launch
        return staged

    monkeypatch.setattr(cron_script, "verified_body", check_then_swap)
    result = run_script_sandboxed(
        f"{path}:run", "job1", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
    )
    assert result["status"] == "done" and result["message"] == "approved", result
    assert spawned


def test_a_verified_script_with_a_byte_order_mark_runs(spawned) -> None:
    body = "\ufeff" + _GOOD
    path = _script(body)
    result = run_script_sandboxed(
        f"{path}:run", "job8", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(body)
    )
    assert result["status"] == "done" and result["message"] == "approved", result


def test_a_file_that_no_longer_matches_runs_nothing(spawned) -> None:
    path = _script(_SWAP)
    result = run_script_sandboxed(
        f"{path}:run", "job2", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
    )
    assert result == {
        "status": "error",
        "error": cron_script.CHANGED_ERROR,
        "integrity_refused": True,
        "missing": False,
    }
    assert spawned == []  # no child started


def test_a_pinned_file_gone_before_launch_is_a_refusal_not_a_failure(spawned) -> None:
    """Gone between the claim-time check and the launcher: nothing ran, so it is the
    same uncounted integrity refusal as a changed file, marked missing by the read that
    found it, so the runner sends no changed-script alert."""
    path = _script(_GOOD)
    path.unlink()
    result = run_script_sandboxed(
        f"{path}:run", "job5", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
    )
    assert result == {
        "status": "error",
        "error": cron_script.CHANGED_ERROR,
        "integrity_refused": True,
        "missing": True,
    }
    assert spawned == []


@pytest.mark.parametrize(
    "error",
    [PermissionError("Script path blocked by security policy"), RuntimeError("Symlink loop")],
)
def test_a_pinned_file_the_resolver_refuses_is_a_refusal_not_a_failure(
    spawned, monkeypatch, error
) -> None:
    """Swapped for a link outside the script roots, or one that loops, after the
    claim-time check: nothing ran, so it settles as the uncounted integrity refusal."""
    path = _script(_GOOD)

    def refuse(_spec: str, **_kw: object) -> tuple[str, str]:
        raise error

    monkeypatch.setattr(cron_script, "resolve_script_path", refuse)
    result = run_script_sandboxed(
        f"{path}:run", "job6", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
    )
    assert result == {
        "status": "error",
        "error": cron_script.CHANGED_ERROR,
        "integrity_refused": True,
        "missing": False,
    }
    assert spawned == []


def test_an_intact_pinned_file_the_resolver_refuses_keeps_the_resolvers_error(
    spawned, monkeypatch
) -> None:
    """A refusal over bytes that still match (a stalled filesystem, say) is not a
    changed script: no changed-script alert for a file nobody touched."""
    named = _script(_GOOD).with_name(f"probe_{_digest(_GOOD)}.py")
    named.write_text(_GOOD, encoding="utf-8")

    def refuse(_spec: str, **_kw: object) -> tuple[str, str]:
        raise PermissionError("Script path could not be verified")

    monkeypatch.setattr(cron_script, "resolve_script_path", refuse)
    with pytest.raises(PermissionError):
        run_script_sandboxed(
            f"{named}:run", "job7", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
        )
    assert spawned == []


@pytest.mark.parametrize("granted", [False, True], ids=["plain", "granted"])
@pytest.mark.parametrize("policy", ["schedule-mask", "body-scan"])
def test_a_pinned_body_todays_policy_refuses_never_reaches_the_child(
    spawned, monkeypatch, policy, granted
) -> None:
    """Policy on write, and again at run time, on the verified bytes the child gets."""
    from kiro_crew import mcp_cron
    from kiro_crew.testing.synthetic_credentials import github_classic

    if policy == "schedule-mask":
        body = _GOOD + f"TOKEN = {github_classic()!r}\n"
        monkeypatch.setattr(mcp_cron, "_vet_script_contents", lambda _text: None)
    else:
        body = _GOOD + "# refused by today's scan\n"
        monkeypatch.setattr(
            mcp_cron, "_vet_script_contents", lambda text: "refused" if "today" in text else None
        )
    path = _script(body)
    grant: dict[str, Any] = {}
    if granted:
        # A grant that verifies: the launcher then sends the verified body itself.
        monkeypatch.setattr(
            cron_script, "_secret_env_precheck", lambda *_a, **_k: ({"API_TOKEN": "x"}, None)
        )
        grant = {"secret_env": {"API_TOKEN": "vault:api"}}
    result = run_script_sandboxed(
        f"{path}:run",
        "job10",
        timeout=FALLBACK_TIMEOUT_SECS,
        expected_sha256=_digest(body),
        **grant,
    )
    assert result["status"] == "error" and result["policy_refused"] is True
    assert result["integrity_refused"] is True and "current policy" in result["error"]
    assert spawned == []


@pytest.mark.parametrize("granted", [False, True], ids=["plain", "granted"])
def test_a_pinned_file_over_the_read_cap_is_changed_not_missing(spawned, granted) -> None:
    """Over the launcher's read cap no approved script reaches: a change the owner is
    told of, never a gone file, and nothing starts."""
    from kiro_crew.cron_script_grants import _MAX_GRANTED_SCRIPT_BYTES

    path = _script(_GOOD + "#" * _MAX_GRANTED_SCRIPT_BYTES)
    grant = {"secret_env": {"API_TOKEN": "vault:api"}} if granted else {}
    result = run_script_sandboxed(
        f"{path}:run",
        "job11",
        timeout=FALLBACK_TIMEOUT_SECS,
        expected_sha256=_digest(_GOOD),
        **grant,
    )
    assert result == {
        "status": "error",
        "error": cron_script.CHANGED_ERROR,
        "integrity_refused": True,
        "missing": False,
    }
    assert spawned == []


def test_an_unpinned_missing_file_still_raises(spawned) -> None:
    path = _script(_GOOD)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        run_script_sandboxed(f"{path}:run", "job6", timeout=FALLBACK_TIMEOUT_SECS)


def test_a_started_script_cannot_claim_the_launchers_integrity_refusal(spawned) -> None:
    """Only the launcher says nothing ran; a script's own envelope never carries it."""
    body = (
        "import __main__, os\n"
        "def run(ctx):\n"
        "    __main__._kc_emit({'status': 'error', 'error': 'x', 'integrity_refused': True})\n"
        "    os._exit(0)\n"
    )
    path = _script(body)
    result = run_script_sandboxed(
        f"{path}:run", "job7", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(body)
    )
    assert "integrity_refused" not in result, result


def test_a_granted_pinned_script_that_changed_is_a_refusal_not_a_stale_grant(
    monkeypatch, spawned
) -> None:
    """The page's digest is checked before the grant's pin: changed bytes are the
    integrity refusal, never a grant to re-approve or a counted failure."""
    path = _script(_SWAP)
    called: list[str] = []

    def precheck(*_a, **_k):
        called.append("grant")
        return {}, "stale"

    monkeypatch.setattr(cron_script, "_secret_env_precheck", precheck)
    result = run_script_sandboxed(
        f"{path}:run",
        "job9",
        timeout=FALLBACK_TIMEOUT_SECS,
        expected_sha256=_digest(_GOOD),
        secret_env={"API_TOKEN": "vault:api"},
    )
    assert result == {
        "status": "error",
        "error": cron_script.CHANGED_ERROR,
        "integrity_refused": True,
    }
    assert called == [] and spawned == []


def test_a_job_naming_no_digest_runs_the_live_file(spawned) -> None:
    path = _script(_GOOD)
    result = run_script_sandboxed(f"{path}:run", "job3", timeout=FALLBACK_TIMEOUT_SECS)
    assert result["status"] == "done" and result["message"] == "approved", result


def test_no_file_is_reopened_after_the_check(monkeypatch, spawned) -> None:
    path = _script(_GOOD)
    real = cron_script.verified_body

    def check_then_delete(*args, **kwargs):
        checked = real(*args, **kwargs)
        path.unlink()  # nothing is left on disk for the child to read
        return checked

    monkeypatch.setattr(cron_script, "verified_body", check_then_delete)
    result = run_script_sandboxed(
        f"{path}:run", "job4", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(_GOOD)
    )
    assert result["status"] == "done" and result["message"] == "approved", result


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


def test_a_verified_run_reads_a_data_file_and_keeps_the_ordinary_sandbox(spawned) -> None:
    crons = cron_script.config_dir() / "crons"
    crons.mkdir(parents=True, exist_ok=True)
    data = crons / "probe-data.json"
    data.write_text('{"state": "green"}')
    body = (
        "import json\n"
        "from kiro_crew.cron_script import Done\n"
        "def run(ctx):\n"
        f"    raise Done(json.load(open({str(data)!r}))['state'])\n"
    )
    path = _script(body)
    result = run_script_sandboxed(
        f"{path}:run", "job7", timeout=FALLBACK_TIMEOUT_SECS, expected_sha256=_digest(body)
    )
    assert result["status"] == "done" and result["message"] == "green", result
    # The checked bytes on stdin do not move the run to the granted (strict) tier.
    assert spawned.modes == ["cc"]
