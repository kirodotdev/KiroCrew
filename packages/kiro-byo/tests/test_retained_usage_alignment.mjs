import test from 'node:test'
import assert from 'node:assert/strict'
import {formatRecordTimestamp,sharedUsageMetrics,mergeAccountLocalUsage} from '../ui/records_sync.mjs'
test('local snapshot does not touch official quota, billing, or updated timestamp',()=>{
 const a={provider_id:'a',updated_at:100,balances:[{total:'3.89'}],local_usage:{completed_rounds:0}}
 const b={provider_id:'b',quotas:[{remaining_percent:45}]}
 const rows=mergeAccountLocalUsage([a,b],{usage:{a:{completed_rounds:2,input_tokens:18208}},recording_enabled:true,total:{unassigned:{turns:1}}})
 assert.equal(rows[0].local_usage.input_tokens,18208);assert.equal(rows[0].updated_at,100);assert.deepEqual(rows[0].balances,a.balances)
 assert.equal(rows[1].local_usage.completed_rounds,0);assert.equal(rows[1].local_usage.unassigned_turns,1);assert.deepEqual(rows[1].quotas,b.quotas)
})
test('unknown counters remain unknown and the two pages share the same reported values',()=>{
 const s=sharedUsageMetrics({turns:5,input_tokens:99},{input_tokens:20,reasoning_tokens:0,reported_rounds:{reasoning_tokens:1},cache_read_token_share:null})
 assert.equal(s.turns,5);assert.equal(s.input_tokens,20);assert.equal(s.output_tokens,null);assert.equal(s.reasoning_tokens,0);assert.equal(s.reasoning_usage_reported_turns,1)
 assert.equal(formatRecordTimestamp(null,'zh-CN'),'—');assert.ok(formatRecordTimestamp(1765000000,'zh-CN').includes(formatRecordTimestamp(1765000000,'zh-CN',true)))
})
