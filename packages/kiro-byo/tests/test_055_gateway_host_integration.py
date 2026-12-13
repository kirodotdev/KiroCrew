"""0.5.0-style host registration must not weaken the 0.5.5 gateway."""
from pathlib import Path
import hashlib
import json
import pytest
from kiro_byo.host import integration_manager as im

ROOT = Path(__file__).resolve().parents[1]


def test_explicit_confirmation_required_before_any_host_access(monkeypatch, tmp_path):
    monkeypatch.setattr(im, 'running_crew', lambda: (_ for _ in ()).throw(AssertionError('host must not be probed')))
    with pytest.raises(im.IntegrationError, match='explicit confirmation'):
        im.install_from_app(ROOT, tmp_path/'data', version='0.5.5')
    assert not (tmp_path/'data').exists()


def test_unsupported_crew_rejected_without_writes(monkeypatch, tmp_path):
    site = tmp_path/'site'; package = site/'kiro_crew'
    package.mkdir(parents=True)
    file = package/'foreign.txt'; file.write_text('keep this file')
    before = hashlib.sha256(file.read_bytes()).digest()
    monkeypatch.setattr(im, 'running_crew', lambda: ('0.11.9',package,site))
    with pytest.raises(im.IntegrationError, match='not supported'):
        im.install_from_app(ROOT, tmp_path/'byo', version='0.5.5', confirm_host_modification=True)
    assert hashlib.sha256(file.read_bytes()).digest() == before
    assert not (tmp_path/'byo').exists()


def test_bundle_has_exact_byo_legacy_host_registration_not_provider_payload():
    adapter = ROOT/'integration/kiro_crew/current'
    manifest=json.loads((adapter/'manifest.json').read_text())
    compat=json.loads((adapter/'compatibility.json').read_text())
    assert compat['source_evidence']['version']=='0.15.0-rc.6'
    from kiro_byo.host import backend_patch
    generated = compat['generated_files']
    assert len(generated) == len(set(generated))
    assert set(generated) == set(backend_patch.TARGET_FILES)
    assert set(generated).isdisjoint(compat['created_files'])
    assert set(manifest['files']) == set(generated) | set(compat['created_files'])
    assert all(path.startswith('src/kiro_crew/') and '..' not in Path(path).parts for path in manifest['files'])
    assert compat['created_files'] == ['src/kiro_crew/acp/harness/kiro_byo.py']
    assert 'src/kiro_crew/acp/harness/kiro_byo.py' in manifest['files']
    assert 'ACP_BACKEND_KIRO_BYO' in (ROOT/'src/kiro_byo/host/crew_current_patch.py').read_text()
    for private_file in ('src/kiro_byo/policy_packs/tiga.json',
                         'src/kiro_byo/policy_packs/dyna.json',
                         'src/kiro_byo/gaia_private'):
        assert not (ROOT/private_file).exists()


def test_host_routes_require_owner_confirmation_and_stay_off_gw_startup():
    code=(ROOT/'backend/routes.py').read_text()
    part=code.split('async def install_integration(',1)[1].split('async def uninstall_integration(',1)[0]
    assert 'require_owner' in part and 'host_integration_install' in part
    assert '{"confirm": True}' in part and 'confirm_host_modification=True' in part
    assert 'asyncio.to_thread(' in part
    assert 'gateway_provider_routing_owned_by' in part
    # No dynamic patch package loaded in normal provider or ACP startup.
    for filename in ('tools/kiro_byo_acp_entry.py', 'src/kiro_byo/models/provider_admin.py'):
        assert 'crew12_patch' not in (ROOT/filename).read_text()
