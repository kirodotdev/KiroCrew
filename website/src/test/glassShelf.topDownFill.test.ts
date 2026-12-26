import { describe, expect, it } from 'vitest'
import { TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS } from '../pages/chat/browserLiveClearance'
import { readIndexCss } from './indexCssSource'

// In the top-down layout the context shelf hangs under the composer glass and
// the transcript scrolls up under it. The shelf's base fill fades in over its
// first 6px, which let a row show at full contrast between the glass and the
// chips, so the top-down dock root paints that fill solid.
describe('top-down context shelf fill', () => {
  const css = readIndexCss()
  const base = '.glass-shelf::before { content: \'\';'
  const topDown = `[${TOP_OVERLAY_ATTR}="${TOP_OVERLAY_GROWS}"] .glass-shelf::before { background: var(--bg); }`

  it('keeps the fade for the bottom layout', () => {
    expect(css).toContain(base)
    expect(css).toMatch(/\.glass-shelf::before \{[^}]*background: linear-gradient\(to bottom, transparent, var\(--bg\) 6px\);/)
  })

  it('paints the shelf solid under the top-down dock root, after the base rule', () => {
    expect(css).toContain(topDown)
    expect(css.indexOf(topDown)).toBeGreaterThan(css.indexOf(base))
  })
})
