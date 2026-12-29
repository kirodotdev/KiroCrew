"""A segment seal waits out a long Telegram 429; a streaming edit does not.

``_api_request`` caps its one 429 wait at 5 s so a streaming bubble never stalls
behind flood control. A seal is the last chance to deliver its part of the answer,
so its edit and send calls raise that cap to ``retry_after`` itself, up to 30 s.

No network: the client runs against a fake session and ``asyncio.sleep`` is a
recorder, so the asserted value is the delay the client asked for.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeClient

import kiro_crew.telegram.client as client_mod
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES


class _Resp:
    def __init__(self, body: dict) -> None:
        self._body = body
        self.status = 200

    async def __aenter__(self) -> "_Resp":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def json(self, content_type: Any = None) -> Any:
        return self._body


class _Session:
    def __init__(self, bodies: list[dict]) -> None:
        self._bodies = list(bodies)
        self.closed = False
        self.calls = 0

    def post(self, url: str, **kwargs: Any) -> _Resp:
        self.calls += 1
        return _Resp(self._bodies.pop(0))


def _limited(seconds: float) -> dict:
    return {"ok": False, "error_code": 429, "parameters": {"retry_after": seconds}}


def _client(monkeypatch: pytest.MonkeyPatch, bodies: list[dict]) -> tuple[Any, _Session, list]:
    monkeypatch.delenv("TELEGRAM_API_BASE_URL", raising=False)
    slept: list[float] = []

    async def _fake_sleep(delay: float, *a: Any, **k: Any) -> None:
        slept.append(delay)

    # The recorder IS the assertion: it captures the delay handed to sleep, and
    # each test awaits nothing else, so no clock or other task depends on it.
    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)  # flake-ok: delay recorder, no clock
    cli = client_mod.TelegramClient(token="123:ABC")
    session = _Session(bodies)

    async def _ensure() -> _Session:
        return session

    monkeypatch.setattr(cli, "_ensure_session", _ensure)
    return cli, session, slept


@pytest.mark.asyncio
async def test_a_streaming_edit_still_gives_up_after_five_seconds(monkeypatch) -> None:
    cli, session, slept = _client(monkeypatch, [_limited(30), _limited(25)])
    assert await cli.edit_message(1, 2, "partial") is False
    assert slept == [5.0]
    assert session.calls == 2


@pytest.mark.asyncio
async def test_a_raised_cap_waits_the_whole_retry_after_once(monkeypatch) -> None:
    ok = {"ok": True, "result": True}
    cli, session, slept = _client(monkeypatch, [_limited(30), ok])
    assert await cli.edit_message(1, 2, "final", max_retry_after=30.0) is True
    assert slept == [30.0]
    assert session.calls == 2


@pytest.mark.asyncio
async def test_a_raised_cap_still_bounds_the_wait(monkeypatch) -> None:
    ok = {"ok": True, "result": {"message_id": 9}}
    cli, _, slept = _client(monkeypatch, [_limited(600), ok])
    assert await cli.send_message(1, "final", max_retry_after=30.0) == 9
    assert slept == [30.0]


@pytest.mark.asyncio
async def test_a_raised_cap_keeps_the_non_finite_guard(monkeypatch) -> None:
    ok = {"ok": True, "result": {"message_id": 9}}
    cli, _, slept = _client(monkeypatch, [_limited(float("nan")), ok])
    assert await cli.send_message(1, "final", max_retry_after=30.0) == 9
    assert slept == [1.0]


@pytest.mark.asyncio
async def test_an_int_past_float_range_waits_the_default(monkeypatch) -> None:
    # ``float()`` raises OverflowError on a 310+ digit JSON integer.
    ok = {"ok": True, "result": {"message_id": 9}}
    cli, _, slept = _client(monkeypatch, [_limited(10**400), ok])
    try:
        sent = await cli.send_message(1, "final", max_retry_after=30.0)
    except OverflowError as exc:
        pytest.fail(f"an int past float range raised {exc!r}")
    assert sent == 9
    assert slept == [1.0]


@pytest.mark.asyncio
async def test_the_plain_fallbacks_carry_the_raised_cap(monkeypatch) -> None:
    # The HTML edit is refused for rate, then the plain retry lands after its
    # own full wait: each attempt of the fallback keeps the seal's ceiling.
    ok = {"ok": True, "result": True}
    cli, _, slept = _client(monkeypatch, [_limited(20), _limited(20), _limited(20), ok])
    assert await cli.edit_message(1, 2, "<b>x</b>", parse_mode="HTML", max_retry_after=30.0)
    assert slept == [20.0, 20.0]


@pytest.mark.asyncio
async def test_the_plain_send_retry_carries_the_raised_cap(monkeypatch) -> None:
    # Telegram rejects the markup (400), so the retry drops it; that retry is
    # then rate limited and still waits the seal's ceiling.
    rejected = {"ok": False, "error_code": 400, "description": "can't parse entities"}
    ok = {"ok": True, "result": {"message_id": 9}}
    cli, _, slept = _client(monkeypatch, [rejected, _limited(20), ok])
    assert await cli.send_message(1, "<b>x", parse_mode="HTML", max_retry_after=30.0) == 9
    assert slept == [20.0]


class _WaitClient(FakeClient):
    """Records the 429 ceiling each edit and send was made with."""

    def __init__(self, *, edits_fail: bool = False, html_sends_fail: bool = False) -> None:
        super().__init__()
        self.edit_waits: list[float] = []
        self.send_waits: list[float] = []
        self._edits_fail = edits_fail
        self._html_sends_fail = html_sends_fail

    async def edit_message(self, *a: Any, max_retry_after: float = 5.0, **kw: Any) -> bool:
        self.edit_waits.append(max_retry_after)
        ok = await super().edit_message(*a, **kw)
        return False if self._edits_fail else ok

    async def send_message(self, *a: Any, max_retry_after: float = 5.0, **kw: Any) -> int:
        self.send_waits.append(max_retry_after)
        if self._html_sends_fail and kw.get("parse_mode") == "HTML":
            return None  # type: ignore[return-value]
        return await super().send_message(*a, **kw)


def _seal(cli: _WaitClient, chat_id: int, text: str = "The whole answer.") -> None:
    r = TelegramRenderer(cli, chat_id, TELEGRAM_CAPABILITIES, session_key=f"telegram:{chat_id}:0")  # type: ignore[arg-type]

    async def _go() -> None:
        await r.on_turn_start()
        await r.on_text_chunk(text)
        await r.on_done()

    asyncio.run(_go())


def test_the_final_seal_edit_raises_the_cap() -> None:
    # A group chat streams by editing one bubble, so the seal is an edit.
    cli = _WaitClient()
    _seal(cli, -100)
    assert cli.edits, "precondition: the seal edited the streamed bubble"
    assert cli.send_waits[0] == 5.0, "the streamed bubble keeps the streaming cap"
    assert cli.edit_waits[-1] == 30.0


def test_the_final_seal_sends_raise_the_cap_when_both_edits_fail() -> None:
    cli = _WaitClient(edits_fail=True)
    _seal(cli, -100)
    assert cli.edit_waits[-2:] == [30.0, 30.0]
    assert cli.send_waits[-1] == 30.0


def test_the_final_seal_plain_send_raises_the_cap() -> None:
    cli = _WaitClient(edits_fail=True, html_sends_fail=True)
    _seal(cli, -100)
    assert cli.sent[-1][0] == "The whole answer.", "precondition: the plain send delivered it"
    assert cli.send_waits[-2:] == [30.0, 30.0]


def test_every_chunk_of_an_overflowing_table_seal_raises_the_cap() -> None:
    # With no Rich Messages, a table over the HTML budget is sealed as several
    # <pre> chunks; each chunk is a part of the answer a refused call would lose.
    cli = _WaitClient()
    cli.rich_fails = True
    head = "| id | data |\n| --- | --- |\n"
    table = head + "".join(f"| {i:05d} | {'y' * 120} |\n" for i in range(300))
    _seal(cli, -100, table)
    assert len(cli.sent) > 2, "precondition: the table was sealed as several chunks"
    assert cli.edit_waits == [30.0]
    # One send is the live bubble the stream opened under the tail, which keeps
    # the streaming cap; every sealed chunk raises it.
    assert sorted(cli.send_waits) == [5.0] + [30.0] * (len(cli.send_waits) - 1)
