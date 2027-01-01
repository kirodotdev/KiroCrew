import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../types'
import { isHiddenReplyAt } from '../app-sdk/turnPolicyBlock'
import { replyTurnStats } from '../pages/chat/replyFooter'

/** The frontend half of the hidden-reply pin: the backend's `is_hidden_reply_at`
 *  (`src/kiro_crew/dashboard/hidden_reply.py`, tested by
 *  `test/test_hidden_reply_twin.py`) reads the SAME file. Regenerate's server scan
 *  asks the backend twin, so a row the two judge differently is a Regenerate that
 *  targets a row other than the one the button sits on. */
describe('hidden-reply twins agree (shared fixture)', () => {
  const FIXTURE = path.resolve(__dirname, '../../../test/fixtures/hidden_reply_rows.json')
  type Row = { role: string; content: string; meta?: Record<string, unknown>; variants?: { content: string }[] }
  type Case = { name: string; rows: Row[]; hidden: boolean[]; stats?: (number | null)[] }
  const cases: Case[] = JSON.parse(readFileSync(FIXTURE, 'utf8')).cases
  const toRows = (c: Case): ChatMessage[] =>
    c.rows.map(r => ({ ...r, cls: '', ts: '2026-11-21T06:00:00Z' }) as ChatMessage)
  it('has enough cases to mean something', () => {
    expect(cases.length).toBeGreaterThanOrEqual(25)
    expect(new Set(cases.map(c => c.hidden[c.hidden.length - 1]))).toEqual(new Set([true, false]))
    expect(cases.filter(c => c.stats).length).toBeGreaterThanOrEqual(10)
  })
  for (const c of cases) {
    it(c.name, () => {
      const rows = toRows(c)
      expect(rows.map((m, i) => isHiddenReplyAt(m, rows, i))).toEqual(c.hidden)
    })
  }
  // The stats the dashboard draws under each row, named by the row that carries them,
  // against the backend's `reply_turn_stats` (the Regenerate swap keeps them with the
  // reply it keeps).
  for (const c of cases.filter(c => c.stats)) {
    it(`${c.name} (stats)`, () => {
      const rows = toRows(c)
      const carrier = (stats: unknown) =>
        stats === undefined ? null : rows.findIndex(r => r.meta?.turn_stats === stats)
      expect(rows.map((m, i) => carrier(replyTurnStats(m, rows, i)))).toEqual(c.stats)
    })
  }
})
