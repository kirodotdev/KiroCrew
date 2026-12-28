"""The trusted-front port in ``signed`` mode, and the ``front_verifier`` CPP slot.

``dashboard/trusted_front``. The verifier here is a test double: its credential is
plain text, ``pass/<subject>/<seconds left>``, in a test-only header.
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import json
import sys
import time
import weakref
from types import SimpleNamespace

import pytest
import pytest_asyncio
import trusted_front_helpers
from aiohttp import WSMsgType, web
from aiohttp.test_utils import make_mocked_request
from token_auth_helpers import _session_token, clear_nonces  # noqa: F401 -- autouse fixture
from trusted_front_helpers import (
    OWNER,
    PASS_HEADER,
    PROBE,
    REFUSED,
    STREAM,
    STREAM_HOLD_SECS,
    SUBJECT,
    FakeVerifier,
    front_pass,
    install_verifier,
    refusal,
    serve,
)

from kiro_crew.dashboard import token_auth, trusted_front
from kiro_crew.dashboard.trusted_front import Settings
from kiro_crew.platform import context as platform_context
from kiro_crew.platform.defaults import DefaultFrontVerifier
from kiro_crew.platform.interfaces import VerifiedFront
from kiro_crew.shared_crew.contracts import Provenance
from kiro_crew.testing.wait import async_wait_until

SIGNED = Settings(mode="signed", port=8444, owner_subject=SUBJECT)
#: A verifier that never answers is cut off after this; no assertion reads the time.
VERIFY_CUTOFF_SECS = 0.05
#: The stream cap in the cap test. Only what the stream carried is asserted, so a
#: slow runner closes it later, not wrongly.
SHORT_LIFE_SECS = 0.5
#: A credential's life in the expiry tests: it is in date at admission however slow
#: the runner, and the test says when it expires (the ``expiry`` fixture).
LONG_LIFE_SECS = 600.0
#: The bound on reading a stream to its end. It only names a hang: a stream that is
#: never closed ends by itself, carrying the line the tests assert is absent.
HANG_BOUND_SECS = 60


@pytest.fixture
def verifier(monkeypatch) -> FakeVerifier:
    """The verifier the edition composes, read through ``current_context()``."""
    return install_verifier(monkeypatch)


@pytest_asyncio.fixture
async def signed(verifier):
    async for served in serve(SIGNED):
        yield served


# ── the slot ─────────────────────────────────────────────────────────────────


def test_the_default_verifier_verifies_nothing() -> None:
    default = DefaultFrontVerifier()
    assert default.credential_headers() == ()
    asked = default.verify({PASS_HEADER: "pass/x/1"}, entry="trusted_front_port")
    assert asyncio.run(asked) is None


def test_the_built_context_carries_the_default_verifier() -> None:
    from kiro_crew.platform.bootstrap import build_default_context

    ctx = build_default_context(SimpleNamespace())
    assert isinstance(ctx.front_verifier, DefaultFrontVerifier)
    assert "front_verifier" not in platform_context.RESERVED_SLOTS
    assert platform_context.CONTRACT_VERSION == 1
    assert {f.name for f in dataclasses.fields(ctx)} >= {"front_verifier"}


# ── who is admitted ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owner_the_verifier_names_is_admitted_as_the_owner(signed, verifier) -> None:
    resp = await signed.send(PROBE, front=True, headers=front_pass())
    assert resp.status == 200
    body = await resp.json()
    assert body["user"] == OWNER and body["auth_token"] == "" and body["direct_local"] is False
    assert body["provenance"] == Provenance.TRUSTED_FRONT.value
    assert "Set-Cookie" not in resp.headers
    assert verifier.seen == [{PASS_HEADER: front_pass()[PASS_HEADER]}]


@dataclasses.dataclass(frozen=True)
class _OwnResult:
    """A result type an edition declares itself, with the two fields of the contract."""

    subject: str
    expires_at: float | None


class _TwoMethods:
    """A verifier with ``credential_headers`` and ``verify`` and nothing else."""

    def __init__(self, result) -> None:
        self.result = result

    def credential_headers(self) -> tuple[str, ...]:
        return (PASS_HEADER,)

    async def verify(self, headers, *, entry=""):
        return self.result(subject=headers[PASS_HEADER], expires_at=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [VerifiedFront, _OwnResult], ids=["core", "own"])
async def test_a_verifier_with_the_two_methods_of_the_contract_is_asked(
    monkeypatch, result
) -> None:
    built = SimpleNamespace(front_verifier=_TwoMethods(result))
    monkeypatch.setattr(platform_context, "current_context", lambda: built)
    async for served in serve(SIGNED):
        owner = await served.send(PROBE, front=True, headers={PASS_HEADER: SUBJECT})
        assert owner.status == 200 and (await owner.json())["user"] == OWNER
        other = await served.send(PROBE, front=True, headers={PASS_HEADER: "someone-else"})
        assert await refusal(other) == REFUSED


@pytest.mark.asyncio
async def test_the_credential_headers_reach_no_handler_and_are_handed_alone(
    signed, verifier
) -> None:
    resp = await signed.send(PROBE, front=True, headers={**front_pass(), "X-Other": "1"})
    body = await resp.json()
    assert PASS_HEADER.lower() not in body["headers"]
    assert all(PASS_HEADER.lower() not in seen for seen in signed.headers)
    assert list(verifier.seen[0]) == [PASS_HEADER]


OTHER_HEADER = "X-Other-Pass"


class _OtherHeader(FakeVerifier):
    """Declares a header of its own and reads the subject from it."""

    async def verify(self, headers, *, entry=""):
        self.seen.append(dict(headers))
        return VerifiedFront(subject=headers.get(OTHER_HEADER, ""), expires_at=None)


@pytest.mark.asyncio
async def test_a_verifier_that_declares_another_header_is_handed_that_one_alone(
    monkeypatch,
) -> None:
    other = _OtherHeader(headers=(OTHER_HEADER,))
    built = SimpleNamespace(front_verifier=other)
    monkeypatch.setattr(platform_context, "current_context", lambda: built)
    async for served in serve(SIGNED):
        sent = {OTHER_HEADER: SUBJECT, **front_pass("someone-else")}
        resp = await served.send(PROBE, front=True, headers=sent)
        assert resp.status == 200
        body = await resp.json()
        # The declared header is taken off the request; one that is not declared is
        # no credential here, so it stays and is not handed over.
        assert body["user"] == OWNER and OTHER_HEADER.lower() not in body["headers"]
        assert PASS_HEADER.lower() in body["headers"]
        assert other.seen == [{OTHER_HEADER: SUBJECT}]
        assert await refusal(await served.send(PROBE, front=True, headers=front_pass())) == REFUSED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "behaviour", ["raises", "none", "wrong_type", "empty_subject", "nan", "bool"]
)
async def test_a_plain_header_that_names_the_owner_does_not_help_a_failing_credential(
    signed, verifier, behaviour
) -> None:
    verifier.behaviour = behaviour
    named = {**front_pass(), "X-Forwarded-User": SUBJECT, "X-Remote-User": OWNER}
    assert await refusal(await signed.send(PROBE, front=True, headers=named)) == REFUSED


@pytest.mark.parametrize("name", sorted(trusted_front._RESERVED_HEADERS))
def test_every_header_the_gateway_reads_itself_makes_a_declaration_unusable(name) -> None:
    for declared in ((name,), (name.upper(),), (PASS_HEADER, name)):
        assert trusted_front._declared_headers(FakeVerifier(headers=declared)) is None


@pytest.mark.asyncio
async def test_the_credential_header_on_the_gateway_port_gains_nothing(signed, verifier) -> None:
    resp = await signed.send(PROBE, front=False, headers=front_pass())
    assert resp.status == 403 and resp.headers.get("X-Auth-Required") == "true"
    assert verifier.seen == []


@pytest.mark.asyncio
async def test_no_value_the_front_sent_is_logged(signed, monkeypatch) -> None:
    rows: list[dict] = []
    recorder = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    # Through the facade, which reaches every module that holds the name.
    monkeypatch.setattr(token_auth, "_sel_fn", lambda: recorder)
    await signed.send(PROBE, front=True, headers=front_pass())
    await signed.send(PROBE, front=True, headers=front_pass("someone-else"))
    text = json.dumps(rows)
    assert rows and "pass/" not in text and SUBJECT not in text and "someone-else" not in text


# ── every failure refuses ────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "behaviour",
    [
        "headers_raise",
        "raises",
        "none",
        "wrong_type",
        "no_subject_field",
        "no_expiry_field",
        "bytes_subject",
        "empty_subject",
        "nan",
        "bool",
    ],
)
async def test_a_verifier_that_does_not_name_the_owner_refuses(signed, verifier, behaviour) -> None:
    verifier.behaviour = behaviour
    assert await refusal(await signed.send(PROBE, front=True, headers=front_pass())) == REFUSED


@pytest.mark.asyncio
async def test_a_verifier_that_does_not_answer_in_time_refuses(
    signed, verifier, monkeypatch
) -> None:
    cutoff = VERIFY_CUTOFF_SECS
    monkeypatch.setattr(trusted_front, "VERIFY_TIMEOUT_SECS", cutoff)  # flake-ok: never answers
    verifier.behaviour = "slow"
    assert await refusal(await signed.send(PROBE, front=True, headers=front_pass())) == REFUSED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credential",
    [
        {},
        front_pass("someone-else"),
        front_pass(SUBJECT.upper()),
        front_pass(SUBJECT[:-1]),
        front_pass(left=-1),
        {PASS_HEADER: "fail/front-subject-0001/600"},
    ],
    ids=["missing", "other-subject", "case", "prefix", "expired", "not-a-pass"],
)
async def test_a_credential_that_does_not_name_the_owner_refuses(signed, credential) -> None:
    assert await refusal(await signed.send(PROBE, front=True, headers=credential)) == REFUSED


@pytest.mark.asyncio
async def test_a_credential_header_sent_twice_refuses(signed, verifier) -> None:
    value = front_pass()[PASS_HEADER]
    headers = [(PASS_HEADER, value), (PASS_HEADER, value)]
    assert await refusal(await signed.send(PROBE, front=True, headers=headers)) == REFUSED
    assert verifier.seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "declared",
    [
        (),
        ("Host",),
        ("Origin",),
        ("Cookie",),
        ("X-Internal-Secret",),
        ("Sec-WebSocket-Key",),
        ("a b",),
    ],
    ids=["none", "host", "origin", "cookie", "local-secret", "websocket", "not-a-name"],
)
async def test_a_declaration_the_core_cannot_use_refuses(signed, verifier, declared) -> None:
    verifier.headers = declared
    assert await refusal(await signed.send(PROBE, front=True, headers=front_pass())) == REFUSED
    assert verifier.seen == []


@pytest.mark.parametrize("name", ["Expect", "EXPECT", "X-Forwarded-Proto", "Host"])
def test_a_declared_header_the_core_reads_makes_the_declaration_unusable(name) -> None:
    """Asked of the declaration alone: the server answers an ``Expect`` request
    itself, before any layer."""
    assert trusted_front._declared_headers(FakeVerifier(headers=(name,))) is None
    assert trusted_front._declared_headers(FakeVerifier(headers=("X-Other-Pass",))) == (
        "X-Other-Pass",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["X-Forwarded-Proto", "X-Forwarded-Host"])
async def test_a_verifier_that_declares_a_forwarding_header_the_core_reads_is_never_asked(
    signed, verifier, name
) -> None:
    """The credential is sent in the declared header itself, so only the declaration
    stands between the request and the verifier."""
    verifier.headers = (name,)
    resp = await signed.send(PROBE, front=True, headers={name: f"pass/{SUBJECT}/600.0"})
    assert await refusal(resp) == REFUSED
    assert verifier.seen == []
    # A header the core does not read is handed to the verifier.
    verifier.headers = ("X-Other-Pass",)
    await signed.send(PROBE, front=True, headers={"X-Other-Pass": f"pass/{SUBJECT}/600.0"})
    assert verifier.seen == [{"X-Other-Pass": f"pass/{SUBJECT}/600.0"}]


@pytest.mark.asyncio
async def test_with_no_owner_subject_even_an_empty_verified_subject_refuses(verifier) -> None:
    verifier.behaviour = "empty_subject"
    async for served in serve(Settings(mode="signed", port=8444)):
        resp = await served.send(PROBE, front=True, headers=front_pass(""))
        assert await refusal(resp) == REFUSED
        assert verifier.seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "built",
    [
        SimpleNamespace(front_verifier=DefaultFrontVerifier()),
        SimpleNamespace(front_verifier=None),
        SimpleNamespace(),
    ],
    ids=["public-default", "no-verifier", "no-slot"],
)
async def test_without_an_edition_verifier_signed_mode_admits_no_caller(monkeypatch, built) -> None:
    monkeypatch.setattr(platform_context, "current_context", lambda: built)
    async for served in serve(SIGNED):
        assert await refusal(await served.send(PROBE, front=True, headers=front_pass())) == REFUSED


# ── an open response ends with its credential ────────────────────────────────


async def _read_until_closed(resp) -> bytes:
    received = b""
    try:
        async for chunk in resp.content.iter_any():
            received += chunk
    except (ConnectionError, asyncio.IncompleteReadError, Exception):  # noqa: BLE001
        pass
    return received


class _Expiry:
    """The moment a credential expires, in the test's hands."""

    def __init__(self) -> None:
        self._expired = asyncio.Event()
        #: Each deadline a watcher was started for.
        self.deadlines: list[float] = []

    async def until(self, deadline: float) -> None:
        self.deadlines.append(deadline)
        await self._expired.wait()

    def now(self) -> None:
        self._expired.set()


