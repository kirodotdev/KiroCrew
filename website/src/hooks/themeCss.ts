/**
 * Theme CSS text: every builder, sanitizer and filter that produces the
 * stylesheet text `useTheme.tsx` injects.
 *
 * Split out of `useTheme.tsx` so the i18n lint does not read stylesheet text as
 * user-visible copy — the same named-boundary idiom as
 * `apps/spec-builder/inlineStyles.ts`, and this module is ignored by path in
 * `website/eslint.i18n.config.js`. The rest of
 * `useTheme.tsx` stays fully gated, which is the point of the split: the theme
 * picker's 19 display names live there and must keep being reported.
 *
 * The boundary is mechanical, not a judgement call: **nothing here touches the
 * DOM.** Every export is `string`/data in, `string` out. The `<style>` tags,
 * `document.head` writes and `style.setProperty` calls stay in `useTheme.tsx`,
 * so this module has no path to the screen at all — a literal added here can
 * only ever reach a CSS parser.
 *
 * Keep it that way. Any copy added to this file will NOT be reported by the
 * i18n gate; copy belongs in the catalog and its render site belongs in a
 * gated module.
 */

import { sanitizeCssValue } from '../lib/cssSanitize'
import { parseCssColor, relativeLuminance } from '../lib/iconContrast'
import { sliceCodePoints } from '../utils/codePoints'
import type { SidePanelTileHue } from '../components/SidePanelLayout'
import type { CustomThemeData } from './useTheme'

// Allowlist of allowed CSS custom property names for themes.
// Only these variables will be injected — unknown keys are silently dropped.
export const ALLOWED_CSS_VARS = new Set([
  '--bg', '--bg-accent', '--bg-elevated', '--bg-hover',
  '--card', '--card-fg', '--card-hl',
  '--panel', '--panel-strong', '--chrome',
  '--text', '--text-strong', '--muted', '--muted-strong', '--muted-fg',
  '--border', '--border-strong', '--border-hover',
  '--accent', '--accent-fg', '--accent-hover', '--accent-subtle',
  '--accent-glow', '--ring',
  '--ok', '--ok-fg', '--ok-subtle', '--warn', '--warn-fg', '--warn-subtle',
  '--danger', '--danger-fg', '--danger-subtle', '--info', '--info-fg',
  '--aim', '--aim-fg', '--aim-subtle',
  '--clarify', '--clarify-subtle',
  '--json-key', '--json-str', '--json-num', '--json-bool',
  '--diff-add', '--diff-add-text',
  '--diff-del', '--diff-del-text',
  '--diff-hunk', '--diff-hunk-text', '--diff-meta-text',
  '--shadow-sm', '--shadow-md', '--shadow-lg',
  // Terminal ANSI hues a theme may override; the other fourteen entries the
  // built-in terminal needs are derived from --bg / --text / --danger / --ok /
  // --warn / --info above. --term-bg / --term-fg / --term-cursor /
  // --term-selection let a pack colour the terminal surface independently of the
  // agent chat; each falls back to --bg / --text / --accent / --accent-subtle
  // when a pack omits it. Kept in sync with _THEME_CSS_VARS on the backend
  // (TestAllowlistParity asserts the two sets are equal).
  '--term-magenta', '--term-cyan',
  '--term-bg', '--term-fg', '--term-cursor', '--term-selection',
  // The lit top/bottom band of the Liquid Glass panes; never derived, so a pack
  // that omits it keeps liquid-glass.css's polarity default.
  '--glass-band-plain',
])

/**
 * Positive-allowlist CSS value sanitizer lives in src/lib/cssSanitize.ts so
 * WidgetFrame and any other surface that serializes theme vars uses the same
 * filter. See that file for the security rationale.
 */
const escapeCssValue = sanitizeCssValue

/**
 * The syntax/diff colours an omitted-token pack falls back to, per polarity:
 * `token: [light-palette value, dark-palette value]`.
 *
 * These are a SECOND spelling of the built-in kiro palette — the first is
 * `src/index.css`, whose default dark block and `[data-theme="light"]` block
 * carry the same eleven pairs. This module cannot read a stylesheet (nothing
 * here touches the DOM, see the file header), so the copy is unavoidable; what
 * is avoidable is the copy going stale. `themePackTokenFallback.test.ts` parses
 * those two `index.css` blocks at test time and fails if any pair here disagrees,
 * so retuning a default in the CSS cannot silently strand every sparse pack on
 * the old set. Change one, the test names the other.
 */
export const DESIGNED_TOKEN_FALLBACKS: Record<string, [string, string]> = {
  '--json-key': ['#001080', '#9CDCFE'],
  '--json-str': ['#A31515', '#CE9178'],
  '--json-num': ['#098658', '#B5CEA8'],
  '--json-bool': ['#0000FF', '#569CD6'],
  '--diff-add': ['rgba(22,163,74,.12)', 'rgba(46,160,67,.15)'],
  '--diff-add-text': ['#1a7f37', '#7ee787'],
  '--diff-del': ['rgba(220,38,38,.12)', 'rgba(248,81,73,.15)'],
  '--diff-del-text': ['#cf222e', '#ffa198'],
  '--diff-hunk': ['rgba(4,117,88,.12)', 'rgba(4,117,88,.2)'],
  '--diff-hunk-text': ['#065f46', '#6ee7b7'],
  '--diff-meta-text': ['#1f2328', '#e6edf3'],
}

/**
 * Colour parsing and luminance come from `lib/iconContrast`, which already
 * handles every form that reaches us (3/4/6/8-digit hex, `rgb()`/`rgba()`,
 * `color(srgb …)`, `transparent`) and is already consumed elsewhere in the tree.
 * A private parser here would have been the fourth. Only the opacity gate and the
 * mixing are local, because only this module needs them.
 *
 * Importing it does not break this module's no-DOM boundary: `iconContrast` has
 * no module-level side effects, and every DOM call inside it lives in a function
 * this file never calls.
 */
type Rgb = { r: number; g: number; b: number }

/**
 * The parsed colour, but only when it is fully opaque.
 *
 * A translucent colour's rendered appearance depends on whatever is behind it,
 * which is not knowable here: reading `rgba(0,0,0,.15)` as opaque black would
 * pick a white foreground for a fill that actually renders pale, i.e. invisible
 * text. Refusing is the only honest answer.
 */
