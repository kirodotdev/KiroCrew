from types import SimpleNamespace

from kiro_byo.cardinal.context_budget import SUMMARY_PREFIX, project_context
from kiro_byo.session.session_compaction import _compaction_transcript
from kiro_byo.session.session_events import append_message, compact_to_summary, derive_messages, clear_messages, reset_messages
from kiro_byo.cardinal.system import CardinalSystem


def test_compaction_keeps_tool_identity_and_association_without_private_state():
    text = _compaction_transcript([
        {'role':'assistant','content':None,'tool_calls':[{'id':'call1','function':{'name':'read_file','arguments':'{"path":"a.py"}'}}], '_kiro_provider_context':{'secret':'PRIVATE'}},
        {'role':'tool','tool_call_id':'call1','content':'found value'},
    ])
    assert 'read_file' in text and text.count('call1') == 2
    assert 'a.py' not in text  # raw tool arguments are not newly disclosed
    assert 'PRIVATE' not in text


def test_summary_survives_recent_history_pressure():
    rows = [{'role':'user','content':SUMMARY_PREFIX+'original constraint'},
            {'role':'user','content':'x'*2400},
            {'role':'user','content':'continue'}]
    result = project_context(rows, [], context_window=1000, max_output_tokens=200, active_from=2)
    assert rows[0] in result.messages and rows[-1] in result.messages
    assert result.after <= result.input_budget


def test_checkpoint_preserves_direct_mutation_and_recovers_only_current_epoch():
    s = SimpleNamespace(messages=[{'role':'user','content':'old detail'}], events=[])
    compact_to_summary(s, {'role':'user','content':SUMMARY_PREFIX+'short'})
    checkpoint = s.events[-1]['data']['checkpoint']
    assert checkpoint['source_end'] == len(s.events)-1
    assert derive_messages(s.events) == s.messages
    assert CardinalSystem.recover_checkpoint(s.events) == [{'role':'user','content':'old detail'}]
    append_message(s, {'role':'user','content':'continue'})
    assert CardinalSystem.recover_checkpoint(s.events)[0]['content'] == 'old detail'
    clear_messages(s, reason='user clear')
    assert CardinalSystem.recover_checkpoint(s.events) == []


def test_checkpoint_never_restores_provider_state_and_respects_reset():
    s = SimpleNamespace(messages=[], events=[])
    append_message(s, {'role':'assistant','content':'answer','_kiro_provider_context':{'secret':'PRIVATE'}})
    compact_to_summary(s, {'role':'user','content':SUMMARY_PREFIX+'short'})
    assert CardinalSystem.recover_checkpoint(s.events) == [{'role':'assistant','content':'answer'}]
    reset_messages(s, [{'role':'user','content':'new epoch'}], reason='replace')
    assert CardinalSystem.recover_checkpoint(s.events) == []


def test_checkpoint_recovery_is_bounded_and_skips_host_envelopes():
    s = SimpleNamespace(messages=[], events=[])
    append_message(s, {'role':'user','content':'old '*10000})
    append_message(s, {'role':'user','content':'[SESSION CONTEXT] hidden [END OF SESSION CONTEXT]'})
    append_message(s, {'role':'assistant','content':'recent evidence'})
    compact_to_summary(s, {'role':'user','content':SUMMARY_PREFIX+'short'})
    assert CardinalSystem.recover_checkpoint(s.events, token_budget=100) == [{'role':'assistant','content':'recent evidence'}]
    assert CardinalSystem.recover_checkpoint(s.events, token_budget=1) == []
    assert CardinalSystem.recover_checkpoint(s.events+[{'seq':999}]) == []


def test_oversized_generated_summary_never_commits(monkeypatch):
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.providers.base import ChatTurn
    from kiro_byo.session.session_compaction import SessionCompactionMixin
    from kiro_byo.cardinal.context_budget import ContextBudgetExceeded
    import pytest
    class Harness(SessionCompactionMixin):
        def _reasoning_wire_value(self, *args): return ''
    session = Session('s', '.', 'm')
    append_message(session, {'role':'user','content':'original task'})
    original = list(session.events)
    model = ModelSpec('p','P','m','M',context_window=2048,max_output_tokens=512)
    provider = ProviderSpec('p','P','openai-compatible','https://example.test/v1','',(model,))
    monkeypatch.setattr(CardinalSystem, 'configured_context_limit', staticmethod(lambda: None))
    monkeypatch.setattr('kiro_byo.session.session_compaction.chat_completion_turn', lambda *a, **k: ChatTurn(text='a'*6000))
    with pytest.raises(ContextBudgetExceeded):
        Harness()._compact_session(session, provider, model, '')
    assert session.events == original
    assert session.messages == [{'role':'user','content':'original task'}]
