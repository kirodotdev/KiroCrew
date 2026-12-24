"""Connected computers: a local Off whose revoke write fails is never undone.

The local Off revokes every active grant in the vault (``revoke_all``). When
that write fails, the Off must still hold: no saved grant may start again when
the switch comes back on until the Off has been recorded.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
from pathlib import Path

import pytest

from kiro_crew.connected_computers import broker as broker_mod
from kiro_crew.connected_computers import controller as controller_mod
from kiro_crew.connected_computers import disable
from kiro_crew.connected_computers.controller import LocalController
from kiro_crew.connected_computers.local_store import Grant, LocalGrantStore, new_grant_id
from kiro_crew.connected_computers.vault_doc import VaultDocError
from kiro_crew.secrets.vault import SecretVault
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.asyncio


class _MemoryProtector:
    backend = "test"

    def __init__(self) -> None:
        self.key = None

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


def _set_writable(root: Path, writable: bool) -> None:
    """The vault folder (and what is in it) read-only, as the issue's step 2."""
    mode = 0o755 if writable else 0o555
    for path in [root, *root.rglob("*")]:
        if path.is_dir():
            os.chmod(path, mode)
        else:
            os.chmod(path, stat.S_IRUSR | (stat.S_IWUSR if writable else 0))


@pytest.fixture
def vault_dir(tmp_path):
    root = tmp_path / "local-vault"
    yield root
    if root.exists():
        _set_writable(root, True)


@pytest.fixture
def switch(monkeypatch):
    state = _Switch()
    monkeypatch.setattr(disable, "local_switch", lambda cfg=None: state.on)
    monkeypatch.setattr(disable, "_STARTUP_TASK", None)
    monkeypatch.setattr(broker_mod, "get_broker", lambda: _Broker())
    return state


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


def _controller(vault_dir: Path, switch: _Switch, starts: list) -> LocalController:
    store = LocalGrantStore(SecretVault(vault_dir), protector=_MemoryProtector())

    async def switch_state():
        return switch.on

    controller = LocalController(
        store,
        instance_lookup=lambda _id: None,
        enabled=lambda: switch.on,
        switch_state=switch_state,
    )

    def run_grant(grant: Grant):
        # Stands in for the connector: one dial per start, recorded when the
        # reconcile starts it; it runs until the switch reads off, as
        # ``_run_grant`` does through ``_still_active``.
        starts.append(grant.grant_id)
        return switch.turned_off.wait()

    controller._run_grant = run_grant  # type: ignore[method-assign,assignment]
    return controller


async def _connectors_ended(controller: LocalController) -> None:
    await async_wait_until(lambda: all(t.done() for t in controller._tasks.values()))


async def _failed_off(controller: LocalController, vault_dir: Path, switch: _Switch) -> None:
    """Steps 2-3: the vault cannot be written; the switch goes off."""
    _set_writable(vault_dir, False)
    switch.set(False)
    with contextlib.suppress(VaultDocError):
        await asyncio.wait_for(disable.turn_off(), FALLBACK_TIMEOUT_SECS)
    await _connectors_ended(controller)


async def test_a_failed_off_does_not_come_back_when_switched_on_in_the_same_gateway(
    monkeypatch, vault_dir, switch
):
    starts: list[str] = []
    controller = _controller(vault_dir, switch, starts)
    grant = controller.store.add(_grant())
    monkeypatch.setattr(controller_mod, "get_controller", lambda: controller)
    await controller.reconcile()
    assert starts == [grant.grant_id]

    await _failed_off(controller, vault_dir, switch)
    assert [g.grant_id for g in controller.store.active()] == [grant.grant_id]
    assert [row["state"] for row in controller.status()] == ["turned off (not yet saved)"]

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
        _set_writable(vault_dir, True)
        await controller.reconcile()
        assert controller.store.active() == []
        assert starts == [grant.grant_id]
    finally:
        await controller.shutdown()


@pytest.mark.xfail(strict=True, reason="GH #50910: needs a durable Off record outside the vault")
async def test_a_failed_off_does_not_come_back_after_a_gateway_restart(
    monkeypatch, vault_dir, switch
):
    starts: list[str] = []
    first = _controller(vault_dir, switch, starts)
    first.store.add(_grant())
    monkeypatch.setattr(controller_mod, "get_controller", lambda: first)
    await first.reconcile()

    await _failed_off(first, vault_dir, switch)
    await first.shutdown()  # the gateway stops; grants are kept

    # The vault is writable again; the gateway starts with the switch on.
    _set_writable(vault_dir, True)
    switch.set(True)
    restarted: list[str] = []
    second = _controller(vault_dir, switch, restarted)
    monkeypatch.setattr(controller_mod, "get_controller", lambda: second)
    try:
        assert await disable._settle_startup() is True
        await second.reconcile()
        assert (
            restarted == []
        ), f"the grant the Off ended started again with no new consent: {restarted}"
    finally:
        await second.shutdown()
