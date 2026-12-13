import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {RECORD_SOURCE_GROUPS,recordSourceGroup} from '../ui/records_sync.mjs'
test('six source groups partition all 23 source types; unknowns never become chat',()=>{
  const sources=Object.values(RECORD_SOURCE_GROUPS).flat()
  assert.equal(sources.length,23)
  assert.equal(new Set(sources).size,23)
  assert.equal(recordSourceGroup('bot'),'chat')
  assert.equal(recordSourceGroup('background'),'system')
  assert.equal(recordSourceGroup('form_decision'),'chat')
  assert.deepEqual(Object.keys(RECORD_SOURCE_GROUPS),['chat','system','knowledge','collaboration','automation','unknown'])
  assert.deepEqual(RECORD_SOURCE_GROUPS.chat,['session','bot','guest','side','thread','form_decision','native_decision'])
  assert.equal(recordSourceGroup('decision'),'unknown')
  assert.equal(recordSourceGroup('consolidation'),'knowledge')
  assert.equal(recordSourceGroup('subagent'),'collaboration')
  assert.equal(recordSourceGroup('workflow_author'),'automation')
  assert.equal(recordSourceGroup('new_unverified'),'unknown')
  assert.equal(recordSourceGroup('custom_agent'),'unknown')
})
test('no redundant description beside tabs or duplicate filter chips',()=>{
  const s=readAllUi()
  assert.ok(s.includes("className:'ka-record-tabbar'},h(Tabs"))
  assert.ok(s.includes('value:tab,onChange:setTab})'))
  assert.ok(!s.includes('const contextScope='))
  assert.ok(!s.includes("className:'ka-request-source-totals'"))
  assert.ok(s.includes("sourceGroup(t)===requestSource"))
})
