"""Focused RC3 release regressions. Offline checks; never a Windows acceptance claim."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import stat
import zipfile

import pytest

from kiro_byo import mode_plugin_install
from kiro_byo.config import _ALLOWED_TRANSPORTS, ModelSpec
from kiro_byo.providers.feature_contracts import feature_contracts
from kiro_byo.providers.registry import _ADAPTERS
from kiro_byo.providers.protocol_families import protocol_family

CORE = Path(__file__).resolve().parents[1]
SOURCE = CORE.parent
SPEC = importlib.util.spec_from_file_location('byo_release_guard', CORE / 'scripts/build_release.py')
BUILDER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILDER)


def _special_member_zip(mode: str, member: str) -> bytes:
    root = SOURCE / mode
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name in ('manifest.json', 'policy.json'):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = ((stat.S_IFCHR if name == member else stat.S_IFREG) | 0o644) << 16
            archive.writestr(info, (root / name).read_bytes())
    return buffer.getvalue()


def test_core_release_builder_rejects_symlinks_not_just_source_packer(tmp_path, monkeypatch):
    fake_core = tmp_path / 'Core'
    (fake_core / 'docs').mkdir(parents=True)
    secret = tmp_path / 'private-config.txt'
    secret.write_text('must never enter app ZIP')
    link = fake_core / 'docs' / 'accidental-link.md'
    try:
        link.symlink_to(secret)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f'local environment cannot create test symlinks: {exc}')
    monkeypatch.setattr(BUILDER, 'ROOT', fake_core)
    with pytest.raises(ValueError, match='symlink|junction|redirected'):
        BUILDER.all_files()
    assert secret.read_text() == 'must never enter app ZIP'


@pytest.mark.parametrize('mode', ['Tiga', 'Dyna'])
@pytest.mark.parametrize('member', ['manifest.json', 'policy.json'])
def test_mode_zip_rejects_special_file_members_without_state_changes(mode, member, tmp_path):
    payload = _special_member_zip(mode, member)
    with pytest.raises(mode_plugin_install.ModePluginInstallError, match='invalid ZIP member'):
        mode_plugin_install.install(mode.lower(), payload, home=tmp_path)
    assert not (tmp_path / 'data').exists()


def test_registered_transports_match_declared_contracts_and_are_passive():
    assert {"xiaomi-mimo-chat", "xiaomi-mimo-responses"} <= set(_ADAPTERS)
    assert set(_ALLOWED_TRANSPORTS) == set(_ADAPTERS)
    model = ModelSpec(provider_id='p', provider_name='P', model_id='m', name='M')
    for name in _ADAPTERS:
        assert protocol_family(name) is not None
        for item in feature_contracts(name, model).values():
            assert item['deployment_verified'] is False
            assert item['source'] == 'installed_adapter_contract'
    assert feature_contracts('not-installed-responses', model)['thinking_off']['state'] == 'unmapped'


def test_core_release_excludes_historical_exe_path_and_unapproved_metadata():
    files = BUILDER.all_files()
    app = {path.as_posix() for path in BUILDER.app_files(files)}
    assert not any(path.startswith('tools/') for path in app)
    assert not any(path.lower().endswith(('.exe', '.whl', '.zip')) for path in app)
    assert 'integration/kiro_crew/current/overlay/src/kiro_crew/acp/harness/kiro_byo.py' in app
    info = json.loads((CORE / 'BUILD_INFO.json').read_text(encoding='utf-8'))
    assert info['release_approved'] is False
    assert info['windows_e2e'] == 'not_verified'


@pytest.mark.parametrize('name', ['config/.env', 'config/.env.production',
                                  'config/Providers.JSON', 'backend/debug.log',
                                  'config/private.pem', 'ui/config.bak'])
def test_app_builder_rejects_accidental_private_artifacts(tmp_path, monkeypatch, name):
    monkeypatch.setattr(BUILDER, 'ROOT', tmp_path)
    artifact = tmp_path / name
    artifact.parent.mkdir(parents=True)
    artifact.write_text('synthetic private artifact')
    with pytest.raises(ValueError, match='private|sensitive|unreviewed'):
        BUILDER.all_files()
    assert artifact.read_text() == 'synthetic private artifact'