function opaque(value: string): Rgb | null {
  const c = parseCssColor(value)
  if (!c || c.a < 1) return null
  // A browser clamps an out-of-gamut channel; `parseCssColor` hands back the raw
  // number, and `rgb(300 300 300)` passes the value sanitizer (char allowlist +
  // function denylist). Unclamped, `mixHex`'s `.toString(16)` yields a THREE-digit
  // chunk — `(300).toString(16)` === '12c' — so `--card:#12c12c12c` is emitted: a
  // valid hash-token that is not a colour, which every surface reading it silently
  // drops back to its inherited (dark) value. A negative channel breaks the same
  // way, with a `-` inside the hex. Clamp at the one place both the mixing and the
  // luminance paths read.
  const clamp = (n: number) => Math.min(255, Math.max(0, n))
  return { r: clamp(c.r), g: clamp(c.g), b: clamp(c.b) }
}

/** WCAG relative luminance of an OPAQUE colour, or `null` for anything else. */
function hexLuminance(value: string): number | null {
  const c = opaque(value)
  return c ? relativeLuminance(c.r, c.g, c.b) : null
}

/**
 * `pct`% of `a` mixed into `b`, in sRGB, as `#rrggbb`.
 *
 * Both ends must be opaque: mixing a translucent `--bg` would bake in a colour
 * the pack never actually renders.
 */
function mixHex(a: string, b: string, pct: number): string | null {
  const [x, y] = [opaque(a), opaque(b)]
  if (!x || !y) return null
  const w = pct / 100
  const ch = (p: number, q: number) =>
    Math.round(p * w + q * (1 - w)).toString(16).padStart(2, '0')
  return `#${ch(x.r, y.r)}${ch(x.g, y.g)}${ch(x.b, y.b)}`
}

/**
 * `variables.json` requires only `--bg`, `--text` and `--accent` per block, so a
 * pack may legitimately declare three of the 61 allowlisted tokens. Every token
 * it leaves out inherits from `index.css`'s bare `:root`, and that selector
 * carries the DARK palette (`:root,[data-theme="dark"],[data-theme="amber-dark"]`)
 * — there is no light counterpart. A pack with a light `--bg` therefore renders
 * dark-mode surfaces and secondary text under its own light palette: `--card`
 * inherits `#181b22`, so its own dark `--text` lands on a dark card at 1.22:1,
 * and `--muted-fg` inherits the dark palette's `#000`.
 *
 * So fill the gaps HERE, where the pack's own palette is known, rather than
 * leaving a mode-blind inherit. Only tokens the pack omitted are emitted, so a
 * pack that declares a value always keeps it, and only `custom-*` selectors are
 * ever written — no built-in theme's palette is touched.
 *
 * Surfaces and borders are small steps from `--bg` TOWARD `--text`. That
 * direction is what makes them polarity-safe: a step lands between the two in
 * either polarity, so text keeps nearly the full `--text`-on-`--bg` contrast on
 * every one of them. A foreground that sits on a saturated fill is chosen by
 * that fill's luminance.
 *
 * The mixing is done HERE, in TypeScript, and emitted as concrete hex rather
 * than as a `color-mix()` expression. Tailwind wraps a token in its own
 * `color-mix(in oklab, …)` to build the `/40`-style alpha utilities, and a
 * nested `color-mix` argument does not survive that — the utility drops back to
 * an inherited colour, which is the very failure being fixed. See
 * `test/ThemeAlphaModifiers.test.tsx` for the same hazard from the other side.
 */
function derivedDefaults(vars: Record<string, string>): string {
  const has = (k: string) => typeof vars[k] === 'string' && escapeCssValue(vars[k]) !== ''
  const out: string[] = []
  const put = (k: string, v: string | null) => { if (v && !has(k)) out.push(`${k}:${v}`) }

  // SANITIZE ONCE, HERE. `buildVars` runs every value it emits through
  // `escapeCssValue`, and these two are the same untrusted pack input: a
  // `themes/<slug>.json` can be written to disk directly, bypassing install
  // validation, and the theme-detail route hands the raw file back. Copying
  // `--text` verbatim into `--text-strong` would let a value like
  // `#000;}html{filter:invert(1)` close the `[data-theme="custom-…"]` block and
  // apply page-wide, because every custom theme's CSS is injected into
  // `document.head` on boot regardless of which theme is selected.
  //
  // The sanitizer returns '' for a rejected value, so a hostile pack loses the
  // derived ramp instead of gaining an injection point: `step()` cannot parse ''
  // and every `put` below is skipped. Fail-closed is the right end state — the
  // pack still renders, just on the pre-existing inherit.
  const bg = escapeCssValue(vars['--bg'] ?? '')
  const text = escapeCssValue(vars['--text'] ?? '')
  // The three tokens below COPY --bg/--text rather than mixing them, so they need
  // the opacity check the mixing path gets for free from `mixHex`. Copying a
  // translucent --bg into --muted-fg would put a see-through foreground on a
  // --muted fill that - its own ramp having been skipped - is still the inherited
  // dark one: the same invisible-text outcome, one step removed.
  const bgSolid = opaque(bg) ? bg : ''
  const textSolid = opaque(text) ? text : ''
  // A --bg/--text in a form parseHex rejects cannot be mixed arithmetically.
  // Emitting a guess would be worse than the inherit, so the ramp is skipped and
  // only the luminance picks below (which need just the one fill) still apply.
  const step = (pct: number) => mixHex(text, bg, pct)

  put('--card', step(4))
  put('--bg-elevated', step(6))
  put('--chrome', step(6))
  put('--bg-accent', step(8))
  put('--panel', step(8))
  put('--bg-hover', step(10))
  put('--card-hl', step(10))
  put('--panel-strong', step(12))
  put('--border', step(14))
  put('--border-strong', step(22))
  put('--border-hover', step(30))

  // Secondary/tertiary text, and the emphasis step above --text. 75% is the
  // floor that still clears AA against the `--card` step above; a lighter mix
  // reads as better hierarchy and fails the contrast it exists to carry.
  put('--muted', step(75))
  put('--muted-strong', step(85))
  put('--text-strong', textSolid || null)
  put('--card-fg', textSolid || null)
  // Text ON a --muted fill. --muted is a mix biased toward --text, so --bg is the
  // contrasting end in either polarity — but only when that mix actually happened.
  // With an unparseable --text the ramp above is skipped and --muted stays the
  // inherited DARK fill, so copying the pack's own --bg onto it would be a
  // light-on-light guess. Gate on the same value the ramp needs.
  put('--muted-fg', textSolid ? bgSolid || null : null)

  // Text on a saturated fill: black or white, whichever the fill can carry.
  for (const [fg, fill] of [    ['--accent-fg', '--accent'],
    ['--ok-fg', '--ok'],
    ['--warn-fg', '--warn'],
    ['--danger-fg', '--danger'],
    ['--info-fg', '--info'],
    ['--aim-fg', '--aim'],
  ]) {
    if (has(fg) || !has(fill)) continue
    const lum = hexLuminance(escapeCssValue(vars[fill]))
    if (lum === null) continue
    // 0.179 is where black and white meet: (L+.05)/.05 == 1.05/(L+.05) at
    // L = sqrt(1.05*0.05) - 0.05, and both sides are then 4.58:1. Picking the
    // midpoint 0.5 instead would hand white to a mid-tone fill it cannot carry
    // (#e67e22 is 2.85:1 against white but 7.37:1 against black).
    out.push(`${fg}:${lum > 0.179 ? '#000' : '#fff'}`)
  }

  // Syntax, diff and search-highlight colours cannot be mixed from the palette —
  // they are a designed set, not a ramp. But leaving them to inherit re-creates
  // the bug one layer up: they are DARK-theme values, and the surfaces above are
  // now derived light, so JSON and diff text would render light-pastel on light.
  // Before this function existed, an inherited dark card made them readable; the
  // surface fix alone would make those two views worse, not better.
  //
  // So fall back to the built-in theme's own set for the matching polarity. That
  // needs no computation — the same eleven pairs are spelled in `index.css` for
  // both modes, and `DESIGNED_TOKEN_FALLBACKS` below is a second spelling of them
  // kept honest by a parity test rather than by trust — and it keeps the
  // omitted-only rule: a pack that declares any of these keeps its own. Polarity
  // is read from the pack's `--bg`, not from which block we are building, because
  // a pack may legitimately ship a dark `light` block.
  //
  // Gated on `textSolid` as well: with an unparseable `--text` the ramp above was
  // skipped, so `--card`/`--panel` stay the inherited DARK values and emitting the
  // LIGHT designed set would land dark syntax and diff text on dark surfaces —
  // strictly worse than the pre-derivation inherit, which at least matched. The
  // palette is therefore either uniformly derived or uniformly inherited.
  const bgLum = textSolid ? hexLuminance(bg) : null
  if (bgLum !== null) {
    const lightSide = bgLum > 0.179
    for (const [token, [onLight, onDark]] of Object.entries(DESIGNED_TOKEN_FALLBACKS)) {
      put(token, lightSide ? onLight : onDark)
    }
  }

  return out.length ? out.join(';') + ';' : ''
}

