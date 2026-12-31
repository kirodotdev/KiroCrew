"""A script or command cron's child sees the job's own ``env`` block.

``CronJob.env`` already reaches an agent cron's session. The script and command
runners take it as ``job_env`` and add it to the cleaned child environment, so the
cron deny set, the granted secret names and the ``sanitize_spec_env`` strip still win.

One real script child and one real command child prove the delivery end to end; the
filtering cases read the environment the runner hands the spawn, so they start no
interpreter.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import kiro_crew.cron_script as cron_script
from kiro_crew.cron_script import (
    compute_secret_env_pin,
    run_command_sandboxed,
    run_script_sandboxed,
)
from kiro_crew.config.service_sections import CronConfig
from kiro_crew.secrets import SecretVault

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="POSIX spawn plumbing"),
    pytest.mark.xdist_group("cron_job_env"),
]

# Half the suite's 120 s per-test timeout, so a stalled child fails by name.
_CHILD_TIMEOUT = 60


@pytest.fixture(autouse=True)
def _isolated_home(_floor_monkeypatch, tmp_path, named_cron_caller, posix_test_shell):
    monkeypatch = _floor_monkeypatch
    home = tmp_path / "crew-home"
    home.mkdir()
    # The absence asserts must not depend on what the host exports.
    monkeypatch.delenv("K6_ENV", raising=False)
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
    path = crons / "env_probe.py"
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


def test_script_child_sees_the_job_env(tmp_path, monkeypatch):
    monkeypatch.setenv("K6_ENV", "parent")
    spec = _script(
        "def run(ctx):\n"
        "    keys = ('K6_ENV', 'K6_ONLY', 'KIROCREW_SESSION_KEY')\n"
        "    raise Report('|'.join(repr(os.environ.get(k)) for k in keys))\n"
    )
    job_env = {"K6_ENV": "1", "K6_ONLY": "x", "KIROCREW_SESSION_KEY": "cron:evil"}
    with patch("pathlib.Path.home", return_value=tmp_path):
        result = run_script_sandboxed(  # flake-ok: child deadline at half the 120 s test timeout
            spec, "envjob", timeout=_CHILD_TIMEOUT, job_env=job_env
        )
    # The job value beats the inherited one; the runner's own identity beats the job's.
    assert result == {"status": "report", "message": "'1'|'x'|'cron:envjob'"}


def test_command_child_sees_the_job_env():
    result = run_command_sandboxed(
        'echo "K6_ENV=[${K6_ENV}]"',
        timeout=_CHILD_TIMEOUT,  # flake-ok: child deadline at half the 120 s test timeout
        job_id="envcmd",
        job_env={"K6_ENV": "1"},
    )
    assert result["status"] == "ok", result
    assert result["output"].strip() == "K6_ENV=[1]"


_REFUSED = {
    "KIROCREW_APPROVAL_MODE": "auto",
    "KIROCREW_SECURITY_POLICY": "/tmp/p.json",
    "KIROCREW_ADMISSION_POLICY": "/tmp/a.json",
    "KIROCREW_HOME": "/tmp/job-home",
    "KIROCREW_PROFILE": "job-profile",
    "KIROCREW_INTERNAL_SECRET": "job-secret",
    "SLACK_BOT_TOKEN": "xoxb-job",
    "slack_bot_token": "xoxb-job-lower",
    "LD_PRELOAD": "/tmp/x.so",
    "HOME": "/tmp/job-home-dir",
    "home": "/tmp/job-home-lower",
    "BASH_ENV": "/tmp/job-bashrc",
    "PYTHONPATH": "/tmp/job-pypath",
    "BASH_FUNC_echo%%": "() { :; }",
    "PATH": "/x:$PATH",
    "SHELLOPTS": "xtrace",
    "PS4": "$(cat ~/.ssh/id_ed25519)",
    "BASHOPTS": "extglob",
    "PROMPT_COMMAND": "id",
    "GIT_SSH_COMMAND": "cat ~/.ssh/id_ed25519; exit 1",
    "NODE_OPTIONS": "--require /tmp/x.js",
    "NODE_PATH": "/tmp/node",
    "pager": "/tmp/pager",
    "_KIROCREW_DIAL_PORT": "1",
    "_KIROCREW_CRON_SCRIPT_CHILD": "job",
}


@pytest.mark.parametrize("kind", ["script", "command"])
def test_reserved_and_denied_keys_never_reach_the_child(kind, spawn_env, tmp_path):
    job_env = {**_REFUSED, "K6_ENV": "1"}
    if kind == "command":
        env = spawn_env(run_command_sandboxed, "true", job_id="envcmd2", job_env=job_env)
    else:
        spec = _script("def run(ctx):\n    pass\n")
        with patch("pathlib.Path.home", return_value=tmp_path):
            env = spawn_env(run_script_sandboxed, spec, "envjob2", job_env=job_env)
    assert env["K6_ENV"] == "1"
    for key, value in _REFUSED.items():
        assert env.get(key) != value, key


def test_no_job_env_leaves_the_child_env_unchanged(spawn_env):
    env = spawn_env(run_command_sandboxed, "true", job_id="envcmd3")
    assert "K6_ENV" not in env


def test_a_secret_granted_script_gets_no_job_env(spawn_env, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.cron_script.wrap_argv",
        lambda argv, **k: ([argv[0], "-X", "utf8", *argv[1:]], None),
    )
    SecretVault(cron_script.config_dir()).set_sync("slack-sandbox", "xoxb-script")
    spec = _script("def run(ctx):\n    pass\n")
    grant = {"MY_SANDBOX_TOKEN": "slack-sandbox"}
    with patch("pathlib.Path.home", return_value=tmp_path):
        pin = compute_secret_env_pin(spec, "", job_id="grantjob", grant=grant)
        env = spawn_env(
            run_script_sandboxed,
            spec,
            "grantjob",
            secret_env=grant,
            secret_env_pin=pin,
            job_env={"K6_ENV": "1"},
        )
    assert "K6_ENV" not in env


def _store_key(home, monkeypatch, value="stored-key"):
    """A container's state: the key only in the data home's .env, none in the gateway env."""
    (home / ".env").write_text(f"KIRO_API_KEY={value}\n")
    monkeypatch.delenv("KIRO_API_KEY", raising=False)


def _share_key(monkeypatch, on=True):
    """The owner's ``cron.share_kiro_api_key`` switch, as the live config reads it."""
    snapshot = SimpleNamespace(cron=SimpleNamespace(share_kiro_api_key=on))
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: snapshot)


