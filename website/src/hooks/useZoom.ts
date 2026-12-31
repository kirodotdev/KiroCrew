import { useState, useEffect, useLayoutEffect, useCallback } from 'react'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'
import { isTouchFirst } from '../lib/touchLayoutForm'
import { isEmbeddedPane } from '../lib/embedded'
import { VIEWPORT_SCALE_KEY, applyViewportScale, clampViewportScale, installViewportScaleRotationReapply, stepViewportScale } from '../utils/viewportScale'
import { OPENDYSLEXIC_BODY_STACK, OPENDYSLEXIC_MONO_STACK, ATKINSON_BODY_STACK, ATKINSON_MONO_STACK } from '../utils/fontFamilyOptions'
import { resolveCustomFontFamily, CUSTOM_FONT_STORAGE_KEY, CUSTOM_FONT_LIGATURES_STORAGE_KEY } from '../utils/customFont'

export type FontFamily = 'sans' | 'mono' | 'system' | 'opendyslexic' | 'atkinson' | 'custom'

// The keyboard font-cycle rotates only the five presets — 'custom' is excluded
// on purpose: it is meaningless without a font chosen in the picker (it would
// land on a Sans look-alike dead stop), mirroring the DisplayTab quick-toggle
// filter. Cycling while family === 'custom' falls through to 'sans' (indexOf
// returns -1), a sensible exit back to the presets.
const FAMILIES: Exclude<FontFamily, 'custom'>[] = ['sans', 'mono', 'system', 'opendyslexic', 'atkinson']
// The two theme-able options read a role token an installed pack can fill, so a
// pack's proportional face reaches Sans and its monospace face reaches Mono. An
// unfilled token falls through to Kiro Crew's own stack, which is what leaves a
// colour-only pack (or a pack that ships just one role) on the built-in families.
// System deliberately reads no token: the OS face is the one choice a theme must
// never be able to take away.
// OpenDyslexic is bundled (see index.css @font-face) and deliberately does NOT
// read a theme token — an accessibility choice must not be hijackable by a pack
// declaring its own proportional face. The CSS stack itself lives in
// utils/fontFamilyOptions.ts so the ESLint i18n exemption covers only that one
// file rather than this hook.
// 'custom' is intentionally absent: its stack is resolved at apply time from the
// user's typed family (resolveCustomFontFamily), not a fixed literal.
const FAMILY_MAP: Record<Exclude<FontFamily, 'custom'>, string> = {
  sans: "var(--theme-font-sans, var(--script-fallbacks),'Space Grotesk',-apple-system,BlinkMacSystemFont,sans-serif)",
  mono: "var(--theme-font-mono, var(--script-fallbacks-mono),'JetBrains Mono',ui-monospace,SFMono-Regular,monospace)",
  system: "var(--script-fallbacks),-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif",
  opendyslexic: OPENDYSLEXIC_BODY_STACK,
  atkinson: ATKINSON_BODY_STACK,
}

// Native zoom bridge exposed by electron/preload.js. Chromium's per-origin
// zoom (what Cmd/Ctrl +/- changes) is the ONLY zoom mechanism in KiroCrew:
// the desktop app exposes read/write access to it over IPC, and Chromium
// itself persists the factor per-origin across launches. In a plain browser
// the bridge is absent — a web page cannot drive the browser's native zoom —
// so a desktop browser falls back to a keyboard-shortcut hint
// (`zoomSupported: false`) and a touch browser scales through the viewport meta
// (`pageZoom`, utils/viewportScale.ts).
const zoomAPI = (): ZoomAPI | undefined => window.zoomAPI

// Legacy page-side scaling (removed): a CSS `zoom` on #root ('mc-zoom') and an
// html font-size scale ('mc-font-scale') that stacked with native zoom into
// three multiplying mechanisms. One-time migration: fold the combined legacy
// scale into the native zoom factor (desktop only — browsers can't be set
// programmatically), then drop the keys so page scaling never re-applies.
const LEGACY_ZOOM_KEY = 'mc-zoom'
const LEGACY_FONT_SCALE_KEY = 'mc-font-scale'
function migrateLegacyScale(api: ZoomAPI | undefined) {
  const zoomRaw = safeGetItem(LEGACY_ZOOM_KEY)
  const fontRaw = safeGetItem(LEGACY_FONT_SCALE_KEY)
  if (zoomRaw === null && fontRaw === null) return
  localStorage.removeItem(LEGACY_ZOOM_KEY)
  localStorage.removeItem(LEGACY_FONT_SCALE_KEY)
  if (!api) return
  const zoom = parseInt(zoomRaw || '100', 10)
  const font = parseInt(fontRaw || '100', 10)
  if (Number.isNaN(zoom) || Number.isNaN(font)) return
  const combined = (zoom / 100) * (font / 100)
  if (Math.abs(combined - 1) < 0.005) return
  // Same bounds as electron/zoom.js (main clamps again regardless).
  void api.set(Math.min(3, Math.max(0.5, combined))).catch(() => {})
}