@pytest.fixture
def expiry(monkeypatch) -> _Expiry:
    """The watcher waits for the test and not for the clock, so no test depends on
    how long admission took."""
    held = _Expiry()
    monkeypatch.setattr(trusted_front, "_until", held.until)
    return held


@pytest.mark.asyncio
async def test_an_event_stream_is_closed_when_its_credential_expires(signed, expiry) -> None:
    before = time.time()
    resp = await signed.send(STREAM, front=True, headers=front_pass(left=LONG_LIFE_SECS))
    after = time.time()
    assert resp.status == 200
    assert (await resp.content.readany()).startswith(b"data: open")
    # The watcher was started for the credential's own expiry.
    assert len(expiry.deadlines) == 1
    assert before + LONG_LIFE_SECS <= expiry.deadlines[0] <= after + LONG_LIFE_SECS
    expiry.now()
    rest = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
    assert b"still-open" not in rest


LATE = "/api/late"


async def _late_body(request: web.Request) -> web.Response:
    """A body aiohttp sends once the handler and every layer have returned, the way
    it sends the file of a ``web.FileResponse``."""

    async def _chunks():
        yield b"first"
        await asyncio.sleep(STREAM_HOLD_SECS)
        yield b"late"

    return web.Response(body=_chunks())


@pytest.mark.asyncio
async def test_a_body_sent_after_the_handler_returned_ends_with_its_credential(
    verifier, expiry
) -> None:
    async for served in serve(SIGNED, routes=[("GET", LATE, _late_body)]):
        resp = await served.send(LATE, front=True, headers=front_pass(left=LONG_LIFE_SECS))
        assert resp.status == 200
        assert (await resp.content.readany()).startswith(b"first")
        expiry.now()
        rest = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
        assert b"late" not in rest


