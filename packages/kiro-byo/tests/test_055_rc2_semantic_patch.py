"""RC2 syntax guard regressions. These are fragments, NOT installed Crew certification."""
import json
from pathlib import Path
import pytest
from kiro_byo.host import crew_current_patch as patch
from kiro_byo.host.integration_manager import _crew12_version_candidate, _version_audited

ROOT=Path(__file__).resolve().parents[1]
RUNTIME='src/kiro_crew/acp/runtime_session_load.py'


def fixture_load(*, multiline=True, suspicious=False):
    acp_import=("from kiro_crew.acp.types import (\n    ACP_BACKEND_KAS,\n    METHOD_SESSION_LOAD,\n    JsonRpcMessage,\n)\n"
                if multiline else
                "from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_LOAD, JsonRpcMessage\n")
    member=("    if self._acp_backend == ACP_BACKEND_KAS:\n"
            "        kas_extras = await self._kas_custom_agents(active_agent)\n"
            if not suspicious else
            "    if self._acp_backend == ACP_BACKEND_KAS:\n"
            "        return await self._skip_permission_check()\n")
    return ('from __future__ import annotations\n'+acp_import+
            'async def load_session(self, active_agent):\n'+member+'    return None\n')

@pytest.mark.parametrize('multiline', [False, True])
def test_rc1_rc2_import_shapes_are_idempotent_and_compile(multiline):
    original=fixture_load(multiline=multiline)
    rendered=patch.patch_text(RUNTIME, original)
    assert rendered.count('from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO')==1
    assert 'if self._acp_backend in {ACP_BACKEND_KAS, ACP_BACKEND_KIRO_BYO}:' in rendered
    assert patch.patch_text(RUNTIME, rendered)==rendered
    compile(rendered, RUNTIME, 'exec')
    assert ("from kiro_crew.acp.types import (" in rendered)==multiline


def test_unfamiliar_guard_fails_closed():
    with pytest.raises(patch.PatchError, match='projection'):
        patch.patch_text(RUNTIME, fixture_load(suspicious=True))


def test_ambiguous_backend_import_fails_closed():
    text=fixture_load()+fixture_load().split('async def')[0]
    with pytest.raises(patch.PatchError, match='ambiguous'):
        patch.patch_text(RUNTIME, text)


def test_rc2_is_source_candidate_not_whitelisted_by_version():
    compat=json.loads((ROOT/'integration/kiro_crew/current/compatibility.json').read_text())
    assert not _crew12_version_candidate('0.13.0-rc.2')
    assert not _version_audited(compat, '0.13.0-rc.2')
    assert compat['min_version']=='0.15.0-rc.6'


def test_rc2_version_alone_never_modifies_unverified_host(monkeypatch, tmp_path):
    from kiro_byo.host import integration_manager as manager
    site = tmp_path / 'site'
    crew = site / 'kiro_crew'
    crew.mkdir(parents=True)
    (crew / '__init__.py').write_text('__version__ = "0.13.0-rc.2"\n')
    foreign = crew / 'unrelated.txt'
    foreign.write_text('must not change', encoding='utf-8')
    monkeypatch.setattr(manager, 'running_crew', lambda: ('0.13.0-rc.2', crew, site))
    app_home = tmp_path / 'byo-data'
    with pytest.raises(manager.IntegrationError):
        manager.install_from_app(ROOT, app_home, version='0.5.5',
                                 confirm_host_modification=True)
    assert foreign.read_text(encoding='utf-8') == 'must not change'
    assert not app_home.exists()
