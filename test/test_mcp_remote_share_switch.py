"""A remote server's share switch turns sharing off and back on.

A remote server has no launch, so switching it on has no approval step: it drops the
operator's opt-out (``mcp_gateway.stub_overrides``), which the shared session and the
Sharing page's row both read.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from body_stream_helpers import attach_body
from dashboard_owner_helpers import owner_claims
from handlers_mcp_coverage_helpers import _payload, _request
from mcp_launch_approval_helpers import toggle_home_fixture  # noqa: F401 -- requested by name

from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.mcp_gateway import remote_share

#: Opts this module out of the conftest fixture that approves every gatewayd launch.
ENFORCE_LAUNCH_APPROVAL = True

URL = "https://files.example/mcp"


def _post(body: dict):
    from aiohttp import web

    request = MagicMock(spec=web.Request)
    request.app = {"state": SimpleNamespace(_mcp_gateway_apply_stub=None)}
    attach_body(request, body)
    return asyncio.run(mcp_mod.api_mcp_gateway_set_stub(owner_claims(request)))


def _row(name: str = "files") -> dict:
    rows = _payload(asyncio.run(mcp_mod.api_mcp_gateway_servers(_request())))["servers"]
    return next(r for r in rows if r["name"] == name)


def _config(tmp_path) -> dict:
    return json.loads((tmp_path / "config.json").read_text())


@pytest.fixture
def remote(toggle_home, tmp_path, monkeypatch):
    import kiro_crew.agent as agent_mod

    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", toggle_home)
    (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": {"enabled": True}}))
    (toggle_home / "a.json").write_text(
        json.dumps({"name": "a", "tools": ["*"], "mcpServers": {"files": {"url": URL}}})
    )
    monkeypatch.setattr(remote_share, "shareable_entry", lambda name, entry: name == "files")
    return tmp_path


def test_switching_a_remote_row_off_then_on_ends_with_no_override_and_shared_again(remote):
    assert _row()["remote_share"] is True and _row()["remote_shared"] is True

    off = _post({"name": "files", "stub": False})
    assert off.status == 200
    assert _config(remote)["mcp_gateway"]["stub_overrides"] == {"files": False}
    assert _row()["remote_shared"] is False and _row()["declined"] is True

    on = _post({"name": "files", "stub": True})
    body = json.loads(on.body)
    assert on.status == 200 and body["ok"] is True and body["sharing_on"] is True
    assert "stub_overrides" not in _config(remote)["mcp_gateway"], "no override left behind"
    assert _row()["remote_shared"] is True and _row()["declined"] is False


def test_switching_on_keeps_the_other_servers_decisions(remote):
    _post({"name": "files", "stub": False})
    config = _config(remote)
    config["mcp_gateway"]["stub_overrides"]["other"] = False
    (remote / "config.json").write_text(json.dumps(config))

    assert _post({"name": "files", "stub": True}).status == 200
    assert _config(remote)["mcp_gateway"]["stub_overrides"] == {"other": False}


def test_a_stdio_server_still_needs_its_launch_approved(remote, toggle_home):
    (toggle_home / "a.json").write_text(
        json.dumps(
            {
                "name": "a",
                "tools": ["*"],
                "mcpServers": {"files": {"url": URL}, "local": {"command": "run"}},
            }
        )
    )
    refused = _post({"name": "local", "stub": True})
    assert refused.status == 409, "only a remote server's switch skips the approval"


def _opt_out(remote) -> None:
    _post({"name": "files", "stub": False})
    assert _config(remote)["mcp_gateway"]["stub_overrides"] == {"files": False}


def test_a_stdio_confirmation_cannot_enable_a_replacement_remote_endpoint(remote, toggle_home):
    """Preview an opted-out stdio server, its declaration becomes a remote url under the
    same name, then confirm with the stdio pin: refused, the opt-out stays."""
    spec = toggle_home / "a.json"
    stdio = {"name": "a", "tools": ["*"], "mcpServers": {"files": {"command": "run"}}}
    spec.write_text(json.dumps(stdio))
    _opt_out(remote)
    stdio_pin = "sha256:stdio-launch-token"  # what the stdio preview showed; opaque here

    spec.write_text(json.dumps({**stdio, "mcpServers": {"files": {"url": URL}}}))
    assert _row()["remote_share"] is True

    refused = _post({"name": "files", "stub": True, "expected_launch": stdio_pin})
    assert refused.status == 409
    assert json.loads(refused.body)["code"] == "launch_changed_since_display"
    assert _config(remote)["mcp_gateway"]["stub_overrides"] == {"files": False}


def test_global_enable_counts_an_eligible_remote_server_that_was_not_opted_out(remote):
    from kiro_crew.dashboard.handlers.mcp_gateway_routes import mcp_sharing_can_turn_on

    (remote / "config.json").write_text(json.dumps({"mcp_gateway": {"enabled": False}}))
    assert mcp_sharing_can_turn_on() is True
    (remote / "config.json").write_text(
        json.dumps({"mcp_gateway": {"enabled": False, "stub_overrides": {"files": False}}})
    )
    assert mcp_sharing_can_turn_on() is False


def _drop(name: str = "files"):
    from aiohttp import web

    from kiro_crew.dashboard.handlers.mcp_remote_share_switch import drop_remote_opt_out

    request = MagicMock(spec=web.Request)
    request.get = lambda key, default=None: default
    return asyncio.run(drop_remote_opt_out(request, name))


def test_switching_on_a_server_with_no_opt_out_writes_nothing(remote):
    before = (remote / "config.json").read_text()
    answer = _drop()
    assert answer.status == 200 and json.loads(answer.body)["stub"] is True
    assert (remote / "config.json").read_text() == before


def test_an_overlay_that_owns_the_overrides_is_named_not_overwritten(remote, monkeypatch):
    monkeypatch.setattr(mcp_mod, "_local_overlay_section", lambda: {"stub_overrides": {}})
    answer = _drop()
    assert answer.status == 409
    assert json.loads(answer.body)["code"] == "overlay_owns_stub_servers"


@pytest.mark.parametrize(
    ("raised", "status", "code"),
    [
        ("read", 500, "config_corrupt"),
        ("refused", 400, "bot_loss"),
        ("lock", 503, "config_lock_failed"),
    ],
)
def test_a_failed_write_is_answered_with_its_code(remote, monkeypatch, raised, status, code):
    from kiro_crew.config.loader import ConfigReadError, ConfigWriteRefused

    async def fail(*_a, **_k):
        if raised == "read":
            raise ConfigReadError("corrupt")
        if raised == "refused":
            exc = ConfigWriteRefused("refused")
            exc.code = "bot_loss"
            raise exc
        raise OSError("locked")

    monkeypatch.setattr(mcp_mod, "_offload_config_write", fail)
    answer = _drop()
    assert answer.status == status
    assert json.loads(answer.body)["code"] == code


def test_the_share_route_hands_the_request_to_the_share(monkeypatch):
    from kiro_crew.dashboard.handlers import remote_mcp_share

    seen = []

    async def handle(request):
        seen.append(request)
        return "answered"

    monkeypatch.setattr(remote_share, "handle", handle)
    assert asyncio.run(remote_mcp_share.api_remote_mcp_share("req")) == "answered"
    assert seen == ["req"]
