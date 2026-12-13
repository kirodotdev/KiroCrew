"""Switch and plugin page localization contract: five languages, stable diagnostics."""
import json
import re
from pathlib import Path

from backend.harness_guard import HarnessSelectionError, check_selection_preconditions, selected_backend_for
from tests._ui_sources import read_all_ui

ROOT=Path(__file__).resolve().parents[1]
LANGS=('zh-CN','zh-TW','en','ja','ko')


def test_all_switch_and_plugin_strings_exist_in_five_locales():
    ui=read_all_ui()
    section=ui.split('function SettingsPage(',1)[1].split('  const standard=[',1)[0]
    required=set(re.findall(r"tr\(['\"]((?:harness|plugin)\.[^'\"]+)",section))
    # The computed key for HTTP failures uses a finite backend-code allowlist.
    codes=('HARNESS_SELECTION_REFUSED','HARNESS_EXECUTABLE_MISSING',
           'HARNESS_KIRO_UNAVAILABLE','HARNESS_KAS_UNAVAILABLE',
           'HARNESS_INVALID_TARGET','HARNESS_STALE_SELECTION',
           'HARNESS_LOCAL_OVERRIDE','HARNESS_INVALID_INPUT',
           'HARNESS_HOST_UNAVAILABLE','HARNESS_LOCAL_UNREADABLE',
           'HARNESS_REGISTRY_UNAVAILABLE','HARNESS_CONCURRENT_CHANGE',
           'HARNESS_ROLLBACK_FAILED','HARNESS_ROLLED_BACK')
    required.update('harness.error.'+code for code in codes)
    required.update({'harness.panel.title', 'harness.panel.install', 'harness.panel.actual_unverified',
                     'harness.panel.host_selector_guide'})
    assert len(required)>=30
    for name in LANGS:
        data=json.loads((ROOT/'src/kiro_byo/locales'/f'{name}.json').read_text(encoding='utf-8'))
        assert not (required-set(data)), (name,required-set(data))
        assert all(isinstance(data[k],str) and data[k].strip() for k in required)
        assert all('{v1}' in data[k] for k in ('harness.confirm','plugin.filename_required','plugin.install_named'))


def test_localized_diagnostics_use_stable_codes_without_changing_safety_checks():
    with __import__('pytest').raises(HarnessSelectionError) as exc:
        selected_backend_for('byo',available={'kiro','kas'},has_byo_executable=False)
    assert exc.value.code=='HARNESS_EXECUTABLE_MISSING'
    with __import__('pytest').raises(HarnessSelectionError) as exc:
        check_selection_preconditions(expected='kas',effective='kas',local_override=True,desired='kiro')
    assert exc.value.code=='HARNESS_LOCAL_OVERRIDE'
    with __import__('pytest').raises(HarnessSelectionError) as exc:
        check_selection_preconditions(expected='kas',effective='kiro',local_override=False,desired='kas')
    assert exc.value.code=='HARNESS_STALE_SELECTION'


def test_frontend_translates_switch_error_and_hides_host_chinese_defaults():
    ui=read_all_ui()
    # The api() error path was restructured during the index.mjs split:
    # it now captures the backend code first and assigns it to error.code.
    assert "const code=data.code?String(data.code):''" in ui
    assert "error.code=code;throw error" in ui
    assert "api('/integration/install'" in ui
    assert "api('/engine-panel/install'" not in ui
    assert "api('/engine-panel/install'" not in ui
    assert "api('/engine-panel/switch'" not in ui
    # The settings panel must not reuse the legacy config-write endpoint.
    assert "api('/harness/select'" not in ui


def test_host_restart_i18n_is_not_confused_with_page_reload():
    """Patch installation requires process restart, never a UI/module reload."""
    keys=('alert.integration-restart.title','health.restart_pending','integration.legacy_restart')
    contract={
        'zh-CN':('重启',('重载','重新加载')),
        'zh-TW':('重新啟動',('重新載入','重載')),
        'en':('restart',('reload','refresh')),
        'ja':('再起動',('再読み込み','リロード')),
        'ko':('재시작',('재로드','다시 로드','새로고침')),
    }
    for lang,(expected,forbidden) in contract.items():
        messages=json.loads((ROOT/'src/kiro_byo/locales'/f'{lang}.json').read_text(encoding='utf-8'))
        for key in keys:
            value=messages[key].lower()
            assert expected.lower() in value,(lang,key,value)
            assert not any(word.lower() in value for word in forbidden),(lang,key,value)
    # Keep the separately scoped BYO UI reload action untouched.
    assert json.loads((ROOT/'src/kiro_byo/locales/en.json').read_text(encoding='utf-8'))['ui.942a7ace0327']=='Reload Kiro BYO'


def test_restart_copy_prefers_short_process_restart_labels():
    from kiro_byo.diagnostics.overview_state import build_overview_snapshot
    expected = {
        'zh-CN': '重启 KiroCrew',
        'zh-TW': '重新啟動 KiroCrew',
        'en': 'Restart KiroCrew',
        'ja': 'KiroCrew を再起動',
        'ko': 'KiroCrew 재시작',
    }
    for lang, label in expected.items():
        messages = json.loads((ROOT/'src/kiro_byo/locales'/f'{lang}.json').read_text(encoding='utf-8'))
        assert messages['health.restart_pending'] == label
        assert messages['integration.legacy_restart'] == label
        assert '重载' not in messages['alert.integration-restart.title']
    snapshot = build_overview_snapshot(
        version='0.6.0', app_home='sandbox', credential_backend='none', providers=[],
        runtime_capabilities={}, native_tools=[],
        integration={'supported': True, 'installed': True, 'restart_required': True},
        diagnostics={},
    )
    assert snapshot['health']['label'] == '重启 KiroCrew'
    assert snapshot['alerts'][0]['title'] == '集成已写入，请重启 KiroCrew'
