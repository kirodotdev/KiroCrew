"""An unsandboxed script or command cron child gets the data home's ``KIRO_API_KEY``.

The Docker entrypoint moves every credential, ``KIRO_API_KEY`` included, out of the
gateway's environment into the data home's ``.env``. ``_clean_cron_env`` copies the
gateway's environment, so in a container a cron child had no key, while the child of
a native gateway, started with the variable exported, inherits it. A child no OS
sandbox wraps can read ``.env`` itself, so both runners hand it the key there
(``inject_kiro_cli_api_key``, as the dashboard's usage refresh does for its kiro-cli
children); a sandboxed child keeps it masked. A value already in the environment
wins, a job's own ``env`` block is applied after it, and the runners mask a handed
key wherever it shows up in the child's output or result.

One real script child proves the delivery end to end; the other cases read the
environment the runner hands the spawn, so they start no interpreter.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.cron_script as cron_script
from kiro_crew.cron_script import run_command_sandboxed, run_script_sandboxed

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="POSIX spawn plumbing"),
    pytest.mark.xdist_group("cron_child_kiro_api_key"),
]

# Half the suite's 120 s per-test timeout, so a stalled child fails by name.
_CHILD_TIMEOUT = 60

_DOTENV_KEY = "kiro-key-from-dotenv"


@pytest.fixture(autouse=True)
def _container_home(_floor_monkeypatch, tmp_path, named_cron_caller, posix_test_shell):
    """A data home whose ``.env`` holds the key, and a gateway environment without it."""
    monkeypatch = _floor_monkeypatch
    home = tmp_path / "crew-home"
    home.mkdir()
    (home / ".env").write_text(f"KIRO_API_KEY={_DOTENV_KEY}\n", encoding="utf-8")
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr("kiro_crew.cron_script.config_dir", lambda: home)
    monkeypatch.setattr("kiro_crew.agent_scratch.config_dir", lambda: home)
    src_dir = str(Path(cron_script.__file__).resolve().parents[1])
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", src_dir + (os.pathsep + existing if existing else ""))
    monkeypatch.setattr("kiro_crew.cron_script.wrap_argv", lambda argv, **k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.cron_script._resolve_command_shell", lambda: posix_test_shell)
    return home


def _script(body: str) -> str:
    crons = cron_script.config_dir() / "crons"
    crons.mkdir(parents=True, exist_ok=True)
    path = crons / "key_probe.py"
    path.write_text("import os\nfrom kiro_crew.cron_script import Report\n" + body)
    return f"{path}:run"


@pytest.fixture
def spawn_env(monkeypatch):
    """The ``env`` the runner hands the spawn, with no child started."""
    seen: list[dict[str, str]] = []

    def _record(argv, **kwargs):
        seen.append(kwargs["env"])
        raise OSError("no child in this test")

    monkeypatch.setattr(cron_script, "popen_limited", _record)

    def _run(runner, *args, **kwargs):
        try:
            runner(*args, **kwargs)
        except OSError:
            pass
        assert len(seen) == 1
        return seen[0]

    return _run


def test_a_script_child_reads_the_key_from_the_data_home(tmp_path):
    spec = _script(
        "import hashlib\n"
        "def run(ctx):\n"
        "    key = os.environ.get('KIRO_API_KEY', '').encode()\n"
        "    raise Report(hashlib.sha256(key).hexdigest())\n"
    )
    with patch("pathlib.Path.home", return_value=tmp_path):
        result = run_script_sandboxed(  # flake-ok: child deadline at half the 120 s test timeout
            spec, "keyjob", timeout=_CHILD_TIMEOUT
        )
    assert result == {
        "status": "report",
        "message": hashlib.sha256(_DOTENV_KEY.encode()).hexdigest(),
    }


def test_a_script_that_reports_or_prints_the_key_gets_it_masked(tmp_path):
    spec = _script(
        "def run(ctx):\n"
        "    print('env:', os.environ['KIRO_API_KEY'])\n"
        "    raise Report('key=' + os.environ['KIRO_API_KEY'])\n"
    )
    with patch("pathlib.Path.home", return_value=tmp_path):
        result = run_script_sandboxed(  # flake-ok: child deadline at half the 120 s test timeout
            spec, "keyjob", timeout=_CHILD_TIMEOUT
        )
    assert result["status"] == "report"
    assert _DOTENV_KEY not in repr(result)
    assert result["message"] == "key=[redacted-grant-value]"
    assert "env: [redacted-grant-value]" in result.get("output", "")


def test_a_command_that_prints_the_key_gets_it_masked():
    ok = run_command_sandboxed(  # flake-ok: child deadline at half the 120 s test timeout
        'echo "key=$KIRO_API_KEY"', timeout=_CHILD_TIMEOUT, job_id="keycmd"
    )
    failed = run_command_sandboxed(  # flake-ok: child deadline at half the 120 s test timeout
        'echo "out=$KIRO_API_KEY"; echo "err=$KIRO_API_KEY" >&2; exit 3',
        timeout=_CHILD_TIMEOUT,
        job_id="keycmd",
    )
    assert ok["output"].strip() == "key=[redacted-grant-value]"
    assert failed["status"] == "error"
    assert _DOTENV_KEY not in repr(failed)
    assert "out=[redacted-grant-value]" in failed["stdout"]
    assert "err=[redacted-grant-value]" in failed["stderr"]


def test_a_command_child_gets_the_key(spawn_env):
    env = spawn_env(run_command_sandboxed, "true", job_id="keycmd")
    assert env.get("KIRO_API_KEY") == _DOTENV_KEY


def test_a_key_in_the_gateway_environment_wins(spawn_env, monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key-from-environ")
    env = spawn_env(run_command_sandboxed, "true", job_id="keycmd")
    assert env.get("KIRO_API_KEY") == "kiro-key-from-environ"


def test_no_key_anywhere_adds_none(spawn_env, _container_home):
    (_container_home / ".env").write_text("OTHER=1\n", encoding="utf-8")
    env = spawn_env(run_command_sandboxed, "true", job_id="keycmd")
    assert "KIRO_API_KEY" not in env


def test_a_sandboxed_command_child_keeps_the_key_masked(spawn_env, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.cron_script.wrap_argv", lambda argv, **k: (["sandbox-launcher", *argv], None)
    )
    env = spawn_env(run_command_sandboxed, "true", job_id="keycmd")
    assert "KIRO_API_KEY" not in env


def test_a_sandboxed_script_child_keeps_the_key_masked(spawn_env, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.cron_script.wrap_argv", lambda argv, **k: (["sandbox-launcher", *argv], None)
    )
    spec = _script("def run(ctx):\n    return None\n")
    env = spawn_env(run_script_sandboxed, spec, "keyjob")
    assert "KIRO_API_KEY" not in env


def test_a_stored_key_with_a_nul_is_left_out_and_the_child_still_starts(spawn_env, _container_home):
    (_container_home / ".env").write_bytes(b"KIRO_API_KEY=bad\x00key\n")
    env = spawn_env(run_command_sandboxed, "true", job_id="keycmd")
    assert "KIRO_API_KEY" not in env


def test_a_key_from_the_gateway_environment_is_masked_too(monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key-from-environ")
    result = run_command_sandboxed(  # flake-ok: child deadline at half the 120 s test timeout
        'echo "key=$KIRO_API_KEY"', timeout=_CHILD_TIMEOUT, job_id="keycmd"
    )
    assert result["output"].strip() == "key=[redacted-grant-value]"


def test_a_grant_named_like_the_key_keeps_its_value_in_the_scrub():
    from kiro_crew.cron_script import _scrub_grant_values, _with_kiro_api_key

    values = _with_kiro_api_key({"KIRO_API_KEY": "granted-value"}, {"KIRO_API_KEY": _DOTENV_KEY})
    text = _scrub_grant_values(f"a={_DOTENV_KEY} b=granted-value", values)
    assert text == "a=[redacted-grant-value] b=[redacted-grant-value]"
