/**
 * Under `prefers-reduced-motion: reduce` the streaming shimmer layer is hidden,
 * not merely stopped.
 *
 * `.streaming-glow::before` sweeps a band across the newest streamed words by
 * transform. An untransformed layer, which is what a stopped or cut animation
 * leaves, shows the band's brightest part parked mid-span (the reason is on the
 * rule in styles/chat-transcript.css). So the reduced-motion treatment is
 * `animation:none` AND `opacity:0`: either one alone keeps the band on screen.
 *
 * Asserted against SOURCE TEXT, as scrollbarRevealOnly.test.ts does: happy-dom
 * computes no pseudo-element styles and evaluates no media query. The rules for
 * the selector are folded in source order, so a later rule that re-enabled the
 * layer under reduced motion would fail here as the cascade would show it.
 */
import { describe, it, expect } from 'vitest'
import { readIndexCss } from './indexCssSource'

const CSS = readIndexCss().replace(/\/\*[\s\S]*?\*\//g, '')

const SELECTOR = '.streaming-glow::before'
const REDUCED_MOTION_OPEN = /@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{/g

/** Every `@media (prefers-reduced-motion:reduce)` block as [start, end) offsets of its body. */
function reducedMotionSpans(css: string): Array<[number, number]> {
  const spans: Array<[number, number]> = []
  for (const open of css.matchAll(REDUCED_MOTION_OPEN)) {
    let depth = 1
    let i = open.index + open[0].length
    const start = i
    for (; i < css.length && depth > 0; i++) {
      if (css[i] === '{') depth++
      else if (css[i] === '}') depth--
    }
    spans.push([start, i - 1])
  }
  return spans
}

/** Every rule whose selector list names `selector`, in source order, with where it sits. */
function rulesFor(css: string, selector: string): Array<{ at: number; decls: string }> {
  const rules: Array<{ at: number; decls: string }> = []
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selectors = m[1].split(',').map((s) => s.trim())
    if (selectors.includes(selector)) rules.push({ at: m.index, decls: m[2] })
  }
  return rules
}

/** `property: value` pairs of a declaration block, `!important` dropped. */
function declarations(decls: string): Array<[string, string]> {
  return decls
    .split(';')
    .map((d) => d.trim())
    .filter(Boolean)
    .map((d) => {
      const colon = d.indexOf(':')
      return [d.slice(0, colon).trim(), d.slice(colon + 1).replace(/!important/, '').trim()]
    })
}

describe('streaming shimmer under prefers-reduced-motion', () => {
  const reduced = reducedMotionSpans(CSS)
  const inReduced = (at: number) => reduced.some(([start, end]) => at >= start && at < end)
  const rules = rulesFor(CSS, SELECTOR)

  it('anchors the premise: the layer sweeps by animation outside reduced motion', () => {
    const base = rules.filter((r) => !inReduced(r.at))
    expect(base.length).toBeGreaterThan(0)
    expect(base.some((r) => /animation\s*:\s*stream-sweep\b/.test(r.decls))).toBe(true)
  })

  it('hides the layer under reduced motion: animation off AND opacity 0, in one rule', () => {
    const own = rules.filter((r) => inReduced(r.at))
    expect(own, `no reduced-motion rule for ${SELECTOR}`).not.toEqual([])
    const hides = own.some((r) => {
      const d = new Map(declarations(r.decls))
      return d.get('animation') === 'none' && d.get('opacity') === '0'
    })
    expect(hides, '`animation:none` alone parks the band mid-span; the layer must be hidden too').toBe(true)
  })

  it('keeps it hidden after the whole cascade of rules for the selector', () => {
    // Under `reduce` every rule for the selector applies, in source order.
    const effective = new Map<string, string>()
    for (const r of rules) for (const [prop, value] of declarations(r.decls)) effective.set(prop, value)
    expect(effective.get('animation')).toBe('none')
    expect(effective.get('opacity')).toBe('0')
  })
})
