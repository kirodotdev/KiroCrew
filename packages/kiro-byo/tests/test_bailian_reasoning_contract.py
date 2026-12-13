"""Offline contract matrix: same deployment facts for routing, UI and wire."""
import copy
import unittest
from dataclasses import replace

from kiro_byo.bailian_contract import _CONTRACTS, _RESPONSES_CONTRACTS, reasoning_contract, verified_bailian_chat
from kiro_byo.config import ProviderSpec, _provider_models
from kiro_byo.models.provider_admin import _public_model_rows
from kiro_byo.providers.transport_binding import _effective_provider
from kiro_byo.providers.qwen_chat import _body as chat_body, QwenChatError
from kiro_byo.providers.responses_api import _body as responses_body, ResponsesAPIError
from kiro_byo.cardinal.reasoning_control import resolve_thinking_mode

BASE = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
MESSAGES = [{'role': 'user', 'content': 'hello'}]
EXTRAS = {'thinking': {'type': 'disabled'}, 'reasoning': {'effort': 'none'}, 'enable_thinking': False, 'reasoning_effort': 'none', 'thinking_budget': 1000, 'thinking_token_budget': 123, 'chat_template_kwargs': {'enable_thinking': False, 'other': 1}, 'custom': 7}

class BailianContractTests(unittest.TestCase):
    def provider(self, transport='qwen-chat-v1', **kwargs):
        return ProviderSpec(id='ali', name='Ali', type=transport, base_url=BASE,
                            api_key='', models=(), extra_body=copy.deepcopy(EXTRAS), **kwargs)

    def chat(self, p, mid, mode, effort=None, tools=None):
        return chat_body(p, mid, MESSAGES, reasoning_effort=effort, thinking_mode=mode, model=None, tools=tools)

    def responses(self, p, mid, mode, effort=None):
        return responses_body(p, mid, MESSAGES, reasoning_effort=effort, thinking_mode=mode, model=None, cache_key='', tools=None)

    def test_chat_matrix(self):
        for mid, c in _CONTRACTS.items():
            for stream in (True, False):
                with self.subTest(mid=mid, stream=stream):
                    p = self.provider(stream=stream)
                    for level in c.levels or (None,):
                        b = self.chat(p, mid, 'on', level)
                        self.assertIs(b['enable_thinking'], True)
                        self.assertEqual(b.get('reasoning_effort'), level)
                        for key in ('thinking', 'reasoning', 'thinking_token_budget'):
                            self.assertNotIn(key, b)
                        if level or not c.allow_budget:
                            self.assertNotIn('thinking_budget', b)
                        self.assertEqual(b['chat_template_kwargs'], {'other': 1})
                        self.assertEqual(b['custom'], 7)
                    if c.can_disable:
                        off = self.chat(p, mid, 'off', 'max')
                        self.assertIs(off['enable_thinking'], False)
                        for key in ('thinking', 'reasoning', 'reasoning_effort', 'thinking_budget'):
                            self.assertNotIn(key, off)
                    else:
                        with self.assertRaises(QwenChatError):
                            self.chat(p, mid, 'off')
                    with self.assertRaises(QwenChatError):
                        self.chat(p, mid, 'on', 'wrong-level')
                    self.assertEqual(p.extra_body, EXTRAS)

    def test_responses_matrix(self):
        p = self.provider('qwen-responses')
        for mid,c in _RESPONSES_CONTRACTS.items():
            with self.subTest(mid=mid):
                if c.off_value == 'false':
                    for setting in ('on', 'off'):
                        body = self.responses(p, mid, setting)
                        self.assertIs(body['enable_thinking'], setting == 'on')
                        self.assertNotIn('reasoning', body)
                        self.assertNotIn('reasoning_effort', body)
                    with self.assertRaises(ResponsesAPIError): self.responses(p, mid, 'on', 'wrong')
                    continue
                for level in c.levels:
                    on = self.responses(p, mid, 'on', level)
                    self.assertEqual(on['reasoning'], {'effort': level})
                    for key in ('enable_thinking', 'thinking', 'thinking_budget', 'thinking_token_budget','reasoning_effort'):
                        self.assertNotIn(key,on)
                if c.can_disable:
                    self.assertEqual(self.responses(p, mid, 'off')['reasoning'], {'effort':'none'})
                else:
                    with self.assertRaises(ResponsesAPIError): self.responses(p, mid, 'off')
                with self.assertRaises(ResponsesAPIError): self.responses(p, mid, 'on', 'wrong')
        self.assertEqual(p.extra_body, EXTRAS)

    def test_runtime_ui_and_saved_preference(self):
        raw = {'id':'ali','name':'Ali','type':'openai-compatible','base_url':BASE,
               'models':[{'id':'glm-5.3','thinking_preference':'off','reasoning':{'mode':'toggle','thinking':{'supported':True,'can_disable':True}}}, {'id':'glm-5.2','thinking_preference':'off'}]}
        original = copy.deepcopy(raw)
        ptype, models, official = _provider_models(raw,'ali','Ali','custom',None,BASE,'openai-compatible', resolve_credentials=False, credential_record=None)
        rows,_ = _public_model_rows(raw,raw['models'],effective_type=ptype,official_endpoint=official,hidden_ids=set(),credential_record=None)
        self.assertFalse(models[0].reasoning_can_disable)
        self.assertEqual(resolve_thinking_mode(models[0],models[0].thinking_preference),'on')
        self.assertEqual(rows[0]['thinking_preference'],'on')
        self.assertEqual(rows[0]['stored_thinking_preference'],'off')
        self.assertFalse(rows[0]['capabilities_preview']['reasoning']['thinking']['can_disable'])
        self.assertTrue(models[1].reasoning_can_disable)
        self.assertEqual(resolve_thinking_mode(models[1],models[1].thinking_preference),'off')
        self.assertEqual(rows[1]['effective_transport'],'qwen-chat-v1')
        self.assertEqual(_effective_provider(self.provider('openai-compatible'),models[1]).type,'qwen-chat-v1')
        self.assertEqual(raw,original)

    def test_scope_and_tool_stream(self):
        for url in ('https://relay.test/v1','https://dashscope.aliyuncs.com.evil.test/compatible-mode/v1','http://dashscope.aliyuncs.com/compatible-mode/v1'):
            self.assertFalse(verified_bailian_chat(url))
            self.assertIsNone(reasoning_contract(url,'/chat/completions','qwen-chat-v1','glm-5.3'))
        self.assertFalse(verified_bailian_chat(BASE,'https://relay.test/chat/completions'))
        self.assertIsNone(reasoning_contract(BASE,'/chat/completions','qwen-chat-v1','glm-unknown'))
        self.assertIsNone(reasoning_contract(BASE,'/chat/completions','zhipu-chat-v4','glm-5.3'))
        tools=[{'type':'function','function':{'name':'demo','parameters':{'type':'object'}}}]
        self.assertTrue(self.chat(self.provider(stream=True),'glm-5.2','on',tools=tools)['tool_stream'])
        self.assertNotIn('tool_stream',self.chat(self.provider(stream=False),'glm-5.2','on',tools=tools))
