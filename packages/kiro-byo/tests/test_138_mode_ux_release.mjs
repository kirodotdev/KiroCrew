import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
const source=readAllUi()
const css=readFileSync(new URL('../ui/styles.mjs',import.meta.url),'utf8')
const modesPage=readFileSync(new URL('../ui/modes_page.mjs',import.meta.url),'utf8')

test('current-mode sidebar card moves without altering its content',()=>{
  assert.match(css,/\.ka-side-config\{margin-bottom:10px;/)
  assert.ok(source.includes("className:'ka-side-config-title'"))
  assert.ok(source.includes("className:'ka-side-config-desc'"))
})
test('seven forms have fixed English names and the pack caption is removed',()=>{
  for(const label of ['Sky Type','Multi Type','Power Type','Glitter Type','Miracle Type','Flash Type','Strong Type'])
    assert.ok(source.includes(label),label)
  const view=modesPage
  assert.ok(view.includes('canonicalFormName(pol.id)'))
  assert.ok(!view.includes("h('span',{className:'ka-type-pack'}"))
  assert.ok(view.includes("title:tr('mode.details_title')"))
})
test('host restore scope is explicit and no self-uninstall endpoint is invented',()=>{
  assert.ok(source.includes("tr('integration.restore_scope_note')"))
  assert.ok(source.includes("api('/integration/uninstall'"))
  assert.ok(!source.includes("api('/apps/uninstall'"))
})
