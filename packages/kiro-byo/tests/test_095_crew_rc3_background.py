"""RC3 dashboard budget: transformed coroutine, no live provider."""
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from kiro_byo.host import crew_background_budget as budget
from kiro_byo.host.backend_patch import inspect, patch_text
from kiro_byo.host.crew_patch_common import PatchError
from kiro_byo.host.crew_model_ui_contract import patch_profile
from kiro_byo.host.crew_dashboard_patch import DashboardPatchError

SOURCE = '''async def run_bg_oneliner(sessions, *, timeout=None, sel_source="bg_oneliner", strict_model=False, confirm_session=None, start_priority=None):
    session = await sessions.get_bg_session(start_priority=start_priority)
    async def _drive(model_to_use):
        return model_to_use
''' + budget.OLD + '''    try:
        return await _run("fixture")
    finally:
        await session.destroy()
'''


def test_budget_source_guard_and_idempotence():
    # This minimal fixture tests only the deadline seam; full identity migration
    # is exercised separately on the actual Crew owner.
    patched = budget.patch_owner(SOURCE)
    assert budget.patch_owner(patched) == patched
    assert budget.patch_owner(patched.replace(budget.NEW, budget.LEGACY_NEW)) == patched
    assert patched.replace(budget.NEW, budget.OLD) == SOURCE
    for changed in (SOURCE.replace('await session.destroy()', 'pass'),
                    SOURCE.replace('wait_for(_drive(model_to_use), timeout)', 'wait_for(_drive(model_to_use), 20)'),
                    patched.replace('60.0', '600.0')):
        with pytest.raises(PatchError):
            budget.patch_owner(changed)


@pytest.mark.parametrize('backend,surface,timeout,strict,confirm,expected', [
    ('kiro-byo','chat_title',30,False,None,60),
    ('kiro-byo','dynamic_dashboard_card',45,False,None,45),
    ('kiro-byo','chat_title',20,False,None,20),
    ('kiro-byo','other',30,False,None,30),
    ('kiro-byo','chat_title',30,True,None,30),
    ('kiro-byo','chat_title',30,False,object(),30),
    ('kiro-byo','chat_title',None,False,None,None),
    ('kiro','chat_title',30,False,None,30),
    ('claude','dynamic_dashboard_card',45,False,None,45),
    ('','chat_title',30,False,None,30),
])
def test_actual_wait_for_budget_and_cleanup(backend,surface,timeout,strict,confirm,expected):
    seen=[]
    async def wait_for(coro, limit):
        seen.append(limit)
        return await coro
    ns={'asyncio':SimpleNamespace(wait_for=wait_for),'logger':Mock()}
    exec(compile(budget.patch_owner(SOURCE), '<fixture>', 'exec'), ns)
    session=SimpleNamespace(backend=backend,destroy=AsyncMock())
    sessions=SimpleNamespace(get_bg_session=AsyncMock(return_value=session))
    assert asyncio.run(ns['run_bg_oneliner'](sessions,timeout=timeout,sel_source=surface,strict_model=strict,confirm_session=confirm))=='fixture'
    assert seen == ([] if expected is None else [expected])
    session.destroy.assert_awaited_once()


@pytest.mark.parametrize('error',[asyncio.TimeoutError, asyncio.CancelledError])
def test_host_timeout_and_cancel_still_propagate(error):
    async def wait_for(coro, limit):
        coro.close()
        raise error()
    ns={'asyncio':SimpleNamespace(wait_for=wait_for),'logger':Mock()}
    exec(compile(budget.patch_owner(SOURCE), '<fixture>', 'exec'), ns)
    session=SimpleNamespace(backend='kiro-byo',destroy=AsyncMock())
    sessions=SimpleNamespace(get_bg_session=AsyncMock(return_value=session))
    with pytest.raises(error):
        asyncio.run(ns['run_bg_oneliner'](sessions,timeout=30,sel_source='chat_title'))
    session.destroy.assert_awaited_once()


def test_real_rc3_profile_if_supplied():
    root=os.getenv('KIROCREW_PACKAGE_DIR')
    if not root:
        pytest.skip('Crew source not supplied')
    root=Path(root)
    paths=list((root/'static/dist/assets').glob('CrewProfileSettings-*.js'))
    if len(paths)!=1 or '0.15.0-rc.3' not in (root/'__init__.py').read_text():
        pytest.skip('RC3 assets not supplied')
    raw=paths[0].read_text()
    if ',A=Ce({enabled:!0}),{data:j,error:M}' not in raw:
        pytest.skip('RC3 compiled layout differs')
    result=patch_profile(raw,{})
    assert 'A=Ce({enabled:!0,backend:_kiroByoBackend})' in result
    assert 'profile_harness_keeps_worker`,{model:_kiroByoDisplay(n)}' in result
    assert patch_profile(result,{}) == result
    with pytest.raises(DashboardPatchError):
        patch_profile(raw.replace('at=be(it)||!!H,ot=', 'at=!!H,ot='),{})
