/**
 * `allocateComposerSpots`: which calling apps hold the two composer boxes.
 */
import { describe, expect, it } from 'vitest'
import { MAX_COMPOSER_SPOTS, allocateComposerSpots } from './composerSpots'

describe('allocateComposerSpots', () => {
  it('caps the boxes at two, the session controls cap', () => {
    expect(MAX_COMPOSER_SPOTS).toBe(2)
    expect(allocateComposerSpots(['a', 'b', 'c'], [])).toEqual(['a', 'b'])
  })

  it('gives the boxes to the callers in arrival order', () => {
    expect(allocateComposerSpots(['beta', 'alpha', 'zed'], [])).toEqual(['beta', 'alpha'])
  })

  it('keeps a holder in its box when a later app arrives', () => {
    expect(allocateComposerSpots(['beta', 'gamma', 'aardvark'], ['beta', 'gamma'])).toEqual(['beta', 'gamma'])
  })

  it('gives a box a holder left to the earliest caller without one', () => {
    expect(allocateComposerSpots(['gamma', 'aardvark', 'zed'], ['beta', 'gamma'])).toEqual(['gamma', 'aardvark'])
  })
})
