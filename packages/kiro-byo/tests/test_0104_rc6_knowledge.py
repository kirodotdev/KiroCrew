"""Reduced RC6 source contract, without a live provider or host."""
from types import SimpleNamespace
import pytest
from kiro_byo.host.crew_knowledge_patch import patch_owner, patch_session_owner, PatchError
from test_176_knowledge_and_compact_type import SOURCE as POOL
from test_178_knowledge_shared_session import SOURCE as SESSION


def test_rc6_worker_resolver_and_unknown_resolver_refusal():
    rc6 = SESSION
    patched = patch_session_owner(rc6)
    assert 'extraction_backend.worker_model, self._backend_key)' in patched
    assert 'resolve_knowledge_model, model)' in patched
    assert 'strict_model=self._backend == "kiro-byo"' in patched
    assert patch_session_owner(patched) == patched
    with pytest.raises(PatchError):
        patch_session_owner(rc6.replace('extraction_backend.worker_model', 'unknown.worker_model'))


def test_rc6_explicit_backend_pick():
    rc6 = POOL
    cfg = {'agent': {'acp_backend': 'kiro-byo'}, 'knowledge': {}}
    scope = dict(_read_config=lambda: cfg, _section=lambda d,k:d.get(k,{}),
        backend_from_stored=lambda x:x, resolve_selected_backend=lambda x:x,
        capabilities_for=lambda x:SimpleNamespace(honors_zero_tool_ban=True, acp_client_spawnable=x=='native'),
        _extraction_pick=SimpleNamespace(stored_pick=lambda d,k:d['knowledge'].get(k),selection=lambda p,d,s:p))
    patched = patch_owner(rc6)
    assert patch_owner(patched) == patched
    exec(patched, scope)
    pick = scope['_get_acp_backend']
    assert pick(sessions='kiro-byo', pick_key='extraction_backend') == 'kiro-byo'
    cfg['knowledge']['extraction_backend']='native'
    assert pick(sessions='kiro-byo', pick_key='extraction_backend') == 'native'
    cap=scope['capabilities_for']; scope['capabilities_for']=lambda x:SimpleNamespace(honors_zero_tool_ban=False,acp_client_spawnable=True)
    assert pick(sessions='kiro-byo', pick_key='extraction_backend') == 'kiro'
    scope['capabilities_for']=cap
    cfg['agent']['acp_backend']='native'
    cfg['knowledge']['extraction_backend']='kiro-byo'
    assert pick(sessions='kiro-byo', pick_key='extraction_backend') == 'kiro-byo'
    with pytest.raises(scope['KnowledgeHarnessUnavailable']):
        pick(sessions='native', pick_key='extraction_backend')


def test_rc6_floor_and_future_source_candidates():
    from kiro_byo.host.integration_manager import _crew12_version_candidate
    for v in ('0.12.0', '0.14.0', '0.15.0-rc.5', '0.15.0-beta.8'):
        assert not _crew12_version_candidate(v)
    for v in ('0.15.0-rc.6', '0.15.0rc6', '0.15.0-rc.7', '0.15.0', '0.16.0-rc.1'):
        assert _crew12_version_candidate(v)


def test_old_knowledge_contract_refused():
    with pytest.raises(PatchError):
        patch_owner(POOL.replace(", pick_key=None", ""))
    with pytest.raises(PatchError):
        patch_session_owner(SESSION.replace("extraction_backend.worker_model, self._backend_key", "_pool._knowledge_spec_model"))
