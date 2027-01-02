"""Connected computers: a local Off whose revoke write fails is never undone.

The local Off revokes every active grant in the vault (``revoke_all``). When
that write fails, the Off must still hold: no saved grant may start again when
the switch comes back on until the Off has been recorded.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from types import SimpleNamespace

import pytest

from kiro_crew.connected_computers import broker as broker_mod
from kiro_crew.connected_computers import controller as controller_mod
from kiro_crew.connected_computers import disable
from kiro_crew.connected_computers import enroll as enroll_mod
from kiro_crew.connected_computers.controller import ELSEWHERE_STATE, LocalController
from kiro_crew.connected_computers.local_store import Grant, LocalGrantStore, new_grant_id
from kiro_crew.connected_computers.share import connection_coordinates
from kiro_crew.connected_computers.vault_doc import VaultDocError
from kiro_crew.secrets.vault import SecretVault
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.asyncio

OWED_STATE = "turned off (not yet saved)"
#: The vault's write error, as distinct from its read error.
UNSAVED = "could not be saved"


class _MemoryProtector:
    backend = "test"

    def __init__(self) -> None:
        self.key: bytes | None = None

    def load(self):
        return self.key

    def save(self, key: bytes) -> None:
        self.key = bytes(key)


class _Broker:
    async def shutdown_all(self, why: str) -> int:
        return 0


class _Switch:
    """The local switch, and an event a running connector stops on."""

    def __init__(self) -> None:
        self.on = True
        self.turned_off = asyncio.Event()

    def set(self, on: bool) -> None:
        self.on = on
        if on:
            self.turned_off.clear()
        else:
            self.turned_off.set()


class _Vault(SecretVault):
    """A real vault whose writes fail while ``writable`` is False (the issue's step 2).

    The write itself raises, which holds on any runner, root included; reads
    and every write outside the failure stay real.
    """

    writable = True

    def set_if_revision_sync(self, name: str, value: str, revision: str | None) -> str | None:
        if not self.writable:
            raise PermissionError(13, "Permission denied", name)
        return super().set_if_revision_sync(name, value, revision)


class _Remote:
    """The remote gateway of a queued revoke: each revoke it is sent, and whether it answers."""

    def __init__(self) -> None:
        self.instance = SimpleNamespace()
        self.reachable = True
        self.sent: list[str] = []

    async def forget(self, instance: object, *, device_id: str, **_: object) -> None:
        self.sent.append(device_id)
        if not self.reachable:
            raise ConnectionError("the remote gateway is unreachable")


class _HeldElsewhere:
    """This computer's controller lock while the desktop host holds it."""

    def acquire(self) -> bool:
        return False

    def release(self) -> None:
        return None


@pytest.fixture
def vault_dir(tmp_path):
    return tmp_path / "local-vault"


@pytest.fixture
def vault(vault_dir):
    return _Vault(vault_dir)


@pytest.fixture
def switch(monkeypatch):
    state = _Switch()
    monkeypatch.setattr(disable, "local_switch", lambda cfg=None: state.on)
    monkeypatch.setattr(disable, "_STARTUP_TASK", None)
    monkeypatch.setattr(broker_mod, "get_broker", lambda: _Broker())
    return state


@pytest.fixture
def remote(monkeypatch):
    gateway = _Remote()
    monkeypatch.setattr(enroll_mod, "forget", gateway.forget)
    return gateway


def _grant() -> Grant:
    return Grant(
        grant_id=new_grant_id(),
        instance_id="inst-1",
        gateway_id="gw-inst-1",
        gateway_label="remote",
        device_id="laptop",
        root="/work/proj",
        credential="cred-inst-1.signature",
        credential_expires=4_000_000_000.0,
        peer_key="ab" * 32,
    )


def _controller(
    vault: _Vault, switch: _Switch, starts: list, lock=None, remote: _Remote | None = None
) -> LocalController:
    store = LocalGrantStore(vault, protector=_MemoryProtector())

    async def switch_state():
        return switch.on

    controller = LocalController(
        store,
        instance_lookup=lambda _id: remote.instance if remote is not None else None,
        enabled=lambda: switch.on,
        switch_state=switch_state,
        lock=lock,
    )

    def run_grant(grant: Grant):
        # Stands in for the connector: one dial per start, recorded when the
        # reconcile starts it; it runs until the switch reads off, as
        # ``_run_grant`` does through ``_still_active``.
        starts.append(grant.grant_id)
        return switch.turned_off.wait()

    controller._run_grant = run_grant  # type: ignore[method-assign,assignment]
    return controller


def _states(controller: LocalController) -> list[str]:
    return [row["state"] for row in controller.status()]


async def _connectors_ended(controller: LocalController) -> None:
    await async_wait_until(lambda: all(t.done() for t in controller._tasks.values()))


async def _failed_off(controller: LocalController, vault: _Vault, switch: _Switch) -> None:
    """Steps 2-3: the vault cannot be written; the switch goes off."""
    vault.writable = False
    switch.set(False)
    with contextlib.suppress(VaultDocError):
        await asyncio.wait_for(disable.turn_off(), FALLBACK_TIMEOUT_SECS)
    await _connectors_ended(controller)


async def test_a_failed_off_does_not_come_back_when_switched_on_in_the_same_gateway(
    monkeypatch, vault, switch
):
    starts: list[str] = []
    controller = _controller(vault, switch, starts)
    grant = controller.store.add(_grant())
    monkeypatch.setattr(controller_mod, "get_controller", lambda: controller)
    await controller.reconcile()
    assert starts == [grant.grant_id]

    await _failed_off(controller, vault, switch)
    assert [g.grant_id for g in controller.store.active()] == [grant.grant_id]
    assert _states(controller) == [OWED_STATE]

    # Steps 4-5: the switch goes back on, the vault still unwritable. The
    # re-enable's own revoke fails, so it starts nothing; the running
    # controller's next reconcile is what must not start the grant either.
    switch.set(True)
    with contextlib.suppress(VaultDocError):
        await asyncio.wait_for(disable._start_local(), FALLBACK_TIMEOUT_SECS)
    try:
        with contextlib.suppress(VaultDocError):
            await controller.reconcile()
        assert starts == [
            grant.grant_id
        ], f"the grant the Off ended started again with no new consent: {starts}"
        # Once the vault can be written, the owed Off is saved; still no start.
        vault.writable = True
        await controller.reconcile()
        assert controller.store.active() == []
        assert starts == [grant.grant_id]
    finally:
        await controller.shutdown()


async def test_an_off_that_fails_while_a_reconcile_reads_the_grants_starts_nothing(
    monkeypatch, vault, switch
):
    starts: list[str] = []
    controller = _controller(vault, switch, starts)
    grant = controller.store.add(_grant())
    read = threading.Event()
    resume = threading.Event()
    real_active = controller.store.active

    def active() -> list[Grant]:
        # The reconcile has read the grant; the owner's Off lands before it resumes.
        rows = real_active()
        read.set()
        resume.wait(FALLBACK_TIMEOUT_SECS)
        return rows

    monkeypatch.setattr(controller.store, "active", active)
    reconcile = asyncio.ensure_future(controller.reconcile())
    try:
        await async_wait_until(read.is_set, describe=lambda: "the reconcile never read the grants")
        vault.writable = False
        # The preview's own Off route (``api_local_off``), the switch still on.
        with pytest.raises(VaultDocError):
            await controller.off()
        resume.set()
        await asyncio.wait_for(reconcile, FALLBACK_TIMEOUT_SECS)
        assert starts == [], f"a connector started after the Off failed: {starts}"
        # A connector already dialling asks this before each dial and each session.
        assert await asyncio.to_thread(controller._still_active, grant.grant_id) is False

        vault.writable = True
        await controller.reconcile()
        assert controller.store.active() == []
        assert starts == []
    finally:
        resume.set()
        await controller.shutdown()


async def test_a_failed_off_shows_the_connector_another_process_still_runs(vault, switch):
    starts: list[str] = []
    controller = _controller(vault, switch, starts, lock=_HeldElsewhere())
    controller.store.add(_grant())
    try:
        await controller.reconcile()
        assert controller.elsewhere and starts == []
        vault.writable = False
        with pytest.raises(VaultDocError):
            await controller.off()
        # The desktop host read no Off from the vault, so its connector still runs.
        assert _states(controller) == [ELSEWHERE_STATE]
        with pytest.raises(VaultDocError):
            await controller.reconcile()
        assert _states(controller) == [ELSEWHERE_STATE]
    finally:
        await controller.shutdown()


async def test_a_share_saved_while_an_off_is_owed_ends_revoked_and_never_starts(vault, switch):
    starts: list[str] = []
    controller = _controller(vault, switch, starts)
    first = controller.store.add(_grant())
    try:
        await controller.reconcile()
        vault.writable = False
        with pytest.raises(VaultDocError):
            await controller.off()
        vault.writable = True
        # A consent whose grant is saved before the next tick: the retried Off ends it too.
        controller.store.add(_grant())
        await controller.reconcile()
        assert controller.store.active() == []
        assert starts == [first.grant_id]
        assert set(_states(controller)) == {"revoked"}
    finally:
        await controller.shutdown()


def _queue_revoke(controller: LocalController, remote: _Remote) -> None:
    """A revoke of an earlier share on ``remote``, queued and due."""
    controller.store.queue_forget(
        "inst-2",
        "gw-inst-2",
        "desktop",
        coordinates=connection_coordinates(remote.instance),
        fingerprint="cd" * 32,
    )


def _queued(controller: LocalController) -> list[str]:
    return [p.device_id for p in controller.store.pending_forgets()]


async def _failed_retry(
    controller: LocalController, vault: _Vault, switch: _Switch, on: bool = True
) -> None:
    """An Off fails on its write; the next reconcile retries it and raises the write error."""
    vault.writable = False
    with pytest.raises(VaultDocError, match=UNSAVED):
        await controller.off()
    switch.set(on)
    with pytest.raises(VaultDocError, match=UNSAVED):
        await controller.reconcile()
    drain = controller._drain_task
    if drain is not None:
        # Its acknowledgment and its back-off are vault writes, which fail here.
        with contextlib.suppress(VaultDocError):
            await asyncio.wait_for(drain, FALLBACK_TIMEOUT_SECS)


@pytest.mark.parametrize("on", [True, False], ids=["switch-on", "switch-off"])
async def test_a_failed_off_retry_still_sends_a_revoke_that_is_due(vault, switch, remote, on):
    starts: list[str] = []
    controller = _controller(vault, switch, starts, remote=remote)
    grant = controller.store.add(_grant())
    try:
        await controller.reconcile()
        _queue_revoke(controller, remote)
        await _failed_retry(controller, vault, switch, on)
        assert remote.sent == ["desktop"], "the reachable remote was not sent its due revoke"
        assert starts == [grant.grant_id]
        # The acknowledgment was not saved, so the revoke stays queued until it can be.
        assert _queued(controller) == ["desktop"]
        vault.writable = True
        await controller.reconcile()
        await controller.drain_pending()
        assert "desktop" not in _queued(controller)
        assert controller.store.active() == []
        assert starts == [grant.grant_id]
    finally:
        await controller.shutdown()


async def test_a_failed_off_retry_with_no_revoke_due_sends_nothing(vault, switch, remote):
    starts: list[str] = []
    controller = _controller(vault, switch, starts, remote=remote)
    grant = controller.store.add(_grant())
    try:
        await controller.reconcile()
        _queue_revoke(controller, remote)
        # One failed try: the next is due after the back-off.
        controller.store.forget_failed(controller.store.pending_forgets()[0])
        await _failed_retry(controller, vault, switch)
        assert controller._drain_task is None
        assert remote.sent == []
        assert starts == [grant.grant_id]
    finally:
        await controller.shutdown()


async def test_a_failed_off_retry_raises_the_write_error_when_the_queue_is_unreadable(
    monkeypatch, vault, switch, remote
):
    starts: list[str] = []
    controller = _controller(vault, switch, starts, remote=remote)
    grant = controller.store.add(_grant())

    def unreadable() -> list:
        raise VaultDocError("connected computers state is unreadable")

    try:
        await controller.reconcile()
        _queue_revoke(controller, remote)
        monkeypatch.setattr(controller.store, "pending_forgets", unreadable)
        await _failed_retry(controller, vault, switch)
        assert remote.sent == []
        assert starts == [grant.grant_id]
    finally:
        await controller.shutdown()


async def test_a_failed_off_retry_tries_a_due_revoke_whose_remote_is_unreachable(
    vault, switch, remote
):
    starts: list[str] = []
    controller = _controller(vault, switch, starts, remote=remote)
    grant = controller.store.add(_grant())
    remote.reachable = False
    try:
        await controller.reconcile()
        _queue_revoke(controller, remote)
        await _failed_retry(controller, vault, switch)
        assert remote.sent == ["desktop"]
        assert _queued(controller) == ["desktop"]
        assert starts == [grant.grant_id]
    finally:
        await controller.shutdown()


@pytest.mark.xfail(strict=True, reason="GH #50910: needs a durable Off record outside the vault")
async def test_a_failed_off_does_not_come_back_after_a_gateway_restart(
    monkeypatch, vault_dir, vault, switch
):
    starts: list[str] = []
    first = _controller(vault, switch, starts)
    first.store.add(_grant())
    monkeypatch.setattr(controller_mod, "get_controller", lambda: first)
    await first.reconcile()

    await _failed_off(first, vault, switch)
    await first.shutdown()  # the gateway stops; grants are kept

    # The vault is writable again; the gateway starts with the switch on.
    switch.set(True)
    restarted: list[str] = []
    second = _controller(_Vault(vault_dir), switch, restarted)
    monkeypatch.setattr(controller_mod, "get_controller", lambda: second)
    try:
        assert await disable._settle_startup() is True
        await second.reconcile()
        assert (
            restarted == []
        ), f"the grant the Off ended started again with no new consent: {restarted}"
    finally:
        await second.shutdown()
