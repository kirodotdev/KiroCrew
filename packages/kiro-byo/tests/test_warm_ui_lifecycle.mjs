import test from 'node:test';
import assert from 'node:assert/strict';
import {createWarmReads,createActivity,rememberStatus,sessionStatus,recentStatus,clearStatusSnapshot} from '../ui/perf_state.mjs';

test('warm snapshot lives for App module lifetime without storage or expiry blanking',()=>{
  const snapshot={version:'test',partial:false}; rememberStatus(snapshot,1);
  assert.equal(recentStatus(4_000_000),null); assert.equal(sessionStatus(),snapshot);
  clearStatusSnapshot(); assert.equal(sessionStatus(),null);
});
test('warm reads coalesce pending fetch and retain one successful value',async()=>{
  const cache=createWarmReads(['accounts']); let calls=0, finish;
  const first=cache.read('accounts',()=>{calls++; return new Promise(r=>finish=r)});
  const second=cache.read('accounts',()=>{throw Error('duplicate')});
  assert.equal(first,second); await Promise.resolve(); finish({count:1});
  assert.equal((await second).count,1); assert.equal(calls,1);
  assert.equal(cache.fresh('accounts',30000),true);
  assert.deepEqual(cache.value('accounts'),{count:1});
  assert.throws(()=>cache.value('unbounded'),/unknown/);
});
test('write fences late reads and rejected reads can retry',async()=>{
  const cache=createWarmReads(['status']); let finish;
  const old=cache.read('status',()=>new Promise(r=>finish=r)); await Promise.resolve();
  cache.invalidate('status'); await cache.read('status',async()=> 'new');
  finish('old'); await old; assert.equal(cache.value('status'),'new');
  cache.invalidate('status',false); assert.equal(cache.value('status'),'new'); assert.equal(cache.fresh('status',100),false);
  await assert.rejects(cache.read('status',async()=>{throw Error('offline')}));
  await cache.read('status',async()=> 'verified',false);
  assert.equal(cache.value('status'),'new'); assert.equal(cache.stamp('status'),0);
  cache.mark('status',100); assert.equal(cache.fresh('status',30,110),true);
});
test('activity is request-counted, idempotent, and unsubscribes without timers',()=>{
  const activity=createActivity(), counts=[]; const remove=activity.subscribe(n=>counts.push(n));
  const a=activity.begin(), b=activity.begin(); a(); a(); b(); remove(); activity.begin()();
  assert.deepEqual(counts,[0,1,2,1,0]); assert.equal(activity.count(),0);
});
