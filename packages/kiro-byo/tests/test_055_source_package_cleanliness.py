"""Source-archive packaging tests; never writes into the real application data root."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("byo_source_packager", ROOT / "scripts/package_clean_source.py")
PACKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACKER)


def test_rejects_nested_archives_and_mutable_state():
    for name in ("Core/old-release.zip", "Core/data/sessions.json", "Core/config/providers.json", "Core/config/tool_layer/providers.json",
                 "Tiga/history.zip", "Gaia/.env", "Core/config/private.pem", "Core/config/Providers.JSON", "Core/config/Account_Authorizations.JSON", "Core/config/tool_providers.json", "Core/config/custom-secrets.json", "Core/src/kiro_byo/policy_packs/tiga.json"):
        with pytest.raises(ValueError):
            PACKER.validate_name(name)


def test_rejects_traversal_or_unexpected_roots():
    for name in ("./Core/README.md", "Core//README.md", "Core/../Tiga/policy.json", "/Core/README.md",
                 "Other/README.md", "Core/old_install.bak"):
        with pytest.raises(ValueError):
            PACKER.validate_name(name)


def test_build_from_real_source_is_reproducible(tmp_path):
    project = ROOT.parent
    if not (project / "Gaia/policy.json").is_file():
        pytest.skip("Gaia policy source unavailable")
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    a = PACKER.build(project, first)
    b = PACKER.build(project, second)
    assert a["sha256"] == b["sha256"]
    with zipfile.ZipFile(first) as z:
        assert {n.split("/")[0] for n in z.namelist()} == set(PACKER.PARTS)
        assert all(not n.endswith(".zip") for n in z.namelist())
        assert "Core/src/kiro_byo/host/integration_manager.py" in z.namelist()
        assert "Gaia/policy.json" in z.namelist()
        assert "Core/data/runs/.history-purge.lock" not in z.namelist()


def test_archive_verifier_rejects_extra_top_level(tmp_path):
    zpath = tmp_path / "untrusted.zip"
    with zipfile.ZipFile(zpath, "w") as archive:
        archive.writestr("Core/README.md", "dummy")
        archive.writestr("Legacy_Backup/readme.txt", "old")
    with pytest.raises(ValueError):
        PACKER.check_zip(zpath)


def test_current_app_excludes_development_docs_without_dropping_source():
    spec = importlib.util.spec_from_file_location('byo_app_builder', ROOT / 'scripts/build_release.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    files = module.all_files()
    app = {path.as_posix() for path in module.app_files(files)}
    source = {path.as_posix() for path in files}
    for reference in ('docs/ENGINEERING_CONTRACTS.md',):
        assert reference in source
        assert reference not in app
    assert {path for path in app if path.startswith('docs/')} == {
        'docs/ARCHITECTURE.md', 'docs/INSTALLATION.md', 'docs/LOCALIZATION.md',
        'docs/PLUGIN_API.md', 'docs/WINDOWS.md', 'docs/ACCOUNT_MODULE_110.md',
        'docs/CARDINAL_CLASSIFICATION_110.md', 'docs/RESOURCE_PROVIDER_ACCOUNT_0112.md',
    }


def test_windows_case_collisions_rejected_by_both_packagers(tmp_path, monkeypatch):
    root = tmp_path / 'Core'
    (root / 'docs').mkdir(parents=True)
    (root / 'docs' / 'Example.md').write_text('one')
    (root / 'docs' / 'example.md').write_text('two')
    if len(list((root / 'docs').iterdir())) != 2:
        pytest.skip('case-insensitive filesystem')
    for part in ('Tiga', 'Dyna', 'Gaia'):
        (tmp_path / part).mkdir()
    with pytest.raises(ValueError, match='case collision'):
        PACKER.collect_files(tmp_path)
    spec = importlib.util.spec_from_file_location('byo_app_builder', ROOT / 'scripts/build_release.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'ROOT', root)
    with pytest.raises(ValueError, match='case collision'):
        module.all_files()


def test_windows_case_collision_in_zip_is_rejected_before_required_files(tmp_path):
    path = tmp_path / 'collision.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('Core/docs/A/example.md', 'one')
        archive.writestr('Core/docs/a/other.md', 'two')
    with pytest.raises(ValueError, match='case collision'):
        PACKER.check_zip(path)


@pytest.mark.parametrize('name', [
    'src/kiro_byo/accidental.rs', 'backend/Cargo.toml', 'ui/Cargo.lock',
    'config/rust-toolchain.toml', 'backend/verify_rust_batch.py',
    'tools/rust_scheduler/src/lib.rs', 'tools/rust_scheduler/.cargo/config.toml',
])
def test_retired_native_experiment_rejected_by_both_packagers(name, tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('byo_app_builder', ROOT / 'scripts/build_release.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_text('retired experiment')
    monkeypatch.setattr(builder, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='native experiment'):
        PACKER.validate_name('Core/' + name)
    with pytest.raises(ValueError, match='native experiment'):
        builder.all_files()


def test_generated_and_mutable_directories_are_pruned_before_scan(tmp_path, monkeypatch):
    import os
    core = tmp_path / 'Core'
    for name in ('target', 'node_modules', 'data', '__pycache__'):
        p = core / name / 'nested'
        p.mkdir(parents=True)
        (p / 'artifact.txt').write_text('must not be scanned')
    for part in ('Tiga', 'Dyna', 'Gaia'):
        (tmp_path / part).mkdir()
    (core / 'README.md').write_text('kept')
    original = os.scandir
    excluded = {core / n for n in ('target', 'node_modules', 'data', '__pycache__')}
    def scan(path):
        p = Path(path)
        assert not any(p.is_relative_to(skip) for skip in excluded), f'visited excluded tree: {p}'
        return original(path)
    monkeypatch.setattr(os, 'scandir', scan)
    with pytest.raises(ValueError, match='missing required source'):
        PACKER.collect_files(tmp_path)
    spec = importlib.util.spec_from_file_location('byo_app_builder', ROOT / 'scripts/build_release.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    monkeypatch.setattr(builder, 'ROOT', core)
    assert [p.as_posix() for p in builder.all_files()] == ['README.md']


def test_retired_native_experiment_absent_from_current_source():
    if (ROOT.parent / 'Gaia').is_dir():
        items = PACKER.collect_files(ROOT.parent)
    else:
        import runpy
        public = runpy.run_path(str(ROOT / 'scripts/package_public_source.py'))
        items = public['collect'](ROOT.parent)
    paths = [name for name, _ in items]
    assert not any('rust_scheduler' in name or 'verify_rust' in name or name.endswith('.rs') for name in paths)
    assert all('Core/tests/fixtures/' + name in paths for name in (
        'cardinal_scheduler_v1.json', 'cardinal_scheduler_connection_v2.json',
        'cardinal_scheduler_retry_v3.json',
    ))


@pytest.mark.parametrize('name', [
    'Core/docs/CON.md', 'Core/docs/aux.txt', 'Core/docs/COM1.log.txt',
    'Core/docs/LPT².txt', 'Core/docs/trailing.', 'Core/docs/trailing ',
    'Core/docs/bad?.md', 'Core/docs/bad\x01.md',
])
def test_windows_invalid_paths_rejected_by_both_packagers(name, tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('byo_app_builder', ROOT / 'scripts/build_release.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    with pytest.raises(ValueError, match='Windows'):
        PACKER.validate_name(name)
    import os
    if os.name == 'nt':
        return  # Windows itself refuses or aliases the test filenames.
    path = tmp_path / name.removeprefix('Core/')
    path.parent.mkdir(parents=True)
    path.write_text('unsafe on Windows')
    monkeypatch.setattr(builder, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='Windows'):
        builder.all_files()


@pytest.mark.parametrize('names', [
    ['Core/docs/name', 'Core/docs/name/child.md'],
    ['Core/docs/name/child.md', 'Core/docs/name'],
    ['Core/docs/name/', 'Core/docs/name'],
])
def test_windows_file_directory_alias_rejected(tmp_path, names):
    path = tmp_path / 'collision.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        for name in names:
            archive.writestr(name, '')
    with pytest.raises(ValueError, match='file/directory collision'):
        PACKER.check_zip(path)


def test_special_file_not_read_or_silently_ignored(tmp_path, monkeypatch):
    import os
    if not hasattr(os, 'mkfifo'):
        pytest.skip('FIFO unavailable on this platform')
    spec = importlib.util.spec_from_file_location('byo_app_builder', ROOT / 'scripts/build_release.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    path = tmp_path / 'docs' / 'pipe'
    path.parent.mkdir()
    os.mkfifo(path)
    monkeypatch.setattr(builder, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='non-regular'):
        builder.all_files()
    with pytest.raises(ValueError, match='non-regular'):
        list(PACKER.iter_files(tmp_path, ignore=set(), skip_top=set()))
