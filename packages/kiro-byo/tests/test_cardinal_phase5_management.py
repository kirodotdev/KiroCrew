from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event, current_thread
from zipfile import ZipFile

from kiro_byo import mode_plugin_install as modes


def archive(name):
    root = Path(__file__).resolve().parents[2] / name
    stream = BytesIO()
    with ZipFile(stream, 'w') as z:
        for leaf in ('manifest.json', 'policy.json'):
            z.writestr(leaf, (root / leaf).read_bytes())
    return stream.getvalue()


def test_first_party_modes_share_one_state_transaction(tmp_path, monkeypatch):
    # Freeze the first writer just after reading shared state. A different
    # Mode must not enter that transaction before the first commits.
    first_read, release, second_read, second_attempt = (Event() for _ in range(4))
    original = modes._read_state
    def read():
        state = original()
        if current_thread().name == 'tiga-writer_0' and not first_read.is_set():
            first_read.set()
            assert release.wait(5)
        elif current_thread().name == 'dyna-writer_0':
            second_read.set()
        return state
    monkeypatch.setattr(modes, '_read_state', read)
    def install_dyna():
        second_attempt.set()
        return modes.install('dyna', archive('Dyna'), tmp_path)
    with ThreadPoolExecutor(1, thread_name_prefix='tiga-writer') as a, ThreadPoolExecutor(1, thread_name_prefix='dyna-writer') as b:
        f = a.submit(modes.install, 'tiga', archive('Tiga'), tmp_path)
        try:
            assert first_read.wait(5)
            g = b.submit(install_dyna)
            assert second_attempt.wait(5)
            assert not second_read.wait(0.3), 'concurrent writer entered shared state transaction'
        finally:
            release.set()
        f.result(5)
        g.result(5)
    assert all(row['installed'] and row['enabled'] for row in modes.status(tmp_path)['plugins'] if row['id'] in {'tiga','dyna'})


def test_management_scopes_preserve_account_and_byom_admission():
    from unittest.mock import Mock
    from kiro_byo.cardinal.management_composition import ConnectionReadPorts, read_accounts, read_connections
    store = object()
    credential_store = Mock(return_value=store)
    providers = [{'id': 'on'}, {'id': 'off', 'enabled': False}]
    list_providers = Mock(return_value=providers)
    ports = ConnectionReadPorts(credential_store, list_providers)
    local = Mock(return_value={'local': True})
    query = Mock(return_value=[{'provider_id': 'on'}])
    project = Mock(side_effect=lambda p, a: (p, a))
    assert read_accounts(local_only=True, local_usage=local, query=query, project=project, connections=ports) == {'local': True}
    assert read_accounts(local_only=False, local_usage=local, query=query, project=project) == ([], [])
    credential_store.assert_not_called()
    query.assert_not_called()
    assert read_accounts(local_only=False, local_usage=local, query=query, project=project, connections=ports) == ([providers[0]], [{'provider_id': 'on'}])
    query.assert_called_once_with([providers[0]], store)
    status = Mock()
    assert read_connections(ports, status) == providers
    status.assert_called_once_with(providers, store)


def test_scoped_service_inactive_on_success_and_failure():
    import pytest
    from kiro_byo.cardinal.module_manager import ServiceRegistration, capability_scope
    for fail in (False, True):
        manager = None
        try:
            with capability_scope({'account.usage': ServiceRegistration(lambda: 5)}) as manager:
                assert manager.service('account.usage')() == 5
                if fail:
                    raise ValueError('operation failed')
        except ValueError as exc:
            assert fail and str(exc) == 'operation failed'
        with pytest.raises(RuntimeError, match='not active'):
            manager.service('account.usage')


def test_mode_operation_uses_real_lifecycle_and_rejects_unknown(tmp_path):
    import pytest
    from kiro_byo.cardinal.management_composition import run_mode_operation
    run_mode_operation('tiga', modes.install, archive('Tiga'), tmp_path)
    run_mode_operation('dyna', modes.install, archive('Dyna'), tmp_path)
    run_mode_operation('tiga', modes.set_enabled, False, tmp_path)
    run_mode_operation('dyna', modes.uninstall, tmp_path)
    rows = {row['id']: row for row in modes.status(tmp_path)['plugins']}
    assert rows['tiga']['installed'] and not rows['tiga']['enabled']
    assert not rows['dyna']['installed']
    run_mode_operation('gaia', modes.install, archive('Gaia'), tmp_path)
    assert next(row for row in modes.status(tmp_path)['plugins'] if row['id']=='gaia')['installed']
    with pytest.raises(ValueError, match='only Tiga, Dyna and Gaia'):
        run_mode_operation('unknown', lambda *_: pytest.fail('unknown must not be dispatched'))


def test_format_dispatch_requires_installed_package(tmp_path, monkeypatch):
    import pytest
    from unittest.mock import Mock
    from kiro_byo.tooling import format_access
    from kiro_byo.cardinal_modules.format_module import formats
    operation = Mock(return_value={'format': 'bytes'})
    monkeypatch.setattr(formats, 'inspect', operation)
    file = tmp_path / 'source.txt'
    check = lambda: None
    assert format_access.read_format('inspect', file, check) == {'format': 'bytes'}
    operation.assert_called_once_with(file, check)
    monkeypatch.setattr(format_access.catalog, 'installed', lambda _: False)
    with pytest.raises(format_access.FormatAccessError, match='not installed'):
        format_access.read_format('inspect', file, check)
    assert operation.call_count == 1
    with pytest.raises(ValueError, match='unknown Format operation'):
        format_access.read_format('arbitrary', file, check)


def test_registry_parses_only_the_verified_policy_bytes(tmp_path, monkeypatch):
    import hashlib
    import json
    from kiro_byo.mode_registry import load_mode_registry
    from kiro_byo.paths import use_app_home
    modes.install('tiga', archive('Tiga'), tmp_path)
    path = tmp_path / 'data' / 'mode_plugins' / 'tiga.json'
    original = path.read_bytes()
    original_name = json.loads(original)['display_name']
    replacement = json.loads(original)
    replacement['display_name'] = 'unverified concurrent replacement'
    replaced = False
    def digest(data=b''):
        nonlocal replaced
        result = hashlib.sha256(data)
        if not replaced and data == original:
            replaced = True
            path.write_text(json.dumps(replacement), encoding='utf-8')
        return result
    monkeypatch.setattr(modes, 'sha256', digest)
    with use_app_home(tmp_path):
        plugin = load_mode_registry().get('tiga')
        assert replaced
        # A valid pre-update snapshot can complete; the new unverified bytes
        # must never be parsed as the bytes covered by the old checksum.
        assert plugin is not None and plugin.pack.display_name == original_name
        assert load_mode_registry().get('tiga') is None
