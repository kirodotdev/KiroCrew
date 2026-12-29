import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { i18next } from './index'
import './all'
import { i18nT } from './t'


let n = 0
let KEY = ''
beforeEach(() => { n += 1; KEY = `test.i18nTCache.k${n}` })
afterEach(async () => {
  if (i18next.language !== 'en') await i18next.changeLanguage('en')
})

describe('i18nT plain-call cache', () => {
  it('returns the same string on repeat calls without re-reading i18next', () => {
    i18next.addResource('en', 'translation', KEY, 'first')
    expect(i18nT(KEY)).toBe('first')
    // A silent write changes the catalog without an event, so a second call
    // that still reads 'first' proves the answer came from the cache.
    i18next.addResource('en', 'translation', KEY, 'silently changed', { silent: true })
    expect(i18nT(KEY)).toBe('first')
  })

  it('drops the cache when a catalog is added after first use', () => {
    i18next.addResource('en', 'translation', KEY, 'before')
    expect(i18nT(KEY)).toBe('before')
    i18next.addResourceBundle('en', 'translation', { test: { i18nTCache: { [`k${n}`]: 'after' } } }, true, true)
    expect(i18nT(KEY)).toBe('after')
  })

  it('answers in the new language after a switch', async () => {
    i18next.addResource('en', 'translation', KEY, 'hello')
    expect(i18nT(KEY)).toBe('hello')
    i18next.addResourceBundle('fr', 'translation', { test: { i18nTCache: { [`k${n}`]: 'bonjour' } } }, true, true)
    await i18next.changeLanguage('fr')
    expect(i18nT(KEY)).toBe('bonjour')
    await i18next.changeLanguage('en')
    expect(i18nT(KEY)).toBe('hello')
  })

  it('keys a call with vars by its values', () => {
    i18next.addResource('en', 'translation', KEY, 'n={{n}}')
    expect(i18nT(KEY, { n: 1 })).toBe('n=1')
    expect(i18nT(KEY, { n: 2 })).toBe('n=2')
    expect(i18nT(KEY, { n: '1' })).toBe('n=1')
    expect(i18nT(KEY, { n: true })).toBe('n=true')
  })

  it('caches a call whose values are plain', () => {
    i18next.addResource('en', 'translation', KEY, 'a={{label}}')
    expect(i18nT(KEY, { label: 'x.ts' })).toBe('a=x.ts')
    i18next.addResource('en', 'translation', KEY, 'b={{label}}', { silent: true })
    expect(i18nT(KEY, { label: 'x.ts' })).toBe('a=x.ts')
    expect(i18nT(KEY, { label: 'y.ts' })).toBe('b=y.ts')
  })

  it('keeps a value apart from one that spells another set of values', () => {
    i18next.addResource('en', 'translation', KEY, '{{a}}|{{b}}')
    expect(i18nT(KEY, { a: 'x","b":"y' })).toBe('x","b":"y|{{b}}')
    expect(i18nT(KEY, { a: 'x', b: 'y' })).toBe('x|y')
  })

  it('follows plurals and a language switch for a call with vars', async () => {
    i18next.addResourceBundle('en', 'translation', { test: { i18nTCache: { [`k${n}_one`]: 'one item', [`k${n}_other`]: '{{count}} items' } } }, true, true)
    expect(i18nT(KEY, { count: 1 })).toBe('one item')
    expect(i18nT(KEY, { count: 3 })).toBe('3 items')
    i18next.addResourceBundle('fr', 'translation', { test: { i18nTCache: { [`k${n}_one`]: 'un', [`k${n}_other`]: '{{count}} éléments' } } }, true, true)
    await i18next.changeLanguage('fr')
    expect(i18nT(KEY, { count: 3 })).toBe('3 éléments')
  })

  it('never caches a call with a value it cannot key', () => {
    i18next.addResource('en', 'translation', KEY, 'v={{v}}')
    const value = { toString: () => 'obj' }
    i18nT(KEY, { v: value })
    i18next.addResource('en', 'translation', KEY, 'w={{v}}', { silent: true })
    expect(i18nT(KEY, { v: value })).toMatch(/^w=/)
  })
})
