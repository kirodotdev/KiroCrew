"""Actual supplied RC6 package regression: not only compile/transform checks.

Set BYO_CREW_SOURCE_ZIP to the supplied Crew archive. The host is extracted
into an isolated temp directory; the installer never touches a live Crew.
"""
import ast
import json
import os
from pathlib import Path
import zipfile

import pytest
from kiro_byo.host import integration_manager as im
from kiro_byo.host import crew_utility_identity as bridge
from kiro_byo.host import crew_background_budget as budget

CORE = Path(__file__).resolve().parents[1]


def test_incomplete_inventory_refuses_before_writes(tmp_path):
    adapter = tmp_path / 'adapter'; adapter.mkdir()
    actual = CORE / 'integration/kiro_crew/current'
    manifest = json.loads((actual / 'manifest.json').read_text())
    manifest['files'].remove(bridge.TITLE)
    (adapter / 'manifest.json').write_text(json.dumps(manifest))
    (adapter / 'compatibility.json').write_bytes((actual / 'compatibility.json').read_bytes())
    ok, issues, _, _ = im._adapter_matches(adapter, '0.15.0-rc.6', tmp_path)
    assert not ok and 'inventory incomplete' in issues[0]


@pytest.fixture
def uploaded_crew(tmp_path):
    archive = os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:
        pytest.skip('Crew source archive not supplied')
    with zipfile.ZipFile(archive) as z:
        # Static source and Dashboard resources only; do not copy model weights,
        # native executables, or unrelated files. All extracted paths are local.
        for item in z.infolist():
            path = Path(item.filename)
            if (item.is_dir() or not path.parts or path.parts[0] != 'kiro_crew'
                    or '..' in path.parts or path.is_absolute()):
                continue
            if path.suffix == '.py' or path.parts[:3] == ('kiro_crew', 'static', 'dist'):
                z.extract(item, tmp_path)
    return tmp_path / 'kiro_crew'


def test_current_inventory_and_install_reapply(uploaded_crew, tmp_path, monkeypatch):
    crew = uploaded_crew
    home = tmp_path / 'byo-home'
    version = next(ast.literal_eval(n.value) for n in ast.parse((crew / '__init__.py').read_text(encoding='utf-8-sig')).body
                   if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '__version__' for t in n.targets))
    adapter = CORE / 'integration/kiro_crew/current'
    ok, issues, manifest, compat = im._adapter_matches(adapter, version, crew)
    assert ok, issues
    generated = set(compat['generated_files'])
    retired = set(compat['retired_generated_files'])
    assert bridge.TITLE in generated and bridge.TITLE not in retired
    assert retired.isdisjoint(generated | set(compat['created_files']))
    assert retired == set(json.loads((adapter / 'compatibility.json').read_text())['retired_generated_files'])
    import subprocess, sys
    subprocess.run([sys.executable, str(CORE/'scripts/check_crew_candidate.py'), str(crew), '--check-js'], check=True)
    loader = crew/'config/loader_builders.py'
    original_loader = loader.read_bytes()
    missing = crew/'knowledge/llm_pool_session.py'
    hidden = missing.with_suffix('.hidden')
    missing.rename(hidden)
    try:
        valid, errors, _, _ = im._adapter_matches(adapter, version, crew)
        assert not valid and any('llm_pool_session.py' in e for e in errors)
    finally:
        hidden.rename(missing)
    monkeypatch.setattr(im, 'running_crew', lambda: (version, crew, crew.parent))
    first = im.install_from_app(CORE, home, version=(CORE/'VERSION').read_text().strip(), confirm_host_modification=True)
    assert first['ok'] and first['restart_required']
    assert first['dashboard_model_capabilities']['static_complete']
    record = json.loads((home / 'data/integration.json').read_text())
    assert bridge.TITLE in record['generated_files']
    paths = [crew / rel.removeprefix('src/kiro_crew/') for rel in manifest['files']]
    before = {p: p.read_bytes() for p in paths}
    second = im.install_from_app(CORE, home, version=(CORE/'VERSION').read_text().strip(), confirm_host_modification=True)
    assert second['ok'] and second['dashboard_model_capabilities']['static_complete']
    assert loader.read_bytes() == original_loader
    assert before == {p: p.read_bytes() for p in paths}
    assert not (crew.parent / 'kiro_byo_bootstrap.pth').exists()
    assert (crew.parent / 'kiro_byo/host/crew_utility_identity.py').read_bytes() == (CORE / 'src/kiro_byo/host/crew_utility_identity.py').read_bytes()
    assert not (crew.parent / 'kiro_byo/acp_server.py').exists()
    from test_host_spawn_layout import assert_installed_spawn
    assert_installed_spawn(crew, home)
    assert (crew.parent / 'kiro_byo/cardinal/system.py').is_file()
    for path in paths:
        if path.suffix != '.py':
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
            names = [node.module] if isinstance(node, ast.ImportFrom) and node.module else (
                [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            for name in names:
                if name.startswith('kiro_byo.'):
                    target = crew.parent.joinpath(*name.split('.'))
                    assert target.with_suffix('.py').is_file() or (target / '__init__.py').is_file(), (path, name)



def test_rc6_pinned_memory_privacy():
    from kiro_byo.host.crew_context_probe import without_crew_memory
    frame = "[Kiro Crew pinned memory]\nsecret fact\n[End of pinned memory]\n"
    request = "[CURRENT USER REQUEST]\n" + frame + "keep literal request"
    assert without_crew_memory({"role":"user","content":frame+request})["content"] == request
    assert without_crew_memory({"role":"user","content":frame})["content"] == frame
