import { describe, it, expect } from 'vitest'
import { extractSteeringAcks } from '../app-sdk/protocol'

// extractSteeringAcks pulls kiro-cli's `[STEERING steer-<hex>: <summary>]`
// acknowledgment markers out of assistant prose so the raw tag never renders;
// the caller shows a chip per returned summary instead.
describe('extractSteeringAcks', () => {
  it('strips a single marker and returns its summary', () => {
    const input = 'Stopping early.\n\n[STEERING steer-abc123: Stopped at phase 4 as requested.]'
    const { cleaned, acks } = extractSteeringAcks(input)
    expect(acks).toEqual(['Stopped at phase 4 as requested.'])
    expect(cleaned).toBe('Stopping early.')
    expect(cleaned).not.toContain('[STEERING')
  })

  it('extracts multiple markers in order', () => {
    const input = 'a [STEERING steer-1: first] b [STEERING steer-2: second] c'
    const { cleaned, acks } = extractSteeringAcks(input)
    expect(acks).toEqual(['first', 'second'])
    expect(cleaned).not.toContain('STEERING')
    expect(cleaned).toContain('a')
    expect(cleaned).toContain('c')
  })

  it('returns prose unchanged (trimmed) when there is no marker', () => {
    const input = 'Just a normal reply with no steering.'
    const { cleaned, acks } = extractSteeringAcks(input)
    expect(acks).toEqual([])
    expect(cleaned).toBe('Just a normal reply with no steering.')
  })

  it('collapses the blank gap the removed marker leaves behind', () => {
    const input = 'line one\n\n[STEERING steer-deadbeef: did the thing]\n\n'
    const { cleaned } = extractSteeringAcks(input)
    expect(cleaned).toBe('line one')
    expect(cleaned).not.toMatch(/\n{3,}/)
  })

  it('ignores a marker with an empty summary (no ack pushed)', () => {
    const input = 'text [STEERING steer-x: ] more'
    const { acks } = extractSteeringAcks(input)
    expect(acks).toEqual([])
  })

  it('keeps a markdown link inside the summary, so none of it leaks into the prose', () => {
    const input = 'Done. [STEERING steer-ab12: opened [PR #7](https://github.com/o/r/pull/7) for it]'
    const { cleaned, acks } = extractSteeringAcks(input)
    expect(acks).toEqual(['opened [PR #7](https://github.com/o/r/pull/7) for it'])
    expect(cleaned).toBe('Done.')
  })

  it('still ends a summary at the first "]" when its brackets never balance', () => {
    const input = 'a [STEERING steer-1: typed [ by mistake] b'
    const { cleaned, acks } = extractSteeringAcks(input)
    expect(acks).toEqual(['typed [ by mistake'])
    expect(cleaned).toBe('a  b')
  })

  it('leaves an unclosed marker as prose', () => {
    const input = 'a [STEERING steer-1: still streaming'
    expect(extractSteeringAcks(input)).toEqual({ cleaned: input, acks: [] })
  })

  it('matches the real kiro-cli marker shape', () => {
    const input =
      '[STEERING steer-fc22b5295fd641fbaa2bc669cdee1249: Stopped executing remaining commands (phases 5 and 6) and provided a summary of the 4 completed phases as requested.]'
    const { cleaned, acks } = extractSteeringAcks(input)
    expect(acks).toHaveLength(1)
    expect(acks[0]).toContain('Stopped executing remaining commands')
    expect(cleaned).toBe('')
  })

  it('returns a reply with no marker as written, blank lines inside a code block included', () => {
    const input = 'Here:\n\n```py\ndef a():\n    pass\n\n\ndef b():\n    pass\n```\n\nDone.'
    expect(extractSteeringAcks(input)).toEqual({ cleaned: input, acks: [] })
  })

  it('collapses only the seam of a removed marker and keeps a code block after it intact', () => {
    const input = 'Before\n\n[STEERING steer-ab12: switched plan]\n\n```py\nx = 1\n\n\ny = 2\n```'
    const { cleaned, acks } = extractSteeringAcks(input)
    expect(acks).toEqual(['switched plan'])
    expect(cleaned).toBe('Before\n\n```py\nx = 1\n\n\ny = 2\n```')
  })

  it('looks for the closing bracket once for a run of rejected heads', () => {
    const input = '[STEERING'.repeat(2000) + ']'
    const indexOf = String.prototype.indexOf
    let scans = 0
    String.prototype.indexOf = function (this: string, search: string, from?: number) {
      if (this === input && search === ']') scans++
      return indexOf.call(this, search, from)
    }
    try {
      expect(extractSteeringAcks(input)).toEqual({ cleaned: input, acks: [] })
    } finally {
      String.prototype.indexOf = indexOf
    }
    expect(scans).toBe(1)
  })
})
