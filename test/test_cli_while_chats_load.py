"""The command line meets a gateway that still brings its saved chats back.

``kirocrew restart`` returns once the gateway is ready, and that is before the last chat is
back. A headless run and ``kirocrew resume`` that start then ask again while the gateway says
``409 session_loading``: that answer promises that the chats are there and that nothing was done.
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest
from test_cli_chat_headless import ROOT, FakeGateway, _opts, _Resp, _run

from kiro_crew import cli_chat_headless as h
from kiro_crew import cli_resume

LOADING = {"error": "Sessions are still loading.", "code": "session_loading"}


@pytest.fixture
def clock(monkeypatch):
    """A clock that moves only when the client pauses. How far it is, in seconds."""
    now = [0.0]
    monkeypatch.setattr(h, "_clock", lambda: now[0])
    monkeypatch.setattr(h, "_sleep", lambda seconds: now.append(now.pop() + seconds))
    return now


def _refused(url: str, status: int, body: dict) -> urllib.error.HTTPError:
    answer = io.BytesIO(json.dumps(body).encode())
    return urllib.error.HTTPError(url, status, "refused", {}, answer)  # type: ignore[arg-type]


class _Starting(h.GatewayClient):
    """The real client in front of *gateway*, which refuses each path in *loading* that often."""

    def __init__(self, gateway: FakeGateway, loading: dict[str, int]) -> None:
        super().__init__(4321)
        self._gateway = gateway
        self._loading = dict(loading)
        self.asked: list[str] = []
        self.timeouts: dict[str, float] = {}

    def sign_in(self) -> None:
        self._cookie = "mc_token_4321=session"

    def _open(self, req, timeout, operation):
        path = req.full_url.removeprefix(self.base)
        self.asked.append(f"{req.get_method()} {path}")
        self.timeouts[path] = timeout
        left = self._loading.get(path, 0)
        if left:
            self._loading[path] = left - 1
            raise _refused(req.full_url, 409, LOADING)
        body = json.loads(req.data) if req.data else None
        return _Resp(json.dumps(self._gateway.call(req.get_method(), path, body)).encode())


BOARD = f"/api/crew-board?conductor={ROOT}"
LIST = "/api/chat/slots?crew=all"


def test_a_headless_run_outlasts_the_chats_that_come_back(monkeypatch, clock) -> None:
    from test_cli_chat_headless import _item

    ledger_items = h.ledger_items

    class _Gateway(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == BOARD:
                return {"items": [_item("accepted")]}
            return super().call(method, path, body, timeout)

    gateway = _Gateway([{"row": {}, "text": "all done"}], slot_extra={"crew_mode_agent": "c"})
    client = _Starting(gateway, {LIST: 3, BOARD: 2})
    client.sign_in()

    done = _run(
        _opts(mode="conductor"), client, monkeypatch, items=lambda: ledger_items(client, ROOT)
    )

    assert (done.status, done.completed, done.error) == ("done", True, "")
    assert client.asked.count(f"GET {LIST}") >= 4 and client.asked.count(f"GET {BOARD}") >= 3
    assert clock == [5 * h._LOADING_POLL_SECS]
    # Its first answer after a start can take as long as every chat does.
    assert client.timeouts[LIST] == h._LIST_TIMEOUT_SECS > client.timeouts[BOARD]


def test_a_chat_that_never_comes_back_is_an_error(clock) -> None:
    client = _Starting(FakeGateway([{}]), {"/api/chat/slots/x/continue": 10**6})
    client.sign_in()
    with pytest.raises(RuntimeError, match="session_loading"):
        client.call("POST", "/api/chat/slots/x/continue")
    assert clock == [h._LOADING_WAIT_SECS]


@pytest.mark.parametrize(
    ("status", "body"),
    [(409, {"code": "composer_locked"}), (409, ["session_loading"]), (503, LOADING)],
)
def test_another_refusal_is_told_at_once(clock, status, body) -> None:
    client = _Starting(FakeGateway([{}]), {})
    client.sign_in()

    def _open(req, _timeout, operation):
        client.asked.append(req.full_url)
        raise _refused(req.full_url, status, body)

    client._open = _open  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        client.call("GET", LIST)
    assert len(client.asked) == 1 and clock == [0.0]


@pytest.mark.parametrize("sessions", [[], ["s1"]], ids=["every chat", "named"])
def test_resume_presses_again_until_the_chats_are_back(monkeypatch, clock, capsys, sessions):
    path = cli_resume.continue_path("s1") if sessions else cli_resume.RESUME_ALL_PATH

    class _Gateway(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            return {"ok": True, "total": 1}

    client = _Starting(_Gateway([{}]), {path: 2})
    monkeypatch.setattr(cli_resume, "GatewayClient", lambda _port: client)
    monkeypatch.setattr(cli_resume, "_ready_status", lambda _port: 200)
    monkeypatch.setattr(cli_resume, "resolve_client_port", lambda _port: 4321)

    args = cli_resume.argparse.Namespace(sessions=sessions, all=not sessions, port=None)
    cli_resume.resume_cmd(args)

    assert client.asked == [f"POST {path}"] * 3
    assert capsys.readouterr().out.startswith("✅")
