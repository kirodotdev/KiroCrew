"""Native title failure, exact utility identity, and diagnostic append cache."""
import ast
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from kiro_byo import config, state_io
from kiro_byo.host import crew_utility_identity as bridge


def test_legacy_model_resolved_before_host_setter(monkeypatch):
    class Client:
        served_model = 'other'
        model_pin_refused = ''
        async def set_model(self, pin):
            assert pin == 'provider-qualified-id'
            self.served_model = pin
    monkeypatch.setattr(bridge, 'load_native_utility_catalog', lambda: SimpleNamespace(
        resolve_model=lambda key: ('provider', 'model') if key == 'legacy' else None,
        public_model_id=lambda model: 'provider-qualified-id'))
    assert asyncio.run(bridge.select_native_utility_model(Client(), 'legacy')) == 'provider-qualified-id'
    with pytest.raises(RuntimeError, match='unavailable or ambiguous'):
        asyncio.run(bridge.select_native_utility_model(Client(), 'ambiguous'))


def test_wrong_ack_never_dispatches(monkeypatch):
    client = SimpleNamespace(served_model='other', set_model=AsyncMock(), model_pin_refused='')
    monkeypatch.setattr(bridge, 'load_native_utility_catalog', lambda: SimpleNamespace(
        resolve_model=lambda key: ('provider','model'), public_model_id=lambda m: 'exact'))
    with pytest.raises(RuntimeError, match='not acknowledged'):
        asyncio.run(bridge.select_native_utility_model(client, 'legacy'))
    client.set_model.assert_awaited_once_with('exact')


def test_cache_fastpath_and_external_append(tmp_path, monkeypatch):
    p = tmp_path/'trace.jsonl'
    append=lambda i: state_io._append_bounded_jsonl(p, {'seq':i}, 5)
    original=state_io._diagnostic_tail
    scans=[]
    def traced(*a, **kw):
        scans.append(1)
        return original(*a, **kw)
    monkeypatch.setattr(state_io, '_diagnostic_tail', traced)
    append(0);append(1);append(2)
    assert len(scans)==1
    with p.open('ab') as f:f.write(b'{"seq":3}\n')
    append(4)
    assert len(scans)==2
    append(5)
    assert [json.loads(x)['seq'] for x in p.read_text().splitlines()]==[1,2,3,4,5]
    q=p.with_suffix('.new');q.write_text('{"seq":100}\n');q.replace(p)
    append(101)
    assert [json.loads(x)['seq'] for x in p.read_text().splitlines()]==[100,101]
    with p.open('ab') as f:f.write(b'{"partial":')
    append(102)
    assert p.read_bytes().endswith(b'{"partial":\n{"seq":102}\n')


def test_real_title_source_priority_and_explicit_failure(monkeypatch):
    import sys
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:pytest.skip('Crew source archive not supplied')
    with ZipFile(archive) as z:
        title=bridge.patch_owner(bridge.TITLE,z.read(bridge.TITLE.removeprefix('src/')).decode('utf-8-sig'))
        explicit=bridge.patch_owner(bridge._EXPLICIT_OWNER,z.read(bridge._EXPLICIT_OWNER.removeprefix('src/')).decode('utf-8-sig'))
    assert bridge.patch_owner(bridge.TITLE,title)==title
    assert bridge.patch_owner(bridge._EXPLICIT_OWNER,explicit)==explicit
    def extract(text,name,scope):
        fn=next(n for n in ast.parse(text).body if isinstance(n,ast.AsyncFunctionDef) and n.name==name)
        module=ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn],type_ignores=[])
        exec(compile(ast.fix_missing_locations(module),'Crew source function','exec'),scope)
        return scope[name]
    import logging
    from contextvars import ContextVar
    async def scoped(detail,call,*a,**kw):return await call(*a,**kw)
    monkeypatch.setitem(sys.modules,'kiro_crew.llm_helpers_parts.background_turns',SimpleNamespace(_byo_scoped_utility=scoped,_byo_utility_detail=ContextVar('detail',default='')))
    priority=SimpleNamespace(FOREGROUND='foreground',BACKGROUND='background')
    monkeypatch.setitem(sys.modules,'kiro_crew.start_priority',SimpleNamespace(StartPriority=priority))
    bg=AsyncMock(return_value='New title')
    scope=dict(asyncio=asyncio,logger=logging.getLogger('title-test'),_title_call_settings=lambda:SimpleNamespace(ui_language='en',instructions=''),_build_title_prompt=lambda *a,**kw:'prompt',run_bg_oneliner=bg,_TITLE_MODEL='auto',_TITLE_TIMEOUT_SECS=30,_validate_title_reply=lambda t:t)
    generate=extract(title,'_generate_title_via_kiro',scope)
    state=SimpleNamespace(sessions=SimpleNamespace(_configured_bg_backend_raw=lambda:'kiro-byo'))
    assert asyncio.run(generate(state,[],memory_gate=False))=='New title'
    assert bg.call_args.kwargs['start_priority']=='foreground'
    assert asyncio.run(generate(state,[]))=='New title'
    assert bg.call_args.kwargs['start_priority']=='background'
    bg.side_effect=RuntimeError('sensitive backend error')
    scope.update(_is_member_thread=lambda s:False,_TITLE_PROMPT_ROLES={'user'},_TITLE_PROMPT_WINDOW=8,_ticket_key_if_enabled=AsyncMock(return_value=''),_current_ticket_key=lambda *a:'',effective_session_key=lambda s:'slot',_with_ticket_prefix=lambda t,k:t,_fallback_title_from_messages=lambda *a,**kw:'fallback',is_slack_slot=lambda s:False,NEW_SESSION_TITLE='New')
    manual=extract(explicit,'generate_manual_title',scope)
    slot=SimpleNamespace(messages=[{'role':'user','content':'hi'}],title='old',key='slot',_title_epoch=0)
    with pytest.raises(bridge.NativeTitleFailure) as exc:
        asyncio.run(manual(state,slot))
    assert 'sensitive' not in str(exc.value)
    state._slots={'slot':slot}
    scope['web']=SimpleNamespace(json_response=lambda data,status=200:(status,data))
    route=extract(explicit,'api_chat_slot_generate_title',scope)
    request=SimpleNamespace(app={'state':state},match_info={'slot':'slot'})
    status,data=asyncio.run(route(request))
    assert status==503 and data['ok'] is False and slot.title=='old'
    state.sessions._configured_bg_backend_raw=lambda:'kiro'
    assert asyncio.run(manual(state,slot))=='fallback'


