import { describe, expect, it } from 'vitest'
import { createNextState } from '@reduxjs/toolkit'
import { slotDraftByKey, slotRowByKey } from '../store/slotIndex'
import type { ChatSlot } from '../types'

const row = (key: string, title = key) => ({ key, title }) as unknown as ChatSlot

describe('slotRowByKey', () => {
  it('returns the row Array.prototype.find would return', () => {
    const slots = [row('a'), row('b'), row('c')]
    for (const key of ['a', 'b', 'c', 'missing']) {
      expect(slotRowByKey(slots, key)).toBe(slots.find(s => s.key === key))
    }
  })

  it('keeps the first row when a key repeats, as find does', () => {
    const first = row('dup', 'first')
    const slots = [first, row('dup', 'second')]
    expect(slotRowByKey(slots, 'dup')).toBe(first)
  })

  it('matches an empty key as find does, and no row for a null or undefined key', () => {
    const empty = row('')
    const slots = [row('a'), empty]
    expect(slotRowByKey(slots, '')).toBe(slots.find(s => s.key === ''))
    expect(slotRowByKey(slots, '')).toBe(empty)
    expect(slotRowByKey([row('a')], '')).toBeUndefined()
    expect(slotRowByKey(slots, null)).toBeUndefined()
    expect(slotRowByKey(slots, undefined)).toBeUndefined()
  })

  it('reads a new slots array afresh, so a replaced row is never stale', () => {
    const before = [row('a', 'old')]
    expect(slotRowByKey(before, 'a')?.title).toBe('old')
    const after = [row('a', 'new')]
    expect(slotRowByKey(after, 'a')?.title).toBe('new')
    expect(slotRowByKey(before, 'a')?.title).toBe('old')
  })
})

describe('slotDraftByKey', () => {
  it.each<[string, (slots: ChatSlot[]) => void]>([
    ['as the update got it', () => {}],
    ['with a row added', slots => { slots.push(row('new')) }],
    ['with a row taken out', slots => { slots.shift() }],
    ['in another order', slots => { slots.reverse() }],
  ])('returns the draft find would return in a list %s', (_, change) => {
    createNextState([row('a'), row('b'), row('c')], slots => {
      change(slots)
      for (const key of ['a', 'b', 'c', 'new', 'missing']) expect(slotDraftByKey(slots, key)).toBe(slots.find(s => s.key === key))
    })
  })

  it('indexes no list the update is still building', () => {
    const { slots } = createNextState({ slots: [row('a')] }, state => {
      state.slots = [row('b')]
      expect(slotDraftByKey(state.slots, 'b')?.title).toBe('b')
      state.slots.push(row('c'))
    })
    expect(slotRowByKey(slots, 'c')?.title).toBe('c')
  })

  it('reads no row but the one it returns', () => {
    const read: string[] = []
    const slots = ['a', 'b', 'c'].map(key => Object.defineProperty(row(key), 'key', { enumerable: true, get: () => { read.push(key); return key } }))
    slotRowByKey(slots, 'a') // builds the index, which reads every key
    read.length = 0
    createNextState(slots, draft => {
      slotDraftByKey(draft, 'c')
      slotDraftByKey(draft, 'missing')
      expect(read).toEqual(['c'])
    })
  })
})
