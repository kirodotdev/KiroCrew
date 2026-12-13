import test from 'node:test';
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
const source=readAllUi();
const functionSource=source.match(/^function reportedNumber\(.*$/m)?.[0];
assert.ok(functionSource);
const reportedNumber=new Function('ACTIVE_UI_LOCALE',`${functionSource};return reportedNumber;`)('en-US');
test('cancelled zero usage is unknown without destroying observed nonzero usage',()=>{
  assert.equal(reportedNumber({outcome:'cancelled',input_tokens:0},'input_tokens'),'—');
  assert.equal(reportedNumber({outcome:'cancelled',output_tokens:0},'output_tokens'),'—');
  assert.equal(reportedNumber({outcome:'cancelled',output_tokens:17},'output_tokens'),'17');
  assert.equal(reportedNumber({outcome:'success',input_tokens:0},'input_tokens'),'—');
  assert.equal(reportedNumber({outcome:'error',input_tokens:0},'input_tokens'),'—');
  assert.equal(reportedNumber({outcome:'success',input_tokens:0,input_tokens_reported:true},'input_tokens'),'0');
  assert.equal(reportedNumber({outcome:'cancelled',reasoning_tokens:0,reasoning_usage_reported:true},'reasoning_tokens','reasoning_usage_reported'),'0');
});
