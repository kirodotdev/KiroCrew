import json
from kiro_byo.runtime.mcp_client import McpManager

render = McpManager._render_tool_result

def test_structured_fields_not_lost_behind_text():
    result = render({'content':[{'type':'text','text':'Found workbook'}],
                     'structuredContent':{'sheets':['实验','Results'],'rows':42}})
    assert 'Found workbook' in result and '实验' in result and '42' in result


def test_equivalent_json_text_not_duplicated():
    data = {'rows':42, 'sheet':'实验'}
    text = json.dumps(data, ensure_ascii=False)
    assert render({'content':[{'type':'text','text':text}], 'structuredContent':data}) == text


def test_large_structured_preview_bounded_and_explicit():
    result = render({'structuredContent':{'blob':'x'*1000000}})
    assert len(result) < 33000 and 'truncated' in result


def test_structured_error_and_small_fallback():
    data = {'rows':42}
    assert json.loads(render({'structuredContent':data})) == data
    result = render({'content':[{'type':'text','text':'failed'}], 'structuredContent':data,'isError':True})
    assert result.startswith('Error: MCP tool reported failure') and '42' in result