FLOOD = "/api/flood"
#: More than the socket buffers between the two ends hold, so most of the body waits
#: in the server's transport while the client is not reading.
FLOOD_BYTES = 64 * 1024 * 1024
#: The tests that need a real transport to hold part of such a body. The same rule
#: is tested on every system with a transport that says what it holds (``_Held``).
_NEEDS_HELD_BYTES = pytest.mark.skipif(
    sys.platform == "win32",
    reason="after a 64 MB write to a client that is not reading, the transport on Windows "
    "reports 0 held bytes, so the state this test needs cannot be set up there",
)


def _flood(transports: list):
    async def _handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse()
        await resp.prepare(request)
        transports.append(request.transport)
        await resp.write(b"x" * FLOOD_BYTES)
        return resp

    return _handler


@_NEEDS_HELD_BYTES
@pytest.mark.asyncio
async def test_bytes_still_queued_at_the_expiry_are_not_sent(verifier, expiry) -> None:
    """A slow reader: what the server had not yet handed to the socket when the
    credential expired is discarded with the connection."""
    transports: list = []
    async for served in serve(SIGNED, routes=[("GET", FLOOD, _flood(transports))]):
        resp = await served.send(FLOOD, front=True, headers=front_pass(left=LONG_LIFE_SECS))
        assert resp.status == 200
        # The client has read the headers only, so the body queues on the server.
        await async_wait_until(
            lambda: bool(transports) and transports[0].get_write_buffer_size() > 0
        )
        expiry.now()
        received = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
        assert len(received) < FLOOD_BYTES


