/**
 * Settings section icons sit on a coloured rounded tile, the way macOS / iOS
 * System Settings mark each section. The tile is opt-in per tab (`tile`, a hue
 * name): the other hosts of this layout pass no tile and keep the bare `--muted`
 * icon, so a tile must never appear for a tab that did not ask. Both branches
 * render it — the mobile root list and the desktop rail — because a section's
 * mark is its identity and has to be the same on both.
 *
 * Every theme paints the fixed system hues, custom ones included, unless an
 * installed pack opts in with `"settingsTiles": "palette"` in its theme.json.
 * Then `buildCustomThemeCss` maps every hue onto one of the pack's palette roles,
 * so the pack's Settings rail follows the pack, and the glyph takes that role's
 * `-fg` ink. That mapping is set on the tile element alone, so other surfaces
 * that read a `--tile-*` hue keep it.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import SidePanelLayout, { type SidePanelTab } from '../components/SidePanelLayout'
import { ALLOWED_CSS_VARS, SETTINGS_TILE_ROLES, buildCustomThemeCss } from '../hooks/themeCss'
import type { CustomThemeData } from '../hooks/useTheme'
import { contrastRatio, parseCssColor, relativeLuminance } from '../lib/iconContrast'
import { readIndexCss } from './indexCssSource'
import { resolveVar } from './themePalette'

let mobile = true
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mobile }))

const INDEX_CSS = readIndexCss()
/** The opt-in tile rule's selector for a pack slugged `pack`: the tile element in
 *  either polarity of that pack. */
const PACK_TILE =
  '[data-theme="custom-pack-dark"] [data-icon-tile],[data-theme="custom-pack-light"] [data-icon-tile]'
/** Matches no `[data-theme]` selector, so `resolveVar` walks the bare `:root`
 *  cascade: the value a custom theme gets for a token it does not set. */
const ROOT_ONLY = '\u0000none'

const TABS: SidePanelTab[] = [
  { key: 'chat', label: 'Chat', icon: <svg data-testid="chat-icon" />, tile: 'green' },
  { key: 'about', label: 'About', icon: <svg data-testid="about-icon" /> },
]

function renderAt(search: string) {
  return render(
    <MemoryRouter initialEntries={[`/settings${search}`]}>
      <SidePanelLayout title="Settings" tabs={TABS} rememberKey="test-icon-tile">
        {tab => <div data-testid="pane">{tab}</div>}
      </SidePanelLayout>
    </MemoryRouter>,
  )
}

const tileOf = (iconTestId: string) => screen.getByTestId(iconTestId).parentElement as HTMLElement

const pack = (vars: Record<string, string>, settingsTiles?: 'palette'): CustomThemeData =>
  ({ slug: 'pack', name: 'Pack', emoji: '', dark: { ...vars }, light: { ...vars }, ...(settingsTiles ? { settingsTiles } : {}) })

/** Every rule of a stylesheet as `[selector, declarations]`, comments dropped. */
function rules(css: string): Array<[string, Map<string, string>]> {
  return [...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [
    selector.trim(),
    new Map(
      body.split(';').map(d => d.trim()).filter(Boolean).map(d => {
        const i = d.indexOf(':')
        return [d.slice(0, i).trim(), d.slice(i + 1).trim()] as [string, string]
      }),
    ),
  ])
}

/** The opt-in tile rule `buildCustomThemeCss` emits for a pack that sets the key. */
function tileRule(vars: Record<string, string> = { '--bg': '#000000' }): Map<string, string> {
  const found = rules(buildCustomThemeCss('pack', pack(vars, 'palette'))).filter(([sel]) => sel === PACK_TILE)
  expect(found, 'one tile rule for a pack that opts in').toHaveLength(1)
  return found[0][1]
}

const settingsHues = () => {
  const settingsPage = readFileSync(resolve(process.cwd(), 'src/pages/SettingsPage.tsx'), 'utf-8')
  return new Set([...settingsPage.matchAll(/\btile: '([a-z]+)'/g)].map(m => m[1]))
}

