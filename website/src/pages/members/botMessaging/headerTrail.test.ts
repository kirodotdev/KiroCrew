/**
 * The Bot page header's right-hand group never draws more than two controls
 * (`max-two-buttons-per-row`), in every view, with the panel opener shown or
 * hidden, with or without a linked-channel chip, wide or phone width (a phone
 * always shows the opener).
 */
import { describe, it, expect } from 'vitest'
import { headerTrail } from './headerTrail'

const VIEWS = {
  home: { ownChat: false, homeShown: true, search: false },
  transcript: { ownChat: false, homeShown: true, search: false },
  ownChat: { ownChat: true, homeShown: true, search: false },
  fallback: { ownChat: false, homeShown: false, search: true },
} as const
const cases = Object.entries(VIEWS).flatMap(([view, v]) => [true, false].flatMap(chip => (['wide-docked-open', 'wide-docked-closed', 'phone'] as const).map(width => ({
  view, ...v, chip, width, opener: width !== 'wide-docked-open',
}))))

describe('headerTrail', () => {
  it.each(cases)('$view, chip $chip, $width: at most two controls', ({ view, ownChat, homeShown, search, chip, opener }) => {
    const trail = headerTrail({ ownChat, homeShown, chip, search, opener })
    expect(trail.length).toBeLessThanOrEqual(2)
    if (opener) expect(trail).toContain('opener')
    if (view === 'ownChat') expect(trail[0]).toBe('back')
    else expect(trail).not.toContain('back')
    // Off the own chat the chip or the control in its place always shows.
    if (view !== 'ownChat') expect(trail).toContain(chip ? 'chip' : homeShown ? 'transcript' : 'search')
    // In the own chat Back is the one button of its own; with room, the chip
    // (its menu holds Working transcript) shows beside it.
    if (view === 'ownChat') expect(trail).not.toContain('transcript')
    if (view === 'ownChat' && !opener && chip) expect(trail).toContain('chip')
  })
})