@pytest.mark.asyncio
async def test_with_no_expiry_the_stream_is_closed_at_the_cap(signed, monkeypatch) -> None:
    cap = SHORT_LIFE_SECS
    monkeypatch.setattr(trusted_front, "STREAM_CAP_SECS", cap)  # flake-ok: no time asserted
    resp = await signed.send(STREAM, front=True, headers=front_pass(left=None))
    assert resp.status == 200
    received = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
    assert b"still-open" not in received


@pytest.mark.asyncio
async def test_a_short_answer_leaves_no_closer_running(signed) -> None:
    before = {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}
    resp = await signed.send(PROBE, front=True, headers=front_pass())
    assert resp.status == 200
    await resp.read()

    def _closers() -> list:
        after = {t for t in asyncio.all_tasks() if not t.done()} - before
        return [
            t for t in after if getattr(t.get_coro(), "__qualname__", "").startswith("_close_at.")
        ]

    # The server ends the request's task just after the client has the answer.
    for _ in range(1000):
        if not _closers():
            break
        await asyncio.sleep(0)
    assert _closers() == []


# ── what the verifier is told, and may tell ──────────────────────────────────


@pytest.mark.asyncio
async def test_the_port_tells_the_verifier_which_entry_asks(signed, verifier) -> None:
    from kiro_crew.platform.interfaces import FRONT_ENTRY_TRUSTED_FRONT_PORT

    assert FRONT_ENTRY_TRUSTED_FRONT_PORT == "trusted_front_port"
    resp = await signed.send(PROBE, front=True, headers=front_pass())
    assert resp.status == 200
    assert verifier.entries == [FRONT_ENTRY_TRUSTED_FRONT_PORT]


