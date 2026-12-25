"""WhatsApp: a message the shutdown gate spooled is told about once the client is up.

Boot schedules the inbound-spool notice pass right after ``start_channels``
returns (``channel_boot.py``), but ``maybe_start_whatsapp`` returns as soon as
``WhatsAppClient.connect`` has STARTED connecting ("Returns once the connection
attempt is underway"). Until the client reports ``connected``, a send fails, so
the pass records the entry as unconfirmed and keeps it "for the next start",
where the same order repeats. The client's first ``connected`` after the
transports started therefore schedules the pass once more.

This drives the real ``maybe_start_whatsapp``, the real ``WhatsAppTransport``,
the real spool and the real ``_schedule_inbound_replay`` /
``_replay_spooled_inbound``, over a stand-in client (neonize is an optional
extra) whose send refuses until it reports ``connected``, as whatsmeow does.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.messaging import inbound_spool as S
from kiro_crew.messaging import spool_notice_after_connect as after_connect
from kiro_crew.messaging.inbound_spool import InboundRoute, spool_refused_turn
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.whatsapp import gateway as gw
from kiro_crew.whatsapp.client import STATE_CONNECTED, STATE_ERROR
from kiro_crew.whatsapp.gateway import maybe_start_whatsapp

_CEILING_S = 60.0
_PEER = "447700900000@s.whatsapp.net"


class _PassRecorder:
    """Stands in for ``_schedule_inbound_replay``: each pass runs until released."""

    def __init__(self, orch: Any) -> None:
        self._orch = orch
        self.releases: list[asyncio.Event] = []

    def __call__(self) -> None:
        release = asyncio.Event()
        self.releases.append(release)
        self._orch._inbound_replay_task = asyncio.get_running_loop().create_task(
            asyncio.wait_for(release.wait(), _CEILING_S)
        )

    async def finish(self) -> None:
        """Let the newest pass end; its done callbacks have run on return."""
        self.releases[-1].set()
        await asyncio.wait_for(self._orch._inbound_replay_task, _CEILING_S)


def _stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(after_connect, "shutdown_event", SimpleNamespace(is_set=lambda: True))


class _Me:
    wa_id = "447700900111"

    def matches(self, jid: str) -> bool:
        return False


class _StubClient:
    """Connects in the background; a send before ``connected`` raises."""

    def __init__(self, db_path: str) -> None:
        self.state = "connecting"
        self.connect_failed = False
        self.on_state_change: Any = None
        self.me = _Me()
        self.sent: list[tuple[str, str]] = []
        self.refused = 0  # sends tried while not connected

    @property
    def is_connected(self) -> bool:
        return self.state == STATE_CONNECTED

    async def connect(self) -> None:
        return None  # the attempt is underway; ``connected`` arrives later

    def report(self, state: str) -> None:
        self.state = state
        if self.on_state_change is not None:
            self.on_state_change(state, "")

    async def send_text(self, jid: str, text: str, **_kw: Any) -> list[str]:
        if not self.is_connected:
            self.refused += 1
            raise RuntimeError("websocket not connected")
        self.sent.append((jid, text))
        return [f"id-{len(self.sent)}"]


class _State:
    def __init__(self) -> None:
        self.channel_transports: dict[str, Any] = {}
        self.whatsapp_connected = False
        self.whatsapp_connect_failed = False
        self.whatsapp_connect_error = ""

    def register_channel_transport(self, transport: Any) -> None:
        self.channel_transports[transport.channel_type] = transport


class _Orch:
    _schedule_inbound_replay = GatewayOrchestrator._schedule_inbound_replay
    _replay_spooled_inbound = GatewayOrchestrator._replay_spooled_inbound

    def __init__(self, state: _State) -> None:
        self._whatsapp_enabled = True
        self._approval_mode = None
        self.sessions = SimpleNamespace()
        self.ctx_builder = SimpleNamespace(hooks=None)
        self.conv_log = None
        self.dashboard_state = state
        self.slack = None
        self._inbound_replay_task: asyncio.Task[None] | None = None
        self._channel_transports_started = False
        self._cfg = SimpleNamespace(
            agent=SimpleNamespace(default_agent="", approval_mode="interactive"),
            whatsapp=SimpleNamespace(
                db_path="", dm_policy="allowlist", allowed_wa_ids=["447700900000"], groups=[]
            ),
            messaging=SimpleNamespace(idle_reset_minutes=0, daily_reset_hour=-1, dm_scope="user"),
        )


@pytest.fixture()
def spool_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(S, "data_home", lambda: tmp_path)
    monkeypatch.setattr(gw, "data_home", lambda: tmp_path)
    monkeypatch.setattr(gw, "neonize_available", lambda: True)
    monkeypatch.setattr(gw, "WhatsAppClient", _StubClient)
    return tmp_path / "inbound-spool" / "refused.jsonl"


def _entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.mark.asyncio
async def test_a_spooled_whatsapp_message_is_noticed_once_the_client_is_up(
    spool_home: Path,
) -> None:
    assert await spool_refused_turn(
        channel_type="whatsapp",
        route=InboundRoute(
            conversation_id=_PEER,
            text="deploy the hotfix",
            user_id="447700900000",
            message_id="m-1",
        ),
    )
    assert len(_entries(spool_home)) == 1

    orch = _Orch(_State())
    client = await maybe_start_whatsapp(orch)  # type: ignore[arg-type]
    assert isinstance(client, _StubClient)
    # Boot, in channel_boot's order.
    orch._channel_transports_started = True
    orch._schedule_inbound_replay()
    boot_pass = orch._inbound_replay_task
    assert boot_pass is not None
    await asyncio.wait_for(boot_pass, _CEILING_S)

    # The boot pass ran before the client was up: nothing sent, entry kept.
    assert client.sent == []
    assert len(_entries(spool_home)) == 1

    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    latest = orch._inbound_replay_task
    assert latest is not None
    await asyncio.wait_for(latest, _CEILING_S)

    assert len(client.sent) == 1, (
        "the spooled WhatsApp message was never noticed once the client connected; "
        f"entries left: {len(_entries(spool_home))}"
    )
    assert client.sent[0][0] == _PEER and "deploy the hotfix" in client.sent[0][1]
    assert _entries(spool_home) == []


async def _drain_threadsafe_callbacks() -> None:
    """Return once everything scheduled with ``call_soon_threadsafe`` so far has run."""
    loop = asyncio.get_running_loop()
    marker: asyncio.Future[None] = loop.create_future()
    loop.call_soon_threadsafe(marker.set_result, None)
    await asyncio.wait_for(marker, _CEILING_S)
    # ``connected`` also starts the configured-group check; finish it here so no
    # task outlives the test's loop.
    checks = [t for t in asyncio.all_tasks() if t.get_name() == "whatsapp-group-check"]
    await asyncio.wait_for(asyncio.gather(*checks), _CEILING_S)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("transports_started", "admission_closed", "stopping"),
    [
        pytest.param(False, False, False, id="channels-still-starting"),
        pytest.param(True, True, False, id="admission-closed"),
        pytest.param(True, False, True, id="gateway-stopping"),
    ],
)
async def test_a_connection_that_cannot_notice_starts_no_extra_pass(
    spool_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    transports_started: bool,
    admission_closed: bool,
    stopping: bool,
) -> None:
    """A ``connected`` transition schedules nothing of its own while the channels
    are still starting (the boot pass, which runs after it, owns that replay),
    while the gateway is stopping (shutdown has already cancelled the pass, and
    turn admission closes only later in the drain), or while turn admission is
    closed for an update pause (the update resume runs its own pass on
    reopening)."""
    orch = _Orch(_State())
    orch._channel_transports_started = transports_started
    orch.sessions = SimpleNamespace(admission_closed=admission_closed)
    client = await maybe_start_whatsapp(orch)  # type: ignore[arg-type]
    assert isinstance(client, _StubClient)
    if stopping:
        _stopping(monkeypatch)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert orch._inbound_replay_task is None


@pytest.mark.asyncio
async def test_a_connection_lost_before_boot_finishes_is_retried_on_the_next_one(
    spool_home: Path,
) -> None:
    """A ``connected`` transition while the channels are still starting does not
    use up the extra pass: when that connection drops before the boot pass and
    the next one comes up after it, that next one schedules the pass, and only
    once."""
    orch = _Orch(_State())
    passes = _PassRecorder(orch)
    orch._schedule_inbound_replay = passes  # type: ignore[method-assign]
    client = await maybe_start_whatsapp(orch)  # type: ignore[arg-type]
    assert isinstance(client, _StubClient)
    client.report(STATE_CONNECTED)  # up while the channels are still starting
    client.report(STATE_ERROR)  # down before the boot pass
    await _drain_threadsafe_callbacks()
    orch._channel_transports_started = True
    assert passes.releases == []
    client.report(STATE_CONNECTED)  # up again after the boot pass
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 1
    await passes.finish()
    client.report(STATE_ERROR)
    client.report(STATE_CONNECTED)  # a later reconnect schedules nothing more
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 1


@pytest.mark.asyncio
async def test_a_connection_dropped_while_the_pass_runs_is_owed_another_pass(
    spool_home: Path,
) -> None:
    """The pass that ran while the client dropped may have failed its sends, so
    the next connection runs it again; one that ran with the client up the whole
    time ends the debt. A reconnect that lands while the pass still runs gets its
    pass as soon as that one ends."""
    orch = _Orch(_State())
    passes = _PassRecorder(orch)
    orch._schedule_inbound_replay = passes  # type: ignore[method-assign]
    orch._channel_transports_started = True
    client = await maybe_start_whatsapp(orch)  # type: ignore[arg-type]
    assert isinstance(client, _StubClient)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 1
    client.report(STATE_ERROR)  # drops while the pass runs
    await _drain_threadsafe_callbacks()
    await passes.finish()
    assert len(passes.releases) == 1
    client.report(STATE_CONNECTED)  # the next connection runs it again
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 2
    client.report(STATE_ERROR)  # drops and comes back while that pass runs
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 2
    await passes.finish()
    assert len(passes.releases) == 3
    await passes.finish()  # up the whole time: the debt is paid
    client.report(STATE_ERROR)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 3


async def _spool_one() -> None:
    assert await spool_refused_turn(
        channel_type="whatsapp",
        route=InboundRoute(
            conversation_id=_PEER,
            text="deploy the hotfix",
            user_id="447700900000",
            message_id="m-1",
        ),
    )


async def _boot(orch: _Orch) -> tuple[_StubClient, asyncio.Task[None]]:
    """channel_boot's order: start the channel, mark the transports started, run the pass."""
    client = await maybe_start_whatsapp(orch)  # type: ignore[arg-type]
    assert isinstance(client, _StubClient)
    orch._channel_transports_started = True
    orch._schedule_inbound_replay()
    boot_pass = orch._inbound_replay_task
    assert boot_pass is not None
    await asyncio.wait_for(boot_pass, _CEILING_S)
    return client, boot_pass


