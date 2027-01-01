"""Remote Control on an edition that composes its own tunnel, not the Kiro relay.

Such an edition never builds a relay client, so no restart connects Remote Control
there. The route and ``kirocrew remote-control status`` must say that the way a
locked build does, and must not offer a restart.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import pytest_asyncio

#: A profile that is not the public standalone one, so a companion composed the context.
_EDITION = "edition-under-test"


@pytest.fixture
def config_file(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: path)
    monkeypatch.setattr(
        "kiro_crew.config.loader.config_local_path", lambda: tmp_path / "local.json"
    )
    return path


def _compose(monkeypatch, *, profile: str, relay: bool) -> None:
    """Install a context whose tunnel slot is, or is not, the Kiro relay's provider."""
    tunnel = SimpleNamespace(kiro_relay=True) if relay else SimpleNamespace()
    context = SimpleNamespace(profile=profile, tunnel=tunnel)
    monkeypatch.setattr("kiro_crew.platform.context.current_context", lambda: context)


def _sign_in(monkeypatch) -> None:
    """A stored personal sign-in that could host, so only the tunnel decides."""
    token = SimpleNamespace(
        identity="identity_center",
        profile_arn="arn:aws:codewhisperer:us-east-1:000000000000:profile/STANDINPROFILE",
    )
    vault = SimpleNamespace(resolve=lambda: token)
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: vault)


@pytest_asyncio.fixture
async def client(monkeypatch, config_file):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.config import live
    from kiro_crew.dashboard.handlers import remote_control as handler
    from kiro_crew.remote_control import guard as guard_mod

    async def _owner(_request, _op):
        return None

    monkeypatch.setattr(handler, "require_owner_dashboard_request", _owner)
    monkeypatch.setattr(handler, "sel", lambda: MagicMock())
    monkeypatch.setattr(live, "_WATCH", None)
    # This gateway runs no relay client, as an edition with its own tunnel never does.
    monkeypatch.setattr(guard_mod, "_guard", None)
    app = web.Application()
    app.router.add_get("/api/remote-control", handler.api_remote_control_get)
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


_ROUTE_BASE = {"running": False, "connecting": False, "relayed": False}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tunnel", "profile", "relay", "lts", "body"),
    [
        # A personal sign-in, on only by default: no restart would ever connect it.
        (
            {},
            _EDITION,
            False,
            False,
            {"requested": True, "locked": False, "restart_needed": False, "edition_tunnel": True},
        ),
        # Someone ran `on`: the same.
        (
            {"relay_enabled": True},
            _EDITION,
            False,
            False,
            {"requested": True, "locked": False, "restart_needed": False, "edition_tunnel": True},
        ),
        # Off by the setting: the card hides; the flag still says why `on` cannot help.
        (
            {"relay_enabled": False},
            _EDITION,
            False,
            False,
            {"requested": False, "locked": False, "restart_needed": False, "edition_tunnel": True},
        ),
        # A locked build that is also an edition: the lock already says it, no restart.
        (
            {"relay_enabled": True},
            _EDITION,
            False,
            True,
            {"requested": True, "locked": True, "restart_needed": False},
        ),
        # An edition whose tunnel slot IS the relay hosts after a restart, as before.
        (
            {"relay_enabled": True},
            _EDITION,
            True,
            False,
            {"requested": True, "locked": False, "restart_needed": True},
        ),
        # The public composition with the relay off at boot: a restart builds it.
        (
            {"relay_enabled": True},
            "standalone",
            False,
            False,
            {"requested": True, "locked": False, "restart_needed": True},
        ),
    ],
    ids=["by-default", "turned-on", "turned-off", "locked", "edition-relay", "public"],
)
async def test_the_route_offers_no_restart_on_an_edition_tunnel(
    client, config_file, monkeypatch, tunnel: dict, profile: str, relay: bool, lts: bool, body: dict
) -> None:
    from kiro_crew import edition

    _sign_in(monkeypatch)
    _compose(monkeypatch, profile=profile, relay=relay)
    monkeypatch.setattr(edition, "is_lts", lambda: lts)
    config_file.write_text(json.dumps({"tunnel": tunnel}), encoding="utf-8")
    got = await (await client.get("/api/remote-control")).json()
    assert got == {**_ROUTE_BASE, **body}


