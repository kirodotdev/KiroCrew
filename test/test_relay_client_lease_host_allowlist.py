"""The relay client sends its lease credential only to a known Kiro lease host.

``tunnel.relay_lease_url`` may name a built-in Kiro control plane host (the table
``tunnel.relay_lease_region`` picks from), a host the ``KIROCREW_RELAY_LEASE_HOSTS``
environment variable names, or this machine's loopback for a local test lease
service. Any other host is refused when the settings are checked, and again before
each call puts the credential in a header.
"""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional

import pytest

from kiro_crew.auth.login.control_plane import CONTROL_PLANE_REGIONS, known_control_plane_url
from kiro_crew.config.integration_sections import TunnelConfig
from kiro_crew.relay_client import lease as lease_module
from kiro_crew.relay_client.lease import LeaseHostTokenSource
from kiro_crew.relay_client.provider import RelaySettings, RelaySettingsError
from kiro_crew.relay_client.token_source import HostTokenUnavailable
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.asyncio

US = "https://management.us-east-1.kiro.dev"
FRANKFURT = "https://management.eu-central-1.kiro.dev"
#: Spelled out, so the words a person reads are pinned here and not just reused.
NOT_A_KIRO_LEASE_HOST = (
    "the lease service URL must name a built-in Kiro lease service host (leave "
    "tunnel.relay_lease_url empty and set tunnel.relay_lease_region to pick one), "
    "a host KIROCREW_RELAY_LEASE_HOSTS names, or this machine's loopback"
)
#: A stand-in for a lease service outside the built-in table (a reserved name).
STAGE = "lease.stage.example"


def lease_service_url_problem(url: str) -> Optional[str]:
    # Read off the module at call time, so this file collects on a tree without it.
    return lease_module.lease_service_url_problem(url)


@pytest.fixture(autouse=True)
def _no_listed_hosts(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # A runner whose own environment lists hosts must not change what these tests see.
    _floor_monkeypatch.setattr(lease_module, "_EXTRA_LEASE_HOSTS", frozenset(), raising=False)


async def test_every_host_the_built_in_table_names_is_allowed() -> None:
    # Tied to the table, so a Region added there is allowed without a second list.
    built_in = {known_control_plane_url(region) for region in CONTROL_PLANE_REGIONS}
    assert built_in
    for url in built_in:
        assert lease_service_url_problem(url) is None, url


@pytest.mark.parametrize(
    "url",
    [
        US,
        US + "/",
        US + ":443",
        "https://MANAGEMENT.US-EAST-1.KIRO.DEV",
        FRANKFURT,
        "http://127.0.0.1:8790",
        "https://127.0.0.1:8443/",
        "http://[::1]:8790/",
        "http://localhost:8790",
    ],
)
async def test_a_built_in_host_or_loopback_is_allowed(url: str) -> None:
    assert lease_service_url_problem(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://lease.example.com",
        # Look-alikes: a Kiro name as a prefix, a label, or one letter off.
        "https://management.us-east-1.kiro.dev.example",
        "https://management.us-east-1.kiro.dev.evil.example",
        "https://management-us-east-1.kiro.dev",
        "https://management.us-east-1.kiro.dev.",
        "https://management.us-east-1.kir\u043e.dev",
        "https://evil.example/management.us-east-1.kiro.dev",
        # The same domain is not enough: a Crew's own relay address is under it.
        "https://k7qm3x2vtzr4hbn6cwapfe5dj3.us-east-1.relay.kiro.dev",
        "https://kiro.dev",
        # A built-in host on another port is not the service the table names.
        US + ":8443",
    ],
)
async def test_any_other_https_host_is_refused(url: str) -> None:
    assert lease_service_url_problem(url) == NOT_A_KIRO_LEASE_HOST


async def test_the_shape_rules_still_come_first() -> None:
    assert lease_service_url_problem("http://lease.example.com") == (
        "the lease service URL must be https:// (http:// only for a loopback port-forward)"
    )
    assert lease_service_url_problem("management.us-east-1.kiro.dev") == (
        "the lease service URL must start with https://"
    )


def _settings(url: str) -> RelaySettings:
    tunnel = SimpleNamespace(
        relay_enabled=True,
        relay_lease_url=url,
        relay_lease_credential="secret://crew-key",
        relay_lease_token_type="API_KEY",
    )
    return RelaySettings.from_config(SimpleNamespace(tunnel=tunnel))


async def test_the_settings_check_refuses_a_foreign_lease_host() -> None:
    _settings(US).validate()
    with pytest.raises(RelaySettingsError) as refused:
        _settings("https://management.us-east-1.kiro.dev.example").validate()
    assert str(refused.value) == f"tunnel.relay_lease_url: {NOT_A_KIRO_LEASE_HOST}"


# ── the KIROCREW_RELAY_LEASE_HOSTS override ──


