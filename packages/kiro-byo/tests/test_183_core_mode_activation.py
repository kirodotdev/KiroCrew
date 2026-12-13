"""Regression for an installed Mode masked by a persisted Core/Auto fallback."""
import json
from pathlib import Path
from kiro_byo import mode_plugin_install
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.config import load_catalog_config
from kiro_byo.paths import use_app_home
from kiro_byo.models.provider_admin import mode_settings, set_mode_selection, set_mode_pack


def test_installed_mode_replaces_internal_core_sentinel_without_data_rewrite(tmp_path):
    # Rebuild the real data-only ZIPs from the independent plugin source,
    # not a synthetic policy that may miss the seven-form contract.
    from io import BytesIO
    from zipfile import ZipFile
    source = Path(__file__).resolve().parents[2]
    def archive(name):
        stream = BytesIO()
        with ZipFile(stream, 'w') as z:
            for leaf in ('manifest.json', 'policy.json'):
                z.writestr(leaf, (source / name / leaf).read_bytes())
        return stream.getvalue()
    with use_app_home(tmp_path):
        path = tmp_path / 'config' / 'providers.json'
        path.parent.mkdir()
        raw = {'mode': {'id': 'core', 'type': 'auto'}, 'providers': [
            {'id': 'p', 'name': 'P', 'type': 'openai-compatible',
             'base_url': 'https://example.invalid/v1', 'models': [{'id': 'm', 'name': 'M'}]}]}
        path.write_text(json.dumps(raw), encoding='utf-8')
        original = path.read_bytes()
        def check(pack, policy, forms):
            settings = mode_settings()
            cfg = load_catalog_config()
            assert (settings['pack'], settings['policy']) == (pack, policy)
            assert (cfg.mode_pack, cfg.mode_type) == (pack, policy)
            ids = [r['modelId'] for r in AcpServer.models_payload('auto', cfg, include_types=True)['availableModels']]
            assert [i for i in ids if i.startswith('kiro-byo-type:')] == [f'kiro-byo-type:{pack}:{f}' for f in forms]
        check('core', 'auto', [])
        mode_plugin_install.install('tiga', archive('Tiga'))
        assert mode_plugin_install.status()['mode_available']
        check('tiga', 'multi', ['sky', 'multi', 'power', 'glitter'])
        mode_plugin_install.install('dyna', archive('Dyna'))
        check('tiga', 'multi', ['sky', 'multi', 'power', 'glitter'])
        mode_plugin_install.set_enabled('tiga', False)
        check('dyna', 'flash', ['miracle', 'flash', 'strong'])
        mode_plugin_install.set_enabled('dyna', False)
        check('core', 'auto', [])
        mode_plugin_install.set_enabled('tiga', True)
        check('tiga', 'multi', ['sky', 'multi', 'power', 'glitter'])
        assert path.read_bytes() == original
        # Explicit supported non-Core selections are not replaced.
        mode_plugin_install.set_enabled('dyna', True)
        set_mode_selection('strong', 'dyna')
        check('dyna', 'strong', ['miracle', 'flash', 'strong'])

        # Pack dropdown uses the backend's normal mode mutation contract.
        before = json.loads(path.read_text(encoding='utf-8'))
        set_mode_pack('tiga')
        check('tiga', 'multi', ['sky', 'multi', 'power', 'glitter'])
        set_mode_selection('flash', 'dyna')
        check('dyna', 'flash', ['miracle', 'flash', 'strong'])
        after = json.loads(path.read_text(encoding='utf-8'))
        assert after.pop('mode') == {'id': 'dyna', 'type': 'flash'}
        before.pop('mode')
        assert before == after
