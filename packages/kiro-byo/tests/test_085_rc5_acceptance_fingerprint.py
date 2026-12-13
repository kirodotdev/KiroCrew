"""Current RC6 same-version runtime and privacy-minimal acceptance contracts."""
from __future__ import annotations

import json
from pathlib import Path

import install_crew
from kiro_byo.host import integration_manager as manager


def test_current_version_without_build_fingerprint_is_never_current():
    assert not manager._runtime_matches_app('0.6.0', '', '0.6.0', 'expected-hash')
    assert not manager._runtime_matches_app('0.6.0', 'old-hash', '0.6.0', 'expected-hash')
    assert not manager._runtime_matches_app('0.6.0', 'expected-hash', '0.6.0', '')
    assert manager._runtime_matches_app('0.6.0', 'expected-hash', '0.6.0', 'expected-hash')
    assert not manager._runtime_matches_app('0.5.5', 'expected-hash', '0.6.0', 'expected-hash')
    assert not manager._runtime_matches_app('0.5.4', 'expected-hash', '0.6.0', 'expected-hash')
    assert not manager._runtime_matches_app('0.13.0', '', '0.13.0', 'some-hash')
    assert manager._runtime_matches_app('0.0.5', '', '0.0.5', 'old-build')


def test_quick_status_rejects_old_same_version_runtime(tmp_path, monkeypatch):
    home = tmp_path / 'app'
    (home / 'data').mkdir(parents=True)
    site = tmp_path / 'site'
    runtime = site / 'kiro_byo'
    runtime.mkdir(parents=True)
    (runtime / '_bootstrap_state.json').write_text(json.dumps({
        'kiro_byo_version': '0.6.0',
        'kiro_byo_home': str(home),
    }))
    (home / 'data' / 'integration.json').write_text(json.dumps({
        'detected_version': '0.15.0-rc.6',
        'installed_by_pid': 1,
    }))
    root = tmp_path / 'Core'
    root.mkdir()
    (root / 'VERSION').write_text('0.6.0')
    monkeypatch.setattr(manager, 'running_crew', lambda: ('0.15.0-rc.6', site / 'kiro_crew', site))
    monkeypatch.setattr(manager, '_app_build_id', lambda unused: 'expected-hash')
    state = manager.quick_integration_status(root, home)
    assert state['runtime_current'] is False
    assert state['installed'] is False
    assert state['active'] is False


def _source_report(**overrides):
    result = {'status': 'preflight_pass', 'source_contract': 'pass',
              'crew_version': '0.15.0-rc.6', 'tracked_host_seams': 18,
              'platform': 'Windows', 'crew_package': 'C:/private/alice/kiro_crew',
              'reason': 'C:/private/alice/secrets.txt', 'product_version': '0.6.0'}
    result.update(overrides)
    return result


def test_acceptance_snapshot_is_privacy_minimal_and_cannot_certify_e2e():
    observed = {'runtime_current': True, 'installed': True,
                'active': True, 'host_acp_verified': True,
                'username': 'alice', 'provider_api_key': 'sk-secret'}
    summary = install_crew._acceptance_summary(_source_report(), observed)
    assert summary['status'] == 'source_and_disk_runtime_match'
    assert summary['copied_runtime_matches_app'] is True
    assert summary['disk_install_complete'] is True
    assert summary['host_acp'] == 'not_attestable_from_external_cli'
    assert summary['windows_desktop_e2e'] == 'not_verified'
    assert summary['real_provider_api'] == 'not_verified'
    assert summary['release_approved'] is False
    dumped = json.dumps(summary)
    assert 'alice' not in dumped and 'sk-secret' not in dumped
    assert 'C:/private' not in dumped


def test_semantic_host_acceptance_is_not_pinned_to_rc5():
    for version in ('0.15.0-rc.6', '0.15.0-rc.7', '0.15.0', '0.16.0'):
        summary = install_crew._acceptance_summary(
            _source_report(crew_version=version),
            {'runtime_current': True, 'installed': True})
        assert summary['status'] == 'source_and_disk_runtime_match'
        assert summary['host_compatibility_gate'] == 'semantic_source_preflight'
        assert summary['crew_version'] == version
        assert summary['windows_desktop_e2e'] == 'not_verified'
        assert summary['release_approved'] is False
    for version in ('garbage', '0.11.9', '0.15.0-rc.5', '0.13.0/../../data'):
        summary = install_crew._acceptance_summary(
            _source_report(crew_version=version),
            {'runtime_current': True, 'installed': True})
        assert summary['status'] == 'unsupported_version_syntax'
    blocked = install_crew._acceptance_summary(
        _source_report(status='refused'),
        {'runtime_current': True, 'installed': True})
    assert blocked['status'] == 'source_contract_refused'
    assert blocked['copied_runtime_matches_app'] is False
    # Never promote a nominally supported or future version without the real preflight.
    assert install_crew._acceptance_summary(
        _source_report(crew_version='0.16.0', source_contract='refused'),
        {'runtime_current': True, 'installed': True})['status'] == 'source_contract_refused' 


def test_acceptance_uses_only_readonly_status_and_refuses_mutation_flags(monkeypatch, tmp_path):
    package = tmp_path / 'site' / 'kiro_crew'
    package.mkdir(parents=True)
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(install_crew, '_probe', lambda app_home: (
        _source_report(), ('0.15.0-rc.6', package, package.parent)))
    calls = []
    def readonly(app_root, app_home):
        calls.append((app_root, app_home))
        return {'runtime_current': True, 'installed': True, 'host_acp_verified': True}
    monkeypatch.setattr(manager, 'integration_status', readonly)
    monkeypatch.setattr(manager, 'install_from_app', lambda *a, **kw: 1/0)
    result, code = install_crew.execute('acceptance', app_home=home, apply=False, crew_stopped=False)
    assert code == 0 and result['status'] == 'source_and_disk_runtime_match'
    assert calls == [(install_crew.ROOT, home.resolve())]
    blocked, code = install_crew.execute('acceptance', app_home=home, apply=True, crew_stopped=True)
    assert code == 2 and blocked['status'] == 'refused_mutation_flags'
    assert len(calls) == 1


def test_acceptance_without_app_home_never_collects_observed_state(monkeypatch):
    monkeypatch.setattr(install_crew, '_probe', lambda app_home: (
        _source_report(), ('0.15.0-rc.6', Path('/x/kiro_crew'), Path('/x'))))
    report, code = install_crew.execute('acceptance', app_home=None,
                                        apply=False, crew_stopped=False)
    assert code == 2
    assert report['status'] == 'runtime_stale_or_missing'
    assert report['host_acp'] == 'not_attestable_from_external_cli'
