"""Catalogue identity must be resolved before narrowing execution eligibility."""
from dataclasses import replace
import pytest
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.specialist_router import choose_specialist
from kiro_byo.acp.acp_server import AcpServer


def catalogue(*specs):
    providers = tuple(ProviderSpec(pid, pname, 'openai-compatible', 'https://example.invalid/v1', '',
        tuple(ModelSpec(pid,pname,mid,name,task_types=('agent_chat',)) for mid,name in models))
        for pid,pname,models in specs)
    return KiroByoConfig(providers, mode_pack='core',mode_type='auto')


def test_canonical_key_cannot_be_hijacked_by_display_label():
    c = catalogue(('q','Q',[('other','p/chat')]),('p','P',[('chat','Chat')]))
    p = c.providers[1]
    assert c.resolve_model('p/chat') == (p,p.models[0])
    assert c.public_model_id(c.providers[0].models[0]) != 'p/chat'
    assert choose_specialist(c,[(q,m) for q in c.providers for m in q.models], model='p/chat')[:2] == (p,p.models[0])


def test_specialist_pin_must_resolve_globally_before_task_filter():
    c = catalogue(('q','Q',[('other','p/chat')]),('p','P',[('chat','Chat')]))
    q = c.providers[0]
    with pytest.raises(ValueError, match='not eligible'):
        choose_specialist(c,[(q,q.models[0])],model='p/chat')


def test_reserved_acp_ids_do_not_appear_as_concrete_ids():
    c = catalogue(('p','P',[('one','Auto'),('two','auto'),('three','kiro-byo-type:tiga:multi')]))
    ids = [k for k,_ in AcpServer.available_models(c)]
    assert len(ids) == len(set(ids))
    assert sum(k.lower() == 'auto' for k in ids) == 1
    assert not any(k.lower().startswith('kiro-byo-type:') for k in ids)
    for m in c.models:
        assert c.resolve_model(c.public_model_id(m))[1] == m


def test_generated_labels_cannot_collide_with_another_generated_label():
    c = catalogue(('p','P',[('m','Name')]),('q','Q',[('x','Name (P)'),('y','Name (p) [m]'),('z','Name')]),('r','R',[('z','Name (p)')]))
    # Arrange labels first so every old fallback is occupied before p/m.
    c = replace(c, providers=(c.providers[1],c.providers[2],c.providers[0]))
    ids = [c.public_model_id(m) for m in c.models]
    assert len(ids) == len(set(ids))
    for m in c.models:
        assert c.resolve_model(c.public_model_id(m))[1] == m


def test_routing_and_structured_admission_resolve_transport_only_once(monkeypatch):
    from kiro_byo.providers import transport_binding
    from kiro_byo.cardinal.mode_router import _eligible, build_signals
    from kiro_byo.specialized_structured import structured_candidates
    c = catalogue(('p','P',[('m','Model')]))
    p = c.providers[0]
    m = replace(p.models[0], active_profile=(('structured_outputs', True),))
    p = replace(p, models=(m,))
    c = replace(c, providers=(p,))
    calls = []
    original = transport_binding._effective_provider
    def tracked(provider, model):
        calls.append(model.key)
        return original(provider, model)
    monkeypatch.setattr(transport_binding, '_effective_provider', tracked)
    # The exact shared resolver must supply the admitted wire to both callers.
    import kiro_byo.cardinal.mode_router as router
    import kiro_byo.specialized_structured as structured
    if hasattr(router, '_effective_provider'):
        monkeypatch.setattr(router, '_effective_provider', tracked)
    if hasattr(structured, '_effective_provider'):
        monkeypatch.setattr(structured, '_effective_provider', tracked)
    assert _eligible(p, m, build_signals('hello', [], has_image=False))[0]
    assert calls == ['p/m']
    calls.clear()
    assert structured_candidates(c) == [(p,m)]
    assert calls == ['p/m']
