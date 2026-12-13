"""Cold-management-read regression: no full source fingerprint before install."""
from kiro_byo.host import integration_manager as manager


def test_uninstalled_quick_status_skips_expensive_full_app_hash(tmp_path, monkeypatch):
    app = tmp_path / 'app'
    home = tmp_path / 'home'
    app.mkdir()
    home.mkdir()
    (app / 'VERSION').write_text('0.6.2', encoding='utf-8')
    site = tmp_path / 'site'
    crew = site / 'kiro_crew'
    crew.mkdir(parents=True)
    monkeypatch.setattr(manager, 'running_crew', lambda: ('0.13.0', crew, site))
    def forbidden_hash(_root):
        raise AssertionError('pre-install /status should not hash the entire BYO tree')
    monkeypatch.setattr(manager, '_app_build_id', forbidden_hash)
    snapshot = manager.quick_integration_status(app, home)
    assert snapshot['installed'] is False
    assert snapshot['runtime_current'] is False
    assert snapshot['app_version'] == '0.6.2'


def test_existing_install_receipt_still_requires_full_fingerprint(tmp_path, monkeypatch):
    import json
    app = tmp_path / 'app'
    home = tmp_path / 'home'
    app.mkdir()
    (home / 'data').mkdir(parents=True)
    (app / 'VERSION').write_text('0.6.2', encoding='utf-8')
    (home / 'data' / 'integration.json').write_text(json.dumps({'installed': True}), encoding='utf-8')
    site = tmp_path / 'site'
    crew = site / 'kiro_crew'
    crew.mkdir(parents=True)
    monkeypatch.setattr(manager, 'running_crew', lambda: ('0.13.0', crew, site))
    calls = []
    monkeypatch.setattr(manager, '_app_build_id', lambda root: calls.append(root) or 'sha256-for-test')
    result = manager.quick_integration_status(app, home)
    assert calls == [app]  # never bypass fingerprint with an install receipt
    assert result['installed'] is False  # empty synthetic receipt cannot authorize installation