@pytest.mark.asyncio
async def test_a_verified_front_may_say_when_its_credential_was_issued(signed, verifier) -> None:
    assert VerifiedFront(subject=SUBJECT, expires_at=None).issued_at is None
    verifier.behaviour = "issued"
    resp = await signed.send(PROBE, front=True, headers=front_pass())
    assert resp.status == 200 and (await resp.json())["user"] == OWNER


@pytest.mark.parametrize(
    "name",
    ["User-Agent", "X-Request-Id", "X-Session-Key", "X-Session-Token", "X-Kiro-Relay-User"],
)
def test_a_declared_header_read_outside_the_port_makes_the_declaration_unusable(name) -> None:
    """A layer outside the port's own, or the access log, reads these off the request
    as it arrived, and the relay-header layer removes the last before the port sees
    it. A credential travels in none of them."""
    for declared in ((name,), (PASS_HEADER, name.lower())):
        assert trusted_front._declared_headers(FakeVerifier(headers=declared)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("behaviour", ["late_owner", "stalls_in_cleanup"])
async def test_a_verifier_that_answers_or_cleans_up_after_the_cutoff_refuses(
    signed, verifier, monkeypatch, behaviour
) -> None:
    cutoff = VERIFY_CUTOFF_SECS
    monkeypatch.setattr(trusted_front, "VERIFY_TIMEOUT_SECS", cutoff)  # flake-ok: never in time
    verifier.behaviour = behaviour
    try:
        asked = signed.send(PROBE, front=True, headers=front_pass())
        resp = await asyncio.wait_for(asked, timeout=HANG_BOUND_SECS)
        assert await refusal(resp) == REFUSED
    finally:
        verifier.release.set()


@pytest.mark.asyncio
async def test_an_expiry_beyond_what_a_float_holds_refuses(signed, verifier) -> None:
    verifier.behaviour = "beyond_float"
    assert await refusal(await signed.send(PROBE, front=True, headers=front_pass())) == REFUSED


# ── the credential's end, at the dispatch and after the handler ──────────────


@pytest.mark.asyncio
async def test_a_credential_that_ends_before_its_handler_starts_refuses(
    verifier, monkeypatch, manual_clock
) -> None:
    # One clock for the port and for the test verifier, which states the expiry.
    manual_clock.install(monkeypatch, trusted_front)
    manual_clock.install(monkeypatch, trusted_front_helpers)
    request = make_mocked_request("GET", PROBE)
    request[trusted_front._CREDENTIAL_KEY] = {PASS_HEADER: (front_pass(left=5)[PASS_HEADER],)}
    rows, ran = [], []

    async def _publish(_request) -> None:
        manual_clock.advance(10)

    async def _handler(_request) -> web.Response:
        ran.append(True)
        return web.Response()

    resp = await trusted_front.admit(
        request,
        _handler,
        ref=trusted_front.GateRef(settings=SIGNED),
        log_auth=lambda _request, _user, outcome, _detail: rows.append(outcome),
        publish=_publish,
    )
    assert resp.status == 403 and json.loads(resp.body)["code"] == "trusted_front_refused"
    # One row for the one request: no grant is written for what was then refused.
    assert ran == [] and rows == ["denied"]


@pytest.mark.asyncio
async def test_the_wait_for_the_expiry_reads_the_wall_clock_in_steps(
    monkeypatch, manual_clock
) -> None:
    """A host that was suspended, or a clock set forward: the wall clock is past the
    expiry while the event loop's own clock has hardly moved."""
    manual_clock.install(monkeypatch, trusted_front)
    slept: list[float] = []

    async def _sleep(seconds: float) -> None:
        slept.append(seconds)
        manual_clock.advance(4000.0)

    # The module's own binding: every other caller keeps the real asyncio.sleep.
    monkeypatch.setattr(
        trusted_front, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": _sleep})
    )
    await trusted_front._until(manual_clock.time() + 600.0)
    # One short step, then the wall clock is read again: never one sleep to the end.
    assert len(slept) == 1 and 0 < slept[0] < 600.0


TAIL = "/api/tail"


def _tail(transports: list, tasks: list):
    """A body the handler hands to the transport whole and returns: the request's
    task ends while a slow reader has most of it still to take."""

    async def _handler(request: web.Request) -> web.StreamResponse:
        request.transport.set_write_buffer_limits(high=2 * FLOOD_BYTES)
        resp = web.StreamResponse()
        await resp.prepare(request)
        transports.append(request.transport)
        tasks.append(asyncio.current_task())
        await resp.write(b"x" * FLOOD_BYTES)
        return resp

    return _handler


@_NEEDS_HELD_BYTES
@pytest.mark.asyncio
async def test_bytes_queued_when_the_handler_returned_are_not_sent_after_the_expiry(
    verifier, expiry
) -> None:
    transports: list = []
    tasks: list = []
    async for served in serve(SIGNED, routes=[("GET", TAIL, _tail(transports, tasks))]):
        resp = await served.send(TAIL, front=True, headers=front_pass(left=LONG_LIFE_SECS))
        assert resp.status == 200
        await async_wait_until(lambda: bool(tasks) and tasks[0].done())
        assert transports[0].get_write_buffer_size() > 0
        expiry.now()
        received = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
        assert len(received) < FLOOD_BYTES


CLOSING = "/api/closing"


def _closing_tail(transports: list, tasks: list):
    """As :func:`_tail`, on a response that closes its connection: the transport is
    closed gracefully once the handler returned, and keeps sending what it holds."""

    async def _handler(request: web.Request) -> web.StreamResponse:
        request.transport.set_write_buffer_limits(high=2 * FLOOD_BYTES)
        resp = web.StreamResponse()
        resp.force_close()
        await resp.prepare(request)
        transports.append(request.transport)
        tasks.append(asyncio.current_task())
        await resp.write(b"x" * FLOOD_BYTES)
        return resp

    return _handler


@_NEEDS_HELD_BYTES
@pytest.mark.asyncio
async def test_bytes_held_by_a_closing_connection_are_not_sent_after_the_expiry(
    verifier, expiry
) -> None:
    transports: list = []
    tasks: list = []
    route = ("GET", CLOSING, _closing_tail(transports, tasks))
    async for served in serve(SIGNED, routes=[route]):
        resp = await served.send(CLOSING, front=True, headers=front_pass(left=LONG_LIFE_SECS))
        assert resp.status == 200
        await async_wait_until(lambda: bool(tasks) and tasks[0].done())
        await async_wait_until(lambda: transports[0].is_closing())
        assert transports[0].get_write_buffer_size() > 0
        expiry.now()
        received = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
        assert len(received) < FLOOD_BYTES


# ── the watcher, on a transport that says what it holds ──────────────────────


class _Held:
    """A transport that reports the bytes it still holds. No socket, so the same on
    every system."""

    def __init__(self, held: int, *, closing: bool = False) -> None:
        self.held, self.closing, self.aborted = held, closing, False

    def get_extra_info(self, _name: str, default=None):
        return default

    def is_closing(self) -> bool:
        return self.closing

    def get_write_buffer_size(self) -> int:
        return self.held

    def abort(self) -> None:
        self.aborted, self.held = True, 0


async def _answered(_request: web.Request) -> web.Response:
    return web.Response()


def _begin(transport: _Held, deadline: float, handler=_answered) -> asyncio.Future:
    """One admitted request on *transport*, in a task of its own, as each is served."""
    request = make_mocked_request("GET", PROBE, transport=transport)
    return asyncio.ensure_future(trusted_front._close_at(request, handler, deadline))


async def _serve(transport: _Held, deadline: float) -> None:
    """A whole request on *transport*: its task has ended and said so, and what
    keeps its watcher for a transport that still holds bytes has taken its first
    look at the transport."""
    await _begin(transport, deadline)
    for _ in range(3):
        await asyncio.sleep(0)


@pytest_asyncio.fixture
async def retiring():
    """Ends the watchers a test left waiting on a transport that still holds bytes."""
    yield
    for task in list(trusted_front._RETIRING):
        task.cancel()
    await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("closing", [False, True], ids=["open", "closing"])
async def test_bytes_the_transport_still_holds_at_the_expiry_are_dropped(
    expiry, retiring, closing
) -> None:
    """The request's task has ended; the transport, open or being closed gracefully,
    still holds the response for a slow reader."""
    held = _Held(4096, closing=closing)
    await _serve(held, time.time() + LONG_LIFE_SECS)
    assert not held.aborted
    expiry.now()
    await async_wait_until(lambda: held.aborted)


@pytest.mark.asyncio
async def test_a_transport_that_holds_nothing_is_left_alone_at_the_expiry(expiry, retiring) -> None:
    held = _Held(0)
    await _serve(held, time.time() + LONG_LIFE_SECS)
    expiry.now()
    for _ in range(5):
        await asyncio.sleep(0)
    assert not held.aborted


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["answered", "expired"])
async def test_a_connection_is_not_kept_once_its_watcher_is_done(expiry, retiring, ended) -> None:
    """The watcher of the last response on a connection is done: it was ended when the
    response had left, or it ran to the expiry. Nothing then holds the transport."""
    kept = [_Held(0 if ended == "answered" else 4096)]  # the test's one hold on it
    gone = weakref.ref(kept[0])
    await _serve(kept[0], time.time() + LONG_LIFE_SECS)
    if ended == "expired":
        expiry.now()
        await async_wait_until(lambda: kept[0].aborted)
        # What kept the watcher ends at its next look; ended here, not waited for.
        for keeper in list(trusted_front._RETIRING):
            keeper.cancel()
            del keeper  # else the name keeps the last one, and so the transport
    for _ in range(3):
        await asyncio.sleep(0)
    listed = kept[0] in trusted_front._ARMED
    kept.clear()
    gc.collect()
    assert gone() is None
    assert not listed