@pytest.mark.asyncio
async def test_failed_tries_then_a_connection_notice_once_and_reconnects_add_none(
    spool_home: Path,
) -> None:
    await _spool_one()
    orch = _Orch(_State())
    client, boot_pass = await _boot(orch)
    for _ in range(3):  # failed tries before the first connection
        client.report(STATE_ERROR)
    await _drain_threadsafe_callbacks()
    assert orch._inbound_replay_task is boot_pass
    assert len(_entries(spool_home)) == 1

    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    connect_pass = orch._inbound_replay_task
    assert connect_pass is not None and connect_pass is not boot_pass
    await asyncio.wait_for(connect_pass, _CEILING_S)
    assert len(client.sent) == 1
    assert _entries(spool_home) == []

    client.report(STATE_ERROR)  # a later drop and reconnect
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert orch._inbound_replay_task is connect_pass
    assert len(client.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "retry_after_pass", [False, True], ids=["down-through-the-pass", "failed-retry-after-the-pass"]
)
async def test_a_resume_pass_that_ran_while_down_is_owed_on_the_next_connection(
    spool_home: Path, retry_after_pass: bool
) -> None:
    """After a paid pass, the update resume's own pass can still run while the client
    is down: its send fails and the entry is kept, so the next connection owes the
    pass again, once."""
    orch = _Orch(_State())
    client, _boot_pass = await _boot(orch)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    paid = orch._inbound_replay_task
    assert paid is not None
    await asyncio.wait_for(paid, _CEILING_S)  # up the whole time: the debt is paid
    await _spool_one()  # an update pause refuses a message
    client.report(STATE_ERROR)  # and the client drops before admission reopens
    await _drain_threadsafe_callbacks()
    orch._schedule_inbound_replay()  # the update resume's pass
    resume_pass = orch._inbound_replay_task
    assert resume_pass is not None and resume_pass is not paid
    await asyncio.wait_for(resume_pass, _CEILING_S)
    # It tried the send and the down client refused it, so the entry is kept.
    assert client.refused == 1 and client.sent == [] and len(_entries(spool_home)) == 1
    if retry_after_pass:
        client.report(STATE_ERROR)  # one more failed try after that pass ended
        await _drain_threadsafe_callbacks()

    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    latest = orch._inbound_replay_task
    assert (
        latest is not None and latest is not resume_pass
    ), f"the reconnect after the resume pass ran no pass; entries left: {len(_entries(spool_home))}"
    await asyncio.wait_for(latest, _CEILING_S)
    assert len(client.sent) == 1 and "deploy the hotfix" in client.sent[0][1]
    assert _entries(spool_home) == []

    client.report(STATE_CONNECTED)  # a repeated report, then a drop with no pass since
    client.report(STATE_ERROR)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert orch._inbound_replay_task is latest
    assert len(client.sent) == 1


