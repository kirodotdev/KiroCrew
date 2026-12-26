"""A ``browser`` op whose answer is lost says the outcome is unknown, not that Kiro Crew is down.

The shim's HTTP wait is longer than the gateway's own worst case
(``browser_harness.budgets``), so it runs out only when the gateway overran its
bounds. The gateway's handler is not cancelled when the shim stops waiting, so it
can still run the op, or put an ``ask`` or an Allow card in the chat that nothing
waits on. Telling the agent "is Kiro Crew running?" there makes it repeat the op,
and the person can see a second card. A gateway that is not listening at all still
reads as down.

A read timeout is injected where the tool opens its request (``http.client``
raises ``TimeoutError`` there), so no test waits on a clock; a refusal is injected
at the same place (``URLError`` around ``ConnectionRefusedError``).
"""

from __future__ import annotations

import errno
import http.client
import socket
import urllib.error
from typing import Any

import pytest

from kiro_crew import mcp_core
from kiro_crew.agent_ipc_client import ListenerNotGateway
from kiro_crew.dashboard.handlers import browser_card_ask
from kiro_crew.loopback_http import ConnectTimeoutError, loopback_urlopen, nothing_sent
from kiro_crew.mcp_tools import browser as mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_DOWN = "is Kiro Crew running?"
_UNKNOWN = "so the outcome is unknown: this is not a refusal"

#: One call per op class: each card op, the ask op, and an ordinary page op.
_CALLS: dict[str, dict[str, Any]] = {
    "js": {"expression": "document.title"},
    "cdp": {"method": "Page.reload"},
    "http_get": {"url": "https://example.com/"},
    "upload": {"ref": "e4", "path": "/nonexistent/report.pdf"},
    "ask": {"kind": "credentials", "reason": "sign in to the site"},
    "click": {"ref": "e3"},
}
#: The ops the gateway puts on an Allow card.
_CARD_OPS = sorted(browser_card_ask.OPS)


