"""Shared contracts and actual host composition, without new permission paths."""
import io
from types import SimpleNamespace
from unittest.mock import Mock

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.cardinal.module_registry import owner_of
from kiro_byo.cardinal.mode_contracts import BuiltinMode
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.paths import use_app_home
from kiro_byo.runtime.subagent_execution import IsolatedTaskPorts
from kiro_byo.session.session_state import Session


def test_builtin_contract_preserves_identity_path_and_eleven_types():
    from kiro_byo.modes.contracts import BuiltinMode as Legacy
    from kiro_byo.modes import builtin_modes
    assert Legacy is BuiltinMode
    assert owner_of('cardinal/mode_contracts.py') == owner_of('modes/contracts.py') == 'Core'
    modes = builtin_modes()
    assert [mode.id for mode in modes] == ['tiga', 'dyna', 'gaia']
    assert [mode.type_ids for mode in modes] == [('sky','multi','power','glitter'), ('miracle','flash','strong'), ('v1','v2','sv','ssv')]
    for mode in modes:
        assert isinstance(mode, BuiltinMode)
        assert mode.policy_path.parent.name == 'policy_packs'
        assert mode.policy_path.name == mode.policy_filename


def test_usage_facts_preserves_existing_diagnostics_contract():
    from kiro_byo.diagnostics.runtime_observations import usage_facts as legacy
    from kiro_byo.providers.usage_receipt import usage_facts
    assert legacy is usage_facts
    assert usage_facts(None) == {}
    row = usage_facts(SimpleNamespace(input_tokens=12, cached_tokens=0, cached_tokens_reported=True,
                                      reasoning_tokens_reported=1))
    assert row == {'input_tokens':12, 'output_tokens':None, 'cached_tokens':0,
                   'cache_write_tokens':None, 'reasoning_tokens':None,
                   'cached_tokens_reported':True, 'cache_write_tokens_reported':False,
                   'reasoning_tokens_reported':False}


def test_actual_acp_task_observer_respects_privacy_before_and_after_dispatch(tmp_path):
    with use_app_home(tmp_path):
        server = AcpServer(io.StringIO(), io.StringIO())
        server._runtime_event = Mock()
        try:
            ports = IsolatedTaskPorts.bind(server)
            p = ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', '', ())
            m = ModelSpec('p','P','m','M')
            s = Session('s', str(tmp_path), 'm')
            observe = ports.observe(s,p,m,'subagent')
            assert callable(observe)
            observe(True,10,0,None)
            assert server._runtime_event.call_count == 1
            s.host_options = CrewSessionOptions(memory_mode='incognito')
            assert ports.observe(s,p,m,'subagent') is None
            observe(True,10,0,None)
            assert server._runtime_event.call_count == 1
        finally:
            server._executor.shutdown()
            server.cardinal_modules.stop()


def test_standalone_account_route_uses_management_composition_and_existing_auth(monkeypatch):
    from kiro_byo import web_ui
    from kiro_byo.cardinal import management_composition
    original = management_composition.read_accounts
    compose = Mock(wraps=original)
    monkeypatch.setattr(web_ui,'read_accounts',compose)
    store = object()
    providers = [{'id':'yes'}, {'id':'no','enabled':False}]
    query = Mock(return_value=[{'provider_id':'yes'}])
    project = Mock(return_value={'accounts':'ok'})
    listing = Mock(return_value=providers)
    monkeypatch.setattr(web_ui,'list_providers',listing)
    monkeypatch.setattr(web_ui,'account_statuses',query)
    monkeypatch.setattr(web_ui,'account_status_payload',project)
    handler = object.__new__(web_ui._Handler)
    handler.path = '/api/accounts'
    handler.server = SimpleNamespace(credential_store=store, ui_token='secret')
    handler._json = Mock()
    handler.headers = {}
    handler.do_GET()
    compose.assert_not_called()
    listing.assert_not_called()
    query.assert_not_called()
    assert handler._json.call_args.args[0] == 403
    handler.headers = {'X-Kiro-BYO-Token':'secret'}
    handler.do_GET()
    compose.assert_called_once()
    listing.assert_called_once_with(store=store)
    query.assert_called_once_with([providers[0]],store)
    project.assert_called_once_with([providers[0]],[{'provider_id':'yes'}])
    assert handler._json.call_args.args == (200,{'accounts':'ok'})
