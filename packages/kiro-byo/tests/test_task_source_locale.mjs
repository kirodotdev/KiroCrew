import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {RECORD_SOURCE_GROUPS} from '../ui/records_sync.mjs'
import {CHAT_DECISION_GROUP_LABELS,taskSourceCopy} from '../ui/task_source_locale.mjs'
test('chat/decision group keeps its bundled label over a stale host locale',()=>{
 const groups=Object.keys(RECORD_SOURCE_GROUPS)
 assert.equal(groups.length,6)
 for(const [locale,label] of Object.entries(CHAT_DECISION_GROUP_LABELS)){
  const actual=JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${locale}.json`,import.meta.url)))
  assert.ok(!Object.keys(actual).some(key=>key.startsWith('task_sources.')))
  assert.equal(actual['records.group.chat'],label)
  assert.equal(taskSourceCopy('records.group.chat',locale),label)
  for(const group of groups)assert.ok(actual[`records.group.${group}`])
  assert.ok(!('records.group.decision' in actual))
  assert.ok(actual['records.source.form_decision'])
 }
})
