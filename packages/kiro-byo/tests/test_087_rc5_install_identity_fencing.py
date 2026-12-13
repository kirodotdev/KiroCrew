"""rc.5 synthetic disk-install provenance; not a live Windows/Crew test."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_byo.host import integration_manager as manager

REL = 'src/kiro_crew/new_owned.py'


def _fixture(tmp_path: Path, monkeypatch):
    root = tmp_path / 'Core'
    root.mkdir()
    (root / 'VERSION').write_text('0.6.0', encoding='utf-8')
    (root / 'integration' / 'kiro_crew' / 'current' / 'overlay').mkdir(parents=True)
    home = tmp_path / 'BYO-app'
    (home / 'data').mkdir(parents=True)
    site = tmp_path / 'site'
    crew = site / 'kiro_crew'
    crew.mkdir(parents=True)
    created = crew / 'new_owned.py'
    created.write_text('BYO seam\n', encoding='utf-8')
    adapter = tmp_path / 'adapter'
    overlay = adapter / 'overlay' / REL
    overlay.parent.mkdir(parents=True)
    overlay.write_text(created.read_text(encoding='utf-8'), encoding='utf-8')
    target = manager.IntegrationTarget('0.13.0-rc.5', crew, site, adapter, 'rc5 synthetic',
        {'files': [REL]}, {'generated_files': [], 'created_files': [REL]})
    runtime = site / 'kiro_byo'
    runtime.mkdir()
    source_code = root / 'src' / 'kiro_byo'
    source_code.mkdir(parents=True)
    (source_code / 'sample.py').write_text('ORIGINAL CODE\n', encoding='utf-8')
    (runtime / 'sample.py').write_text('ORIGINAL CODE\n', encoding='utf-8')
    (runtime / '_bootstrap_state.json').write_text(json.dumps({
        'kiro_byo_version': '0.6.0', 'kiro_byo_build': 'sha-test',
        'kiro_byo_home': str(home), 'crew_package': str(crew),
        'detected_version': '0.13.0-rc.5',
    }), encoding='utf-8')
    record = {
        'kiro_byo_version': '0.6.0', 'kiro_byo_build': 'sha-test',
        'kiro_byo_home': str(home), 'crew_package': str(crew),
        'site_packages': str(site), 'detected_version': '0.13.0-rc.5',
        'installed_by_pid': 132,
    }
    monkeypatch.setattr(manager, 'resolve_target', lambda *args: target)
    monkeypatch.setattr(manager, 'running_crew', lambda: ('0.13.0-rc.5', crew, site))
    monkeypatch.setattr(manager, '_app_build_id', lambda *args: 'sha-test')
    return root, home, record


def _status(root, home, record):
    (home / 'data' / 'integration.json').write_text(json.dumps(record), encoding='utf-8')
    return (manager.quick_integration_status(root, home),
            manager.integration_status(root, home))


def test_complete_install_is_bound_to_recorded_crew_app_and_runtime(tmp_path, monkeypatch):
    root, home, record = _fixture(tmp_path, monkeypatch)
    quick, full = _status(root, home, record)
    assert quick['installed'] is True and full['installed'] is True
    assert full['app_home_bound'] is True


@pytest.mark.parametrize('key,value', [
    ('kiro_byo_home', '/different-app-home'),
    ('crew_package', '/different-crew'),
    ('site_packages', '/different-site'),
    ('detected_version', '0.13.0-rc.4'),
    ('kiro_byo_build', 'stale-build'),
    ('kiro_byo_version', '0.5.4'),
    ('installed_by_pid', 'bad-pid'),
])
def test_foreign_or_corrupted_install_record_fails_closed(tmp_path, monkeypatch, key, value):
    root, home, record = _fixture(tmp_path, monkeypatch)
    record[key] = value
    quick, full = _status(root, home, record)
    assert quick['installed'] is False
    assert full['installed'] is False
    assert full['active'] is False
    assert full['runtime_current'] is True  # copy fingerprint is a separate fact
    assert full['has_recorded_state'] is True
    assert not full['host_acp_verified']


def test_missing_install_record_does_not_promote_patched_disk(tmp_path, monkeypatch):
    root, home, record = _fixture(tmp_path, monkeypatch)
    quick, full = _status(root, home, {})
    assert not quick['installed'] and not full['installed']
    assert full['has_recorded_state'] is False


def test_cross_app_runtime_bootstrap_binding_fails_closed(tmp_path, monkeypatch):
    root, home, record = _fixture(tmp_path, monkeypatch)
    runtime = tmp_path / 'site' / 'kiro_byo' / '_bootstrap_state.json'
    bootstrap = json.loads(runtime.read_text(encoding='utf-8'))
    bootstrap['kiro_byo_home'] = '/another-app'
    runtime.write_text(json.dumps(bootstrap), encoding='utf-8')
    quick, full = _status(root, home, record)
    assert not quick['installed'] and not full['installed']
    assert not full['app_home_bound']


def test_runtime_marker_cannot_hide_modified_or_missing_copied_code(tmp_path, monkeypatch):
    root, home, record = _fixture(tmp_path, monkeypatch)
    assert _status(root, home, record)[1]['installed']
    runtime = tmp_path / 'site' / 'kiro_byo' / 'sample.py'
    runtime.write_text('MODIFIED CODE\n', encoding='utf-8')
    full = _status(root, home, record)[1]
    assert full['runtime_current'] is False
    assert full['installed'] is False
    assert any(row.get('state') == 'runtime-content-mismatch' for row in full['pending_files'])
    runtime.unlink()
    assert _status(root, home, record)[1]['installed'] is False


def test_runtime_copied_source_ignores_python_bytecode_cache(tmp_path, monkeypatch):
    root, home, record = _fixture(tmp_path, monkeypatch)
    cache = tmp_path / 'site' / 'kiro_byo' / '__pycache__'
    cache.mkdir()
    (cache / 'sample.cpython-313.pyc').write_bytes(b'generated bytecode')
    full = _status(root, home, record)[1]
    assert full['installed'] is True


def test_foreign_module_cannot_linger_in_copied_runtime(tmp_path, monkeypatch):
    root, home, record = _fixture(tmp_path, monkeypatch)
    copied = tmp_path / 'site' / 'kiro_byo'
    (copied / 'legacy_unowned.py').write_text('legacy shadow code\n', encoding='utf-8')
    full = _status(root, home, record)[1]
    assert not full['runtime_current'] and not full['installed']


def test_redirected_runtime_source_is_refused(tmp_path, monkeypatch):
    root, home, record = _fixture(tmp_path, monkeypatch)
    copied = tmp_path / 'site' / 'kiro_byo'
    (copied / 'sample.py').unlink()
    original = root / 'src' / 'kiro_byo' / 'sample.py'
    try:
        (copied / 'sample.py').symlink_to(original)
    except (OSError, NotImplementedError):
        pytest.skip('file symlink unavailable on this system')
    full = _status(root, home, record)[1]
    assert not full['runtime_current'] and not full['installed']
