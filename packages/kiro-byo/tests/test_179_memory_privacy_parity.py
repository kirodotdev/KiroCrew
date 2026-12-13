"""Crew 0.13.1 memory mode parity; no host, credentials or paid calls."""
from types import SimpleNamespace
import pytest
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.host.crew_context_probe import without_crew_memory
from kiro_byo.runtime.turn_runner import TurnRunnerMixin

@pytest.mark.parametrize('mode,include,read,write', [
    ('persistent',None,True,True), ('incognito',None,True,False),
    ('incognito',True,True,False), ('incognito',False,False,False),
    ('temporary',True,False,False), ('unknown',True,False,False),
])
def test_privacy_defaults(mode,include,read,write):
    p=CrewSessionOptions(memory_mode=mode,include_memory=include,crew_managed=True,confirmed=True)
    assert p.allows_memory == read
    assert p.allows_learning == write

@pytest.mark.parametrize('mode,tool,visible', [
    ('incognito','memory_recall',True), ('incognito','learn_list',True),
    ('incognito','learn_add',False), ('incognito','learn_delete',False),
    ('incognito','learn_update',False), ('temporary','memory_recall',False),
    ('temporary','learn_list',False), ('temporary','learn_add',False),
    ('temporary','search_chat_history',False), ('temporary','get_chat_session',False),
    ('temporary','list_sessions',False), ('persistent','learn_add',True),
])
def test_native_memory_tool_scope(mode,tool,visible):
    s=Session('s','.','fixture',host_options=CrewSessionOptions(memory_mode=mode,crew_managed=True,confirmed=True,permission_mode='normal'))
    b=SimpleNamespace(server_name='kirocrew-core',tool_name=tool,public_name='mcp__kirocrew-core__'+tool)
    assert TurnRunnerMixin._mcp_visible_to_agent(s,b)==visible
    assert s.host_tool_approval_required

@pytest.mark.parametrize('header,footer', [
    ('[Learned corrections — relevant]','[End of learned corrections]'),
    ('[Learned experience — relevant]','[End of learned experience]'),
    ('[Semantic Memory]','[End of semantic memory]'),
    ('[Episodic Memory]','[End of episodic memory]'),
    ('[Task facts]','[End of task facts]'),
    ('[REINJECTED AFTER COMPACTION — learned corrections]','[END REINJECTED]'),
])
@pytest.mark.parametrize('wrapped',[True,False])
def test_private_blocks_on_start_and_followup(header,footer,wrapped):
    prefix=('[SESSION CONTEXT -- reference.]\n' if wrapped else '[CURRENT DATE] Today\n')
    suffix=('[END OF SESSION CONTEXT]\n' if wrapped else '')
    text=prefix+header+'\nprivate fixture\n'+footer+'\n[Skill: test]\npublic steps\n[End of skill]\n'+suffix+'[CURRENT USER REQUEST — respond to this]\nHello'
    filtered=without_crew_memory({'role':'user','content':text})['content']
    assert 'private fixture' not in filtered
    assert 'public steps' in filtered and filtered.endswith('Hello')

def test_plain_user_text_not_treated_as_host_wrapper():
    text='Please explain [Learned corrections — example]\nprivate fixture\n[End of learned corrections]'
    assert without_crew_memory({'role':'user','content':text})['content']==text
