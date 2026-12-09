"""The dashboard's chat reads answer the same on the old route and on its Crew API twin.

The dashboard's Feature Preview ``crew_api_data`` moves two reads to Owner routes:
the chat list (``GET /api/chat/slots`` to ``GET /v1/crew/owner/chats``) and one chat's
transcript (``GET /api/chat/slots/{slot}`` to ``GET /v1/crew/owner/chats/{slot}``).
Each twin serves the old route's handler, so for the same gateway and the same data:

* a success has the same status, the same JSON body and the same ``ETag``;
* an error has the same status, and the old flat ``code`` is the contract body's
  ``error.code``. The bodies differ by design (flat against contract shape).

One real gateway for the module (``e2e.test_gateway_boot_matrix._booted``, the rig
``test_crew_api_contract.py`` uses), one chat with one finished turn, and the owner's
session in the session cookie, as the dashboard page sends it on both sides.

:data:`KNOWN_DIFFERENCES` names what the preview leaves on the old side on purpose.
Each row is a check that passes once the Crew API covers it, run as a strict xfail:
when one passes, the run fails and the row is deleted.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the cases run with ``-n0``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.crew_api_contract_spec import Reply
from e2e.test_gateway_boot_matrix import _await_assistant_reply, _booted

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

OLD_LIST = "/api/chat/slots"
TWIN_LIST = "/v1/crew/owner/chats"

#: Each read the preview moves: (old target, twin target), ``{slot}`` the seeded chat.
READS = {
    "chat list, the dashboard's query": (OLD_LIST + "?crew=all", TWIN_LIST + "?crew=all"),
    "chat list, no query": (OLD_LIST, TWIN_LIST),
    "transcript, whole history": (OLD_LIST + "/{slot}", TWIN_LIST + "/{slot}"),
    "transcript, newest page": (OLD_LIST + "/{slot}?limit=50", TWIN_LIST + "/{slot}?limit=50"),
    "transcript, older page": (
        OLD_LIST + "/{slot}?limit=1&before=1",
        TWIN_LIST + "/{slot}?limit=1&before=1",
    ),
    "transcript, the store's cursor page": (
        OLD_LIST + "/{slot}?limit=50&cursor=1&page_bytes=1&prompt_above=1",
        TWIN_LIST + "/{slot}?limit=50&cursor=1&page_bytes=1&prompt_above=1",
    ),
    "transcript, a chat that does not exist": (
        OLD_LIST + "/no-such-chat?limit=50",
        TWIN_LIST + "/no-such-chat?limit=50",
    ),
    "transcript, a limit that is not a number": (
        OLD_LIST + "/{slot}?limit=many",
        TWIN_LIST + "/{slot}?limit=many",
    ),
    "transcript, a limit below one": (OLD_LIST + "/{slot}?limit=0", TWIN_LIST + "/{slot}?limit=0"),
}


@pytest.fixture(scope="module")
def seeded() -> Iterator[tuple[Gateway, str]]:
    with _booted("minimal") as (handle, client):
        # One finished turn, sent as ``_run_one_turn`` sends it, in a chat whose key we keep.
        slot = str(client.post(OLD_LIST, {})["key"])
        client.post("/api/chat?ws=1", {"message": "hello", "slot": slot})
        _await_assistant_reply(client, slot)
        yield Gateway(handle), slot


def _json(reply: Reply) -> Any:
    try:
        return json.loads(reply.body)
    except ValueError:
        return None


def _code(reply: Reply) -> object:
    """The error code in either shape: flat ``code`` or the contract's ``error.code``."""
    body = _json(reply)
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    return error.get("code") if isinstance(error, dict) else body.get("code")


def _side_by_side(gateway: Gateway, old_target: str, twin_target: str) -> tuple[Reply, Reply]:
    """The old route's answer and the twin's, read while the data held still.

    The gateway keeps working on the chat after its turn (it names it, for one), so
    the twin is read between two reads of the old route and the pair is kept only
    when those two agree.
    """
    pair: list[Reply] = []

    def still() -> bool:
        old = gateway.owner_as_dashboard("GET", old_target)
        twin = gateway.owner_as_dashboard("GET", twin_target)
        again = gateway.owner_as_dashboard("GET", old_target)
        pair[:] = [old, twin]
        return (old.status, old.body) == (again.status, again.body)

    wait_until(
        still,
        timeout=FALLBACK_TIMEOUT_SECS,
        interval=0.5,
        describe=lambda: f"{old_target} kept changing\n{gateway.diagnostics()}",
    )
    return pair[0], pair[1]


@pytest.mark.parametrize("read", sorted(READS))
def test_the_twin_answers_as_the_old_route(seeded: tuple[Gateway, str], read: str) -> None:
    gateway, slot = seeded
    old_target, twin_target = (target.format(slot=slot) for target in READS[read])
    old, twin = _side_by_side(gateway, old_target, twin_target)
    assert twin.status == old.status, (read, old.status, twin.status, _code(twin))
    if old.status < 400:
        assert _json(twin) == _json(old), read
        assert twin.headers.get("etag") == old.headers.get("etag"), read
    else:
        assert isinstance(_json(twin).get("error"), dict), read
        assert _code(twin) == _code(old), read


