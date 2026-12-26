import { describe, expect, it } from 'vitest'
import { friendlyErrText } from './apiError'

describe('friendlyErrText', () => {
  it('skips a blank or non-string field and reads the next one', () => {
    expect(friendlyErrText(500, '{"error":"","message":"boom"}')).toBe('boom')
    expect(friendlyErrText(500, '{"error":{"message":"x"},"detail":"boom"}')).toBe('boom')
    expect(friendlyErrText(500, '{"error":"  ","detail":"boom"}')).toBe('boom')
  })
})
