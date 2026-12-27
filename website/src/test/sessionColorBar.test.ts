/**
 * Session-row COLOUR BAR geometry, guarded against drift in `index.css`.
 *
 * Two properties matter and neither is visible to a jsdom render, because both
 * are computed by layout from a pseudo-element:
 *   1. the bar is FLUSH with the row's left edge (`left:0`) — it identifies the
 *      session at the container's own boundary, not floating inside it,
 *   2. its length is (row height - 2 * corner radius), expressed as a vertical
 *      inset of `var(--radius-md)` — the same token the row's `rounded-md`
 *      resolves to, so the bar's ends track a theme that redefines the radius
 *      instead of stopping at a hardcoded pixel value that no longer matches
 *      the corner.
 *
 * A rule-text guard is the right instrument here: the relationship is the point,
 * and a computed-style test would happily pass on a hardcoded `top:8px` that
 * silently breaks for any theme pack shipping a different radius.
 */
import { describe, it, expect } from 'vitest'
import { readIndexCss } from './indexCssSource'
import { THEMES, resolveVar } from './themePalette'
import { contrastRatio, parseCssColor, relativeLuminance } from '../lib/iconContrast'
import { INTENSITY_NAMES, PALETTE_NAMES, computePaletteBoost, generatePalette, rowFillStyle } from '../utils/sessionColors'

/** Declarations of the first rule whose selector matches, `{}`-block aware.
 *
 *  Comments are stripped FIRST: a `/* … *\/` block immediately above a rule is
 *  captured as part of that rule's selector text by the block regex, so an
 *  un-stripped match never equals the bare selector. */
function declarationsFor(css: string, selector: string): string {
  const bare = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const rules = [...bare.matchAll(/([^{}]*)\{([^{}]*)\}/g)]
  const hit = rules.find(r => r[1].trim() === selector)
  if (!hit) throw new Error(`no rule for selector ${selector}`)
  return hit[2].replace(/\s+/g, '')
}

describe('session row — colour bar geometry', () => {
  const css = readIndexCss()

  // Both the plain bar and the bar-plus-gradient decoration draw the same bar,
  // so both must agree about where it sits; a fix applied to one only would show
  // as the bar jumping when a user switches colour mode.
  const selectors = [
    '.session-row.session-colored::before',
    '.session-row.session-colored.session-gradient::before',
  ]

  it.each(selectors)('sits flush against the row\'s left edge — %s', sel => {
    expect(declarationsFor(css, sel)).toContain('left:0')
  })

  it.each(selectors)('insets vertically by the row\'s corner radius token — %s', sel => {
    const decls = declarationsFor(css, sel)
    expect(decls).toContain('top:var(--radius-md)')
    expect(decls).toContain('bottom:var(--radius-md)')
    // A hardcoded pixel inset is the regression this guards against.
    expect(decls).not.toMatch(/top:\d+px/)
    expect(decls).not.toMatch(/bottom:\d+px/)
  })

  it.each(selectors)('renders the bar as a pill — %s', sel => {
    expect(declarationsFor(css, sel)).toMatch(/border-radius:999px/)
  })

  it('resolves --radius-md to a real length in every theme block that sets it', () => {
    // The inset is only meaningful if the token exists; an undefined var would
    // collapse `top` to its initial value and stretch the bar corner to corner.
    const matches = [...css.matchAll(/--radius-md:\s*([^;]+);/g)].map(m => m[1].trim())
    expect(matches.length).toBeGreaterThan(0)
    for (const v of matches) expect(v).toMatch(/^\d+(\.\d+)?(px|rem)$/)
  })
})

