"""``ctx.checkout_start_reservation``: an in-process start held against removal leases.

Seam level 57. A removal of a checkout holds a lease on the gateway's lease route; a start
that runs from the same checkout in the gateway must not begin while one names it, and no
lease may be taken while it runs. What is pinned: the lease registry's own reservation
(check and record in one step, released however the block exits, counted per start); the
grant is the lease route's exact entry, read on every call, and anything else yields
``False`` with nothing recorded; every call writes one row; and the path is checked as the
lease route checks its field. The pin tool's count of the seam at level 57 is pinned with
the other context seams in ``test_builtin_adoption_pins.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import checkout_start_sdk as sdk
from kiro_crew.apps import core_route_grants
from kiro_crew.apps.context import AppContext
from kiro_crew.gateway_cutover import cutover, leases

APP = "fixture-starter"


@pytest.fixture(autouse=True)
def _empty_registries(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(leases, "_POD_STARTS", {})
    _floor_monkeypatch.setattr(leases, "_REMOVAL_LEASES", {})
    _floor_monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", False)
    from kiro_crew import restart_pending

    _floor_monkeypatch.setattr(restart_pending, "held", lambda: False)


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **row: Any) -> None:
            seen.append(row)

    import kiro_crew.sel as sel_mod

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    return seen


@pytest.fixture
def granted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    asked: list[tuple[str, str]] = []

    def _holds(name: str, path: str) -> bool:
        asked.append((name, path))
        return True

    monkeypatch.setattr(core_route_grants, "app_holds_exact_entry", _holds)
    return asked


def _ctx(tmp_path: Path) -> AppContext:
    return AppContext(name=APP, data_dir=tmp_path)


@pytest.mark.asyncio
async def test_a_granted_start_holds_off_a_removal_lease_until_it_ends(
    tmp_path: Path, granted: list[tuple[str, str]], rows: list[dict[str, Any]]
) -> None:
    checkout = str(tmp_path / "wt")
    async with _ctx(tmp_path).checkout_start_reservation(checkout) as reserved:
        assert reserved is True
        assert leases._POD_STARTS == {leases._worktree_key(checkout): 1}
        assert cutover.acquire_removal_lease(checkout) is None
    assert leases._POD_STARTS == {}
    assert cutover.acquire_removal_lease(checkout) is not None
    assert granted == [(APP, sdk.LEASE_ROUTE)]
    assert [(r["operation"], r["outcome"]) for r in rows] == [
        (f"{APP}.checkout_start_reservation", "granted")
    ]


@pytest.mark.asyncio
async def test_a_live_lease_refuses_the_start_and_records_nothing(
    tmp_path: Path, granted: list[tuple[str, str]], rows: list[dict[str, Any]]
) -> None:
    checkout = str(tmp_path / "wt")
    assert cutover.acquire_removal_lease(checkout) is not None
    async with _ctx(tmp_path).checkout_start_reservation(checkout) as reserved:
        assert reserved is False
        assert leases._POD_STARTS == {}
    assert [r["outcome"] for r in rows] == ["refused"]


@pytest.mark.asyncio
async def test_a_lapsed_lease_inside_its_grace_still_refuses(
    tmp_path: Path, granted: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = str(tmp_path / "wt")
    token = cutover.acquire_removal_lease(checkout)
    assert token is not None
    # Past the TTL with no renewal, still inside the grace barrier.
    lease = leases._REMOVAL_LEASES[token]
    monkeypatch.setitem(
        leases._REMOVAL_LEASES,
        token,
        leases._RemovalLease(path=lease.path, token=token, expires_at=lease.expires_at - 31.0),
    )
    async with _ctx(tmp_path).checkout_start_reservation(checkout) as reserved:
        assert reserved is False


@pytest.mark.asyncio
async def test_the_reservation_is_released_when_the_block_raises(
    tmp_path: Path, granted: list[tuple[str, str]]
) -> None:
    checkout = str(tmp_path / "wt")
    with pytest.raises(RuntimeError, match="start failed"):
        async with _ctx(tmp_path).checkout_start_reservation(checkout) as reserved:
            assert reserved
            raise RuntimeError("start failed")
    assert leases._POD_STARTS == {}


@pytest.mark.asyncio
async def test_two_starts_from_one_checkout_are_counted(
    tmp_path: Path, granted: list[tuple[str, str]]
) -> None:
    checkout = str(tmp_path / "wt")
    key = leases._worktree_key(checkout)
    ctx = _ctx(tmp_path)
    async with ctx.checkout_start_reservation(checkout) as first:
        async with ctx.checkout_start_reservation(checkout + "/") as second:
            assert first and second
            assert leases._POD_STARTS == {key: 2}
        assert leases._POD_STARTS == {key: 1}
        assert cutover.acquire_removal_lease(checkout) is None
    assert leases._POD_STARTS == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [False, RuntimeError("unreadable grant")])
async def test_without_the_grant_it_is_false_and_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]], answer: object
) -> None:
    def _holds(name: str, path: str) -> bool:
        if isinstance(answer, Exception):
            raise answer
        return bool(answer)

    monkeypatch.setattr(core_route_grants, "app_holds_exact_entry", _holds)
    monkeypatch.setattr(
        leases, "_lease_names", lambda path: pytest.fail("the registry was read without a grant")
    )
    async with _ctx(tmp_path).checkout_start_reservation(str(tmp_path / "wt")) as reserved:
        assert reserved is False
        assert leases._POD_STARTS == {}
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", sdk.NOT_GRANTED)]


def test_the_grant_is_the_lease_routes_exact_entry() -> None:
    from kiro_crew.dashboard.handlers import gateway_cutover

    assert sdk.LEASE_ROUTE == gateway_cutover.LEASE_PATH
    assert sdk.MAX_PATH_CHARS == gateway_cutover._MAX_LEASE_FIELD


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "error"),
    [
        (None, TypeError),
        (b"/w", TypeError),
        ("", ValueError),
        ("/w\x00x", ValueError),
        ("/" + "w" * sdk.MAX_PATH_CHARS, ValueError),
    ],
)
async def test_a_path_the_lease_route_would_refuse_raises(
    tmp_path: Path, granted: list[tuple[str, str]], path: object, error: type[Exception]
) -> None:
    with pytest.raises(error):
        async with _ctx(tmp_path).checkout_start_reservation(path):  # type: ignore[arg-type]
            pytest.fail("the block ran")
    assert granted == [] and leases._POD_STARTS == {}


def test_the_registry_reservation_is_one_synchronous_step(tmp_path: Path) -> None:
    """The core owner is a plain context manager: nothing awaits between check and record."""
    checkout = str(tmp_path / "wt")
    with sdk.held_checkout_start(checkout) as reserved:
        assert reserved and leases._POD_STARTS == {leases._worktree_key(checkout): 1}
    assert leases._POD_STARTS == {}
