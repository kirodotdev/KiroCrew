"""Plugin version numbers are internal technical metadata, not UI decorations."""
from pathlib import Path
from tests._ui_sources import read_all_ui


def test_plugin_management_hides_plugin_versions():
    ui=read_all_ui()
    assert "`RSI v${rsiInfo.version||'—'}`" not in ui
    assert "`版本 ${plugin.version||'—'}`" not in ui
    assert "plugin.id==='gaia'" in ui
    assert "tr('plugin.mode_installed')" in ui
    assert "Gaia.zip" in ui
    assert "Tiga.zip" in ui and "Dyna.zip" in ui


def test_internal_versions_remain_required_for_zip_validation():
    import json, pytest
    from io import BytesIO
    from zipfile import ZipFile
    from kiro_byo import mode_plugin_install as modes
    root=Path(__file__).resolve().parents[2]/'Gaia'
    manifest=json.loads((root/'manifest.json').read_text())
    for version in (None, '', 'invalid', 123):
        stream=BytesIO()
        with ZipFile(stream,'w') as z:
            z.writestr('manifest.json',json.dumps({**manifest,'version':version}))
            z.writestr('policy.json',(root/'policy.json').read_bytes())
        with pytest.raises(modes.ModePluginInstallError,match='invalid Mode version'):
            modes._unpack('gaia',stream.getvalue())
