import { describe, it, expect } from 'vitest'
import {
  isMemoryWait,
  isNeverStarted,
  neverStartedKind,
  parseSubagentQueuedReason,
  queuedWaitText,
} from '../pages/chat/subagentQueuedReason'

/** The gate's `MEMORY_CAUSE_LANE_SHARE`: the per-lane memory share holds the
 *  start, and no memory reading was taken for it. */
const LANE_SHARE = 'lane_share'

describe('queued wait the per-lane memory share holds', () => {
  it('keeps the share cause on a low-memory label', () => {
    const r = parseSubagentQueuedReason({ slot: 's', queued: 1, reason: 'low_memory', cause: LANE_SHARE })
    expect(r).toEqual({ reason: 'low_memory', cause: LANE_SHARE })
  })

  it('names its turn, never a memory shortage, for each wait-bound tail', () => {
    const cases: Array<[number | undefined, RegExp]> = [
      [undefined, /already runs its share$/],
      [0, /they wait with no time limit$/],
      [1800, /they never start if it stays held for 30\sminutes$/],
    ]
    for (const [max_wait_secs, tail] of cases) {
      const reason = parseSubagentQueuedReason({
        slot: 's',
        queued: 1,
        reason: 'low_memory',
        cause: LANE_SHARE,
        ...(max_wait_secs === undefined ? {} : { max_wait_secs }),
      })
      const text = queuedWaitText(reason)
      expect(text).toContain('waiting for their turn')
      expect(text).toMatch(tail)
      expect(text).not.toMatch(/memory/)
    }
  })

  it('stays a wait of the memory gate, not the concurrency queue', () => {
    expect(isMemoryWait(parseSubagentQueuedReason({ slot: 's', queued: 1, reason: 'low_memory', cause: LANE_SHARE })))
      .toBe(true)
  })

  it('leaves a measured low-memory wait on its figures', () => {
    const text = queuedWaitText(parseSubagentQueuedReason({
      slot: 's', queued: 1, reason: 'low_memory', available_gb: 1, required_gb: 4,
    }))
    expect(text).toContain('free now')
    expect(text).not.toContain('their turn')
  })
})

describe('a run the per-lane memory share held past the bound', () => {
  const SHARE = 'never started: waiting for its turn (subagents in another lane kept waiting to start and this lane already ran its share); retry once a running agent finishes'
  const LOW_MEMORY = 'never started: waiting for memory (not enough memory freed up in time); retry once memory frees up'
  const PRESSURE = 'never started: waiting for memory (macOS memory pressure did not ease in time); retry once it eases or a running agent finishes'

  it('never started, for its own reason', () => {
    expect(isNeverStarted(SHARE)).toBe(true)
    expect(neverStartedKind(SHARE)).toBe('lane_share')
    expect(neverStartedKind(LOW_MEMORY)).toBe('low_memory')
    expect(neverStartedKind(PRESSURE)).toBe('memory_pressure')
    expect(neverStartedKind('boom')).toBeNull()
  })
})
