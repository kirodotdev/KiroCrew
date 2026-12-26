import { describe, it, expect } from 'vitest'
import { isIosWebKit, markSideInsetRail } from '../lib/sideInsetRail'

const nav = (userAgent: string, platform = 'Linux x86_64', maxTouchPoints = 0) => ({ userAgent, platform, maxTouchPoints })

describe('sideInsetRail', () => {
  it('counts an iPhone, and an iPad that asks for the desktop page', () => {
    expect(isIosWebKit(nav('Mozilla/5.0 (iPhone; CPU iPhone OS 27_1 like Mac OS X)', 'iPhone', 5))).toBe(true)
    expect(isIosWebKit(nav('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', 'MacIntel', 5))).toBe(true)
  })

  it('leaves out a Mac without touch and an Android phone', () => {
    expect(isIosWebKit(nav('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', 'MacIntel', 0))).toBe(false)
    expect(isIosWebKit(nav('Mozilla/5.0 (Linux; Android 15; Pixel 9)', 'Linux armv81', 5))).toBe(false)
  })

  it('marks the root only on iOS', () => {
    const root = document.createElement('html')
    markSideInsetRail(root)
    expect(root.hasAttribute('data-side-inset-rail')).toBe(isIosWebKit())
  })
})
