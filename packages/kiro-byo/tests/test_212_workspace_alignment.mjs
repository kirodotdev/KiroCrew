import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {WORKSPACE_COPY,workspaceCopy} from '../ui/ux_locale_fallback.mjs'
import {WORKSPACE_CSS} from '../ui/workspace.mjs'
const ui=readAllUi()
test('workspace labels and concise mode copy are bundled for all supported languages',()=>{
  for(const loc of ['zh-CN','zh-TW','en','ja','ko']){
    const dict=JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${loc}.json`,import.meta.url),'utf8'))
    for(const key of Object.keys(WORKSPACE_COPY.en)){
      assert.equal(workspaceCopy(key,loc),dict[key]);assert.notEqual(dict[key],key)
      if(key.endsWith('sidebar_description')) assert.ok(dict[key].length>=40 && dict[key].length<160)
      if(key.endsWith('sidebar_description_compact')) assert.ok(dict[key].length<85)
    }
  }
  assert.match(ui,/workspaceCopy\(key,ACTIVE_UI_LOCALE\)/)
  assert.ok(ui.includes('sidebar_description`'))
  assert.match(WORKSPACE_CSS,/ka-side-config-desc\{[^}]*flex:0 0 auto;[^}]*overflow:visible/)
  assert.doesNotMatch(WORKSPACE_CSS,/ka-side-config-desc\{[^}]*overflow-y:auto/)
})

test('a previously mounted style node is refreshed rather than retaining stale styles',()=>{
  const code=ui.slice(ui.indexOf('function injectStyles()'),ui.indexOf('\ninjectStyles()'))
  const node={textContent:'old stylesheet'}
  let appendCount=0
  const doc={getElementById:()=>node,createElement:()=>({}),head:{appendChild(){appendCount++}}}
  const run=new Function('document','CSS','WORKSPACE_CSS',code+';injectStyles()')
  run(doc,'new base','new workspace')
  assert.equal(node.textContent,'new basenew workspace')
  assert.equal(appendCount,0)
})

test('desktop sidebar navigation stretches across the entire rail, not its label width',()=>{
  assert.match(WORKSPACE_CSS,/\.ka-root \.ka-side-navwrap\{[^}]*align-self:stretch;align-items:stretch;width:100%/)
  assert.match(WORKSPACE_CSS,/\.ka-root \.ka-side-navwrap \.ka-nav\{display:grid;grid-template-columns:minmax\(0,1fr\);[^}]*justify-items:stretch;width:100%/)
  assert.match(WORKSPACE_CSS,/\.ka-root \.ka-side-navwrap \.ka-navbtn\{justify-self:stretch;width:100%;max-width:none/)
})
