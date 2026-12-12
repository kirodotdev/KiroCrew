import { describe, expect, it } from 'vitest'
import { supportsImage } from '../providers/modelRegistry'

describe('modelRegistry image-input capability', () => {
  it('marks Ergo as text-only and leaves unregistered models unknown', () => {
    expect(supportsImage('amazon-ergo')).toBe(false)
    expect(supportsImage('claude-opus-4.7')).toBeNull()
    expect(supportsImage('some-future-model')).toBeNull()
  })
})