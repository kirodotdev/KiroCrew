import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import {rememberStatus,recentStatus,clearStatusSnapshot,patchPreference,preferenceValue,PREFERENCE_PATHS} from '../ui/perf_state.mjs'

const ui=readAllUi()
const settingsPage=readFileSync(fileURLToPath(new URL('../ui/settings_page.mjs',import.meta.url)),'utf8')

test('returning to BYO reuses only a bounded memory snapshot; never persists to browser storage',()=>{
  clearStatusSnapshot()
  assert.equal(recentStatus(1000),null)
  const snapshot={providers:[{id:'p'}],mode:{pack:'tiga',policy:'multi'}}
  rememberStatus(snapshot,1000)
  assert.equal(recentStatus(1001),snapshot)
  assert.equal(recentStatus(3601000),snapshot)
  assert.equal(recentStatus(3601001),null)
  assert.equal(recentStatus(999),null)
  clearStatusSnapshot()
  assert.equal(recentStatus(1001),null)
  const helper=readFileSync(fileURLToPath(new URL('../ui/perf_state.mjs',import.meta.url)),'utf8')
  assert.ok(!/sessionStorage|localStorage|indexedDB/.test(helper))
})

test('all three preference updates modify their own field without losing models, mode or other languages',()=>{
  const initial={mode:{pack:'dyna',policy:'flash'},providers:[{id:'p'}],ui_language:{value:'en'},
    response_language:{value:'auto'},reasoning_language:{reasoning_language:'ja',options:['auto']}}
  let next=patchPreference(initial,'response_language','ko')
  next=patchPreference(next,'reasoning_language','zh-CN')
  next=patchPreference(next,'ui_language','zh-TW')
  assert.equal(preferenceValue(next,'ui_language'),'zh-TW')
  assert.equal(preferenceValue(next,'response_language'),'ko')
  assert.equal(preferenceValue(next,'reasoning_language'),'zh-CN')
  assert.deepEqual(next.providers,initial.providers)
  assert.deepEqual(next.mode,initial.mode)
  assert.equal(initial.ui_language.value,'en')
  assert.deepEqual(next.reasoning_language.options,['auto'])
  assert.throws(()=>patchPreference(next,'provider_credential','x'),/unknown preference/)
  assert.deepEqual(Object.keys(PREFERENCE_PATHS).sort(),['reasoning_language','response_language','ui_language'])
})

test('UI initial paint uses snapshot, /status refresh remains nonblocking',()=>{
  assert.ok(ui.includes('useState(()=>sessionStatus())'))
  assert.ok(ui.includes('useEffect(()=>{if(status)rememberStatus(status)},[status])'))
  assert.ok(ui.includes('loadStatus().catch(()=>{})'))
  assert.ok(ui.includes("if(!canShowLocalizedPage(status,readyLocale,resolveUiLocale)){"))
  // Refresh is separate from UI-shell cache; initialization is not forced onto Crew's boot path.
  assert.ok(!/sessionStorage|localStorage/.test(ui.slice(ui.indexOf('function KiroByoAppBody()'))))
})

test('language preferences never synchronously force full /status reload',()=>{
  const settings=settingsPage
  assert.ok(!settings.includes('changeLanguageSetting('))
  assert.ok(!settings.includes("api('/preferences/reasoning-language'"))
  assert.ok(settings.includes("onPreferenceChange('ui_language',next)"))
  assert.ok(settings.includes("onPreferenceChange('response_language',next)"))
  assert.ok(settings.includes("onPreferenceChange('reasoning_language',next)"))
  const save=ui.slice(ui.indexOf('  const savePreference=async('),ui.indexOf('  const loadStatus=useCallback',ui.indexOf('  const savePreference=async(')))
  assert.ok(save.includes('setStatus(old=>patchPreference(old,key,value))'))
  assert.ok(save.includes('setStatus(old=>patchPreference(old,key,previous))'))
  assert.ok(!save.includes('loadStatus('))
  assert.ok(save.includes('pendingPreferenceKeys.current.has(key)'))
})

test('background Auto details retain Type strategy and separate business source from selection provenance',()=>{
  assert.ok(ui.includes('const f=requestFormIdentity(t)'))
  assert.ok(ui.includes('records.form.background_route'))
  assert.ok(ui.includes('formLabel(selectedTurn)'))
  assert.ok(ui.includes('sourceLabel(t)'))
  assert.ok(ui.includes('selectionSourceZh(selectedTurn.selection_source)'))
  assert.ok(!ui.includes('selectionSourceZh(t.selection_source)'))
  assert.ok(ui.includes("tr('records.form.unknown')"))
  assert.ok(!ui.includes("${tr('records.center.background')} Auto · ${tr('records.center.policy_reference')}"))
})


test('returning after five minutes still has an instant read-only snapshot; background refresh is tab-aware',()=>{
  clearStatusSnapshot()
  const data={version:'0.6.0',providers:[]}
  rememberStatus(data,1000)
  assert.equal(recentStatus(1000+30*60*1000),data)
  assert.equal(recentStatus(1000+60*60*1000+1),null)
  assert.ok(ui.includes('document.hidden)return'))
  assert.ok(ui.includes('lastStatusAttemptAt.current,lastStatusSuccessAt.current)>=90000'))
  assert.ok(ui.includes("window.addEventListener('focus',refresh)"))
  clearStatusSnapshot()
})


test('cold WebView paint immediately has a themed BYO shell without waiting for backend',()=>{
  assert.ok(ui.includes("'data-ka-loading':status?'locale':'status'"))
  assert.ok(ui.includes("if(!canShowLocalizedPage(status,readyLocale,resolveUiLocale)){"))
  const shell=ui.slice(ui.indexOf("if(!canShowLocalizedPage(status,readyLocale,resolveUiLocale)){"),ui.indexOf('  const o=status.overview||{}',ui.indexOf("if(!canShowLocalizedPage(status,readyLocale,resolveUiLocale)){")))
  assert.ok(shell.includes('onClick:()=>setTab(id)'))
  assert.ok(shell.includes("'aria-busy':!error"))
  assert.ok(!shell.includes("tr('health.healthy')"))
  assert.ok(shell.includes("className:'ka-app'"))
  assert.ok(shell.includes("className:'ka-side'"))
  assert.ok(shell.includes("className:'ka-main'"))
  assert.ok(!shell.includes('await loadStatus'))
})
