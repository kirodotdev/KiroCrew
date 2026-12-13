"""Cardinal long-window and compression feedback regressions (offline)."""
from types import SimpleNamespace

from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.cardinal.context_budget import project_context, _token_estimate
from kiro_byo.session.session_compaction import SessionCompactionMixin


def test_large_window_keeps_more_than_fixed_4k_tool_excerpt():
    rows = [{'role':'user','content':'old'},
            {'role':'assistant','content':'read'},
            {'role':'tool','content':'a'*450000},
            {'role':'user','content':'continue'}]
    result = project_context(rows, [], context_window=128000,
                             max_output_tokens=8000, active_from=3)
    assert result.omitted == 0 and result.clipped_tools == 1
    assert len(result.messages[2]['content']) > 300000
    assert result.after <= result.input_budget
    assert result.after == 16 + _token_estimate([]) + sum(8 + _token_estimate(r) for r in result.messages)
    assert len(rows[2]['content']) == 450000


def test_tight_window_retains_tool_group_when_short_excerpt_fits():
    rows = [{'role':'user','content':'old'}, {'role':'assistant','content':'read'},
            {'role':'tool','content':'x'*20000}, {'role':'user','content':'continue'}]
    result = project_context(rows, [], context_window=1000, max_output_tokens=200, active_from=3)
    assert result.omitted == 0 and result.clipped_tools == 1
    assert result.after <= result.input_budget


def test_million_token_window_no_artificial_cap():
    rows = [{'role':'user','content':'a'*1500000}, {'role':'user','content':'continue'}]
    result = CardinalSystem.fit_context(rows, [], context_window=1000000,
                                       max_output_tokens=32000, active_from=1)
    assert result.messages is rows
    assert result.input_budget == 968000 and result.omitted == 0


def test_compaction_receipt_emitted_only_after_commit_and_not_fake_usage():
    class Harness(SessionCompactionMixin):
        def __init__(self): self.events=[]
        def _emit_summarization_info(self, session, kind, **kwargs): self.events.append(kind)
        def _compact_session(self, *args, **kwargs): return 'short summary'
        def _persist_compacted_summary(self, session, summary):
            self.events.append('persisted'); session.messages[:] = [{'role':'user','content':summary}]
        def _runtime_event(self, name, session, *, data): self.events.append((name,data))
    h=Harness(); session=SimpleNamespace(messages=[{'role':'user','content':'old '*1000}])
    result=h._run_compaction(session, None, SimpleNamespace(context_window=128000), '')
    assert result == ('short summary','')
    assert h.events[:3] == ['summarization_started','persisted','summarization_completed']
    name, receipt = h.events[3]
    assert name == 'context.compaction.committed'
    assert receipt['estimate_kind'] == 'transcript_only' and receipt['before'] > receipt['after']


def test_compaction_summary_uses_crew_rc6_field_and_legacy_alias():
    class Harness(SessionCompactionMixin):
        def notify(self, method, payload): self.payload=payload
    h=Harness()
    h._emit_summarization_info(SimpleNamespace(session_id='main'), 'summarization_completed', summary='preserved')
    meta=h.payload['update']['_meta']['kiro']
    assert meta['conversationSummary'] == meta['summary'] == 'preserved'
