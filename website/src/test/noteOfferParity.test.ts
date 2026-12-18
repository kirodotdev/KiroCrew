/** `followUpNotes` offers the note chip the gateway takes (`note_offer_is_current`): both
 *  suites read one table whose labels are derived from the gateway's own functions. */
import { describe, it, expect } from 'vitest'
import parity from '../../../test/fixtures/note_offer_parity.json'
import type { ChatMessage } from '../types'
import { deriveFollowUpOptions } from '../app-sdk/protocol/options'

type ParityCase = { name: string; rows: unknown[]; wire?: unknown[]; label: string; chipHidden?: string }
const cases = (parity as unknown as { cases: ParityCase[] }).cases

describe('the shared note-offer table (test/fixtures/note_offer_parity.json)', () => {
  for (const c of cases) {
    it(`offers the label the gateway takes: ${c.name}`, () => {
      const notes = deriveFollowUpOptions((c.wire ?? c.rows) as ChatMessage[], false).followUpNotes
      expect(notes).toEqual(c.label && !c.chipHidden ? [c.label] : [])
    })

    it(`reads the slot's own rows without throwing: ${c.name}`, () => {
      expect(() => deriveFollowUpOptions(c.rows as ChatMessage[], false)).not.toThrow()
    })
  }

  it('skips an entry that is not a row, as the gateway does', () => {
    const reply = { role: 'assistant', content: 'Body.\n<!-- option-action:note=Wait -->' }
    const rows = [reply, null, 'x'] as unknown as ChatMessage[]
    expect(deriveFollowUpOptions(rows, false).followUpNotes).toEqual(['Wait'])
  })
})
