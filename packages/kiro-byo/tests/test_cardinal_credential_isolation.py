"""Separate configuration pools must not accidentally destroy shared secrets."""
import json
import pytest
from kiro_byo.models import provider_admin as admin
from kiro_byo.config import ConfigError
from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.paths import use_app_home


def setup_pools(tmp_path):
    main = tmp_path / 'config/providers.json'
    tools = main.parent / 'tool_layer/providers.json'
    tools.parent.mkdir(parents=True)
    def row(id, ref):
        return {'id': id, 'credential_ref': ref, 'base_url': 'https://example.invalid/v1', 'models': ['chat']}
    main.write_text(json.dumps({'credential_schema_version':1, 'providers':[row('p','provider:p'),row('q','provider:q')]}))
    tools.write_text(json.dumps({'credential_schema_version':1,'providers':[row('tool','provider:p')]}))
    store = MemoryCredentialStore(); store.set('provider:p','test-shared'); store.set('provider:q','test-private')
    return main, tools, store


def test_delete_preserves_tool_reference(tmp_path):
    main, tools, store = setup_pools(tmp_path)
    before = tools.read_bytes()
    with use_app_home(tmp_path):
        admin.delete_provider('p',store=store)
        admin.delete_provider('q',store=store)
    assert store.get('provider:p') == 'test-shared'
    assert store.get('provider:q') is None
    assert tools.read_bytes() == before
    assert not json.loads(main.read_text())['providers']


def test_clear_only_removes_main_owned_credentials(tmp_path):
    main, tools, store = setup_pools(tmp_path)
    before = tools.read_bytes()
    with use_app_home(tmp_path):
        report = admin.clear_provider_configuration(store=store)
    assert report == {'providers':2,'credentials':1}
    assert store.get('provider:p') == 'test-shared'
    assert store.get('provider:q') is None
    assert tools.read_bytes() == before and not main.exists()


def test_rotation_of_shared_ref_refused_before_write(tmp_path):
    main, tools, store = setup_pools(tmp_path)
    before = main.read_bytes(), tools.read_bytes()
    with use_app_home(tmp_path):
        with pytest.raises(ConfigError, match='tool layer'):
            admin.update_provider_credential('p','new-secret',store=store)
    assert store.get('provider:p') == 'test-shared'
    assert (main.read_bytes(), tools.read_bytes()) == before


def test_invalid_tool_metadata_fences_destructive_operations(tmp_path):
    main, tools, store = setup_pools(tmp_path)
    tools.write_text('{broken')
    before = main.read_bytes()
    with use_app_home(tmp_path):
        for op in (lambda: admin.delete_provider('p',store=store), lambda: admin.clear_provider_configuration(store=store), lambda: admin.update_provider_credential('p','new',store=store)):
            with pytest.raises(ConfigError): op()
    assert main.read_bytes() == before
    assert store.get('provider:p') == 'test-shared'


def test_legacy_migration_cannot_overwrite_tool_credential(tmp_path):
    main, tools, store = setup_pools(tmp_path)
    raw = json.loads(main.read_text()); raw['providers'][0]['api_key']='legacy-secret'; main.write_text(json.dumps(raw))
    before = main.read_bytes()
    with use_app_home(tmp_path), pytest.raises(ConfigError,match='tool layer'):
        admin.migrate_plaintext_credentials(store=store)
    assert main.read_bytes() == before and store.get('provider:p') == 'test-shared'


def test_recreating_main_connection_cannot_reuse_tool_owned_ref(tmp_path):
    main, tools, store = setup_pools(tmp_path)
    with use_app_home(tmp_path):
        admin.delete_provider('p',store=store)
        before = main.read_bytes()
        # Exercise the post-discovery commit path without transmitting a key.
        with pytest.raises(ConfigError, match='tool layer'):
            admin._commit_configured_provider(base_url='https://example.invalid/v1',api_key='new',store=store,
                provider_name='',preset=admin.provider_preset('custom'),instance_id='',create_new=True,
                credential_profile=None,discovered_id='p',discovered_name='P',models=[])
    assert store.get('provider:p') == 'test-shared' and main.read_bytes() == before


def test_uninstalled_tool_module_does_not_release_persisted_ownership(tmp_path, monkeypatch):
    from kiro_byo.cardinal_modules import catalog
    main, tools, store = setup_pools(tmp_path)
    monkeypatch.setattr(catalog, 'installed', lambda name: name != 'tool_layer')
    with use_app_home(tmp_path):
        admin.delete_provider('p',store=store)
    assert store.get('provider:p') == 'test-shared'
