import { expect, it } from 'vitest'
import { claimStampRead, takeStamp, trackSent } from '../apps/mochi/panel/sentRows'

it('gives no stamp for a row that merged several waiting messages, and stops waiting for it', () => {
  trackSent('s-1')
  expect(takeStamp({ content: 'both', ts: 'ts-1', meta: { sendId: 's-1', sendIds: ['s-other', 's-1'] } })).toBeNull()
  expect(claimStampRead()).toEqual([])
})
