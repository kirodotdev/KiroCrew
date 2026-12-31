"""Which engine process the Kiro Memory routes borrow, and how one read is sent.

``kiro_memory_engine.borrow`` takes a live KAS runtime of the owner's own personal chat
first, then the gateway's background runtime, and only one spawned under the account
signed in now. It never starts a process. ``send`` sends only the read methods, holds a
tenancy claim for the call, and answers a fixed reason for any engine failure.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp import runtime_wire
from kiro_crew.acp.runtime_wire import AcpRuntimeStdinStalled
from kiro_crew.acp.session_handle_runtime_contract import (
    AcpRequestTimeout,
    AcpRuntimeDead,
    AcpRuntimeError,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.dashboard import kiro_memory_engine as engine
from kiro_crew.testing.wait import await_until

LIVE = "acct-live"


class FakeRuntime:
    def __init__(
        self,
        *,
        stamp: str = LIVE,
        backend: str = ACP_BACKEND_KAS,
        alive: bool = True,
        answer: Any = None,
        error: BaseException | None = None,
    ) -> None:
        self.spawn_identity = stamp
        self.acp_backend = backend
        self._alive = alive
        self.answer = {"memories": [], "total": 0} if answer is None else answer
        self.error = error
        self.sent: list[tuple[str, dict]] = []
        self.killed: list[str] = []
        # The runtime's own registry of off-queue requests waiting for an answer.
        self._pending_requests: dict[int, Any] = {}

    # The real method, so a test sees what the runtime itself would drop.
    forget_request = runtime_wire.forget_request

    def is_alive(self) -> bool:
        return self._alive

    def register(self, future: Any) -> Any:
        self._pending_requests[len(self._pending_requests) + 1] = future
        return future

    async def send_request_for_answer(self, method: str, params: dict) -> Any:
        import asyncio

        self.sent.append((method, params))
        future = asyncio.get_running_loop().create_future()
        if self.error is not None:
            future.set_exception(self.error)
        else:
            future.set_result(self.answer)
        return self.register(future)

    async def kill(self, expected: bool = False, reason: str = "") -> None:
        self.killed.append(reason)


def chat_provider(
    runtime: FakeRuntime,
    *,
    mode: str = "read_only",
    stamp: str = LIVE,
    busy: bool = False,
    activity: float = 1.0,
) -> Any:
    return SimpleNamespace(
        kas_memory_mode=mode,
        spawn_identity=stamp,
        client=SimpleNamespace(_runtime=runtime),
        has_active_turn=lambda: busy,
        session_activity_at=activity,
    )


class FakeSessions:
    """A session manager that fails the test on anything that could start a process."""

    def __init__(
        self,
        providers: dict[str, Any] | None = None,
        background: Any = None,
        live: str = LIVE,
        retiring: frozenset[str] = frozenset(),
    ) -> None:
        self._providers = providers or {}
        self._background = background
        self._live = live
        self._retiring = retiring

    async def spawn_identity_reader(self) -> str:
        return self._live

    def session_keys(self) -> frozenset[str]:
        return frozenset(self._providers)

    def get_provider(self, key: str) -> Any:
        return self._providers.get(key)

    def is_retiring(self, key: str) -> bool:
        return key in self._retiring

    def peek_background_runtime(self) -> Any:
        return self._background

    def get_or_create(self, *_a: Any, **_k: Any) -> Any:
        raise AssertionError("borrow must never create a session")

    async def get_bg_session(self, *_a: Any, **_k: Any) -> Any:
        raise AssertionError("borrow must never start the background runtime")

    async def _ensure_background(self, *_a: Any, **_k: Any) -> Any:
        raise AssertionError("borrow must never start the background runtime")


@pytest.fixture
def keys(monkeypatch):
    """Owner-minted and member keys as the gateway judges them, without real key formats."""
    from kiro_crew import constants, members

    monkeypatch.setattr(
        constants, "is_owner_minted_session_key", lambda key: key.startswith("dashboard:")
    )
    monkeypatch.setattr(
        members, "is_member_session_key", lambda key: key.startswith("dashboard:member-")
    )


@pytest.mark.asyncio
async def test_the_owners_personal_chat_is_borrowed(keys) -> None:
    runtime = FakeRuntime()
    got = await engine.borrow(FakeSessions({"dashboard:me": chat_provider(runtime)}))
    assert got is not None and got.runtime is runtime and got.source == engine.SOURCE_CHAT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key, provider",
    [
        ("dashboard:me", chat_provider(FakeRuntime(), mode="disabled")),
        ("dashboard:me", chat_provider(FakeRuntime(), mode="")),
        ("dashboard:member-alice", chat_provider(FakeRuntime())),
        ("slack:C1:T1", chat_provider(FakeRuntime())),
        ("dashboard:me", chat_provider(FakeRuntime(), stamp="")),
        ("dashboard:me", chat_provider(FakeRuntime(), stamp="acct-other")),
        ("dashboard:me", chat_provider(FakeRuntime(alive=False))),
        ("dashboard:me", chat_provider(FakeRuntime(backend="kiro"))),
    ],
    ids=[
        "disabled",
        "no-mode",
        "member",
        "not-owner-minted",
        "unstamped",
        "other-account",
        "dead",
        "not-kas",
    ],
)
async def test_a_chat_that_is_not_the_owners_own_is_passed_over(keys, key, provider) -> None:
    assert await engine.borrow(FakeSessions({key: provider})) is None


@pytest.mark.asyncio
async def test_a_chat_marked_to_restart_on_the_current_sign_in_is_passed_over(keys) -> None:
    sessions = FakeSessions(
        {"dashboard:me": chat_provider(FakeRuntime())}, retiring=frozenset({"dashboard:me"})
    )
    assert await engine.borrow(sessions) is None


@pytest.mark.asyncio
async def test_an_idle_chat_wins_over_a_busy_one_then_the_more_recent(keys) -> None:
    busy, old, new = FakeRuntime(), FakeRuntime(), FakeRuntime()
    sessions = FakeSessions(
        {
            "dashboard:a": chat_provider(busy, busy=True, activity=9.0),
            "dashboard:b": chat_provider(old, activity=1.0),
            "dashboard:c": chat_provider(new, activity=5.0),
        }
    )
    got = await engine.borrow(sessions)
    assert got is not None and got.runtime is new


@pytest.mark.asyncio
async def test_a_chat_wins_over_the_background_runtime(keys) -> None:
    chat, background = FakeRuntime(), FakeRuntime()
    got = await engine.borrow(
        FakeSessions({"dashboard:me": chat_provider(chat)}, background=background)
    )
    assert got is not None and got.runtime is chat


@pytest.mark.asyncio
async def test_the_background_runtime_is_borrowed_when_no_chat_is_up(keys) -> None:
    background = FakeRuntime()
    got = await engine.borrow(FakeSessions(background=background))
    assert got is not None and got.runtime is background and got.source == engine.SOURCE_BACKGROUND


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "background",
    [
        None,
        FakeRuntime(stamp=""),
        FakeRuntime(stamp="acct-other"),
        FakeRuntime(alive=False),
        FakeRuntime(backend="kiro"),
    ],
    ids=["none", "unstamped", "other-account", "dead", "not-kas"],
)
async def test_no_usable_process_borrows_nothing_and_starts_nothing(keys, background) -> None:
    assert await engine.borrow(FakeSessions(background=background)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("live", ["", None])
async def test_no_live_identity_borrows_nothing(keys, live) -> None:
    sessions = FakeSessions(
        {"dashboard:me": chat_provider(FakeRuntime())}, background=FakeRuntime(), live=live
    )
    assert await engine.borrow(sessions) is None


@pytest.mark.asyncio
async def test_send_sends_the_read_and_holds_a_claim(monkeypatch) -> None:
    from kiro_crew import runtime_ownership

    claims: list[str] = []
    monkeypatch.setattr(
        runtime_ownership,
        "claim_runtime_tenancy",
        lambda target, *, holder, session_key="": claims.append(holder) or "h1",
    )
    monkeypatch.setattr(
        runtime_ownership,
        "release_runtime_tenancy",
        lambda handle: claims.append(f"released:{handle}") and None,
    )
    runtime = FakeRuntime(answer={"memories": [{"id": "m1"}], "total": 1})
    answer = await engine.send(
        engine.Borrowed(runtime, engine.SOURCE_CHAT), "_kiro/memory/list", {"limit": 100}
    )
    assert answer == {"memories": [{"id": "m1"}], "total": 1}
    assert runtime.sent == [("_kiro/memory/list", {"limit": 100})]
    assert claims == ["memory.kiro", "released:h1"]
    assert runtime._pending_requests == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method",
    [
        "_kiro/memory/create",
        "_kiro/memory/update",
        "_kiro/memory/delete",
        "_kiro/memory/export",
        "_kiro/memory/sync",
    ],
)
async def test_send_refuses_anything_but_a_read(method) -> None:
    runtime = FakeRuntime()
    with pytest.raises(ValueError):
        await engine.send(engine.Borrowed(runtime, engine.SOURCE_CHAT), method, {})
    assert runtime.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, reason",
    [
        (AcpRequestTimeout("Request _kiro/memory/get timed out after 30s"), "engine_timeout"),
        (AcpRuntimeDead("process not running"), "no_engine"),
        (AcpRuntimeStdinStalled("stdin stalled"), "no_engine"),
        (AcpRuntimeError("Memory is not enabled."), "engine_memory_off"),
        (AcpRuntimeError("No memories are available for this sign-in."), "engine_signed_out"),
        (AcpRuntimeError("something else"), "engine_error"),
    ],
    ids=["timeout", "dead", "stdin-stalled", "memory-off", "signed-out", "other"],
)
async def test_an_engine_failure_answers_a_fixed_reason_and_releases(
    monkeypatch, error, reason
) -> None:
    from kiro_crew import runtime_ownership

    released: list[str] = []
    monkeypatch.setattr(
        runtime_ownership, "claim_runtime_tenancy", lambda target, *, holder, session_key="": "h1"
    )
    monkeypatch.setattr(
        runtime_ownership,
        "release_runtime_tenancy",
        lambda handle: released.append(handle) and None,
    )
    runtime = FakeRuntime(error=error)
    with pytest.raises(engine.EngineUnavailable) as raised:
        await engine.send(
            engine.Borrowed(runtime, engine.SOURCE_CHAT),
            "_kiro/memory/get",
            {"id": "m1"},
        )
    assert raised.value.reason == reason
    assert released == ["h1"]
    assert runtime._pending_requests == {}


@pytest.mark.asyncio
async def test_a_runtime_the_release_hands_back_is_ended(monkeypatch) -> None:
    from kiro_crew import runtime_ownership

    runtime = FakeRuntime()
    monkeypatch.setattr(
        runtime_ownership, "claim_runtime_tenancy", lambda target, *, holder, session_key="": "h1"
    )
    monkeypatch.setattr(runtime_ownership, "release_runtime_tenancy", lambda handle: runtime)
    await engine.send(
        engine.Borrowed(runtime, engine.SOURCE_BACKGROUND), "_kiro/memory/getSyncStatus", {}
    )
    assert len(runtime.killed) == 1


@pytest.mark.asyncio
async def test_a_committed_teardown_answers_no_engine_and_sends_nothing(monkeypatch) -> None:
    from kiro_crew import runtime_ownership

    def refuse(target, *, holder, session_key=""):
        raise runtime_ownership.RuntimeTeardownCommitted("ending")

    monkeypatch.setattr(runtime_ownership, "claim_runtime_tenancy", refuse)
    runtime = FakeRuntime()
    with pytest.raises(engine.EngineUnavailable) as raised:
        await engine.send(engine.Borrowed(runtime, engine.SOURCE_CHAT), "_kiro/memory/list", {})
    assert raised.value.reason == "no_engine"
    assert runtime.sent == []


@pytest.mark.asyncio
async def test_a_claim_that_fails_any_other_way_answers_no_engine(monkeypatch) -> None:
    from kiro_crew import runtime_ownership

    def broken(target, *, holder, session_key=""):
        raise RuntimeError("table unreadable")

    monkeypatch.setattr(runtime_ownership, "claim_runtime_tenancy", broken)
    runtime = FakeRuntime()
    with pytest.raises(engine.EngineUnavailable) as raised:
        await engine.send(engine.Borrowed(runtime, engine.SOURCE_CHAT), "_kiro/memory/list", {})
    assert raised.value.reason == "no_engine" and runtime.sent == []


@pytest.mark.asyncio
async def test_a_cancelled_read_still_releases_its_claim(monkeypatch) -> None:
    import asyncio

    from kiro_crew import runtime_ownership

    released: list[str] = []
    monkeypatch.setattr(
        runtime_ownership, "claim_runtime_tenancy", lambda target, *, holder, session_key="": "h1"
    )
    monkeypatch.setattr(
        runtime_ownership,
        "release_runtime_tenancy",
        lambda handle: released.append(handle) and None,
    )
    entered = asyncio.Event()

    class Hanging(FakeRuntime):
        async def send_request_for_answer(self, method, params):
            # Registered, never answered: the read is cancelled while it waits.
            entered.set()
            return self.register(asyncio.get_running_loop().create_future())

    runtime = Hanging()
    task = asyncio.ensure_future(
        engine.send(engine.Borrowed(runtime, engine.SOURCE_CHAT), "_kiro/memory/list", {})
    )
    await await_until(entered, what="the read to be sent")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the cancelled read to end")
    assert released == ["h1"]
    assert runtime._pending_requests == {}


@pytest.mark.asyncio
async def test_an_engine_that_never_answers_ends_as_a_timeout_and_releases(monkeypatch) -> None:
    import asyncio

    from kiro_crew import runtime_ownership

    released: list[str] = []
    monkeypatch.setattr(
        runtime_ownership, "claim_runtime_tenancy", lambda target, *, holder, session_key="": "h1"
    )
    monkeypatch.setattr(
        runtime_ownership,
        "release_runtime_tenancy",
        lambda handle: released.append(handle) and None,
    )
    # A zero bound times out at once on a pending future: no real wait.
    monkeypatch.setattr(engine, "CALL_TIMEOUT_SECS", 0)
    pending: list[Any] = []

    class Silent(FakeRuntime):
        async def send_request_for_answer(self, method, params):
            future = asyncio.get_running_loop().create_future()
            pending.append(future)
            return self.register(future)

    runtime = Silent()
    with pytest.raises(engine.EngineUnavailable) as raised:
        await engine.send(engine.Borrowed(runtime, engine.SOURCE_CHAT), "_kiro/memory/list", {})
    assert raised.value.reason == "engine_timeout"
    assert released == ["h1"] and pending[0].cancelled()
    assert runtime._pending_requests == {}
