import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {CSS} from '../ui/styles.mjs'

const index=readFileSync(new URL('../ui/index.mjs',import.meta.url),'utf8')

test('UI styles are a separate ESM dependency without deleting host theme rules',()=>{
  assert.ok(index.includes("import {CSS} from './styles.mjs'"))
  assert.ok(index.includes("el.textContent=css"))
  assert.ok(!index.includes('const CSS=`'))
  assert.ok(CSS.length>100_000)
  for(const rule of [
    '.ka-root{', '.ka-root[data-ka-scheme="dark"]',
    '.ka-record-page .ka-panel.fill>.ka-panel-body',
    '.ka-type-card.on::before',
    '.ka-root :is(button,input,textarea,select,summary,option)',
  ])assert.ok(CSS.includes(rule),rule)
})

test('retired research routes are absent and runtime preview remains',()=>{
  assert.ok(!index.includes("from './rsi_endpoints"))
  assert.ok(!index.includes("api('/rsi/insights')"))
  assert.ok(index.includes("api('/status/preview')"))
})
