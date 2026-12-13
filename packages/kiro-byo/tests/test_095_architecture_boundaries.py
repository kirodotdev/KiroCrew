"""Focused boundary regressions; no real provider requests or host mutation."""
import gc
import json
import queue
import threading
import weakref
from dataclasses import replace
from types import SimpleNamespace
from test_105_paid_specialist_intent_and_turn_receipts import new_paid_session
from unittest.mock import Mock

import pytest
from kiro_byo import native_tools as nt
from kiro_byo.models import provider_native_search as ns
from kiro_byo.runtime import mcp_transports as mt
from kiro_byo.models.connection_health import ConnectionHealth, specialist_health_scope, specialist_request_scope
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.runtime.native_tool_dispatch import NativeToolDispatchMixin
from test_095_provider_native_search import binding, response


def test_install_read_only_cannot_enable_paid_search(tmp_path, monkeypatch, binding):
    policy = replace(nt._load_native_policy(), read_only=True)
    monkeypatch.setattr(nt, '_load_native_policy', lambda: policy)
    rt = nt.NativeToolRuntime(tmp_path)
    try:
        spec = next(s for s in rt.specs() if s.name == 'web_search')
        assert 'provider_native' not in spec.input_schema['properties']['strategy']['enum']
        rt.validate('web_search', {'query':'test','strategy':'balanced'})
        with pytest.raises(nt.ToolValidationError):
            rt.validate('web_search', {'query':'test','strategy':'provider_native'})
    finally:
        rt.close()


class Host(NativeToolDispatchMixin):
    def _emit_tool_status(self,*a,**k): pass
    def _emit_tool_call(self,*a,**k): pass
    def _runtime_event(self,*a,**k): pass
    def _native_visible_to_agent(self,session,available): return available
    def _tool_interrupt_reason(self,*a): return ''


def make_session(rt, options):
    return new_paid_session(native=rt,host_options=options,private_connection_health=ConnectionHealth())


def test_side_chat_denies_before_permission_and_dispatch(tmp_path, monkeypatch, binding):
    rt=nt.NativeToolRuntime(tmp_path)
    try:
        rt.audit.record=Mock()
        host=Host(); host._request_tool_permission=Mock(return_value=False)
        mock=Mock(); monkeypatch.setattr(ns,'read_json_response',mock)
        s=make_session(rt,CrewSessionOptions(side_read_only=True))
        call=SimpleNamespace(call_id='c',name='web_search')
        out=host._execute_native_tool(s,call,{'query':'test','strategy':'provider_native'})
        assert 'denied' in out[0].lower()
        host._request_tool_permission.assert_not_called()
        mock.assert_not_called()
        assert not s.paid_turn.snapshot()
    finally: rt.close()


def test_side_chat_schema_keeps_independent_search(tmp_path, binding):
    rt=nt.NativeToolRuntime(tmp_path)
    try:
        tools=rt.tool_specs({'web_search'}, allow_provider_search=False)
        strategy=tools[0]['function']['parameters']['properties']['strategy']
        assert strategy['enum']==['balanced','multi_source']
        assert 'Provider_native' not in strategy['description']
        assert 'provider_native' in rt.tool_specs({'web_search'})[0]['function']['parameters']['properties']['strategy']['enum']
    finally: rt.close()


def test_private_search_uses_existing_private_health_scope(tmp_path, monkeypatch, binding):
    rt=nt.NativeToolRuntime(tmp_path)
    try:
        rt.audit.record=Mock()
        s=make_session(rt,CrewSessionOptions(memory_mode='incognito'))
        def send(*a,**k):
            assert specialist_health_scope.get() is s.private_connection_health
            assert specialist_request_scope.get()==s.active_turn_id
            return response()
        monkeypatch.setattr(ns,'read_json_response',send)
        inv=rt.validate('web_search',{'query':'test','strategy':'provider_native'})
        result=Host()._run_authorized_native_invocation(s,SimpleNamespace(call_id='c'),inv,permission_choice='allow_once',added_scope_roots=())
        assert json.loads(result[0])['status']=='ok'
        assert specialist_health_scope.get() is None
        assert specialist_request_scope.get()==''
    finally: rt.close()


def test_idle_stdio_reader_drops_consumed_message(monkeypatch):
    class Message(dict): pass
    refs=[]
    def loads(raw):
        message=Message(id=1,result={'content':'x'*100000})
        refs.append(weakref.ref(message))
        return message
    monkeypatch.setattr(mt.json,'loads',loads)
    responses=queue.Queue(maxsize=2)
    class Pipe:
        calls=0
        def readline(self,limit):
            self.calls+=1
            if self.calls==1: return b'{"id":1}\n'
            responses.get_nowait() # simulate caller consuming reply before idle
            gc.collect()
            assert refs[0]() is None
            return b''
    srv=mt.StdioMcpServer('fixture','unused',[],{})
    srv._ids=1
    srv._reader(SimpleNamespace(stdout=Pipe()),responses,threading.Event())
