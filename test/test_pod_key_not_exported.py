"""``POD_KIRO_API_KEY`` is never in the host gateway's own environment.

No process on the host signs in with the pod key: the pod boot and the sign-in routes
read the data home's ``.env`` themselves. So the loader keeps it out of ``os.environ``
(``loader_credentials.UNEXPORTED_CREDENTIAL_KEYS``) at boot and on a live ``.env``
change, drops a copy the gateway was started with, and the helpers the gateway starts
(a plain subprocess, a multiprocessing worker, the MCP gateway daemon, the browser
harness) never inherit it. Each negative check has a positive control beside it: an
ordinary ``.env`` credential still reaches the same child.
"""

from __future__ import annotations

import multiprocessing
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.loader_credentials import (
    CRED_POD_KIRO_API_KEY,
    UNEXPORTED_CREDENTIAL_KEYS,
    apply_env_credential_changes,
    drop_unexported_credentials,
    is_unexported_credential,
    reset_boot_raw_env,
    reset_env_owned_keys,
)
from kiro_crew.testing.synthetic_credentials import synth
from kiro_crew.testing.wait import default_timeout

_KEY = "ksk_" + synth(40)
#: An ordinary roster credential that the loader exports, as the positive control. It
#: carries no secret, so a neutral literal is fine.
_CONTROL = "KIROCREW_OWNER_ID"
_CONTROL_VALUE = "control-owner-for-the-export-test"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A data home whose ``.env`` holds the pod key and the control credential."""
    reset_boot_raw_env()
    reset_env_owned_keys()
    crew = tmp_path / "crew"
    crew.mkdir()
    (crew / ".env").write_text(
        f"{CRED_POD_KIRO_API_KEY}={_KEY}\n{_CONTROL}={_CONTROL_VALUE}\n", encoding="utf-8"
    )
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.delenv(CRED_POD_KIRO_API_KEY, raising=False)
    monkeypatch.delenv(_CONTROL, raising=False)
    monkeypatch.delenv("_KIROCREW_CREDS_SCRUBBED", raising=False)
    # A runner the container entrypoint started may carry the launch-ownership marker.
    monkeypatch.delenv("_KIROCREW_LAUNCH_CRED_KEYS", raising=False)
    yield crew
    os.environ.pop(CRED_POD_KIRO_API_KEY, None)
    os.environ.pop(_CONTROL, None)
    reset_boot_raw_env()
    reset_env_owned_keys()


def _load() -> dict[str, str]:
    return KiroCrewConfig.__new__(KiroCrewConfig).load_credentials()


def _child_env_names() -> set[str]:
    """The environment names a plain child of this process starts with."""
    out = subprocess.run(
        [sys.executable, "-c", "import os, sys; sys.stdout.write('\\n'.join(os.environ))"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    return set(out.splitlines())


def _report_env(queue) -> None:  # runs in the multiprocessing child
    queue.put(sorted(os.environ))


def test_the_pod_key_is_an_unexported_credential() -> None:
    assert CRED_POD_KIRO_API_KEY in UNEXPORTED_CREDENTIAL_KEYS
    assert is_unexported_credential(CRED_POD_KIRO_API_KEY)
    assert not is_unexported_credential("KIRO_API_KEY")


def test_boot_does_not_export_the_key_from_env_file(home) -> None:
    creds = _load()
    assert CRED_POD_KIRO_API_KEY not in os.environ
    assert CRED_POD_KIRO_API_KEY not in creds
    assert _KEY not in repr(creds)
    assert os.environ[_CONTROL] == _CONTROL_VALUE


def test_boot_drops_a_key_the_gateway_was_started_with(home, monkeypatch) -> None:
    monkeypatch.setenv(CRED_POD_KIRO_API_KEY, _KEY)
    _load()
    assert CRED_POD_KIRO_API_KEY not in os.environ


def test_a_launch_copy_of_the_key_is_not_reported_as_shadowing_env_file(
    home, monkeypatch, caplog
) -> None:
    import logging

    from kiro_crew.config import loader

    monkeypatch.setattr(loader, "_shadow_checked_env_keys", set(), raising=False)
    # The launch value differs from the saved one; neither reaches a child, and the
    # pod boot reads the saved one, so there is nothing to restart for.
    monkeypatch.setenv(CRED_POD_KIRO_API_KEY, "ksk_" + synth(40, seed=9))
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        _load()
    assert not [r for r in caplog.records if CRED_POD_KIRO_API_KEY in r.getMessage()]
    assert CRED_POD_KIRO_API_KEY not in os.environ


def test_a_case_folded_key_is_not_called_an_unknown_exported_key(home, monkeypatch, caplog) -> None:
    import logging

    from kiro_crew import platform_compat
    from kiro_crew.config import loader

    # Windows folds environment names: pod_kiro_api_key is the same entry.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(loader, "_warned_env_keys", set(), raising=False)
    (home / ".env").write_text(f"{CRED_POD_KIRO_API_KEY.lower()}={_KEY}\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        _load()
    assert not [r for r in caplog.records if "Unknown key" in r.getMessage()]


def test_a_plain_subprocess_does_not_inherit_the_key(home) -> None:
    _load()
    names = _child_env_names()
    assert CRED_POD_KIRO_API_KEY not in names
    assert _CONTROL in names


def test_a_multiprocessing_worker_does_not_inherit_the_key(home) -> None:
    _load()
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    proc = ctx.Process(target=_report_env, args=(queue,))
    proc.start()
    try:
        names = set(queue.get(timeout=default_timeout()))
    finally:
        proc.join(timeout=60)
    assert CRED_POD_KIRO_API_KEY not in names
    assert _CONTROL in names


def test_the_mcp_daemon_and_browser_harness_envs_do_not_carry_the_key(home) -> None:
    from kiro_crew.browser_harness.env import daemon_env
    from kiro_crew.mcp_gateway.manager import _scrub_sensitive_env

    _load()
    for env in (_scrub_sensitive_env(dict(os.environ)), daemon_env(os.environ)):
        assert CRED_POD_KIRO_API_KEY not in env
        assert _KEY not in env.values()


def test_a_live_env_change_never_writes_the_key_and_clears_a_stale_copy(home, monkeypatch) -> None:
    monkeypatch.setenv(CRED_POD_KIRO_API_KEY, _KEY)  # what an older build left behind
    new = {CRED_POD_KIRO_API_KEY: "ksk_" + synth(40, seed=5), _CONTROL: _CONTROL_VALUE}
    applied = apply_env_credential_changes({CRED_POD_KIRO_API_KEY, _CONTROL}, new)
    assert CRED_POD_KIRO_API_KEY not in os.environ
    assert CRED_POD_KIRO_API_KEY in applied
    assert os.environ[_CONTROL] == _CONTROL_VALUE


def test_drop_names_what_it_removed_and_never_a_value() -> None:
    env = {CRED_POD_KIRO_API_KEY: _KEY, "PATH": "/usr/bin"}
    assert drop_unexported_credentials(env) == [CRED_POD_KIRO_API_KEY]
    assert env == {"PATH": "/usr/bin"}


@pytest.mark.asyncio
async def test_the_remove_route_clears_a_stale_environment_value(home, monkeypatch) -> None:
    import asyncio
    import json

    from test_pod_sign_in_routes import _Request

    from kiro_crew.dashboard.handlers import agents, kas_login
    from kiro_crew.dashboard.handlers import pod_sign_in as handler

    class _NullSel:
        def log_api_access(self, **_kw):
            pass

    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    monkeypatch.setattr(kas_login, "sel", lambda: _NullSel())
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _NullSel())
    # The key saved with an older build, which exported it.
    monkeypatch.setenv(CRED_POD_KIRO_API_KEY, _KEY)
    resp = await handler.api_pod_sign_in_remove(_Request({}, path="/api/pods/sign-in/remove"))
    assert resp.status == 200, resp.text
    assert json.loads(resp.text)["has_key"] is False
    assert CRED_POD_KIRO_API_KEY not in os.environ
    assert CRED_POD_KIRO_API_KEY not in (home / ".env").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_the_save_route_writes_env_file_only(home, monkeypatch) -> None:
    import asyncio

    from test_pod_sign_in_routes import _Request

    from kiro_crew.dashboard.handlers import agents, kas_login
    from kiro_crew.dashboard.handlers import pod_sign_in as handler

    class _NullSel:
        def log_api_access(self, **_kw):
            pass

    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    monkeypatch.setattr(kas_login, "sel", lambda: _NullSel())
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _NullSel())
    other = "ksk_" + synth(40, seed=5)
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": other}))
    assert resp.status == 200, resp.text
    assert f"{CRED_POD_KIRO_API_KEY}={other}" in (home / ".env").read_text(encoding="utf-8")
    assert CRED_POD_KIRO_API_KEY not in os.environ
    assert CRED_POD_KIRO_API_KEY not in _child_env_names()


def test_the_gateway_side_pod_cli_child_never_gets_the_key(home, monkeypatch) -> None:
    """``ctx.pods.cli`` starts ``pod up`` from the gateway on a detached host; a copy an
    older build left in the gateway's environment must not ride along. The detached boot
    it leads to reads the key from the host's ``.env`` itself (the test below)."""
    from kiro_crew.apps import pods_cli

    monkeypatch.setenv(CRED_POD_KIRO_API_KEY, _KEY)
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(home / "pods"))
    env = pods_cli.child_env()
    assert CRED_POD_KIRO_API_KEY not in env and env["KIROCREW_POD_ROOT"] == str(home / "pods")


def test_the_pod_boot_still_reads_the_key_from_env_file(home) -> None:
    from kiro_crew.pod import sign_in as pod_sign_in

    (home / "config.json").write_text('{"pods": {"sign_in": "api_key"}}', encoding="utf-8")
    _load()
    got = pod_sign_in.resolve({}, str(home))
    assert (got.mode, got.key) == ("api_key", _KEY)


def test_a_key_only_in_the_launch_environment_does_not_sign_a_pod_in(
    tmp_path: Path, monkeypatch
) -> None:
    """Pods read the key from the host's ``.env`` only, which is where Docker's
    entrypoint stores a launch-provided one; outside Docker a launch value is unused."""
    from kiro_crew.pod import sign_in as pod_sign_in

    crew = tmp_path / "crew"
    crew.mkdir()
    (crew / "config.json").write_text('{"pods": {"sign_in": "api_key"}}', encoding="utf-8")
    monkeypatch.setenv(CRED_POD_KIRO_API_KEY, _KEY)
    assert pod_sign_in.resolve({}, str(crew)).mode == "host"
