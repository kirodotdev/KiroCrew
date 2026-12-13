"""BYO tools are a capability of the harness, not a keyword-triggered skill."""
import pytest
from test_096_shared_specialist_discovery import _native_session
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.config import KiroByoConfig

@pytest.mark.parametrize('prompt', ['hello', 'ลองอีกครั้ง', 'それをお願い', '可以吗？', ''])
def test_qualified_specialist_is_visible_without_intent(tmp_path, monkeypatch, prompt):
    s, r, cfg = _native_session(tmp_path, monkeypatch)
    try:
        r._prepare_native_tool_intents(s, prompt)
        assert 'synthesize_speech' in {x['function']['name'] for x in r._active_tools_for_turn(s)}
        s.agent = AgentProjection(agent_id='restricted', tools_declared=True, tools=('read',))
        assert 'synthesize_speech' not in {x['function']['name'] for x in r._active_tools_for_turn(s)}
        s.agent = AgentProjection()
        s.native.refresh_catalogue(KiroByoConfig((), tool_only=True))
        assert 'synthesize_speech' not in {x['function']['name'] for x in r._active_tools_for_turn(s)}
    finally:
        s.native.close()

def test_runtime_self_description_preserves_agent_identity(tmp_path, monkeypatch):
    s, r, cfg = _native_session(tmp_path, monkeypatch)
    try:
        p = cfg.providers[0]
        text = AcpServer._runtime_system_message(p, p.models[0], native_tool_names=('synthesize_speech',))['content']
        assert 'Execution harness: Kiro BYO' in text
        assert 'no special user command' in text
        assert 'Do not substitute shell' in text
        assert 'not the Crew member/agent identity' in text
    finally:
        s.native.close()


def test_entire_shared_pool_is_visible_without_keywords(tmp_path, monkeypatch):
    import json
    from dataclasses import replace
    from test_080_cmr_image_video_handoff import _config
    from test_097_transcription_binding import fixture as asr
    from test_098_shared_media import fixture as media
    from test_092_specialist_wire_and_retrieval_integrity import _model as retrieval
    from test_cardinal_mixed_specialists import model
    from kiro_byo.specialist_contracts import MEDIA_TASKS
    from kiro_byo.specialist_tool_evidence import SPECIALIST_TOOLS
    from kiro_byo.providers.openai_compatible import _body
    s, r, cfg = _native_session(tmp_path, monkeypatch)
    try:
        # Use real native catalogue eligibility, not a mocked tool list.
        p = cfg.providers[0]
        models = [p.models[0], *[x.models[0] for x in _config().providers],
                  asr({'api_mode':'audio'})[1],
                  *[media(task)[1] for task in MEDIA_TASKS],
                  retrieval('embedding'), retrieval('rerank'),
                  model('vision', ('multimodal_understanding',)),
                  model('extract', ('information_extraction',), input_modalities=('text',)),
                  model('consult', ('text_generation',), input_modalities=('text',))]
        p = replace(p, models=tuple(replace(m, provider_id=p.id, provider_name=p.name,
                    model_id=f'model-{i}') for i,m in enumerate(models)))
        s.native.refresh_catalogue(KiroByoConfig((p,), tool_only=True))
        r._prepare_native_tool_intents(s, 'hello')
        tools = r._active_tools_for_turn(s)
        offered = {x['function']['name']: x for x in tools}
        assert SPECIALIST_TOOLS <= offered.keys()
        assert set(offered['media_specialist']['function']['parameters']['properties']['task']['enum']) == set(MEDIA_TASKS)
        assert set(offered['semantic_search']['function']['parameters']['properties']['mode']['enum']) >= {'embedding','rerank'}
        body = _body(p, 'lead', [{'role':'user','content':'hello'}], tools=tools)
        assert SPECIALIST_TOOLS <= {x['function']['name'] for x in body['tools']}
        # No provider/network/approval operation is needed to enumerate capabilities.
        assert sum(len(json.dumps(offered[n], ensure_ascii=False).encode()) for n in SPECIALIST_TOOLS) < 24*1024
        s.agent = AgentProjection(agent_id='zero', tools_declared=True, tools=())
        assert r._active_tools_for_turn(s) == []
    finally:
        s.native.close()
