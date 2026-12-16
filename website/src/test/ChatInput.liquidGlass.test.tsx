/**
 * The composer sits inside ONE Liquid Glass dock pane (`composer-dock`, built
 * from components/Glass.tsx): `--glass-tint` over the blurred transcript, the
 * `--glass-band` light bands, `--glass-edge` side lines, a ring only while the editor has focus, and the neutral
 * `glass-shadow` for depth. The pane also holds an approval bar fused to the composer's top and the
 * collapsed bar, so those share the material instead of meeting it at a seam;
 * the wrapper's own surface and border are therefore transparent in every mode
 * (an incognito / temporary session still paints its coloured border). The pane
 * is always mounted: toggling it would remount the editor and drop the draft's
 * focus when an approval lands.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
vi.mock('@radix-ui/react-dropdown-menu', async () => await import('./__mocks__/@radix-ui/react-dropdown-menu'))
vi.mock('@radix-ui/react-popover', async () => await import('./__mocks__/@radix-ui/react-popover'))
import { screen } from '@testing-library/react'
import ChatInput from '../components/ChatInput'
import { createTestStore, renderWithProviders } from './helpers'
import { readIndexCss } from './indexCssSource'
import type { RootState } from '../store'

const INDEX_CSS = readIndexCss()
const CHAT_INPUT_SRC = readFileSync(resolve(process.cwd(), 'src/components/ChatInput.tsx'), 'utf-8')
// The composer's owners under chat-input/ carry its markup too: a focus form must
// not come back through any of them.
const COMPOSER_OWNERS_DIR = resolve(process.cwd(), 'src/components/chat-input')
const COMPOSER_SRCS = [
  CHAT_INPUT_SRC,
  ...readdirSync(COMPOSER_OWNERS_DIR).map(f => readFileSync(resolve(COMPOSER_OWNERS_DIR, f), 'utf-8')),
]
const SETTINGS_SEARCH_SRC = readFileSync(resolve(process.cwd(), 'src/pages/settings/SettingsSearch.tsx'), 'utf-8')
const FOLLOW_UP_BAR_SRC = readFileSync(resolve(process.cwd(), 'src/components/FollowUpBar.tsx'), 'utf-8')
const DISPLAY_PANEL_SRC = readFileSync(resolve(process.cwd(), 'src/pages/settings/DisplayPanel.tsx'), 'utf-8')
const INDEX_HTML = readFileSync(resolve(process.cwd(), 'index.html'), 'utf-8')

const dockOf = (wrapper: HTMLElement) => wrapper.closest('[data-testid="composer-dock"]') as HTMLElement

describe('composer liquid glass', () => {
  it('keeps the wrapper transparent so the dock pane shows through', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} />)
    const wrapper = screen.getByTestId('input-wrapper')
    expect(wrapper.className).toContain('bg-transparent')
    expect(wrapper.className).toContain('border-transparent')
    expect(wrapper.className).not.toContain('bg-bg-elevated')
  })

  // With an approval box fused above, the bar and the composer share the ONE
  // dock pane: the wrapper stays transparent (no seam, no notch), and the dock
  // swaps its shadow for the approval glow so the pending decision is what
  // lights up.
  it('keeps the wrapper on the shared pane and lights the approval glow while an approval is attached', () => {
    const store = createTestStore({
      chat: {
        activeSlot: 'slot-1',
        messages: [
          { role: 'user', content: 'list files' },
          {
            role: 'permission',
            content: 'Running: ls /tmp',
            meta: { approval_id: 'ap-1', request_id: 'req-1', tool_input: '{"command":"ls /tmp"}', tool_title: 'Running: ls /tmp', tool_call_id: 'tc-1' },
          },
        ],
        toolLog: [],
        slotStatusDetail: {},
      } as unknown as RootState['chat'],
      dashboard: {
        slots: [{ key: 'slot-1', messages: 2, running: true, pending_approval: true, waiting_for_input: false }],
        approvalMode: 'normal',
        connected: true,
        channelTrusted: false,
        refreshTrigger: 0,
        unreadSlots: [],
        updateProgress: null,
      } as unknown as RootState['dashboard'],
    })
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} />, { store })
    const wrapper = screen.getByTestId('input-wrapper')
    expect(wrapper.className).toContain('bg-transparent')
    expect(wrapper.className).not.toContain('focus-within:border-accent')
    expect(wrapper.className).not.toContain('bg-bg-elevated')
    const dock = dockOf(wrapper)
    expect(dock.className).toContain('approval-glow')
    expect(dock.className).toContain('glass-shadow')
    expect(screen.getByRole('button', { name: /allow once/i })).toBeTruthy()
  })

  it('mounts one dock pane around the wrapper: no ring on the box, neutral shadow, 16px glass, theme tint', () => {
    renderWithProviders(<ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} />)
    const wrapper = screen.getByTestId('input-wrapper')
    const dock = dockOf(wrapper)
    expect(dock).not.toBeNull()
    // The material draws no rim: the outer box carries only the caller's shadow.
    expect(dock.className).not.toMatch(/\bborder\b/)
    expect(dock.className).toContain('glass-shadow')
    expect(dock.style.borderRadius).toBe('16px')
    // Glass IS the host: the dock element itself is the LiquidGlass root (no
    // wrapper box), carrying the radius, the caller's class and the effect
    // layers, with the children rendered directly after them.
    expect(dock.classList.contains('liquid-glass')).toBe(true)
    // The composer keeps the default `thin` step (maintainer direction on #16299).
    expect(dock.classList.contains('glass-thin')).toBe(true)
    expect(dock.style.isolation).toBe('isolate')
    // The tint rides the oversized frost box inside the clipping effect layer.
    const boxes = Array.from(dock.querySelectorAll<HTMLElement>(':scope > span[aria-hidden="true"] > span'))
    expect(boxes.some(l => l.style.background.includes('var(--glass-tint)'))).toBe(true)
    // Layers under the children: -1 inside the host's own stacking context.
    for (const layer of dock.querySelectorAll<HTMLElement>(':scope > span[aria-hidden="true"]')) expect(layer.style.zIndex).toBe('-1')
  })

  it('defines the glass tokens (tint, band, edge, hairline) for both polarities, none with a focus form', () => {
    // The default tint is the `thin` step of the thickness ladder (the full
    // ladder is pinned in Glass.thickness.test.tsx); band / edge / hairline are
    // one value per polarity. The band has a plain token too, like the tint's
    // step, so a hue modifier can mix into it (issue #18314).
    // `--pane-edge` is the solidified pane's outline: a --muted mix in dark, --border in light.
    expect(INDEX_CSS).toMatch(/:root \{\s*--glass-tint-ultrathin:[^}]*--glass-tint-thin: rgba\(30, 30, 34, 0\.40\);[^}]*--glass-tint-step: var\(--glass-tint-thin\);\s*--glass-tint: var\(--glass-tint-thin\);\s*--glass-band-plain: rgba\(255, 255, 255, 0\.26\); --glass-band: var\(--glass-band-plain\); --glass-edge: rgba\(255, 255, 255, 0\.40\); --glass-hairline: rgba\(0, 0, 0, 0\.50\);\s*--pane-edge: color-mix\(in srgb, var\(--muted\) 72%, var\(--bg\)\);\s*\}/)
    expect(INDEX_CSS).toMatch(/\[data-mode="light"\] \{\s*--glass-tint-ultrathin:[^}]*--glass-tint-thin: rgba\(240, 240, 240, 0\.45\);[^}]*--glass-band-plain: rgba\(255, 255, 255, 1\); --glass-band: var\(--glass-band-plain\); --glass-edge: rgba\(0, 0, 0, 0\.24\); --glass-hairline: rgba\(0, 0, 0, 0\.20\);\s*--pane-edge: var\(--border\);\s*\}/)
  })

  // A user could not find the composer in dark mode: its edge measured
  // 1.4-1.6:1 against the page. WCAG 1.4.11 asks 3:1 for an input's edge. This
  // composites the shipped dark tokens over the default dark page and every
  // bundled dark palette, so a later token change cannot sink the edge again.
  it('keeps the dark composer edge at 3:1 against the page in every bundled dark palette', () => {
    const lin = (c: number) => { const s = c / 255; return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4 }
    const lum = (c: number[]) => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2])
    const ratio = (a: number[], b: number[]) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05) }
    const hex = (h: string) => [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16))
    const mix = (a: number[], b: number[], p: number) => a.map((v, i) => v * p + b[i] * (1 - p))
    const rgba = (body: string) => body.split(',').map(Number)
    const root = INDEX_CSS.match(/:root \{\s*--glass-tint-ultrathin:[^}]*\}/)?.[0] ?? ''
    const tint = rgba(root.match(/--glass-tint-thin: rgba\(([^)]+)\)/)?.[1] ?? '')
    const edge = rgba(root.match(/--glass-edge: rgba\(([^)]+)\)/)?.[1] ?? '')
    const band = rgba(root.match(/--glass-band-plain: rgba\(([^)]+)\)/)?.[1] ?? '')
    const share = Number(root.match(/--pane-edge: color-mix\(in srgb, var\(--muted\) (\d+)%/)?.[1]) / 100
    expect(tint.length).toBe(4); expect(edge.length).toBe(4); expect(share).toBeGreaterThan(0)
    expect(band[3]).toBeGreaterThanOrEqual(0.26)
    const palettes = [...INDEX_CSS.matchAll(/\{[^{}]*?--bg:#([0-9a-fA-F]{6})[^{}]*?--muted:#([0-9a-fA-F]{6})/g)]
      .map(m => ({ bg: hex(m[1]), muted: hex(m[2]) }))
      .filter(p => lum(p.bg) < 0.1)
    // Every bundled dark palette, so one rewritten to another colour syntax cannot drop out silently.
    expect(palettes.length).toBe(20)
    for (const { bg, muted } of palettes) {
      // Solid (the default material): the outline against the page.
      expect(ratio(mix(muted, bg, share), bg)).toBeGreaterThanOrEqual(3)
      // Glass: the side line over the tint over the page. The top and bottom
      // bands stack the 1px core on the specular layer, so their contrast is
      // measured on rendered pixels, not here; this pins only that the core
      // never gets dimmer than it is.
      const fill = mix(tint.slice(0, 3), bg, tint[3])
      expect(ratio(mix(edge.slice(0, 3), fill, edge[3]), bg)).toBeGreaterThanOrEqual(3)
    }
  })

  it('stands the context shelf on a short fade to page colour', () => {
    // The shelf (agent, project, branch, model chips) sits below the glass on
    // the bare transcript, which scrolls under the floating dock. It fades from
    // nothing at the pane's bottom edge to solid `--bg` 6px below it -- short,
    // so a bubble edge scrolling under the strip cannot show through as a
    // second line under the pane.
    // Neither the shelf nor the fade is its own stacking context: the
    // `z-index: -1` layer resolves against the dock's input-area wrapper
    // (ComposerDockView's `relative z-10 dock-inert`), so it sits BEHIND the pane's
    // shadow (a fade painted over the shadow whitened it out part-way and left
    // a bright band under the pane), above the transcript and below the chips;
    // that wrapper is also its containing block, so it spans the dock root --
    // which stops short of the scrollbar gutter -- and ChatInput hands it the
    // shelf's height. Nothing paints inside the pane. While an on-screen
    // keyboard lifts the composer, the fade's bottom rises by the same lift
    // (`--glass-shelf-lift`, 0 otherwise) so it stays under the shelf.
    expect(INDEX_CSS).not.toMatch(/\.glass-shelf \{/)
    expect(INDEX_CSS).toMatch(/\.glass-shelf::before \{[^}]*position: absolute; left: 0; right: 0; bottom: var\(--glass-shelf-lift, 0px\); height: calc\(var\(--glass-shelf-h, 32px\) \+ 4px\);[^}]*linear-gradient\(to bottom, transparent, var\(--bg\) 6px\);[^}]*z-index: -1;/)
    expect(INDEX_CSS).not.toMatch(/\.glass-shelf::before \{[^}]*100vw/)
    // The containing-block contract: neither the shelf nor ChatInput's
    // `input-area` root may become positioned, or the fade would resolve
    // against them instead of the dock wrapper (Design, round 1).
    expect(CHAT_INPUT_SRC).toMatch(/className=\{`input-area px-4 pb-1 \$\{hasApproval \? 'pt-0' : 'pt-1'\} mx-auto w-full flex flex-col`\}/)
    expect(CHAT_INPUT_SRC).not.toMatch(/className=\{`input-area [^`]*\b(relative|absolute|fixed|sticky)\b/)
    expect(CHAT_INPUT_SRC).toMatch(/data-testid="composer-context-shelf" className="glass-shelf pt-1 flex items-center gap-2 min-w-0" style=\{\{ \['--glass-shelf-h' as string\]: `\$\{shelfHeight\}px` \}\}/)
  })

  it('lets the follow-up chips keep their top and bottom hairline', () => {
    // The chip row is overflow-x:auto, which makes overflow-y auto too, so a row
    // exactly one chip tall clipped the glass hairline and the focus ring top and
    // bottom. Block-axis padding, cancelled by the negative margin, leaves room
    // at the same row height; the inline axis stays flush with the edge fades.
    expect(FOLLOW_UP_BAR_SRC).toMatch(/className=\{`flex \$\{CHIP_ROW_GAP\} overflow-x-auto items-end py-1 -my-1`\}/)
  })

  it('gives every solidified pane the same 1px --pane-edge outline', () => {
    // The material's edges live in the hidden layers, so a solid pane has no
    // edge of its own -- a white card on a white page vanished. One hairline of
    // --pane-edge as an inset outline, the same on the composer and on a chip;
    // only the composer's focus ring (pinned below) outranks it.
    // prefers-contrast paints its own 1px --text outline.
    for (const block of [/@supports not \(\(backdrop-filter[\s\S]*?\n\}/, /@media \(prefers-reduced-transparency: reduce\)\{[\s\S]*?\n\}/]) {
      const rule = INDEX_CSS.match(block)?.[0] ?? ''
      expect(rule, String(block)).toContain('.liquid-glass{ outline:1px solid var(--pane-edge) !important; outline-offset:-1px }')
      expect(rule, String(block)).not.toMatch(/focus-within\{[^}]*outline/)
      // That `!important` pane outline would swallow the app's keyboard ring on
      // the glass BUTTONS (chips, memory chip, jump pill), so each block
      // re-asserts the global `:focus-visible` ring -- the app's existing one,
      // which those buttons already wear in glass mode.
      expect(rule, String(block)).toContain('.liquid-glass:focus-visible{ outline:2px solid var(--accent) !important; outline-offset:var(--lg-focus-offset, 2px) !important }')
    }
  })

  it('offers an opt-in Translucent panels switch whose off state mirrors the OS fallback rule for rule', () => {
    // Glass is opt-in. The switch (Settings -> Display -> Appearance) keeps
    // data-reduce-transparency="on" on <html> until the user turns glass on;
    // index.css applies exactly the rules it applies under the OS's
    // prefers-reduced-transparency query. A media query and an attribute cannot
    // share a selector, so the block is mirrored -- and this pins that the two
    // bodies are the same rules, so one cannot drift from the other.
    const media = INDEX_CSS.match(/@media \(prefers-reduced-transparency: reduce\)\{\n([\s\S]*?)\n\}/)?.[1] ?? ''
    const mediaRules = media.split('\n').map(l => l.trim()).filter(Boolean)
    expect(mediaRules.length).toBeGreaterThan(3)
    const PREFIX = 'html[data-reduce-transparency="on"] '
    // The mirror lives inside `@media not (prefers-contrast: more)` (its
    // prefixed selectors would otherwise outrank the contrast block's), so
    // its lines are indented: trim before matching.
    const mirrorBlock = INDEX_CSS.match(/@media not \(prefers-contrast: more\)\{\n([\s\S]*?)\n\}/)?.[1] ?? ''
    const mirrored = mirrorBlock.split('\n').map(l => l.trim()).filter(l => l.startsWith(PREFIX))
    expect(mirrored.length).toBe(mediaRules.length)
    for (const [i, rule] of mediaRules.entries()) {
      // Every selector in a list gets the prefix, not just the first one.
      const [selectors, body] = rule.split(/\{(.+)/s).filter(Boolean)
      const expected = selectors.split(',').map(sel => PREFIX + sel.trim()).join(',') + '{' + body
      expect(mirrored[i]).toBe(expected)
    }
    // The bootstrap applies the stored choice before hydration (no flash) and
    // defaults to SOLID -- the attribute goes on unless the key says glass is
    // on, and an unreadable store counts as off; the hook owns it after, and
    // the Display panel shows the switch.
    expect(INDEX_HTML).toMatch(/var lg = false; try \{ lg = localStorage\.getItem\('mc-liquid-glass'\) === 'on'; \} catch \(e\) \{\}\n\s+if \(!lg\) document\.documentElement\.dataset\.reduceTransparency = 'on';/)
    expect(INDEX_HTML).not.toContain('mc-reduce-transparency')
    // On the Appearance card, right under the light/dark mode picker and beside
    // the live look preview (the first-run "Pick your look" layout), not at the
    // foot of the theme chips. The user-facing name is never the primitive's.
    expect(DISPLAY_PANEL_SRC).toMatch(/<LookPreview className="[^"]*" \/>\n\s+<div[^>]*>\n\s+<SettingsButtonGroup label=\{i18nT\('pages\.settings\.displayPanel\.mode'\)\}[\s\S]*?onChange=\{v => setTheme\(v as ModePreference\)\} \/>\n\s+<SettingsToggle\n\s+label=\{i18nT\('pages\.settings\.displayPanel\.translucent_panels'\)/)
    expect(DISPLAY_PANEL_SRC).toMatch(/<SettingsToggle\n\s+label=\{i18nT\('pages\.settings\.displayPanel\.translucent_panels'\)\}\n\s+description=\{i18nT\('components\.onboardingFlow\.translucent_panels_short_desc'\)\}\n\s+checked=\{liquidGlass\}\n\s+onChange=\{setLiquidGlass\}/)
    expect(DISPLAY_PANEL_SRC).not.toMatch(/liquid_glass/)
  })

  // Every glass surface, the session composer included, wears the neutral
  // `glass-shadow`, and the material does NOT change when a control inside it
  // has focus: no accent glow, no brighter tint, no deeper shadow (each read as
  // a second, paler box). The composer's one focus cue is a neutral ring on
  // the pane edge while its editor has focus, in every material. A pending
  // approval takes the shadow slot for its warm glow.
  it('rings the composer pane edge while its editor has focus, and changes nothing else', () => {
    expect(INDEX_CSS).toContain('.liquid-glass:has([data-composer-input]:focus-visible){ outline:2px solid color-mix(in srgb, var(--text-strong) 60%, transparent) !important; outline-offset:-2px !important }')
    // Specificity, not source order, keeps it over the solid blocks' `!important`
    // pane outline: (0,3,0) against at most (0,2,1) for the mirror's selector.
    expect(INDEX_CSS).not.toMatch(/html\[data-reduce-transparency="on"\] \.liquid-glass[^{]*:has\(/)
    expect(INDEX_CSS).toMatch(/\.glass-shadow \{ box-shadow: 0 0 18px rgba\(0, 0, 0, 0\.06\); transition: box-shadow 0\.18s ease; \}/)
    expect(INDEX_CSS).toMatch(/\[data-mode="dark"\] \.glass-shadow \{ box-shadow: 0 0 18px rgba\(0, 0, 0, 0\.30\); \}/)
    expect(INDEX_CSS).toMatch(/\.glass-shadow\.approval-glow \{ box-shadow: var\(--approval-shadow\); \}/)
    expect(INDEX_CSS).toMatch(/@media \(prefers-reduced-motion:reduce\)\{\.approval-glow\{animation:none;--glow-strength:\.6\}\}/)
    // No focus rule of any kind on the pane, and no focus form of any token.
    expect(INDEX_CSS).not.toMatch(/\.glass-shadow[^{]*:focus-within/)
    expect(INDEX_CSS).not.toContain('--glass-edge-focus')
    expect(INDEX_CSS).not.toContain('--glass-tint-focus')
    expect(INDEX_CSS).not.toContain('composer-halo')
    expect(INDEX_CSS).not.toMatch(/\.glass-shadow[^{]* \{[^}]*--accent/)
    expect(COMPOSER_SRCS.length).toBeGreaterThan(1)
    for (const src of COMPOSER_SRCS) {
      expect(src).not.toContain('composer-halo')
      expect(src).not.toContain('focus-within:border-accent')
    }
    // The Settings search bar follows the same rule: its boxed input keeps the
    // shared `focus-ring` shape but swaps the accent for a neutral border + halo.
    expect(SETTINGS_SEARCH_SRC).toMatch(/className="settings-search relative shrink-0"/)
    // The ring must stay a ring: 60% text over the border token clears 3:1 against the field in both polarities (Opus, round 2); --border-strong alone did not.
    expect(INDEX_CSS).toMatch(/\.settings-search \.focus-ring:focus-visible\{border-color:color-mix\(in srgb,var\(--text\) 60%,var\(--border\)\);\n\s+box-shadow:0 0 0 3px color-mix\(in srgb,var\(--text\) 22%,transparent\),0 0 20px rgba\(0,0,0,\.06\)\}/)
  })

  // There is ONE material: every dock surface is the primitive rendered as its
  // own element. The only per-call-site CSS is which tint step a pane is on,
  // and each step is a `--glass-tint` swap mixed on the host from the plain
  // tint of the thickness the host wears (`--glass-tint-step`), so an accent
  // chip on a thick pane is a thick accent, not a thin one.
  it('has no CSS copy of the material, only tint steps on the host', () => {
    expect(INDEX_CSS).not.toContain('glass-pane')
    // A hue modifier tints the light bands too, at the SAME share it tints the
    // body, mixed into the polarity's plain band: a white band on a purple pane
    // read as a white frame, not as light (issue #18314).
    expect(INDEX_CSS).toContain('.glass-accent { --glass-tint: color-mix(in srgb, var(--accent) 14%, var(--glass-tint-step)); --glass-band: color-mix(in srgb, var(--accent) 14%, var(--glass-band-plain)); }')
    expect(INDEX_CSS).toContain('.glass-warn { --glass-tint: color-mix(in srgb, var(--warn) 12%, var(--glass-tint-step)); --glass-band: color-mix(in srgb, var(--warn) 12%, var(--glass-band-plain)); }')
    // The top bar's readout capsule while the gateway is offline (shellHeader.tsx).
    expect(INDEX_CSS).toContain('.glass-danger { --glass-tint: color-mix(in srgb, var(--danger) 12%, var(--glass-tint-step)); --glass-band: color-mix(in srgb, var(--danger) 12%, var(--glass-band-plain)); }')
    // The neutral steps leave the band alone.
    expect(INDEX_CSS).toContain('.glass-faded { --glass-tint: color-mix(in srgb, var(--glass-tint-step) 55%, transparent); }')
    expect(INDEX_CSS).toContain('.glass-hover:hover { --glass-tint: color-mix(in srgb, var(--text) 8%, var(--glass-tint-step)); }')
    // No pre-mixed root tokens: a mix on :root would always be the thin step.
    expect(INDEX_CSS).not.toMatch(/--glass-(tint|band)-(accent|warn|danger|hover|faded):/)
  })

  // The material must solidify wherever the app's other glass does: reduced
  // transparency, increased contrast, and a Chromium built without
  // backdrop-filter (#1817) — otherwise the transcript would show through the
  // box the user is typing into and through every chip above it.
  it('solidifies the pane under every glass fallback rule', () => {
    for (const block of [/@supports not \(\(backdrop-filter[\s\S]*?\n\}/, /@media \(prefers-reduced-transparency: reduce\)\{[\s\S]*?\n\}/, /@media \(prefers-contrast: more\)\{[\s\S]*?\n\}/]) {
      const rule = INDEX_CSS.match(block)?.[0] ?? ''
      expect(rule, String(block)).toContain('.liquid-glass{ background:var(--bg-elevated) !important')
      // The hide rule names the primitive's own layer attribute, never
      // `aria-hidden`: the children render directly, so a decorative icon
      // (`<Lightbulb aria-hidden>` in TipCard) is a direct child too and an
      // `aria-hidden` selector would delete it with the layers.
      expect(rule, String(block)).toContain('.liquid-glass>[data-liquid-glass-layer]{ display:none !important }')
      expect(rule, String(block)).not.toContain('[aria-hidden="true"]{ display:none')
      // No focus-within rule in any solid block -- no 2px outline, no accent.
      // The composer's one focus ring lives outside these blocks (pinned above).
      expect(rule, String(block)).not.toMatch(/focus-within\{[^}]*var\(--accent\)/)
      expect(rule, String(block)).not.toMatch(/focus-within\{[^}]*outline:2px/)
    }
  })

  // The solid fallback fill is !important, so the picked chip and the incognito
  // chip must re-assert their hue on it or lose their only visible difference.
  it('keeps the accent and warn tints under the solidifying fallbacks', () => {
    for (const block of [/@supports not \(\(backdrop-filter[\s\S]*?\n\}/, /@media \(prefers-reduced-transparency: reduce\)\{[\s\S]*?\n\}/]) {
      const rule = INDEX_CSS.match(block)?.[0] ?? ''
      expect(rule, String(block)).toContain('.liquid-glass.glass-accent{ background:color-mix(in srgb, var(--accent) 14%, var(--bg-elevated)) !important }')
      expect(rule, String(block)).toContain('.liquid-glass.glass-warn{ background:color-mix(in srgb, var(--warn) 12%, var(--bg-elevated)) !important }')
    }
  })
})
