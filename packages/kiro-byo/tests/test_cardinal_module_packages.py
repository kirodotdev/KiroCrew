"""Real ZIP maintenance and stale-directory regression; no host mutation."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]

def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

manager = load_script('module_manager', ROOT/'manage_cardinal_modules.py')

@pytest.fixture
def bundle(tmp_path):
    app = tmp_path/'app'
    app.mkdir()
    for name in ('app.json', 'VERSION', 'cardinal_module_manifest.json', 'manage_cardinal_modules.py'):
        shutil.copy2(ROOT/name, app/name)
    shutil.copytree(ROOT/'src', app/'src', ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    data = app/'config'; data.mkdir(); (data/'providers.json').write_text('{"providers": []}')
    archives = tmp_path/'archives'; archives.mkdir()
    inventory = json.loads((app/'cardinal_module_manifest.json').read_text())
    for module, manifest in inventory.items():
        with zipfile.ZipFile(archives/(module+'.zip'), 'w') as z:
            z.writestr('manifest.json', json.dumps(manifest))
            for name in manifest['files']:
                z.writestr('payload/'+name, (app/'src/kiro_byo/cardinal_modules'/module/name).read_bytes())
    return app, archives


def test_roundtrip_and_runtime_copy(bundle):
    app, archives = bundle
    data = app/'config/providers.json'
    before = data.read_bytes()
    assert manager.status(app) == {'byom':'installed','tool_layer':'installed','format_module':'installed'}
    for name in manager.NAMES:
        assert manager.remove(app, name) == 'removed'
        assert manager.remove(app, name) == 'already absent'
    assert manager.status(app) == {'byom':'absent','tool_layer':'absent','format_module':'absent'}
    # Existing in-place integration updater can leave empty package dirs.
    # They must not re-enable a removed module via namespace package discovery.
    for name in manager.NAMES:
        (app/'src/kiro_byo/cardinal_modules'/name).mkdir()
    env = dict(os.environ, PYTHONPATH=str(app/'src'))
    result = subprocess.check_output([sys.executable,'-S','-m','kiro_byo','cardinal-modules'], env=env, cwd=app)
    assert json.loads(result) == {'byom':False,'tool_layer':False,'format_module':False}
    for name in manager.NAMES:
        (app/'src/kiro_byo/cardinal_modules'/name).rmdir()
        assert manager.install(app, name, archives/(name+'.zip')) == 'installed'
        assert manager.install(app, name, archives/(name+'.zip')) == 'already installed'
    assert manager.status(app) == {'byom':'installed','tool_layer':'installed','format_module':'installed'}
    assert data.read_bytes() == before

@pytest.mark.parametrize('kind', ['traversal','duplicate','corrupt','wrong_module','symlink'])
def test_bad_archive_is_rejected_before_write(bundle, kind):
    app, archives = bundle
    manager.remove(app,'byom')
    valid = archives/'byom.zip'
    bad = archives/'bad.zip'
    if kind == 'wrong_module':
        bad = archives/'tool_layer.zip'
    else:
        with zipfile.ZipFile(valid) as z, zipfile.ZipFile(bad,'w') as out:
            for item in z.infolist():
                data = z.read(item)
                if item.filename == 'payload/__init__.py' and kind == 'corrupt':
                    data += b'changed'
                if item.filename == 'payload/__init__.py' and kind == 'symlink':
                    item.create_system = 3; item.external_attr = 0o120777 << 16
                out.writestr(item, data)
            if kind == 'traversal': out.writestr('../escape.py', 'bad')
            if kind == 'duplicate': out.writestr('manifest.json','{}')
    with pytest.raises(ValueError): manager.install(app,'byom',bad)
    assert manager.status(app)['byom'] == 'absent'
    assert not (app/'escape.py').exists()


def test_refuse_modified_module(bundle):
    app, archives = bundle
    target = app/'src/kiro_byo/cardinal_modules/byom/__init__.py'
    target.write_text('# local edits')
    assert manager.status(app)['byom'] == 'invalid'
    with pytest.raises(ValueError): manager.remove(app,'byom')
    with pytest.raises(ValueError): manager.install(app,'byom',archives/'byom.zip')
    assert target.read_text() == '# local edits'


def test_removed_byom_status_does_not_construct_vault(monkeypatch, tmp_path):
    from kiro_byo.models import provider_admin
    from kiro_byo.cardinal_modules import catalog
    from kiro_byo.paths import use_app_home
    monkeypatch.setattr(catalog, 'installed', lambda name: name != 'byom')
    def no_vault():
        raise AssertionError('BYOM absent: no credential store should be constructed')
    monkeypatch.setattr(provider_admin, '_store', no_vault)
    with use_app_home(tmp_path):
        assert provider_admin.list_providers() == []
        assert provider_admin.read_status_catalog()[0] == []
        assert provider_admin.read_status_catalog(verify_credentials=False)[0] == []
