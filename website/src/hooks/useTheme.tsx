import {
  useState,
  useEffect,
  useRef,
  useCallback,
  createContext,
  useContext,
  type ReactNode,
} from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { isLookPreviewFrame } from '../utils/lookPreview'
import { followsStoredTheme } from './themeFollowsStorage'
import { useThemeSheetsPrewarm } from './themeSheetsPrewarm'
// Leaf modules, deliberately not `../api/client`: that module is mocked with a
// bare factory across most of the test corpus, and the replay path below must
// not depend on exports those mocks never define.
import { ApiError } from '../api/apiError'
import { pendingRefresh } from '../api/refreshOnce'
import { retryDelayPolicy, retryPolicy } from '../api/queryClient'
import { reportSeamCollision } from '../apps/seamCollision'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../utils/safeStorage'
import { parseErrorCode, parseErrorField } from '../utils/errorReport'
import {
  normalizeThemeSchedule,
  readStoredThemeSchedule,
  scheduledMode,
  type ThemeSchedule,
} from '../utils/themeSchedule'
import { useThemeSchedule } from './useThemeSchedule'
import { useThemeModeOverride } from './themeModeOverride'
import { HIGH_CONTRAST_THEME, contrastActive } from '../utils/contrastPreference'
import { useContrastPreference } from './useContrastPreference'
import { themeEntryFromRow, type ThemeListRow } from './themeCatalogRow'
import {
  adoptServerLiquidGlass,
  readLiquidGlass,
  type TranslucentPanelsStored,
} from '../utils/liquidGlass'
import {
  clearCachedThemeData,
  readCachedThemeData,
  renderCacheProjection,
  writeCachedThemeData,
} from './themeRenderCache'
import { reportThemeSplash } from './themeSplash'
// Every stylesheet TEXT this hook injects is built there, so the i18n gate does
// not read CSS as user-visible copy. The DOM side (which <style> tag, when, and
// when to revert it) stays here, as does every string this file SHOWS a user —
// `THEMES` below is still fully gated.
import {
  assetBase,
  assetUrlValue,
  buildCustomThemeCss,
  buildThemeFontCss,
  rewriteOverridesUrls,
  safeAssetPath,
  safeSlug,
  scopeOverridesCss,
  themeFontFamilies,
} from './themeCss'

import { i18nT } from '../i18n/t'
import type { ThemeLoaderIconName } from '../themeLoaderIcons'
import { registerModuleStateReset } from '../lib/moduleStateReset'

export type ModePreference = 'dark' | 'light' | 'system' | 'schedule'
export type ResolvedMode = 'dark' | 'light'
export type ColorTheme = string  // built-in slug or 'custom-{slug}'

export interface ThemeEntry {
  value: string
  label: string
  custom?: boolean
  /** True for themes installed from a folder/GitHub (read-only), vs editor-created customs. */
  installed?: boolean
  /** True for a pack that ships with Kiro Crew: it can be picked, not edited or deleted. */
  official?: boolean
  /**
   * True when `label` came from the catalog (`THEME_LABEL_KEY`). Every other name
   * is a verbatim proper noun, so a picker marks it `translate="no"` and
   * `data-i18n-opaque` and neither a browser translator nor the render gate
   * treats it as copy.
   */
  translated?: boolean
  /** An installed pack whose install recorded a GitHub repo or folder it can be fetched from again. */
  refreshable?: boolean
  /** That repo URL or folder path, shown on the Refresh button. */
  sourceLabel?: string
  /** False for an installed pack that predates source records (no Refresh until it is reinstalled). */
  sourceRecorded?: boolean
}

export interface ThemeFontFace {
  family: string
  src: string
  weight?: number
  style?: string
  /**
   * Which Font Family option this face feeds: `sans` fills `--theme-font-sans`,
   * `mono` fills `--theme-font-mono`. Absent means proportional, which is the
   * only role a pack without this field can mean.
   */
  role?: 'sans' | 'mono'
}

export interface ThemeBranding {
  botName?: string
  logo?: string
  favicon?: string
  wordmark?: string
  /** Welcome-screen hero mark (`branding/welcome.*`), shown in place of the logo there. */
  welcome?: string
  /** Desktop boot-splash art (`branding/splash.*`), handed to the shell by `reportThemeSplash`. */
  splash?: string
  /** How the boot splash draws that art: its centre box (`contain`, the default) or the whole window. */
  splashFit?: 'contain' | 'cover'
}

/** Closed enum of overlay placements (mirrors backend `_THEME_OVERLAY_POSITIONS`). */
export type ThemeOverlayPosition =
  | 'top'
  | 'bottom'
  | 'left'
  | 'right'
  | 'top-left'
  | 'top-right'
  | 'bottom-left'
  | 'bottom-right'
  | 'center'
  | 'fullscreen'

/** Overlay animation hint (mirrors backend `_THEME_OVERLAY_ANIMATIONS`). */
export type ThemeOverlayAnimation = 'continuous' | 'once' | 'none'

/**
 * Manifest-declared overlay placement/behaviour (§3.1). The backend surfaces
 * `assets.overlays` as objects; the loader also tolerates a bare `string`
 * shape for a stale descriptor — see `ThemeExperienceLayer`.
 * `trigger` is `continuous | activate | idle-<N>s`.
 */
export interface ThemeOverlayDecl {
  id: string
  position: ThemeOverlayPosition
  zIndex: number
  pointerEvents: boolean
  /** `behind` paints under the nav/content (always click-through); `above` is the default. */
  layer: 'above' | 'behind'
  animation: ThemeOverlayAnimation
  trigger: string
}

/** Topbar declaration (§3.1): file presence + optional height/hideOnMobile. */
export interface ThemeTopbar {
  dark?: boolean
  light?: boolean
  /** CSS length, e.g. `28px`; defaults to `28px` when absent. */
  height?: string
  hideOnMobile?: boolean
}

/** One audio trigger entry (§3.3). Consumed by the audio engine. */
export interface ThemeAudioTrigger {
  src: string
  volume: number
  /** Seconds; 0 == unlimited (ambient trigger). */
  maxDuration: number
}

/** Ambient (looping) audio bed (§3.3). */
export interface ThemeAudioAmbient {
  src: string
  volume: number
  loop: boolean
  fadeIn: number
}

/** Parsed `audio/manifest.json` map (§3.3). */
export interface ThemeAudioManifest {
  triggers: Record<string, ThemeAudioTrigger>
  ambient: ThemeAudioAmbient | null
}

export interface ThemeAssets {
  branding?: ThemeBranding
  fonts?: ThemeFontFace[]
  hasOverrides?: boolean
  /** Stock symbol names for the chat loader's existing carousel. */
  loaderIcons?: ThemeLoaderIconName[]
  /** Pack-supplied raster loader artwork (Level 1): relative asset paths
   *  (`loader/<file>.png`), cycled by the stock carousel as <img>s. */
  loaderImages?: string[]
  /** Shiki scheme names for the code and diff views, per mode (`pierreThemesFor`). */
  codeTheme?: { dark?: string; light?: string }
  // L2 assets: overlays, topbar, audio, persona.
  overlays?: ThemeOverlayDecl[]
  topbar?: ThemeTopbar
  hasAudio?: boolean
  /** Parsed audio manifest. */
  audio?: ThemeAudioManifest
  hasPersona?: boolean
  /**
   * Persona descriptor for installed L2 packs (backend-provided). Lets the
   * consent layer bind a grant to the exact persona text: `sha256` fingerprints
   * the persona.md content so a re-install with changed text re-prompts, and
   * `text` is shown verbatim in the consent modal so the user sees exactly what
   * will be injected into the system prompt. Absent on legacy/pre-upgrade descriptors.
   */
  personaInfo?: { sha256: string; chars: number; text: string }
}

export interface CustomThemeData {
  name: string
  slug: string
  emoji: string
  dark: Record<string, string>
  light: Record<string, string>
  /** Capability tier: 0 color · 1 branded · 2 experience. Absent ⇒ 0. */
  level?: number
  /** `'palette'` when an installed pack's theme.json opts its Settings icon
   *  tiles into its palette (`buildCustomThemeCss`). Absent: the fixed hues. */
  settingsTiles?: 'palette'
  /** L1/L2 asset descriptor from the backend (installed themes only). */
  assets?: ThemeAssets
}

