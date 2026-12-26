/**
 * A summons' way in (`desktopAgentMotion.ts` `summonPlays`): the orb comes
 * 6 pt down from under the menu bar and grows from .6 in 180 ms on the
 * design's curve, and its still form, before any summons and under reduced
 * motion, is in place at full size. Where the page plays it is
 * `DesktopAgentPage.orb.test.tsx`'s.
 */
import { describe, expect, it } from 'vitest'
import { SET_AT_ONCE, SUMMON_DROP_PT, SUMMON_FROM_SCALE, SUMMON_S, summonPlays } from './desktopAgentMotion'

describe('a summons\' way in', () => {
  it('comes 6 pt down and grows from .6 in 180 ms, on cubic-bezier(.16, 1, .3, 1)', () => {
    expect([SUMMON_DROP_PT, SUMMON_FROM_SCALE, SUMMON_S]).toEqual([6, 0.6, 0.18])
    for (const n of [1, 2, 7]) {
      expect(summonPlays(n)).toEqual([{ frames: { y: [-6, 0], scale: [0.6, 1] }, options: { duration: 0.18, ease: [0.16, 1, 0.3, 1] } }])
    }
  })

  it('stands still at full size before any summons and under reduced motion', () => {
    expect(summonPlays(0)).toEqual([{ frames: { y: 0, scale: 1 }, options: SET_AT_ONCE }])
  })
})
