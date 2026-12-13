import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {MODE_DETAILS_TITLES,modeDetailsTitle} from '../ui/mode_detail_locale.mjs'

const source = readAllUi()
const page = readFileSync(new URL('../ui/modes_page.mjs',import.meta.url),'utf8')
const dictionaries = Object.keys(MODE_DETAILS_TITLES)

test('mode detail title always has a translated result with stale or missing dictionary',()=>{
  assert.deepEqual(dictionaries,['zh-CN','zh-TW','en','ja','ko'])
  for(const locale of dictionaries){
    const title=modeDetailsTitle(locale,{})
    assert.ok(title && title !== 'mode.details_title',locale)
    const bundled = JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${locale}.json`,import.meta.url),'utf8'))
    assert.equal(title,bundled['mode.details_title'],`bundled locale mismatch: ${locale}`)
    assert.equal(modeDetailsTitle(locale,{'mode.details_title':'mode.details_title'}),title)
    assert.equal(modeDetailsTitle(locale,{'mode.details_title':' ' }),title)
    assert.equal(modeDetailsTitle(locale,{'mode.details_title':'Translated label'}),'Translated label')
  }
  assert.equal(modeDetailsTitle('unexpected',{}),'Form details')
})

test('ModesPage uses the locale fallback and does not draw Current badges',()=>{
  assert.ok(source.includes("import {modeDetailsTitle} from './mode_detail_locale.mjs'"))
  assert.ok(source.includes("key==='mode.details_title'"))
  assert.ok(page.includes("title:tr('mode.details_title')"))
  assert.ok(!page.includes("tr('mode.current')"))
  assert.ok(!page.includes("ka-type-card-top"))
  assert.ok(!source.includes('.ka-type-current{'))
  assert.match(page,/className:`ka-type-card \$\{chosen\?'on':''\}`/)
  assert.ok(page.includes("'aria-pressed':chosen"))
})
