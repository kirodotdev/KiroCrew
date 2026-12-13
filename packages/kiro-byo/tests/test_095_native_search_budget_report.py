"""One authorized native search request is not a guarantee of upstream tool accounting."""
import json
import pytest
from kiro_byo.models import provider_native_search as ns
from kiro_byo.web_tools import SafeWebClient
from test_095_provider_native_search import binding as openai_binding, response as openai_response
from test_095_anthropic_native_search import binding as claude_binding, response as claude_response

@pytest.mark.parametrize('vendor',['openai','claude'])
@pytest.mark.parametrize('count',[0,1,2,None])
def test_native_search_reported_budget(vendor,count,request,monkeypatch):
    binding=request.getfixturevalue(vendor+'_binding')
    payload=(openai_response if vendor=='openai' else claude_response)()
    if vendor=='openai':
        if count is not None:payload['usage']['web_search']={'num_requests':count}
    else:
        if count is None:payload['usage'].pop('server_tool_use',None)
        else:payload['usage']['server_tool_use']={'web_search_requests':count}
    monkeypatch.setattr(ns,'read_json_response',lambda *a,**k:payload)
    result=json.loads(ns.search(binding,dict(query='test',language='auto',freshness='any',max_results=8),SafeWebClient(),should_interrupt=lambda:False))
    assert result['search_budget']['requested_max_tool_calls']==1
    assert result['search_budget']['reported_requests']==count
    expected='unreported' if count is None else 'exceeded' if count>1 else 'inconsistent' if count==0 else 'within_reported_limit'
    assert result['search_budget']['status']==expected
    if count in (0,2):
        assert result['status']=='partial' and 'provider_summary' not in result
