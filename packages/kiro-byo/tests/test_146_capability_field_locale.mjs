import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { CAPABILITY_FIELD_LABELS, capabilityFieldCopy } from '../ui/capability_field_locale.mjs'

const source = readAllUi()
const css = readFileSync(new URL('../ui/styles.mjs', import.meta.url), 'utf8')
const languages = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko']
const expectedKeys = ['task_types', 'input_modalities', 'output_modalities',
  'tool_use', 'reasoning_supported', 'reasoning_can_disable',
  'effort_supported_levels', 'effort_requires_thinking', 'context_window',
  'max_output_tokens'].map(k => 'adaptive.field.' + k)

test('capability drawer labels are localized even with missing/stale dictionaries', () => {
  for (const locale of languages) {
    const bundle = JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${locale}.json`,import.meta.url),'utf8'))
    assert.deepEqual(Object.keys(CAPABILITY_FIELD_LABELS[locale]).sort(), expectedKeys.slice().sort())
    for (const key of expectedKeys) {
      const expected = bundle[key]
      assert.ok(expected && !expected.includes('adaptive.field.'), `${locale}: ${key}`)
      assert.equal(capabilityFieldCopy(key,locale,{}),expected)
      assert.equal(capabilityFieldCopy(key,locale,{[key]:key}),expected)
      assert.equal(capabilityFieldCopy(key,locale,{[key]:'  '}),expected)
      assert.equal(capabilityFieldCopy(key,locale,{[key]:'Custom label'}),'Custom label')
    }
  }
  const target = 'adaptive.field.effort_requires_thinking'
  assert.equal(capabilityFieldCopy(target,'unknown',{}),CAPABILITY_FIELD_LABELS.en[target])
  assert.equal(capabilityFieldCopy('adaptive.field.new_optional','zh-CN',{}), 'adaptive.field.new_optional')
})

test('all capability labels and their input accessibility labels use the same fallback', () => {
  assert.match(source,/import \{capabilityFieldCopy\} from '\.\/capability_field_locale\.mjs'/)
  assert.match(source,/key\.startsWith\('adaptive\.field\.'\)/)
  assert.match(source,/capabilityFieldCopy\(key,ACTIVE_UI_LOCALE,ACTIVE_MESSAGES,EN_MESSAGES\)/)
  assert.match(css,/grid-template-columns:minmax\(0,1fr\) minmax\(0,1fr\)/)
  assert.match(css,/ka-cap-field-name\{min-width:0;overflow-wrap:anywhere/)
})

test('capability drawer omits the redundant reasoning boundary note but retains reasoning fields', () => {
  const drawer = source.slice(source.indexOf('function ModelCapabilityEditor('),source.indexOf('function ModelsPage('))
  assert.ok(!drawer.includes("tr('adaptive.reasoning_boundary')"))
  for (const field of ['reasoning_supported','reasoning_can_disable','effort_supported_levels','effort_requires_thinking']) {
    assert.ok(drawer.includes(`fieldRow(fields.find(x=>x[0]==='${field}'))`),field)
  }
})
