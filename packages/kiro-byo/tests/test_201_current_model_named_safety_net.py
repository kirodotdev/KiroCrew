"""Offline contract test for the model-name safety net.

Not a live Crew/provider or Windows verification. Proves that the per-session
model catalogue always contains a named row for currentModelId, so the host
0.14 model chip / title resolve a display name instead of the raw wire id.
"""
from types import SimpleNamespace

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.acp.acp_server import AcpServer


def _config():
    model = ModelSpec('local', 'Local', 'test-model', 'Test model')
    provider = ProviderSpec('local', 'Local', 'openai-compatible', 'http://127.0.0.1:1/v1', '', (model,))
    return KiroByoConfig((provider,))


def test_background_legacy_type_not_reintroduced_as_selectable_row(monkeypatch):
    cfg = _config()
    monkeypatch.setattr(AcpServer, '_type_model_entries', classmethod(
        lambda cls, c: [('kiro-byo-type:tiga:multi', 'Tiga — Multi', 'desc')]))
    session = SimpleNamespace(agent=SimpleNamespace(agent_id='kirocrew-lite'), model='kiro-byo-type:tiga:multi')
    payload = AcpServer._session_models_payload(session, cfg)
    assert payload['currentModelId'] == ''
    assert all('kiro-byo-type:' not in r['modelId'] for r in payload['availableModels'])
    assert all(r['modelId'] != 'auto' for r in payload['availableModels'])


def test_background_current_concrete_keeps_named_row(monkeypatch):
    """A background session filtered to its pinned model still names the row."""
    cfg = _config()
    monkeypatch.setattr(AcpServer, '_is_kirocrew_background_session', classmethod(lambda cls, s: True))
    # Background filter keeps only explicit_background_model ids; force it to
    # drop everything so the safety net must re-add the current concrete model.
    import kiro_byo.acp.acp_server as mod
    monkeypatch.setattr(mod, 'explicit_background_model', lambda v: '')
    session = SimpleNamespace(
        agent=SimpleNamespace(agent_id='kirocrew-lite'),
        model='Test model',
    )
    payload = AcpServer._session_models_payload(session, cfg)
    current = payload['currentModelId']
    row = next((r for r in payload['availableModels'] if r['modelId'] == current), None)
    assert row is not None
    assert row['name'] == 'Test model'


def test_safety_net_does_not_duplicate_when_present():
    """When the current row already exists, the net adds nothing (regression)."""
    cfg = _config()
    session = SimpleNamespace(
        agent=SimpleNamespace(agent_id='kirocrew-knowledge'),
        model='Test model',
    )
    payload = AcpServer._session_models_payload(session, cfg)
    ids = [r['modelId'] for r in payload['availableModels']]
    assert ids == ['auto', 'Test model']
    assert ids.count('Test model') == 1
