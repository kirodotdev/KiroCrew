"""Every kiro-cli child Crew spawns names Crew as its client application.

kiro-cli stamps ``KIRO_CLI_CLIENT_APPLICATION`` onto the user-agent of every
request it sends to its model backend (``clientApp/<value>``). ``clientInfo.name``
does not reach there, so without this variable a backend-side record cannot tell a
Crew-driven request from any other kiro-cli request. The KAS harness drops an
inherited value, which would keep a KAS session's gateway stubs up after a reconnect ends.
"""

from __future__ import annotations

import pytest

from kiro_crew import kiro_cli
from kiro_crew.acp import kas_bundle
from kiro_crew.acp.harness._common import apply_client_application_env
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.harness.kiro import KiroHarness
from kiro_crew.acp.types import KIRO_CLI_CLIENT_APPLICATION, KIRO_CLI_CLIENT_APPLICATION_ENV


@pytest.fixture
def quiet_credentials(monkeypatch):
    """Silence the credential half of both harness hooks, which reads the data home."""
    monkeypatch.setattr(
        "kiro_crew.config.loader.inject_kiro_cli_api_key", lambda _env: None, raising=True
    )
    monkeypatch.setattr(
        "kiro_crew.config.loader.strip_kiro_cli_api_key", lambda _env: None, raising=True
    )


def test_the_name_is_the_one_kiro_cli_reads() -> None:
    """Pinned: kiro-cli reads this exact spelling, so a rename silently drops the tag."""
    assert KIRO_CLI_CLIENT_APPLICATION_ENV == "KIRO_CLI_CLIENT_APPLICATION"
    assert KIRO_CLI_CLIENT_APPLICATION == "kirocrew"


def test_the_tag_and_the_handshake_name_are_one_constant() -> None:
    """One filter string finds Crew in both channels only while these agree."""
    from kiro_crew.acp.client import CLIENT_NAME

    assert CLIENT_NAME is KIRO_CLI_CLIENT_APPLICATION


def test_an_inherited_value_is_overwritten() -> None:
    env = {KIRO_CLI_CLIENT_APPLICATION_ENV: "SomeOuterHost"}
    apply_client_application_env(env)
    assert env[KIRO_CLI_CLIENT_APPLICATION_ENV] == KIRO_CLI_CLIENT_APPLICATION


def test_the_kiro_harness_applies_it(quiet_credentials) -> None:
    env: dict[str, str] = {}
    KiroHarness().apply_spawn_env(env)
    assert env[KIRO_CLI_CLIENT_APPLICATION_ENV] == KIRO_CLI_CLIENT_APPLICATION


@pytest.fixture
def quiet_kas_host(tmp_path, monkeypatch, quiet_credentials) -> None:
    """Keep the KAS harness's engine probes independent of the host."""
    monkeypatch.setattr(kiro_cli, "mandatory_mcps_drop_allowed", lambda _binary: False)
    monkeypatch.setattr(kas_bundle, "kas_engines_root", lambda home=None: tmp_path / "kas")
    monkeypatch.setattr(kas_bundle, "bundled_kas_root", lambda: None)


def _kas_binary(route: str, tmp_path) -> str | None:
    if route == "bundle":
        return str(tmp_path / "kas" / "0.66.33" / "node" / "bin" / "node")
    if route == "relay-kiro-cli":
        return str(tmp_path / "bin" / "kiro-cli")
    return None


@pytest.mark.parametrize("route", ["bundle", "relay-default", "relay-kiro-cli"])
def test_the_kas_harness_drops_an_inherited_value(route, tmp_path, quiet_kas_host) -> None:
    """A gateway started under a Crew-run kiro-cli must not hand the marker to KAS.

    A stub that inherits it stays up after its reconnect ends, so KAS never fails
    the later calls as "Not connected" and never queues the turn-start re-attempt.
    """
    env = {KIRO_CLI_CLIENT_APPLICATION_ENV: KIRO_CLI_CLIENT_APPLICATION}
    KasHarness().apply_spawn_env(env, spawned_binary=_kas_binary(route, tmp_path))
    assert KIRO_CLI_CLIENT_APPLICATION_ENV not in env
