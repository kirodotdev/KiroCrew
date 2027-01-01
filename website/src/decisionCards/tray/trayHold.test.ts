import { describe, expect, it } from 'vitest'
import { bodyClip } from './trayHold'

describe('bodyClip', () => {
  it('reaches a pixel past the cut over the face only, so the ring and shadow are drawn once there', () => {
    // A body 900 wide for a plate drawn 700 wide: the end piece starts at 700 - 48 = 652.
    expect(bodyClip(900, 700)).toBe(
      'polygon(-60px -60px, 652.00px -60px, 652.00px 0px, 653.00px 0px, 653.00px 100%, 652.00px 100%, 652.00px calc(100% + 60px), -60px calc(100% + 60px))',
    )
  })

  it('never reaches past its own width', () => {
    expect(bodyClip(651.5, 700)).toBe(
      'polygon(-60px -60px, 651.50px -60px, 651.50px 0px, 651.50px 0px, 651.50px 100%, 651.50px 100%, 651.50px calc(100% + 60px), -60px calc(100% + 60px))',
    )
  })
})
