"""A stub's answer reaches a backend only for a request that backend sent that stub.

A server-to-client request (``elicitation/create``, ``sampling/createMessage``,
``roots/list``) reaches its stub under a gateway id, and the stub's answer goes back
under the server's own id only while that request is open on THIS backend for THIS
stub (``Backend._open_server_requests``). Pinned here: after a transparent respawn a
late answer to the dead server's request is dropped while the new server's request
with the same id waits for its own answer; an answer from one stub of a
pooled backend never settles another stub's request; a second answer, an unknown id
and an answer after the stub detached are dropped; an error answer passes once; the
server's own id comes back with its JSON type; a server's cancel of its own request
reaches the stub under the gateway id and closes it; a ``null`` id passes as before; a
request past the open-request cap, or whose id is too long or not a string or number,
is refused to the server and no open one is dropped, as is one whose owner has no chat
attached (an MCP App read).
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_gateway_backend_coverage_helpers import _no_real_metrics_file  # noqa: F401 -- autouse
from mcp_gateway_backend_coverage_helpers import _drain, _frames, _line, _make_backend

from kiro_crew.mcp_gateway import backend_wire
from kiro_crew.mcp_gateway.backend import Backend, _PendingRequest

_ANSWER: dict[str, Any] = {"action": "accept", "content": {"answer": "yes"}}
#: ``backend_wire._SERVER_REQUEST_ID_MAX_CHARS``, spelled out so this module collects on
#: a tree without it.
_ID_MAX_CHARS = 256


async def _ask(backend: Backend, inbox: Any, server_id: Any, method: str, **params: Any) -> Any:
    """Have the server send *method* under *server_id*; the id its stub sees."""
    frame: dict[str, Any] = {"jsonrpc": "2.0", "id": server_id, "method": method}
    if params:
        frame["params"] = params
    await backend._route_backend_line(_line(frame))
    delivered = await _drain(inbox)
    assert delivered["method"] == method
    return delivered["id"]


def _answers(backend: Backend) -> list[dict[str, Any]]:
    return [f for f in _frames(backend) if "method" not in f]


@pytest.mark.asyncio
async def test_a_late_answer_after_a_respawn_never_settles_the_new_servers_request() -> None:
    old = _make_backend()
    inbox = await old.attach_stub("s1")
    seen_a = await _ask(old, inbox, 1, "elicitation/create", message="A")
    await old.detach_stub("s1")

    # The respawned server counts its ids from 1 again.
    new = _make_backend()
    inbox = await new.attach_stub("s1")
    seen_b = await _ask(new, inbox, 1, "elicitation/create", message="B")
    assert seen_b != seen_a

    await new.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen_a, "result": {"late": "A"}})
    assert _answers(new) == []

    await new.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen_b, "result": _ANSWER})
    assert _answers(new) == [{"jsonrpc": "2.0", "id": 1, "result": _ANSWER}]


@pytest.mark.asyncio
async def test_one_stub_never_answers_a_request_a_pooled_backend_sent_another() -> None:
    backend = _make_backend()
    inbox1 = await backend.attach_stub("s1")
    inbox2 = await backend.attach_stub("s2")
    backend._pending_requests["gw-7"] = _PendingRequest("s1", 1, "tools/call")
    seen = await _ask(
        backend, inbox1, 3, "sampling/createMessage", _meta={"relatedRequestId": "gw-7"}
    )
    assert inbox2.empty()

    await backend.forward_from_stub("s2", {"jsonrpc": "2.0", "id": seen, "result": {"x": 2}})
    assert _answers(backend) == []

    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen, "result": {"x": 1}})
    assert _answers(backend) == [{"jsonrpc": "2.0", "id": 3, "result": {"x": 1}}]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["elicitation/create", "sampling/createMessage", "roots/list"])
async def test_each_answer_goes_through_once(method: str) -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    seen = await _ask(backend, inbox, 5, method)
    answer = {"jsonrpc": "2.0", "id": seen, "result": {"ok": True}}
    await backend.forward_from_stub("s1", answer)
    await backend.forward_from_stub("s1", answer)
    assert _answers(backend) == [{"jsonrpc": "2.0", "id": 5, "result": {"ok": True}}]
    assert backend._open_server_requests == {}


@pytest.mark.asyncio
async def test_an_error_answer_goes_through_once_under_the_servers_id() -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    seen = await _ask(backend, inbox, 9, "elicitation/create")
    error = {"code": -32601, "message": "not supported"}
    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen, "error": error})
    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen, "error": error})
    assert _answers(backend) == [{"jsonrpc": "2.0", "id": 9, "error": error}]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer_id", [1, "1", "gw-srv-unknown", 0, True, 1.5, ["gw-srv"]])
async def test_an_answer_to_no_open_request_is_dropped(answer_id: Any) -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    await _ask(backend, inbox, 1, "elicitation/create")
    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": answer_id, "result": {}})
    assert _answers(backend) == []
    assert len(backend._open_server_requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("server_id", [1, "1", "req-a", 0])
async def test_the_servers_own_id_comes_back_with_its_json_type(server_id: Any) -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    seen = await _ask(backend, inbox, server_id, "roots/list")
    assert isinstance(seen, str) and seen.startswith("gw-srv-")
    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen, "result": {"roots": []}})
    (answer,) = _answers(backend)
    assert answer["id"] == server_id and type(answer["id"]) is type(server_id)


@pytest.mark.asyncio
async def test_an_answer_after_the_stub_detached_is_dropped() -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    seen = await _ask(backend, inbox, 1, "elicitation/create")
    other = await backend.attach_stub("s2")
    backend._pending_requests["gw-1"] = _PendingRequest("s2", 4, "tools/call")
    seen_other = await _ask(
        backend, other, 2, "elicitation/create", _meta={"relatedRequestId": "gw-1"}
    )
    await backend.detach_stub("s1")
    assert list(backend._open_server_requests) == [seen_other]

    await backend.attach_stub("s1")
    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen, "result": {}})
    assert _answers(backend) == []


@pytest.mark.asyncio
async def test_a_servers_cancel_reaches_its_stub_under_the_gateway_id_and_closes_it() -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    seen = await _ask(backend, inbox, 1, "elicitation/create")
    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
    )
    cancel = await _drain(inbox)
    assert cancel["params"] == {"requestId": seen}

    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen, "result": {}})
    assert _answers(backend) == []


@pytest.mark.asyncio
async def test_a_null_id_answer_passes_as_before() -> None:
    backend = _make_backend()
    await backend.attach_stub("s1")
    frame = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse"}}
    await backend.forward_from_stub("s1", frame)
    assert _answers(backend) == [frame]


@pytest.mark.asyncio
async def test_a_request_past_the_cap_is_refused_and_every_open_one_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(backend_wire, "_OPEN_SERVER_REQUESTS_MAX", 2)
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    first = await _ask(backend, inbox, 1, "elicitation/create")
    await _ask(backend, inbox, 2, "elicitation/create")
    await backend._route_backend_line(_line({"jsonrpc": "2.0", "id": 3, "method": "roots/list"}))
    assert inbox.empty()
    (refusal,) = _answers(backend)
    assert refusal["id"] == 3 and refusal["error"]["code"] == -32601

    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": first, "result": _ANSWER})
    assert _answers(backend)[-1] == {"jsonrpc": "2.0", "id": 1, "result": _ANSWER}


@pytest.mark.asyncio
@pytest.mark.parametrize("server_id", ["x" * (_ID_MAX_CHARS + 1), True, {"a": 1}, [1]])
async def test_a_request_whose_id_cannot_be_kept_is_refused(server_id: Any) -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    await backend._route_backend_line(
        _line({"jsonrpc": "2.0", "id": server_id, "method": "elicitation/create"})
    )
    assert inbox.empty()
    assert backend._open_server_requests == {}
    (refusal,) = _answers(backend)
    assert refusal["id"] == server_id and refusal["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_an_id_at_the_length_bound_is_kept() -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    assert backend_wire._SERVER_REQUEST_ID_MAX_CHARS == _ID_MAX_CHARS
    server_id = "x" * _ID_MAX_CHARS
    seen = await _ask(backend, inbox, server_id, "elicitation/create")
    await backend.forward_from_stub("s1", {"jsonrpc": "2.0", "id": seen, "result": {}})
    assert _answers(backend) == [{"jsonrpc": "2.0", "id": server_id, "result": {}}]


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["__apps__", "gone-stub"])
async def test_a_request_owned_by_no_attached_chat_is_refused_and_holds_no_slot(
    owner: str,
) -> None:
    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    await backend.attach_stub("s2")
    backend._pending_requests["gw-9"] = _PendingRequest(owner, 1, "resources/read")
    await backend._route_backend_line(
        _line(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "elicitation/create",
                "params": {"_meta": {"relatedRequestId": "gw-9"}},
            }
        )
    )
    assert inbox.empty()
    assert backend._open_server_requests == {}
    (refusal,) = _answers(backend)
    assert refusal["id"] == 4 and refusal["error"]["code"] == -32601
