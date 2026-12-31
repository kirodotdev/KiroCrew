/**
 * Tests for sidePanelFillWidth and the panel's resting width.
 *
 * On a desktop window the panel never fills the chat: it gives way to the chat down to its own
 * minimum, and below that the work container shows one view at a time (`workLayout.ts`). Only a
 * phone fills. The resting width is 40% of the work container, kept between 320 and 560, and the
 * chat keeps at least 480.
 */
import { describe, it, expect } from 'vitest'
import { SIDE_PANEL_MIN_W, sidePanelDefaultWidth, sidePanelFillWidth, sidePanelEffectiveWidth } from '../pages/chat/SidePanel'
import { paneCeiling } from '../pages/chat/workLayout'

const fill = (o: Partial<Parameters<typeof sidePanelFillWidth>[0]> = {}) =>
  sidePanelFillWidth({ winW: 1400, railW: 220, sidebarW: 260, isMobile: false, ...o })

describe('sidePanelFillWidth', () => {
  it('never fills on a desktop window, however narrow', () => {
    expect(fill()).toBeUndefined()
    expect(fill({ winW: 800 })).toBeUndefined()
    expect(fill({ winW: 400 })).toBeUndefined()
    expect(fill({ winW: 300, railW: 0, sidebarW: 0 })).toBeUndefined()
  })

  it('always fills on mobile regardless of the remainder', () => {
    expect(fill({ winW: 700, railW: 0, sidebarW: 0, isMobile: true })).toBe(700)
    expect(fill({ winW: 390, railW: 0, sidebarW: 0, isMobile: true })).toBe(390)
    // …but never below the panel floor.
    expect(fill({ winW: 280, railW: 0, sidebarW: 0, isMobile: true })).toBe(SIDE_PANEL_MIN_W)
  })

  it('on mobile subtracts the side insets the shell clears', () => {
    // An iPhone in landscape: 59px each side. The overlay is 844 - 118 = 726 wide,
    // and a 844px panel right-aligned in it would lose its first 118px.
    expect(fill({ winW: 844, railW: 0, sidebarW: 0, isMobile: true, insetX: 118 })).toBe(726)
  })

  it('fills the whole Duo outer display, running under the status rail', () => {
    // The shell clears none of a one-sided rail (insetX 0), so neither does the panel.
    expect(fill({ winW: 382, railW: 0, sidebarW: 0, isMobile: true, insetX: 0 })).toBe(382)
  })
})

describe('sidePanelDefaultWidth', () => {
  it('is 40% of the work container', () => {
    expect(sidePanelDefaultWidth(1000)).toBe(400)
    expect(sidePanelDefaultWidth(1098)).toBe(439)
  })

  it('keeps the cap on a wide container', () => {
    expect(sidePanelDefaultWidth(1458)).toBe(560)
    expect(sidePanelDefaultWidth(3000)).toBe(560)
  })

  it('gives way before the chat drops under 480, down to 320', () => {
    expect(sidePanelDefaultWidth(800)).toBe(320)
    expect(sidePanelDefaultWidth(1000 / 2)).toBe(320)
    expect(sidePanelDefaultWidth(700)).toBe(320)
  })
})

describe('paneCeiling', () => {
  it('is 75% of the container, and leaves the chat 480', () => {
    expect(paneCeiling(2000)).toBe(1500)
    expect(paneCeiling(858)).toBe(378)
    expect(paneCeiling(700)).toBe(320)
  })
})

describe('sidePanelEffectiveWidth', () => {
  it('clamps the stored width between the minimum and the ceiling', () => {
    expect(sidePanelEffectiveWidth({ isMobile: false, width: 900, maxW: 500 })).toBe(500)
    expect(sidePanelEffectiveWidth({ isMobile: false, width: 200, maxW: 500 })).toBe(SIDE_PANEL_MIN_W)
    expect(sidePanelEffectiveWidth({ isMobile: false, width: 400, maxW: 500 })).toBe(400)
  })

  it('a fill width wins, and a maximised panel takes the ceiling', () => {
    expect(sidePanelEffectiveWidth({ fillWidth: 726, isMobile: true, width: 400, maxW: 500 })).toBe(726)
    expect(sidePanelEffectiveWidth({ isMobile: false, expanded: true, width: 400, maxW: 640 })).toBe(640)
  })
})