describe('settings icon tiles', () => {
  beforeEach(() => {
    sessionStorage.clear()
    mobile = true
  })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  it('paints the tile behind a tab that asks for one on the mobile root list, and only there', () => {
    mobile = true
    renderAt('')
    expect(tileOf('chat-icon').style.background).toBe('var(--tile-green)')
    expect(tileOf('chat-icon').style.color).toBe('var(--tile-green-fg)')
    expect(tileOf('chat-icon').hasAttribute('data-icon-tile')).toBe(true)
    expect(tileOf('about-icon').style.background).toBe('')
    expect(tileOf('about-icon').hasAttribute('data-icon-tile')).toBe(false)
    expect(tileOf('about-icon').className).toContain('text-muted')
  })

  it('paints the same tile on the desktop rail', () => {
    mobile = false
    renderAt('?tab=chat')
    expect(tileOf('chat-icon').style.background).toBe('var(--tile-green)')
    expect(tileOf('chat-icon').style.color).toBe('var(--tile-green-fg)')
    expect(tileOf('chat-icon').hasAttribute('data-icon-tile')).toBe(true)
    expect(tileOf('about-icon').style.background).toBe('')
    expect(tileOf('about-icon').hasAttribute('data-icon-tile')).toBe(false)
  })

  // A built-in theme keeps the fixed system hues: one `:root` block and one
  // `[data-mode="light"]` block, both carrying every hue the Settings tabs use,
  // and one `--tile-fg` ink behind every hue's glyph.
  it('defines every hue the Settings tabs use for both built-in polarities', () => {
    const used = settingsHues()
    expect(used.size).toBeGreaterThan(0)
    const root = INDEX_CSS.match(/:root \{\s*--tile-fg:[\s\S]*?\}/)?.[0] ?? ''
    const light = INDEX_CSS.match(/\[data-mode="light"\] \{\s*--tile-gray:[\s\S]*?\}/)?.[0] ?? ''
    expect(root).toContain('--tile-fg:')
    for (const hue of used) {
      expect(root, `--tile-${hue} in :root`).toContain(`--tile-${hue}:`)
      expect(light, `--tile-${hue} in light`).toContain(`--tile-${hue}:`)
    }
  })

  // Each per-hue ink is declared on the tile span, never on `:root`: a
  // `var(--tile-fg)` substituted at `:root` reads the ROOT `--tile-fg`, so a pack
  // without the key that sets `--tile-fg` on `body` (as on main) would lose its
  // glyph colour. Declared on `[data-icon-tile]`, it reads the value the span
  // inherits, and an opted-in pack's tile rule still replaces it.
  it('declares every per-hue glyph ink on the tile span, reading the inherited --tile-fg', () => {
    const root = INDEX_CSS.match(/:root \{\s*--tile-fg:[\s\S]*?\}/)?.[0] ?? ''
    const span = INDEX_CSS.match(/\n\[data-icon-tile\] \{[\s\S]*?\}/)?.[0] ?? ''
    expect(span).not.toBe('')
    for (const hue of settingsHues()) {
      expect(root, `--tile-${hue}-fg in :root`).not.toContain(`--tile-${hue}-fg:`)
      expect(span, `--tile-${hue}-fg on the span`).toContain(`--tile-${hue}-fg: var(--tile-fg);`)
    }
  })

  // A pack that opts in chose its palette for the rail too, so its tiles follow
  // it. Every hue reads a role a pack can set (the allowlist), and its glyph reads
  // that SAME role's `-fg` ink, the token a pack sets for text on that fill.
  it('maps every hue onto a pack-settable palette role and its own ink in a pack that opts in', () => {
    const custom = tileRule()
    expect(Object.keys(SETTINGS_TILE_ROLES).sort()).toEqual([...settingsHues()].sort())
    for (const hue of settingsHues()) {
      const fill = /^var\((--[a-z-]+)\)$/.exec(custom.get(`--tile-${hue}`) ?? '')?.[1]
      expect(fill, `--tile-${hue} reads a palette role`).toBeDefined()
      expect(ALLOWED_CSS_VARS.has(fill!), `${fill} is pack-settable`).toBe(true)
      expect(custom.get(`--tile-${hue}-fg`), `--tile-${hue}-fg`).toBe(`var(${fill}-fg)`)
      expect(ALLOWED_CSS_VARS.has(`${fill}-fg`), `${fill}-fg is pack-settable`).toBe(true)
    }
  })

  // A role a pack leaves out keeps the `:root` pair, and an ink it leaves out is
  // derived (`buildCustomThemeCss`): black or white on a saturated fill, `--bg`
  // on `--muted`. So these sparse packs, which declare no ink, get a glyph at
  // 4.5:1 or better on every tile. An ink a pack declares is its own call, as it
  // already is on its filled buttons.
  it.each([
    ['dark, only the required tokens', 'dark', { '--bg': '#000000', '--text': '#33e59a', '--accent': '#b2fffe' }],
    ['light, only the required tokens', 'light', { '--bg': '#ffffff', '--text': '#0b2f1a', '--accent': '#007538' }],
    ['dark, every fill and no ink', 'dark', {
      '--bg': '#0b0f0c', '--text': '#33e59a', '--accent': '#b2fffe', '--ok': '#5cffb0',
      '--warn': '#f5c542', '--danger': '#ff4d4d', '--info': '#5b8cff', '--aim': '#1affac',
    }],
    ['light, every fill and no ink', 'light', {
      '--bg': '#ffffff', '--text': '#0b2f1a', '--accent': '#007538', '--ok': '#007538',
      '--warn': '#8a5c00', '--danger': '#c62828', '--info': '#1f5bd6', '--aim': '#7a3fb8',
    }],
  ] as const)('gives a pack that opts in and declares no ink readable tile glyphs (%s)', (_label, mode, vars) => {
    const css = buildCustomThemeCss('pack', pack(vars, 'palette'))
    const at = css.indexOf(`[data-theme="custom-pack-${mode}"]{`)
    const emitted = new Map(
      css.slice(css.indexOf('{', at) + 1, css.indexOf('}', at)).split(';')
        .map(d => [d.slice(0, d.indexOf(':')).trim(), d.slice(d.indexOf(':') + 1).trim()] as [string, string]),
    )
    const value = (token: string) => emitted.get(token) ?? resolveVar(ROOT_ONLY, token) ?? ''
    const luminance = (token: string) => {
      const c = parseCssColor(value(token))
      expect(c, `${token} resolves to a colour`).not.toBeNull()
      return relativeLuminance(c!.r, c!.g, c!.b)
    }
    const custom = tileRule(vars)
    for (const hue of settingsHues()) {
      const role = /^var\((--[a-z-]+)\)$/.exec(custom.get(`--tile-${hue}`) ?? '')?.[1] ?? ''
      const ratio = contrastRatio(luminance(role), luminance(`${role}-fg`))
      expect(ratio, `--tile-${hue} glyph on fill (${role})`).toBeGreaterThanOrEqual(4.5)
    }
  })

  // The fixed hues are the default: a pack that leaves the key out (every pack
  // installed before it existed) gets no tile rule, and the stylesheet has no
  // custom-theme rule of its own, so its rail keeps the system hues.
  it('keeps the fixed hues for a pack without the key and in the stylesheet', () => {
    const css = buildCustomThemeCss('pack', pack({ '--bg': '#000000', '--info': '#5b8cff' }))
    expect(css).not.toContain('data-icon-tile')
    expect(css).not.toMatch(/--tile-/)
    const custom = rules(INDEX_CSS).filter(
      ([selector, decls]) => selector.includes('custom-') && [...decls.keys()].some(k => k.startsWith('--tile-')),
    )
    expect(custom.map(([selector]) => selector)).toEqual([])
  })

  // Other surfaces read a `--tile-*` hue as a fixed identity mark (the
  // global-memory avatar paints `--tile-blue`). The mapping is declared on the
  // tile element only, so a pack that opts in recolours the Settings tiles and
  // nothing else: no `--tile-*` hue is reassigned on the theme root.
  it('scopes the opt-in mapping to the tile element of that pack', () => {
    const css = buildCustomThemeCss('pack', pack({ '--bg': '#000000' }, 'palette'))
    const reassigning = rules(css)
      .filter(([, decls]) => [...decls.keys()].some(k => k.startsWith('--tile-')))
      .map(([selector]) => selector)
    expect(reassigning).toEqual([PACK_TILE])
  })
})
