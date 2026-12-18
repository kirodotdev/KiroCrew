"""``kirocrew doctor``'s kiro-cli sign-in probe gets the key a session spawn gets.

kiro-cli treats ``KIRO_API_KEY`` as a whole sign-in. A session spawn is handed the
key from the data home's ``.env`` when its environment has none, so the probe has
to be handed it too: otherwise doctor reports a host whose sessions run as signed
out.
"""

from __future__ import annotations

import os
import types
from typing import Any

import pytest

from kiro_crew import cli_doctor
from kiro_crew.config.loader import CRED_KIRO_API_KEY, env_path

_MARKER = "KIROCREW_TEST_DOCTOR_PROBE_MARKER"


class _Whoami:
    """Stands in for ``kiro-cli whoami``: exit 0 when the child holds the key."""

    def __init__(self) -> None:
        self.envs: list[dict[str, str]] = []

    def run(self, argv: list[str], **kwargs: Any) -> types.SimpleNamespace:
        assert argv == ["planted-kiro-cli", "whoami"]
        # No ``env`` means the child inherits this process's environment.
        passed = kwargs.get("env")
        env = dict(os.environ if passed is None else passed)
        self.envs.append(env)
        return types.SimpleNamespace(returncode=0 if env.get(CRED_KIRO_API_KEY) else 1)


@pytest.fixture
def whoami(monkeypatch: pytest.MonkeyPatch) -> _Whoami:
    fake = _Whoami()
    monkeypatch.setattr(cli_doctor, "resolve_kiro_cli", lambda: "planted-kiro-cli")
    monkeypatch.setattr(cli_doctor, "subprocess", types.SimpleNamespace(run=fake.run))
    monkeypatch.delenv(CRED_KIRO_API_KEY, raising=False)
    monkeypatch.setenv(_MARKER, "inherited")
    return fake


def test_a_key_only_in_the_data_homes_env_file_reads_as_signed_in(whoami: _Whoami) -> None:
    env_path().write_text(f"{CRED_KIRO_API_KEY}=from-file\n", encoding="utf-8")

    assert cli_doctor._kiro_cli_signed_in() is True

    (env,) = whoami.envs
    assert env[CRED_KIRO_API_KEY] == "from-file"
    # The rest of the environment is still this shell's.
    assert env[_MARKER] == "inherited"
    # The key went to the child alone, not into doctor's own environment, which
    # every later probe of the same report inherits.
    assert CRED_KIRO_API_KEY not in os.environ


def test_a_key_in_the_shell_wins_over_the_env_file(
    whoami: _Whoami, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path().write_text(f"{CRED_KIRO_API_KEY}=from-file\n", encoding="utf-8")
    monkeypatch.setenv(CRED_KIRO_API_KEY, "from-shell")

    assert cli_doctor._kiro_cli_signed_in() is True

    (env,) = whoami.envs
    assert env[CRED_KIRO_API_KEY] == "from-shell"


def test_no_key_anywhere_still_reads_as_signed_out(whoami: _Whoami) -> None:
    assert not env_path().exists()

    assert cli_doctor._kiro_cli_signed_in() is False

    (env,) = whoami.envs
    assert CRED_KIRO_API_KEY not in env
    assert env[_MARKER] == "inherited"
