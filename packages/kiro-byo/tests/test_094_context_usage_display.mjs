import test from 'node:test';
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const source=readAllUi();
const fn=source.match(/^function directUsageDisplay\(.*$/m)?.[0];
assert.ok(fn);
const display=new Function('ACTIVE_UI_LOCALE',`${fn};return directUsageDisplay;`)('en-US');
test('direct reported peak is not confused with cumulative or child input',()=>{
  assert.deepEqual(display({input_tokens:714491,direct_input_tokens:500000,peak_direct_input_tokens:300000,direct_input_observations:2,direct_usage_rounds:3,child_input_tokens:214491}),{direct:'500,000',peak:'300,000',coverage:'2 / 3',child:'214,491'});
});
test('old rows and missing counters stay unknown, not zero',()=>{
  assert.deepEqual(display({input_tokens:714491}),{direct:'—',peak:'—',coverage:'—',child:'—'});
  assert.deepEqual(display({direct_input_tokens:0,peak_direct_input_tokens:null,direct_input_observations:0,direct_usage_rounds:1,child_input_tokens:null}),{direct:'—',peak:'—',coverage:'0 / 1',child:'—'});
  assert.deepEqual(display({direct_input_observations:3,direct_usage_rounds:1,peak_direct_input_tokens:1}),{direct:'—',peak:'—',coverage:'—',child:'—'});
});