/**
 * Build a custom theme's dark + light CSS variable blocks.
 *
 * `slug` must ALREADY be sanitized — `safeSlug` is the one sanitization site, so
 * the `[data-theme]` selector here and the `<style>` element id the caller
 * derives can never disagree. Returns '' for an empty slug (nothing to paint).
 */
export function buildCustomThemeCss(slug: string, theme: CustomThemeData): string {
  if (!slug) return ''

  const buildVars = (vars: Record<string, string>) =>
    Object.entries(vars)
      .filter(([k]) => ALLOWED_CSS_VARS.has(k))
      .map(([k, v]): [string, string] => [k, escapeCssValue(v)])
      .filter(([, v]) => v !== '')  // drop entries with empty/rejected values
      .map(([k, v]) => `${k}:${v}`)
      .join(';')

  // Static defaults (not user-controlled). Both font stacks read the role tokens
  // first: this block sits on the same [data-theme] selector a pack's font CSS
  // targets, so hardcoding the built-in families here would out-specify :root and
  // strand a pack's own faces. An unfilled role falls through to Kiro Crew's stack.
  const darkDefaults =
    '--font-body:var(--theme-font-sans, var(--script-fallbacks),\'Space Grotesk\',-apple-system,BlinkMacSystemFont,sans-serif);' +
    '--mono:var(--theme-font-mono, var(--script-fallbacks-mono),\'JetBrains Mono\',ui-monospace,SFMono-Regular,monospace);' +
    '--radius-sm:6px;--radius-md:8px;--radius-lg:12px;--radius-xl:16px;' +
    'color-scheme:dark;'
  const lightDefaults =
    '--font-body:var(--theme-font-sans, var(--script-fallbacks),\'Space Grotesk\',-apple-system,BlinkMacSystemFont,sans-serif);' +
    '--mono:var(--theme-font-mono, var(--script-fallbacks-mono),\'JetBrains Mono\',ui-monospace,SFMono-Regular,monospace);' +
    '--radius-sm:6px;--radius-md:8px;--radius-lg:12px;--radius-xl:16px;' +
    'color-scheme:light;'

  const darkCss = buildVars(theme.dark)
  const lightCss = buildVars(theme.light)

  // Gap-fill sits BETWEEN the pack's own vars and the static defaults. It only
  // emits tokens the pack omitted, so ordering cannot shadow a declared value.
  const darkDerived = derivedDefaults(theme.dark)
  const lightDerived = derivedDefaults(theme.light)

  return (
    `[data-theme="custom-${slug}-dark"]{${darkCss};${darkDerived}${darkDefaults}}\n` +
    `[data-theme="custom-${slug}-light"]{${lightCss};${lightDerived}${lightDefaults}}` +
    (theme.settingsTiles === 'palette' ? `\n${settingsTileCss(slug)}` : '')
  )
}

/**
 * The palette role each Settings tile hue takes in a pack that sets
 * `"settingsTiles": "palette"` in its theme.json. Nine hues share seven roles:
 * teal joins blue on `--info`, and pink joins purple on `--aim`. Each glyph takes
 * the same role's `-fg` ink, the pair the pack's filled buttons already paint.
 */
export const SETTINGS_TILE_ROLES: Readonly<Record<SidePanelTileHue, string>> = {
  gray: '--muted',
  blue: '--info',
  teal: '--info',
  green: '--ok',
  indigo: '--accent',
  orange: '--warn',
  pink: '--aim',
  purple: '--aim',
  red: '--danger',
}

/**
 * The rule that maps a pack's Settings tiles onto its palette. It matches the
 * tile element itself (`data-icon-tile`, set by `SidePanelLayout`), so it
 * outranks the fixed hues the tile inherits from `liquid-glass.css`, and a
 * `--tile-*` hue read anywhere else (the global-memory avatar in
 * `MemoryStoreCard` paints `--tile-blue`) keeps its fixed value. `slug` must
 * already be sanitized, as for `buildCustomThemeCss`.
 */
function settingsTileCss(slug: string): string {
  const decls = Object.entries(SETTINGS_TILE_ROLES)
    .map(([hue, role]) => `--tile-${hue}:var(${role});--tile-${hue}-fg:var(${role}-fg)`)
    .join(';')
  return (
    `[data-theme="custom-${slug}-dark"] [data-icon-tile],` +
    `[data-theme="custom-${slug}-light"] [data-icon-tile]{${decls}}`
  )
}

// ── Level 1 (branded) asset paths ──

