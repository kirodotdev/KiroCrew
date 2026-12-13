import {test} from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {UTILITY_COPY,utilityCopy} from '../ui/utility_purpose_locale.mjs'
test('all utility purposes localize even when host dictionary is stale',()=>{
  for(const [locale,messages] of Object.entries(UTILITY_COPY)){
    const actual=JSON.parse(readFileSync(new URL(`../src/kiro_byo/locales/${locale}.json`,import.meta.url)))
    assert.equal(Object.keys(messages).length,39)
    for(const [key,value] of Object.entries(messages)){
      assert.equal(actual[key],value)
      assert.equal(utilityCopy(key.slice('records.utility.'.length),locale,{}),value)
      assert.equal(utilityCopy(key.slice('records.utility.'.length),locale,{[key]:key}),value)
    }
    assert.equal(utilityCopy('untrusted arbitrary text',locale,{}),'')
  }
})
