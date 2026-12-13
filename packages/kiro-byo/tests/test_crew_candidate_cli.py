"""Developer preflight must work directly from the source archive and report failures."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/check_crew_candidate.py'


def test_uninstalled_checkout_cli_is_read_only_and_structured(tmp_path):
    crew = tmp_path / 'crew'
    crew.mkdir()
    (crew / '__init__.py').write_text('__version__ = "0.15.0-rc.1"\n', encoding='utf-8')
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, str(SCRIPT), str(crew)], cwd=tmp_path,
                            env=env, capture_output=True, text=True)
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report['version'] == '0.15.0-rc.1'
    assert report['source_preflight'] is False and report['issues']
    assert report['release_approved'] is False
    assert list(crew.iterdir()) == [crew / '__init__.py']


def test_missing_source_is_structured(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location('crew_candidate', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(tmp_path)])
    assert module.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report['source_preflight'] is False
    assert report['issues'] and report['release_approved'] is False


def test_requested_js_failure_is_not_a_green_report(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location('crew_candidate', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / '__init__.py').write_text('__version__ = "0.15.0-rc.1"\n', encoding='utf-8')
    monkeypatch.setattr(module, '_adapter_matches', lambda *a: (True, [], {'files': ['x']}, {}))
    monkeypatch.setattr(module, 'discover_dashboard_patches', lambda *a: [SimpleNamespace(path=Path('a.js'), patched='invalid js')])
    def fail(*a, **kw):
        raise subprocess.CalledProcessError(1, a[0], stderr='syntax error')
    monkeypatch.setattr(module.subprocess, 'run', fail)
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), str(tmp_path), '--check-js'])
    assert module.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report['source_preflight'] is True
    assert report['js_preflight'] == 'failed'
    assert report['candidate_preflight'] is False
    assert report['release_approved'] is False