/** The saved touch-browser scale, clamped to the ladder (100 when unset or unreadable). */
function readViewportScale(): number {
  const raw = safeGetItem(VIEWPORT_SCALE_KEY)
  return raw === null ? 100 : clampViewportScale(parseInt(raw, 10))
}

export function useZoom() {
  // A touch browser has no zoom a page can drive, so Zoom Level scales the page
  // through the viewport meta instead (utils/viewportScale.ts). Only when the
  // native bridge is absent, so it never stacks with the desktop app's zoom. A
  // desktop browser keeps its own Cmd/Ctrl +/- and ignores the viewport meta.
  // shortcut: read once per load, like utils/pageZoom.ts; a device that changes
  // its pointer class (an iPad gaining a trackpad) needs a reload to follow.
  // The saved scale is applied after mount, so a load relays out once.
  // Top-level window only: a browser applies only the top document's viewport
  // meta, so a framed page (a remote Crew pane in InstancesViewport, or a framed
  // /embed page) keeps the hint instead of a stepper that would change nothing.
  const [pageZoom] = useState(() => !zoomAPI() && isTouchFirst() && !isEmbeddedPane())
  // Percent view of the native zoom factor (100 = 1.0), or of the page scale on
  // a touch browser. Elsewhere in a browser it stays 100 and zoomSupported is
  // false, so the value is never shown there.
  const [zoom, setZoomPct] = useState(() => (pageZoom ? readViewportScale() : 100))
  const zoomSupported = !!zoomAPI() || pageZoom

  useLayoutEffect(() => {
    if (pageZoom) applyViewportScale(zoom)
  }, [pageZoom, zoom])
  // A rotation can drop the page scale; this puts it back (utils/viewportScale.ts).
  useEffect(() => (pageZoom ? installViewportScaleRotationReapply() : undefined), [pageZoom])
  const setPageZoom = useCallback((pct: number) => {
    const next = clampViewportScale(pct)
    safeSetItem(VIEWPORT_SCALE_KEY, String(next))
    setZoomPct(next)
  }, [])
  const [family, setFamily] = useState<FontFamily>(
    () => (safeGetItem('mc-font-family') as FontFamily) || 'sans'
  )
  // The family named by the 'custom' option. Persisted separately so switching
  // Custom → Sans → Custom keeps the typed family, and applied to --font-body
  // only while `family === 'custom'`.
  const [customFontFamily, setCustom] = useState<string>(
    () => safeGetItem(CUSTOM_FONT_STORAGE_KEY) || ''
  )
  // Whether the Custom font shows ligatures. Default on (only the explicit
  // string 'false' disables), so existing custom users keep today's behaviour.
  const [customFontLigatures, setLigatures] = useState<boolean>(
    () => safeGetItem(CUSTOM_FONT_LIGATURES_STORAGE_KEY) !== 'false'
  )

  useEffect(() => {
    const api = zoomAPI()
    migrateLegacyScale(api)
    if (!api) return
    let alive = true
    const sync = () => {
      void api.get().then(f => { if (alive) setZoomPct(Math.round(f * 100)) }).catch(() => {})
    }
    sync()
    // Native zoom changes from OUTSIDE this hook (View menu Cmd/Ctrl +/-,
    // ctrl+wheel) resize the CSS-pixel viewport, which fires window 'resize'.
    // Re-reading on resize keeps the Settings stepper live without a push
    // channel; plain window resizes just re-read an unchanged value.
    window.addEventListener('resize', sync)
    return () => { alive = false; window.removeEventListener('resize', sync) }
  }, [])


  const applyResult = useCallback((p: Promise<number>) => {
    void p.then(f => setZoomPct(Math.round(f * 100))).catch(() => {})
  }, [])
  const zoomIn = useCallback(() => {
    const api = zoomAPI()
    if (api) applyResult(api.step(1))
    else if (pageZoom) setPageZoom(stepViewportScale(zoom, 1))
  }, [applyResult, pageZoom, setPageZoom, zoom])
  const zoomOut = useCallback(() => {
    const api = zoomAPI()
    if (api) applyResult(api.step(-1))
    else if (pageZoom) setPageZoom(stepViewportScale(zoom, -1))
  }, [applyResult, pageZoom, setPageZoom, zoom])
  const reset = useCallback(() => {
    const api = zoomAPI()
    if (api) applyResult(api.set(1))
    else if (pageZoom) setPageZoom(100)
  }, [applyResult, pageZoom, setPageZoom])
  // Direct percent (e.g. 113). The main process clamps the factor, and the
  // readout shows the factor it returns. The page scale clamps to its ladder.
  const setZoom = useCallback((pct: number) => {
    const api = zoomAPI()
    if (api) applyResult(api.set(pct / 100))
    else if (pageZoom) setPageZoom(pct)
  }, [applyResult, pageZoom, setPageZoom])

  useEffect(() => {
    // Apply --font-body from the user's Font Family preference, with one
    // exception: when the dashboard is in CLI mode (data-ui="cli") AND the
    // user is on the default 'sans' (i.e. has never explicitly picked a
    // family), resolve to 'mono' so the CLI surface looks monospace by
    // default. If the user explicitly picks Mono / Sans / System, that
    // choice is honoured everywhere — including CLI mode.
    //
    // OpenDyslexic also overrides --mono to OpenDyslexicMono: when selected,
    // the --mono token is inline-set on <html> so code blocks and diffs pick
    // it up. Leaving that family removes the inline override so the CSS :root
    // default (JetBrains Mono) takes over again. Written as an explicit
    // `family === 'opendyslexic'` check rather than a lookup table because
    // OpenDyslexic is the only family that does this today — a future a11y
    // font becomes a second condition in the same branch.
    const html = document.documentElement
    const apply = () => {
      const ui = html.dataset.ui
      // Auto-resolve to mono in CLI mode for the default family ('sans').
      // OpenDyslexic in CLI mode also flips its body to the mono variant, using
      // its own OpenDyslexicMono face rather than falling into JetBrains Mono.
      // Explicit 'mono' / 'system' choices are always honoured as-is.
      const isDefaultFamily = family === 'sans'
      const cliDefaultAutoMono = ui === 'cli' && isDefaultFamily
      const cliOpenDyslexicMono = ui === 'cli' && family === 'opendyslexic'
      const cliAtkinsonMono = ui === 'cli' && family === 'atkinson'

      let bodyStack: string
      if (family === 'custom') {
        // The user's typed family, app-wide. Empty (Custom selected but nothing
        // typed yet) falls back to the default Sans stack rather than an empty
        // value, so the surface never renders in the browser default serif.
        bodyStack = resolveCustomFontFamily(customFontFamily) || FAMILY_MAP.sans
      } else if (cliDefaultAutoMono) {
        bodyStack = FAMILY_MAP.mono
      } else if (cliOpenDyslexicMono) {
        bodyStack = OPENDYSLEXIC_MONO_STACK
      } else if (cliAtkinsonMono) {
        bodyStack = ATKINSON_MONO_STACK
      } else {
        bodyStack = FAMILY_MAP[family]
      }
      html.style.setProperty('--font-body', bodyStack)

      // Publish the RESOLVED family as a data attribute so CSS can react to it.
      // The sans→mono auto-resolve reports "mono" so the JetBrains-Mono-tuned
      // rail letter-spacing rule in index.css fires. OpenDyslexic in CLI mode
      // stays as "opendyslexic" — that rule is calibrated for JetBrains Mono's
      // narrower glyphs and would harm OpenDyslexicMono's wider, dyslexia-
      // friendly design if inherited.
      const effectiveDataAttr: FontFamily = cliDefaultAutoMono ? 'mono' : family
      html.dataset.fontFamily = effectiveDataAttr

      // Gate for the custom-font ligature rule in index.css. Read together with
      // data-font-family="custom", so it only takes effect in Custom mode.
      html.dataset.customLigatures = customFontLigatures ? 'on' : 'off'

      // Apply or clear the --mono inline override. opendyslexic and atkinson
      // override --mono to their own monospace face so code blocks, inline
      // code, and the diff viewer render in the a11y font; leaving either
      // removes the inline override so the CSS :root default (JetBrains Mono)
      // takes over again. Explicit `||` rather than a lookup table because
      // only these a11y fonts carry their own mono variant.
      if (family === 'opendyslexic' || family === 'atkinson') {
        html.style.setProperty('--mono', family === 'opendyslexic' ? OPENDYSLEXIC_MONO_STACK : ATKINSON_MONO_STACK)
      } else {
        html.style.removeProperty('--mono')
      }
    }
    apply()
    // Re-apply on data-ui changes (e.g. user toggles Interface in Settings).
    const obs = new MutationObserver(apply)
    obs.observe(html, { attributes: true, attributeFilter: ['data-ui'] })
    return () => obs.disconnect()
  }, [family, customFontFamily, customFontLigatures])

  const setFontFamily = useCallback((f: FontFamily) => {
    safeSetItem('mc-font-family', f)
    setFamily(f)
  }, [])

  // Set the family the 'custom' option uses. Persisted always; it only reaches
  // --font-body while `family === 'custom'` (the apply effect re-runs on this dep).
  const setCustomFontFamily = useCallback((value: string) => {
    safeSetItem(CUSTOM_FONT_STORAGE_KEY, value)
    setCustom(value)
  }, [])

  const setCustomFontLigatures = useCallback((on: boolean) => {
    safeSetItem(CUSTOM_FONT_LIGATURES_STORAGE_KEY, String(on))
    setLigatures(on)
  }, [])

  const cycleFamily = useCallback(() => {
    // 'custom' is not in FAMILIES → indexOf returns -1 → next falls to FAMILIES[0] ('sans').
    const next = FAMILIES[(FAMILIES.indexOf(family as Exclude<FontFamily, 'custom'>) + 1) % FAMILIES.length]
    safeSetItem('mc-font-family', next)
    setFamily(next)
  }, [family])

  return { zoom, zoomSupported, pageZoom, zoomIn, zoomOut, reset, setZoom, family, setFontFamily, cycleFamily, customFontFamily, setCustomFontFamily, customFontLigatures, setCustomFontLigatures }
}
