import { describe, expect, it } from 'vitest'

import { CARD_MIN_HEIGHT, KEYBOARD_STEP, STEP_CHAT_MIN_HEIGHT, cardHeightForKey, cardHeightRange, clampCardHeight } from './kasPanelResize'

/** A run view 800 px tall from its tree's top, with a 12 px divider. */
const geometry = { panelBottom: 900, cardTop: 100, separatorHeight: 12 }

describe('kasPanelResize', () => {
  it('keeps the tree at least its minimum and the step chat at least its own', () => {
    // Given: 788 px under the tree's top once the divider is taken out
    // When: the range is read
    // Then: the tree may grow until the step chat keeps its minimum
    expect(cardHeightRange(geometry)).toEqual({ min: CARD_MIN_HEIGHT, max: 788 - STEP_CHAT_MIN_HEIGHT })
    // and a panel too short for both still offers the tree's minimum
    expect(cardHeightRange({ panelBottom: 300, cardTop: 100, separatorHeight: 12 })).toEqual({ min: CARD_MIN_HEIGHT, max: CARD_MIN_HEIGHT })
  })

  it('holds a dragged height inside the range, whatever was asked', () => {
    // Given: heights below, inside and above the range, and one that is no number
    // When: each is clamped
    // Then: each lands inside it, the stray value on the minimum
    expect(clampCardHeight(10, geometry)).toBe(CARD_MIN_HEIGHT)
    expect(clampCardHeight(300, geometry)).toBe(300)
    expect(clampCardHeight(5000, geometry)).toBe(788 - STEP_CHAT_MIN_HEIGHT)
    expect(clampCardHeight(Number.NaN, geometry)).toBe(CARD_MIN_HEIGHT)
    // and clamping twice is clamping once
    expect(clampCardHeight(clampCardHeight(5000, geometry), geometry)).toBe(clampCardHeight(5000, geometry))
  })

  it('moves a step per arrow key, to the ends on Home and End, and ignores other keys', () => {
    // Given: a tree 300 px tall
    // When: each key is read
    // Then: the arrows move it a step, Home and End to the range's ends, anything else nowhere
    expect(cardHeightForKey('ArrowDown', 300, geometry)).toBe(300 + KEYBOARD_STEP)
    expect(cardHeightForKey('ArrowUp', 300, geometry)).toBe(300 - KEYBOARD_STEP)
    expect(cardHeightForKey('Home', 300, geometry)).toBe(CARD_MIN_HEIGHT)
    expect(cardHeightForKey('End', 300, geometry)).toBe(788 - STEP_CHAT_MIN_HEIGHT)
    expect(cardHeightForKey('a', 300, geometry)).toBeNull()
  })
})