@pytest.mark.asyncio
async def test_a_drop_while_another_pass_runs_owes_one_more_after_the_debt_was_paid(
    spool_home: Path,
) -> None:
    """A pass the debt did not schedule may also have failed its sends if the client
    dropped while it ran; one that ran with the client up the whole time owes nothing."""
    orch = _Orch(_State())
    passes = _PassRecorder(orch)
    orch._schedule_inbound_replay = passes  # type: ignore[method-assign]
    orch._channel_transports_started = True
    client = await maybe_start_whatsapp(orch)  # type: ignore[arg-type]
    assert isinstance(client, _StubClient)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    await passes.finish()  # the debt is paid
    orch._schedule_inbound_replay()  # another pass, with the client up the whole time
    await passes.finish()
    client.report(STATE_ERROR)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 2
    orch._schedule_inbound_replay()  # another pass, and the client drops while it runs
    client.report(STATE_ERROR)
    await _drain_threadsafe_callbacks()
    await passes.finish()
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 4
    await passes.finish()  # up the whole time: paid again
    client.report(STATE_ERROR)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 4


@pytest.mark.asyncio
async def test_a_connection_that_never_comes_up_before_shutdown_keeps_the_entry(
    spool_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No connection before the stop: nothing is sent, the entry stays on disk for
    the next start, and a ``connected`` that lands during the stop runs no pass."""
    await _spool_one()
    orch = _Orch(_State())
    client, boot_pass = await _boot(orch)
    _stopping(monkeypatch)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert orch._inbound_replay_task is boot_pass
    assert client.sent == []
    assert len(_entries(spool_home)) == 1


@pytest.mark.asyncio
async def test_a_restart_with_no_waiting_message_sends_no_notice(spool_home: Path) -> None:
    orch = _Orch(_State())
    client, boot_pass = await _boot(orch)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    connect_pass = orch._inbound_replay_task
    assert connect_pass is not None and connect_pass is not boot_pass
    await asyncio.wait_for(connect_pass, _CEILING_S)
    assert client.sent == []
    assert _entries(spool_home) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("dropped", [False, True], ids=["up-the-whole-time", "dropped"])
async def test_a_pass_the_stop_cancels_schedules_nothing_after_it(
    spool_home: Path, monkeypatch: pytest.MonkeyPatch, dropped: bool
) -> None:
    """``_shutdown`` cancels the pass with the gateway already stopping: whether
    or not the client dropped during it, nothing is scheduled after it."""
    orch = _Orch(_State())
    passes = _PassRecorder(orch)
    orch._schedule_inbound_replay = passes  # type: ignore[method-assign]
    orch._channel_transports_started = True
    client = await maybe_start_whatsapp(orch)  # type: ignore[arg-type]
    assert isinstance(client, _StubClient)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 1
    if dropped:
        client.report(STATE_ERROR)
        client.report(STATE_CONNECTED)
        await _drain_threadsafe_callbacks()
    _stopping(monkeypatch)
    task = orch._inbound_replay_task
    assert task is not None
    task.cancel()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), _CEILING_S)
    client.report(STATE_ERROR)
    client.report(STATE_CONNECTED)
    await _drain_threadsafe_callbacks()
    assert len(passes.releases) == 1
