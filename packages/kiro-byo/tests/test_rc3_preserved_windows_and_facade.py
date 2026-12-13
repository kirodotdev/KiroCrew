"""Regressions for 0.7.6 repair code carried forward from the latest Core App.

WinError tests inject failures; they are not native Windows tests.
"""
from pathlib import Path
import pytest
from kiro_byo import state_io
from kiro_byo.host import integration_manager as im, crew_provider_labels as labels


@pytest.mark.parametrize('code', [5, 32, 33])
def test_replace_retries_transient_windows_access_error(tmp_path, monkeypatch, code):
    target = tmp_path / 'target.json'
    source = tmp_path / 'temp.json'
    target.write_text('old')
    source.write_text('new')
    real = state_io.os.replace
    calls = []
    def replace(src, dst):
        calls.append(1)
        if len(calls) < 3:
            e = PermissionError('synthetic Windows sharing conflict')
            e.winerror = code
            raise e
        real(src, dst)
    monkeypatch.setattr(state_io.os, 'replace', replace)
    monkeypatch.setattr(state_io.time, 'sleep', lambda _: None)
    state_io._replace_with_retry(source, target)
    assert len(calls) == 3 and target.read_text() == 'new'


def test_persistent_bootstrap_failure_preserves_old_bytes(tmp_path, monkeypatch):
    path = tmp_path / '_bootstrap_state.json'
    path.write_text('{"old": true}')
    before = path.read_bytes()
    calls = []
    def replace(src, dst):
        calls.append(1)
        e = PermissionError('synthetic Windows access denial')
        e.winerror = 5
        raise e
    monkeypatch.setattr(state_io.os, 'replace', replace)
    monkeypatch.setattr(state_io.time, 'sleep', lambda _: None)
    with pytest.raises(im.IntegrationError, match='after bounded retry'):
        im._write_bootstrap_state({'new': True}, path)
    assert len(calls) == 8 and path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_identical_bootstrap_never_replaces_file(tmp_path, monkeypatch):
    path = tmp_path / '_bootstrap_state.json'
    im._write_bootstrap_state({'unchanged': True}, path)
    monkeypatch.setattr(im, '_atomic_write_text', lambda *_: pytest.fail('unexpected write'))
    im._write_bootstrap_state({'unchanged': True}, path)


def test_split_facade_replay_accepts_owned_import_grouping_but_not_host_edits():
    from test_rc14_provider_label_transaction import FACADE
    rendered = labels.patch_facade(FACADE)
    grouped = rendered.replace('from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KIRO_BYO\n','')
    grouped = grouped.replace('    PROVIDER_LABEL_DEFAULT,','    PROVIDER_LABEL_DEFAULT,\n    PROVIDER_LABEL_KIRO_BYO,',1)
    assert grouped != rendered
    assert labels._equivalent_facade_replay(grouped, rendered)
    labels.validate_backup(labels.TYPES, grouped, FACADE, 'patched')
    with pytest.raises(labels.PatchError, match='does not reproduce'):
        labels.validate_backup(labels.TYPES, grouped + '\n# foreign modification\n', FACADE, 'patched')
