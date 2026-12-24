import { describe, expect, it } from 'vitest'
import { STOCK_LOGO, portalBranding } from './branding'

describe('portal branding', () => {
  it('is the product name and the stock mascot mark', () => {
    expect(portalBranding('Kiro Crew')).toEqual({ botName: 'Kiro Crew', avatar: STOCK_LOGO })
  })
})
