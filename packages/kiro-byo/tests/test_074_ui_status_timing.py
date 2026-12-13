"""Small regression for the BYO panel's timing and background provenance boundaries."""
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def test_status_only_adds_safe_server_timing_without_changing_response_body():
    text=(ROOT/'backend/routes.py').read_text(encoding='utf-8')
    block=text.split('async def get_status(',1)[1].split('@guarded\nasync def get_mode_sync',1)[0]
    assert 'Server-Timing' in block
    assert 'byo_{name};dur=' in block
    assert 'asyncio.to_thread' in block
    assert 'result = _ok({' in block
    assert 'return result' in block
    assert 'credential' not in block.split('result.headers["Server-Timing"]',1)[1]


def test_background_form_provenance_is_non_authorizing_metadata_only():
    server=(ROOT/'src/kiro_byo/acp/acp_server.py').read_text(encoding='utf-8')
    state=(ROOT/'src/kiro_byo/session/session_state.py').read_text(encoding='utf-8')
    telemetry=(ROOT/'src/kiro_byo/runtime/turn_telemetry_builder.py').read_text(encoding='utf-8')
    persisted=(ROOT/'src/kiro_byo/session/session_store.py').read_text(encoding='utf-8')
    assert 'background_mode_pack = background_decision.pack' not in server
    assert 'background_mode_type = background_decision.policy' not in server
    assert 'background_mode_pack: str = ""' in state
    assert 'background_mode_type: str = ""' in state
    assert 'background_mode_pack=str(getattr(session' in telemetry
    assert '"background_mode_pack": str(session.background_mode_pack' in persisted