def _spawned_env(kind, spawn_env, tmp_path, job_env=None):
    if kind == "command":
        return spawn_env(run_command_sandboxed, "true", job_id="keycmd", job_env=job_env)
    spec = _script("def run(ctx):\n    pass\n")
    with patch("pathlib.Path.home", return_value=tmp_path):
        return spawn_env(run_script_sandboxed, spec, "keyjob", job_env=job_env)


def test_the_switch_is_off_by_default():
    assert CronConfig().share_kiro_api_key is False


@pytest.mark.parametrize("kind", ["script", "command"])
def test_child_gets_the_stored_kiro_api_key_when_shared(
    kind, _isolated_home, monkeypatch, spawn_env, tmp_path
):
    _store_key(_isolated_home, monkeypatch)
    _share_key(monkeypatch)
    assert _spawned_env(kind, spawn_env, tmp_path)["KIRO_API_KEY"] == "stored-key"


@pytest.mark.parametrize("kind", ["script", "command"])
def test_child_gets_no_stored_key_by_default(
    kind, _isolated_home, monkeypatch, spawn_env, tmp_path
):
    """No opt-in: the config the gateway loads leaves the switch off, so no key."""
    _store_key(_isolated_home, monkeypatch)
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
    assert "KIRO_API_KEY" not in _spawned_env(kind, spawn_env, tmp_path)


@pytest.mark.parametrize("kind", ["script", "command"])
def test_child_gets_no_stored_key_when_the_switch_is_off(
    kind, _isolated_home, monkeypatch, spawn_env, tmp_path
):
    _store_key(_isolated_home, monkeypatch)
    _share_key(monkeypatch, on=False)
    assert "KIRO_API_KEY" not in _spawned_env(kind, spawn_env, tmp_path)


@pytest.mark.parametrize("on", [True, False])
def test_gateway_env_key_is_inherited_either_way(
    on, _isolated_home, monkeypatch, spawn_env, tmp_path
):
    """A native gateway's own key is inherited as before; the switch does not touch it."""
    _store_key(_isolated_home, monkeypatch)
    monkeypatch.setenv("KIRO_API_KEY", "gateway-key")
    _share_key(monkeypatch, on=on)
    assert _spawned_env("command", spawn_env, tmp_path)["KIRO_API_KEY"] == "gateway-key"


def _fake_kiro_cli(tmp_path, monkeypatch):
    """A ``kiro-cli`` on PATH whose ``whoami`` is signed in only with a key in its env.

    A stand-in for the real binary, which needs a valid key and the network.
    """
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    cli = bin_dir / "kiro-cli"
    cli.write_text(
        '#!/bin/sh\nif [ -n "$KIRO_API_KEY" ]; then echo "signed in"; exit 0; fi\n'
        'echo "not signed in"; exit 1\n'
    )
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.mark.parametrize(
    ("on", "status", "said"), [(True, "ok", "signed in"), (False, "error", "")]
)
def test_a_command_jobs_kiro_cli_is_signed_in_only_when_shared(
    on, status, said, _isolated_home, monkeypatch, tmp_path
):
    _store_key(_isolated_home, monkeypatch)
    _fake_kiro_cli(tmp_path, monkeypatch)
    _share_key(monkeypatch, on=on)
    result = run_command_sandboxed(
        "kiro-cli whoami",
        timeout=_CHILD_TIMEOUT,  # flake-ok: child deadline at half the 120 s test timeout
        job_id="whoamicmd",
    )
    assert result["status"] == status, result
    if said:
        assert result["output"].strip() == said


def test_a_script_that_never_runs_kiro_cli_gets_no_key_without_the_switch(
    _isolated_home, monkeypatch, tmp_path
):
    _store_key(_isolated_home, monkeypatch)
    _share_key(monkeypatch, on=False)
    spec = _script("def run(ctx):\n    raise Report(repr(os.environ.get('KIRO_API_KEY')))\n")
    with patch("pathlib.Path.home", return_value=tmp_path):
        result = run_script_sandboxed(  # flake-ok: child deadline at half the 120 s test timeout
            spec, "nokeyjob", timeout=_CHILD_TIMEOUT
        )
    assert result == {"status": "report", "message": "None"}
