"""The cutover's entry point (``gateway_cutover.cutover.make_live``), without Dev Fleet.

``make_live`` checks its target with the gateway's own check unless its caller passes
another, refuses ``wrong_process`` in a process that installed a pointer provider
(whose pointer is hidden), refuses ``busy`` while a removal lease lives, and refuses
``restart_pending`` once a cutover has committed, before it reads any target. The
restart behind it refuses while either holds.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from kiro_crew.gateway_cutover import cutover, leases, target


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(leases, "_REMOVAL_LEASES", {})
    _floor_monkeypatch.setattr(leases, "_POD_STARTS", {})
    _floor_monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", False)


@pytest.fixture
def core_check(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    check = AsyncMock(return_value=(None, "no_live_checkout", "no repository"))
    monkeypatch.setattr(target, "verify_cutover_target", check)
    return check


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [True, False])
async def test_the_gateways_own_check_decides_the_target(dry_run: bool, core_check) -> None:
    result = await cutover.make_live("/wt/feat", dry_run)
    assert result == {"ok": False, "code": "no_live_checkout", "error": "no repository"}
    core_check.assert_awaited_once_with("/wt/feat")


@pytest.mark.asyncio
async def test_a_callers_own_check_replaces_it(core_check) -> None:
    own = AsyncMock(return_value=(None, "unknown_path", "not one of ours"))
    result = await cutover.make_live("/wt/feat", True, target_check=own)
    assert result["code"] == "unknown_path"
    own.assert_awaited_once_with("/wt/feat")
    core_check.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_process_with_a_pointer_provider_never_cuts_over(core_check) -> None:
    provider = AsyncMock(side_effect=AssertionError("must not be consulted"))
    cutover.install_pointer_provider(provider)
    try:
        result = await cutover.make_live("/wt/feat", True)
    finally:
        cutover.install_pointer_provider(None)
    assert result["code"] == "wrong_process"
    assert "gateway process" in result["error"]
    core_check.assert_not_awaited()
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_live_lease_refuses_the_cutover_but_not_its_preview(core_check) -> None:
    token = cutover.acquire_removal_lease("/wt/being-removed")
    assert token is not None
    assert (await cutover.make_live("/wt/feat"))["code"] == "busy"
    core_check.assert_not_awaited()
    assert (await cutover.make_live("/wt/feat", True))["code"] == "no_live_checkout"
    leases.release_removal_lease(token)


@pytest.mark.asyncio
async def test_a_committed_cutover_refuses_before_any_target_is_read(
    core_check, monkeypatch
) -> None:
    monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", True)
    assert (await cutover.make_live("/wt/feat", True))["code"] == "restart_pending"
    core_check.assert_not_awaited()
    assert cutover.acquire_removal_lease("/wt/a") is None


@pytest.mark.asyncio
async def test_the_restart_refuses_while_a_removal_or_cutover_holds_it(monkeypatch) -> None:
    def _no_backend() -> None:
        raise AssertionError("the service backend must not be consulted")

    from kiro_crew.gateway_cutover import service

    monkeypatch.setattr(service, "_gateway_backend", _no_backend)
    token = cutover.acquire_removal_lease("/wt/being-removed")
    result = await cutover._restart_gateway()
    assert result["ok"] is False and "removal is in progress" in result["error"]
    leases.release_removal_lease(token or "")
    monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", True)
    result = await cutover._restart_gateway()
    assert result["ok"] is False and "cutover is in progress" in result["error"]


@pytest.mark.asyncio
async def test_a_target_check_that_accepts_reaches_the_cutover_checks(
    tmp_path, monkeypatch
) -> None:
    """An accepted target that has since gone is refused ``missing_path``, not cut over."""
    gone = tmp_path / "gone"
    accept = AsyncMock(return_value=(Path(gone), "", ""))
    result = await cutover.make_live(str(gone), True, target_check=accept)
    assert result["code"] == "missing_path"