@pytest.fixture(autouse=True)
def _shim(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    patch = _floor_monkeypatch
    patch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:chat-1-2")
    patch.setattr(mcp_core, "_vet_browse_governance", lambda _k: None)
    patch.setattr(mcp_core, "_session_key_header_error", lambda _k: None)
    patch.setattr(mcp_core, "_internal_secret", lambda: "test-secret")
    patch.setattr(mcp_core, "_session_token_header", lambda: {})
    # Plain TCP to the test's own socket: no agent capability socket, no gateway socket file.
    patch.setattr(mcp_core, "_api_urlopen", lambda req, timeout: loopback_urlopen(req, timeout))


def _aim_at(monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    monkeypatch.setattr(mcp_core, "_api_base", lambda: f"http://127.0.0.1:{port}")


@pytest.fixture
def timed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gateway took the request and the read timed out (http.client raises TimeoutError)."""

    def _urlopen(_req: Any, timeout: float) -> Any:
        raise TimeoutError("timed out")

    monkeypatch.setattr(mcp_core, "_api_urlopen", _urlopen)
    _aim_at(monkeypatch, 9)


@pytest.fixture
def no_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing listens: the connect is refused (urllib wraps it in ``URLError``).

    The refusal is raised where the tool opens its request, as ``timed_out`` raises
    its timeout. A real port is no stand-in: macOS drops a SYN to a port that is bound
    but not listening, so the connect times out there instead of being refused, and a
    port released for the test can be taken by another worker (testing-conventions
    § What the host lends the suite).
    """

    def _urlopen(_req: Any, timeout: float) -> Any:
        raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

    monkeypatch.setattr(mcp_core, "_api_urlopen", _urlopen)
    _aim_at(monkeypatch, 9)


@pytest.mark.parametrize("op", sorted(_CALLS))
def test_an_op_whose_answer_times_out_is_an_unknown_outcome(op: str, timed_out: None) -> None:
    out = mod.browser("browser", {"op": op, "args": _CALLS[op]})
    assert isinstance(out, str)
    assert _UNKNOWN in out
    assert _DOWN not in out
    # A connect timeout fails the same way and may have sent nothing: no text claims delivery.
    assert "may have received" in out
    assert "the gateway took" not in out


@pytest.mark.parametrize("op", sorted(_CALLS))
def test_an_op_no_gateway_listens_for_still_reads_as_down(op: str, no_gateway: None) -> None:
    out = mod.browser("browser", {"op": op, "args": _CALLS[op]})
    assert isinstance(out, str)
    assert _DOWN in out
    assert _UNKNOWN not in out


@pytest.mark.parametrize("op", _CARD_OPS)
def test_a_card_op_is_told_its_repeat_waits_on_the_open_card(op: str, timed_out: None) -> None:
    out = mod.browser("browser", {"op": op, "args": _CALLS.get(op, {})})
    assert isinstance(out, str)
    # The gateway hands a repeat of the same call its open card while that card still
    # shows the same details (``browser_card_ask``), so the person answers that card; a
    # card whose details changed (an upload's files) is replaced, and the new one counts.
    assert "still shows the same details, the repeat waits on it" in out
    assert "an upload whose files changed), tell the user to answer the new card" in out
    assert "does nothing" not in out
    assert "wait about" not in out
    # A card op may run with no card (Trust or YOLO): the agent checks before repeating it.
    assert "Check whether it took effect before you repeat it" in out
    assert out.index("Check whether it took effect") < out.index("Repeat it with")


def test_an_ask_is_told_a_second_ask_is_refused_not_shown(timed_out: None) -> None:
    out = mod.browser("browser", {"op": "ask", "args": _CALLS["ask"]})
    assert isinstance(out, str)
    assert "refused (busy)" in out
    # The snapshot comes first: only its ``ask_pending`` refusal (``_run_fenced_op``)
    # says the question is still open. ``busy`` stays after the user answered,
    # because only the lost poll would have cleared the ask.
    assert out.index("Take a snapshot first") < out.index("ask_pending")
    assert "second card cannot appear" not in out


def test_a_card_op_whose_allowed_run_times_out_is_not_sent_to_a_closed_card(
    monkeypatch: pytest.MonkeyPatch, timed_out: None
) -> None:
    posted = []

    def _post(path: str, body: dict, **_kw: Any) -> dict:
        posted.append(path)
        return {"status": "answered"} if path.endswith("/wait") else {}

    monkeypatch.setattr(mcp_core, "_post", _post)
    parked = mod._CardWait(
        op="cdp",
        op_args=_CALLS["cdp"],
        ask_id="a" * 32,
        body_key="dashboard:chat-1-2",
        session_header="dashboard:chat-1-2",
        timeout_s=FALLBACK_TIMEOUT_SECS,
    )
    out = parked.step()
    assert isinstance(out, str)
    assert _UNKNOWN in out
    assert "Allow card" not in out
    assert "Look before you repeat it" in out
    assert f"/api/agent-ask/{'a' * 32}/wait" in posted


@pytest.mark.parametrize(
    ("exc", "lost"),
    [
        (urllib.error.URLError(ConnectionRefusedError(111, "refused")), False),
        (urllib.error.URLError(FileNotFoundError(2, "no socket")), False),
        (urllib.error.URLError(socket.gaierror(-2, "unknown name")), False),
        (urllib.error.URLError(ListenerNotGateway("not the gateway")), False),
        (urllib.error.URLError(PermissionError(errno.EACCES, "denied")), False),
        (urllib.error.URLError(OSError(errno.ENOTSOCK, "not a socket")), False),
        (urllib.error.URLError(ConnectTimeoutError("connect timed out")), False),
        (TimeoutError("timed out"), True),
        (urllib.error.URLError(TimeoutError("timed out")), True),
        (http.client.RemoteDisconnected("closed mid-reply"), True),
        (ConnectionResetError(104, "reset"), True),
    ],
)
def test_only_a_failure_at_connect_means_nothing_reached_the_gateway(
    monkeypatch: pytest.MonkeyPatch, exc: BaseException, lost: bool
) -> None:
    def _raise(_req: Any, timeout: float, **_kw: Any) -> Any:
        raise exc

    monkeypatch.setattr(mcp_core, "_api_urlopen", _raise)
    monkeypatch.setattr(mcp_core, "_api_base", lambda: "http://127.0.0.1:9")
    status, payload = mod._post_command("k", "click", {}, "", FALLBACK_TIMEOUT_SECS)
    assert status is None
    assert mod._lost_reply(status, payload) is lost


def test_the_card_ops_are_the_gateways_card_ops() -> None:
    assert _CARD_OPS, "the gateway names no card op"
    assert mod._CARD_OPS == frozenset(_CARD_OPS)


def test_an_agent_socket_listener_that_is_not_the_gateway_reads_as_nothing_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import agent_ipc_client

    def _open(*_a: Any) -> Any:
        raise ListenerNotGateway("the listener is not the gateway")

    monkeypatch.setattr(agent_ipc_client, "_open", _open)
    with pytest.raises(urllib.error.URLError) as caught:
        agent_ipc_client.open_with_capability(
            "http://127.0.0.1/api/browser/op",
            FALLBACK_TIMEOUT_SECS,
            capability="c" * 64,
            socket_path="/nonexistent",
        )
    assert isinstance(caught.value.reason, ListenerNotGateway)
    assert mod._nothing_sent(caught.value)


def test_nothing_sent_tells_a_connect_timeout_from_a_lost_answer() -> None:
    """The shared classifier: connect-time failures vs post-connect ones."""
    assert nothing_sent(urllib.error.URLError(ConnectTimeoutError("connect timed out")))
    assert nothing_sent(PermissionError(errno.EACCES, "denied"))
    assert nothing_sent(OSError(errno.ENOTSOCK, "not a socket"))
    # Socket creation / connect-bind failures: no byte can have been written.
    assert nothing_sent(OSError(errno.EMFILE, "too many open files"))
    assert nothing_sent(OSError(errno.ENFILE, "file table overflow"))
    assert nothing_sent(OSError(errno.EADDRNOTAVAIL, "cannot assign requested address"))
    # A bare TimeoutError is a send/read timeout: the gateway may have taken it.
    assert not nothing_sent(urllib.error.URLError(TimeoutError("timed out")))
    assert not nothing_sent(ConnectionResetError(errno.ECONNRESET, "reset"))


@pytest.mark.parametrize(
    "exc",
    [
        urllib.error.URLError(FileNotFoundError(2, "no socket")),
        urllib.error.URLError(ConnectTimeoutError("connect timed out")),
        urllib.error.URLError(ListenerNotGateway("not the gateway")),
    ],
)
def test_a_connect_failure_post_is_marked_nothing_sent(
    monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    """Through the real ``_post``: connect-time failures carry the marker.

    Without it the payload is a plain error, indistinguishable from a final
    answer, and a caller that must deliver (the deferred-release post) would
    never send again.
    """

    def _raise(_req: Any, timeout: float, **_kw: Any) -> Any:
        raise exc

    monkeypatch.setattr(mcp_core, "_api_urlopen", _raise)
    monkeypatch.setattr(mcp_core, "_api_base", lambda: "http://127.0.0.1:9")
    payload = mcp_core._post("/api/spawn/x/release-deferred", {"ids": ["a"]})
    assert payload.get("nothing_sent") is True
    assert "transport_error" not in payload


def test_release_deferred_sends_again_after_a_nothing_sent_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_tools.spawn_parts.wave import _ResumeHold

    answers: list[dict[str, Any]] = [
        {"error": "connect timed out", "nothing_sent": True},
        {"ok": True},
    ]
    calls: list[str] = []

    def _post(path: str, _body: Any, **_kw: Any) -> dict[str, Any]:
        calls.append(path)
        return answers.pop(0)

    monkeypatch.setattr(mcp_core, "_post", _post)
    hold = _ResumeHold("subagent:parent-1", 0.0)
    hold.release_deferred({"member-1"})
    assert not hold.released
    hold.release_deferred({"member-1"})
    assert hold.released
    assert len(calls) == 2


def test_probe_holds_while_a_deferred_release_is_still_owed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed probe must not drop a release that never reached the gateway."""
    import time

    from kiro_crew.mcp_tools.spawn_parts.wave import _ResumeHold

    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda *_a, **_kw: {"error": "connect timed out", "nothing_sent": True},
    )

    def _get_down(*_a: Any, **_kw: Any) -> Any:
        raise ConnectionRefusedError("gateway down")

    monkeypatch.setattr(mcp_core, "_get", _get_down)
    hold = _ResumeHold("subagent:parent-1", time.monotonic() + 60)
    hold.release_deferred({"member-1"})
    assert hold.release_pending
    done, note = hold.probe()
    assert not done and note is None
