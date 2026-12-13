// Mode usage must prefer observed provider-round records, not substitute a turn.
import assert from 'node:assert/strict'
import {readAllUi} from './_ui_sources.mjs'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
const src=readAllUi()

test('Modes prefer actual provider calls and show missing call evidence explicitly',()=>{
  assert.match(src,/const providerCalls=usage\.provider_calls\|\|\{\}/)
  assert.match(src,/const hasActualCalls=Number\(providerCalls\.calls\|\|0\)>0/)
  assert.match(src,/const displayedModels=hasActualCalls\?\(providerCalls\.models\|\|\[\]\):usageModels/)
  assert.match(src,/const recentCalls=hasActualCalls\?\(providerCalls\.recent_calls\|\|\[\]\)/)
  assert.match(src,/mode\.calls_unavailable/)
  assert.match(src,/mode\.actual_calls/)
  assert.match(src,/displayCount==null\?'—'/)
})
