"""The lease client against a fake lease service answering from the protocol v1 fixtures.

``RenewCrewLease`` requests are checked against ``backend/renew-crew-lease.request``,
answers come from ``backend/renew-crew-lease.response`` and refusals from
``backend/renew-crew-lease.refusals``. Time is a hand-stepped monotonic clock, so a
renewal happens only when a test lets the wait before it run out.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import stat
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Awaitable, Dict, List, Optional, Tuple

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from relay_client_helpers import (
    OWNER,
    TOKEN,
    FakeCrew,
    FakeRelay,
    RecordingSleep,
    StaticHostTokenSource,
    TopRng,
    drop_unanswered,
    fixture,
    make_client,
    ready_frame,
    stop,
    valid_message,
)

from kiro_crew.atomic_write import read_bytes_with_retry
from kiro_crew.platform_compat import IS_POSIX
from kiro_crew.relay_client import lease as lease_module
from kiro_crew.relay_client.client import RelayClient
from kiro_crew.relay_client.lease import (
    AWS_JSON_CONTENT_TYPE,
    DEFAULT_DISPLAY_NAME,
    INSTANCE_ID_FILE,
    RELEASE_TARGET,
    RENEW_TARGET,
    RETRY_AFTER_MAX_SECONDS,
    TAKEOVER_WAIT_JITTER,
    TAKEOVER_WAIT_MAX_SECONDS,
    LeaseHostTokenSource,
    credential_reference_problem,
    crew_instance_id,
    crew_name,
    dial_url,
    error_type,
    lease_url_problem,
    parse_time,
    read_lease_credential,
    refusal_of,
    takeover_wait,
)
from kiro_crew.relay_client.provider import (
    RelaySettings,
    RelaySettingsError,
    RelayTunnelProvider,
    lease_token_source,
    public_tunnel_provider,
)
from kiro_crew.relay_client.token_source import (
    HostCredential,
    HostTokenRetryLater,
    HostTokenUnavailable,
    UnavailableHostTokenSource,
    token_claims,
)
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.asyncio

CREDENTIAL = "lease-test-credential-7f3a"
ROTATED = "lease-test-credential-rotated-91c2"


def answer(index: int, **overrides: Any) -> Dict[str, Any]:
    body = dict(fixture("backend/renew-crew-lease.response")["examples"][index]["body"])
    body.update(overrides)
    return body


def refusal(
    exception: str, reason: Optional[str] = None
) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
    """The fixture's example refusal of *exception* (with *reason*): status, body, headers."""
    for entry in fixture("backend/renew-crew-lease.refusals")["refusals"]:
        example = entry.get("example")
        if entry.get("exception") != exception or not example:
            continue
        if reason is None or example.get("reason") == reason:
            return entry["httpStatus"], example, dict(entry.get("exampleHeaders") or {})
    raise KeyError((exception, reason))


def dialed(url: str) -> str:
    """The wss:// URL the client dials for a lease answer's https:// ``hostUrl``."""
    assert url.startswith("https://")
    return "wss://" + url[len("https://") :]


def make_token(*, iat: int = 1793638800, exp: int = 1793639100, sub: str = OWNER) -> str:
    def part(value: Dict[str, Any]) -> str:
        raw = json.dumps(value).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    claims = {"kind": "personal", "sub": sub, "iat": iat, "exp": exp}
    return f"{part({'alg': 'ES256'})}.{part(claims)}.c2ln"


class StepClock:
    """A monotonic clock, and a sleep that waits until the test lets it run out."""

    def __init__(self) -> None:
        self.now = 1000.0
        self._sleeps: asyncio.Queue[Tuple[float, asyncio.Future[None]]] = asyncio.Queue()
        self._pending: Optional[Tuple[float, asyncio.Future[None]]] = None

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        await self._sleeps.put((delay, future))
        await future

    async def next_sleep(self) -> float:
        """The wait the renewal timer is in now, skipping any it abandoned."""
        while True:
            delay, future = await await_until(
                asyncio.ensure_future(self._sleeps.get()), what="a renewal wait"
            )
            for _ in range(20):
                await asyncio.sleep(0)
            if future.cancelled() or not self._sleeps.empty():
                continue
            self._pending = (delay, future)
            return delay

    def elapse(self) -> None:
        """Let the pending wait run out; the clock moves on by its length."""
        assert self._pending is not None
        delay, future = self._pending
        self._pending = None
        self.now += delay
        future.set_result(None)


class FakeLeaseService:
    """The bearer service's awsJson 1.0 ``POST /`` on loopback, answering what the test queued.

    A ``ReleaseCrewInstanceLease`` call is kept in ``releases`` and answered with an
    empty 200. A call that names another operation, or is not
    ``application/x-amz-json-1.0``, is refused as an unknown operation, the way the
    real service does.
    """

    def __init__(self, credentials: Optional[set] = None) -> None:
        self.credentials = set(credentials or {CREDENTIAL})
        self.answers: List[Tuple[int, Dict[str, Any], Dict[str, str]]] = []
        self.requests: List[Dict[str, Any]] = []
        self.releases: List[Dict[str, Any]] = []
        self.on_refused_credential: Any = None
        self.reachable = True  # False drops every call unanswered; the port stays held
        self._server: Optional[TestServer] = None

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.port}"

    def queue(self, status: int, body: Any, headers: Optional[Dict[str, str]] = None) -> None:
        """Queue an answer; a ``bytes`` *body* is sent as it is, not as JSON."""
        self.answers.append((status, body, dict(headers or {})))

    async def __aenter__(self) -> "FakeLeaseService":
        app = web.Application()
        app.router.add_post("/", self._route)
        self._server = TestServer(app, host="127.0.0.1", port=0)
        await self._server.start_server()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._server is not None:
            await self._server.close()

    async def _route(self, request: web.Request) -> web.Response:
        if not self.reachable:
            return drop_unanswered(request)
        if request.headers.get("X-Amz-Target") == RELEASE_TARGET:
            return await self._release(request)
        return await self._renew(request)

    async def _release(self, request: web.Request) -> web.Response:
        self.releases.append(await self._recorded(request))
        return web.json_response({}, content_type=AWS_JSON_CONTENT_TYPE)

    @staticmethod
    async def _recorded(request: web.Request) -> Dict[str, Any]:
        return {
            "auth": request.headers.get("Authorization", ""),
            "target": request.headers.get("X-Amz-Target"),
            "content_type": request.headers.get("Content-Type"),
            "token_type": request.headers.get("TokenType"),
            "body": json.loads(await request.read()),
        }

    async def _renew(self, request: web.Request) -> web.Response:
        auth = request.headers.get("Authorization", "")
        self.requests.append(await self._recorded(request))
        if (
            request.headers.get("X-Amz-Target") != RENEW_TARGET
            or request.headers.get("Content-Type") != AWS_JSON_CONTENT_TYPE
        ):
            return web.json_response({"__type": "UnknownOperationException"}, status=400)
        if auth.removeprefix("Bearer ") not in self.credentials:
            if self.on_refused_credential is not None:
                self.on_refused_credential()
            return web.json_response({"message": "Unauthorized"}, status=401)
        status, body, headers = self.answers.pop(0) if self.answers else (500, {}, {})
        if isinstance(body, bytes):
            return web.Response(
                body=body, status=status, headers=headers, content_type=AWS_JSON_CONTENT_TYPE
            )
        return web.json_response(
            body, status=status, headers=headers, content_type=AWS_JSON_CONTENT_TYPE
        )


@pytest_asyncio.fixture
async def lease():
    async with FakeLeaseService() as service:
        yield service


@pytest.fixture
def clock() -> StepClock:
    return StepClock()


def credential_file(tmp_path: Path, value: str = CREDENTIAL) -> Path:
    path = tmp_path / "lease-credential"
    path.write_text(value + "\n", encoding="ascii")
    return path