async def test_the_override_reads_exact_host_names_only(caplog: pytest.LogCaptureFixture) -> None:
    parse = lease_module.extra_lease_hosts
    assert parse(None) == frozenset() and parse("") == frozenset() and parse(" , ,") == frozenset()
    assert parse(f" {STAGE} ,Other.Stage.Example,,") == {STAGE, "other.stage.example"}
    refused = [
        "*.stage.example",
        "https://lease.stage.example",
        "lease.stage.example:443",
        "lease.stage.example/base",
        "lease.stage.example.",
        "10.0.0.1",
        "localhost",
        "lease_stage.example",
        "-lease.stage.example",
    ]
    with caplog.at_level("WARNING", logger="kiro_crew.relay_client.lease"):
        assert parse(",".join([*refused, STAGE])) == {STAGE}
    # Counted, never repeated: the variable's text stays out of the log.
    (said,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert f"{len(refused)} entries ignored" in said
    assert "*.stage.example" not in said


async def test_an_override_host_is_allowed_exactly_and_on_the_default_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert lease_service_url_problem(f"https://{STAGE}") == NOT_A_KIRO_LEASE_HOST
    monkeypatch.setattr(lease_module, "_EXTRA_LEASE_HOSTS", frozenset({STAGE}))
    for url in (f"https://{STAGE}", f"https://{STAGE}/", f"https://{STAGE}:443"):
        assert lease_service_url_problem(url) is None, url
    _settings(f"https://{STAGE}").validate()
    for url in (
        f"https://{STAGE}:8443",
        f"https://{STAGE}.evil.example",
        f"https://sub.{STAGE}",
        "https://stage.example",
        f"http://{STAGE}",
    ):
        assert lease_service_url_problem(url) is not None, url
    # The built-in hosts stay allowed beside it.
    assert lease_service_url_problem(US) is None


async def test_the_override_is_read_once_and_no_setting_widens_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Set after the module loaded: the running process keeps the list it started with.
    monkeypatch.setenv(lease_module.LEASE_HOSTS_ENV, STAGE)
    assert lease_service_url_problem(f"https://{STAGE}") == NOT_A_KIRO_LEASE_HOST
    # No tunnel setting names extra hosts, so a config value of that shape is ignored.
    tunnel = SimpleNamespace(
        relay_enabled=True,
        relay_lease_url=f"https://{STAGE}",
        relay_lease_credential="secret://crew-key",
        relay_lease_token_type="API_KEY",
        relay_lease_hosts=STAGE,
    )
    with pytest.raises(RelaySettingsError, match="KIROCREW_RELAY_LEASE_HOSTS"):
        RelaySettings.from_config(SimpleNamespace(tunnel=tunnel)).validate()
    # And the config schema has no such field for Settings or `config set` to write.
    names = [f.name for f in dataclasses.fields(TunnelConfig)]
    assert "relay_lease_url" in names
    assert [name for name in names if "lease_host" in name] == []


def test_the_override_is_read_from_the_environment_the_process_starts_with(
    tmp_path: Path,
) -> None:
    src = Path(lease_module.__file__).resolve().parents[2]
    program = (
        "from kiro_crew.relay_client import lease\n"
        "print(','.join(sorted(lease._EXTRA_LEASE_HOSTS)))\n"
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(src),
        "PYTHONDONTWRITEBYTECODE": "1",
        lease_module.LEASE_HOSTS_ENV: f"{STAGE}, *.stage.example",
    }
    started = subprocess.run(
        [sys.executable, "-c", program],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        # Half the suite's own 120 s test timeout, so the child's bound fires first.
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    assert started.stdout.strip() == STAGE


class _NoPosts:
    """A client session that records any POST, which this file expects none of."""

    closed = False

    def __init__(self) -> None:
        self.posted: List[str] = []

    def post(self, url: str, **_: Any) -> Any:
        self.posted.append(url)
        raise AssertionError("a call went out to a refused lease host")

    async def close(self) -> None:
        pass


async def test_a_source_built_on_a_foreign_host_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Built by hand, past the settings check: the call itself still refuses the host.
    session = _NoPosts()
    monkeypatch.setattr(LeaseHostTokenSource, "_client_session", lambda self: session)
    source = LeaseHostTokenSource(
        lease_url="https://lease.example.com",
        credential=str(tmp_path / "credential"),
        crew_version="0.9.1.0",
        home=tmp_path,
        read_credential=lambda ref: "stand-in-credential",
        token_type="API_KEY",
    )
    try:
        with pytest.raises(HostTokenUnavailable, match="built-in Kiro lease service host"):
            await source.current()
        assert source.stopped_reason == NOT_A_KIRO_LEASE_HOST
        # The release posts on its own path; the same check holds there.
        await source._release("00000000-0000-4000-8000-000000000000")
    finally:
        await source.aclose()
    assert session.posted == []
    # Stopped before the instance ID: nothing was written to send next time either.
    assert not (tmp_path / "relay").exists()
