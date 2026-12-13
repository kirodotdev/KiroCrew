"""Every missing dependency is a failed verification, not a green build."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('verify_all', ROOT / 'scripts/verify_all.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def test_classification_is_fail_closed_on_missing_dependencies():
    assert gate.classify(None, 'FileNotFoundError', launch_error=True) == '未能运行'
    assert gate.classify(1, 'No module named pytest') == '未能运行'
    assert gate.classify(1, 'ERR_MODULE_NOT_FOUND') == '未能运行'
    assert gate.classify(4, '4 failed') == '失败'
    assert gate.classify(0, '27 passed') == '通过'


def test_missing_plugin_archives_produce_fail_even_with_all_other_checks_green(monkeypatch, tmp_path):
    # Stub subprocess only so this test does not recursively run the test suite.
    class Result:
        returncode = 0
        stdout = 'ALL CASES PASSED\n'
    calls = []
    def fake_run(command, **kwargs):
        calls.append(command)
        return Result()
    monkeypatch.setattr(gate.subprocess, 'run', fake_run)
    approved, manifest = gate.verify(tiga=tmp_path / 'Tiga.zip',
                                      dyna=tmp_path / 'Dyna.zip',
                                      gaia=tmp_path / 'Gaia.zip',
                                      report_dir=tmp_path / 'logs')
    assert approved is False
    assert manifest['gate'] == 'FAIL'
    assert manifest['steps']['verify_055']['status'] == '未能运行'
    assert manifest['steps']['crew_current_transaction']['status'] == '未能运行'
    assert len(calls) == 3
    assert manifest['release_approved'] is False
