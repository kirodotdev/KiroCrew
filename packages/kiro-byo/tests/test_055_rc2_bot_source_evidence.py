"""RC2 R-SUB-3: report three distinct source gates without granting worker tools."""
from kiro_byo.host.crew_native_probe import inspect_bot_worker_source, inspect_native_registration


def test_rc2_known_gates_do_not_fabricate_worker_permission():
    code='''ACP_BACKENDS_MEMBER_CAPABILITIES = frozenset({ACP_BACKEND_KIRO_BYO})
ACP_BACKENDS_MEMBER_DISPATCH = frozenset({ACP_BACKEND_KAS, ACP_BACKEND_KIRO_BYO})
ACP_BACKENDS_MATE_WORKER_KIT = frozenset({ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE})
'''
    evidence=inspect_bot_worker_source(code)
    assert evidence['gates']['ACP_BACKENDS_MEMBER_CAPABILITIES']=='declared'
    assert evidence['gates']['ACP_BACKENDS_MEMBER_DISPATCH']=='declared'
    assert evidence['gates']['ACP_BACKENDS_MATE_WORKER_KIT']=='not_declared'
    assert evidence['bot_worker_verified'] is False


def test_all_declared_is_still_not_a_live_bot_verdict():
    code='\n'.join(f'{name} = frozenset({{ACP_BACKEND_KIRO_BYO}})' for name in (
        'ACP_BACKENDS_MEMBER_CAPABILITIES','ACP_BACKENDS_MEMBER_DISPATCH',
        'ACP_BACKENDS_MATE_WORKER_KIT'))
    evidence=inspect_bot_worker_source(code)
    assert all(v=='declared' for v in evidence['gates'].values())
    assert evidence['bot_worker_verified'] is False


def test_dynamic_set_and_unknown_source_fail_to_unknown():
    code='ACP_BACKENDS_MEMBER_CAPABILITIES = prior | frozenset({ACP_BACKEND_KIRO_BYO})'
    evidence=inspect_bot_worker_source(code)
    assert evidence['gates']['ACP_BACKENDS_MEMBER_CAPABILITIES']=='unknown'
    assert inspect_bot_worker_source(None)['state']=='source_unavailable'
    assert inspect_bot_worker_source('not valid python!')['state']=='source_invalid'


def test_read_only_probe_does_not_edit_or_import_host(tmp_path):
    root=tmp_path/'kiro_crew'/'agent_sdk'
    root.mkdir(parents=True)
    member=root/'backends_members.py'
    content='ACP_BACKENDS_MATE_WORKER_KIT = frozenset({ACP_BACKEND_KAS})\n'
    member.write_text(content)
    status=inspect_native_registration(tmp_path/'kiro_crew')
    assert status['bot_worker_source']['gates']['ACP_BACKENDS_MATE_WORKER_KIT']=='not_declared'
    assert status['bot_worker_source']['bot_worker_verified'] is False
    assert member.read_text()==content
