"""Offline audit must surface moved or reordered Crew contracts, not crash/pass."""
import ast
import importlib.util
from pathlib import Path
import zipfile

spec = importlib.util.spec_from_file_location('crew_source_audit', Path(__file__).resolve().parents[1] / 'scripts/verify_crew_source_subset.py')
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def sig(source):
    return audit.signature(ast.parse(source).body[0])


def test_reordered_positional_parameters_are_not_signature_compatible():
    base = sig('def f(self, state, servers, *, zero_tools=False): pass')
    overlay = sig('def f(self, servers, state, *, zero_tools=False): pass')
    assert audit.check_named_base_parameters(base, overlay)


def test_moved_harness_methods_produce_report_instead_of_crash(tmp_path):
    archive = tmp_path / 'upstream.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('src/kiro_crew/acp/harness/base.py', 'class HarnessAdapter: pass\n')
        z.writestr('src/kiro_crew/acp/runtime_session_create.py', 'def f(): pass\n')
    report = audit.audit(archive)
    assert report['contract_status'] == 'needs_review'
    assert report['harness_signatures']['session_meta'][0]['errors']
    assert report['session_meta_calls']['acp/runtime_session_create.py']['state'] == 'no_call_found'
    assert report['release_approved'] is False


def test_missing_sources_are_explicitly_incomplete(tmp_path):
    archive = tmp_path / 'upstream.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('README.md', 'no source')
    report = audit.audit(archive)
    assert report['contract_status'] == 'incomplete'


def test_nondefault_projection_is_reported_separately_from_signature(tmp_path):
    archive = tmp_path / 'upstream.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('acp/runtime_session_create.py', 'def f(h, state, servers):\n    h.session_meta(state, servers, zero_tools=True, builtin_tools=())\n')
    report = audit.audit(archive)
    call = report['session_meta_calls']['acp/runtime_session_create.py'][0]
    assert not call['errors']
    assert call['projection']['zero_tools'] == 'supported_shape_requires_e2e'
    assert call['projection']['builtin_tools'] == 'supported_shape_requires_e2e'
    assert report['contract_status'] == 'needs_review'


def test_mirror_concern_enum_growth_is_detected(tmp_path):
    archive = tmp_path / 'mirror.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('providers/mirrors/base.py', 'class Concern(Enum):\n    MODEL = "model"\n    NEW_CONCERN = "new"\n')
    report = audit.audit(archive)
    assert report['mirror_concerns']['state'] == 'needs_review'
    assert 'NEW_CONCERN' in report['mirror_concerns']['missing_rulings']
    assert report['contract_status'] == 'needs_review'


def test_tools_settings_ruling_is_declared_but_still_deferred():
    keys = ['MCP_SERVERS', 'TOOL_ALLOWLIST', 'DENIED_TOOLS', 'AUTO_APPROVE', 'MODEL', 'MODEL_ALLOWLIST', 'PERMISSION_MODE', 'PROMPT', 'RESOURCES', 'HOOKS']
    def fake_enum(names):
        return 'class Concern(Enum):\n' + ''.join(f'    {k} = {k!r}\n' for k in names)
    legacy = audit.mirror_concerns(fake_enum(keys))
    assert legacy['state'] == 'static_coverage_only'
    current = audit.mirror_concerns(fake_enum(keys + ['TOOLS_SETTINGS']))
    assert current['state'] == 'needs_review'
    assert not current['missing_rulings'] and not current['extra_rulings']
    assert current['deferred_rulings']['TOOLS_SETTINGS'].startswith('no_channel')


def test_archive_crlf_matches_installed_source_normalization(tmp_path):
    archive=tmp_path/'windows.zip'
    with zipfile.ZipFile(archive,'w') as z:
        z.writestr('kiro_crew/example.py', b'\xef\xbb\xbfdef f():\r\n    return 1\r\n')
    with zipfile.ZipFile(archive) as z:
        assert audit.source(z,'src/kiro_crew/example.py') == 'def f():\n    return 1\n'