def make_source(
    service: FakeLeaseService, tmp_path: Path, clock: StepClock, **kwargs: Any
) -> LeaseHostTokenSource:
    return LeaseHostTokenSource(
        lease_url=service.url,
        credential=str(kwargs.pop("credential", credential_file(tmp_path))),
        crew_version="0.9.1.0",
        home=tmp_path,
        display_name=kwargs.pop("display_name", "Work laptop"),
        rng=TopRng(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        **kwargs,
    )


async def assert_retry_later(call: Awaitable[Any]) -> None:
    """Await *call* and require HostTokenRetryLater; any other exception fails the test."""
    try:
        await call
    except HostTokenRetryLater:
        return
    except Exception as exc:
        pytest.fail(f"expected HostTokenRetryLater, got {type(exc).__name__}: {exc}")
    pytest.fail("expected HostTokenRetryLater, nothing was raised")


async def calls(service: FakeLeaseService, count: int) -> None:
    await async_wait_until(
        lambda: len(service.requests) >= count, describe=lambda: len(service.requests)
    )


# ── the request and the schedule ──


async def test_the_first_call_carries_the_credential_and_asks_for_a_host_token(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    try:
        credential = await source.current()
    finally:
        await source.aclose()

    assert credential.token == answer(0)["hostToken"]
    # The model's https:// hostUrl is dialed as wss:// on the same host and path.
    assert credential.host_url == dialed(answer(0)["hostUrl"])
    assert credential.crew_url == answer(0)["crewUrl"]
    (request,) = lease.requests
    assert request["auth"] == f"Bearer {CREDENTIAL}"
    assert request["target"] == "KiroControlPlaneBearerService.RenewCrewLease"
    assert request["content_type"] == "application/x-amz-json-1.0"
    # A credential whose kind the client cannot tell sends no TokenType.
    assert request["token_type"] is None
    body = request["body"]
    expected = fixture("backend/renew-crew-lease.request")["examples"][0]["body"]
    assert set(body) == set(expected)
    assert body["relay"] == {"connectionStatus": "NOT_CONNECTED"}
    # No leaseVersion on the first call after a start: it asks for a host token.
    assert "leaseVersion" not in body
    assert body["connectedCount"] == 0
    assert (body["protocolVersion"], body["hostKind"]) == ("1", "CREW")
    assert (body["name"], body["crewVersion"]) == ("Work laptop", "0.9.1.0")
    # The instance UUID is made once, kept for the owner only, and reused.
    kept = tmp_path / INSTANCE_ID_FILE
    assert body["crewInstanceId"] == str(uuid.UUID(kept.read_text().strip()))
    if IS_POSIX:
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    lease.queue(200, answer(0))
    again = make_source(lease, tmp_path, StepClock())
    try:
        await again.current()
    finally:
        await again.aclose()
    assert lease.requests[1]["body"]["crewInstanceId"] == body["crewInstanceId"]


async def test_the_endpoint_the_answer_names_is_this_crews_own_until_a_refusal_drops_it(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    lease.queue(*refusal("ValidationException"))
    lease.queue(*refusal("ValidationException"))
    source = make_source(lease, tmp_path, clock)
    provider = RelayTunnelProvider(
        RelaySettings(enabled=True, host_url="", crew_domain=""), token_source=source
    )
    try:
        # No lease answer yet: the Crew does not know which endpoint is its own.
        assert source.endpoint_id == "" and provider.own_endpoint_id() == ""
        await source.current()
        assert source.endpoint_id == answer(0)["endpointId"]
        assert provider.own_endpoint_id() == answer(0)["endpointId"]
        await clock.next_sleep()
        clock.elapse()
        await calls(lease, 3)
        # The refusal dropped the stored endpoint for the retry, and the refused
        # retry left none: the Crew's own endpoint is unknown again.
        assert "endpointId" not in lease.requests[2]["body"]["relay"]
        assert source.stopped_reason and source.endpoint_id == ""
    finally:
        await source.aclose()


async def test_a_closed_source_forgets_its_endpoint_like_a_fresh_process(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    try:
        await source.current()
        assert source.endpoint_id == answer(0)["endpointId"]
        await source.aclose()
        assert source.endpoint_id == ""
        # The restart's first call names no endpoint, as the first call of a process does.
        await source.current()
        assert "endpointId" not in lease.requests[1]["body"]["relay"]
        assert source.endpoint_id == answer(0)["endpointId"]
    finally:
        await source.aclose()


def test_a_source_with_no_lease_names_no_endpoint() -> None:
    assert UnavailableHostTokenSource().endpoint_id == ""
    settings = RelaySettings(enabled=True, host_url="", crew_domain="")
    # An edition's own source from before the property counts as none known.
    assert RelayTunnelProvider(settings, token_source=object()).own_endpoint_id() == ""


async def test_it_renews_on_the_answers_schedule_and_hands_over_each_new_token(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    lease.queue(200, answer(1))
    lease.queue(200, answer(2))
    source = make_source(lease, tmp_path, clock)
    handed: List[HostCredential] = []

    async def on_new(credential: HostCredential) -> None:
        handed.append(credential)

    source.on_new_token(on_new)
    try:
        first = await source.current()
        # Timed from the answer, never from comparing its times with this clock.
        assert await clock.next_sleep() == answer(0)["renewInSeconds"]
        clock.elapse()
        await calls(lease, 2)
        second = lease.requests[1]["body"]
        assert second["relay"] == {
            "connectionStatus": "NOT_CONNECTED",
            "endpointId": answer(0)["endpointId"],
        }
        # Each renewal sends back the leaseVersion of the answer before it.
        assert second["leaseVersion"] == answer(0)["leaseVersion"]
        assert await clock.next_sleep() == answer(1)["renewInSeconds"]
        assert handed == []
        assert await source.current() is first

        clock.elapse()
        await calls(lease, 3)
        assert lease.requests[2]["body"]["leaseVersion"] == answer(1)["leaseVersion"]
        assert await clock.next_sleep() == answer(2)["renewInSeconds"]
        assert [c.token for c in handed] == [answer(2)["hostToken"]]
        assert (await source.current()).token == answer(2)["hostToken"]
    finally:
        await source.aclose()


async def test_relay_connected_is_what_the_client_reports_at_each_call(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    lease.queue(200, answer(1))
    source = make_source(lease, tmp_path, clock)
    up = {"now": False}
    source.track_relay(lambda: up["now"])
    try:
        await source.current()
        await clock.next_sleep()
        up["now"] = True
        clock.elapse()
        await calls(lease, 2)
    finally:
        await source.aclose()
    assert [r["body"]["relay"]["connectionStatus"] for r in lease.requests] == [
        "NOT_CONNECTED",
        "CONNECTED",
    ]


async def test_connected_count_is_what_the_client_reports_at_each_call(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    lease.queue(200, answer(1))
    source = make_source(lease, tmp_path, clock)
    people = {"now": 0}
    source.track_relay(lambda: True, lambda: people["now"])
    try:
        await source.current()
        await clock.next_sleep()
        people["now"] = 2
        clock.elapse()
        await calls(lease, 2)
    finally:
        await source.aclose()
    assert [r["body"]["connectedCount"] for r in lease.requests] == [0, 2]


def _count_raises() -> int:
    raise RuntimeError("the count broke")


@pytest.mark.parametrize("count", [_count_raises, lambda: -1, lambda: True, lambda: "3"])
async def test_a_count_that_cannot_be_read_is_sent_as_zero_and_the_renewal_goes_on(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, count: Any
) -> None:
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    source.track_relay(lambda: True, count)
    try:
        credential = await source.current()
    finally:
        await source.aclose()
    assert credential.token == answer(0)["hostToken"]
    (request,) = lease.requests
    assert request["body"]["connectedCount"] == 0


async def test_the_client_counts_each_person_with_a_viewer_open_once() -> None:
    teammate = fixture("frames/ws-upgrade")["valid"][1]["message"]["user"]
    team = StaticHostTokenSource(HostCredential(TOKEN, crew_kind="team", owner_user_id=""))
    async with FakeRelay() as relay, FakeCrew() as crew:
        client, _, ingress = make_client(relay, crew, source=team)
        await client.start()
        try:
            leg = await relay.next_leg()
            await leg.handshake()
            assert client.connected_people() == 0  # connected, nobody viewing
            # The owner on two tabs, then a teammate on one.
            for sid, user in ((1, OWNER), (3, OWNER), (5, teammate)):
                await leg.send(valid_message("frames/ws-upgrade", id=sid, user=user))
                frame = {"type": "ws-frame", "id": sid, "data": "opened"}
                await leg.send(frame)
                assert await leg.recv_type("ws-frame") == frame
            assert client.connected_people() == 2
            await leg.send(valid_message("frames/ws-close", 0, id=5))
            await async_wait_until(lambda: client.connected_people() == 1)
            # One of the owner's two tabs closing leaves the owner connected.
            await leg.send(valid_message("frames/ws-close", 0, id=1))
            await async_wait_until(lambda: 5 not in _streams(client) and 1 not in _streams(client))
            assert client.connected_people() == 1
            # Once the connection ends, nobody is connected through it.
            await leg.close(1011)
            await async_wait_until(lambda: client.connected_people() == 0)
        finally:
            await stop(client, ingress)


def _streams(client: RelayClient) -> set[int]:
    return {sid for conn in client._live for sid in conn._streams}


async def test_the_client_counts_as_connected_only_from_ready_until_the_connection_ends() -> None:
    # Contract section 4.2: relay.connectionStatus is CONNECTED only from ready
    # until that connection ends, never from the upgrade or the hello alone.
    async with FakeRelay() as relay, FakeCrew() as crew:
        client, _, ingress = make_client(relay, crew)
        await client.start()
        try:
            leg = await relay.next_leg()
            assert client.relay_connected() is False  # upgraded, no hello yet
            await leg.recv_type("hello")
            assert client.relay_connected() is False  # hello sent, no ready yet
            await leg.send(ready_frame())
            await async_wait_until(client.relay_connected)
            await leg.close(1011)
            await async_wait_until(lambda: not client.relay_connected())
        finally:
            await stop(client, ingress)


# ── never a spent token ──


async def test_a_token_with_no_lifetime_left_is_never_handed_over(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0, hostToken=make_token(iat=1793638800, exp=1793638800)))
    lease.queue(200, answer(0, hostToken=make_token(iat=1793638800, exp=1793638802)))
    source = make_source(lease, tmp_path, clock)
    try:
        for _ in range(2):
            with pytest.raises(HostTokenRetryLater):
                await source.current()
    finally:
        await source.aclose()
    # Still no usable token, so the second call asks again by sending no leaseVersion.
    assert [r["body"].get("leaseVersion") for r in lease.requests] == [None, None]


async def test_a_token_whose_times_are_too_large_for_a_float_is_never_handed_over(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0, hostToken=make_token(iat=1793638800, exp=10**400)))
    source = make_source(lease, tmp_path, clock)
    try:
        await assert_retry_later(source.current())
    finally:
        await source.aclose()


def test_a_token_payload_nested_too_deep_reads_as_no_claims() -> None:
    payload = base64.urlsafe_b64encode(b"[" * 60000).decode("ascii").rstrip("=")
    try:
        claims = token_claims(f"e30.{payload}.c2ln")
    except RecursionError:
        pytest.fail("a payload nested too deep must read as no claims, not raise")
    assert claims == {}


async def test_an_aged_out_token_is_renewed_instead_of_returned(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    fresh = make_token(iat=1793639000, exp=1793639300)
    lease.queue(200, answer(0, hostToken=fresh))
    source = make_source(lease, tmp_path, clock)
    try:
        await source.current()
        # The token's own lifetime (exp - iat = 300 s), counted from its arrival.
        clock.now += 300
        assert (await source.current()).token == fresh
    finally:
        await source.aclose()
    assert "leaseVersion" not in lease.requests[1]["body"]


async def test_a_client_that_lost_its_token_gets_a_new_one_or_none(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    lease.queue(200, answer(1))
    source = make_source(lease, tmp_path, clock)
    try:
        await source.current()
        # The relay refused the held token: an answer with none is not the old one.
        with pytest.raises(HostTokenRetryLater):
            await source.renew(host_token_requested=True)
    finally:
        await source.aclose()
    assert "leaseVersion" not in lease.requests[1]["body"]


async def test_a_4401_close_leaves_out_the_lease_version_then_the_next_renewal_sends_it(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    fresh = make_token(iat=1793638900, exp=1793639200)
    lease.queue(200, answer(0))
    lease.queue(200, answer(2, hostToken=fresh, leaseVersion=9))
    lease.queue(200, answer(1, leaseVersion=10))
    source = make_source(lease, tmp_path, clock)
    try:
        await source.current()
        await clock.next_sleep()
        # The relay closed the host leg with 4401: the client asks for a new token.
        assert (await source.renew(host_token_requested=True)).token == fresh
        assert "leaseVersion" not in lease.requests[1]["body"]
        assert await clock.next_sleep() == answer(2)["renewInSeconds"]
        clock.elapse()
        await calls(lease, 3)
        assert lease.requests[2]["body"]["leaseVersion"] == 9
    finally:
        await source.aclose()
    # A restart of Remote Control forgets the version, so its first call has none.
    lease.queue(200, answer(0))
    try:
        await source.current()
    finally:
        await source.aclose()
    assert "leaseVersion" not in lease.requests[3]["body"]


# ── failures and refusals ──


async def test_failed_calls_back_off_on_the_reconnect_steps_then_reset(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(503, {})
    lease.queue(502, {})
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    handed: List[HostCredential] = []

    async def on_new(credential: HostCredential) -> None:
        handed.append(credential)

    source.on_new_token(on_new)
    try:
        with pytest.raises(HostTokenRetryLater):
            await source.current()
        # A client asking again inside the wait gets no extra call.
        with pytest.raises(HostTokenRetryLater):
            await source.current()
        assert len(lease.requests) == 1
        assert await clock.next_sleep() == 2.0
        clock.elapse()
        await calls(lease, 2)
        assert await clock.next_sleep() == 5.0
        clock.elapse()
        await calls(lease, 3)
        assert await clock.next_sleep() == answer(0)["renewInSeconds"]
        assert [c.token for c in handed] == [answer(0)["hostToken"]]
    finally:
        await source.aclose()


async def test_a_service_it_cannot_reach_is_retried_later(tmp_path: Path, clock: StepClock) -> None:
    async with FakeLeaseService() as gone:
        gone.reachable = False  # kept up, so no other listener can take its port and answer
        source = LeaseHostTokenSource(
            lease_url=gone.url,
            credential=str(credential_file(tmp_path)),
            crew_version="0.9.1.0",
            home=tmp_path,
            rng=TopRng(),
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )
        try:
            with pytest.raises(HostTokenRetryLater, match="could not be reached"):
                await source.current()
            assert await clock.next_sleep() == 2.0
        finally:
            await source.aclose()


@pytest.mark.parametrize(
    "exception,reason",
    [
        ("ResourceNotFoundException", None),
        ("ValidationException", None),
    ],
)
async def test_a_definitive_refusal_stops_renewals(
    lease: FakeLeaseService,
    tmp_path: Path,
    clock: StepClock,
    exception: str,
    reason: Optional[str],
) -> None:
    lease.queue(*refusal(exception, reason))
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenUnavailable, match=exception):
            await source.current()
        with pytest.raises(HostTokenUnavailable, match=exception):
            await source.renew(host_token_requested=True)
        for _ in range(20):
            await asyncio.sleep(0)
    finally:
        await source.aclose()
    assert len(lease.requests) == 1


@pytest.mark.parametrize(
    "reason,why",
    [
        ("RemoteAccessDisabled", "remote access is turned off for this Crew's account"),
        ("CrewAccessNotGranted", "has no access to the Crew"),
        (None, "cannot host this Crew"),
    ],
)
async def test_an_access_refusal_tries_again_on_its_own_after_15_minutes(
    lease: FakeLeaseService,
    tmp_path: Path,
    clock: StepClock,
    reason: Optional[str],
    why: str,
) -> None:
    # The refusals fixture: try again at most every 15 minutes, never stop for good.
    if reason is None:
        lease.queue(403, {"__type": "AccessDeniedException", "message": "Access denied."})
    else:
        lease.queue(*refusal("AccessDeniedException", reason))
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenRetryLater, match=why):
            await source.current()
        # Asking again inside the wait makes no call.
        with pytest.raises(HostTokenRetryLater, match=why):
            await source.renew(host_token_requested=True)
        assert len(lease.requests) == 1
        assert await clock.next_sleep() == RETRY_AFTER_MAX_SECONDS == 900.0
        clock.elapse()
        await calls(lease, 2)
        assert (await source.current()).token == answer(0)["hostToken"]
    finally:
        await source.aclose()


async def test_identity_in_use_waits_until_takeover_after_by_the_answers_own_date(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    status, body, headers = refusal("IdentityInUseException")
    lease.queue(status, body, headers)
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenRetryLater, match="IdentityInUseException"):
            await source.current()
        with pytest.raises(HostTokenRetryLater):
            await source.current()
        assert len(lease.requests) == 1
        wait = await clock.next_sleep()
        # takeoverAfter 1793638864 minus Date 17:00:00 GMT (1793638800): 64 s, plus
        # a jitter that only ever lengthens it.
        assert 64 <= wait <= 64 * (1 + TAKEOVER_WAIT_JITTER)
        clock.elapse()
        await calls(lease, 2)
    finally:
        await source.aclose()


async def test_identity_in_use_with_no_usable_date_waits_the_longest_wait(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    status, body, _ = refusal("IdentityInUseException")
    lease.queue(status, body, {"Date": "not a date"})
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenRetryLater):
            await source.current()
        # The whole takeover time, and the jitter never takes it past that.
        assert await clock.next_sleep() == TAKEOVER_WAIT_MAX_SECONDS == 120.0
    finally:
        await source.aclose()


class _NoClock:
    """Stands in for the lease module's ``time``: reading a clock fails the test."""

    def __init__(self, real: Any) -> None:
        self._real = real

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def time(self) -> float:
        raise AssertionError("the takeover wait read this machine's clock")

    def monotonic(self) -> float:
        raise AssertionError("the takeover wait read this machine's clock")


async def test_the_takeover_wait_never_reads_this_machines_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.relay_client import lease as lease_module

    # Only the lease module's own binding is replaced, never the stdlib clock.
    monkeypatch.setattr(lease_module, "time", _NoClock(lease_module.time))
    date = "Mon, 02 Nov 2026 17:00:00 GMT"
    assert takeover_wait({"takeoverAfter": 1793638864}, date) == 64.0
    assert takeover_wait({"takeoverAfter": "2026-11-02T17:01:04Z"}, date) == 64.0
    # Clamped to 1 s (no tight loop) up to the 120 s takeover time.
    assert takeover_wait({"takeoverAfter": 1793638700}, date) == 1.0
    assert takeover_wait({"takeoverAfter": 1793638800 + 5000}, date) == 120.0
    # Jitter is applied before the clamp, so it never passes the takeover time.
    assert takeover_wait({"takeoverAfter": 1793638800 + 110}, date, 1.2) == 120.0
    assert takeover_wait({"takeoverAfter": 1793638864}, date, 1.1) == pytest.approx(70.4)
    # No Date, an unparseable one, or no takeoverAfter: the whole takeover time.
    assert takeover_wait({"takeoverAfter": 1793638864}, None) == TAKEOVER_WAIT_MAX_SECONDS
    assert takeover_wait({"takeoverAfter": 1793638864}, "garbage") == TAKEOVER_WAIT_MAX_SECONDS
    assert takeover_wait({}, date) == TAKEOVER_WAIT_MAX_SECONDS


@pytest.mark.parametrize(
    "body",
    [
        {"__type": "UnauthorizedException", "message": "Unauthorized"},
        {"__type": "AccessDeniedException", "reason": "RemoteAccessDisabled"},
        {},
    ],
    ids=["unauthorized", "named-access-denied", "no-body"],
)
async def test_any_http_401_is_a_sign_in_failure_whatever_its_body(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, body: Dict[str, Any]
) -> None:
    # The credential is reread and the call retried once, then it recovers.
    path = credential_file(tmp_path, CREDENTIAL)
    lease.queue(401, body)
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock, credential=path)
    reads: List[str] = []
    original = source._read_credential

    def counting(ref: str) -> str:
        reads.append(ref)
        return original(ref)

    source._read_credential = counting  # type: ignore[method-assign]
    try:
        assert (await source.current()).token == answer(0)["hostToken"]
        # Counted before the stop, whose release reads it once more.
        assert len(reads) == 2
    finally:
        await source.aclose()
    assert len(lease.requests) == 2


async def test_a_second_401_with_a_name_stops_until_restart(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(401, {"__type": "UnauthorizedException"})
    lease.queue(401, {"__type": "UnauthorizedException"})
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenUnavailable, match="HTTP 401"):
            await source.current()
    finally:
        await source.aclose()
    assert len(lease.requests) == 2


async def test_a_403_with_no_exception_name_backs_off(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    # Apart from a 401, status alone never decides: a 403 with no name is not an
    # access refusal.
    lease.queue(403, {"message": "Forbidden"})
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenRetryLater):
            await source.current()
        assert await clock.next_sleep() == 2.0
    finally:
        await source.aclose()
    assert len(lease.requests) == 1


async def test_a_validation_refusal_with_an_endpoint_renews_once_without_it_then_stops(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    lease.queue(*refusal("ValidationException"))
    lease.queue(200, answer(1))
    lease.queue(*refusal("ValidationException"))
    lease.queue(*refusal("ValidationException"))
    source = make_source(lease, tmp_path, clock)
    try:
        await source.current()
        await clock.next_sleep()
        clock.elapse()
        await calls(lease, 3)
        relays = [r["body"]["relay"] for r in lease.requests]
        assert "endpointId" in relays[1]
        assert "endpointId" not in relays[2]
        # A refusal of the retry without the endpoint is not retried again.
        await clock.next_sleep()
        clock.elapse()
        await calls(lease, 5)
        await async_wait_until(lambda: bool(source.stopped_reason))
        assert "ValidationException" in source.stopped_reason
    finally:
        await source.aclose()
    assert len(lease.requests) == 5


class VersionFencedLeaseService(FakeLeaseService):
    """A lease service that fences a team lease by version, as the real one does.

    A missing leaseVersion reads as 0. A renewal passes when there is no lease, when
    the sent version is at least the stored one, or when it replays the version the
    last renewal came from. A token is minted only when ``mint`` is set, never because
    the version was left out.
    """

    def __init__(self, stored: Optional[int] = None, renewed_from: Optional[int] = None) -> None:
        super().__init__()
        self.stored, self.renewed_from, self.mint = stored, renewed_from, False

    async def _renew(self, request: web.Request) -> web.Response:
        sent = json.loads(await request.read()).get("leaseVersion", 0)
        if self.stored is None or sent >= self.stored or sent == self.renewed_from:
            self.stored, self.renewed_from = (self.stored or 0) + 1, sent
            self.queue(200, answer(0 if self.mint else 1, leaseVersion=self.stored))
        else:
            self.queue(*refusal("ValidationException"))
        return await super()._renew(request)


#: Where the Crew keeps its last leaseVersion, next to its instance ID.
LEASE_VERSION_PATH = INSTANCE_ID_FILE.parent / "crew-lease-version"


def save_lease_version(home: Path, version: int) -> None:
    (home / LEASE_VERSION_PATH).write_text(f"{crew_instance_id(home)} {version}\n", "ascii")


def saved_version(home: Path) -> Optional[int]:
    path = home / LEASE_VERSION_PATH
    if not path.exists():
        return None
    saved_for, _, version = read_bytes_with_retry(path).decode("ascii").partition(" ")
    assert saved_for == crew_instance_id(home)
    return int(version)


async def test_a_restart_on_a_version_fenced_service_renews_with_the_saved_version(
    tmp_path: Path, clock: StepClock
) -> None:
    save_lease_version(tmp_path, 7)
    async with VersionFencedLeaseService(stored=7, renewed_from=6) as lease:
        source = make_source(lease, tmp_path, clock)
        try:
            # The service has no host token due, so the lease is held and none comes yet.
            await assert_retry_later(source.current())
            assert "leaseVersion" not in lease.requests[0]["body"]
            assert lease.requests[1]["body"]["leaseVersion"] == 7
            assert saved_version(tmp_path) == 8
            # Waiting for the next due renewal is not a loop of calls.
            await assert_retry_later(source.current())
            assert len(lease.requests) == 2
            lease.mint = True
            await clock.next_sleep()
            clock.elapse()
            await calls(lease, 3)
            assert lease.requests[2]["body"]["leaseVersion"] == 8
            await async_wait_until(lambda: source._usable() is not None)
            # A fresh token does not end the fallback: this service would refuse the
            # next version-less ask, so a later fresh-token ask still sends the version.
            await source.renew(host_token_requested=True)
            assert lease.requests[3]["body"]["leaseVersion"] == 9
            assert len(lease.requests) == 4
            assert not source.stopped_reason
        finally:
            await source.aclose()


async def test_every_versioned_renewal_with_no_token_holds_until_the_next_one(
    tmp_path: Path, clock: StepClock
) -> None:
    save_lease_version(tmp_path, 7)
    async with VersionFencedLeaseService(stored=7, renewed_from=6) as lease:
        source = make_source(lease, tmp_path, clock)
        try:
            await assert_retry_later(source.current())
            assert len(lease.requests) == 2
            # The next renewal sends the version and again gets no token: it holds too.
            await clock.next_sleep()
            clock.elapse()
            await calls(lease, 3)
            assert lease.requests[2]["body"]["leaseVersion"] == 8
            # The client saves 9 on a thread: read off the loop, where a Windows read
            # that meets its replace is retried.
            await async_wait_until(lambda: saved_version(tmp_path) == 9, off_loop=True)
            await assert_retry_later(source.current())
            assert len(lease.requests) == 3
            assert not source.stopped_reason
        finally:
            await source.aclose()


async def test_a_4401_on_a_version_fenced_service_recovers_without_a_stop(
    tmp_path: Path, clock: StepClock
) -> None:
    async with VersionFencedLeaseService() as lease:
        lease.mint = True
        source = make_source(lease, tmp_path, clock)
        try:
            await source.current()
            lease.mint = False
            await clock.next_sleep()
            clock.elapse()
            await calls(lease, 2)
            # The relay closed the host leg with 4401: the client asks for a new token.
            await assert_retry_later(source.renew(host_token_requested=True))
            assert "leaseVersion" not in lease.requests[2]["body"]
            assert lease.requests[3]["body"]["leaseVersion"] == 2
            assert not source.stopped_reason
        finally:
            await source.aclose()


async def test_a_service_that_mints_on_a_missing_version_keeps_todays_requests(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    save_lease_version(tmp_path, 7)
    fresh = make_token(iat=1793638900, exp=1793639200)
    lease.queue(200, answer(0))
    lease.queue(200, answer(2, hostToken=fresh))
    source = make_source(lease, tmp_path, clock)
    try:
        assert (await source.current()).token == answer(0)["hostToken"]
        # A 4401 later: it never refused a version-less ask, so this one has none either.
        assert (await source.renew(host_token_requested=True)).token == fresh
    finally:
        await source.aclose()
    assert len(lease.requests) == 2
    assert all("leaseVersion" not in r["body"] for r in lease.requests)
    assert saved_version(tmp_path) == answer(2)["leaseVersion"]


async def test_a_replay_of_the_previous_version_after_a_lost_answer_passes(
    tmp_path: Path, clock: StepClock
) -> None:
    async with VersionFencedLeaseService() as lease:
        lease.mint = True
        source = make_source(lease, tmp_path, clock)
        try:
            await source.current()
            lease.mint = False
            await clock.next_sleep()
            clock.elapse()
            await calls(lease, 2)
        finally:
            await source.aclose()
        # The answer to the second renewal was lost before it was saved.
        save_lease_version(tmp_path, 1)
        try:
            await assert_retry_later(source.current())
        finally:
            await source.aclose()
        assert lease.requests[3]["body"]["leaseVersion"] == 1
        assert lease.stored == 3
        assert not source.stopped_reason


def slow_saves(
    monkeypatch: pytest.MonkeyPatch, slow_version: int
) -> Tuple[threading.Event, threading.Event]:
    """Hold the save of *slow_version* in its thread: (started, gate), and set gate to let it go."""
    started, gate = threading.Event(), threading.Event()
    real = lease_module.save_lease_version

    def save(home: Path, instance_id: str, version: int) -> None:
        if version == slow_version:
            started.set()
            assert gate.wait(10)
        real(home, instance_id, version)

    monkeypatch.setattr(lease_module, "save_lease_version", save)
    return started, gate


async def test_a_stop_waits_for_a_slow_save_and_a_restart_reads_the_newest_version(
    tmp_path: Path, clock: StepClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, gate = slow_saves(monkeypatch, 2)
    async with VersionFencedLeaseService() as lease:
        lease.mint = True
        source = make_source(lease, tmp_path, clock)
        try:
            await source.current()
            await clock.next_sleep()
            clock.elapse()
            await async_wait_until(started.is_set)
        finally:
            # The stop cancels the renewal while its save of version 2 is held.
            closing = asyncio.ensure_future(source.aclose())
            for _ in range(20):
                await asyncio.sleep(0)
            assert not closing.done()
            gate.set()
            await closing
        assert saved_version(tmp_path) == 2
        try:
            await source.current()
        finally:
            await source.aclose()
        assert "leaseVersion" not in lease.requests[2]["body"]
        assert lease.requests[3]["body"]["leaseVersion"] == 2
        assert not source.stopped_reason


async def test_two_saves_land_in_the_order_they_were_made(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, gate = slow_saves(monkeypatch, 5)
    source = make_source(lease, tmp_path, clock)
    instance = crew_instance_id(tmp_path)
    first = asyncio.ensure_future(source._save_version(tmp_path, instance, 5))
    await async_wait_until(started.is_set)
    second = asyncio.ensure_future(source._save_version(tmp_path, instance, 6))
    for _ in range(20):
        await asyncio.sleep(0)
    # The newer save waits for the older one instead of landing first.
    assert not second.done()
    gate.set()
    await asyncio.gather(first, second)
    assert saved_version(tmp_path) == 6


async def test_a_refused_version_retry_is_followed_by_todays_endpoint_retry(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    fresh = make_token(iat=1793638900, exp=1793639200)
    later = make_token(iat=1793639000, exp=1793639300)
    lease.queue(200, answer(0))
    lease.queue(*refusal("ValidationException"))
    lease.queue(*refusal("ValidationException"))
    lease.queue(200, answer(2, hostToken=fresh))
    lease.queue(200, answer(2, hostToken=later, leaseVersion=6))
    source = make_source(lease, tmp_path, clock)
    try:
        await source.current()
        # A 4401, and the service refuses the stored endpoint whatever the version.
        assert (await source.renew(host_token_requested=True)).token == fresh
        bodies = [r["body"] for r in lease.requests[1:4]]
        assert "leaseVersion" not in bodies[0] and "endpointId" in bodies[0]["relay"]
        assert bodies[1]["leaseVersion"] == 1 and "endpointId" in bodies[1]["relay"]
        # The endpoint retry is today's: no endpoint and no version.
        assert "leaseVersion" not in bodies[2] and "endpointId" not in bodies[2]["relay"]
        # The version retry was refused, so the fallback is not kept: the next
        # fresh-token ask has no version either.
        assert (await source.renew(host_token_requested=True)).token == later
        assert "leaseVersion" not in lease.requests[4]["body"]
        assert not source.stopped_reason
    finally:
        await source.aclose()
    assert len(lease.requests) == 5


async def test_an_expired_sign_in_rereads_the_credential_and_recovers_on_the_one_retry(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    path = credential_file(tmp_path, CREDENTIAL)
    lease.credentials = {ROTATED}
    lease.on_refused_credential = lambda: path.write_text(ROTATED + "\n", encoding="ascii")
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock, credential=path)
    try:
        assert (await source.current()).token == answer(0)["hostToken"]
    finally:
        await source.aclose()
    assert [r["auth"] for r in lease.requests] == [f"Bearer {CREDENTIAL}", f"Bearer {ROTATED}"]


async def test_a_second_expired_sign_in_stops_until_restart(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.credentials = {ROTATED}
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenUnavailable, match="HTTP 401"):
            await source.current()
        with pytest.raises(HostTokenUnavailable):
            await source.current()
        assert len(lease.requests) == 2
        # A restart of Remote Control starts again.
        await source.aclose()
        lease.credentials = {CREDENTIAL}
        lease.queue(200, answer(0))
        assert (await source.current()).token == answer(0)["hostToken"]
    finally:
        await source.aclose()


@pytest.mark.parametrize(
    "status,body",
    [
        refusal("ThrottlingException")[:2],
        refusal("InternalServerException")[:2],
        (400, {"__type": "NotInTheModelException"}),
        (503, {}),
        (200, {"x": 1}),
        (200, {k: v for k, v in answer(1).items() if k != "leaseVersion"}),
        (200, answer(1, hostUrl="ftp://host-us-east-1.relay.example/v1/host")),
        (200, answer(1, leaseExpiresAt="tomorrow")),
        (200, answer(1, leaseExpiresAt=10**400)),
        (200, answer(1, renewInSeconds=10**400)),
        (500, b"[" * 60000),
    ],
    ids=[
        "throttling",
        "internal",
        "unknown-type",
        "no-body",
        "not-an-answer",
        "no-lease-version",
        "host-url-scheme",
        "lease-expires-at",
        "lease-expires-at-too-large-for-a-float",
        "renew-in-too-large-for-a-float",
        "nested-too-deep",
    ],
)
async def test_an_unlisted_refusal_or_an_unusable_answer_backs_off(
    lease: FakeLeaseService,
    tmp_path: Path,
    clock: StepClock,
    status: int,
    body: Any,
) -> None:
    lease.queue(status, body)
    source = make_source(lease, tmp_path, clock)
    try:
        await assert_retry_later(source.current())
        assert await clock.next_sleep() == 2.0
    finally:
        await source.aclose()


# ── the credential ──


async def test_the_credential_and_the_tokens_stay_out_of_the_logs(
    lease: FakeLeaseService,
    tmp_path: Path,
    clock: StepClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    lease.queue(503, {})
    lease.queue(200, answer(0))
    lease.queue(*refusal("ThrottlingException"))
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenRetryLater):
            await source.current()
        await clock.next_sleep()
        clock.elapse()
        await calls(lease, 2)
        await clock.next_sleep()
        clock.elapse()
        await calls(lease, 3)
        await clock.next_sleep()
        text = caplog.text + repr(source)
    finally:
        await source.aclose()
    settings = RelaySettings.from_config(_cfg(lease_credential="secret://lease"))
    assert "secret://lease" not in repr(settings)
    assert CREDENTIAL not in text
    assert answer(0)["hostToken"] not in text
    assert "lease renewed" in text


async def test_the_credential_setting_names_a_place_never_the_credential(tmp_path: Path) -> None:
    assert credential_reference_problem("secret://relay-lease") is None
    assert credential_reference_problem(str(tmp_path / "cred")) is None
    assert credential_reference_problem("~/.lease-credential") is None
    for bad in ("", CREDENTIAL, "relative/path", "secret://"):
        assert credential_reference_problem(bad) is not None, bad
    assert CREDENTIAL not in str(credential_reference_problem(CREDENTIAL))


async def test_the_credential_is_read_from_a_file_or_the_vault(tmp_path: Path) -> None:
    from kiro_crew.secrets import SecretVault

    assert read_lease_credential(str(credential_file(tmp_path)), home=tmp_path) == CREDENTIAL
    SecretVault(tmp_path).set_sync("relay-lease", ROTATED)
    assert read_lease_credential("secret://relay-lease", home=tmp_path) == ROTATED
    (tmp_path / "empty").write_text("\n")
    with pytest.raises(Exception, match="printable ASCII"):
        read_lease_credential(str(tmp_path / "empty"), home=tmp_path)
    with pytest.raises(Exception, match="no secret"):
        read_lease_credential("secret://absent", home=tmp_path)


@pytest.mark.parametrize(
    "encoded",
    [
        b"\xef\xbb\xbf" + CREDENTIAL.encode("ascii") + b"\r\n",
        (CREDENTIAL + "\r\n").encode("utf-16"),
        b"\xfe\xff" + (CREDENTIAL + "\r\n").encode("utf-16-be"),
    ],
    ids=["utf-8-bom", "utf-16-le-bom", "utf-16-be-bom"],
)
async def test_a_credential_file_a_windows_editor_saved_is_read(
    tmp_path: Path, encoded: bytes
) -> None:
    # Notepad's UTF-8 with a mark, and PowerShell's `echo x > file` (UTF-16).
    path = tmp_path / "lease-credential"
    path.write_bytes(encoded)
    assert read_lease_credential(str(path), home=tmp_path) == CREDENTIAL


async def test_a_credential_that_is_not_ascii_after_its_mark_is_still_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "lease-credential"
    path.write_bytes("caf\u00e9".encode("utf-16"))
    with pytest.raises(Exception, match="not ASCII"):
        read_lease_credential(str(path), home=tmp_path)


async def test_a_credential_file_missing_for_a_moment_is_read_again_later(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    # A rotation can leave the file missing or half written for a moment: that
    # backs off and reads again, rather than stopping until a restart.
    path = tmp_path / "rotated-credential"
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock, credential=path)
    try:
        with pytest.raises(HostTokenRetryLater, match="tunnel.relay_lease_credential"):
            await source.current()
        assert lease.requests == []
        assert await clock.next_sleep() == 2.0
        path.write_text(CREDENTIAL + "\n", encoding="ascii")
        clock.elapse()
        await calls(lease, 1)
        assert (await source.current()).token == answer(0)["hostToken"]
    finally:
        await source.aclose()


async def test_a_setting_that_names_no_credential_stops_and_says_which_setting(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    source = make_source(lease, tmp_path, clock, credential="relative/path")
    try:
        with pytest.raises(HostTokenUnavailable, match="tunnel.relay_lease_credential"):
            await source.current()
        assert lease.requests == []
    finally:
        await source.aclose()


# ── settings and selection ──


async def test_the_lease_url_is_https_or_a_loopback_port_forward() -> None:
    assert lease_url_problem("https://lease.example.com") is None
    assert lease_url_problem("http://127.0.0.1:8790") is None
    assert lease_url_problem("http://[::1]:8790/") is None
    for bad in (
        "http://lease.example.com",
        "https://user:pw@lease.example.com",
        "https://lease.example.com/?x=1",
        "ftp://127.0.0.1",
        "https://",
    ):
        assert lease_url_problem(bad) is not None, bad


def _cfg(**tunnel: Any) -> SimpleNamespace:
    values = {
        "relay_enabled": True,
        "relay_lease_url": "",
        "relay_lease_credential": "",
    }
    values.update({f"relay_{k}": v for k, v in tunnel.items()})
    return SimpleNamespace(tunnel=SimpleNamespace(**values))


async def test_the_lease_client_is_the_source_unless_an_edition_names_the_relay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_lookup(profile_arn: Optional[str]) -> str:
        raise AssertionError("building the provider resolved the built-in lease URL")

    monkeypatch.setattr(lease_module, "built_in_lease_url", no_lookup)
    # No lease URL: the lease client, on the built-in URL, which construction leaves
    # unresolved (no I/O until the first call).
    built_in = public_tunnel_provider(_cfg(lease_credential="secret://x"))._tokens
    assert isinstance(built_in, LeaseHostTokenSource)
    provider = public_tunnel_provider(
        _cfg(lease_url="http://127.0.0.1:8790", lease_credential="/run/lease-credential")
    )
    assert isinstance(provider._tokens, LeaseHostTokenSource)
    # An edition that names the relay itself brings its own source: none is built here.
    for names in (
        {"host_url": "wss://relay.example/v1/host", "crew_domain": "relay.example"},
        {"host_url": "wss://relay.example/v1/host", "crew_domain": ""},
        {"host_url": "", "crew_domain": "relay.example"},
    ):
        assert lease_token_source(RelaySettings(enabled=True, **names)) is None, names
    assert isinstance(
        RelayTunnelProvider(RelaySettings(enabled=True, host_url="", crew_domain=""))._tokens,
        UnavailableHostTokenSource,
    )


async def test_lease_settings_the_client_must_not_use_are_refused_without_echo() -> None:
    def settings(**tunnel: Any) -> RelaySettings:
        return RelaySettings.from_config(_cfg(**tunnel))

    settings(lease_url="https://lease.example.com", lease_credential="secret://x").validate()
    # No lease URL: the built-in one, which still needs the credential.
    settings(lease_credential="secret://x").validate()
    settings(lease_credential="kiro-sign-in").validate()
    # An empty credential is the sign-in only for a personal Crew (see the sign-in
    # wiring tests, which pin the agent identity seam); a team Crew must name its key.
    with pytest.raises(RelaySettingsError, match="tunnel.relay_lease_credential is not set"):
        settings(lease_token_type="API_KEY").validate()
    with pytest.raises(RelaySettingsError) as refused:
        settings(lease_credential=CREDENTIAL).validate()
    assert CREDENTIAL not in str(refused.value)
    # An edition's names are checked as before: one alone is refused by name.
    with pytest.raises(RelaySettingsError, match="relay Crew domain"):
        RelaySettings(
            enabled=True, host_url="wss://relay.example/v1/host", crew_domain=""
        ).validate()
    with pytest.raises(RelaySettingsError, match="relay_lease_url"):
        settings(lease_url="http://lease.example.com", lease_credential="secret://x").validate()
    with pytest.raises(RelaySettingsError) as refused:
        settings(lease_url="https://lease.example.com", lease_credential=CREDENTIAL).validate()
    assert CREDENTIAL not in str(refused.value)


# ── the built-in lease service ──

_PROFILE = "arn:aws:codewhisperer:{}:123456789012:profile/EXAMPLE1234"


@pytest.mark.parametrize(
    ("profile_arn", "region"),
    [
        (None, "us-east-1"),
        ("not-a-profile-arn", "us-east-1"),
        (_PROFILE.format("us-east-1"), "us-east-1"),
        (_PROFILE.format("eu-central-1"), "eu-central-1"),
    ],
    ids=["no-profile", "unreadable-profile", "us-east-1", "eu-central-1"],
)
async def test_the_built_in_lease_url_is_the_control_plane_for_the_profile_region(
    profile_arn: Optional[str], region: str
) -> None:
    from kiro_crew.auth.login.control_plane import control_plane_url

    assert control_plane_url("eu-central-1") != control_plane_url("us-east-1")
    assert lease_module.built_in_lease_url(profile_arn) == control_plane_url(region)


async def test_with_no_lease_url_each_call_goes_to_the_built_in_url_for_the_profile(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: List[Optional[str]] = []

    def built_in(profile_arn: Optional[str]) -> str:
        asked.append(profile_arn)
        return lease.url

    monkeypatch.setattr(lease_module, "built_in_lease_url", built_in)
    arn = _PROFILE.format("eu-central-1")
    lease.queue(200, answer(0))
    source = LeaseHostTokenSource(
        lease_url="",
        credential=str(credential_file(tmp_path)),
        crew_version="0.9.1.0",
        home=tmp_path,
        rng=TopRng(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        profile_arn=lambda: arn,
    )
    assert asked == []
    try:
        await source.current()
    finally:
        await source.aclose()
    assert asked and set(asked) == {arn}
    (request,) = lease.requests
    assert request["auth"] == f"Bearer {CREDENTIAL}"
    assert request["body"]["profileArn"] == arn
    assert len(lease.releases) == 1


async def test_a_set_lease_url_wins_over_the_built_in_one(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def built_in(profile_arn: Optional[str]) -> str:
        raise AssertionError("a set lease URL fell back to the built-in one")

    monkeypatch.setattr(lease_module, "built_in_lease_url", built_in)
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    try:
        await source.current()
    finally:
        await source.aclose()
    assert len(lease.requests) == 1 and len(lease.releases) == 1


# ── the round trip ──


async def test_a_renewal_token_goes_down_the_live_host_connection(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    first, second = answer(0)["hostToken"], answer(2)["hostToken"]
    async with FakeRelay(tokens={first, second}) as relay, FakeCrew() as crew:
        lease.queue(200, answer(0, hostUrl=relay.url))
        lease.queue(200, answer(2, hostUrl=relay.url))
        source = make_source(lease, tmp_path, clock)
        client, _, ingress = make_client(relay, crew, source=source)  # type: ignore[arg-type]
        await client.start()
        try:
            leg = await relay.next_leg()
            assert leg.token == first
            # The ready itself brings the renewal that reports it, with its new token.
            await leg.handshake()
            frame = await leg.recv_type("token")
            assert frame["token"] == second
        finally:
            await stop(client, ingress)
            await source.aclose()
    connected = [r["body"]["relay"]["connectionStatus"] for r in lease.requests]
    assert connected == ["NOT_CONNECTED", "CONNECTED"]


async def test_a_static_source_still_serves_the_seam() -> None:
    source = StaticHostTokenSource(HostCredential(make_token()))
    source.track_relay(lambda: True)
    await source.aclose()
    assert (await source.current()).token == make_token()


# ── the model's shapes ──


async def test_an_https_host_url_is_dialed_as_wss_on_the_same_host_port_and_path() -> None:
    assert dial_url("https://host-us-east-1.relay.example/v1/host") == (
        "wss://host-us-east-1.relay.example/v1/host"
    )
    assert dial_url("https://relay.example.com:8443/a/b") == "wss://relay.example.com:8443/a/b"
    assert dial_url("wss://relay.example.com/v1/host") == "wss://relay.example.com/v1/host"
    # A plaintext loopback test relay, only when the lease service is on loopback too.
    local = {"local_test": True}
    assert dial_url("http://127.0.0.1:9/v1/host", **local) == "ws://127.0.0.1:9/v1/host"
    assert dial_url("ws://127.0.0.1:9/v1/host", **local) == "ws://127.0.0.1:9/v1/host"
    assert dial_url("ws://relay.example.com/v1/host", **local) is None
    assert dial_url("http://127.0.0.1:9/v1/host") is None
    assert dial_url("ws://127.0.0.1:9/v1/host") is None
    for bad in (
        "http://relay.example.com/v1/host",
        "ws://relay.example.com/v1/host",
        "ftp://relay.example.com/v1/host",
        "relay.example.com/v1/host",
        "https://",
    ):
        assert dial_url(bad) is None, bad


@pytest.mark.parametrize(
    "host_url", ["ws://127.0.0.1:9/v1/host", "http://127.0.0.1:9/v1/host", "ws://[::1]:9/v1/host"]
)
async def test_a_real_lease_service_never_points_the_host_token_at_a_plaintext_port(
    tmp_path: Path, clock: StepClock, monkeypatch: pytest.MonkeyPatch, host_url: str
) -> None:
    # The host token rides the dial as a Bearer header, so a lease service that is
    # not on loopback must never steer it to a plaintext loopback port.
    source = LeaseHostTokenSource(
        lease_url="https://lease.example.com",
        credential=str(credential_file(tmp_path)),
        crew_version="0.9.1.0",
        home=tmp_path,
        rng=TopRng(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    posted: List[str] = []

    async def fake_post(credential: str, body: Dict[str, Any], target: str) -> Any:
        posted.append(target)
        return SimpleNamespace(
            status=200, payload=answer(0, hostUrl=host_url), date=None, error_type=None
        )

    monkeypatch.setattr(source, "_post", fake_post)
    try:
        with pytest.raises(HostTokenRetryLater, match="hostUrl"):
            await source.current()
    finally:
        await source.aclose()
    assert posted == [RENEW_TARGET, RELEASE_TARGET]


async def test_times_are_epoch_seconds_or_iso_8601_with_a_zone() -> None:
    assert parse_time(1793639100) == 1793639100.0
    assert parse_time(1793639100.5) == 1793639100.5
    assert parse_time("2026-11-02T17:05:00Z") == 1793639100.0
    assert parse_time("2026-11-02T17:05:00+00:00") == 1793639100.0
    for bad in (None, True, -1, "2026-11-02T17:05:00", "tomorrow", float("nan"), {}):
        assert parse_time(bad) is None, bad


async def test_the_iso_answer_example_is_accepted(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    lease.queue(200, answer(3))
    source = make_source(lease, tmp_path, clock)
    try:
        await source.current()
        await clock.next_sleep()
        clock.elapse()
        await calls(lease, 2)
        # A usable answer: the next wait is its renewInSeconds, not a backoff step.
        assert await clock.next_sleep() == answer(3)["renewInSeconds"]
    finally:
        await source.aclose()


async def test_the_name_always_fits_the_models_crew_name() -> None:
    assert crew_name("Work laptop") == "Work laptop"
    assert crew_name("dev-dsk_01.corp") == "dev-dsk_01.corp"
    assert crew_name("_hidden") == "hidden"
    assert crew_name("matt's mac (2)") == "matts mac 2"
    assert crew_name("x" * 100) == "x" * 64
    for empty in ("", None, "日本語", "--", "   "):
        assert crew_name(empty) == DEFAULT_DISPLAY_NAME
    assert DEFAULT_DISPLAY_NAME == crew_name(DEFAULT_DISPLAY_NAME)


async def test_a_host_name_that_does_not_fit_is_cleaned_before_it_is_sent(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    monkeypatch.setattr(socket, "gethostname", lambda: "Matt's MacBook (Pro).local")
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock, display_name=None)
    try:
        await source.current()
    finally:
        await source.aclose()
    assert lease.requests[0]["body"]["name"] == "Matts MacBook Pro"


async def test_smithy_error_types_are_read_from_the_body_or_the_header() -> None:
    assert error_type("ValidationException") == "ValidationException"
    assert error_type("com.example.service#ValidationException") == "ValidationException"
    assert error_type("ValidationException:http://errors.example.com/x/") == ("ValidationException")
    assert error_type("not a type!") is None
    assert error_type(None) is None
    assert refusal_of({"__type": "AccessDeniedException", "reason": "RemoteAccessDisabled"}) == (
        "AccessDeniedException",
        "RemoteAccessDisabled",
    )
    assert refusal_of({}, "com.example.service#ThrottlingException") == (
        "ThrottlingException",
        None,
    )
    assert refusal_of({"__type": "AccessDeniedException", "reason": "has spaces"}) == (
        "AccessDeniedException",
        None,
    )
    assert refusal_of(None) == (None, None)


async def test_an_external_idp_credential_sends_its_token_type(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock, token_type="EXTERNAL_IDP")
    try:
        await source.current()
    finally:
        await source.aclose()
    assert lease.requests[0]["token_type"] == "EXTERNAL_IDP"
    for refused in ("BEARER", "SSO_OIDC", "external_idp", ""):
        with pytest.raises(ValueError):
            make_source(lease, tmp_path, clock, token_type=refused)


# ── a spent host token is never dialed again ──


def _count_lease_calls(source: LeaseHostTokenSource) -> List[int]:
    """Count every call the source makes to the lease service, reached or not."""
    calls: List[int] = []
    post = source._post

    async def counted(credential: str, body: dict, target: str):
        calls.append(1)
        return await post(credential, body, target)

    source._post = counted  # type: ignore[method-assign]
    return calls


async def _connected_then_unreachable(lease: FakeLeaseService, relay: FakeRelay, client, clock):
    """Connect on the lease's first token, renew on ready, then spend it and take the service away."""
    leg = await relay.next_leg()
    lease.queue(200, answer(1, hostUrl=relay.url))
    await leg.handshake()
    await calls(lease, 2)
    await clock.next_sleep()
    # The token's own lifetime passes, the relay stops taking it, and the lease
    # service drops every call while it keeps its port, so nothing else can answer.
    clock.now += 600
    relay.tokens.clear()
    lease.reachable = False
    return leg


@pytest.mark.parametrize("end", ["4403", "1006"])
async def test_a_spent_host_token_is_not_dialed_while_renewals_fail(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, end: str
) -> None:
    first = answer(0)["hostToken"]
    async with FakeRelay(tokens={first}) as relay, FakeCrew() as crew:
        lease.queue(200, answer(0, hostUrl=relay.url))
        source = make_source(lease, tmp_path, clock)
        calls = _count_lease_calls(source)
        # The client's own history is bounded; the sleep keeps every cycle.
        sleep = RecordingSleep()
        client, _, ingress = make_client(
            relay, crew, source=source, sleep=sleep  # type: ignore[arg-type]
        )
        await client.start()
        try:
            leg = await _connected_then_unreachable(lease, relay, client, clock)
            assert len(calls) == 2
            if end == "4403":
                await leg.close(4403)
            else:
                leg.abort()
            # Many backoff cycles pass on the client's own clock while the lease
            # service's hold runs on the source's: no dial, and one lease call.
            await async_wait_until(lambda: len(sleep.delays) >= 8)
            assert relay.dials == 1 and relay.refused == []
            assert len(calls) == 3
            snapshot = client.snapshot()
            assert snapshot["state"] == "reconnecting"
            assert "lease service could not be reached" in snapshot["error"]

            # Once the hold runs out, the next cycle asks once more, and only once.
            clock.now += 3600
            await async_wait_until(lambda: len(calls) == 4)
            seen = len(sleep.delays)
            await async_wait_until(lambda: len(sleep.delays) >= seen + 8)
            assert len(calls) == 4
            assert relay.dials == 1 and relay.refused == []
        finally:
            await stop(client, ingress)
            await source.aclose()


async def test_a_move_with_no_usable_host_token_keeps_the_old_connection(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    first = answer(0)["hostToken"]
    async with FakeRelay(tokens={first}) as relay, FakeCrew() as crew:
        lease.queue(200, answer(0, hostUrl=relay.url))
        source = make_source(lease, tmp_path, clock)
        calls = _count_lease_calls(source)
        client, _, ingress = make_client(
            relay, crew, source=source, sleep=RecordingSleep()  # type: ignore[arg-type]
        )
        await client.start()
        try:
            leg = await _connected_then_unreachable(lease, relay, client, clock)
            (conn,) = list(client._live)
            await leg.send(valid_message("frames/reconnect", 0))
            # No dial with the old connection's spent token: the old one serves on.
            await async_wait_until(lambda: len(calls) == 3)
            await async_wait_until(lambda: not conn.move_requested.is_set())
            assert relay.dials == 1 and not leg.closed.is_set()
            # The relay's 1012 ends it; the loop then waits on the source, not a dial.
            await leg.close(1012)
            await async_wait_until(lambda: len(client.delays) >= 8)
            assert relay.dials == 1 and relay.refused == []
            assert len(calls) == 3
            assert "lease service could not be reached" in client.snapshot()["error"]
        finally:
            await stop(client, ingress)
            await source.aclose()


async def test_a_client_stopped_by_its_lease_gives_up_its_relay_url(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    # Connected, then a backoff close keeps the URL while the client redials. The
    # lease service then refuses the credential twice, so the source stops: the
    # stopped client must drop the URL, or links and origins keep a dead endpoint.
    first = answer(0)["hostToken"]
    async with FakeRelay(tokens={first}) as relay, FakeCrew() as crew:
        lease.queue(200, answer(0, hostUrl=relay.url))
        source = make_source(lease, tmp_path, clock)
        client, _, ingress = make_client(
            relay, crew, source=source, sleep=RecordingSleep()  # type: ignore[arg-type]
        )
        lost: List[bool] = []

        async def on_disconnect() -> None:
            lost.append(True)

        client.register_callbacks(on_connect=None, on_disconnect=on_disconnect)
        await client.start()
        try:
            leg = await relay.next_leg()
            await leg.handshake()
            await async_wait_until(lambda: client.public_url != "")
            clock.now += 600
            lease.credentials.clear()
            await leg.close(1013)
            await async_wait_until(lambda: client.state == "error")
            assert "HTTP 401" in client.snapshot()["error"]
            assert lost == [True]
            assert client.public_url == ""
        finally:
            await stop(client, ingress)
            await source.aclose()


@pytest.mark.parametrize("token_type", ["EXTERNAL_IDP", "API_KEY", ""])
async def test_the_token_type_setting_names_the_lease_calls_header(
    lease: FakeLeaseService,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    token_type: str,
) -> None:
    monkeypatch.setattr("kiro_crew.relay_client.lease._data_home", lambda: tmp_path)
    lease.queue(200, answer(0))
    settings = RelaySettings.from_config(
        _cfg(
            lease_url=lease.url,
            lease_credential=str(credential_file(tmp_path)),
            lease_token_type=token_type,
        )
    )
    settings.validate()
    assert settings.lease_token_type == token_type
    source = lease_token_source(settings)
    assert source is not None
    try:
        await source.current()
    finally:
        await source.aclose()
    # Empty sends no header at all.
    assert lease.requests[0]["token_type"] == (token_type or None)


async def test_an_unknown_token_type_setting_keeps_the_relay_from_starting() -> None:
    # KIRO_MACHINE_TOKEN: the lease service refuses it with a crew key.
    for refused in ("KIRO_MACHINE_TOKEN", "SSO_OIDC", "api_key", "kiro_machine_token", CREDENTIAL):
        cfg = _cfg(
            lease_url="https://lease.example.com",
            lease_credential="secret://x",
            lease_token_type=refused,
        )
        with pytest.raises(RelaySettingsError, match="relay_lease_token_type") as error:
            RelaySettings.from_config(cfg).validate()
        assert refused not in str(error.value)
        # Composition does no checking and must not raise; start() refuses it.
        assert isinstance(public_tunnel_provider(cfg)._tokens, LeaseHostTokenSource)


async def test_a_refused_credential_stop_names_both_settings_and_no_credential(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(401, {"__type": "UnauthorizedException"})
    lease.queue(401, {"__type": "UnauthorizedException"})
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenUnavailable) as stopped:
            await source.current()
        reason = source.stopped_reason
    finally:
        await source.aclose()
    for message in (str(stopped.value), reason):
        assert "tunnel.relay_lease_credential" in message
        assert "tunnel.relay_lease_token_type" in message
        assert "needs API_KEY" in message
        assert CREDENTIAL not in message


# ── refusal messages: each names its cause and keeps today's timing ──


@pytest.mark.parametrize(
    "status,body,why",
    [
        (
            400,
            {
                "__type": "ServiceQuotaExceededException",
                "message": "Remote Crew limit reached",
            },
            "the account has reached its limit of remote Crews",
        ),
        (
            *refusal("ThrottlingException")[:2],
            "the relay is limiting requests; the host will try again",
        ),
    ],
    ids=["quota", "throttling"],
)
async def test_a_quota_or_throttling_refusal_names_its_cause_on_the_backoff_steps(
    lease: FakeLeaseService,
    tmp_path: Path,
    clock: StepClock,
    status: int,
    body: Dict[str, Any],
    why: str,
) -> None:
    lease.queue(status, body)
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenRetryLater) as later:
            await source.current()
        assert str(later.value).startswith(
            f"the lease service refused the renewal ({body['__type']}): {why}"
        )
        assert f'The service said: "{body["message"]}"' in str(later.value)
        assert CREDENTIAL not in str(later.value)
        assert len(lease.requests) == 1
        # Today's backoff path: the first reconnect step, then a normal renewal.
        assert await clock.next_sleep() == 2.0
        clock.elapse()
        await calls(lease, 2)
        assert (await source.current()).token == answer(0)["hostToken"]
    finally:
        await source.aclose()


@pytest.mark.parametrize(
    "body",
    [
        {
            "__type": "AccessDeniedException",
            "message": "Access denied.",
            "reason": "REMOTE_ACCESS_DISABLED",
        },
        {
            "__type": "AccessDeniedException",
            "message": "Remote Crews are not enabled for this account",
        },
    ],
    ids=["remote-access-disabled", "no-reason"],
)
async def test_remote_access_turned_off_says_so_and_holds_15_minutes(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, body: Dict[str, Any]
) -> None:
    lease.queue(403, body)
    lease.queue(200, answer(0))
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenRetryLater) as later:
            await source.current()
        assert "remote access is turned off for this Crew's account or organization" in str(
            later.value
        )
        assert f'The service said: "{body["message"]}"' in str(later.value)
        assert CREDENTIAL not in str(later.value)
        # Today's access-refusal hold.
        assert len(lease.requests) == 1
        assert await clock.next_sleep() == RETRY_AFTER_MAX_SECONDS == 900.0
        clock.elapse()
        await calls(lease, 2)
        assert (await source.current()).token == answer(0)["hostToken"]
    finally:
        await source.aclose()


async def test_a_refused_credential_stop_names_the_token_type_for_each_kind_of_credential(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock
) -> None:
    lease.queue(401, {"__type": "UnauthorizedException"})
    lease.queue(401, {"__type": "UnauthorizedException"})
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenUnavailable) as stopped:
            await source.current()
        reason = source.stopped_reason
    finally:
        await source.aclose()
    # Today's path: one re-read and retry, then a stop until restart.
    assert len(lease.requests) == 2
    for message in (str(stopped.value), reason):
        assert "credential is current" in message
        assert "a Shared Crew on a crew API key needs API_KEY" in message
        assert "a token from an outside identity provider needs EXTERNAL_IDP" in message
        assert "a Kiro sign-in leaves it empty" in message
        assert CREDENTIAL not in message


@pytest.mark.parametrize("reason", ["RemoteAccessDisabled", "REMOTE_ACCESS_DISABLED"])
async def test_both_spellings_of_remote_access_disabled_resolve_to_one_entry(
    lease: FakeLeaseService, tmp_path: Path, clock: StepClock, reason: str
) -> None:
    lease.queue(403, {"__type": "AccessDeniedException", "message": "Denied.", "reason": reason})
    source = make_source(lease, tmp_path, clock)
    try:
        with pytest.raises(HostTokenRetryLater) as later:
            await source.current()
    finally:
        await source.aclose()
    # The entry's own text, not the no-reason text that also names remote access.
    assert str(later.value).startswith(
        f"the lease service refused this Crew (AccessDeniedException {reason}): "
        "remote access is turned off for this Crew's account or organization"
    )
