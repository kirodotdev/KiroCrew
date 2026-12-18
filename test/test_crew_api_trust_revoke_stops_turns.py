"""Turning an App off outside the disable route stops its Crew API grant's turns.

A trust revoke, the blanket-trust sweep and the session approval reconcile each
disable an App, which pauses its installed Crew API grant. Each then runs the
ended-grant sweep (``crew_api_response_cancel.stop_ended_grant_turns``), as the
disable route does, so a turn already running under that grant is stopped. The
handlers run through the same in-test ``TestClient`` as ``test_trusted_apps_api.py``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from trusted_apps_api_helpers import home_fixture  # noqa: F401
from trusted_apps_api_helpers import mock_sel_fixture  # noqa: F401
from trusted_apps_api_helpers import _APP, _client, _install

from kiro_crew.apps.manager import _read_installed
from kiro_crew.dashboard import crew_api_response_cancel


def _quiet_teardown():
    import kiro_crew.apps.teardown as appteardown

    async def _on_app_disable(name: str, record: dict, **_kw: object) -> dict:
        return {}

    return (
        patch.object(appteardown, "on_app_disable", _on_app_disable),
        patch.object(appteardown, "stop_app_backend", lambda name: True),
        patch.object(appteardown, "deregister_app", lambda name: None),
    )


@pytest.mark.asyncio
async def test_a_trust_revoke_stops_the_grants_turns_after_the_disable(
    home: Path, tmp_path: Path, mock_sel
):
    _install(tmp_path, _APP, enabled=True)
    seen: list[bool] = []

    async def _sweep(state, request=None):
        meta = _read_installed(_APP)
        # After the disable, with the owner's request to name on a refused approval.
        seen.append(meta is not None and meta.enabled is False and request is not None)
        return 1

    first, second, third = _quiet_teardown()
    with (
        first,
        second,
        third,
        patch.object(crew_api_response_cancel, "stop_ended_grant_turns", _sweep),
    ):
        async with _client() as client:
            assert (await client.post(f"/api/security/trusted-apps/{_APP}", json={})).status == 200
            resp = await client.delete(f"/api/security/trusted-apps/{_APP}")
            assert resp.status == 200, await resp.text()
            assert (await resp.json())["disabled"] is True
    # Once, after the disable was written.
    assert seen == [True]


@pytest.mark.asyncio
async def test_a_revoke_of_an_app_that_was_off_runs_no_sweep(home: Path, tmp_path: Path, mock_sel):
    _install(tmp_path, _APP, enabled=False)
    sweep = AsyncMock(return_value=0)
    first, second, third = _quiet_teardown()
    with (
        first,
        second,
        third,
        patch.object(crew_api_response_cancel, "stop_ended_grant_turns", sweep),
    ):
        async with _client() as client:
            assert (await client.post(f"/api/security/trusted-apps/{_APP}", json={})).status == 200
            resp = await client.delete(f"/api/security/trusted-apps/{_APP}")
            assert resp.status == 200, await resp.text()
    sweep.assert_not_called()


@pytest.mark.asyncio
async def test_the_blanket_trust_sweep_stops_the_grants_turns(home: Path, tmp_path: Path, mock_sel):
    _install(tmp_path, _APP, enabled=True)
    seen: list[bool] = []

    async def _sweep(state, request=None):
        meta = _read_installed(_APP)
        seen.append(meta is not None and meta.enabled is False and request is not None)
        return 0

    first, second, third = _quiet_teardown()
    with (
        first,
        second,
        third,
        patch.object(crew_api_response_cancel, "stop_ended_grant_turns", _sweep),
    ):
        async with _client() as client:
            on = await client.put("/api/security/trusted-apps/allow-all", json={"value": True})
            assert on.status == 200, await on.text()
            off = await client.put("/api/security/trusted-apps/allow-all", json={"value": False})
            assert off.status == 200, await off.text()
            assert _APP in (await off.json())["stopped"]
    # Only after the disable was written, with the owner's request.
    assert seen and all(seen)


def test_every_route_sweep_after_a_committed_change_is_contained():
    """A route that runs the ended-grant sweep after its change committed either calls
    the never-raising ``stop_ended_grant_turns_after`` or awaits the sweep inside a
    ``try``, so a sweep that fails cannot turn a committed change into a 500."""
    import ast

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    bare: list[str] = []
    for path in [*(root / "apps").rglob("*.py"), *(root / "dashboard" / "routes").rglob("*.py")]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Await) and isinstance(node.value, ast.Call)):
                continue
            func = node.value.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name not in {"stop_turns_of_ended_grants", "stop_ended_grant_turns"}:
                continue
            up = parents.get(node)
            while up is not None and not isinstance(up, ast.Try):
                up = parents.get(up)
            if up is None:
                bare.append(f"{path.relative_to(root)}:{node.lineno}")
    assert bare == []


@pytest.mark.asyncio
async def test_a_failing_sweep_does_not_undo_the_committed_change():
    async def _boom(state, request=None):
        raise RuntimeError("store gone")

    with patch.object(crew_api_response_cancel, "stop_ended_grant_turns", _boom):
        await crew_api_response_cancel.stop_ended_grant_turns_after(None, "trust revoke")


@pytest.mark.asyncio
async def test_the_session_approval_reconcile_stops_the_grants_turns(monkeypatch):
    from kiro_crew.apps import manager, session_consent

    monkeypatch.setattr(manager, "session_approval_consent_candidates", lambda: [_APP])
    monkeypatch.setattr(manager, "_session_approval_consent_unrecorded_on_disk", lambda n: True)
    monkeypatch.setattr(manager, "get_app", lambda n: {"name": n, "enabled": False})
    monkeypatch.setattr(manager, "mark_session_approval_consent_pending", lambda n: True)
    monkeypatch.setattr(
        "kiro_crew.apps.hooks_integration.stop_retained_startup_hooks",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr("kiro_crew.agent.rebuild_agent_config", lambda **kw: None)
    sweep = AsyncMock(return_value=0)
    monkeypatch.setattr(crew_api_response_cancel, "stop_ended_grant_turns", sweep)
    state = object()
    assert await session_consent._reconcile_after_ready(state) == [_APP]
    # A background reconcile: no owner request to name on a refused approval.
    sweep.assert_awaited_once_with(state, None)
