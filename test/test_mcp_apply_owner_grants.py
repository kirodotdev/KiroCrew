"""``POST /api/mcp/apply`` forgets an uninstalled owner server once the MCP lock is released.

Every filesystem seam is redirected into ``tmp_path`` by the shared ``sandbox``
fixture; nothing touches the real ``~/.kiro``.
"""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from handlers_mcp_coverage_helpers import sandbox_fixture  # noqa: F401
from handlers_mcp_coverage_helpers import _read_global, _request, _write_global

from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers import mcp as mcp_mod


@pytest.mark.asyncio
@pytest.mark.parametrize("uninstall_first", [True, False], ids=["reached", "swept"])
async def test_an_uninstall_is_forgotten_after_the_lock_when_another_change_fails(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, uninstall_first: bool
) -> None:
    """The uninstall the loop reached before the failing change, and the one after it
    that only the crash-window sweep removed, are both forgotten, never under the lock:
    forgetting can wait on a revocation endpoint."""
    _write_global(sandbox, {"gone": {"command": "y"}, "a": {"command": "x"}})
    held: list[bool] = []

    class _Lock:
        async def __aenter__(self) -> None:
            held.append(True)

        async def __aexit__(self, *a: object) -> None:
            held.pop()

    monkeypatch.setattr(mcp_mod, "_get_mcp_lock", _Lock)
    monkeypatch.setattr(mcp_mod, "_get_mcp_lock_sync", contextlib.nullcontext)
    monkeypatch.setattr(
        _shared, "_capability_manager", lambda: MagicMock(**{"available.return_value": False})
    )

    def _boom(*a: object, **k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(mcp_mod, "_set_kirocrew_entry", _boom)
    under_lock: list[bool] = []
    forget = AsyncMock(side_effect=lambda names: under_lock.append(bool(held)))
    monkeypatch.setattr(mcp_mod, "_forget_owner_servers", forget)

    changes = [{"name": "gone", "uninstall": True}, {"name": "a", "kirocrew": True}]
    resp = await mcp_mod.api_mcp_apply(
        _request({"changes": changes if uninstall_first else changes[::-1]})
    )

    assert (resp.status, json.loads(resp.body)["code"]) == (500, "config_write_failed")
    assert "gone" not in _read_global(sandbox)
    forget.assert_awaited_once_with(["gone"])
    assert under_lock == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "status"),
    [
        (OSError("disk full"), 500),
        (PermissionError("busy"), 503),
        (mcp_mod.SharedAgentHomeRefused("claimed"), 409),
    ],
    ids=["write-failed", "busy", "not-owned"],
)
async def test_a_remove_whose_spec_sync_fails_still_forgets_the_removed_server(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, error: Exception, status: int
) -> None:
    """The entry is already gone from mcp.json when the kirocrew.json sync fails, so
    the owner's sign-in record and grant are forgotten as on success."""
    _write_global(sandbox, {"srv": {"command": "x"}})
    monkeypatch.setattr(
        _shared, "_capability_manager", lambda: MagicMock(**{"available.return_value": False})
    )

    def _fail(*a: object, **k: object) -> None:
        raise error

    monkeypatch.setattr(mcp_mod, "_sync_mcp_to_agent", _fail)
    held: list[bool] = []

    class _Lock:
        async def __aenter__(self) -> None:
            held.append(True)

        async def __aexit__(self, *a: object) -> None:
            held.pop()

    monkeypatch.setattr(mcp_mod, "_get_mcp_lock", _Lock)
    under_lock: list[bool] = []
    forget = AsyncMock(side_effect=lambda names: under_lock.append(bool(held)))
    monkeypatch.setattr(mcp_mod, "_forget_owner_servers", forget)

    resp = await mcp_mod.api_mcp_remove(_request({"name": "srv"}))

    assert resp.status == status
    assert "srv" not in _read_global(sandbox)
    forget.assert_awaited_once_with(["srv"])
    assert under_lock == [False]


@pytest.mark.asyncio
async def test_a_remove_whose_store_write_fails_after_the_global_one_forgets_the_server(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_global(sandbox, {"srv": {"command": "x"}})
    monkeypatch.setattr(
        _shared, "_capability_manager", lambda: MagicMock(**{"available.return_value": False})
    )

    def _boom(*a: object, **k: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(mcp_mod, "_remove_kirocrew_entry", _boom)
    forget = AsyncMock()
    monkeypatch.setattr(mcp_mod, "_forget_owner_servers", forget)

    with pytest.raises(mcp_mod.McpConfigWriteFailed):
        await mcp_mod.api_mcp_remove(_request({"name": "srv"}))

    assert "srv" not in _read_global(sandbox)
    forget.assert_awaited_once_with(["srv"])


@pytest.mark.asyncio
async def test_a_failed_sync_for_a_server_no_file_held_forgets_nothing(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_global(sandbox, {})
    monkeypatch.setattr(
        _shared, "_capability_manager", lambda: MagicMock(**{"available.return_value": False})
    )

    def _fail(*a: object, **k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(mcp_mod, "_sync_mcp_to_agent", _fail)
    forget = AsyncMock()
    monkeypatch.setattr(mcp_mod, "_forget_owner_servers", forget)

    resp = await mcp_mod.api_mcp_remove(_request({"name": "ghost"}))

    assert resp.status == 500
    forget.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_uninstall_refused_at_the_spec_still_forgets_the_server(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The purge strips the sources before the rendered spec refuses, so the
    cleanup forgets the server like any other uninstall."""
    _write_global(sandbox, {"gone": {"command": "y"}})
    monkeypatch.setattr(mcp_mod, "_get_mcp_lock_sync", contextlib.nullcontext)
    monkeypatch.setattr(
        _shared, "_capability_manager", lambda: MagicMock(**{"available.return_value": False})
    )

    def _refuse(*a: object, **k: object) -> None:
        raise mcp_mod.SharedAgentHomeRefused("claimed")

    monkeypatch.setattr(mcp_mod, "_purge_server_config", _refuse)
    forget = AsyncMock()
    monkeypatch.setattr(mcp_mod, "_forget_owner_servers", forget)

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "gone", "uninstall": True}]}))

    assert resp.status == 409
    forget.assert_awaited_once_with(["gone"])
