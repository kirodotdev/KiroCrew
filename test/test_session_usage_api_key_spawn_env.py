"""The usage refresh hands its kiro-cli children the ``KIRO_API_KEY`` kept only in ``.env``.

The Docker entrypoint moves the key out of the gateway's environment into the data home's
``.env``, and kiro-cli reads it from its own environment: a child started without it reports
signed out (``whoami``) and prints no plan (``/usage``). The fake kiro-cli below answers from
the environment each child was started with, as kiro-cli does.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from session_usage_helpers import SAMPLE_USAGE, _api_result, _mock_proc, _reset_usage_globals

import kiro_crew.dashboard.handlers.sessions as sessions_mod

_KEY = "ksk_example"


class _FakeKiroCli:
    """Records whether each spawn carried the key and answers as kiro-cli would."""

    def __init__(self) -> None:
        self.spawns: list[tuple[str, bool]] = []

    async def __call__(self, argv, **kwargs):
        has_key = kwargs["env"].get("KIRO_API_KEY") == _KEY
        if "whoami" in argv:
            self.spawns.append(("whoami", has_key))
            if has_key:
                proc = _mock_proc(json.dumps({"accountType": "ApiKey", "email": None}).encode())
                proc.returncode = 0
            else:
                proc = _mock_proc(b'{"account":null}\n')
                proc.returncode = 1
            return proc
        self.spawns.append(("/usage", has_key))
        out = SAMPLE_USAGE if has_key else "Failed to open browser for authentication\n"
        proc = _mock_proc(out.encode())
        proc.returncode = 0
        return proc


@pytest.fixture(autouse=True)
def _key_only_in_dot_env(tmp_path: Path, _floor_monkeypatch):
    _reset_usage_globals()
    env_file = tmp_path / ".env"
    env_file.write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    # The loader facade mirrors this patch into loader_credentials, where .env is read.
    _floor_monkeypatch.setattr("kiro_crew.config.loader.env_path", lambda: env_file)
    _floor_monkeypatch.delenv("KIRO_API_KEY", raising=False)
    _floor_monkeypatch.setattr(
        sessions_mod, "_wrap_argv_whoami", lambda b: ([b, "whoami", "--format", "json"], None)
    )
    _floor_monkeypatch.setattr(
        sessions_mod, "_wrap_argv_usage_scrape", lambda b: ([b, "/usage"], None)
    )
    _floor_monkeypatch.setattr(sessions_mod, "cgroup_scope_argv", lambda argv: argv)
    yield
    _reset_usage_globals()


@pytest.mark.asyncio
async def test_a_key_only_in_dot_env_reaches_both_children_and_its_credits_show():
    kiro = _FakeKiroCli()
    no_credential = _api_result(None, sessions_mod.kiro_usage_api.AUTH_NO_CREDENTIAL)
    with (
        patch.object(sessions_mod, "_resolve_kiro_bin_for_spawn", return_value="/bin/kiro-cli"),
        patch.object(
            sessions_mod.kiro_usage_api, "fetch_usage_limits", return_value=no_credential
        ) as fetch,
        patch.object(sessions_mod, "spawn_supervised_oneshot", kiro),
    ):
        await sessions_mod._fetch_usage_bg()
    assert {name for name, _ in kiro.spawns} == {"whoami", "/usage"}
    assert all(has_key for _, has_key in kiro.spawns), kiro.spawns
    # whoami reported the key, so the bearer-token API read was skipped.
    fetch.assert_not_called()
    assert sessions_mod._usage_cache.get("credits_plan") == 10000.0
    assert sessions_mod._usage_cache.get("account_type") == "ApiKey"
    assert sessions_mod._usage_scrape_failures == 0
    # The key goes into each child's copy only, never back into the gateway's environ.
    assert "KIRO_API_KEY" not in os.environ