@pytest.mark.asyncio
async def test_a_credential_with_no_expiry_that_outlives_the_cap_before_its_handler_starts_refuses(
    verifier, monkeypatch
) -> None:
    """The host was suspended for longer than the cap between the verifier's answer and
    the handler: the cap counts from the answer."""
    counted = [50.0]
    monkeypatch.setattr(
        trusted_front, "platform_compat", SimpleNamespace(deadline_now=lambda: counted[0])
    )
    request = make_mocked_request("GET", PROBE)
    request[trusted_front._CREDENTIAL_KEY] = {PASS_HEADER: (front_pass(left=None)[PASS_HEADER],)}
    rows, ran = [], []

    async def _publish(_request) -> None:
        counted[0] += trusted_front.STREAM_CAP_SECS + 1

    async def _handler(_request) -> web.Response:
        ran.append(True)
        return web.Response()

    resp = await trusted_front.admit(
        request,
        _handler,
        ref=trusted_front.GateRef(settings=SIGNED),
        log_auth=lambda _request, _user, outcome, _detail: rows.append(outcome),
        publish=_publish,
    )
    assert resp.status == 403 and json.loads(resp.body)["code"] == "trusted_front_refused"
    assert ran == [] and rows == ["denied"]


@pytest.fixture
def two_expiries(monkeypatch) -> dict[float, asyncio.Event]:
    """Two deadlines, each ended by the test on its own."""
    ends = {1.0: asyncio.Event(), 2.0: asyncio.Event()}

    async def _until(deadline: float) -> None:
        await ends[deadline].wait()

    monkeypatch.setattr(trusted_front, "_until", _until)
    return ends