/** The backend asset route for one installed theme pack. */
export const assetBase = (slug: string) => `/api/theme/${encodeURIComponent(slug)}/assets`
/** Reduce a theme slug to the chars that are safe in a CSS selector and an element id. */
export const safeSlug = (slug: string) => slug.replace(/[^a-z0-9-]/g, '')
const _safeFamily = (f: string) => f.replace(/[^A-Za-z0-9 _-]/g, '')
// Sanitize a branding asset relative path (e.g. "branding/logo.svg"): allow only
// safe chars, reject traversal/absolute. Defense-in-depth on top of the backend
// asset route's own path-containment; returns '' when unusable.
export const safeAssetPath = (p: string): string => {
  const cleaned = (p || '').replace(/[^a-z0-9./_-]/gi, '')
  if (!cleaned || cleaned.startsWith('/') || cleaned.split('/').includes('..')) return ''
  return cleaned
}

/** A `url()` CSS VALUE addressing one asset in an installed pack, for a custom property. */
export const assetUrlValue = (slug: string, rel: string) => `url('${assetBase(slug)}/${rel}')`

/** The font families a pack's @font-face rules declare, as `buildThemeFontCss` writes them. */
export function themeFontFamilies(theme: CustomThemeData): string[] {
  return (theme.assets?.fonts || []).map((f) => _safeFamily(f.family || '')).filter(Boolean)
}

/**
 * Build @font-face rules + the role font tokens for an installed theme, scoped to
 * that theme's data-theme selectors. Returns '' when no declared face is usable,
 * so the caller injects no stylesheet at all.
 *
 * A pack tags each face with a role: `sans` faces fill `--theme-font-sans`,
 * `mono` faces fill `--theme-font-mono`. Those tokens are what the Font Family
 * preference reads through, which is what keeps the routing honest — a Sans
 * selection picks up the pack's proportional face, a Mono selection picks up its
 * monospace face, System stays on the OS face because it reads no token, and an
 * unfilled role falls back to Kiro Crew's own stack. Writing `--font-body`
 * directly here instead would be unreachable: the preference applies it as an
 * inline style on the same <html> element, and inline outranks any selector.
 *
 * `slug` must already be sanitized (see `buildCustomThemeCss`).
 */
export function buildThemeFontCss(slug: string, theme: CustomThemeData): string {
  const fonts = theme.assets?.fonts || []
  const faces: string[] = []
  // Track, per role, the family of the FIRST face that actually made it into the
  // stylesheet — an earlier entry may have been skipped (bad family/src/format),
  // in which case keying a token off it would name a family with no @font-face
  // behind it.
  const firstEmitted: { sans: string; mono: string } = { sans: '', mono: '' }
  for (const f of fonts) {
    const fam = _safeFamily(f.family || '')
    const file = (f.src || '').replace(/[^a-z0-9./_-]/gi, '')
    if (!fam || !file.startsWith('styles/fonts/')) continue
    const fmt = file.endsWith('.woff2') ? 'woff2' : file.endsWith('.ttf') ? 'truetype' : ''
    if (!fmt) continue
    const weight = typeof f.weight === 'number' && f.weight >= 100 && f.weight <= 900 ? f.weight : 400
    const style = f.style === 'italic' ? 'italic' : 'normal'
    const role = f.role === 'mono' ? 'mono' : 'sans'
    faces.push(
      `@font-face{font-family:'${fam}';` +
        `src:url('${assetBase(slug)}/${file}') format('${fmt}');` +
        `font-weight:${weight};font-style:${style};font-display:swap;}`
    )
    if (!firstEmitted[role]) firstEmitted[role] = fam
  }
  if (!faces.length) return ''
  const tokens: string[] = []
  if (firstEmitted.sans) {
    tokens.push(`--theme-font-sans:'${firstEmitted.sans}',var(--script-fallbacks),'Space Grotesk',-apple-system,BlinkMacSystemFont,sans-serif;`)
  }
  if (firstEmitted.mono) {
    tokens.push(`--theme-font-mono:'${firstEmitted.mono}',var(--script-fallbacks-mono),'JetBrains Mono',ui-monospace,SFMono-Regular,monospace;`)
  }
  if (!tokens.length) return faces.join('\n')
  return (
    faces.join('\n') +
    `\n[data-theme="custom-${slug}-dark"],[data-theme="custom-${slug}-light"]{` +
    tokens.join('') +
    '}'
  )
}

// ── §4.2/§5.1 runtime positive-selector scoper ──
// A selector group from overrides.css is kept only if EVERY selector, after
// stripping one optional leading [data-theme="…"] / html[data-theme…] scoping
// prefix, targets an allowlisted surface: an element in _ALLOWED_ELEMENTS or a
// class in _ALLOWED_CLASSES (optionally with extra
// chained classes/pseudo-classes on the SAME base — no descendant/child/sibling
// combinators, no ids/attribute selectors, never the forbidden set).
const _ALLOWED_ELEMENTS = new Set(['', 'body', 'button']) // blocks iframe/script/div/…
const _ALLOWED_CLASSES = new Set([
  'topbar',
  'rail',
  'chat-box',
  'chat-container',
  'sidebar',
  'message-bubble',
  'input-area',
  'code-block',
])
const _FORBIDDEN_CLASSES = new Set(['token', 'credential'])

/** True if a single selector targets an allowlisted surface. */
function _selectorAllowed(sel: string): boolean {
  let s = sel.trim()
  if (!s) return false
  // Strip one optional leading scoping prefix: [data-theme…] or html[data-theme…].
  s = s.replace(/^(?:html)?\s*\[data-theme[^\]]*\]\s*/i, '').trim()
  if (!s) return false
  // No descendant/child/sibling combinators may remain in the compound.
  if (/[\s>+~]/.test(s)) return false
  // No ids or (remaining) attribute selectors — blocks #app-root and [data-auth].
  if (s.includes('#') || s.includes('[')) return false
  // Leading element (optional) followed by chained .class / :pseudo / ::pseudo.
  const m = /^([a-zA-Z][\w-]*)?((?:\.[\w-]+|::?[\w-]+(?:\([^)]*\))?)*)$/.exec(s)
  if (!m) return false
  const element = (m[1] || '').toLowerCase()
  if (!_ALLOWED_ELEMENTS.has(element)) return false
  const classes = new Set<string>()
  const pseudoEls = new Set<string>()
  const tokRe = /(\.[\w-]+)|(::?[\w-]+(?:\([^)]*\))?)/g
  let t: RegExpExecArray | null
  while ((t = tokRe.exec(m[2] || '')) !== null) {
    if (t[1]) {
      classes.add(t[1].slice(1).toLowerCase())
    } else if (t[2]) {
      const dbl = t[2].startsWith('::')
      const name = t[2].replace(/^::?/, '').replace(/\(.*$/, '').toLowerCase()
      if (dbl || name === 'before' || name === 'after') pseudoEls.add(name)
      // single-colon pseudo-classes (:hover, :focus, …) are tolerated / ignored
    }
  }
  for (const c of classes) if (_FORBIDDEN_CLASSES.has(c)) return false
  if (element === 'body') {
    // Only bare body / body::before / body::after (single-colon tolerated).
    if (classes.size) return false
    for (const p of pseudoEls) if (p !== 'before' && p !== 'after') return false
    return true
  }
  if (element === 'button') return classes.has('primary')
  // Class-based surfaces (element === ''): allowed if any base class is present.
  for (const c of classes) if (_ALLOWED_CLASSES.has(c)) return true
  return false
}