async def _edition_with_a_bad_lease_url(client, config_file, monkeypatch) -> dict[str, Any]:
    _compose(monkeypatch, profile=_EDITION, relay=False)
    tunnel = {"relay_enabled": True, "relay_lease_url": "http://lease.example.com"}
    config_file.write_text(json.dumps({"tunnel": tunnel}), encoding="utf-8")
    return await (await client.get("/api/remote-control")).json()


@pytest.mark.asyncio
async def test_an_edition_tunnel_names_no_relay_start_problem(
    client, config_file, monkeypatch
) -> None:
    # The relay's lease settings never apply here, so they are not a reason to show.
    got = await _edition_with_a_bad_lease_url(client, config_file, monkeypatch)
    assert "problem" not in got
    assert got["edition_tunnel"] is True


def _status(monkeypatch, capsys, as_json: bool) -> str:
    from kiro_crew.remote_control.cli import run

    with pytest.raises(SystemExit):
        run(argparse.Namespace(remote_control_action="status", json=as_json))
    return capsys.readouterr().out


@pytest.mark.parametrize("tunnel", [{}, {"relay_enabled": True}], ids=["by-default", "turned-on"])
def test_status_says_an_edition_tunnel_is_managed_by_this_build(
    config_file, monkeypatch, capsys, tunnel: dict
) -> None:
    from kiro_crew.remote_control.cli import LOCKED_NOTICE

    _sign_in(monkeypatch)
    _compose(monkeypatch, profile=_EDITION, relay=False)
    config_file.write_text(json.dumps({"tunnel": tunnel}), encoding="utf-8")
    assert _status(monkeypatch, capsys, False) == f"Remote Control: off\n{LOCKED_NOTICE}\n"
    assert json.loads(_status(monkeypatch, capsys, True)) == {
        "requested": True,
        "locked": False,
        "by_default": not tunnel,
        "edition_tunnel": True,
    }


def test_status_of_an_edition_whose_tunnel_is_the_relay_is_unchanged(
    config_file, monkeypatch, capsys
) -> None:
    _sign_in(monkeypatch)
    _compose(monkeypatch, profile=_EDITION, relay=True)
    config_file.write_text(json.dumps({"tunnel": {"relay_enabled": True}}), encoding="utf-8")
    assert _status(monkeypatch, capsys, False) == "Remote Control: on\n"
    assert "edition_tunnel" not in json.loads(_status(monkeypatch, capsys, True))


def test_an_edition_keeping_the_core_choice_with_the_relay_off_is_not_an_edition_tunnel(
    monkeypatch,
):
    """The public choice while the relay is off at boot: a restart after `on` builds it."""
    from kiro_crew.platform import bootstrap
    from kiro_crew.remote_control import setting

    monkeypatch.setattr("kiro_crew.edition_locks.relay_selected", lambda cfg: False)
    tunnel = bootstrap._public_tunnel_provider(MagicMock())
    context = SimpleNamespace(profile=_EDITION, tunnel=tunnel)
    monkeypatch.setattr("kiro_crew.platform.context.current_context", lambda: context)
    assert setting.edition_tunnel() is False


def test_an_editions_own_no_op_tunnel_is_an_edition_tunnel(monkeypatch):
    from kiro_crew.platform.defaults import DefaultTunnelProvider
    from kiro_crew.remote_control import setting

    context = SimpleNamespace(profile=_EDITION, tunnel=DefaultTunnelProvider())
    monkeypatch.setattr("kiro_crew.platform.context.current_context", lambda: context)
    assert setting.edition_tunnel() is True
