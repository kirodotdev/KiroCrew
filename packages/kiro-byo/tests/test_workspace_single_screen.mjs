import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { WORKSPACE_CSS } from '../ui/workspace.mjs'
const ui=readAllUi()
const models=ui.slice(ui.indexOf('function ModelsPage('),ui.indexOf('function ModesPage('))
test('single-screen layout is integrated into the real App and uses host theme tokens',()=>{
  assert.match(ui,/const css=CSS\+WORKSPACE_CSS;[\s\S]*?if\(el\.textContent!==css\)el\.textContent=css/)
  assert.match(ui,/'data-ka-page':tab/)
  assert.match(ui,/'aria-current':tab===id\?'page':undefined/)
  assert.match(WORKSPACE_CSS,/container-name:byo-workspace;container-type:size/)
  assert.match(WORKSPACE_CSS,/@container byo-workspace \(min-width:920px\)/)
  assert.match(WORKSPACE_CSS,/\.ka-root \.ka-content>\.ka-page\{height:100%;min-height:0;overflow:hidden\}/)
  assert.match(WORKSPACE_CSS,/@container byo-workspace \(max-height:580px\)/)
  assert.match(WORKSPACE_CSS,/var\(--ka-surface\)/)
  assert.doesNotMatch(WORKSPACE_CSS,/#[0-9a-fA-F]{3,8}\b/)
})
test('model catalogue selects a visible row and mounts the real permanent guarded editor',()=>{
  assert.match(models,/const activeRow=rows\.find\(.*\)\|\|rows\[0\]/)
  assert.match(models,/embedded:true,leaveGuard/)
  assert.match(models,/className:'ka-model-detail-column'/)
  assert.match(models,/leaveDetail\(\(\)=>setEditing/)
  assert.match(models,/else leaveDetail\(\(\)=>setQuery\(value\)\)/)
  assert.match(models,/else leaveDetail\(\(\)=>setProviderId\(value\)\)/)
  assert.match(WORKSPACE_CSS,/\.ka-model-workspace\{[^}]*grid-template-columns:var\(--ka-model-columns\)/)
  assert.match(ui,/if\(embedded\)return \/\/ Never trap Tab or Escape/)
  assert.match(ui,/if\(pendingLeave\|\|isTextComposing\(event\)\)return/)
  assert.match(ui,/if\(e\.key==='Escape'&&open\)\{e\.preventDefault\(\);e\.stopPropagation\(\)/)
})
test('overlay windows are bounded to the BYO region and reduced motion is respected',()=>{
  assert.match(WORKSPACE_CSS,/:is\(\.ka-modal-backdrop,\.ka-cap-overlay,\.ka-record-drawer-backdrop\)\{position:absolute;inset:0\}/)
  assert.match(WORKSPACE_CSS,/\.ka-modal-body\{min-height:0;overflow:auto/)
  assert.match(WORKSPACE_CSS,/@media\(prefers-reduced-motion:reduce\)/)
})
