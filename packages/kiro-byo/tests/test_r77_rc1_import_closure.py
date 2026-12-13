"""r77 regression: r76 rejected the native 0.13 RC1 loader before any write."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from kiro_byo.host.crew_import_closure import (
    IDENTITY, MEMBER_LOADER, OWNER, REGISTRY, TYPES, byo_import_closure_issues,
)
from kiro_byo.host import backend_patch as crew12_patch

FIXTURE = Path(__file__).parent / "fixtures/kirocrew_0130_rc1_actual.bin"


def actual_rc1_loader() -> str:
    with zipfile.ZipFile(FIXTURE) as archive:
        return archive.read("loader_builders.py").decode("utf-8-sig")


def generated_source(loader: str) -> dict[str, str]:
    # Real owner input, minimal well-formed canonical exports and registry.
    # All other generated seams are independently checked by their own gates.
    return {
        OWNER: f'{IDENTITY} = "kiro-byo"\n',
        TYPES: f'from kiro_crew.agent_sdk.backends import {IDENTITY}\nPROVIDER_LABEL_DEFAULT = "acp"\nPROVIDER_LABEL_BY_BACKEND = {{}}\n',
        REGISTRY: f'from kiro_crew.agent_sdk.backends import {IDENTITY}\n',
        MEMBER_LOADER: loader,
    }


def test_actual_rc1_native_loader_preflight_accepts_no_byo_import():
    loader = actual_rc1_loader()
    assert "crewmate_inherited_backend(inherit)" in loader
    assert "from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO" not in loader
    assert crew12_patch.patch_text(MEMBER_LOADER, loader) == loader
    # This was the exact P0 installer blocker in r76.
    assert byo_import_closure_issues(generated_source(loader)) == []


def test_r75_rc1_injected_override_is_migrated_and_passes_closure():
    _RC1_MEMBER_INHERIT_BLOCK = "    if inherit == \"kiro-byo\":\n        return ACP_BACKEND_KIRO_BYO\n"
    loader = actual_rc1_loader()
    anchor = '    if value is None and key == _MEMBER_HARNESS_KEY and inherit is not None:'
    old = loader.replace(anchor, _RC1_MEMBER_INHERIT_BLOCK + anchor, 1)
    with pytest.raises(crew12_patch.PatchError):
        crew12_patch.patch_text(MEMBER_LOADER, old)


def test_legacy_member_loader_requires_canonical_in_scope_import():
    # The 0.12 path actually reads this symbol inside the function.
    legacy = '''def _read_backend_choice(section, agent_data, key):
    value = ACP_BACKEND_KIRO_BYO
    return value
'''
    issues = byo_import_closure_issues(generated_source(legacy))
    assert any(MEMBER_LOADER in issue and "canonical in-scope import" in issue for issue in issues)


def test_native_rc1_must_not_reference_unimported_byo_symbol():
    loader = actual_rc1_loader()
    anchor = '    value = backend_from_stored(agent_data.get(key))'
    tampered = loader.replace(anchor, anchor + '\n    value = ACP_BACKEND_KIRO_BYO', 1)
    assert any("canonical in-scope import" in issue for issue in
               byo_import_closure_issues(generated_source(tampered)))


@pytest.mark.parametrize("before,after", [
    ('crewmate_inherited_backend(inherit)', 'crewmate_inherited_backend("kas")'),
    ('inherited in selectable_backends()', 'inherited in unverified_backends()'),
    ('return _normalize_acp_backend(value)', 'return value'),
])
def test_native_rc1_mutated_permission_contract_is_rejected(before, after):
    tampered = actual_rc1_loader().replace(before, after, 1)
    issues = byo_import_closure_issues(generated_source(tampered))
    assert any("unverified native member inheritance" in issue for issue in issues)


def test_native_rc1_rejects_wrong_scope_and_facade_exports():
    source = generated_source(actual_rc1_loader())
    source[REGISTRY] = f'from kiro_crew.acp_backends import {IDENTITY}\n'
    issues = byo_import_closure_issues(source)
    assert any(REGISTRY in issue and "canonical in-scope import" in issue for issue in issues)
    assert any(REGISTRY in issue and "verified owner" in issue for issue in issues)


def test_real_installer_preflight_accepts_rc1_without_touching_crew(tmp_path, monkeypatch):
    """Exercise install_from_app's real prewrite import gate, not just helper."""
    from types import SimpleNamespace
    from kiro_byo.host import integration_manager as installer

    sources = generated_source(actual_rc1_loader())
    crew = tmp_path / "site" / "kiro_crew"
    crew.mkdir(parents=True)
    initial_files = {}
    plans = []
    for rel, content in sources.items():
        path = crew / rel.removeprefix("src/kiro_crew/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        initial_files[path] = path.read_bytes()
        plans.append({"rel": rel, "dst": path, "output_text": content})
    target = SimpleNamespace(
        crew_version="0.13.0-rc.1", crew_package=crew,
        generated_files=set(sources), site_packages=crew.parent,
    )
    monkeypatch.setattr(installer, "resolve_target", lambda *_: target)
    monkeypatch.setattr(installer, "migrate_legacy_data", lambda *_: None)
    monkeypatch.setattr(installer, "_prepare_seam_install_plans", lambda *_:
                        (plans, {}, {}, [], []))
    monkeypatch.setattr(installer, "_append_dashboard_install_plans", lambda *args:
                        ([], crew / "static" / "dist"))

    class PassedPreflight(Exception):
        pass

    def stop_before_any_write(_plans):
        raise PassedPreflight

    monkeypatch.setattr(installer, "_persist_install_baselines", stop_before_any_write)
    with pytest.raises(PassedPreflight):
        installer.install_from_app(tmp_path, tmp_path / "byo-data", version="0.5.5",confirm_host_modification=True)
    assert all(path.read_bytes() == initial for path, initial in initial_files.items())

    # A mutated native permission gate must still be rejected before writes.
    broken = sources.copy()
    broken[MEMBER_LOADER] = broken[MEMBER_LOADER].replace(
        'crewmate_inherited_backend(inherit)', 'crewmate_inherited_backend("kas")', 1)
    plans[-1]["output_text"] = broken[MEMBER_LOADER]  # planned output, not host bytes
    assert plans[-1]["rel"] == MEMBER_LOADER
    with pytest.raises(installer.IntegrationError, match="unverified native member inheritance"):
        installer.install_from_app(tmp_path, tmp_path / "byo-data", version="0.5.5",confirm_host_modification=True)
    assert all(path.read_bytes() == initial for path, initial in initial_files.items())


def test_native_loader_plan_is_read_only_and_does_not_require_backup(tmp_path):
    from types import SimpleNamespace
    from kiro_byo.host import integration_manager as im
    from kiro_byo.host.crew_current_patch import native_member_loader_read_only
    text = actual_rc1_loader().replace('\r\n', '\n').replace('\r', '\n')
    live = tmp_path / 'loader_builders.py'
    live.write_bytes(text.replace('\n', '\r\n').encode())
    before = live.read_bytes()
    backup = tmp_path / 'backup' / live.name
    target = SimpleNamespace(compatibility={'transformer': 'adaptive12'}, crew_version='0.14.0-rc.3')
    plan, output, base, recovered, missing = im._plan_generated_seam(
        target, tmp_path, '0.14.0-rc.3', MEMBER_LOADER, live, backup)
    assert native_member_loader_read_only(text)
    assert plan['read_only_contract'] is True
    assert output == text and base and not recovered and not missing
    im._persist_install_baselines([plan])
    touched = []
    im._apply_install_plan(plan, touched)
    assert live.read_bytes() == before and not backup.exists() and not touched
    live.write_text(text + '\n# changed by another process\n')
    with pytest.raises(im.IntegrationError, match='read-only Crew contract changed'):
        im._apply_install_plan(plan, touched)
    assert not touched


def test_native_loader_read_only_does_not_accept_legacy_override():
    from kiro_byo.host.crew_current_patch import native_member_loader_read_only
    _RC1_MEMBER_INHERIT_BLOCK = "    if inherit == \"kiro-byo\":\n        return ACP_BACKEND_KIRO_BYO\n"
    text = actual_rc1_loader()
    anchor = '    if value is None and key == _MEMBER_HARNESS_KEY and inherit is not None:'
    assert not native_member_loader_read_only(text.replace(anchor, _RC1_MEMBER_INHERIT_BLOCK + anchor, 1))
    assert not native_member_loader_read_only(text.replace('crewmate_inherited_backend(inherit)', 'crewmate_inherited_backend("kas")'))


def test_native_loader_excluded_from_restore_ownership_after_metadata_commit(tmp_path):
    from kiro_byo.host import integration_manager as im
    from kiro_byo.host.integration_recovery import _prepare_restore_plans
    import json
    home = tmp_path / 'home'
    crew = tmp_path / 'site' / 'kiro_crew'
    crew.mkdir(parents=True)
    app = tmp_path / 'app'
    runtime = app / 'src' / 'kiro_byo'
    runtime.mkdir(parents=True)
    (runtime / '__init__.py').write_text('__version__ = "0.7.7"\n')
    (app / 'VERSION').write_text('0.7.7\n')
    loader = crew / 'config' / 'loader_builders.py'
    loader.parent.mkdir()
    loader.write_text(actual_rc1_loader())
    before = loader.read_bytes()
    target = im.IntegrationTarget('0.14.0-rc.3', crew, crew.parent, app, 'test',
                                  {'files': [MEMBER_LOADER]}, {'generated_files': [MEMBER_LOADER]})
    backups = home / 'data' / 'backups' / 'test'
    snapshot = home / 'data' / 'integration-runtime' / 'test' / 'overlay'
    backups.mkdir(parents=True)
    snapshot.mkdir(parents=True)
    im._commit_runtime_and_install_metadata(
        target=target, app_root=app, app_home=home, version='0.7.7', backup_root=backups,
        effective_overlay=snapshot, effective_manifest=snapshot.parent / 'manifest.json',
        effective_compat=snapshot.parent / 'compatibility.json', dashboard_assets=[],
        baseline_missing_files=[], recovered_files=[], read_only_contract_files=(MEMBER_LOADER,))
    record = json.loads((home / 'data' / 'integration.json').read_text())
    assert record['generated_files'] == []
    assert record['read_only_contract_files'] == [MEMBER_LOADER]
    assert _prepare_restore_plans(record, home, crew, backups, snapshot) == []
    assert loader.read_bytes() == before
