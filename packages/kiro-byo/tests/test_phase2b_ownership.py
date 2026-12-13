"""Executable boundary regressions for the session and resource refactor."""
from pathlib import Path
import json

from kiro_byo import config
from kiro_byo.cardinal import cardinal_context, media_contracts, form_decision
from kiro_byo.models import model_intelligence, model_profile_notes, provider_admin
from kiro_byo.runtime import mcp_result_media
from kiro_byo.session.session_state import Session
from kiro_byo.session.session_events import begin_turn_transcript, derive_messages


def test_context_limit_reads_config_not_admin(tmp_path, monkeypatch):
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    path = config.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'providers': [], 'preferences': {'context_limit': 4096}}))
    def forbidden(*args, **kwargs):
        raise AssertionError('management must not own runtime preference reads')
    monkeypatch.setattr(provider_admin, '_read_raw', forbidden)
    assert cardinal_context.configured_context_limit() == 4096
    assert form_decision.settings_from_preferences is config.settings_from_preferences
    assert cardinal_context.normalize_context_limit is config.normalize_context_limit


def test_media_and_profile_vocab_have_single_authority():
    assert mcp_result_media.media_token_allowance is media_contracts.media_token_allowance
    assert mcp_result_media.NATIVE_MEDIA_TYPES is media_contracts.NATIVE_MEDIA_TYPES
    assert model_profile_notes.PROFILE_FIELDS is model_intelligence.PROFILE_FIELDS
    assert model_profile_notes._ALLOWED is model_intelligence._ALLOWED


def test_anchor_owns_correlation_and_resets_turn_local_projections():
    s = Session('test', '.', 'echo')
    for index in range(2):
        prior = s.paid_turn
        if prior is not None:
            assert prior.claim('prior-turn')
        s.active_agent_join_status = 'completed'
        msg = {'role': 'user', 'content': str(index)}
        start, seq = begin_turn_transcript(s, msg, recovery_run_id='run', recovery_strategy='resume')
        assert start == index
        assert s.active_turn_id == f'test:{seq}'
        assert s.messages[-1] == msg
        assert derive_messages(s.events) == s.messages
        assert not s.paid_turn.snapshot()
        if prior is not None:
            assert not prior.current() and prior.snapshot() == frozenset({'prior-turn'})
        assert s.active_agent_join_status == 'not_observed'
        assert s.events[seq-1]['data']['recovery_run_id'] == 'run'
