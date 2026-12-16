/**
 * Each test starts with every read-gate place free.
 *
 * The read gate is module state, and a test file runs all its tests in one
 * module graph. A read a test leaves unanswered keeps its place, so without the
 * reset in `integration/setup.ts` the next test's reads would wait behind it and
 * reach fetch after requests the test sends later.
 */
import { describe, expect, it } from 'vitest'
import { READ_GATE_WIDTH, gatedRead } from './readGate'

const neverAnswered = () => new Promise<Response>(() => {})

// Not shuffled: the second test is about what the first one leaves behind.
describe('the read gate between tests', { shuffle: false }, () => {
  it('a test may leave every place held by a read that never answers', () => {
    let started = 0
    for (let i = 0; i <= READ_GATE_WIDTH; i++) {
      void gatedRead('/api/held', null, () => { started += 1; return neverAnswered() })
    }
    expect(started).toBe(READ_GATE_WIDTH)
  })

  it('the next test still sends its first read at once', () => {
    let started = false
    void gatedRead('/api/next', null, () => { started = true; return neverAnswered() })
    expect(started).toBe(true)
  })
})
