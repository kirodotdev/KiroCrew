/**
 * Crew Companion's theme-derived skin. `panelSkin.resolveAccentText` is the runtime
 * legibility decision for an arbitrary user theme: it must publish the accent when the
 * accent reads, fall back to the ink colour when it does not, and change nothing at all
 * when the theme has not loaded yet.
 */
import { describe, it, expect } from 'vitest'

import {
  PANEL_FONT,
  PANEL_RADIUS,
  THEME_SKIN,
  resolveAccentText,
  skinFor,
} from '../apps/crew-companion/panelSkin'

describe('crew-companion/panelSkin', () => {
  it('serves one theme-driven skin regardless of the mode asked for', () => {
    expect(skinFor('dark')).toBe(THEME_SKIN)
    expect(skinFor('light')).toBe(THEME_SKIN)
    expect(skinFor()).toBe(THEME_SKIN)
    // The faint tier is deliberately the same token as muted — a third tier is
    // where this panel's contrast previously failed AA.
    expect(THEME_SKIN.faint).toBe(THEME_SKIN.muted)
    expect(THEME_SKIN.radius).toBe(PANEL_RADIUS.card)
    expect(THEME_SKIN.rowRadius).toBe(PANEL_RADIUS.row)
    expect(PANEL_FONT).toContain('var(')
  })

  /** A host whose custom properties are set inline, so getComputedStyle sees them. */
  function host(props: Record<string, string>) {
    const el = document.createElement('div')
    for (const [k, v] of Object.entries(props)) el.style.setProperty(k, v)
    document.body.appendChild(el)
    return el
  }

  it('publishes the accent as text colour when it is legible on the card', () => {
    const el = host({ '--accent': '#000000', '--card': '#ffffff', '--card-fg': '#333333' })
    resolveAccentText(el)
    expect(el.style.getPropertyValue('--cc-accent-text')).toBe('#000000')
  })

  it('falls back to the ink colour when the accent is not legible', () => {
    const el = host({ '--accent': '#eeeeee', '--card': '#ffffff', '--card-fg': '#111111' })
    resolveAccentText(el)
    expect(el.style.getPropertyValue('--cc-accent-text')).toBe('#111111')
  })

  it('reads the alias tokens when the primary names are absent', () => {
    const el = host({ '--accent': '#000000', '--bg-elevated': '#ffffff', '--text': '#222222' })
    resolveAccentText(el)
    expect(el.style.getPropertyValue('--cc-accent-text')).toBe('#000000')
  })

  it('publishes nothing before the dashboard stylesheet has loaded', () => {
    // The declared fallback in THEME_SKIN must stay in force — writing an empty
    // value here would blank the panel's accent text.
    const el = host({ '--accent': '#000000' })
    resolveAccentText(el)
    expect(el.style.getPropertyValue('--cc-accent-text')).toBe('')
  })
})
