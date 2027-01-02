"""Which of Kiro Crew's own internal-secret callers name a session.

The Connection bridge sends ``X-Session-Key`` only beside the session token that attests
it. Without a matching token the request goes out as it always did. The CLI names none:
``spawn run`` from an agent shell starts a run of its own, which a named session refuses.
"""

from __future__ import annotations

import io
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request
from cli_commands_coverage_helpers import _FakeResponse, _ns

from kiro_crew import kas_connection_bridge, session_token_sig


def _doc() -> dict[str, object]:
    return {
        "port": 1,
        "version": "v",
        "bridge_token": "t",
        "connection": "github",
        "session": "dashboard:s1",
    }


def _token(monkeypatch: pytest.MonkeyPatch, token: str, key: str) -> None:
    monkeypatch.setattr(
        session_token_sig,
        "session_token_header",
        lambda token_="": {"X-Session-Token": token} if token else {},
    )
    monkeypatch.setattr(session_token_sig, "session_key_from_env_token", lambda: key)


def _bridge(monkeypatch: pytest.MonkeyPatch, pickup: bool) -> dict[str, str]:
    from kiro_crew import agent_ipc_client
    from kiro_crew.config import loader_locations

    monkeypatch.setattr(agent_ipc_client, "take_pickup", lambda: pickup)
    monkeypatch.setattr(agent_ipc_client, "current_capability", lambda _port: ("cap", "sock"))
    monkeypatch.setattr(loader_locations, "read_local_secret", lambda _port: "secret")
    bridge = kas_connection_bridge.build_bridge(
        _doc(), server="github", out=io.BytesIO(), err=io.StringIO()
    )
    return bridge._headers


def test_the_bridge_under_the_mask_names_its_session(monkeypatch: pytest.MonkeyPatch) -> None:
    _token(monkeypatch, "", "")
    headers = _bridge(monkeypatch, True)
    assert headers["X-Session-Key"] == "dashboard:s1"
    assert "X-Internal-Secret" not in headers


def test_the_secret_bridge_names_its_session_with_its_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token(monkeypatch, "tok", "dashboard:s1")
    headers = _bridge(monkeypatch, False)
    assert headers["X-Session-Key"] == "dashboard:s1"
    assert headers["X-Session-Token"] == "tok"
    assert headers["X-Internal-Secret"] == "secret"


@pytest.mark.parametrize(("token", "key"), [("", ""), ("tok", "dashboard:other")])
def test_the_secret_bridge_without_a_matching_token_names_no_session(
    monkeypatch: pytest.MonkeyPatch, token: str, key: str
) -> None:
    _token(monkeypatch, token, key)
    headers = _bridge(monkeypatch, False)
    assert "X-Session-Key" not in headers
    assert "X-Session-Token" not in headers


@pytest.mark.asyncio
async def test_spawn_run_from_an_agent_shell_is_admitted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The request ``spawn run`` really sends from there passes the route's session check."""
    from kiro_crew import cli_commands, cli_server, cli_server_peer
    from kiro_crew.dashboard.handlers import _shared_member_scope as scope

    _token(monkeypatch, "tok", "dashboard:s1")
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:s1")
    monkeypatch.setattr(cli_commands, "_internal_secret", lambda _port: "secret")
    monkeypatch.setattr(cli_server_peer, "_existing_dashboard_socket", lambda _port: "sock")
    sent: list[Any] = []

    def _open(req: Any, *_a: Any, **_k: Any) -> _FakeResponse:
        sent.append(req)
        return _FakeResponse({"id": "ag1", "task": "t"})

    monkeypatch.setattr(cli_server, "unix_socket_urlopen", _open)
    cli_commands._spawn(_ns(spawn_action="run", port=1, task="t", fire_and_forget=True))
    assert "ag1" in capsys.readouterr().out
    request = make_mocked_request("POST", "/api/spawn", headers=dict(sent[0].header_items()))
    assert request.headers["X-Internal-Secret"] == "secret"
    request["internal_auth"] = True
    _, refusal = await scope.internal_memory_scope(
        request, "spawn.create", claimed_session=scope.spawn_parent_claim(request, "")
    )
    assert refusal is None
