"""Current release identity must be consistent without implying host/API release approval."""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from kiro_byo import __version__
from backend.engine_panel import VERSION as ENGINE_PANEL_VERSION
from kiro_byo.protocol import AGENT_VERSION
from kiro_byo.host.integration_manager import _runtime_matches_app

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT.parent


def test_application_package_agent_and_build_metadata_agree():
    version = (ROOT / 'VERSION').read_text().strip()
    assert re.fullmatch(r'0\.\d+\.\d+', version)
    assert __version__ == AGENT_VERSION == ENGINE_PANEL_VERSION == version
    assert json.loads((ROOT / 'app.json').read_text())['version'] == version
    assert tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version'] == version
    build = json.loads((ROOT / 'BUILD_INFO.json').read_text())
    assert build['version'] == version
    assert build['build_id'].startswith(f'{version}+')
    assert build['release_approved'] is False
    assert build['windows_e2e'] == 'not_verified'


def test_prior_runtime_version_cannot_impersonate_current_build():
    digest = 'a' * 64
    current = (ROOT / 'VERSION').read_text().strip()
    assert _runtime_matches_app(current, digest, current, digest)
    assert not _runtime_matches_app('0.9.5', digest, current, digest)
    assert not _runtime_matches_app('0.9.3', digest, current, digest)
    assert _runtime_matches_app('0.9.1', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.9.0', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.12', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.11', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.10', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.9', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.8', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.7', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.6', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.5', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.2', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.1', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.8.0', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.9', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.8', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.7', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.6', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.5', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.4', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.3', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.1', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.7.0', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.6.9', digest, '0.9.1', digest)
    assert not _runtime_matches_app('0.9.1', 'b' * 64, '0.9.1', digest)


def test_plugins_have_independent_manifest_versions_and_versionless_archives():
    for item in ('Tiga', 'Dyna'):
        manifest = json.loads((SOURCE / item / 'manifest.json').read_text())
        assert manifest['id'] == item.lower()
        assert manifest['format'] == 'kiro-byo-mode'
        assert manifest['version'] == '1.0.0'
        import hashlib
        policy_bytes = (SOURCE / item / 'policy.json').read_bytes()
        assert json.loads(policy_bytes)['plugin_version'] == manifest['version']
        assert hashlib.sha256(policy_bytes).hexdigest() == manifest['sha256']
    manifest = json.loads((SOURCE / 'Gaia/manifest.json').read_text())
    assert manifest['version']=='1.0.0' and manifest['id']=='gaia'
    assert manifest['sha256']==hashlib.sha256((SOURCE/'Gaia/policy.json').read_bytes()).hexdigest()
    assert json.loads((ROOT/'BUILD_INFO.json').read_text())['plugin_versions']=={'Tiga':'1.0.0','Dyna':'1.0.0','Gaia':'1.0.0'}


def test_package_builder_names_derive_from_release_version():
    builder = (ROOT / 'scripts/build_release.py').read_text()
    assert "f'Kiro_BYO_{version}-release.zip'" in builder
    assert "f'Kiro_BYO_{version}-source.zip'" in builder
    assert "'release_approved':False" in builder
