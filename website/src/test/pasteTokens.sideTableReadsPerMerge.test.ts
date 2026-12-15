import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mergePreservedPastes, saveStoredPaste, STORE_KEY, type PasteBlock } from '../utils/pasteTokens'

// A history merge (turn-end refresh, chat switch, older page) looks up every
// user row in the sent-paste side table. The table is one localStorage blob of
// up to STORE_MAX_BYTES, parsed whole on each read, so the merge must read it
// once, not once per user row.

type Row = { role: string; content: string; meta?: Record<string, unknown> }

const paste = (n: number): PasteBlock => ({ id: `p-${n}`, seq: 1, lines: 3, content: `one ${n}\ntwo\nthree` })

function rowsWithOptionalPaste(users: number, pastedRow?: number): Row[] {
  const out: Row[] = []
  for (let i = 0; i < users; i++) {
    let content = `question ${i}`
    if (i === pastedRow) {
      const b = paste(i)
      content = `pasted ${i}\n${b.content}`
      saveStoredPaste(content, `pasted ${i}\n[ Paste #1 · 3 lines ]`, [b], undefined, `send-${i}`)
    }
    out.push({ role: 'user', content, meta: { sendId: `send-${i}`, mid: `u-${i}` } })
    out.push({ role: 'assistant', content: `answer ${i}`, meta: { mid: `a-${i}` } })
  }
  return out
}

describe('one side-table read per history merge', () => {
  let reads = 0
  beforeEach(() => {
    localStorage.clear()
    for (let i = 0; i < 10; i++) {
      const b = paste(1000 + i)
      saveStoredPaste(`elsewhere ${i}\n${b.content}`, `elsewhere ${i}\n[ Paste #1 · 3 lines ]`, [b], undefined, `x-${i}`)
    }
    const real = Storage.prototype.getItem
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function (this: Storage, key: string) {
      if (key === STORE_KEY) reads++
      return real.call(this, key)
    })
  })
  afterEach(() => { vi.restoreAllMocks() })

  it.each([20, 150])('reads the table once for %i user rows with no paste among them', users => {
    const incoming = rowsWithOptionalPaste(users)
    reads = 0
    expect(mergePreservedPastes([], incoming)).toBe(incoming)
    expect(reads).toBeLessThanOrEqual(1)
  })

  it.each([20, 150])('reads the table once for %i user rows and still collapses the pasted one', users => {
    const incoming = rowsWithOptionalPaste(users, users - 1)
    reads = 0
    const out = mergePreservedPastes([], incoming)
    expect(out.find(m => m.meta?.sendId === `send-${users - 1}`)?.content).toBe(`pasted ${users - 1}\n[ Paste #1 · 3 lines ]`)
    expect(reads).toBeLessThanOrEqual(1)
  })

  it('sees a paste saved after an earlier merge', () => {
    const first = rowsWithOptionalPaste(3)
    mergePreservedPastes([], first)
    const later = rowsWithOptionalPaste(4, 3)
    expect(mergePreservedPastes([], later).find(m => m.meta?.sendId === 'send-3')?.content).toBe('pasted 3\n[ Paste #1 · 3 lines ]')
  })
})
