"""A session whose workspace machine is lost is retired, for every VM provider.

The relay reports a link that fails or redials, the launch asks its provider
whether the machine is gone for good, and a gone machine ends the relay's links
and resets the session. Each provider's own ``guest_gone`` answer is tested with
that provider's fake (``test_sprites_session.py``).
"""

from __future__ import annotations

import asyncio
import functools
from types import SimpleNamespace

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until


def sync(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(asyncio.wait_for(fn(*args, **kwargs), 90))

    return wrapper


@sync
async def test_trouble_runs_the_gone_callbacks_once_and_only_when_gone():
    from kiro_crew.coder.remote_worker import RemoteWorkerLaunch

    answers = [False, RuntimeError("provider unreachable"), True, True]
    calls: list[str] = []

    async def probe() -> bool:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def retire() -> None:
        calls.append("retired")

    launch = RemoteWorkerLaunch("kirocrew-0123456789abcdef", shell=SimpleNamespace())
    launch.relay = SimpleNamespace()
    launch.on_guest_gone(retire)
    launch.report_trouble()  # nothing set to ask: a Coder workspace
    launch.guest_gone = probe
    for _ in range(4):
        launch.report_trouble()
        await launch._gone_probe
    assert calls == ["retired"] and answers == [True]


def test_a_redialling_or_lost_link_is_reported_to_the_launch():
    from kiro_crew.remote_session.link import CONNECTED, LOST, RECONNECTING
    from kiro_crew.remote_session.relay import WorkspaceRelay

    reports: list[int] = []
    launch = SimpleNamespace(report_trouble=lambda: reports.append(1))
    relay = WorkspaceRelay(launch, ["true"], b"t" * 32, name="vm-test", prestart=False)
    for state in (CONNECTED, RECONNECTING, LOST):
        relay._link_state(state)
    assert len(reports) == 2


@sync
async def test_a_lost_workspace_resets_its_session_without_waiting_for_the_relay_close():
    from kiro_crew import session_environment

    order: list[str] = []
    closing = asyncio.Event()

    async def close() -> None:
        order.append("close started")
        await closing.wait()  # a close that waits on the dead machine
        order.append("close done")

    lost = SimpleNamespace()  # the provider whose runtime lost the machine

    async def reset(keys, provider=None) -> int:
        order.append(f"reset {list(keys)} {provider is lost}")
        closing.set()
        return 1

    session_environment.register_session_resetter(reset)
    await session_environment.retire_session_on_lost_workspace("dashboard:chat-22", close, lost)
    assert order == ["reset ['dashboard:chat-22'] True", "close started", "close done"]


@sync
async def test_abandoning_a_relay_ends_its_live_links_at_once():
    from kiro_crew.remote_session.relay import WorkspaceRelay

    closed: list[str] = []

    class Link:
        async def aclose(self) -> None:
            closed.append("link")

    launch = SimpleNamespace(stop_worker=None, mark_stopping=lambda workers: None)
    relay = WorkspaceRelay(launch, ["true"], b"t" * 32, name="vm-test", prestart=False)
    await relay.start()
    relay._links.add(Link())
    await relay.abandon()
    assert closed == ["link"] and relay._server is None


@sync
async def test_a_link_that_stays_unreachable_reports_each_failed_redial():
    # A first "not gone" answer must not end the checks for the rest of the outage.
    from kiro_crew.remote_session import wire
    from kiro_crew.remote_session.link import RECONNECTING, RemoteLink

    states: list[str] = []
    redials: list[int] = []

    async def dial():
        raise ConnectionRefusedError("machine gone")

    link = RemoteLink(
        "sess-1",
        wire.new_secret(),
        dial,
        keepalive_seconds=0.1,
        stall_seconds=0.2,
        lease_seconds=30,
        backoff_initial=0.01,
        backoff_max=0.02,
        on_state=states.append,
        on_redial=lambda: redials.append(1),
    )
    link.start()
    try:
        await async_wait_until(lambda: len(redials) >= 3, describe=lambda: f"{redials}")
    finally:
        await link.aclose()
    assert states.count(RECONNECTING) == 1


@sync
async def test_a_closing_relay_reports_no_trouble():
    # An old relay on its way out must not retire the session a replacement serves.
    from kiro_crew.remote_session.link import LOST
    from kiro_crew.remote_session.relay import WorkspaceRelay

    reports: list[int] = []
    launch = SimpleNamespace(
        report_trouble=lambda: reports.append(1),
        stop_worker=None,
        mark_stopping=lambda workers: None,
    )
    relay = WorkspaceRelay(launch, ["true"], b"t" * 32, name="vm-test", prestart=False)
    await relay.start()
    await relay.close()
    relay._link_state(LOST)
    relay._report_trouble()
    assert reports == []


@sync
async def test_a_callback_registered_after_the_machine_was_found_gone_still_runs():
    from kiro_crew.coder.remote_worker import RemoteWorkerLaunch

    calls: list[str] = []

    async def gone() -> bool:
        return True

    async def retire() -> None:
        calls.append("retired")

    launch = RemoteWorkerLaunch("kirocrew-0123456789abcdef", shell=SimpleNamespace())
    launch.relay = SimpleNamespace()
    launch.guest_gone = gone
    launch.report_trouble()
    await launch._gone_probe
    launch.on_guest_gone(retire)
    await async_wait_until(lambda: calls == ["retired"], describe=lambda: f"{calls}")


@sync
async def test_an_answer_that_arrives_after_the_relay_closed_retires_nothing():
    # The runtime ended while the question ran; a newer session may hold the key now.
    from kiro_crew.coder.remote_worker import RemoteWorkerLaunch

    calls: list[str] = []
    answer = asyncio.Event()

    async def gone() -> bool:
        await answer.wait()
        return True

    async def retire() -> None:
        calls.append("retired")

    launch = RemoteWorkerLaunch("kirocrew-0123456789abcdef", shell=SimpleNamespace())
    launch.relay = SimpleNamespace()
    launch.on_guest_gone(retire)
    launch.guest_gone = gone
    launch.report_trouble()
    launch.relay = None
    answer.set()
    await launch._gone_probe
    assert calls == []


@sync
async def test_after_a_lost_link_the_machine_is_asked_again_until_it_is_gone(monkeypatch):
    # The last check before the lease ended said "not gone" (a node that died hard).
    from kiro_crew.coder import remote_worker
    from kiro_crew.coder.remote_worker import RemoteWorkerLaunch

    monkeypatch.setattr(remote_worker, "_LOST_RECHECK_FIRST_SECONDS", 0)
    answers = [False, RuntimeError("api unreachable"), False, True]
    calls: list[str] = []

    async def probe() -> bool:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def retire() -> None:
        calls.append("retired")

    launch = RemoteWorkerLaunch("kirocrew-0123456789abcdef", shell=SimpleNamespace())
    launch.relay = SimpleNamespace()
    launch.on_guest_gone(retire)
    launch.guest_gone = probe
    launch.report_lost()
    await launch._lost_watch
    assert calls == ["retired"] and answers == []


@sync
async def test_the_lost_link_watch_ends_once_its_relay_is_replaced(monkeypatch):
    from kiro_crew.coder import remote_worker
    from kiro_crew.coder.remote_worker import RemoteWorkerLaunch

    monkeypatch.setattr(remote_worker, "_LOST_RECHECK_FIRST_SECONDS", 0)
    asked: list[int] = []

    async def probe() -> bool:
        asked.append(1)
        return False

    launch = RemoteWorkerLaunch("kirocrew-0123456789abcdef", shell=SimpleNamespace())
    launch.relay = SimpleNamespace()
    launch.guest_gone = probe
    launch.report_lost()
    await async_wait_until(lambda: len(asked) >= 2, describe=lambda: f"{asked}")
    launch.relay = SimpleNamespace()  # a respawn's relay
    await await_until(launch._lost_watch, what="the lost-link watch ends")


@sync
async def test_a_replacement_relay_gets_its_own_watch_while_the_old_one_sleeps(monkeypatch):
    # The old relay's watch would end on waking, so it must not stand in for the new one.
    from kiro_crew.coder import remote_worker
    from kiro_crew.coder.remote_worker import RemoteWorkerLaunch

    monkeypatch.setattr(remote_worker, "_LOST_RECHECK_FIRST_SECONDS", FALLBACK_TIMEOUT_SECS)
    answers = [False, True]
    calls: list[str] = []

    async def probe() -> bool:
        return answers.pop(0)

    async def retire() -> None:
        calls.append("retired")

    launch = RemoteWorkerLaunch("kirocrew-0123456789abcdef", shell=SimpleNamespace())
    launch.relay = SimpleNamespace()
    launch.on_guest_gone(retire)
    launch.guest_gone = probe
    launch.report_lost()
    old_watch = launch._lost_watch
    await async_wait_until(lambda: answers == [True], describe=lambda: f"{answers}")
    launch.relay = SimpleNamespace()  # a respawn's relay, whose worker start failed
    launch.report_lost()
    try:
        assert launch._lost_watch is not old_watch
        await await_until(launch._lost_watch, what="the replacement's watch ends")
        assert calls == ["retired"]
    finally:
        old_watch.cancel()


@sync
async def test_a_connection_that_drops_before_its_token_asks_nothing():
    # Any local process can reach the relay socket: only the token holder may make
    # the gateway query the provider.
    from kiro_crew.remote_session.relay import WorkspaceRelay

    reports: list[str] = []
    launch = SimpleNamespace(
        report_trouble=lambda: reports.append("trouble"),
        report_lost=lambda: reports.append("lost"),
    )
    relay = WorkspaceRelay(launch, ["true"], b"t" * 32, name="vm-test", prestart=False)
    reader = asyncio.StreamReader()
    reader.set_exception(ConnectionResetError("reset by peer"))
    await relay._handle(reader, SimpleNamespace(close=lambda: None))
    assert reports == []


@sync
async def test_a_link_opened_while_the_relay_is_abandoned_is_ended_not_pumped():
    from kiro_crew.remote_session.relay import WorkspaceRelay

    closed: list[str] = []
    pumped: list[int] = []
    opened = asyncio.Event()
    release = asyncio.Event()

    class Link:
        async def aclose(self) -> None:
            closed.append("link")

    launch = SimpleNamespace(
        report_trouble=lambda: None,
        mark_stopping=lambda workers: None,
        stop_worker=lambda worker_id: asyncio.sleep(0),
    )
    relay = WorkspaceRelay(launch, ["true"], b"t" * 32, name="vm-test", prestart=False)

    async def open_link():
        opened.set()
        await release.wait()
        return Link(), "w-1"

    async def pump(*args):
        pumped.append(1)

    relay._open_link = open_link
    relay._pump = pump
    reader = asyncio.StreamReader()
    reader.feed_data(b"t" * 32 + b"\n")
    handler = asyncio.create_task(relay._handle(reader, SimpleNamespace(close=lambda: None)))
    await await_until(opened, what="the link is opening")
    relay._closing = True  # abandon() started
    release.set()
    await await_until(handler, what="the handler ends")
    assert pumped == [] and closed == ["link"] and relay._links == set()
    late = asyncio.StreamReader()
    late.feed_data(b"t" * 32 + b"\n")
    await relay._handle(late, SimpleNamespace(close=lambda: None))
    assert pumped == []


@sync
async def test_the_lost_link_watch_ends_once_the_guest_answers_or_its_relay_closes(
    monkeypatch,
):
    from kiro_crew.coder import remote_worker
    from kiro_crew.coder.remote_worker import RemoteWorkerLaunch

    monkeypatch.setattr(remote_worker, "_LOST_RECHECK_FIRST_SECONDS", FALLBACK_TIMEOUT_SECS)
    asked: list[int] = []

    async def probe() -> bool:
        asked.append(1)
        return False

    launch = RemoteWorkerLaunch("kirocrew-0123456789abcdef", shell=SimpleNamespace())
    launch.relay = SimpleNamespace(closing=False)
    launch.guest_gone = probe
    launch.report_lost()
    await async_wait_until(lambda: asked == [1], describe=lambda: f"{asked}")
    launch.report_recovered()  # a link on that relay connected and authenticated
    watch = launch._lost_watch
    await async_wait_until(watch.done, describe=lambda: "the watch ends on recovery")

    monkeypatch.setattr(remote_worker, "_LOST_RECHECK_FIRST_SECONDS", 0)
    launch.relay.closing = True  # the idle reaper closed it
    launch.report_lost()
    await await_until(launch._lost_watch, what="the watch ends for a closing relay")
    assert asked == [1]


@sync
async def test_a_gone_answer_for_a_relay_that_closed_meanwhile_retires_nothing():
    from kiro_crew.coder.remote_worker import RemoteWorkerLaunch

    calls: list[str] = []
    asked = asyncio.Event()
    answer = asyncio.Event()

    async def probe() -> bool:
        asked.set()
        await answer.wait()
        return True

    async def retire() -> None:
        calls.append("retired")

    launch = RemoteWorkerLaunch("kirocrew-0123456789abcdef", shell=SimpleNamespace())
    launch.relay = SimpleNamespace(closing=False)
    launch.on_guest_gone(retire)
    launch.guest_gone = probe
    launch.report_trouble()
    await await_until(asked, what="the provider is being asked")
    launch.relay.closing = True  # closed while the question ran
    answer.set()
    await launch._gone_probe
    assert calls == []


def test_a_lost_link_starts_the_watch_unless_its_relay_is_closing():
    from kiro_crew.remote_session.link import LOST
    from kiro_crew.remote_session.relay import WorkspaceRelay

    lost: list[int] = []
    launch = SimpleNamespace(report_trouble=lambda: None, report_lost=lambda: lost.append(1))
    relay = WorkspaceRelay(launch, ["true"], b"t" * 32, name="vm-test", prestart=False)
    relay._link_state(LOST)
    relay._closing = True
    relay._link_state(LOST)
    assert lost == [1]


@sync
async def test_a_connection_whose_worker_never_starts_starts_the_lost_link_watch():
    # No link exists to go LOST, so one failed lookup must not be the only check.
    from kiro_crew.remote_session.relay import WorkspaceRelay

    reports: list[str] = []

    async def start_worker(*args) -> int:
        raise RuntimeError("guest unreachable")

    launch = SimpleNamespace(
        report_trouble=lambda: reports.append("trouble"),
        report_lost=lambda: reports.append("lost"),
        new_worker_id=lambda: "w-1",
        start_worker=start_worker,
    )
    relay = WorkspaceRelay(launch, ["true"], b"t" * 32, name="vm-test", prestart=False)
    reader = asyncio.StreamReader()
    reader.feed_data(b"t" * 32 + b"\n")
    writer = SimpleNamespace(close=lambda: None)
    await relay._handle(reader, writer)
    relay._closing = True
    reader = asyncio.StreamReader()
    reader.feed_data(b"t" * 32 + b"\n")
    await relay._handle(reader, writer)
    assert reports == ["trouble", "lost"]


@sync
async def test_a_machine_lost_while_its_session_starts_is_retired_once_it_is_registered(
    monkeypatch,
):
    from kiro_crew import session_environment

    monkeypatch.setattr(session_environment, "_RETIRE_RETRY_SECONDS", 0)
    found = [0, 0, 1]  # not registered yet, then registered
    asked: list[tuple[str, bool]] = []
    lost = SimpleNamespace()  # every retry names the provider that lost the machine

    async def reset(keys, provider=None) -> int:
        asked.extend((key, provider is lost) for key in keys)
        return found.pop(0)

    async def close() -> None:
        return None

    session_environment.register_session_resetter(reset)
    await session_environment.retire_session_on_lost_workspace("dashboard:chat-23", close, lost)
    assert asked == [("dashboard:chat-23", True)] * 3


@sync
async def test_a_retire_whose_runtime_ended_never_resets_a_newer_session(monkeypatch):
    # The start that lost its machine failed; a new session took the key on a
    # fresh machine: it must not be reset.
    from kiro_crew import session_environment

    monkeypatch.setattr(session_environment, "_RETIRE_RETRY_SECONDS", 0)
    asked: list[str] = []
    runtime_alive = [True]

    async def reset(keys, provider=None) -> int:
        asked.extend(keys)
        runtime_alive[0] = False  # the failed start's runtime is gone after one try
        return 0

    async def close() -> None:
        return None

    session_environment.register_session_resetter(reset)
    await session_environment.retire_session_on_lost_workspace(
        "dashboard:chat-26", close, SimpleNamespace(), lambda: runtime_alive[0]
    )
    assert asked == ["dashboard:chat-26"]


@sync
async def test_a_retired_provider_is_refused_when_it_registers_and_another_is_not():
    from kiro_crew import session_environment

    async def reset(keys, provider=None) -> int:
        return 0

    async def close() -> None:
        return None

    session_environment.register_session_resetter(reset)
    lost, replacement = SimpleNamespace(), SimpleNamespace()
    await session_environment.retire_session_on_lost_workspace(
        "dashboard:chat-27", close, lost, lambda: False
    )
    with pytest.raises(session_environment.SessionEnvironmentUnavailable):
        session_environment.refuse_if_workspace_lost(lost)
    session_environment.refuse_if_workspace_lost(replacement)