function getSystemMode(): ResolvedMode {
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

function resolveMode(pref: ModePreference, schedule: ThemeSchedule = readStoredThemeSchedule()): ResolvedMode {
  if (pref === 'system') return getSystemMode()
  if (pref === 'schedule') return scheduledMode(schedule)
  return pref
}

/**
 * The `data-theme` value the stylesheet keys a palette on. The default palette
 * (`emerald`) is spelled as the bare mode — `dark` / `light` — because that is
 * how `index.css` names its `:root` fallbacks; every other theme, custom ones
 * included, is `<slug>-<mode>`. Exported so any other renderer of the same
 * stylesheet (the Storybook preview) resolves the attribute through this one
 * rule instead of restating it.
 */
export function themeDataAttribute(colorTheme: ColorTheme, mode: ResolvedMode): string {
  return colorTheme === 'emerald' ? mode : `${colorTheme}-${mode}`
}

function applyTheme(
  colorTheme: ColorTheme,
  mode: ResolvedMode,
  pref: ModePreference,
  highContrast: boolean = contrastActive(),
) {
  const el = document.documentElement
  // The Contrast setting swaps the painted palette only; `colorTheme` (the
  // user's pick) is untouched, so turning the setting off restores it.
  el.dataset.theme = themeDataAttribute(highContrast ? HIGH_CONTRAST_THEME : colorTheme, mode)
  el.dataset.mode = mode
  // The PREFERENCE, exposed separately from the resolved mode because the two
  // mean different things to the Electron shell. `data-mode` is what to paint;
  // `data-mode-pref` is whether the user asked to follow the OS. main.js maps
  // this onto `nativeTheme.themeSource`, which must stay `system` under Auto —
  // pinning it to dark/light also pins `prefers-color-scheme` in every renderer,
  // which is the media query Auto resolves through. See syncNativeTheme.
  el.dataset.modePref = pref
}

/** Put `css` in the document head as `<style id>`. A sheet that already holds
 *  exactly this text is left alone (swapping in an identical sheet still makes
 *  the browser restyle and lay out the whole page), and a parked one is turned
 *  on by dropping its `media`. `parked` adds the sheet parsed but off
 *  (`media="not all"` matches none of its rules), so a later switch to it does
 *  not parse it; an existing sheet is never parked. */
function setHeadStyle(id: string, css: string, parked = false) {
  const held = document.getElementById(id)
  if (held instanceof HTMLStyleElement && held.textContent === css) {
    if (!parked && held.getAttribute('media') === 'not all') held.removeAttribute('media')
    return
  }
  if (parked && held) return
  held?.remove()
  const style = document.createElement('style')
  style.id = id
  if (parked) style.setAttribute('media', 'not all')
  style.textContent = css
  document.head.appendChild(style)
}

/** Inject a custom theme's CSS variables as a <style> tag in the document head. */
function injectCustomThemeCSS(theme: CustomThemeData, parked = false) {
  // Validate slug is safe for use in CSS selector
  const slug = safeSlug(theme.slug)
  if (!slug) return
  setHeadStyle(`mc-custom-theme-${slug}`, buildCustomThemeCss(slug, theme), parked)
}

/** Remove injected CSS for a custom theme. */
function removeCustomThemeCSS(slug: string) {
  const safe = safeSlug(slug)
  document.getElementById(`mc-custom-theme-${safe}`)?.remove()
  document.getElementById(`mc-theme-fonts-${safe}`)?.remove()
}

// ── Level 1 (branded) asset application ──
//
// Fonts are injected for the selected installed theme (and for every pack once
// a theme picker's page is idle, see `prewarmThemeSheets`), scoped to that
// theme's data-theme selectors, and stay in the page after a switch away (the
// browser lazy-loads a @font-face only when a matching element uses it).
// Branding (favicon / logo / bot-name) and overrides.css are *lifecycle*
// scoped: applied only while the theme is the active selection and reverted on
// switch-away. On top of the install-time denylist, overrides.css is also
// fetched, parsed, and run through the §4.2/§5.1 positive-selector allowlist at
// runtime (see `scopeOverridesCss`) before injection — defense-in-depth so a
// rule can only reach one of the 10 allowlisted surfaces.
//
// The stylesheet TEXT every step below injects is built in `./themeCss`; this
// file keeps the DOM side (which tag, when, and when to revert it).

/** Inject @font-face rules + the --theme-font-sans / --theme-font-mono role tokens. */
function injectThemeFonts(theme: CustomThemeData, parked = false) {
  const slug = safeSlug(theme.slug)
  if (!slug) return
  const id = `mc-theme-fonts-${slug}`
  const css = buildThemeFontCss(slug, theme)
  if (!css) {
    if (!parked) document.getElementById(id)?.remove()
    return
  }
  setHeadStyle(id, css, parked)
}

/** A font family name as CSS matches it: unquoted, case-insensitive. */
const familyKey = (name: string) => name.trim().replace(/^["']|["']$/g, '').toLowerCase()

/** The font families the page uses now: those its faces declare, and those its
 *  font stacks name, which covers a local or system font with no face of its own
 *  (a Custom font family, for one). */
function pageFontFamilies(): Set<string> {
  const used = new Set<string>()
  const add = (name: string) => { const key = familyKey(name); if (key) used.add(key) }
  document.fonts?.forEach((face) => add(face.family))
  const root = getComputedStyle(document.documentElement)
  for (const stack of [root.getPropertyValue('--font-body'), root.getPropertyValue('--mono'), root.fontFamily]) {
    stack.split(',').forEach(add)
  }
  return used
}

/** Build a pack's two stylesheets without putting them in the page: throws
 *  where `injectCustomThemeCSS` / `injectThemeFonts` would. */
function checkThemeSheets(theme: CustomThemeData) {
  const slug = safeSlug(theme.slug)
  if (!slug) return
  buildCustomThemeCss(slug, theme)
  buildThemeFontCss(slug, theme)
}

const _OVERRIDES_ID = 'mc-theme-overrides'

// Monotonic token so an in-flight fetch can't re-inject after a switch-away.
let _overridesToken = 0

/** Rules the runtime scoper removed from the ACTIVE theme's overrides.css. */
export interface OverridesDropReport {
  /** The pack slug the report belongs to, so a consumer can ignore a stale one. */
  slug: string
  /** Human-readable identifiers, one per dropped rule (selector, plus the
   * offending property for a font pin). */
  rules: string[]
}

/**
 * Apply/remove the active installed theme's runtime-scoped overrides.css.
 * Resolves once the fetch+inject completes (or immediately when there is
 * nothing to fetch) so the theme-switch status indicator has a natural
 * "applied" point to clear on. Resolves with the drop report when the scoper
 * removed rules — the caller surfaces it in Settings, because a dropped rule
 * means the theme on screen does not match what its author wrote, and a
 * console line is not a user-facing channel.
 */
function applyThemeOverrides(theme: CustomThemeData | undefined): Promise<OverridesDropReport | null> {
  const myToken = ++_overridesToken
  document.getElementById(_OVERRIDES_ID)?.remove()
  _overridesEl = null
  const slug = theme ? safeSlug(theme.slug) : ''
  if (!theme?.assets?.hasOverrides || !slug) return Promise.resolve(null)
  if (typeof fetch !== 'function') return Promise.resolve(null)
  return fetch(`${assetBase(slug)}/styles/overrides.css`)
    .then((r) => (r.ok ? r.text() : ''))
    .then((raw): OverridesDropReport | null => {
      if (myToken !== _overridesToken || !raw) return null // superseded or empty
      const { css, dropped, droppedRules } = scopeOverridesCss(raw)
      if (dropped) {
        // warn, not debug: a dropped rule means the pack asked for something the
        // contract does not allow and the user sees a theme that does not match
        // its author's intent. Chrome filters `debug` out of the default console
        // level, so that channel reaches nobody. Named rules, not a bare count:
        // the name is what turns the line into a work item for the pack author.
        // eslint-disable-next-line no-console -- intentional theme-scoper diagnostic
        console.warn(
          `[theme] overrides.css: dropped ${dropped} disallowed rule(s): ${droppedRules.join('; ')}`,
        )
      }
      const report = dropped ? { slug, rules: droppedRules } : null
      if (!css.trim()) return report
      // Rewrite pack-relative url() refs → absolute asset-route URLs (the inline
      // <style> injection point means relative refs would 404 against the doc base).
      const scoped = rewriteOverridesUrls(css, slug)
      document.getElementById(_OVERRIDES_ID)?.remove()
      const style = document.createElement('style')
      style.id = _OVERRIDES_ID
      style.textContent = scoped
      _overridesEl = style
      if (!_overridesSuspended) document.head.appendChild(style)
      return report
    })
    .catch(() => {
      /* fetch failure → no overrides (silent) */
      return null
    })
}

/**
 * While the High Contrast palette is painted, an installed pack's overrides.css
 * must not apply: its allowed `body` rules can set the colour tokens below the
 * root palette and undo the setting. The scoped style element is kept out of the
 * document meanwhile and put back when contrast is no longer wanted, so
 * switching needs no refetch.
 */
let _overridesSuspended = false
let _overridesEl: HTMLStyleElement | null = null

function suspendThemeOverrides(suspended: boolean) {
  _overridesSuspended = suspended
  if (suspended) _overridesEl?.remove()
  else if (_overridesEl && !_overridesEl.isConnected) document.head.appendChild(_overridesEl)
}

interface ResolvedThemeBranding {
  logo: string | null
  favicon: string | null
  welcome: string | null
  splash: string | null
}

/** Apply/revert an installed theme's branding and return shell-safe asset URLs. */
function applyThemeBranding(theme: CustomThemeData | undefined): ResolvedThemeBranding {
  const root = document.documentElement
  document.getElementById('mc-theme-favicon')?.remove()
  root.style.removeProperty('--theme-logo')
  const b = theme?.assets?.branding
  const slug = theme ? safeSlug(theme.slug) : ''
  if (!b || !slug) return { logo: null, favicon: null, welcome: null, splash: null }

  const fav = b.favicon ? safeAssetPath(b.favicon) : ''
  const favicon = fav ? `${assetBase(slug)}/${fav}` : null
  if (favicon) {
    const link = document.createElement('link')
    link.id = 'mc-theme-favicon'
    link.rel = 'icon'
    link.href = favicon
    document.head.appendChild(link)
  }

  const logoPath = b.logo ? safeAssetPath(b.logo) : ''
  const logo = logoPath ? `${assetBase(slug)}/${logoPath}` : null
  if (logoPath) {
    root.style.setProperty('--theme-logo', assetUrlValue(slug, logoPath))
  }
  const welcomePath = b.welcome ? safeAssetPath(b.welcome) : ''
  const welcome = welcomePath ? `${assetBase(slug)}/${welcomePath}` : null
  const splashPath = b.splash ? safeAssetPath(b.splash) : ''
  const splash = splashPath ? `${assetBase(slug)}/${splashPath}` : null
  return { logo, favicon, welcome, splash }
}

/**
 * Catalog KEY for each built-in theme whose display name resolves through the
 * catalog rather than through a literal `label` in `THEMES`.
 *
 * Nearly every built-in is named after an upstream palette project (Monokai,
 * Solarized, Dracula, Nord, Rosé Pine, Catppuccin, Tokyo Night, Gruvbox,
 * Everforest, Nu Disco), a product (Kiro, IntelliJ), or the display technology
 * it is tuned for (AMOLED). Those are proper nouns — translating one would sever
 * the name from the upstream project a user is looking for — so the older ones
 * stay verbatim as `label` in `THEMES` below, exactly like the theme names an
 * installed pack or a `registerTheme()` caller supplies.
 *
 * Two kinds of entry live here:
 * - `High Contrast` and `Color-blind safe` name a rendering PROPERTY (an
 *   accessibility palette) rather than a palette identity, so they are copy in
 *   the same sense as every other settings label and each locale translates them.
 * - A proper-noun theme added after the strict i18n gate (Nu Disco, Amethyst
 *   OLED). The gate refuses a new literal display string, so the name goes
 *   through the catalog and is pinned verbatim in every locale by its
 *   `glossary.json` do-not-translate entry, which `glossary.test.ts` enforces.
 *
 * Keys, not strings: `THEMES` is evaluated at module load, so an `i18nT()` call
 * there would freeze whatever language was active at boot. The lookup happens in
 * `builtinThemes()`, which runs during render. Shaped as a flat `Record` of full
 * literal keys and indexed inline at the `i18nT()` call, because that is the form
 * `scripts/check-i18n-keys.mjs` can resolve statically.
 */
export const THEME_LABEL_KEY: Record<string, string> = {
  highcontrast: 'hooks.theme.high_contrast',
  'nu-disco': 'hooks.theme.nu_disco',
  'amethyst-oled': 'hooks.theme.amethyst_oled',
  colorblind: 'hooks.theme.color_blind_safe',
}

export const THEMES: ThemeEntry[] = [
  { value: 'emerald', label: '🌿 Emerald' },
  { value: 'monokai', label: '🎨 Monokai' },
  { value: 'solarized', label: '☀️ Solarized' },
  { value: 'amber', label: '🔥 Amber' },
  { value: 'dracula', label: '🔮 Dracula' },
  { value: 'nord', label: '🌊 Nord' },
  { value: 'rosepine', label: '🌹 Rosé Pine' },
  { value: 'catppuccin', label: '🐱 Catppuccin' },
  { value: 'tokyonight', label: '🌃 Tokyo Night' },
  { value: 'gruvbox', label: '🍦 Gruvbox' },
  { value: 'ice', label: '🧊 Ice' },
  { value: 'amoled', label: '🖤 AMOLED' },
  { value: 'kiro', label: '👻 Kiro' },
  { value: 'intellij', label: '😶‍🌫️ IntelliJ' },
  // A catalog-keyed entry (see `THEME_LABEL_KEY`): `label` holds the glyph alone
  // as the pre-resolution fallback and the full display string lives in
  // `hooks.theme.high_contrast` (emoji included, as
  // `components.themeEditor.color_picker` already does). Nothing renders this
  // entry's `label` directly — `allThemes` goes through `builtinThemes()`.
  { value: 'highcontrast', label: '🔆' },
  { value: 'everforest', label: '🌲 Everforest' },
  { value: 'amoled-midnight', label: '🌌 AMOLED Midnight' },
  { value: 'amoled-grey-calm', label: '🌑 AMOLED Grey Calm' },
  // Catalog-keyed like `highcontrast`: glyph-only fallback, full name in
  // `hooks.theme.nu_disco`.
  { value: 'nu-disco', label: '🪩' },
  // Catalog-keyed: full name in `hooks.theme.amethyst_oled`.
  { value: 'amethyst-oled', label: '💜' },
  // Catalog-keyed like `highcontrast`, and for the same reason: it names an
  // accessibility property, so each locale translates it. Full name in
  // `hooks.theme.color_blind_safe`.
  { value: 'colorblind', label: '👁️' },
]

/**
 * `THEMES` with every descriptive name resolved for the CURRENT language.
 *
 * Called from `useThemeState()` on each render (through `allThemes`), which is
 * what lets the picker follow a language switch — the module-level `THEMES` array
 * cannot. An entry with no `THEME_LABEL_KEY` entry is passed through untouched:
 * its name is a proper noun and has no catalog key by design.
 */
function builtinThemes(): ThemeEntry[] {
  return THEMES.map((t) =>
    // `hasOwnProperty`, not `in`: theme values also arrive from persisted config
    // and from `registerTheme()`, so a value named `toString` or `constructor`
    // would otherwise resolve to an inherited Object.prototype member and hand a
    // function to i18next.
    Object.prototype.hasOwnProperty.call(THEME_LABEL_KEY, t.value)
      ? { ...t, label: i18nT(THEME_LABEL_KEY[t.value]), translated: true }
      : t,
  )
}

/** Default color theme applied on first run when no preference is persisted. */
export const DEFAULT_COLOR_THEME: ColorTheme = 'kiro'

/**
 * Downstream-registered built-in themes.
 *
 * Extension seam: a downstream edition (or plugin bundle) adds its own theme
 * options to the theme picker via `registerTheme()` from its entry module,
 * instead of editing the `THEMES` array on every upstream sync. These are
 * built-in (non-`custom`) themes — the theme's CSS block ships with the
 * edition's overlay; this registry only contributes the picker entry (value +
 * label). The core registers none, so the stock picker shows only `THEMES`.
 *
 * Read via `allThemes` (`[...THEMES, ...registered, ...customThemes]`), so a
 * registered theme appears in the picker without touching this file. Registration
 * is expected at module-load time (edition composition), before the picker
 * renders — this registry is not reactive.
 */
const REGISTERED_THEMES: ThemeEntry[] = []

/**
 * Register additional built-in theme picker entries at runtime. A duplicate
 * `value` (already in `THEMES` or previously registered) is ignored and logs a
 * warning, so re-entrant registration (e.g. HMR) stays idempotent.
 */
export function registerTheme(entries: ThemeEntry[]): void {
  for (const entry of entries) {
    if (
      THEMES.some((t) => t.value === entry.value) ||
      REGISTERED_THEMES.some((t) => t.value === entry.value)
    ) {
      reportSeamCollision('theme', `theme ${entry.value} already registered; ignoring duplicate`)
      continue
    }
    REGISTERED_THEMES.push(entry)
  }
}

/** All registered downstream themes, in insertion order. */
export function getRegisteredThemes(): readonly ThemeEntry[] {
  return REGISTERED_THEMES
}

/** The themes an edition registered when its modules loaded: what the first
 *  reset sees, since a test file imports every module before its first test. */
let loadedThemes: ThemeEntry[] | null = null
/** Test seam: back to the themes registered at load, dropping any a test added. */
function __resetRegisteredThemesForTests(): void {
  loadedThemes ??= [...REGISTERED_THEMES]
  REGISTERED_THEMES.splice(0, REGISTERED_THEMES.length, ...loadedThemes)
}
registerModuleStateReset(__resetRegisteredThemesForTests)

const SYNC_EVENT = 'mc-theme-sync'
export const CUSTOM_THEMES_CHANGED_EVENT = 'mc-custom-themes-changed'

function broadcast(mode: ModePreference, colorTheme: ColorTheme) {
  window.dispatchEvent(new CustomEvent(SYNC_EVENT, { detail: { mode, colorTheme } }))
}

/** Notify all useTheme instances that custom themes have changed. */
function broadcastCustomThemesChanged() {
  window.dispatchEvent(new Event(CUSTOM_THEMES_CHANGED_EVENT))
}

export interface ThemeContextValue {
  theme: ResolvedMode
  preference: ModePreference
  cycle: () => void
  setTheme: (pref: ModePreference) => void
  /** The times Scheduled mode switches at, in the device's time zone. */
  schedule: ThemeSchedule
  setSchedule: (schedule: ThemeSchedule) => void
  /** The sunrise and sunset method and its location, kept in this browser only. */
  setSunSchedule: (sun: Pick<ThemeSchedule, 'method' | 'latitude' | 'longitude'>) => void
  /** The last `setSchedule` save was refused; this device still uses those times. */
  scheduleSaveFailed: boolean
  colorTheme: ColorTheme
  /**
   * The theme the shell paints: `HIGH_CONTRAST_THEME` while the Contrast setting
   * wants it, otherwise `colorTheme`. Every reader that DRAWS from an installed
   * pack (its code theme, overlays, top-bar strip) reads this, so the pack's
   * own colour sources cannot undo the setting; a reader that edits or sends
   * the user's pick (settings, consent, the chat wire) keeps `colorTheme`.
   */
  paintedTheme: ColorTheme
  setColorTheme: (t: ColorTheme) => void
  /**
   * True while an *installed* theme's async assets (branding + runtime-scoped
   * overrides.css) are being applied after a switch. Built-in / editor-custom
   * (L0) themes apply synchronously and do not flip this. Drives a lightweight
   * "Applying…" indicator; guarded by a ~150ms minimum-visible window so it
   * never flickers.
   */
  themeSwitching: boolean
  /**
   * Rules the runtime scoper removed from the ACTIVE theme's overrides.css, or
   * null when nothing was dropped (or no installed theme is active). Drives the
   * Settings notice: a dropped rule means the theme on screen does
   * not match what its author wrote, and the author's only other signal is a
   * console warning no dashboard user has open. Condition-derived, not
   * dismissal-based — it clears on its own once the pack is fixed.
   */
  overridesDropReport: OverridesDropReport | null
  /**
   * True while the catalog lists the active custom theme but its detail is not
   * loaded. Derived from the selection, the catalog and the detail map (not a
   * stored flag), so it follows the selection and every catalog/detail change:
   * switching to a listed pack whose detail failed earlier is true at once, and
   * switching back to a loaded pack is false again.
   */
  installedThemeLoadFailed: boolean
  /** Why the gateway refused that pack, or null when it gave no reason. Text about
   *  the pack's own files, in English, as an install refusal gives it. */
  installedThemeLoadReason: string | null
  /** The installed-theme catalog's current non-auth load failure, or null.
   *  Set while the boot fetch is still retrying as well as once it has settled,
   *  so the failure is reportable rather than an invisible retry loop; an auth
   *  denial is not included because the re-auth banner already reports it. */
  customThemesLoadError: Error | null
  /** Whether any installed-theme catalog has loaded yet (false while the boot
   *  fetch is still retrying). Lets a surface word a load failure as "nothing
   *  loaded, retrying" versus "the list you see may be out of date". */
  customThemesLoaded: boolean
  /** When the catalog query last committed data (React Query's `dataUpdatedAt`,
   *  0 before the first). A monotonic signal that a fetch LANDED: the arrays
   *  themselves are structurally shared, so a deep-equal listing keeps its
   *  reference and cannot serve as that signal. */
  customThemesUpdatedAt: number
  allThemes: ThemeEntry[]
  /** Active installed theme's branding bot-name, or null for built-ins / L0. */
  brandName: string | null
  /** Active installed theme's shell logo URL, or null for built-ins / L0. */
  brandLogo: string | null
  /** Active installed theme's browser favicon URL, or null for built-ins / L0. */
  brandFavicon: string | null
  /** Active installed theme's welcome-screen image URL, or null when it ships none. */
  brandWelcome: string | null
  customThemes: ThemeEntry[]
  customThemeDataMap: Map<string, CustomThemeData>
  /** Ready every installed pack's sheets for a first switch. A theme picker
   *  calls it once its page is idle (see `useThemeSheetsPrewarm`). */
  prewarmThemeSheets: () => void
  themeVersion: number
  onboarded: boolean
  importOnboarded: boolean
  themeBootReady: boolean
  /** The boot read answered. `themeBootReady` also turns true when it failed. */
  themeBootRead: boolean
  /** The boot read says that the `first_run_cards` preview is on: first run ends without its screens. */
  firstRunCards: boolean
  /** Ask for the boot read again, after it failed. */
  retryThemeBoot: () => void
  markOnboarded: () => void
  markImportOnboarded: () => void
  addCustomTheme: (data: Omit<CustomThemeData, 'slug'> & { slug?: string }) => Promise<CustomThemeData>
  deleteCustomTheme: (slug: string) => Promise<void>
  /** Refetch the installed-theme catalog once; `true` when it now reflects the
   *  server, `false` (never a rejection) when the refresh failed and recovery
   *  has been handed to the catalog query. */
  loadCustomThemes: () => Promise<boolean>
}

const ThemeContext = createContext<ThemeContextValue | null>(null)

/**
 * Mount once near the app root. All theme state lives in this provider's
 * single useThemeState() instance; every useTheme() consumer downstream
 * reads from the shared context rather than spinning up its own
 * localStorage / matchMedia / API subscriptions.
 */
export function ThemeProvider({ children }: { children: ReactNode }) {
  const value = useThemeState()
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext)
  if (!ctx) {
    throw new Error('useTheme must be used within <ThemeProvider>')
  }
  return ctx
}

/** Read theme state when available without requiring standalone consumers to mount the provider. */
export function useOptionalTheme(): ThemeContextValue | null {
  return useContext(ThemeContext)
}

/** The installed-pack slug behind a `custom-<slug>` selection, else null. */
function activeCustomSlug(colorTheme: ColorTheme): string | null {
  return colorTheme.startsWith('custom-') ? colorTheme.slice('custom-'.length) : null
}

/**
 * Seed the custom-theme map from the render cache so the first paint of a
 * cold load is already themed. Runs inside a `useState` initializer: the CSS
 * injection is idempotent by element id, so a repeated initializer (StrictMode)
 * is harmless. `customThemesLoaded` is deliberately NOT set from here — the
 * self-repair effect must still wait for the real catalog, because a cached
 * pack may have been uninstalled since.
 */
function seedFromRenderCache(
  colorTheme: ColorTheme,
  mode: ResolvedMode,
  pref: ModePreference,
): Map<string, CustomThemeData> {
  const map = new Map<string, CustomThemeData>()
  const slug = activeCustomSlug(colorTheme)
  if (!slug) return map
  const cached = readCachedThemeData(slug)
  if (!cached) return map
  // The validator in themeRenderCache is the first line of defense; this is
  // the guarantee: a cache entry can never take the shell down twice. Any
  // throw here drops the entry (and a half-injected style) and mounts unthemed.
  try {
    injectCustomThemeCSS(cached)
    injectThemeFonts(cached)
    map.set(cached.slug, cached)
    applyTheme(colorTheme, mode, pref)
    return map
  } catch {
    clearCachedThemeData()
    removeCustomThemeCSS(slug)
    return new Map<string, CustomThemeData>()
  }
}

const CATALOG_QUERY_KEY = ['custom-themes-catalog'] as const

/** What one load of the installed-theme catalog yields: the picker entries and
 *  the per-slug detail that loaded. A listed slug missing from `dataMap` is a
 *  pack whose own detail failed or whose data the CSS builder threw on:
 *  installed, but unstyled (`installedThemeLoadFailed` derives from that). */
interface CatalogSnapshot {
  themes: ThemeEntry[]
  dataMap: Map<string, CustomThemeData>
  /** Per slug, the `reason` a refused detail answered with. */
  refusals: Map<string, string>
}

/** True when installing `next` over `held` changes nothing: the same slugs, each with
 *  data that serializes alike. The values are plain API JSON, so comparing their
 *  serialization is exact, and a difference in key order reads as a change. */
function sameThemeData(held: Map<string, CustomThemeData>, next: Map<string, CustomThemeData>): boolean {
  if (held.size !== next.size) return false
  for (const [slug, data] of next) {
    const heldData = held.get(slug)
    if (heldData === undefined) return false
    if (heldData !== data && JSON.stringify(heldData) !== JSON.stringify(data)) return false
  }
  return true
}

/** What a catalog fetch needs from the provider that owns it. */
interface CatalogFetchHooks {
  /** True once a newer fetch has started or the query cancelled this one: no
   *  state, DOM or cache write may follow, and the result is discarded. */
  superseded: () => boolean
  /** The `custom-<slug>` selection, read at call time. */
  activeSlug: () => string | null
  /** The active pack's detail landed ahead of the catalog and is injected. */
  onActiveDetail: (detail: CustomThemeData) => void
}

/**
 * Wait for the silent refresh a 403 started. Resolves when it succeeded (the
 * caller replays). A TERMINAL refresh (401: chain revoked, no refresh cookie)
 * rethrows the original auth error so the query settles in the auth-denied
 * state the re-auth banner owns. Any OTHER failed refresh -- a network error,
 * a 5xx from a gateway still booting, a 429 in the boot burst -- is transport
 * noise, not a verdict on the session: it must NOT be reported as the auth
 * error, because the retry predicate refuses auth errors and the notice hides
 * them, which would leave the catalog silently unstyled with no recovery path
 * (the banner latches only on 401). It is thrown as a plain retryable
 * failure instead, so the boot loop retries and the notice reports it.
 */
async function awaitRefreshOrThrow(authError: ApiError): Promise<void> {
  const recovery = pendingRefresh()
  if (!recovery) return
  const result = await recovery
  if (result.ok) return
  if (result.status === 401) throw authError
  // The message is never rendered (the Display panel notice is keyed, not
  // message-driven); an existing key keeps the untranslated-string gate clean.
  throw new ApiError(result.status || 0, i18nT('pages.settings.displayPanel.installed_themes_load_failed'))
}

/** Thrown by `fetchCatalog` when a newer fetch took over; never surfaced. */
function supersededError(): Error {
  return new DOMException('catalog fetch superseded', 'AbortError')
}

/**
 * Fetch `/api/themes` plus every `/api/theme/{slug}` and inject each theme's
 * CSS and fonts. Injection happens here, before the snapshot reaches any
 * consumer, so no render sees the picker populated with the styles missing --
 * and never once `superseded()` reports a newer fetch, so a cancelled fetch
 * whose detail responses arrive late cannot restyle the page under a newer
 * catalog.
 *
 * The ACTIVE pack's detail is the one request that gates a themed paint, so it
 * goes out alongside the catalog instead of one round trip behind it; the
 * moment it lands its CSS/fonts are injected and `onActiveDetail` merges it so
 * the overrides.css fetch starts too. A failure there is not a verdict -- the
 * catalog rules on whether the pack still exists and the catalog pass fetches
 * it again -- and it runs inside a promise chain so that no failure of the
 * early request, synchronous or not, can take the catalog load with it.
 *
 * `/api/theme/boot` is public and restores a persisted `custom-<slug>`
 * selection on every load, but `/api/themes` is not: with a lapsed access
 * cookie it answers 403, `checkSessionExpired` starts a silent refresh in the
 * background, and this ORIGINAL request still rejects. Wait for that refresh
 * and replay exactly once. A failed refresh (after a gateway restart there is
 * no valid refresh chain) is rethrown: the query settles in `error` with no
 * data, which is precisely the set `removeAuthBanner`'s token-paste path
 * invalidates once the user signs in.
 *
 * A detail that fails for its own reasons (a 500 for that slug, a broken file)
 * is left out of `dataMap`, never held against the other packs: the catalog
 * row still proves the pack is installed, self-repair reads the LISTING, and
 * `installedThemeLoadFailed` reports the unstyled selection.
 */
async function fetchCatalog(hooks: CatalogFetchHooks, replayed = false): Promise<CatalogSnapshot> {
  const startSlug = hooks.activeSlug()
  const earlyDetail: Promise<CustomThemeData | null> = startSlug
    ? Promise.resolve()
        .then(() => api.themeDetail(startSlug))
        .then((d: CustomThemeData) => {
          if (hooks.superseded()) return d
          injectCustomThemeCSS(d)
          injectThemeFonts(d)
          hooks.onActiveDetail(d)
          return d
        })
        .catch(() => null)
    : Promise.resolve(null)
  let res: { themes?: ThemeListRow[] }
  try {
    res = await api.themes()
  } catch (e) {
    // An interposed proxy's challenge sets `authRequired` too, but no refresh is
    // ever started for it (`checkSessionExpired` needs the gateway's own
    // `X-Auth-Required`), so `awaitRefreshOrThrow` would find nothing pending and
    // the replay would re-fail — leaving the catalog settled in error with the
    // notice suppressed and no retry left. Throw instead, so it reaches the notice.
    const refreshable = e instanceof ApiError && e.authRequired && !e.edgeChallenge
    if (replayed || !refreshable) throw e
    await awaitRefreshOrThrow(e)
    return fetchCatalog(hooks, true)
  }
  if (hooks.superseded()) throw supersededError()
  const entries = res.themes || []
  const themes: ThemeEntry[] = entries.map(themeEntryFromRow)
  const catalogSlugs = new Set<string>(entries.map((t) => t.slug))
  const early = await earlyDetail
  if (hooks.superseded()) throw supersededError()
  // Fetch all theme details in parallel to avoid serial waterfall; the active
  // pack already came back above, so it is not fetched twice.
  const dataMap = new Map<string, CustomThemeData>()
  if (early && catalogSlugs.has(early.slug)) dataMap.set(early.slug, early)
  const pending = entries.filter((t) => !dataMap.has(t.slug))
  const results = await Promise.allSettled(pending.map((t) => api.themeDetail(t.slug)))
  if (hooks.superseded()) throw supersededError()
  // The cookie can lapse BETWEEN the listing and the details (a gateway restart
  // in that window): the list succeeded, a detail answers 403. Same recovery as
  // the listing -- wait for the silent refresh this denial started and replay
  // the whole fetch once; a failed refresh rethrows so the query settles in
  // `error` for the banner path. Never skip the pack: a denial is not the
  // pack's own failure, and committing without it would report it as broken.
  const denied = results.find(
    (r): r is PromiseRejectedResult => r.status === 'rejected' && r.reason instanceof ApiError && r.reason.authRequired,
  )
  if (denied) {
    // Same asymmetry as the listing above: a proxy challenge has no refresh to
    // wait for, so replaying it only spends another round-trip on the same
    // refusal. Throwing surfaces it through the Display panel's notice.
    if (replayed || (denied.reason as ApiError).edgeChallenge) throw denied.reason
    await awaitRefreshOrThrow(denied.reason)
    return fetchCatalog(hooks, true)
  }
  // Only the selected pack's sheets go into the page here: each new sheet
  // restyles the whole page, and the other packs' rules match nothing. A theme
  // picker readies them (`prewarmThemeSheets`); the apply effect adds or turns
  // on a pack's sheets when it is selected.
  const activeSlug = hooks.activeSlug()
  const refusals = new Map<string, string>()
  for (const [i, r] of results.entries()) {
    if (r.status === 'rejected') {
      // Only the pack's own refusal: another failure's `reason` is not about its files.
      const body = r.reason instanceof ApiError ? r.reason.body : ''
      const reason = parseErrorCode(body) === 'invalid_installed_theme' && parseErrorField(body, 'reason')
      if (reason) refusals.set(pending[i].slug, reason)
    } else {
      // A throw while building one pack's CSS leaves only that pack unstyled
      // (and out of the map, so it is reported), never the whole catalog.
      try {
        if (r.value.slug === activeSlug) {
          injectCustomThemeCSS(r.value)
          injectThemeFonts(r.value)
        } else {
          checkThemeSheets(r.value)
        }
        dataMap.set(r.value.slug, r.value)
      } catch {
        // Left out of the map on purpose; see above.
      }
    }
  }
  // The pack that was active when this load began is gone from the catalog:
  // its early-injected CSS is stale whatever is selected now, so it goes. The
  // render cache holds one key, for the CURRENT selection: if the user moved
  // onto another installed pack while this load was in flight, the apply
  // effect already wrote that pack's projection. Clear only when the vanished
  // pack is still the selection; self-repair then resets it.
  if (startSlug && !catalogSlugs.has(startSlug)) {
    if (startSlug === hooks.activeSlug()) clearCachedThemeData()
    removeCustomThemeCSS(startSlug)
  }
  return { themes, dataMap, refusals }
}

const EMPTY_THEMES: ThemeEntry[] = []

/**
 * Internal state hook — ONLY called once, by ThemeProvider. All theme state,
 * effects, listeners, and API calls live here. Consumers reach this via
 * useTheme() → useContext(ThemeContext), so there's exactly one subscription
 * regardless of how many components render it.
 */
function useThemeState(): ThemeContextValue {
  const [mode, setMode] = useState<ModePreference>(
    () => (safeGetItem('mc-theme') as ModePreference) || 'system'
  )
  const [colorTheme, setColorThemeState] = useState<ColorTheme>(
    () => (safeGetItem('mc-color-theme') as ColorTheme) || DEFAULT_COLOR_THEME
  )
  const [resolved, setResolved] = useState<ResolvedMode>(() => resolveMode(mode))
  // The per-slug detail the hook applies. Seeded from the render cache so a
  // cold load paints themed at once; the active pack's early fetch merges
  // into it ahead of the catalog, and every committed catalog replaces it
  // (keeping the last good detail of a listed pack whose reload failed).
  const [customThemeDataMap, setCustomThemeDataMap] = useState<Map<string, CustomThemeData>>(
    () => seedFromRenderCache(colorTheme, resolved, mode)
  )
  // Monotonic counter bumped on any change that affects computed CSS vars on
  // documentElement: mode change, color-theme change, and in-place edits to
  // the active custom theme (same slug, new values). Consumers that read the
  // DOM's computed styles (e.g. WidgetFrame serializing vars into an iframe)
  // include this in their memo deps so they re-read after the edit flow in
  // themeEditor dispatches CUSTOM_THEMES_CHANGED_EVENT.
  const [themeVersion, setThemeVersion] = useState(0)
  const bumpThemeVersion = useCallback(() => setThemeVersion(v => v + 1), [])
  // The detail map as last written, pending writes included, so a write is judged
  // against what is already held rather than against what React has committed.
  const dataMapRef = useRef(customThemeDataMap)
  // Every write to the detail map goes through here. Installing data equal to what is
  // held changes nothing, but it is not free: it hands React a new Map, which
  // re-renders the provider and re-runs the apply effect, and under test the catalog
  // lands after the test's act() scope, so each such write is an act() warning.
  // `skipEqual` drops it, and the caller then skips its version bump too. Returns
  // whether it wrote.
  const writeDataMap = useCallback((next: Map<string, CustomThemeData>, skipEqual: boolean): boolean => {
    if (skipEqual && sameThemeData(dataMapRef.current, next)) return false
    dataMapRef.current = next
    setCustomThemeDataMap(next)
    return true
  }, [])
  const [onboarded, setOnboarded] = useState(() => !!safeGetItem('mc-onboarded'))
  // Active installed theme's branding for shell text, left-rail logo, and favicon.
  const [brandName, setBrandName] = useState<string | null>(null)
  const [brandLogo, setBrandLogo] = useState<string | null>(null)
  const [brandFavicon, setBrandFavicon] = useState<string | null>(null)
  const [brandWelcome, setBrandWelcome] = useState<string | null>(null)
  // Lightweight "Applying…" indicator: true only while an INSTALLED theme's
  // async assets settle after a switch (built-ins/editor-customs are instant).
  const [themeSwitching, setThemeSwitching] = useState(false)
  const [overridesDropReport, setOverridesDropReport] = useState<OverridesDropReport | null>(null)
  // Timestamp of the current switch, for the ~150ms minimum-visible guard.
  const switchStartRef = useRef(0)
  // The two values above as last written, so the overrides settle writes only a
  // change. A same-value write is not free: React 18 skips it only while the
  // fiber and its alternate have no pending work, so the settle's unconditional
  // `null` / `false` re-rendered the provider just after mount.
  const switchingRef = useRef(false)
  const dropReportRef = useRef<OverridesDropReport | null>(null)
  // Current colorTheme, read synchronously in setColorTheme (via a ref so its
  // identity stays stable) to no-op a same-value re-select, and by setMode_ to
  // broadcast the colour it leaves unchanged.
  const colorThemeRef = useRef(colorTheme)
  useEffect(() => {
    colorThemeRef.current = colorTheme
  }, [colorTheme])
  // Current mode, which setColorTheme broadcasts unchanged: storage may be
  // blocked, and a default broadcast would reset the appearance.
  const modeRef = useRef(mode)
  useEffect(() => {
    modeRef.current = mode
  }, [mode])
  const [importOnboarded, setImportOnboarded] = useState(
    () => !!safeGetItem('mc-import-onboarded') || !!safeGetItem('mc-onboarded'),
  )
  const legacyOnboardedRef = useRef(
    !!safeGetItem('mc-onboarded') && !safeGetItem('mc-import-onboarded'),
  )
  const legacyMigrationStartedRef = useRef(false)
  const [themeBootReady, setThemeBootReady] = useState(false)
  // The serialized active detail last applied by the branding/overrides effect.
  // Every reload after the first resets this guard at its START (before the
  // early active-detail fetch) because a reinstalled pack can change assets on
  // disk without changing its detail JSON. Resetting up front means one reload
  // applies exactly once whether or not the detail changed: the early fetch's
  // effect run applies and re-arms the guard, and the catalog pass that follows
  // carries the same serialized data and is skipped.
  const appliedActiveRef = useRef<string | null>(null)
  const loadGenerationRef = useRef(0)

  const queryClient = useQueryClient()
  // One fetch of the catalog, shared by the boot query and the imperative
  // refresh below. Every await inside may resume after a newer fetch has
  // started (a reinstall event, a mutation's refresh, a query refetch), so the
  // fetch checks its generation -- and the query's own cancellation signal --
  // before writing any observable state, DOM, or cache data. The apply
  // effect's byte-identical guard is reset at the START of every reload after
  // the first, because a reinstalled pack can change assets on disk without
  // changing its detail JSON: one reload then applies exactly once whether or
  // not the detail changed (the early fetch's run applies and re-arms the
  // guard; the catalog pass carries the same serialized data and is skipped).
  // A committed catalog replaces the detail map, keeping the last good detail
  // (render-cache seed or an earlier load) of a listed pack whose reload
  // failed: the themed paint it produced stays up while the notice explains
  // the state, and the map write for a listed pack that never loaded is what
  // `installedThemeLoadFailed` derives from.
  const runCatalogFetch = useCallback(async (signal?: AbortSignal): Promise<CatalogSnapshot> => {
    const generation = ++loadGenerationRef.current
    if (generation > 1) appliedActiveRef.current = null
    // Only the provider's first load may skip a write that installs data the map
    // already holds (the render-cache seed, an empty catalog): the apply effect's
    // guard matches it, so the write would only re-render. A reload has just reset
    // that guard, and its equal write is what re-applies a reinstalled pack, so a
    // reload always writes.
    const skipEqual = generation === 1
    const superseded = () => signal?.aborted === true || loadGenerationRef.current !== generation
    const snapshot = await fetchCatalog({
      superseded,
      activeSlug: () => activeCustomSlug(colorThemeRef.current),
      onActiveDetail: (d) => {
        // An injection that changes the held detail and its version bump are
        // inseparable: consumers that snapshot the computed vars (widget/app
        // frames, artifact previews) re-read on this counter, and the catalog
        // pass may never reach its own bump if /api/themes fails.
        if (writeDataMap(new Map(dataMapRef.current).set(d.slug, d), skipEqual)) bumpThemeVersion()
      },
    })
    if (superseded()) throw supersededError()
    const currentSlug = activeCustomSlug(colorThemeRef.current)
    const listed = new Set(snapshot.themes.map((t) => t.value.slice('custom-'.length)))
    const next = new Map(snapshot.dataMap)
    if (currentSlug && listed.has(currentSlug) && !next.has(currentSlug)) {
      const kept = dataMapRef.current.get(currentSlug)
      if (kept) next.set(currentSlug, kept)
    }
    if (writeDataMap(next, skipEqual)) bumpThemeVersion()
    return snapshot
  }, [bumpThemeVersion, writeDataMap])

  // The installed-theme catalog is a query, so the app's existing recovery
  // paths own it: the token-paste sign-in invalidates every errored, data-less
  // query (`removeAuthBanner` in api/client), and the retry policy below covers
  // a tab that raced the gateway restart. Before this, the catalog was a
  // one-shot callback with no poll to bring it back, and either failure left
  // the selected theme's variables, fonts and branding unloaded until a reload.
  const catalogQuery = useQuery({
    queryKey: CATALOG_QUERY_KEY,
    queryFn: ({ signal }) => runCatalogFetch(signal),
    staleTime: Infinity,
    // An auth denial is `checkSessionExpired`'s to recover (silent refresh, or
    // the banner and its token paste); retrying it here would only 403 again.
    // While no catalog has ever loaded, anything else is the gateway still
    // booting or a tunnel 502/503: keep retrying, because a fetch that gave up
    // would leave the theme unstyled with no failed state to report and no
    // trigger left to recover on. Once a catalog IS loaded that justification
    // is gone (a failed refetch keeps the styles it has), so a refetch that
    // fails falls back to the app-wide policy instead of retrying forever.
    retry: (failureCount, error) => {
      // A proxy challenge is NOT exempted here, unlike the notice and the refresh
      // replay: this arm is the one that already does the right thing for it. Adding
      // `&& !edgeChallenge` would fall through to the line below, which retries
      // forever while no catalog has loaded -- retrying the very refusal this change
      // exists to stop retrying.
      if (error instanceof ApiError && error.authRequired) return false
      if (queryClient.getQueryData(CATALOG_QUERY_KEY) === undefined) return true
      return retryPolicy(failureCount, error)
    },
    // The shared curve: 1 s, 2 s, 4 s ... capped at 30 s, jittered on a 429.
    retryDelay: retryDelayPolicy,
  })
  // `failureReason` carries the last attempt's error while the query is still
  // retrying; `error` only once it has settled. The Display panel renders this
  // through `ErrorNotice`, so a catalog that will not load is never a silent
  // gap. While NO catalog has loaded the in-progress retry is reported too;
  // once one has, only a settled refetch failure is (the list may be stale),
  // not the single app-policy retry in between.
  const catalogFailure = catalogQuery.error ?? (catalogQuery.data === undefined ? catalogQuery.failureReason : null)
  // A gateway auth denial is withheld because the re-auth banner already owns that
  // recovery and a second notice would duplicate it. A proxy challenge has no such
  // owner -- no banner, no refresh, and `retry` refuses it -- so withholding it too
  // would leave the dashboard unstyled with nothing on screen saying why.
  const customThemesLoadError =
    catalogFailure instanceof Error
    && !(catalogFailure instanceof ApiError && catalogFailure.authRequired && !catalogFailure.edgeChallenge)
      ? catalogFailure
      : null
  const customThemes = catalogQuery.data?.themes ?? EMPTY_THEMES
  // Gate self-repair on the first custom-theme load so a persisted custom-<slug>
  // selection isn't reset to the default before the theme list has arrived.
  const customThemesLoaded = catalogQuery.data !== undefined
  const customThemesUpdatedAt = catalogQuery.dataUpdatedAt

  // One-shot refetch for the theme editor and Display panel, which await it
  // right after their own mutation. Deliberately not `refetch()`: that would
  // join the boot query's retry loop and hang a save/delete handler on a down
  // gateway. The in-flight boot fetch is cancelled first so a slow, stale
  // response cannot land after this fresh one and overwrite it (self-repair
  // would then miss a just-installed slug and persist a reset to the default).
  // Resolves `true` when the catalog now reflects the server, `false` when the
  // refresh failed -- it never rejects, because every caller's own write has
  // already landed and must not be reported as failed. On `false` the query is
  // invalidated without blocking the caller, so recovery resumes on its own
  // retry policy, and a caller that wants to select a slug decides from the
  // result whether the catalog can carry it yet. A refresh a newer fetch took
  // over hands nothing back: that fetch owns recovery.
  // Refreshes are serialized: two mutations back to back (an update, then a
  // delete) must not race their fetches, or the older one can land last and
  // resurrect the deleted entry in the cache.
  const refreshChainRef = useRef<Promise<unknown>>(Promise.resolve())
  const loadCustomThemes = useCallback((): Promise<boolean> => {
    const run = async (): Promise<boolean> => {
      await queryClient.cancelQueries({ queryKey: CATALOG_QUERY_KEY })
      try {
        queryClient.setQueryData(CATALOG_QUERY_KEY, await runCatalogFetch())
        return true
      } catch (e) {
        if (!(e instanceof DOMException && e.name === 'AbortError')) {
          void queryClient.invalidateQueries({ queryKey: CATALOG_QUERY_KEY })
        }
        return false
      }
    }
    const next = refreshChainRef.current.then(run, run)
    refreshChainRef.current = next
    return next
  }, [queryClient, runCatalogFetch])

  // Cross-instance changes (another tab, the editor's post-save broadcast). A
  // reload must supersede a load still in flight -- a reinstall during a slow
  // boot fetch has newer assets than the response that is still pending -- and
  // a query with no data yet would otherwise be joined, not replaced, so the
  // pending fetch is cancelled first (its late results are then discarded).
  // Also after a proven auth recovery: `removeAuthBanner` refetches only
  // errored queries with NO data, so a catalog that already held a snapshot
  // when its refresh met a terminal auth denial would keep that stale
  // snapshot (a deleted pack still listed) until something else invalidated
  // it. `mc-auth-recovered` fires only on a 2xx, an accepted token paste or
  // the desktop app's accepted sign-in, never on the banner's X.
  useEffect(() => {
    const handler = () => {
      void queryClient
        .cancelQueries({ queryKey: CATALOG_QUERY_KEY })
        .then(() => queryClient.invalidateQueries({ queryKey: CATALOG_QUERY_KEY }))
    }
    const onAuthRecovered = () => {
      void queryClient.invalidateQueries({
        queryKey: CATALOG_QUERY_KEY,
        predicate: (q) => q.state.status === 'error',
      })
    }
    window.addEventListener(CUSTOM_THEMES_CHANGED_EVENT, handler)
    window.addEventListener('mc-auth-recovered', onAuthRecovered)
    return () => {
      window.removeEventListener(CUSTOM_THEMES_CHANGED_EVENT, handler)
      window.removeEventListener('mc-auth-recovered', onAuthRecovered)
    }
  }, [queryClient])
  const { mutate: persistTheme } = useMutation({
    mutationFn: (body: {
      mode?: string
      color?: string
      translucent_panels?: TranslucentPanelsStored
      onboarded?: boolean
      import_onboarded?: boolean
    }) => api.updateThemeConfig(body),
  })
  // Its own observer: a mode or colour write right after would drop this save's onError.
  const { mutate: persistSchedule } = useMutation({
    mutationFn: (body: { schedule_light: string; schedule_dark: string }) => api.updateThemeConfig(body),
  })
  const { schedule, setSchedule, setSunSchedule, adoptSchedule, saveFailed: scheduleSaveFailed } = useThemeSchedule(mode, setResolved, persistSchedule)

  // Fetch workspace theme config from server on boot.
  // Server is the source of truth; localStorage is a render cache.
  const { data: bootData, isFetched: themeBootFetched, refetch: retryThemeBoot } = useQuery({
    queryKey: ['theme-boot'],
    queryFn: () => api.themeBoot(),
    staleTime: Infinity,  // only need it once on mount
    retry: false,         // if server unavailable, fall back to localStorage silently
  })
  // A read that failed has nothing to apply, so the boot is done the moment it
  // settles. Set the flag while rendering (React re-runs this component before it
  // commits) instead of from the effect below, a second commit that changed nothing.
  if (themeBootFetched && !bootData && !themeBootReady) setThemeBootReady(true)

  // A read that returned data is applied the same way: the state it sets (mode,
  // colour, the first-run flags) and `themeBootReady` are all updated while
  // rendering, the first time this data is seen, so the commit that carries the
  // data already carries its effect. From an effect that was a second commit. The
  // flags and `themeBootReady` still change together, which the first-run effects
  // that key on `themeBootReady` rely on. What stays in the effect below reaches
  // outside React: localStorage, the workspace, the glass switch.
  //
  // `bootApplied` records the data that was applied and what rendering decided
  // about it. By the time the effect runs the state already holds the data's
  // values, so the effect could not tell that the mode or colour changed, or
  // which first-run branch applies; it carries out the record instead of
  // deciding again.
  const [bootApplied, setBootApplied] = useState<{
    data: NonNullable<typeof bootData>
    modeChanged: boolean
    colorChanged: boolean
    // 'migrate': a browser that finished first run before the server tracked it
    // publishes that. 'adopt': the server's flags win. 'keep': an earlier read
    // already started the migration, so a later read leaves the flags alone.
    onboarding: 'migrate' | 'adopt' | 'keep'
  } | null>(null)
  if (themeBootFetched && bootData && bootData !== bootApplied?.data) {
    const modeChanged = !!bootData.mode && bootData.mode !== mode
    const colorChanged = !!bootData.color && bootData.color !== colorTheme
    const hasOnboardingState =
      typeof bootData.onboarded === 'boolean'
      && typeof bootData.import_onboarded === 'boolean'
    const needsLegacyMigration =
      hasOnboardingState
      && legacyOnboardedRef.current
      && (!bootData.onboarded || !bootData.import_onboarded)
    // Both refs are written only after a commit (by the effect below and its
    // mutation's callback), so reading them while rendering sees what an earlier
    // read left.
    const onboarding = legacyMigrationStartedRef.current
      ? 'keep'
      : needsLegacyMigration ? 'migrate' : 'adopt'
    // Saved as a pair; a workspace that never saved one keeps this browser's.
    // Merged, so this browser keeps its own sunrise and sunset method and location.
    const servedSchedule = bootData.schedule_light || bootData.schedule_dark
      ? { ...schedule, ...normalizeThemeSchedule(bootData.schedule_light, bootData.schedule_dark) }
      : null
    if (servedSchedule) adoptSchedule(servedSchedule)
    if (modeChanged) {
      setMode(bootData.mode as ModePreference)
      setResolved(resolveMode(bootData.mode as ModePreference, servedSchedule ?? schedule))
    }
    if (colorChanged) setColorThemeState(bootData.color)
    if (onboarding === 'migrate') {
      setOnboarded(true)
      setImportOnboarded(true)
    } else if (onboarding === 'adopt') {
      if (typeof bootData.onboarded === 'boolean') setOnboarded(bootData.onboarded)
      if (typeof bootData.import_onboarded === 'boolean') setImportOnboarded(bootData.import_onboarded)
    }
    if (!themeBootReady) setThemeBootReady(true)
    setBootApplied({ data: bootData, modeChanged, colorChanged, onboarding })
  }

  useEffect(() => {
    if (!bootApplied) return
    const { data, modeChanged, colorChanged, onboarding } = bootApplied
    if (modeChanged) safeSetItem('mc-theme', data.mode)
    if (colorChanged) safeSetItem('mc-color-theme', data.color)
    // The Translucent panels switch, workspace-backed the same way. '' is a
    // workspace that predates the key: the browser copy is then the only
    // record of the choice, so an ON copy is published once, after which the
    // workspace value is the one every browser adopts. The absent (off)
    // copy is not published: it is also what a fresh browser holds.
    if (data.translucent_panels === '' && readLiquidGlass()) {
      persistTheme({ translucent_panels: 'on' })
    } else {
      adoptServerLiquidGlass(data.translucent_panels)
    }
    if (onboarding === 'migrate') {
      legacyMigrationStartedRef.current = true
      persistTheme(
        { onboarded: true, import_onboarded: true },
        {
          onSuccess: () => {
            safeSetItem('mc-import-onboarded', '1')
            legacyOnboardedRef.current = false
          },
        },
      )
    } else if (onboarding === 'adopt') {
      if (typeof data.onboarded === 'boolean') {
        if (data.onboarded) {
          safeSetItem('mc-onboarded', '1')
        } else {
          safeRemoveItem('mc-onboarded')
        }
      }
      if (typeof data.import_onboarded === 'boolean') {
        if (data.import_onboarded) {
          safeSetItem('mc-import-onboarded', '1')
        } else {
          safeRemoveItem('mc-import-onboarded')
        }
      }
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bootApplied])

  // Derived, not stored: a flag set inside `loadCustomThemes` and reset on a
  // selection change went stale the moment the picker moved to a LISTED pack
  // whose detail had already failed — nothing recomputed it until the next
  // catalog load, so the custom attribute was applied with no injected block.
  // Computed from the same inputs on every render, it is right for the current
  // selection whenever the catalog or the detail map changes. False until the
  // catalog has loaded so an uncached cold load keeps its custom attribute.
  const { active: highContrast } = useContrastPreference()
  const activeSlugForFailure = activeCustomSlug(colorTheme)
  const installedThemeLoadFailed =
    customThemesLoaded
    && activeSlugForFailure !== null
    && customThemes.some((t) => t.value === colorTheme)
    && !customThemeDataMap.has(activeSlugForFailure)
  const installedThemeLoadReason = installedThemeLoadFailed
    ? catalogQuery.data?.refusals.get(activeSlugForFailure) ?? null
    : null

  // A relay Crew in front paints its own mode over this one, unsaved (themeModeOverride.ts).
  const modeOverride = useThemeModeOverride()
  // What is painted, and what every reader of the context's `theme` gets (top-bar art).
  const painted = modeOverride ?? resolved
  useEffect(() => {
    // A kept custom selection whose pack is listed but whose detail failed has
    // no injected `[data-theme="custom-<slug>-<mode>"]` block to match, so the
    // attribute would fall through to the bare `:root` (dark) palette — in
    // light mode, no readable surface. Paint the default built-in's attribute
    // instead while leaving `colorTheme` (the selection) untouched, so the
    // picker still shows the user's choice and the notice explains the state.
    // A pack whose detail is merely pending (no error yet) keeps its custom
    // attribute, as does the render-cache seed path.
    const unstyledFailure = installedThemeLoadFailed
    // The shell reads `data-mode` for a Scheduled preference (`data-mode-pref`), so while a
    // borrowed mode is painted it is handed the person's own resolved mode as the preference:
    // the process-wide native theme never takes the borrowed one.
    const shellPref = modeOverride !== null && mode === 'schedule' ? resolved : mode
    applyTheme(unstyledFailure ? DEFAULT_COLOR_THEME : colorTheme, painted, shellPref, highContrast)
    bumpThemeVersion()
  }, [painted, modeOverride, resolved, colorTheme, mode, bumpThemeVersion, installedThemeLoadFailed, highContrast])

  // Tell the Electron shell which mode PREFERENCE is active, so it can set
  // `nativeTheme.themeSource` to match ('system' under Auto). Pushed on change
  // rather than only pulled on window focus so switching Dark → Auto un-pins
  // `prefers-color-scheme` immediately; Chromium then fires a change event on
  // the media query below if the effective value moved. No-op in a browser.
  // Scheduled has no OS-side equivalent, so the shell is pinned to what it resolved to.
  useEffect(() => {
    const bridge = window.electronAPI
    bridge?.setThemeMode?.(mode === 'schedule' ? resolved : mode)
  }, [mode, resolved, modeOverride])

  // Sync the Windows titleBarOverlay colors whenever the painted dark/light
  // mode changes. The overlay strip must match the dashboard chrome at all
  // times, a Remote Crew's lent mode included; the shell stores it on this
  // window only, so no other window and no native theme takes it.
  useEffect(() => {
    const bridge = window.electronAPI
    bridge?.setTitleBarOverlayTheme?.(painted)
  }, [painted])

  // Read the target token, not body.backgroundColor: the body's colour
  // transition can still be between palettes when this frame runs.
  useEffect(() => {
    const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
    if (!meta) return
    const id = requestAnimationFrame(() => {
      const background = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()
      if (background) meta.content = background
    })
    return () => cancelAnimationFrame(id)
  }, [resolved, colorTheme, themeVersion])

  // Report the resolved accent to the Electron shell (if present) so the NEXT
  // launch's boot splash (loading.html) paints in the user's chosen colour.
  // Reads the computed --accent after paint; a no-op in a plain browser. Not while a
  // relay Crew's mode is painted over the person's own: the shell saves this one.
  useEffect(() => {
    const bridge = window.electronAPI
    if (!bridge?.setThemeAccent || modeOverride !== null) return
    const id = requestAnimationFrame(() => {
      const hex = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()
      if (hex) bridge.setThemeAccent!(hex)
    })
    return () => cancelAnimationFrame(id)
  }, [resolved, colorTheme, themeVersion, modeOverride])

  useEffect(() => {
    const handler = (e: Event) => {
      const { mode: m, colorTheme: ct } = (e as CustomEvent).detail
      setMode(m)
      setResolved(resolveMode(m))
      setColorThemeState(ct)
    }
    window.addEventListener(SYNC_EVENT, handler)
    return () => window.removeEventListener(SYNC_EVENT, handler)
  }, [])

  // The documents that follow another document's picks (themeFollowsStorage.ts):
  // the picker writes `mc-theme` / `mc-color-theme`, and `storage` delivers
  // each write here. An ordinary tab keeps the gateway as its source of truth.
  useEffect(() => {
    if (!followsStoredTheme()) return
    const onStorage = (e: StorageEvent) => {
      if (e.key === 'mc-theme' || e.key === null) {
        const m = (localStorage.getItem('mc-theme') as ModePreference) || 'system'
        setMode(m)
        setResolved(resolveMode(m))
      }
      if (e.key === 'mc-color-theme' || e.key === null) {
        setColorThemeState((localStorage.getItem('mc-color-theme') as ColorTheme) || DEFAULT_COLOR_THEME)
      }
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])

  useEffect(() => {
    if (mode !== 'system') return
    const mql = window.matchMedia('(prefers-color-scheme: dark)')
    const handler = () => setResolved(getSystemMode())
    mql.addEventListener('change', handler)
    return () => mql.removeEventListener('change', handler)
  }, [mode])

  const setMode_ = useCallback((pref: ModePreference) => {
    safeSetItem('mc-theme', pref)
    setMode(pref)
    setResolved(resolveMode(pref))
    broadcast(pref, colorThemeRef.current)
    persistTheme({ mode: pref })
  }, [persistTheme])

  // From Scheduled, a toggle is a manual pick of the other appearance: a hop to
  // Auto would often change nothing on screen.
  const cycleMode = useCallback(() => {
    const next: ModePreference = mode === 'schedule'
      ? (resolved === 'dark' ? 'light' : 'dark')
      : mode === 'system' ? 'light' : mode === 'light' ? 'dark' : 'system'
    setMode_(next)
  }, [mode, resolved, setMode_])

  const setColorTheme = useCallback((t: ColorTheme) => {
    // No-op a same-value re-select: nothing changes, and flipping themeSwitching
    // on for an installed slug here would never clear (the apply effect only runs
    // when colorTheme actually changes), wedging the "Applying…" indicator.
    if (t === colorThemeRef.current) return
    safeSetItem('mc-color-theme', t)
    // Show the "Applying…" indicator only for installed themes, whose branding
    // + overrides.css apply asynchronously. Built-ins / editor customs (L0) are
    // instant, so we don't flash for them. A ~150ms minimum-visible guard in
    // the apply effect below prevents flicker.
    // Read from the query cache, not a render-synced ref: a caller that
    // selects right after `loadCustomThemes()` runs before React commits the
    // new catalog, and a ref filled by an effect would still say "not
    // installed" for the pack just installed.
    const installed = queryClient.getQueryData<CatalogSnapshot>(CATALOG_QUERY_KEY)?.themes.some(
      (entry) => entry.installed && entry.value === t,
    )
    if (installed) {
      switchStartRef.current = Date.now()
      switchingRef.current = true
      setThemeSwitching(true)
    }
    setColorThemeState(t)
    broadcast(modeRef.current, t)
    persistTheme({ color: t })
  }, [persistTheme, queryClient])

  // Apply the active installed theme's branding + scoped overrides.css; revert
  // for built-ins / L0. The pack's own CSS and fonts are injected here too.
  // When a switch flipped `themeSwitching` on, clear it once the async
  // overrides fetch settles — held for a ~150ms minimum so it doesn't flicker.
  // The active pack's detail as last applied, serialized. A re-run that carries
  // byte-identical data (render-cache seed -> early fetch -> full catalog on one
  // cold load) must not tear down and refetch overrides.css: it has nothing to
  // settle and would only blink the overrides off and on. Superseding is by
  // generation counter rather than a per-run cleanup flag, because React runs
  // the previous cleanup even when the new run is skipped — a flag there would
  // orphan the in-flight settle and wedge the "Applying…" indicator.
  const applyGenerationRef = useRef(0)
  useEffect(() => {
    suspendThemeOverrides(highContrast)
  }, [highContrast])
  useEffect(() => {
    const active = colorTheme.startsWith('custom-')
      ? customThemeDataMap.get(colorTheme.slice('custom-'.length))
      : undefined
    const serialized = active ? JSON.stringify(renderCacheProjection(active)) : null
    if (serialized !== null && serialized === appliedActiveRef.current) return
    // Persist only when this effect will apply changed active data. A built-in
    // selection leaves nothing to seed from, so its fixed cache key is removed.
    // A custom selection with no data is NOT a reason to clear: the pack may be
    // listed but its detail failed (installedThemeLoadFailed), or may still be
    // pending, and the cache is exactly what keeps the next cold load themed.
    // The only other clear path is `loadCustomThemes`, when the cached slug has
    // left the catalog.
    if (active) writeCachedThemeData(active)
    else if (!colorTheme.startsWith('custom-')) clearCachedThemeData()
    appliedActiveRef.current = serialized
    // The catalog puts only the pack selected at load into the page, so a pack
    // selected later gets its sheets here: a parked sheet is turned on, a
    // missing one is added, and an unchanged one is left as it is.
    if (active) {
      try {
        injectCustomThemeCSS(active)
        injectThemeFonts(active)
      } catch {
        // The catalog already built these sheets, so this does not throw for a
        // listed pack; a throw keeps the page on the sheets it has.
      }
    }
    const generation = ++applyGenerationRef.current
    const superseded = () => applyGenerationRef.current !== generation
    try {
      const appliedBranding = applyThemeBranding(active)
      setBrandName(active?.assets?.branding?.botName ?? null)
      setBrandLogo(appliedBranding.logo)
      setBrandFavicon(appliedBranding.favicon)
      setBrandWelcome(appliedBranding.welcome)
      // A custom selection with no data yet keeps the shell's art, as it keeps the cache.
      if (active || !colorTheme.startsWith('custom-')) {
        reportThemeSplash(appliedBranding.splash, active?.assets?.branding?.splashFit, superseded)
      }
    } catch {
      // A branding-application throw must not skip the overrides settle below,
      // which is what clears the "Applying…" indicator — otherwise it wedges.
      setBrandName(null)
      setBrandLogo(null)
      setBrandFavicon(null)
      setBrandWelcome(null)
    }
    applyThemeOverrides(active)
      .then((report) => {
        // Publish (or clear) the drop report for the ACTIVE theme only — a
        // resolve from a superseded switch is filtered by the generation check,
        // and applyThemeOverrides itself returns null for a superseded token.
        if (superseded() || (report === null && dropReportRef.current === null)) return
        dropReportRef.current = report
        setOverridesDropReport(report)
      })
      .finally(() => {
        if (superseded() || !switchingRef.current) return
        const remaining = Math.max(0, 150 - (Date.now() - switchStartRef.current))
        window.setTimeout(() => {
          if (superseded()) return
          switchingRef.current = false
          setThemeSwitching(false)
        }, remaining)
      })
  }, [colorTheme, customThemeDataMap])

  // Readies every installed pack for its first switch: its CSS goes in parked
  // (parsed, matching nothing) and its fonts go in on. Adding @font-face rules
  // makes the browser lay out all text on the page again, so a theme picker
  // calls this once its page is idle, where there is little text, instead of
  // the switch (or the dashboard's load) paying for it. A pack whose font
  // family a face in the page already uses gets its fonts parked instead, so
  // an unselected pack never changes the font of the theme on screen.
  const prewarmThemeSheets = useCallback(() => {
    // @font-face rules apply to the whole document: turning on a face whose
    // family is already in use would change the font of whatever draws with it.
    const used = pageFontFamilies()
    for (const theme of customThemeDataMap.values()) {
      try {
        injectCustomThemeCSS(theme, true)
        const families = themeFontFamilies(theme).map(familyKey)
        const clash = families.some((family) => used.has(family))
        injectThemeFonts(theme, clash)
        if (!clash) families.forEach((family) => used.add(family))
      } catch {
        // The catalog already built these sheets, so this does not throw for
        // a listed pack; a throw leaves the pack to its switch.
      }
    }
  }, [customThemeDataMap])

  // The look preview frame follows the parent's picks (see the storage listener
  // below), so it readies the installed packs too, once it is idle.
  useThemeSheetsPrewarm(isLookPreviewFrame() ? prewarmThemeSheets : undefined)

  // Self-repair: a persisted selection that is no longer listed falls back to
  // the default built-in — a quick pre-apply validity check at boot (and after
  // any theme-list refresh). Two dangling cases:
  //   1. An unknown *built-in* value (e.g. a theme removed in a newer build,
  //      like the retired 'lumon') — can never become valid, so repair at once.
  //      A downstream-registered theme (registerTheme → REGISTERED_THEMES) is a
  //      valid built-in picker entry too, so it must count as known here — else
  //      selecting an edition theme (LCARS, Lumon, …) would bounce to the
  //      default, since it isn't in the core THEMES array.
  //   2. A dangling custom-<slug> whose pack is uninstalled — repair once the
  //      theme list has loaded (gated so a valid install isn't reset early).
  useEffect(() => {
    if (
      !colorTheme.startsWith('custom-') &&
      !THEMES.some(t => t.value === colorTheme) &&
      !REGISTERED_THEMES.some(t => t.value === colorTheme)
    ) {
      setColorTheme(DEFAULT_COLOR_THEME)
      return
    }
    if (!customThemesLoaded) return
    //   3. A custom-<slug> that a REGISTERED theme shadows. The pack is still
    //      installed, so case 2 does not fire, but the pack row is filtered out of
    //      `allThemes` — leaving the user on the near-unstyled pack rendering with
    //      no selected row in the picker and no way back. Migrate to the registered
    //      slug, which is the same theme properly styled, rather than resetting to
    //      the default and losing their choice entirely.
    //      Scoped to INSTALLED packs, matching the `allThemes` filter: an
    //      editor-created theme is never filtered out, so it is still selectable
    //      and must not be migrated away from the user.
    if (colorTheme.startsWith('custom-')) {
      const slug = colorTheme.slice('custom-'.length)
      const shadowed =
        REGISTERED_THEMES.some(t => t.value === slug) &&
        customThemes.some(t => t.value === colorTheme && t.installed)
      if (shadowed) {
        setColorTheme(slug)
        return
      }
      if (!customThemes.some(t => t.value === colorTheme)) {
        setColorTheme(DEFAULT_COLOR_THEME)
      }
    }
  }, [customThemesLoaded, colorTheme, customThemes, setColorTheme])

  /** Add a new custom theme via API, inject CSS, and select it. */
  const addCustomTheme = useCallback(async (data: Omit<CustomThemeData, 'slug'> & { slug?: string }) => {
    const res = await api.createTheme(data)
    if (!res.ok) throw new Error(res.error || i18nT('components.themeEditor.failed_to_save_theme'))
    const theme: CustomThemeData = res.theme
    injectCustomThemeCSS(theme)
    if (!(await loadCustomThemes())) {
      // The create landed but the list refresh did not. Seed the catalog with
      // the theme the server just returned so selecting it below is not read by
      // self-repair as a dangling slug; the invalidated query replaces this with
      // the server's list as soon as it can.
      queryClient.setQueryData<CatalogSnapshot>(CATALOG_QUERY_KEY, (old) => {
        // Never seed a catalog that has not loaded: a synthetic one-entry
        // snapshot would flip the boot query's "no catalog yet" retry branch to
        // the single app-policy retry and leave every other pack absent.
        // Self-repair is disarmed while nothing has loaded, so nothing is lost.
        if (old === undefined) return old
        const value = `custom-${theme.slug}`
        return {
          themes: old.themes.some((t) => t.value === value)
            ? old.themes
            : [...old.themes, { value, label: `${theme.emoji} ${theme.name}`, custom: true, installed: false }],
          dataMap: new Map(old.dataMap).set(theme.slug, theme),
          refusals: old.refusals,
        }
      })
      writeDataMap(new Map(dataMapRef.current).set(theme.slug, theme), false)
    }
    setColorTheme(`custom-${theme.slug}`)
    broadcastCustomThemesChanged()
    return theme
  }, [loadCustomThemes, queryClient, setColorTheme, writeDataMap])

  /**
   * Delete a custom theme via API. The render cache holds one pack, the
   * active one, so it is only stale when that pack is the one being deleted;
   * deleting another pack leaves the next cold load's themed first paint alone.
   */
  const deleteCustomTheme = useCallback(async (slug: string) => {
    await api.deleteTheme(slug)
    removeCustomThemeCSS(slug)
    if (colorTheme === `custom-${slug}`) {
      clearCachedThemeData()
      setColorTheme(DEFAULT_COLOR_THEME)
    }
    await loadCustomThemes()
    broadcastCustomThemesChanged()
  }, [colorTheme, setColorTheme, loadCustomThemes])

  // Combined themes list: built-in + registered + custom. `builtinThemes()` (not
  // `THEMES`) so a descriptive built-in name is resolved for the current language
  // on every render; every consumer reads `allThemes`, so none of them needs a
  // resolver.
  //
  // An installed pack whose slug matches a REGISTERED theme is dropped, because
  // the two would render as two picker rows for one theme and the pack row is the
  // broken one. `registerTheme()` de-duplicates against `THEMES` and
  // `REGISTERED_THEMES`, but an installed pack arrives asynchronously from
  // `GET /api/themes` — long after registration — so it cannot be caught there.
  // The values differ (`lcars` vs `custom-lcars`), which is exactly why nothing
  // flagged it: a registered theme's CSS is keyed to `[data-theme="lcars-dark"]`
  // while a pack renders under `[data-theme="custom-lcars-dark"]`, so the pack
  // copy shows only the flat variables in its `variables.json` and loses every
  // structural rule the registered theme ships. Registration wins: it is the
  // build-time contribution that carries the real stylesheet.
  // Scoped to INSTALLED packs. An editor-created custom theme that happens to
  // share a slug is the user's own object with edit/delete affordances keyed off
  // this list, so filtering it would hide it from the editor with no way to reach
  // or remove it — a worse failure than the duplicate row.
  const registeredSlugs = new Set(REGISTERED_THEMES.map(t => t.value))
  const allThemes: ThemeEntry[] = [
    ...builtinThemes(),
    ...REGISTERED_THEMES,
    ...customThemes.filter(
      t => !(t.installed && registeredSlugs.has(t.value.replace(/^custom-/, ''))),
    ),
  ]

  const markOnboarded = useCallback(() => {
    safeSetItem('mc-onboarded', '1')
    setOnboarded(true)
    persistTheme({ onboarded: true })
  }, [persistTheme])

  const markImportOnboarded = useCallback(() => {
    safeSetItem('mc-import-onboarded', '1')
    setImportOnboarded(true)
  }, [])

  return {
    theme: painted,
    preference: mode,
    cycle: cycleMode,
    setTheme: setMode_,
    schedule,
    setSchedule,
    setSunSchedule,
    scheduleSaveFailed,
    colorTheme,
    paintedTheme: highContrast ? HIGH_CONTRAST_THEME : colorTheme,
    setColorTheme,
    themeSwitching,
    overridesDropReport,
    installedThemeLoadFailed,
    installedThemeLoadReason,
    customThemesLoadError,
    customThemesLoaded,
    customThemesUpdatedAt,
    allThemes,
    brandName,
    brandLogo,
    brandFavicon,
    brandWelcome,
    customThemes,
    customThemeDataMap,
    prewarmThemeSheets,
    themeVersion,
    onboarded,
    importOnboarded,
    themeBootReady,
    themeBootRead: !!bootData,
    firstRunCards: bootData?.first_run_cards === true,
    retryThemeBoot,
    markOnboarded,
    markImportOnboarded,
    addCustomTheme,
    deleteCustomTheme,
    loadCustomThemes,
  }
}
