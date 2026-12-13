"""Host-owned settings and fail-closed App/ACP boundaries."""
import asyncio
import importlib
import os
import sys
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from backend.owner_route import owner_protected, protect_owner_route


@pytest.mark.parametrize('status', [401,403])
def test_gate_preserves_native_denial_and_never_enters_handler(status):
    refusal = web.json_response({'code':'owner_only'}, status=status)
    handler = AsyncMock(side_effect=AssertionError('non-owner entered route'))
    gate = AsyncMock(return_value=refusal)
    req = object()
    assert asyncio.run(protect_owner_route(handler, 'admin.test')(req, SimpleNamespace(require_owner=gate))) is refusal
    gate.assert_awaited_once_with(req, 'admin.test')
    handler.assert_not_awaited()
    assert asyncio.run(protect_owner_route(handler,'admin.test')(req,SimpleNamespace())).status == 403


def test_gate_uses_owner_only_no_repeated_decision():
    response = web.json_response({'ok': True})
    handler = AsyncMock(return_value=response)
    ctx = SimpleNamespace(require_owner=AsyncMock(return_value=None))
    req = object()
    assert asyncio.run(protect_owner_route(handler,'admin.test')(req,ctx)) is response
    ctx.require_owner.assert_awaited_once_with(req,'admin.test')
    handler.assert_awaited_once_with(req,ctx)


def test_real_route_registration_denies_every_non_gaia_admin_before_handler(monkeypatch):
    # Other historical tests use tuple-valued AppRoute mocks; bind the actual
    # structural Crew contract for this registration test, independently.
    class AppRoute:
        def __init__(self,method,path,handler): self.method=method; self.path=path; self.handler=handler
    registry = types.ModuleType('kiro_crew.apps.route_registry'); registry.AppRoute = AppRoute
    monkeypatch.setitem(sys.modules,'kiro_crew.apps.route_registry',registry)
    routes = importlib.import_module('backend.routes')
    monkeypatch.setattr(routes,'AppRoute',AppRoute)
    inventory = routes.register_routes(None)
    denial = web.json_response({'code':'owner_only'},status=403)
    protected = [r for r in inventory if owner_protected(r.method,r.path)]
    assert len(protected) > 60
    assert {('PUT','/preferences/crew-context'),('POST','/providers/test'),('DELETE','/records'),('POST','/tasks/linkage/apply')} <= {(r.method,r.path) for r in protected}
    for r in protected:
        gate=AsyncMock(return_value=denial)
        assert asyncio.run(r.handler(object(), SimpleNamespace(require_owner=gate))) is denial, r.path
        gate.assert_awaited_once()
    assert not owner_protected('GET','/locales/{locale}')
    assert not owner_protected('GET','/rsi')  # excluded from scope, never silently change Gaia


@pytest.mark.parametrize('options',[{'include_memory':'false'},{'side_read_only':1},{'include_memory':[]},{'side_read_only':'true'}])
def test_overlay_refuses_malformed_crew_privacy_flags(options):
    from test_151_crew_session_options import overlay
    with pytest.raises(RuntimeError,match='malformed Crew privacy flags'):
        asyncio.run(overlay().prepare_session(work_dir=Path('.'),agent='ordinary',model='',session_key='a',channel_id='',memory_mode='persistent',options=options))


def test_uploaded_rc6_source_memory_and_owner_contract():
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive: pytest.skip('actual Crew source archive not supplied')
    with zipfile.ZipFile(archive) as z:
        def read(path): return z.read('kiro_crew/'+path).decode('utf-8-sig')
        cfg=read('config/memory_sections.py')
        assert all(f'{k}: bool = field(' in cfg for k in ('inject_memory','inject_lessons','writes_enabled','persistence_enabled'))
        assert 'On-demand memory_recall is unaffected' in cfg
        assert 'orchestrator_memory' in read('config/sections_agent.py')
        policy=read('session_allocation_parts/memory_policy.py')
        assert 'is_kas_backend' in policy and 'personal_execution' in policy and 'owning_app=provider.owning_app' in policy
        owner=read('apps/context.py')
        assert 'async def require_owner(' in owner and 'require_owner_dashboard_request(request,' in owner
