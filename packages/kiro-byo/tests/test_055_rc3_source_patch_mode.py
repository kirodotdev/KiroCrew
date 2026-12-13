"""0.13.0-rc.3 patch-only deployment: do not silently reinstall EXE."""
import ast
import json
from pathlib import Path
from tests._ui_sources import read_all_ui
from backend.engine_panel import source_patch_snapshot
from kiro_byo.host import crew_current_patch as patch
from kiro_byo.host import backend_patch as active_patch

ROOT = Path(__file__).resolve().parents[1]


def test_source_patch_ui_is_only_primary_path():
    ui = read_all_ui()
    routes = (ROOT/'backend/routes.py').read_text()
    assert "api('/integration/install'" in ui
    assert "api('/engine-panel/install'" not in ui
    assert "const crew=h('div',{className:'ka-col'},hostIntegrationPanel)" in ui
    assert 'ENGINE_SOURCE_PATCH_REQUIRED' in routes
    assert 'install_component, APP_ROOT' not in routes
    state = source_patch_snapshot(ROOT)
    assert state['independent_executable_required'] is False
    assert state['recommended_install_path'] == 'host_source_preflight'
    assert state['bundle_verified'] is False


def test_rc3_not_whitelisted_by_release_number():
    compat = json.loads((ROOT/'integration/kiro_crew/current/compatibility.json').read_text())
    assert compat['min_version']=='0.15.0-rc.6'
    assert '0.13.0-rc.3' not in compat['verified_versions']
    assert 'ACP_BACKENDS_MEMBER_CAPABILITIES' in patch._CAPABILITIES['backends_members.py']


def test_load_guard_accepts_equivalent_parenthesized_expression():
    source = '''from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
)
class C:
    pass
async def load_session(self):
    if (
        self._acp_backend
        == ACP_BACKEND_KAS
    ):  # upstream comment
        candidate = await self._kas_custom_agents()
        return candidate
'''
    updated = patch._load(source)
    ast.parse(updated)
    assert 'ACP_BACKEND_KIRO_BYO' in updated
    assert '_kas_custom_agents()' in updated
    assert 'upstream comment' in updated
    assert patch._load(updated) == updated


def test_load_guard_rejects_non_host_projection():
    source = '''from kiro_crew.acp.types import ACP_BACKEND_KAS
async def load_session(self):
    if self._acp_backend == ACP_BACKEND_KAS:
        candidate = await self.unrelated()
'''
    try:
        patch._load(source)
    except patch.PatchError:
        pass
    else:
        raise AssertionError('unsafe host branch accepted')


def test_active_rc3_loader_preserves_resume_edges_and_multiline_guard():
    source = '''from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
)
async def load_session(self):
    await handle.apply_session_permission_routing()
    if (
        self._acp_backend
        == ACP_BACKEND_KAS
    ):
        agents = await self._kas_custom_agents()
    self._harness.record_session_projection(agents)
    await self.terminate_session(resume_sid)
    self._start_mount_check(agents)
'''
    relative = 'src/kiro_crew/acp/runtime_session_load.py'
    # An old RC3-shaped fixture has no session-bound snapshot argument.
    # The current RC6+ transformer must reject rather than infer authority.
    import pytest
    with pytest.raises(patch.PatchError, match="session scope changed"):
        active_patch.patch_text(relative, source)
    source = source.replace("agents = await self._kas_custom_agents()", "agents = await self._kas_custom_agents(\n            session_cwd=session_work_dir,\n        )")
    updated = active_patch.patch_text(relative, source)
    assert active_patch._BOT_SNAPSHOT_ARG in updated
    ast.parse(updated)
    assert 'self._acp_backend in {ACP_BACKEND_KAS, ACP_BACKEND_KIRO_BYO}' in updated
    assert active_patch.patch_text(relative, updated) == updated
    try:
        active_patch.patch_text(relative, source.replace('self._start_mount_check(agents)', 'pass'))
    except patch.PatchError:
        pass
    else:
        raise AssertionError('missing mount check did not fail closed')


def test_provider_label_reexport_is_transformed_by_active_adapter():
    source = """from kiro_crew.acp.provider_labels import (
    PROVIDER_LABEL_DEFAULT,
    PROVIDER_LABEL_BY_BACKEND,
)
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_APPROVE_FOR_ME
"""
    rel = "src/kiro_crew/acp/types.py"
    assert active_patch.inspect(rel, source).state == "clean"
    output = active_patch.patch_text(rel, source)
    assert active_patch.inspect(rel, output).state == "patched"
    assert "from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KIRO_BYO" in output
    assert "PROVIDER_LABEL_KIRO_BYO =" not in output