/** True if a comma selector group is kept (every selector must pass). */
function _groupAllowed(group: string): boolean {
  const parts = group.split(',')
  return parts.length > 0 && parts.every((p) => _selectorAllowed(p))
}

/**
 * Filter an overrides.css string to allowlisted rules only. Top-level rules
 * whose selector group passes are emitted verbatim; @media blocks are recursed
 * into (wrapper preserved, inner filtered); every other at-rule is dropped.
 */
// Declaration-body denylist — mirrors the backend `_THEME_CSS_DENY_RE`
// (theme_validate.py). Non-global (no /g) so repeated `.test()` is stateless.
// Applied to KEPT rules' bodies so the runtime boundary is fail-closed for
// declarations, not just selectors.
const _DECL_DENY_RE =
  /@import|expression\s*\(|javascript:|-moz-binding|url\s*\(\s*['"]?\s*(?:https?:)?\/\//i
const _DECL_DENY_ALL_RE = new RegExp(_DECL_DENY_RE.source, 'gi')

// Mirror of the backend `_css_external_image_set`: image-set() takes a bare
// STRING as an image URL, with no url( in front. Its argument is walked with
// parentheses balanced at any depth (a gradient holding a color function before the
// string) and strings skipped whole; an http(s) or protocol-relative string is
// external, and so is a var() (its string is set elsewhere and substituted
// here). data: and pack-relative strings stay allowed.
// Sticky: matched only where the scan stands, so the walk stays linear.
const _IMAGE_SET_RE = /image-set\s*\(/iy
// The URL parser drops every ASCII tab, LF and CR in a URL and leading C0
// controls and spaces, so `"ht\9tps://…"` (a decoded tab) is `https://…`.
const _EXTERNAL_STRING_RE = /^['"][\s\x00-\x20]*(?:https?:)?\/\//i
function _skipQuoted(text: string, i: number): number {
  const q = text[i]
  i++
  while (i < text.length && text[i] !== q) {
    // An unescaped newline ends a CSS string (a bad string), so the text after it
    // is CSS again, not hidden inside the string. Mirrors `_css_skip_quoted`.
    if (text[i] === '\n' || text[i] === '\r' || text[i] === '\f') return i
    i += text[i] === '\\' ? 2 : 1
  }
  return i + 1
}

/** `text` with each closed comment outside a string replaced by `repl`. A `/*`
 *  inside a quoted value (`content:"src/*.ts"`) is text, as a CSS tokenizer
 *  reads it; strings end as `_skipQuoted` ends them, a backslash outside a
 *  string escapes the next char, and an unclosed `/*` is left as text. Mirrors
 *  the backend `_css_comment_spans`. */
function _stripComments(text: string, repl: string): string {
  let out = ''
  let at = 0
  let i = 0
  const n = text.length
  while (i < n) {
    const c = text[i]
    if (c === '\\') {
      i += 2 // an escaped char (`owner\'s`) is text: no quote, no comment
    } else if (c === '"' || c === "'") {
      i = _skipQuoted(text, i)
    } else if (c === '/' && text[i + 1] === '*') {
      const end = text.indexOf('*/', i + 2)
      if (end === -1) break
      out += text.slice(at, i) + repl
      i = at = end + 2
    } else {
      i++
    }
  }
  return out + text.slice(at)
}

/** Index just past a `url(...)` token starting at `text[i]` (string-aware), or
 *  `i` when none starts there. Mirrors the backend `_css_skip_url`: an unquoted
 *  data URL may hold `{`, `}` and `;` that are not CSS structure. */
function _skipUrl(text: string, i: number): number {
  if (text.slice(i, i + 4).toLowerCase() !== 'url(') return i
  let j = i + 4
  let depth = 1
  while (j < text.length && depth > 0) {
    const c = text[j]
    if (c === '\\') {
      j += 2
      continue
    }
    if (c === '"' || c === "'") {
      j = _skipQuoted(text, j)
      continue
    }
    if (c === '(') depth++
    else if (c === ')') depth--
    j++
  }
  return j
}

// Mirror of the backend `_css_bad_token`: a bad string (an unescaped newline
// inside quotes) or a bad url (a `(`, quote or inner whitespace in an unquoted
// url()) makes the browser recover at a different point than these scans, and an
// escape-spelled `image-set` name hides from the literal match. None occurs in
// working CSS, so a sheet holding one is dropped whole.
const _IDENT_RUN_RE = /(?:[\w-]|\\[0-9a-fA-F]{1,6}[ \t\n\r\f]?|\\[^\n\r\f0-9a-fA-F])+/y
const _WS = ' \t\n\r\f'
function _badToken(text: string): boolean {
  const n = text.length
  let i = 0
  while (i < n) {
    const c = text[i]
    if (c === '"' || c === "'") {
      let j = i + 1
      while (j < n && text[j] !== c) {
        if (text[j] === '\n' || text[j] === '\r' || text[j] === '\f') return true
        j += text[j] === '\\' ? 2 : 1
      }
      if (j >= n) return true
      i = j + 1
      continue
    }
    // Closed comments are already stripped, so this one runs to the end of the
    // sheet; the browser drops that text, these checks would read it.
    if (c === '/' && text[i + 1] === '*') return true
    if ((c === 'u' || c === 'U') && text.slice(i, i + 4).toLowerCase() === 'url(') {
      let j = i + 4
      while (j < n && _WS.includes(text[j])) j++
      if (j < n && (text[j] === '"' || text[j] === "'")) {
        i = j
        continue
      }
      while (j < n && text[j] !== ')') {
        const ch = text[j]
        if (ch === '\\') {
          // A whole escape: up to six hex digits and the one whitespace that may
          // end them (`lo\67 o.svg` is `logo.svg`), or one char.
          const esc = /^\\(?:[0-9a-fA-F]{1,6}[ \t\n\r\f]?|[\s\S])/.exec(text.slice(j, j + 9))
          j += esc ? esc[0].length : 2
          continue
        }
        if (_WS.includes(ch)) {
          let k = j
          while (k < n && _WS.includes(text[k])) k++
          if (k < n && text[k] !== ')') return true
          j = k
          continue
        }
        if (ch === '(' || ch === '"' || ch === "'" || ch.charCodeAt(0) < 0x20) return true
        j++
      }
      i = j + 1
      continue
    }
    _IDENT_RUN_RE.lastIndex = i
    const m = _IDENT_RUN_RE.exec(text)
    if (m && m[0].length) {
      const end = i + m[0].length
      if (m[0].includes('\\')) {
        const name = _decodeCssEscapes(m[0])
        const calls = text[end] === '('
        if (calls && name.toLowerCase().endsWith('image-set')) return true
        // The browser decodes the name first, so `\75rl(` is a url token; and an
        // escaped quote or brace is plain text to it, while the block scanners
        // read it as a string or rule boundary. Mirrors `_css_bad_token`.
        if (calls && name.toLowerCase() === 'url') return true
        if (/["'{}]/.test(name)) return true
      }
      i = end
      continue
    }
    i++
  }
  return false
}

function _externalImageSet(text: string): boolean {
  let k = 0
  while (k < text.length) {
    const ch = text[k]
    if (ch === '\\') {
      k += 2 // an escaped char (`a\"`) is text, not a string opener
      continue
    }
    if (ch === '"' || ch === "'") {
      k = _skipQuoted(text, k)
      continue
    }
    _IMAGE_SET_RE.lastIndex = k
    const m = ch === 'i' || ch === 'I' ? _IMAGE_SET_RE.exec(text) : null
    if (!m || m.index !== k) {
      k++
      continue
    }
    let i = k + m[0].length
    k = i
    let depth = 1
    while (i < text.length && depth > 0) {
      const c = text[i]
      if (c === '\\') {
        i += 2
        continue
      }
      if (c === '"' || c === "'") {
        const end = _skipQuoted(text, i)
        // Decode the string's own escapes; its boundaries come from the raw text.
        const url = _decodeCssEscapes(text.slice(i, end)).replace(/[\t\n\r]/g, '')
        if (_EXTERNAL_STRING_RE.test(url)) return true
        i = end
        continue
      }
      if ((c === 'v' || c === 'V') && text.slice(i, i + 4).toLowerCase() === 'var(') return true
      if (c === '(') depth++
      else if (c === ')') depth--
      i++
    }
  }
  return false
}

/** CSS Nesting: `&` is the parent selector; an inner selector without `&` is a
 *  descendant of the parent (`.x` inside `.topbar` is `.topbar .x`). */
// Each nesting level multiplies the selector list and copies the parent once per
// `&`; past either cap the rule is dropped (the backend refuses the pack). No
// legit pack comes near them.
const _NESTED_SELECTOR_CAP = 256
const _NESTED_SELECTOR_TEXT_CAP = 16 * 1024

function _resolveNested(parents: string[], prelude: string): string[] | null {
  const parts = prelude.split(',')
  if (parents.length * parts.length > _NESTED_SELECTOR_CAP) return null
  // Projected size before any string is built.
  let total = 0
  for (const p of parents)
    for (const s of parts) {
      const amps = s.split('&').length - 1
      total += amps ? s.length + amps * (p.length - 1) : p.length + 1 + s.length
    }
  if (total > _NESTED_SELECTOR_TEXT_CAP) return null
  const out: string[] = []
  for (const p of parents)
    for (const s of parts) {
      const sel = s.trim()
      out.push(sel.includes('&') ? sel.split('&').join(p.trim()) : `${p.trim()} ${sel}`)
    }
  return out
}

/** Index of the last `;` outside strings and brackets, or -1. A `;` in a data
 *  URL (`url(data:…;base64,…)`) belongs to its value, not to a boundary. */
function _lastTopLevelSemicolon(s: string): number {
  let depth = 0
  let last = -1
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (c === '"' || c === "'") {
      i++
      while (i < s.length && s[i] !== c) i += s[i] === '\\' ? 2 : 1
    } else if (c === '(' || c === '[') depth++
    else if ((c === ')' || c === ']') && depth > 0) depth--
    else if (c === ';' && depth === 0) last = i
  }
  return last
}

/** True if `s` holds a `{` outside quoted strings (a nested rule). */
function _hasTopLevelBrace(s: string): boolean {
  for (let i = 0; i < s.length; ) {
    const c = s[i]
    if (c === '"' || c === "'") i = _skipQuoted(s, i)
    else if ((c === 'u' || c === 'U') && _skipUrl(s, i) !== i) i = _skipUrl(s, i)
    else if (c === '{') return true
    else i++
  }
  return false
}

// Evasion normalization: a browser decodes CSS
// `\`-escapes during tokenization, so `\75 rl(` becomes `url(`. Comments are
// already stripped globally below. Decode escapes and run the denylist on the
// decoded text too, so an escaped forbidden token can't hide from the scoper.
// Mirrors backend `_decode_css_escapes` / `_css_denylist_normalize`. Not a full
// CSS parse (that is #316) — just the minimal decode the known evasions exploit.
// Only CSS whitespace (space, tab, LF, CR, FF) ends a hex escape, as in the
// backend `_CSS_ESCAPE_RE`; JS `\s` also takes other Unicode spaces.
const _CSS_ESCAPE_RE = /\\(?:([0-9a-fA-F]{1,6})[ \t\n\r\f]?|([\s\S]))/g
function _decodeCssEscapes(s: string): string {
  return s.replace(_CSS_ESCAPE_RE, (_m, hex: string | undefined, ch: string | undefined) => {
    if (hex !== undefined) {
      try {
        return String.fromCodePoint(parseInt(hex, 16))
      } catch {
        return ''
      }
    }
    return ch ?? ''
  })
}
/** True if a declaration body hits the denylist raw OR after escape-decoding. */
function _declDenied(block: string): boolean {
  const decoded = _decodeCssEscapes(block)
  // image-set() is walked on the raw block, so an escaped quote cannot move a
  // string boundary (escape-spelled names are caught by `_badToken`).
  return _DECL_DENY_RE.test(block) || _DECL_DENY_RE.test(decoded) || _externalImageSet(block)
}

// Mirror of the backend font-pin denylist (`_overrides_font_violation`): a pack's
// fonts come from theme.json's role-tagged `fonts` list, never from overrides.css.
// A pin here lands the font on a surface BELOW where the Font Family preference is
// applied, so the user's Mono/System choice would silently stop working. Install
// rejects such a pack outright; dropping the rule at runtime too keeps a pack that
// never went through that check (hand-edited store, pre-upgrade install) from
// taking the preference away.
const _FONT_PIN_PROPS = ['--font-body', '--mono', '--theme-font-sans', '--theme-font-mono']
// Surfaces broad enough that a font-family on them shadows the whole UI. Narrower
// ones (.topbar, .code-block, button.primary) stay free to set their own face.
const _BROAD_FONT_SURFACES = new Set(['body', 'html', '*', ':root'])

// Quoted spans are removed before declarations are parsed, so a `;` or `:` inside
// a string cannot desync the split — the same property the backend's string-aware
// tokenizer has.
const _CSS_STRING_RE = /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g

/**
 * The property names a declaration block declares, normalized the way a browser
 * normalizes them.
 *
 * Property NAMES only, not the raw block: a regex over the whole block also
 * matches text inside a VALUE — a decoded string such as `" \66 ont:"` reads as a
 * declaration — which would drop a legitimate rule and split this layer from the
 * install-time one. Decoding runs BEFORE the lowercase pass because `\4F` decodes
 * to an uppercase letter and property names are ASCII case-insensitive, so
 * lowercasing first leaves `fOnt` unmatched while the browser applies it as `font`.
 *
 * Only a top-level `;` ends a declaration. A `;` nested in a function — the common
 * shape being a data URL, `--label:url(data:text/plain;base64,…)` — belongs to the
 * value, and treating it as a separator fabricates a declaration out of the tail,
 * which drops a rule the backend's own paren-aware tokenizer accepts.
 */
function _declaredProps(block: string): string[] {
  const out: string[] = []
  const src = block.replace(_CSS_STRING_RE, '""')
  let depth = 0
  let buf = ''
  const flush = () => {
    // The FIRST colon separates name from value; a property name cannot contain one.
    const colon = buf.indexOf(':')
    if (colon >= 0) out.push(_decodeCssEscapes(buf.slice(0, colon)).trim().toLowerCase())
    buf = ''
  }
  for (const ch of src) {
    if (ch === '(' || ch === '[' || ch === '{') depth++
    else if (ch === ')' || ch === ']' || ch === '}') {
      if (depth > 0) depth--
      if (ch === '}' && depth === 0) {
        // A nested rule just closed: it is not a declaration, and the text after
        // it (`&:hover{…} font-family:x`) starts the parent's next one.
        buf = ''
        continue
      }
    } else if (ch === ';' && depth === 0) {
      flush()
      continue
    }
    buf += ch
  }
  flush()
  return out
}

function _fontPinDenied(prelude: string, block: string): boolean {
  const props = _declaredProps(block)
  if (props.some((p) => _FONT_PIN_PROPS.includes(p))) return true
  // `font` as well as `font-family`: the shorthand sets the family, so matching
  // only the longhand leaves the guarantee one keyword away from a bypass. The
  // other font-* longhands (font-weight, font-size, …) set no family and stay
  // legitimate theming, which exact matching preserves.
  if (!props.some((p) => p === 'font' || p === 'font-family')) return false
  return prelude.split(',').some((sel) => {
    const base = sel
      .trim()
      .toLowerCase()
      .replace(/^(?:html)?\s*\[data-theme[^\]]*\]\s*/i, '')
      .trim()
    // The pseudo strip only applies when something remains in front of it —
    // otherwise it would consume a bare `:root`, itself a broad surface.
    const withoutPseudo = base.replace(/::?[a-z-]+(?:\([^)]*\))?$/, '').trim()
    return _BROAD_FONT_SURFACES.has(withoutPseudo || base)
  })
}

/**
 * A human-readable identifier for one dropped rule, for the Settings notice and
 * the console diagnostic. The selector is what a pack author greps their own
 * overrides.css for, so it is reported verbatim (trimmed to one line and capped —
 * this is untrusted pack text headed for the DOM as a React text node, so length
 * is the only concern). A font pin also names the offending property, because the
 * selector alone (`body`) does not say what was wrong with the rule.
 */
const _DROPPED_ID_MAX = 80

function _droppedRuleId(prelude: string, block: string, fontPin: boolean): string {
  const sel = prelude.replace(/\s+/g, ' ').trim()
  let id = sel
  if (fontPin) {
    const prop = _declaredProps(block).find(
      (p) => _FONT_PIN_PROPS.includes(p) || p === 'font' || p === 'font-family',
    )
    if (prop) id = `${sel} { ${prop} }`
  }
  return id.length > _DROPPED_ID_MAX ? `${sliceCodePoints(id, 0, _DROPPED_ID_MAX - 1)}…` : id
}

export function scopeOverridesCss(css: string): {
  css: string
  kept: number
  dropped: number
  /** One entry per dropped rule (selector, plus the offending property for a
   * font pin) so the drop can be REPORTED, not merely counted. Same length as
   * `dropped`. */
  droppedRules: string[]
} {
  // Line endings first, as the install check reads the file
  // (`theme_validate.py`): a CRLF or lone CR is one newline, so a backslash
  // before it is one escaped newline in every scan below (`_badToken`,
  // `_skipQuoted`, the unquoted `url()` escape), not a backslash-CR then a bare LF.
  // A comment is a token break to the browser, so it becomes one space, as in
  // the install check (`_css_strip_comments`): `z-index:99999/**/9` stays two
  // tokens instead of joining into `999999`.
  const text = css.replace(/\r\n?/g, '\n')
  const src = _stripComments(text, ' ')
  // The denylist also reads the sheet with comments removed outright (string-aware
  // and plain), as the install check's `_css_denylist_normalize` does, so
  // `ur/**/l(` stays refused. A denied token that exists only in that reading has
  // no rule of its own to drop, so the whole sheet goes, as install refuses it;
  // a plainly written one is still dropped with its rule below.
  const denyHits = (t: string) => _decodeCssEscapes(t).match(_DECL_DENY_ALL_RE)?.length ?? 0
  const spaced = denyHits(src)
  const joined = [_stripComments(text, ''), text.replace(/\/\*[\s\S]*?\*\//g, '')]
  if (joined.some((t) => denyHits(t) > spaced)) {
    return { css: '', kept: 0, dropped: 1, droppedRules: ['overrides.css (a denied token written across a comment)'] }
  }
  if (_badToken(src)) {
    // Fail closed: the install check refuses such a sheet; one that reached the
    // store another way applies nothing rather than something misread.
    return { css: '', kept: 0, dropped: 1, droppedRules: ['overrides.css (unterminated string or comment, malformed url(), or an escaped image-set/url name, quote or brace)'] }
  }
  let kept = 0
  let dropped = 0
  const droppedRules: string[] = []

  // `parents` is set while walking the body of a kept style rule (CSS Nesting):
  // the text outside inner blocks is that rule's own declarations and is kept,
  // and each inner rule is checked as the selector the browser resolves it to.
  const walk = (input: string, parents?: string[]): string => {
    const out: string[] = []
    let i = 0
    let buf = ''
    while (i < input.length) {
      const ch = input[i]
      // An unquoted url() (a data URL) may hold `{`, `}` and `;` that are not
      // structure: copy it whole, as the backend's `_css_skip_url` skips it.
      if ((ch === 'u' || ch === 'U') && _skipUrl(input, i) !== i) {
        const end = _skipUrl(input, i)
        buf += input.slice(i, end)
        i = end
        continue
      }
      // Skip quoted strings verbatim so braces/quotes inside them (e.g.
      // `content:"}"`) can't desync the brace walker. Mirrors the backend
      // `_css_skip_string`. (Comments are already stripped above.)
      if (ch === '"' || ch === "'") {
        buf += ch
        i++
        while (i < input.length) {
          const c = input[i]
          buf += c
          i++
          if (c === '\\') {
            if (i < input.length) {
              buf += input[i]
              i++
            }
            continue
          }
          if (c === ch) break
        }
        continue
      }
      if (ch === '{') {
        let prelude = buf.trim()
        buf = ''
        if (parents) {
          // Inside a rule, the text before an inner block is the parent's own
          // declarations, then the inner selector after the last top-level `;`.
          const cut = _lastTopLevelSemicolon(prelude)
          if (cut >= 0) {
            out.push(prelude.slice(0, cut + 1))
            prelude = prelude.slice(cut + 1).trim()
          }
        }
        let depth = 1
        i++
        const start = i
        while (i < input.length && depth > 0) {
          const c = input[i]
          // A whole unquoted url() is one token, as in the outer loop above, so
          // a `}` inside it (`url(x}y{z)`) does not end the block early.
          if ((c === 'u' || c === 'U') && _skipUrl(input, i) !== i) {
            i = _skipUrl(input, i)
            continue
          }
          if (c === '"' || c === "'") {
            // Skip string literal so braces inside it don't affect depth.
            i++
            while (i < input.length) {
              const cc = input[i]
              i++
              if (cc === '\\') {
                if (i < input.length) i++
                continue
              }
              if (cc === c) break
            }
            continue
          }
          if (c === '{') depth++
          else if (c === '}') depth--
          if (depth > 0) i++
        }
        const block = input.slice(start, i)
        i++ // skip closing }
        const isAt = prelude.startsWith('@')
        const group = isAt ? [] : parents ? _resolveNested(parents, prelude) : prelude.split(',')
        if (group === null) {
          dropped++
          droppedRules.push(_droppedRuleId(prelude, block, false))
        } else if (isAt) {
          if (/^@media\b/i.test(prelude)) {
            // Inside a rule, a nested @media holds the parent's declarations and
            // rules; the parent's resolved selectors still apply to them, so its
            // own declarations get the parent's deny and font-pin checks.
            const pinned = parents ? _fontPinDenied(parents.join(','), block) : false
            if (parents && (_declDenied(block) || pinned)) {
              dropped++
              droppedRules.push(_droppedRuleId(prelude, block, pinned))
            } else {
              const inner = walk(block, parents)
              if (inner.trim()) out.push(`${prelude}{${inner}}`)
            }
          }
          // all other at-rules (@import, @font-face, @supports, …) are dropped
        } else if (_groupAllowed(group.join(','))) {
          // Fail-closed on declaration BODIES too, not just selectors:
          // mirror the backend install denylist at runtime so a declaration that
          // EVADES install-time validation (encoding drift, future CSS features)
          // is still dropped before it reaches the main document. Legit packs are
          // unaffected — their declarations already passed the identical check at
          // install. Closes the selector-allowlist / declaration-fail-open
          // asymmetry pending the #316 CSSOM consolidation.
          const fontPin = _fontPinDenied(group.join(','), block)
          if (_declDenied(block) || fontPin) {
            dropped++
            droppedRules.push(_droppedRuleId(prelude, block, fontPin))
          } else {
            kept++
            // A nested inner rule is filtered like any other rule; checking only
            // the outer selector would let `.topbar { .approval-card button {…} }`
            // reach a surface the allowlist exists to keep packs off.
            const body = _hasTopLevelBrace(block) ? walk(block, group) : block
            out.push(`${prelude}{${body}}`)
          }
        } else {
          dropped++
          droppedRules.push(_droppedRuleId(prelude, block, false))
        }
      } else {
        buf += ch
        i++
      }
    }
    if (parents && buf.trim()) out.push(buf) // the rule's trailing own declarations
    return out.join('\n')
  }

  return { css: walk(src), kept, dropped, droppedRules }
}

// ── §4.2 pack-relative url() rewriting ──
// overrides.css is injected as an inline <style>, so a relative url() would
// resolve against the *document* base (→ 404), not the pack. Rewrite relative
// refs in KEPT rules to absolute asset-route URLs, resolving against the
// stylesheet's virtual location `styles/overrides.css` (so `../branding/x.png`
// → `<assetBase>/branding/x.png`, `fonts/x.ttf` → `<assetBase>/styles/fonts/x.ttf`).
// data:, absolute (`/…`, incl. already-rewritten `/api/theme/…`) and schemed
// (http:, blob:, …) urls are left untouched — external refs are install-blocked;
// this is defense-in-depth. Traversal escaping the pack root is neutralized.

/** Resolve a relative overrides.css url() ref to a sanitized pack-relative path
 *  (rooted at the pack), or '' if it escapes the pack root / is otherwise unsafe. */
function _resolveOverrideAsset(rel: string): string {
  const stack = ['styles'] // stylesheet dir = styles/ (styles/overrides.css)
  for (const seg of rel.split('/')) {
    if (seg === '' || seg === '.') continue
    if (seg === '..') {
      if (!stack.length) return '' // escaped the pack root
      stack.pop()
      continue
    }
    stack.push(seg)
  }
  return safeAssetPath(stack.join('/'))
}

/** Rewrite relative url() refs in scoped overrides.css to absolute asset URLs. */
export function rewriteOverridesUrls(css: string, slug: string): string {
  const base = assetBase(slug)
  return css.replace(/url\(\s*(['"]?)([^'")]*)\1\s*\)/gi, (whole, _q, raw) => {
    const u = (raw || '').trim()
    if (!u) return whole
    if (/^data:/i.test(u)) return whole // inline data URI — leave as-is
    if (u.startsWith('/')) return whole // absolute same-origin (incl. /api/theme/…)
    if (/^[a-z][a-z0-9+.-]*:/i.test(u)) return whole // schemed (http:, blob:, …) — install-blocked
    const safe = _resolveOverrideAsset(u)
    if (!safe) return "url('')" // traversal / unsafe → neutralized, no raw ../ leaks
    return `url('${base}/${safe}')`
  })
}
