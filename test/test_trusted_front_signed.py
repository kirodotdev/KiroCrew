"""The trusted-front port in ``signed`` mode, and the ``front_verifier`` CPP slot.

``dashboard/trusted_front``. The verifier here is a test double: its credential is
plain text, ``pass/<subject>/<seconds left>``, in a test-only header.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio
from aiohttp import web
from token_auth_helpers import _session_token, clear_nonces  # noqa: F401 -- autouse fixture
from trusted_front_helpers import OWNER, PROBE, STREAM, STREAM_HOLD_SECS, refusal, serve

from kiro_crew.dashboard import token_auth, trusted_front
from kiro_crew.dashboard.trusted_front import DEFAULT_SUBJECT_HEADER, Settings
from kiro_crew.platform import context as platform_context
from kiro_crew.platform.defaults import DefaultFrontVerifier
from kiro_crew.platform.interfaces import VerifiedFront
from kiro_crew.shared_crew.contracts import Provenance

SUBJECT = "front-subject-0001"
PASS_HEADER = "X-Test-Pass"
SIGNED = Settings(mode="signed", port=8444, owner_subject=SUBJECT)
REFUSED = (403, "trusted_front_refused")
#: A verifier that never answers is cut off after this; no assertion reads the time.
VERIFY_CUTOFF_SECS = 0.05
#: A credential's life in the expiry tests. Only what the stream carried is asserted,
#: so a slow runner closes it later, not wrongly.
SHORT_LIFE_SECS = 0.5
#: The bound on reading a stream to its end. It only names a hang: a stream that is
#: never closed ends by itself, carrying the line the tests assert is absent.
HANG_BOUND_SECS = 60


def _pass(subject: str = SUBJECT, left: float | None = 600.0) -> dict[str, str]:
    return {PASS_HEADER: f"pass/{subject}/{'' if left is None else left}"}


class FakeVerifier:
    """Reads ``pass/<subject>/<seconds left>``; *behaviour* forces a failure."""

    def __init__(self, behaviour: str = "", headers: tuple[str, ...] = (PASS_HEADER,)) -> None:
        self.behaviour = behaviour
        self.headers = headers
        self.seen: list[dict[str, str]] = []

    def credential_headers(self) -> tuple[str, ...]:
        if self.behaviour == "headers_raise":
            raise RuntimeError("cannot tell")
        return self.headers

    async def verify(self, headers):
        self.seen.append(dict(headers))
        if self.behaviour == "raises":
            raise ValueError("bad credential")
        if self.behaviour == "slow":
            await asyncio.Event().wait()
        if self.behaviour == "none":
            return None
        if self.behaviour == "wrong_type":
            return {"subject": SUBJECT, "expires_at": None}
        if self.behaviour == "no_subject_field":
            return SimpleNamespace(expires_at=None)
        if self.behaviour == "no_expiry_field":
            return SimpleNamespace(subject=SUBJECT)
        if self.behaviour == "bytes_subject":
            return VerifiedFront(subject=SUBJECT.encode(), expires_at=None)
        kind, _, rest = headers.get(PASS_HEADER, "").partition("/")
        if kind != "pass":
            return None
        subject, _, left = rest.rpartition("/")
        if self.behaviour == "empty_subject":
            subject = ""
        if self.behaviour == "nan":
            return VerifiedFront(subject=subject, expires_at=math.nan)
        if self.behaviour == "bool":
            return VerifiedFront(subject=subject, expires_at=True)
        return VerifiedFront(
            subject=subject, expires_at=time.time() + float(left) if left else None
        )


@pytest.fixture
def verifier(monkeypatch) -> FakeVerifier:
    """The verifier the edition composes, read through ``current_context()``."""
    fake = FakeVerifier()
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(front_verifier=fake)
    )
    return fake


@pytest_asyncio.fixture
async def signed(verifier):
    async for served in serve(SIGNED):
        yield served


# ── the slot ─────────────────────────────────────────────────────────────────


def test_the_default_verifier_verifies_nothing() -> None:
    default = DefaultFrontVerifier()
    assert default.credential_headers() == ()
    assert asyncio.run(default.verify({PASS_HEADER: "pass/x/1"})) is None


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
    resp = await signed.send(PROBE, front=True, headers=_pass())
    assert resp.status == 200
    body = await resp.json()
    assert body["user"] == OWNER and body["auth_token"] == "" and body["direct_local"] is False
    assert body["provenance"] == Provenance.TRUSTED_FRONT.value
    assert "Set-Cookie" not in resp.headers
    assert verifier.seen == [{PASS_HEADER: _pass()[PASS_HEADER]}]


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

    async def verify(self, headers):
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
    resp = await signed.send(
        PROBE, front=True, headers={**_pass(), DEFAULT_SUBJECT_HEADER: SUBJECT, "X-Other": "1"}
    )
    body = await resp.json()
    assert PASS_HEADER.lower() not in body["headers"]
    assert DEFAULT_SUBJECT_HEADER.lower() not in body["headers"]
    assert all(PASS_HEADER.lower() not in seen for seen in signed.headers)
    assert list(verifier.seen[0]) == [PASS_HEADER]


@pytest.mark.asyncio
async def test_the_credential_header_on_the_gateway_port_gains_nothing(signed, verifier) -> None:
    resp = await signed.send(PROBE, front=False, headers=_pass())
    assert resp.status == 403 and resp.headers.get("X-Auth-Required") == "true"
    assert verifier.seen == []


@pytest.mark.asyncio
async def test_no_value_the_front_sent_is_logged(signed, monkeypatch) -> None:
    rows: list[dict] = []
    recorder = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    # Through the facade, which reaches every module that holds the name.
    monkeypatch.setattr(token_auth, "_sel_fn", lambda: recorder)
    await signed.send(PROBE, front=True, headers=_pass())
    await signed.send(PROBE, front=True, headers=_pass("someone-else"))
    text = json.dumps(rows)
    assert rows and "pass/" not in text and SUBJECT not in text and "someone-else" not in text


# ── every failure refuses, and none falls back to the header ─────────────────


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
    headers = {**_pass(), DEFAULT_SUBJECT_HEADER: SUBJECT}
    assert await refusal(await signed.send(PROBE, front=True, headers=headers)) == REFUSED


@pytest.mark.asyncio
async def test_a_verifier_that_does_not_answer_in_time_refuses(
    signed, verifier, monkeypatch
) -> None:
    cutoff = VERIFY_CUTOFF_SECS
    monkeypatch.setattr(trusted_front, "VERIFY_TIMEOUT_SECS", cutoff)  # flake-ok: never answers
    verifier.behaviour = "slow"
    headers = {**_pass(), DEFAULT_SUBJECT_HEADER: SUBJECT}
    assert await refusal(await signed.send(PROBE, front=True, headers=headers)) == REFUSED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credential",
    [
        {},
        _pass("someone-else"),
        _pass(SUBJECT.upper()),
        _pass(SUBJECT[:-1]),
        _pass(left=-1),
        {PASS_HEADER: "fail/front-subject-0001/600"},
    ],
    ids=["missing", "other-subject", "case", "prefix", "expired", "not-a-pass"],
)
async def test_a_credential_that_does_not_name_the_owner_refuses(signed, credential) -> None:
    headers = {**credential, DEFAULT_SUBJECT_HEADER: SUBJECT}
    assert await refusal(await signed.send(PROBE, front=True, headers=headers)) == REFUSED


@pytest.mark.asyncio
async def test_a_credential_header_sent_twice_refuses(signed, verifier) -> None:
    value = _pass()[PASS_HEADER]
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
    headers = {**_pass(), DEFAULT_SUBJECT_HEADER: SUBJECT}
    assert await refusal(await signed.send(PROBE, front=True, headers=headers)) == REFUSED
    assert verifier.seen == []


@pytest.mark.asyncio
async def test_with_no_owner_subject_even_an_empty_verified_subject_refuses(verifier) -> None:
    verifier.behaviour = "empty_subject"
    async for served in serve(Settings(mode="signed", port=8444)):
        resp = await served.send(PROBE, front=True, headers=_pass(""))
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
        headers = {**_pass(), DEFAULT_SUBJECT_HEADER: SUBJECT}
        assert await refusal(await served.send(PROBE, front=True, headers=headers)) == REFUSED


@pytest.mark.asyncio
async def test_header_mode_never_asks_the_verifier(verifier) -> None:
    header = Settings(mode="header", port=8444, owner_subject=SUBJECT)
    async for served in serve(header):
        resp = await served.send(PROBE, front=True, headers=_pass())
        assert await refusal(resp) == REFUSED
        assert verifier.seen == []
        # Not declared in header mode, so it is not taken off the request.
        resp = await served.send(
            PROBE, front=True, headers={**_pass(), DEFAULT_SUBJECT_HEADER: SUBJECT}
        )
        assert PASS_HEADER.lower() in (await resp.json())["headers"]


# ── an open response ends with its credential ────────────────────────────────


async def _read_until_closed(resp) -> bytes:
    received = b""
    try:
        async for chunk in resp.content.iter_any():
            received += chunk
    except (ConnectionError, asyncio.IncompleteReadError, Exception):  # noqa: BLE001
        pass
    return received


@pytest.mark.asyncio
async def test_an_event_stream_is_closed_when_its_credential_expires(signed) -> None:
    resp = await signed.send(STREAM, front=True, headers=_pass(left=SHORT_LIFE_SECS))
    assert resp.status == 200
    received = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
    assert received.startswith(b"data: open") and b"still-open" not in received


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
async def test_a_body_sent_after_the_handler_returned_ends_with_its_credential(verifier) -> None:
    async for served in serve(SIGNED, routes=[("GET", LATE, _late_body)]):
        resp = await served.send(LATE, front=True, headers=_pass(left=SHORT_LIFE_SECS))
        assert resp.status == 200
        received = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
        assert received.startswith(b"first") and b"late" not in received


@pytest.mark.asyncio
async def test_with_no_expiry_the_stream_is_closed_at_the_cap(signed, monkeypatch) -> None:
    cap = SHORT_LIFE_SECS
    monkeypatch.setattr(trusted_front, "STREAM_CAP_SECS", cap)  # flake-ok: no time asserted
    resp = await signed.send(STREAM, front=True, headers=_pass(left=None))
    assert resp.status == 200
    received = await asyncio.wait_for(_read_until_closed(resp), timeout=HANG_BOUND_SECS)
    assert b"still-open" not in received


@pytest.mark.asyncio
async def test_a_short_answer_leaves_no_closer_running(signed) -> None:
    before = {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}
    resp = await signed.send(PROBE, front=True, headers=_pass())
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
