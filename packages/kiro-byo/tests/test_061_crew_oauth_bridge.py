"""RC3: BYO consumes Crew-owned OAuth through its gate, never through tokens."""
from __future__ import annotations

from pathlib import Path

from kiro_byo.host import backend_patch as crew12_patch
from kiro_byo.runtime.mcp_client import McpManager
import pytest


_MCP = "src/kiro_crew/agent_sdk/backends_mcp.py"


def _official_mcp_source() -> str:
    # Fixtures are derived only from the user-provided RC3 source. The test
    # works with the in-project reference if present and skips otherwise.
    here = Path(__file__).resolve()
    candidates = (
        here.parents[3] / 'crew_small' / 'KiroCrew-0.13.0-rc.3' / _MCP,
        Path('/mnt/data/crew_small/KiroCrew-0.13.0-rc.3') / _MCP,
    )
    for path in candidates:
        if path.is_file():
            return path.read_text(encoding='utf-8')
    pytest.skip('Original KiroCrew RC3 source fixture is not installed')


def test_crew_oauth_bridge_declared_without_token_custody():
    original = _official_mcp_source()
    assert 'ACP_BACKEND_KIRO_BYO' not in original
    updated = crew12_patch.patch_text(_MCP, original)
    assert "ACP_BACKENDS_CREW_OAUTH_BRIDGE" in updated
    assert updated.count('ACP_BACKEND_KIRO_BYO') >= 2
    assert crew12_patch.patch_text(_MCP, updated) == updated
    assert crew12_patch.inspect(_MCP, updated).state == 'patched'
    assert 'access_token' not in updated


def test_previous_owned_mcp_capability_is_upgradeable_only_with_valid_seam():
    new_source = crew12_patch.patch_text(_MCP, _official_mcp_source())
    from kiro_byo.host import crew_patch_common as c
    from kiro_byo.host import crew_current_patch as cp
    import ast

    tree = ast.parse(new_source)
    target = next(n for n in tree.body if c._assignment_name(n) == 'ACP_BACKENDS_CREW_OAUTH_BRIDGE')
    segment = new_source.splitlines(keepends=True)
    # Only remove the BYO addition in the OAuth collection to represent the old
    # already-installed BYO patch. All other existing capability members remain.
    old_lines = segment[:target.lineno-1] + [
        x for x in segment[target.lineno-1:target.end_lineno]
        if x.strip() != 'ACP_BACKEND_KIRO_BYO,'
    ] + segment[target.end_lineno:]
    older = ''.join(old_lines)
    assert cp.inspect(_MCP, older).state == 'upgradeable'
    assert crew12_patch.inspect(_MCP, older).state == 'upgradeable'
    assert crew12_patch.patch_text(_MCP, older) == new_source
    assert crew12_patch.inspect(_MCP, new_source).state == 'patched'
    # A second missing old capability MUST NOT get a free upgrade.
    corrupted = older.replace('ACP_BACKEND_KIRO_BYO,', '# missing BYO capability', 1)
    assert crew12_patch.inspect(_MCP, corrupted).state == 'incompatible'


def test_crew_shim_requires_host_gate_even_when_agent_grants_tool():
    mcp = McpManager.__new__(McpManager)
    mcp._raw_entries = [
        {'name':'github.oauth', 'type':'stdio', 'command':'python',
         'args':['-P','-m','kiro_crew.kas_env_shim','--session','s',
                 '--agent','a','--server','github.oauth','--version','v'],
         'env':{'KIROCREW_HOME':'C:/Crew'}},
        {'name':'normal', 'type':'stdio', 'command':'node',
         'args':['server.js'], 'env':{}},
    ]
    assert mcp.requires_host_approval_for_bridge('github.oauth')
    assert not mcp.requires_host_approval_for_bridge('normal')
    assert not mcp.requires_host_approval_for_bridge('nonexistent')
    # No permission can be inferred from the server name alone.
    mcp._raw_entries[0]['args'] = ['--session','s','--server','github.oauth','--version','v']
    assert not mcp.requires_host_approval_for_bridge('github.oauth')


def test_oauth_bridge_never_skips_crew_permission_even_if_agent_allowed_tools():
    from types import SimpleNamespace
    from kiro_byo.runtime.mcp_tool_dispatch import McpToolDispatchMixin
    from kiro_byo.runtime.mcp_client import ToolBinding

    class Harness(McpToolDispatchMixin):
        def __init__(self):
            self.activities = []
        def _runtime_event(self, *a, **kw):
            pass
        def _emit_tool_status(self, *a, **kw):
            pass
        def _mcp_visible_to_agent(self, *a, **kw):
            return True
        def _emit_tool_call(self, *a, **kw):
            self.activities.append('auto-bypassed')
        def _request_tool_permission(self, *a, **kw):
            self.activities.append('crew-host-permission-request')
            return False

    binding = ToolBinding('mcp__github_oauth__x', 'github.oauth', 'x', 'test',
                          {'type':'object','properties':{}}, {})
    mcp = SimpleNamespace(
        bindings={binding.public_name: binding},
        is_live_binding=lambda name: True,
        is_crew_member_mount=lambda name: False,
        requires_host_approval_for_bridge=lambda name: name == 'github.oauth',
    )
    session = SimpleNamespace(
        mcp=mcp, host_tool_approval_required=False,
        agent=SimpleNamespace(auto_approves_mcp=lambda **kw: True),
    )
    call = SimpleNamespace(call_id='call1', name=binding.public_name)
    harness = Harness()
    result, elapsed, outcome = harness._execute_mcp_tool(session, call, {})
    assert 'Permission denied' in result
    assert harness.activities == ['crew-host-permission-request']
