"""The harness gateway's ``--headless`` switch, and what it never inherits.

A test run from inside a Kiro Crew session inherits the variables the running
gateway exports to its sessions. A harness gateway that kept them would take that
gateway's checkout, interpreter and port as its own.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from kiro_crew.testing import harness

_RUNNING = {
    "KIROCREW_PORT": "7776",
    "KIROCREW_BOUND_PORT": "7776",
    "KIROCREW_BOUND_HOST": "::1",
    "KIROCREW_PROJECT_DIR": "/operator/checkout",
    "KIROCREW_RUNTIME_PYTHON": "/operator/checkout/.venv/bin/python3",
    "KIROCREW_SPAWN_HOME": "/operator/data-home",
    "KIROCREW_SPAWN_INSTANCE": "operator-instance",
    "KIROCREW_SPAWN_OWNER": "4242:1",
}


@pytest.mark.parametrize("skip_model_download", [True, False])
def test_a_harness_gateway_inherits_nothing_that_names_the_running_one(
    tmp_path, monkeypatch, skip_model_download
) -> None:
    for name, value in _RUNNING.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("KIROCREW_EMBED_MODEL_URL", "https://127.0.0.1:9/never-served.gguf")
    env = harness.harness_environment(
        tmp_path, tmp_path / "src", skip_model_download=skip_model_download
    )
    assert not set(_RUNNING) & set(env), sorted(set(_RUNNING) & set(env))
    # Knobs a test exports on purpose still reach the gateway.
    assert env["KIROCREW_EMBED_MODEL_URL"] == "https://127.0.0.1:9/never-served.gguf"


@pytest.mark.parametrize("headless", [False, True])
def test_the_launch_passes_headless_only_when_asked(tmp_path, headless) -> None:
    with patch.object(harness.subprocess, "Popen") as spawn:
        harness._launch_gateway(
            tmp_path, {}, fixture=None, approval="reads", crons=False, headless=headless
        )
    assert ("--headless" in spawn.call_args.args[0]) is headless