async def _stays_open(_request: web.Request) -> web.Response:
    await asyncio.Event().wait()
    return web.Response()


@pytest.mark.asyncio
async def test_an_earlier_expiry_does_not_end_the_next_request_on_the_connection(
    two_expiries, retiring
) -> None:
    """The reader took the rest of the first response, and the next request, verified
    on its own, started before the first watcher looked at the transport again."""
    held = _Held(4096)
    await _serve(held, 1.0)
    held.held = 0
    second = _begin(held, 2.0, _stays_open)
    await asyncio.sleep(0)
    two_expiries[1.0].set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert not held.aborted
    two_expiries[2.0].set()
    await async_wait_until(lambda: held.aborted)
    second.cancel()


@pytest.mark.asyncio
async def test_an_earlier_response_still_held_ends_at_its_own_expiry(
    two_expiries, retiring
) -> None:
    """The next request started while the transport still held the first response."""
    held = _Held(4096)
    await _serve(held, 1.0)
    second = _begin(held, 2.0, _stays_open)
    await asyncio.sleep(0)
    two_expiries[1.0].set()
    await async_wait_until(lambda: held.aborted)
    second.cancel()


@pytest.mark.asyncio
async def test_the_cap_for_no_expiry_does_not_move_with_the_system_time(
    verifier, monkeypatch
) -> None:
    """The system time is set back ten minutes while the response is open."""
    wall, counted, slept = [1000.0], [50.0], []

    async def _sleep(seconds: float) -> None:
        slept.append(seconds)
        counted[0] += seconds
        wall[0] += seconds - (600.0 if len(slept) == 1 else 0.0)
        await asyncio.sleep(0)

    # The module's own bindings: every other caller keeps the real clocks and sleep.
    monkeypatch.setattr(
        trusted_front, "time", SimpleNamespace(**{**vars(time), "time": lambda: wall[0]})
    )
    monkeypatch.setattr(
        trusted_front, "platform_compat", SimpleNamespace(deadline_now=lambda: counted[0])
    )
    monkeypatch.setattr(
        trusted_front, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": _sleep})
    )
    held = _Held(0)
    request = make_mocked_request("GET", PROBE, transport=held)
    request[trusted_front._CREDENTIAL_KEY] = {PASS_HEADER: (front_pass(left=None)[PASS_HEADER],)}

    async def _open(_request) -> web.Response:
        await async_wait_until(lambda: held.aborted)
        return web.Response()

    async def _publish(_request) -> None:
        return None

    await trusted_front.admit(
        request,
        _open,
        ref=trusted_front.GateRef(settings=SIGNED),
        log_auth=lambda *_row: None,
        publish=_publish,
    )
    assert sum(slept) == pytest.approx(trusted_front.STREAM_CAP_SECS)


