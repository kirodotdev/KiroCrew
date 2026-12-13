"""RC6 shared-worker contract and exact-session zero-tool receipt, offline."""
import asyncio
import functools
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from kiro_byo.host.crew_knowledge_patch import (patch_session_owner, confirmed_byo_background_session, PatchError)
from test_151_crew_session_options import overlay

# Reduced RC6 fixture retains the actual patch seams, not a real Crew run.
SOURCE = '''
class SessionWorker:
    async def _check(self):
        if not await _lite_spec_toolless(self._sessions, self._backend):
            raise _pool.KnowledgeSpecUnconfirmed('authored spec')
    async def _confirm_session(self, session, model):
        await _confirm_session(session)
        self.confirmed_model = model
    async def send_message(self, prompt, timeout=60):
        await self._check()
        model = await asyncio.to_thread(extraction_backend.worker_model, self._backend_key)
        return await run_bg_oneliner(
                self._sessions, prompt, model=model,
                confirm_session=functools.partial(self._confirm_session, model=model),
            )
'''

class Refusal(RuntimeError): pass


def test_shared_session_only_accepts_exact_zero_tool_receipt(monkeypatch):
    from kiro_byo.host import crew_knowledge_patch as patcher
    monkeypatch.setattr(patcher, 'resolve_knowledge_model', lambda _: 'concrete-model')
    native = AsyncMock()
    precheck = AsyncMock(return_value=True)
    sent = []
    async def run(session, prompt, *, model, confirm_session, strict_model, retry_rejected_model):
        await confirm_session(session)
        sent.append((model, strict_model, retry_rejected_model, prompt))
        return 'ok'
    env = dict(asyncio=asyncio, functools=functools, _lite_spec_toolless=precheck,
               _confirm_session=native, run_bg_oneliner=run,
               extraction_backend=SimpleNamespace(worker_model=lambda key: "auto"),
               _pool=SimpleNamespace(KnowledgeSpecUnconfirmed=Refusal,
                    KnowledgeHarnessUnavailable=Refusal, DEFAULT_TIMEOUT=60, _knowledge_spec_model=lambda: 'auto'))
    patched = patch_session_owner(SOURCE)
    assert patch_session_owner(patched) == patched
    with pytest.raises(PatchError):
        patch_session_owner(SOURCE.replace('await _confirm_session(session)', 'pass'))
    exec(patched, env)
    w = env['SessionWorker']()
    w._backend = 'kiro-byo'
    w._backend_key = 'extraction_backend'
    w._sessions = SimpleNamespace(session_id='s1')
    with pytest.raises(Refusal): asyncio.run(w.send_message('document'))
    w._sessions.byo_zero_tool_session_id = 'wrong'
    with pytest.raises(Refusal): asyncio.run(w.send_message('document'))
    assert sent == []
    w._sessions.byo_zero_tool_session_id = 's1'
    assert asyncio.run(w.send_message('document')) == 'ok'
    assert sent == [('concrete-model', True, False, 'document')]
    native.assert_not_awaited()
    precheck.return_value = False
    with pytest.raises(Refusal): asyncio.run(w.send_message('another'))
    assert len(sent) == 1
    precheck.return_value = True
    w._backend = 'kas'
    assert asyncio.run(w.send_message('native')) == 'ok'
    native.assert_awaited_once()
    assert sent[-1] == ('auto', False, True, 'native')


def test_receipt_bound_to_verified_handle_only():
    h = overlay()
    state = {'expected_agent': 'kirocrew-lite', 'host_options': {}}
    result = {'sessionId': 's1', 'modes': {'currentModeId': 'kirocrew-lite', 'availableModes': [{'id': 'kirocrew-lite'}]},
        '_meta': {'kiro': {'byoSessionPolicy': {'version': 1, 'zeroTools': True, 'confirmed': True, 'hostToolApprovalRequired': True}}}}
    close = AsyncMock()
    handle = SimpleNamespace(session_id='s1')
    h.bind_session_handle(state, handle)
    assert not confirmed_byo_background_session(handle)
    asyncio.run(h.after_session_start(state, 's1', result, send_request=None, close_session=close))
    h.bind_session_handle(state, handle)
    assert confirmed_byo_background_session(handle)
    wrong = SimpleNamespace(session_id='s2')
    h.bind_session_handle(state, wrong)
    assert not confirmed_byo_background_session(wrong)
    result['_meta']['kiro']['byoSessionPolicy']['zeroTools'] = False
    with pytest.raises(RuntimeError):
        asyncio.run(h.after_session_start(state, 's1', result, send_request=None, close_session=close))
    close.assert_awaited_once()
    fresh = SimpleNamespace(session_id='s1')
    h.bind_session_handle(state, fresh)
    assert not confirmed_byo_background_session(fresh)

# Crew 0.16 moved the actual call into a shielded task. Exercise both the
# upstream forwarding contract and refusal before any document reaches a model.
SOURCE_016 = SOURCE.replace('        return await run_bg_oneliner(\n', '''        call = asyncio.ensure_future(self._call(prompt, model=model, timeout=timeout))
        return await asyncio.shield(call)
    async def _call(self, prompt, *, model, timeout):
        return await run_bg_oneliner(
''').replace('                self._sessions, prompt, model=model,\n                confirm_session=functools.partial(self._confirm_session, model=model),\n            )', '            self._sessions, prompt, model=model,\n            confirm_session=functools.partial(self._confirm_session, model=model),\n        )')


def test_016_shielded_worker_guard_and_native_passthrough(monkeypatch):
    from kiro_byo.host import crew_knowledge_patch as patcher
    monkeypatch.setattr(patcher, 'resolve_knowledge_model', lambda _: 'concrete')
    sent = []
    native = AsyncMock()
    async def run(session, prompt, *, model, confirm_session, strict_model, retry_rejected_model):
        await confirm_session(session)
        sent.append((model, strict_model, retry_rejected_model, prompt))
        return 'ok'
    env = dict(asyncio=asyncio, functools=functools, _lite_spec_toolless=AsyncMock(return_value=True),
               _confirm_session=native, run_bg_oneliner=run,
               extraction_backend=SimpleNamespace(worker_model=lambda key: 'auto'),
               _pool=SimpleNamespace(KnowledgeSpecUnconfirmed=Refusal, KnowledgeHarnessUnavailable=Refusal, DEFAULT_TIMEOUT=60))
    patched = patch_session_owner(SOURCE_016)
    assert patch_session_owner(patched) == patched
    assert 'asyncio.shield(call)' in patched
    with pytest.raises(PatchError):
        patch_session_owner(SOURCE_016.replace('self._call(prompt, model=model, timeout=timeout)', 'self._call(prompt, model=None, timeout=timeout)'))
    exec(patched, env)
    w = env['SessionWorker']()
    w._backend, w._backend_key = 'kiro-byo', 'extraction_backend'
    w._sessions = SimpleNamespace(session_id='s1')
    with pytest.raises(Refusal):
        asyncio.run(w.send_message('document'))
    assert sent == []
    w._sessions.byo_zero_tool_session_id = 's1'
    assert asyncio.run(w.send_message('document')) == 'ok'
    assert sent == [('concrete', True, False, 'document')]
    native.assert_not_awaited()
    w._backend = 'kas'
    assert asyncio.run(w.send_message('native')) == 'ok'
    native.assert_awaited_once()
    assert sent[-1] == ('auto', False, True, 'native')