describe('session row — Row Fill mode', () => {
  const css = readIndexCss()
  const base = '.session-row.session-colored.session-row-fill:not(.session-loop-stalled):not(.session-crew-parent)'
  const active = '.session-row.session-colored.session-row-fill.session-active:not(.session-loop-stalled):not(.session-crew-parent)'

  it('drops the left bar, so the row fill is the only colour cue', () => {
    expect(declarationsFor(css, `${base}::before`)).toContain('content:none')
  })

  it.each([
    [base, '--session-fill-pct'],
    [`${base}:hover`, '--session-fill-hover-pct'],
    [active, '--session-fill-active-pct'],
  ])('fills %s with a translucent mix of the session colour', (sel, pctVar) => {
    const decls = declarationsFor(css, sel)
    expect(decls).toContain(`color-mix(insrgb,var(--_sc)var(${pctVar}`)
    expect(decls).toContain('transparent)')
  })

  it('reads --text for the secondary line where the wash is stronger than the muted colour was adapted to', () => {
    expect(declarationsFor(css, `${base}:hover`)).toContain('--muted:var(--text)')
    expect(declarationsFor(css, active)).toContain('--muted:var(--text)')
    expect(declarationsFor(css, base)).not.toContain('--muted')
  })

  it("leaves the outline to the reveal flash and the focus ring", () => {
    const decls = declarationsFor(css, `${active}:not(.session-reveal-flash):not(:focus-visible)`)
    expect(decls).toContain('outline:1pxsolid')
    expect(declarationsFor(css, active)).not.toContain('outline')
  })

  it('keeps the selected hairline at 3:1 against its own wash in every theme, even for a colour matching the sidebar', () => {
    const decls = declarationsFor(css, `${active}:not(.session-reveal-flash):not(:focus-visible)`)
    const m = decls.match(/outline:1pxsolidcolor-mix\(insrgb,var\(--_sc\)(\d+)%,var\(--text-strong\)\)/)
    expect(m, 'hairline is no longer the session colour mixed into --text-strong').not.toBeNull()
    const share = Number(m![1]) / 100
    const rgb = (theme: string, prop: string) => {
      const c = parseCssColor(resolveVar(theme, prop) ?? '')
      if (!c) throw new Error(`${theme}: ${prop} is not a colour`)
      return [c.r, c.g, c.b]
    }
    const hex = (theme: string, prop: string) => resolveVar(theme, prop) ?? ''
    const mix = (a: number[], b: number[], p: number) => a.map((v, i) => v * p + b[i] * (1 - p))
    const lum = (c: number[]) => relativeLuminance(c[0], c[1], c[2])
    const misses: string[] = []
    for (const theme of THEMES) {
      const strong = rgb(theme, '--text-strong')
      const seed = hex(theme, '--accent-subtle') || hex(theme, '--accent')
      const isDark = !theme.endsWith('light')
      for (const palette of PALETTE_NAMES) {
        const colors = [...generatePalette(seed, palette, hex(theme, '--bg-accent')), '#ffffff', '#000000', '#808080']
        for (const intensity of INTENSITY_NAMES) {
          const boost = computePaletteBoost(colors, hex(theme, '--bg-accent'), hex(theme, '--muted'), hex(theme, '--text'), isDark, intensity, hex(theme, '--text-strong'))
          colors.forEach((c, index) => {
            const pct = parseInt(rowFillStyle({ hex: c, index }, boost, () => boost)['--session-fill-active-pct'], 10) / 100
            const sc = parseCssColor(c)!
            const scRgb = [sc.r, sc.g, sc.b]
            for (const surface of ['--bg', '--bg-elevated']) {
              const row = mix(scRgb, rgb(theme, surface), pct)
              const r = contrastRatio(lum(mix(scRgb, strong, share)), lum(row))
              if (r < 3) misses.push(`${theme} ${palette} ${intensity} ${c} on ${surface}: ${r.toFixed(2)}`)
            }
          })
        }
      }
    }
    expect(misses).toEqual([])
  })

  it('declares no transition, so the row keeps its own transition-all', () => {
    const bare = css.replace(/\/\*[\s\S]*?\*\//g, '')
    for (const [, sel, body] of bare.matchAll(/([^{}]*session-row-fill[^{}]*)\{([^{}]*)\}/g)) {
      expect(body, sel).not.toMatch(/transition/)
    }
  })

  it('keeps the bar and its own fill on a stalled-loop row and a crew-parent row', () => {
    const bare = css.replace(/\/\*[\s\S]*?\*\//g, '')
    const rules = [...bare.matchAll(/([^{}]*session-row-fill[^{}]*)\{([^{}]*)\}/g)]
    expect(rules.length).toBeGreaterThan(0)
    for (const [, sel] of rules) {
      expect(sel).toContain(':not(.session-loop-stalled)')
      expect(sel).toContain(':not(.session-crew-parent)')
    }
  })
})