@pytest.mark.asyncio
async def test_the_cap_for_no_expiry_counts_from_when_the_credential_was_verified(
    verifier, monkeypatch
) -> None:
    """Ten minutes pass between the verifier's answer and the handler: the response
    is open for what is left of the cap, not for a whole cap again."""
    counted, slept = [50.0], []

    async def _sleep(seconds: float) -> None:
        slept.append(seconds)
        counted[0] += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(
        trusted_front, "platform_compat", SimpleNamespace(deadline_now=lambda: counted[0])
    )
    monkeypatch.setattr(
        trusted_front, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": _sleep})
    )
    held = _Held(0)
    request = make_mocked_request("GET", PROBE, transport=held)
    request[trusted_front._CREDENTIAL_KEY] = {PASS_HEADER: (front_pass(left=None)[PASS_HEADER],)}

    async def _open(_request) -> web.Response:
        await async_wait_until(lambda: held.aborted)
        return web.Response()

    async def _publish(_request) -> None:
        counted[0] += 600.0

    await trusted_front.admit(
        request,
        _open,
        ref=trusted_front.GateRef(settings=SIGNED),
        log_auth=lambda *_row: None,
        publish=_publish,
    )
    assert sum(slept) == pytest.approx(trusted_front.STREAM_CAP_SECS - 600.0)


# ── the page's socket is told why it ends ────────────────────────────────────


async def _open_socket(request: web.Request) -> web.StreamResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    async for _message in ws:
        pass
    return ws


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "told"), [("/api/ws", True), ("/api/terminal/ws", False)], ids=["page", "other"]
)
async def test_the_pages_socket_is_closed_with_4401_when_its_credential_expires(
    verifier, expiry, path, told
) -> None:
    async for served in serve(SIGNED, routes=[("GET", path, _open_socket)]):
        ws = await served.client.session.ws_connect(
            served.url(path, front=True), headers=front_pass(left=LONG_LIFE_SECS)
        )
        try:
            expiry.now()
            ended = await asyncio.wait_for(ws.receive(), timeout=HANG_BOUND_SECS)
            assert ended.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR)
            assert (ws.close_code == 4401) is told
        finally:
            await ws.close()
