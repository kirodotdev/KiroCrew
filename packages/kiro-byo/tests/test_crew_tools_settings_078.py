"""Exercise actual overlay and mirror snippets without importing Crew."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from kiro_byo.host import crew_shared_patch as shared, crew_current_patch as current
from test_151_crew_session_options import OVERLAY


def extras(spec, *, member=True, resolver=None, work_dir=None, derived_snapshot=None, **kwargs):
    tree = ast.parse(OVERLAY.read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'KiroByoHarness')
    method = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'session_extras')
    # Run the shipped helper and method body with stubbed host I/O only.
    helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_require_supported_tools_settings']
    scope = {'asyncio': asyncio, 'Path': Path, 'SessionExtras': SimpleNamespace,
             'agent_mod': SimpleNamespace(require_fork_governance=Mock(), ensure_agent_materialized=Mock(),
                 require_fresh_derived_spec=Mock(return_value=derived_snapshot), _MEMBER_DASHBOARD_GRANTS=('dashboard',),
                 _MEMBER_PANEL_GRANTS=('panel',)),
             'paths': SimpleNamespace(kiro_agents_dir=lambda: Path('.')),
             'resolve_projected_spec': resolver or (lambda *args: (spec, Path('.'))),
             'kas_agents': SimpleNamespace(resolve_prompt=lambda *args, **kw: 'prompt'),
             'MATE_WORKER_AGENT': 'mate-worker',
             '_project_allowed_tools': lambda spec, agent, extra_grants: list(extra_grants)}
    exec(compile(ast.Module(body=helpers+[method], type_ignores=[]), '<overlay>', 'exec'), scope)
    return asyncio.run(scope['session_extras'](None, 'member', work_dir=work_dir, member_dispatch=member, crew_panel=member, **kwargs))


def test_host_zero_tools_does_not_readd_member_tools_or_grants():
    result = extras({'tools': []})
    assert result.custom_agents[0]['tools'] == []
    assert not result.custom_agents[0].get('allowedTools')


def test_nonempty_projection_still_mounts_member_tools():
    assert extras({'tools': ['read']}).custom_agents[0]['tools'] == ['read', '@kirocrew-dashboard', '@kirocrew-panel']


@pytest.mark.parametrize('settings', [ {'shell': {'denyByDefault': True, 'allowedCommands': ['git status']}},
    {'fs_write': {'fallbackAction': 'deny', 'allowedPaths': ['tmp/*']}}, {'future': {'rule': True}}, ['bad']])
def test_unsupported_tools_settings_are_not_silently_discarded(settings):
    with pytest.raises(RuntimeError, match='toolsSettings'):
        extras({'tools': ['read'], 'toolsSettings': settings})


@pytest.mark.parametrize('settings', [{}, {'subagent': {'availableAgents': ['researcher']}}])
def test_empty_and_host_owned_subagent_settings_do_not_block(settings):
    assert extras({'tools': ['read'], 'toolsSettings': settings}).custom_agents


def test_mirror_conditional_ruling_and_exact_upgrade():
    # The previous class is BYO-owned and must be upgradeable, not a foreign seam.
    import enum
    from typing import Any, Mapping
    old = shared._KIRO_BYO_MIRROR_PREVIOUS
    new = shared._KIRO_BYO_MIRROR_SHARED
    assert shared._upgrade_owned_mirror_rulings(old) == new
    assert shared._upgrade_owned_mirror_rulings(new) == new
    with pytest.raises(shared.PatchError):
        shared._upgrade_owned_mirror_rulings(old.replace('Crew injects the selected', 'Other code injects the selected'))
    class D(enum.Enum):
        DELIVERED='delivered'; TRANSLATED='translated'; WITHHELD='withheld'; NO_CHANNEL='no-channel'
    keys = ['MCP_SERVERS','TOOL_ALLOWLIST','DENIED_TOOLS','AUTO_APPROVE','MODEL','MODEL_ALLOWLIST','PERMISSION_MODE','PROMPT','RESOURCES','HOOKS']
    for has_new in (False, True):
        concern = enum.Enum('Concern', keys + (['TOOLS_SETTINGS'] if has_new else []))
        scope = {'AgentConfigMirror': object, 'ACP_BACKEND_KIRO_BYO': 'kiro-byo', 'Mapping': Mapping, 'Any': Any,
                 'Concern': concern, 'Disposition': D, 'Ruling': lambda *a, **kw: (a, kw), 'SessionProjection': object}
        exec(compile('from __future__ import annotations\n'+new, '<mirror>', 'exec'), scope)
        result = scope['KiroByoMirror']().rulings()
        assert set(result) == set(concern)
        if has_new:
            assert result[concern.TOOLS_SETTINGS][0][0] == D.NO_CHANNEL
            assert result[concern.TOOLS_SETTINGS][1]['channel']


def test_current_installer_accepts_exact_old_registry_upgrade():
    from kiro_byo.host import backend_patch as crew12_patch
    rel = 'src/kiro_crew/providers/mirrors/registry.py'
    raw = ('from __future__ import annotations\n'
           'from kiro_crew.acp_backends import (\n    ACP_BACKEND_KAS,\n)\n'
           'from kiro_crew.providers.mirrors.base import AgentConfigMirror\n'
           'MIRRORS = {\n    ACP_BACKEND_KAS: KasMirror,\n}\n'
           'PROJECTIONS = {\n    ACP_BACKEND_KAS: kas_projection,\n}\n')
    patched = crew12_patch.patch_text(rel, raw)
    old = patched.replace(shared._KIRO_BYO_MIRROR_SHARED, shared._KIRO_BYO_MIRROR_PREVIOUS).replace(shared._PROJECTION_REASON, shared._LEGACY_PROJECTION_REASON)
    assert old != patched
    assert crew12_patch.inspect(rel, old).state == 'upgradeable'
    assert crew12_patch.patch_text(rel, old) == patched
    assert crew12_patch.inspect(rel, patched).state == 'patched'
    assert crew12_patch.inspect(rel, old.replace('Crew injects the selected', 'Foreign code injects the selected')).state == 'incompatible'
    windows_old = old.replace('\n','\r\n')
    assert crew12_patch.inspect(rel, windows_old).state == 'upgradeable'


@pytest.mark.parametrize('zero_tools', [True, False])
def test_mirror_carries_exact_spec_and_zero_tools(zero_tools):
    from typing import Any, Mapping
    spec = {'tools': [] if zero_tools else ['*']}
    projection = SimpleNamespace(
        servers=[{'name': 'ordinary'}], disabled_servers=(), disabled_tools=(),
        allowlist=SimpleNamespace(grants=lambda name: True), derived_spec_snapshot=object(),
        zero_tools=zero_tools, agent_spec=spec)
    scope = {'AgentConfigMirror': object, 'ACP_BACKEND_KIRO_BYO': 'kiro-byo',
             'Any': Any, 'Mapping': Mapping, 'SessionProjection': SimpleNamespace,
             'session_mcp_projection': lambda *a, **kw: projection,
             'control_plane_identity_env': lambda *a, **kw: {},
             'IDENTITY_BOUND_SERVERS': ('managed',), 'with_env': lambda e, env: e,
             'managed_mcp_spec_entry': lambda *a, **kw: {},
             'acp_server_element': lambda name, entry: {'name': name}}
    exec(compile('from __future__ import annotations\n'+shared._KIRO_BYO_MIRROR_SHARED,
                 '<mirror>', 'exec'), scope)
    result = scope['KiroByoMirror']().session_projection('test')
    assert result.agent_spec is spec
    assert result.zero_tools is zero_tools
    assert result.derived_spec_snapshot is projection.derived_spec_snapshot
    assert result.params['mcpServers'] == ([] if zero_tools else [{'name': 'ordinary'}, {'name': 'managed'}])
    projection.zero_tools = 'false'
    with pytest.raises(RuntimeError, match='malformed Crew zero_tools'):
        scope['KiroByoMirror']().session_projection('test')


def test_phase1_mirror_exact_upgrade():
    assert shared._upgrade_owned_mirror_rulings(shared._KIRO_BYO_MIRROR_PHASE1) == shared._KIRO_BYO_MIRROR_SHARED