def test_native_disposable_teardown_contract(monkeypatch):
    """Actual native destroy + terminate functions, ACP server in process."""
    import sys
    import logging
    from test_151_crew_session_options import TestCrewSessionOptions
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:pytest.skip('Crew source archive not supplied')
    with ZipFile(archive) as z:
        patched={name:bridge.patch_teardown_owner(name,z.read(name.removeprefix('src/')).decode('utf-8-sig')) for name in bridge.TEARDOWN_OWNERS}
    for name,text in patched.items(): assert bridge.patch_teardown_owner(name,text)==text
    def extract(text,name,scope):
        fn=next(n for n in ast.parse(text).body if isinstance(n,ast.AsyncFunctionDef) and n.name==name)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn],type_ignores=[])),'native teardown','exec'),scope)
        return scope[name]
    monkeypatch.setitem(sys.modules,'kiro_crew.acp.session_provider_shared',SimpleNamespace(is_local_close_token=lambda sid:False))
    async def drained(fn):fn()
    scope=dict(asyncio=asyncio,logger=logging.getLogger('teardown-test'),_TERMINATE_TIMEOUT=3,note_start_teardown=lambda *a:None,drained_to_thread=drained)
    destroy=extract(patched[bridge.LIFECYCLE_OWNER],'destroy',scope)
    terminate=extract(patched[bridge.REGISTRY_OWNER],'terminate_session',scope)
    case=TestCrewSessionOptions();case.setUp()
    try:
        async def run(agent,keep):
            row=case.request('session/new',case.in_band_params(agent))['result'];sid=row['sessionId']
            assert case.server._session_path(sid).is_file()
            sent=[]
            async def send(method,params,timeout):
                sent.append(method)
                assert 'result' in case.request(method,params)
            runtime=SimpleNamespace(acp_backend='kiro-byo',_dead=False,_process=object(),_harness=SimpleNamespace(teardown=SimpleNamespace(method='session/close',notification=False,local_only=False)),_unconfirmed_teardowns=set(),_unclaimed_new_sessions=set(),_session_harness_states={},_send_and_await=send,unregister_session=lambda sid:None)
            runtime.terminate_session=lambda sid,**kw:terminate(runtime,sid,**kw)
            handle=SimpleNamespace(_runtime=runtime,_session_id=sid,active_agent=agent,keep_transcript=keep,memory_mode='persistent',_cancel_hook_tasks=lambda:None,_release_ending=lambda:None,_cleanup_transcript=lambda:None)
            await destroy(handle)
            assert sid not in case.server.sessions
            return sent,case.server._session_path(sid).exists()
        assert asyncio.run(run('kirocrew-lite',False))==(['session/delete'],False)
        assert asyncio.run(run('kirocrew-lite',True))==(['session/close'],True)
        assert asyncio.run(run('kirocrew-main',False))==(['session/close'],True)
    finally:case.doCleanups()
