"""Credential/connection isolation, no real credentials or network."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_byo.config import ProviderSpec
from kiro_byo.models.connection_health import ConnectionHealth
from kiro_byo.models.connection_health_store import _fingerprint
from kiro_byo.credential_store import (MemoryCredentialStore, ProviderSecrets,
                                        encode_provider_secrets, decode_provider_secrets)
from kiro_byo.paths import use_app_home
from kiro_byo.models import provider_admin as admin
from kiro_byo.models import model_deployment_probe as probe


@pytest.mark.parametrize('change', [
    {'headers': {'x-api-key': 'different'}},
    {'extra_body': {'route': 'different'}},
    {'profile_id': 'other'},
])
def test_health_isolates_effective_connection(tmp_path, change):
    p = ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', 'test', ())
    with use_app_home(tmp_path):
        health = ConnectionHealth(durable=True)
        error = SimpleNamespace(category='timeout', retryable=True)
        health.failure(p, error)
        assert health.failure(p, error) > 0
        assert health.remaining(replace(p, **change)) == 0
        assert health.remaining(p) > 0


def test_health_scope_is_order_independent():
    p = ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', 'test', (),
                     headers={'X-One':'1', 'X-Two':'2'}, extra_body={'a': 1, 'b': {'x': 2, 'y': 3}})
    assert _fingerprint(p) == _fingerprint(replace(p, headers={'X-Two':'2', 'X-One':'1'},
                                                        extra_body={'b': {'y': 3, 'x': 2}, 'a': 1}))


@pytest.mark.parametrize('custom', ['header', 'body', 'secret_header'])
def test_bare_probe_does_not_certify_other_wire(tmp_path, custom):
    row = {'id':'p', 'base_url':'https://example.invalid/v1', 'credential_ref':'provider:p',
           'models':[{'id':'m'}]}
    store = MemoryCredentialStore()
    secrets = ProviderSecrets('test', {'x-api-key':'other'} if custom == 'secret_header' else {})
    store.set('provider:p', encode_provider_secrets(secrets))
    if custom == 'header': row['headers'] = {'x-tenant':'tenant'}
    if custom == 'body': row['extra_body'] = {'route':'other'}
    with use_app_home(tmp_path), patch.object(probe, 'read_raw_config', return_value={'providers':[row]}), \
            patch.object(probe, '_read_history', side_effect=AssertionError('foreign evidence must not be read')):
        assert probe.probe_observations('p','m',store=store) == []
        with pytest.raises(probe.ProbeError, match='dedicated capability check'):
            probe.check_deployment_capability('p','m','chat',confirm_paid=True,store=store,
                                             opener=lambda *a, **kw: pytest.fail('network dispatched'))


def test_bare_probe_keeps_legacy_observations(tmp_path):
    row = {'id':'p','base_url':'https://example.invalid/v1','credential_ref':'provider:p',
           'models':[{'id':'m'}]}
    store = MemoryCredentialStore(); store.set('provider:p','test')
    fp = probe._connection_fingerprint(row['base_url'],'m','openai-compatible','test')
    with use_app_home(tmp_path), patch.object(probe,'read_raw_config',return_value={'providers':[row]}), \
            patch.object(probe,'_read_history',return_value={'observations':{f'p/m/{fp}':[{'kind':'chat'}]}}):
        assert probe.probe_observations('p','m',store=store) == [{'kind':'chat'}]


def test_credential_ref_change_does_not_inherit_stale_vault_headers(tmp_path):
    store = MemoryCredentialStore(); store.set('env:OLD','test')
    store.set('provider:p',encode_provider_secrets(ProviderSecrets('test',{'x-api-key':'old-tenant'})))
    row = {'id':'p','credential_ref':'env:OLD','connection_revision':'a'*24}
    with use_app_home(tmp_path), patch.object(admin,'_read_raw',return_value={'providers':[row]}), \
            patch.object(admin,'_write_raw') as write, patch.object(admin,'_safe_provider',side_effect=lambda r,s: r):
        admin.update_provider_credential('p','test',store=store)
        assert write.call_count == 1
        assert row['connection_revision'] != 'a'*24
        assert row['credential_ref'] == 'provider:p'
        assert decode_provider_secrets(store.get('provider:p')).headers == {}


def test_same_reference_same_key_preserves_declaration_revision(tmp_path):
    store = MemoryCredentialStore(); store.set('provider:p',encode_provider_secrets(ProviderSecrets('test',{'x-api-key':'tenant'})))
    row = {'id':'p','credential_ref':'provider:p','connection_revision':'a'*24}
    with use_app_home(tmp_path), patch.object(admin,'_read_raw',return_value={'providers':[row]}), \
            patch.object(admin,'_write_raw') as write, patch.object(admin,'_safe_provider',side_effect=lambda r,s: r):
        admin.update_provider_credential('p','test',store=store)
        assert write.call_count == 0
        assert row['connection_revision'] == 'a'*24
        assert decode_provider_secrets(store.get('provider:p')).headers == {'x-api-key':'tenant'}


def test_unchanged_legacy_vault_record_is_not_reencoded(tmp_path):
    store = MemoryCredentialStore(); store.set('provider:p','test')
    row = {'id':'p','credential_ref':'provider:p','connection_revision':'a'*24}
    with use_app_home(tmp_path), patch.object(admin,'_read_raw',return_value={'providers':[row]}), \
            patch.object(admin,'_write_raw') as write, patch.object(admin,'_safe_provider',side_effect=lambda r,s: r):
        admin.update_provider_credential('p','test',store=store)
        assert write.call_count == 0
        assert row['connection_revision'] == 'a'*24
        assert store.get('provider:p') == 'test'


@pytest.mark.parametrize('previous', [None, 'stale-destination'])
def test_reference_change_compensates_failed_config_write(tmp_path, previous):
    store = MemoryCredentialStore(); store.set('env:OLD','test')
    if previous is not None: store.set('provider:p',previous)
    row = {'id':'p','credential_ref':'env:OLD','connection_revision':'a'*24}
    with use_app_home(tmp_path), patch.object(admin,'_read_raw',return_value={'providers':[row]}), \
            patch.object(admin,'_write_raw',side_effect=OSError('config unavailable')):
        with pytest.raises(OSError,match='config unavailable'):
            admin.update_provider_credential('p','new',store=store)
    assert store.get('provider:p') == previous
    assert store.get('env:OLD') == 'test'


def test_same_reference_compensates_failed_config_write(tmp_path):
    store = MemoryCredentialStore(); store.set('provider:p','test')
    row = {'id':'p','credential_ref':'provider:p','connection_revision':'a'*24}
    with use_app_home(tmp_path), patch.object(admin,'_read_raw',return_value={'providers':[row]}), \
            patch.object(admin,'_write_raw',side_effect=OSError('config unavailable')):
        with pytest.raises(OSError,match='config unavailable'):
            admin.update_provider_credential('p','new',store=store)
    assert store.get('provider:p') == 'test'