def test_an_etag_from_the_old_route_is_not_modified_on_the_twin(
    seeded: tuple[Gateway, str],
) -> None:
    gateway, slot = seeded
    query = f"/{slot}?limit=50&cursor=1"

    def revalidated() -> tuple[int, int] | None:
        etag = gateway.owner_as_dashboard("GET", OLD_LIST + query).headers["etag"]
        sent = {"If-None-Match": etag}
        twin = gateway.owner_as_dashboard("GET", TWIN_LIST + query, headers=sent)
        old = gateway.owner_as_dashboard("GET", OLD_LIST + query, headers=sent)
        # A 200 from the old route means the chat changed meanwhile: read again.
        return (old.status, twin.status) if old.status == 304 else None

    statuses = wait_until(revalidated, timeout=FALLBACK_TIMEOUT_SECS, interval=0.5)
    assert statuses == (304, 304)


@pytest.mark.parametrize("target", [TWIN_LIST, TWIN_LIST + "/{slot}"])
def test_an_anonymous_caller_gets_the_owner_tier_denial(
    seeded: tuple[Gateway, str], target: str
) -> None:
    gateway, slot = seeded
    twin = gateway.send_anonymous(target.format(slot=slot))
    old = gateway.send_anonymous(target.format(slot=slot).replace(TWIN_LIST, OLD_LIST))
    # Refused on both, each in its own words, by design: the Crew API's error table
    # answers a missing credential 401 invalid_token, the dashboard's routes 403.
    assert (twin.status, _code(twin)) == (401, "invalid_token")
    assert (old.status, _code(old)) == (403, "forbidden")


def _live_frames_on_the_owner_tier(gateway: Gateway, _slot: str) -> None:
    assert gateway.owner_as_dashboard("GET", "/v1/crew/owner/events").status == 200


def _writes_on_the_owner_tier(gateway: Gateway, _slot: str) -> None:
    made = gateway.owner_as_dashboard("POST", TWIN_LIST, {})
    assert made.status in (200, 201), made.status


def _a_refused_caller_reads_the_twin(gateway: Gateway, slot: str) -> None:
    # The suite's app credential stands for a caller the Owner tier refuses
    # owner_only: the rig has no Shared Crew session that the gate refuses.
    assert gateway.send_as_app("GET", f"{TWIN_LIST}/{slot}").status == 200


def _a_pre_owner_session_reads_the_twin_as_the_old_route(_gateway: Gateway, _slot: str) -> None:
    # In process: the rig's gateway has no owner set, and setting one needs a restart.
    import asyncio
    import tempfile
    from pathlib import Path

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat
    from kiro_crew.dashboard.crew_api_owner import owner_route

    async def status(handler: Any, state: Any) -> int:
        app = web.Application()
        app["state"] = state
        request = make_mocked_request("GET", TWIN_LIST, app=app)
        # A session signed as the bootstrap subject before the owner was set.
        request["app"], request["user"] = "", "local-app"
        return (await handler(request)).status

    with tempfile.TemporaryDirectory() as home:
        state = _make_state(Path(home))
        state.owner_id = "U_OWNER"
        twin = owner_route(chat.api_chat_slots, "crew_api.owner_chats.list")
        old, new = (asyncio.run(status(h, state)) for h in (chat.api_chat_slots, twin))
    assert new == old, (old, new)


#: What the preview leaves on the old side, with the reason. Strict xfail.
KNOWN_DIFFERENCES: dict[str, tuple[str, Callable[[Gateway, str], None]]] = {
    "live frames stay on /api/ws": (
        "The dashboard's live chat frames and slot status come over /api/ws; the Owner "
        "tier has no event stream for dashboard chats yet.",
        _live_frames_on_the_owner_tier,
    ),
    "writes stay on /api/*": (
        "The preview moves reads only; sending, creating and changing a chat stay on "
        "/api/chat/slots/*.",
        _writes_on_the_owner_tier,
    ),
    "a caller the Owner tier refuses stays on the old side": (
        "The Owner tier answers 403 owner_only to a caller it does not admit; the "
        "dashboard then reads the /api/* route, as the Bot roster does.",
        _a_refused_caller_reads_the_twin,
    ),
    "a session signed before the owner was set is asked to sign in again": (
        "The Owner gate answers such a session 401 stale_session_reauth, and the "
        "dashboard falls back only on 403 owner_only, so it signs in again where "
        "/api/chat/slots would have served it. GET /v1/crew/owner/bots does the same "
        "on main; kept as is in this slice.",
        _a_pre_owner_session_reads_the_twin_as_the_old_route,
    ),
}


@pytest.mark.parametrize(
    "difference",
    [
        pytest.param(name, marks=pytest.mark.xfail(strict=True, reason=reason))
        for name, (reason, _check) in sorted(KNOWN_DIFFERENCES.items())
    ],
)
def test_a_known_difference_still_holds(seeded: tuple[Gateway, str], difference: str) -> None:
    gateway, slot = seeded
    KNOWN_DIFFERENCES[difference][1](gateway, slot)
