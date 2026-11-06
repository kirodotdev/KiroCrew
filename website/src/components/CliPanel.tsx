import { useEffect, useLayoutEffect, useCallback, useRef, useState } from 'react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { WebLinksAddon } from '@xterm/addon-web-links'
import { SearchAddon } from '@xterm/addon-search'
import '@xterm/xterm/css/xterm.css'
import { MessageSquarePlus, Copy, Check, PlugZap, AppWindow } from 'lucide-react'
import { takeSkipFocusOnShow } from '../utils/terminalQuietShow'
import { ensureTerminalConnection, pasteIntoTerminal, takesEarlyInput, useTerminalInputCapped, dismissTerminalInputCapped, EARLY_INPUT_CAP, getTerminalCwd, useTerminalConnStatus, useTerminalManualRetry, useTerminalDisplaced, useTerminalInvalidCwd, useTerminalWrongMachine, useTerminalDisabledByConfig, useTerminalAtLimit, retryTerminalConnection } from '../utils/terminalRegistry'
import { getTerminalFont, resolveTerminalFontFamily, subscribeTerminalFont } from '../hooks/useTerminalFont'
import { ansiPaletteFromVars, toHexColor } from '../utils/terminalPalette'
import { useIsTouchDevice } from '../hooks/useIsTouchDevice'
import { useTerminalTouchSelection } from '../hooks/useTerminalTouchSelection'
import TerminalCompletion from './TerminalCompletion'
import TerminalKeyBar from './TerminalKeyBar'
import TerminalTouchHandles from './TerminalTouchHandles'
import TerminalFindBar from './TerminalFindBar'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { TERMINAL_SWITCH_TARGET, useTerminalSwitchLink } from './TerminalOffNotice'
import { useTerminalEnabledCache } from '../hooks/useTerminalEnabled'
import { Btn } from './ui'
import { SettingsLink } from './SettingsLink'
import { useTerminalSearch } from '../hooks/useTerminalSearch'
import { copyToClipboard } from '../utils/clipboard'
import { attachOsc52Copy, type Osc52CopyHandle } from '../lib/terminalOsc52'

import { i18nT } from '../i18n/t'
import { isRelayedPane } from '../lib/basePath'
import { searchOpeners, outputCopiers, registerDestroyTerm } from './terminalSessions'
import { useStandInKeys } from '../utils/terminalStandInKeys'
import { apiTransport } from '../api/apiTransport'
import { registerModuleStateReset } from '../lib/moduleStateReset'
/* ── Per-session xterm instance cache ──
 * Keyed by PTY session id. Instances persist across tab switches / chat
 * switches (so scrollback + cursor survive), and are only torn down when the
 * owning terminal TAB is closed (disposeTerminalSession). */
const termCache = new Map<string, { term: Terminal; fit: FitAddon; search: SearchAddon; osc52: Osc52CopyHandle }>()
/** Each mounted pane's clipboard result receiver, keyed by terminal session. */
const osc52ResultListeners = new Map<string, (ok: boolean) => void>()
/** How long the "Copied from terminal" notice stays up. */
const OSC52_COPIED_NOTICE_MS = 3000
/** The contrast xterm keeps between a cell's text and its background (WCAG AA).
 *  ANSI white is the light end of the palette, which on a light theme IS the
 *  background, and shells such as PowerShell's PSReadLine paint ordinary
 *  arguments in it: without a floor that text renders invisible. */
const TERMINAL_MIN_CONTRAST_RATIO = 4.5

/** The terminal's whole active buffer as text, for Copy all output: a wrapped
 *  row rejoins its line, and the blank rows under the last output are dropped. */
function bufferText(term: Terminal): string {
  const buf = term.buffer.active
  const lines: string[] = []
  for (let i = 0; i < buf.length; i++) {
    const row = buf.getLine(i)
    if (!row) continue
    // Trimming drops only cells nothing was printed in, so a wrap that falls
    // on a printed space keeps it.
    const text = row.translateToString(true)
    if (row.isWrapped && lines.length > 0) lines[lines.length - 1] += text
    else lines.push(text)
  }
  return lines.join('\n').trimEnd()
}

/* ── Terminal theme from CSS custom properties ── */
function getTermTheme() {
  const style = getComputedStyle(document.documentElement)
  const bg = style.getPropertyValue('--term-bg').trim() || style.getPropertyValue('--bg').trim()
  const fg = style.getPropertyValue('--term-fg').trim() || style.getPropertyValue('--text').trim()
  // The ANSI palette orders its black/white extremes and the bright ramp by the
  // luminance of --bg / --text, so it must read the TERMINAL's own background
  // and foreground: a pack that gives the terminal the opposite light/dark
  // polarity from the app (the case these variables exist for) would otherwise
  // pick the ends from the app theme and render ANSI white invisible on a light
  // terminal. The palette parses hex only, so the two extremes are normalised to
  // hex first — a pack may legitimately give --term-bg / --term-fg as rgb() (the
  // value sanitizer allows it), and an unparsed rgb() would make luminance() null
  // and collapse ANSI black onto the background. Every other entry the palette
  // reads (the semantic ANSI hues, --term-magenta / --term-cyan) is an app-theme
  // colour and passes through unchanged.
  const bgHex = toHexColor(bg)
  const fgHex = toHexColor(fg)
  const read = (name: string) =>
    name === '--bg' ? bgHex
      : name === '--text' ? fgHex
        : style.getPropertyValue(name)
  // Each terminal surface reads its own --term-* variable first and falls back
  // to the general app variable it used before the dedicated one existed, so a
  // theme pack can colour the terminal independently of the agent chat without
  // breaking a pack that sets neither.
  return {
    background:          bg || '#1e1e2e',
    foreground:          fg || '#cdd6f4',
    cursor:              style.getPropertyValue('--term-cursor').trim()    || style.getPropertyValue('--accent').trim()        || '#89b4fa',
    selectionBackground: style.getPropertyValue('--term-selection').trim() || style.getPropertyValue('--accent-subtle').trim() || '#313244',
    // The 16 ANSI entries: without them xterm renders ANSI-coloured output with
    // its own palette, which ignores the theme entirely.
    ...ansiPaletteFromVars(read),
  }
}

/** Refresh theme on all cached terminals (called on theme change). */
function refreshTermThemes() {
  const theme = getTermTheme()
  for (const { term } of termCache.values()) {
    term.options.theme = theme
  }
}

/* ── Theme observer: a single module-level observer keeps every cached
 * terminal's colours in sync with the app theme. Initialised once on the
 * first terminal mount (multiple terminal tabs must not each spawn one). */
let _themeObserver: MutationObserver | null = null
let _themeRaf = 0
/** Coalesce multiple theme signals into one refresh, after the CSSOM settles. */
function scheduleTermThemeRefresh() {
  // Replace the pending frame rather than deferring to it. A plain
  // `if (_themeRaf) return` latch assumes every handle it stores is eventually
  // cleared by its own callback, and requestAnimationFrame does not promise
  // that: an implementation may hand back a live handle whose callback never
  // runs (happy-dom returns a truthy `{}` when the window is closed or a
  // timer-loop limit trips, and a browser drops queued frames for a page in the
  // back/forward cache). One such handle latches the guard truthy forever and
  // every later theme signal is dropped, so the terminal silently stops
  // tracking the app theme for the life of the page.
  //
  // Cancel-and-reschedule coalesces exactly as well -- a burst of signals still
  // yields one refresh, because each cancels the last -- while making a
  // non-firing handle merely stale instead of permanently blocking.
  if (_themeRaf) cancelAnimationFrame(_themeRaf)
  _themeRaf = requestAnimationFrame(() => { _themeRaf = 0; refreshTermThemes() })
}
/** Whether a batch of mutation records is one of the two theme signals.
 *
 * Split out of the observer callback so the CLASSIFICATION can be asserted directly.
 * Driving it through a live MutationObserver in a test means asserting on happy-dom's
 * record DELIVERY, which is bistable in this suite -- the same file passes under
 * `--coverage` and fails without it -- so a test written that way reports on the
 * environment rather than on this rule.
 */
export function isThemeSignal(records: MutationRecord[]): boolean {
  for (const r of records) {
    // (1) a built-in theme / mode swap flips <html data-theme>.
    if (r.type === 'attributes') return true
    // (2) a CUSTOM theme's vars only resolve once useTheme injects its <style>.
    for (const n of r.addedNodes) {
      if (n instanceof HTMLStyleElement && n.id.startsWith('mc-custom-theme-')) return true
    }
  }
  return false
}

function ensureThemeObserver() {
  if (_themeObserver || typeof document === 'undefined') return
  // A terminal's xterm colours are a construction-time snapshot (canvas, not
  // CSS), so they must be re-read on TWO distinct theme signals:
  //  (1) built-in themes / mode swaps flip <html data-theme> — an attribute change;
  //  (2) CUSTOM themes only resolve their vars once useTheme injects a
  //      <style id="mc-custom-theme-*"> into <head> (async, after the theme query
  //      loads). data-theme's VALUE doesn't change then, so an attribute-only
  //      observer misses it and the terminal stays on the boot-default palette.
  // The attribute filter catches (1); watching <head> childList catches (2).
  _themeObserver = new MutationObserver((records) => {
    if (isThemeSignal(records)) scheduleTermThemeRefresh()
  })
  _themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
  _themeObserver.observe(document.head, { childList: true })
}

/** Test-only: release the document-scoped observer and any queued frame. */
export function __resetTerminalThemeSyncForTests(): void {
  if (_themeRaf) cancelAnimationFrame(_themeRaf)
  _themeRaf = 0
  _themeObserver?.disconnect()
  _themeObserver = null
}
registerModuleStateReset(__resetTerminalThemeSyncForTests)

/* ── Terminal font sync ──
 * Push the app-wide terminal font preference (useTerminalFont) onto every
 * cached xterm instance when it changes. Font family and size are canvas cell
 * metrics, so after updating the options each terminal must re-measure and
 * refit — remeasureAndFit toggles fontFamily to force xterm's CharSizeService
 * re-measure (see its doc) and no-ops on hidden panes. rAF-coalesced so rapid
 * font-size stepper clicks refit once. */
function applyTerminalFontToAll(): void {
  const font = getTerminalFont()
  const fontFamily = resolveTerminalFontFamily(font.fontFamily)
  for (const { term, fit } of termCache.values()) {
    term.options.fontFamily = fontFamily
    term.options.fontSize = font.fontSize
    // cursorStyle is a plain option xterm applies on the next render, so it does
    // not need the font's re-measure/refit dance (it changes no cell metric).
    term.options.cursorStyle = font.cursorStyle
    remeasureAndFit(term, fit)
  }
}

let _fontRaf = 0
function scheduleTerminalFontApply(): void {
  // Same latch hazard as scheduleTermThemeRefresh -- see the comment there for
  // why a returned frame handle cannot be trusted to fire. Fixed identically so
  // the two schedulers cannot drift apart.
  if (_fontRaf) cancelAnimationFrame(_fontRaf)
  _fontRaf = requestAnimationFrame(() => { _fontRaf = 0; applyTerminalFontToAll() })
}

let _fontSubscribed = false
/** Subscribe once (module-level) so a preference change repaints every terminal. */
function ensureTerminalFontSync(): void {
  if (_fontSubscribed || typeof window === 'undefined') return
  _fontSubscribed = true
  subscribeTerminalFont(scheduleTerminalFontApply)
}

/**
 * Open a clicked terminal URL in a new window, passing the URL to `window.open`.
 *
 * The addon's default handler opens a blank window and navigates it afterwards.
 * The desktop shell's window-open handler only sees that `about:blank` target,
 * classifies it as unsupported and denies it, so the click does nothing there.
 * Passing the URL up front lets the shell classify it and hand it to the OS
 * browser, and a browser tab opens it as before.
 */
function openTerminalLink(_event: MouseEvent, uri: string): void {
  window.open(uri, '_blank', 'noopener,noreferrer')
}

function getOrCreateTerm(id: string): { term: Terminal; fit: FitAddon; search: SearchAddon; osc52: Osc52CopyHandle } {
  let entry = termCache.get(id)
  if (!entry) {
    const font = getTerminalFont()
    const term = new Terminal({
      cursorBlink: true,
      cursorStyle: font.cursorStyle,
      fontSize: font.fontSize,
      fontFamily: resolveTerminalFontFamily(font.fontFamily),
      theme: getTermTheme(),
      minimumContrastRatio: TERMINAL_MIN_CONTRAST_RATIO,
      // Required for the search addon's match-highlight decorations (#10176):
      // xterm 5.5's registerDecoration throws without it.
      allowProposedApi: true,
    })
    const fit = new FitAddon()
    const search = new SearchAddon()
    term.loadAddon(fit)
    term.loadAddon(new WebLinksAddon(openTerminalLink))
    term.loadAddon(search)
    // Copies requested by programs in the terminal (OSC 52), e.g. tmux or herdr.
    const osc52 = attachOsc52Copy(term, {
      onResult: ok => osc52ResultListeners.get(id)?.(ok),
    })
    entry = { term, fit, search, osc52 }
    termCache.set(id, entry)
  }
  return entry
}

function destroyTerm(id: string) {
  const entry = termCache.get(id)
  if (entry) {
    entry.osc52.dispose()
    entry.term.dispose()
    termCache.delete(id)
  }
  prewarmHosts.get(id)?.remove()
  prewarmHosts.delete(id)
}

/** Off-screen hosts of terminals opened ahead of their first showing. */
const prewarmHosts = new Map<string, HTMLDivElement>()

/**
 * Build a cached tab's xterm off screen, ahead of its first showing, so the
 * tap that opens the dock only re-attaches it: xterm's first open (DOM,
 * cell measuring, glyph cache) is the single largest block of work in a
 * first open. No-op for a terminal that is already open. The host is sized
 * like the panel so the later fit changes little.
 */
export function prewarmTerminal(id: string, width: number, height: number): void {
  // The terminal can sit here before any pane mounts, so follow theme and
  // font changes from now on, as a mounted pane would.
  ensureThemeObserver()
  ensureTerminalFontSync()
  const { term, fit } = getOrCreateTerm(id)
  if (term.element || typeof document === 'undefined') return
  const host = document.createElement('div')
  host.setAttribute('aria-hidden', 'true')
  Object.assign(host.style, {
    position: 'absolute', left: '-10000px', top: '0', width: `${width}px`, height: `${height}px`,
    visibility: 'hidden', pointerEvents: 'none', overflow: 'hidden',
  })
  document.body.appendChild(host)
  prewarmHosts.set(id, host)
  term.open(host)
  measuredWith.set(term, cellKey(term))
  fit.fit()
}

registerDestroyTerm(destroyTerm)
export { disposeTerminalSession, openTerminalSearch, useDeleteTerminalSession } from './terminalSessions'

/**
 * Force xterm to re-measure the character cell, then refit. xterm measures the
 * cell at open()/fit() time with whatever font is resolvable then; the terminal
 * font ('JetBrains Mono') is a Google web font (display=swap) that can swap in
 * *after* the first measure, widening the cell while `cols` stays stale, so the
 * screen overflows the pane and the right edge is clipped (worst in
 * the narrow right sidebar). xterm exposes no public "re-measure now" API, so we
 * force CharSizeService.measure() via a transient fontFamily toggle (both sets
 * run synchronously, so nothing paints between them). Verified against xterm
 * 5.5.x, where CharSizeService re-measures on its
 * `onMultipleOptionChange(['fontFamily','fontSize'])` subscription;
 * CliPanel.fontRefit.test.ts pins that version so a future bump fails loudly.
 *
 * Skips detached / display:none panes (offsetParent === null), matching the
 * sibling refit effects (the ResizeObserver gates on offsetHeight, the focus
 * effect on `visible`): measuring a zero-size pane would cache a 0-width cell.
 * Such a pane is re-measured by the becoming-visible refit when next shown.
 */
export function remeasureAndFit(term: Terminal, fit: FitAddon): void {
  const el = term.element
  if (!el || !el.offsetParent) return // offsetParent === null when display:none / detached
  // The toggle also empties xterm's glyph-width cache, and the DOM renderer
  // then forces a layout per glyph it draws (~50 on a phone, in the frame the
  // panel slides in). Only pay it when the cell size can have changed since
  // this terminal last measured: another font or size, or the font having
  // finished loading in the meantime.
  const key = cellKey(term)
  if (measuredWith.get(term) !== key) {
    const ff = term.options.fontFamily
    term.options.fontFamily = 'monospace' // transient — forces CharSizeService.measure()
    term.options.fontFamily = ff          // restore — re-measures with the now-loaded font
    measuredWith.set(term, key)
  }
  fit.fit()
}

/**
 * A browser resets the scrollTop of a detached or display:none element to 0,
 * but xterm keeps its own line position (ydisp). After a hide and show the view
 * still shows line N while the scroll bar sits at 0, so the first native scroll
 * makes xterm jump about N lines up, to the top. Scroll to the top and back so
 * xterm writes its line position into the viewport again. Does nothing when
 * the DOM and xterm already agree (scrollTop above 0, or viewport at line 0).
 */
export function resyncViewportScroll(term: Terminal): void {
  const viewport = term.element?.querySelector('.xterm-viewport')
  const line = term.buffer?.active.viewportY
  if (!viewport || !line || viewport.scrollTop !== 0) return
  term.scrollToTop()
  term.scrollToLine(line)
}

/** What each terminal's cell metrics were last measured against. */
const measuredWith = new WeakMap<Terminal, string>()

/** Everything a measured cell depends on: the family, the size, and whether
 *  that font has loaded (`check` is false while it still renders a fallback). */
function cellKey(term: Terminal): string {
  const family = term.options.fontFamily ?? 'monospace'
  const size = term.options.fontSize ?? 13
  let loaded = true
  try { loaded = document.fonts?.check?.(`${size}px ${family}`) ?? true } catch { /* invalid spec */ }
  return `${family}|${size}|${loaded}`
}

/* ── Terminal view for one session ── */
function TerminalView({ sessionId, cwd, remoteSlot, chatSlot, visible, onSendToChat, deferOpen, onToggleFullscreen, focusBeforeLoad }: { sessionId: string; cwd?: string; remoteSlot?: string; chatSlot?: string; visible: boolean; onSendToChat?: (text: string) => void; deferOpen?: boolean; onToggleFullscreen?: () => void; focusBeforeLoad?: Element | null }) {
  const containerRef = useRef<HTMLDivElement>(null)
  const wrapperRef = useRef<HTMLDivElement>(null)
  // The terminal plus its overlays: the touch listeners and the selection
  // handles' positioning context.
  const gridRef = useRef<HTMLDivElement>(null)
  const entryRef = useRef<{ term: Terminal; fit: FitAddon; search: SearchAddon; osc52: Osc52CopyHandle } | null>(null)
  // Floating selection toolbar: anchored to where the drag ended (wrapper-
  // relative px), carrying the captured text so the actions stay valid even
  // after xterm clears its own selection.
  const [sel, setSel] = useState<{ x: number; y: number; text: string } | null>(null)
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null)
  const [copied, setCopied] = useState<'idle' | 'done' | 'failed'>('idle')
  // The newest OSC 52 copy result: a failure stays until dismissed or replaced,
  // a success shows briefly and then clears itself.
  const [osc52Result, setOsc52Result] = useState<'idle' | 'copied' | 'failed'>('idle')
  useEffect(() => {
    let copiedTimer: ReturnType<typeof setTimeout> | undefined
    const onResult = (ok: boolean) => {
      clearTimeout(copiedTimer)
      copiedTimer = undefined
      setOsc52Result(ok ? 'copied' : 'failed')
      if (ok) copiedTimer = setTimeout(() => setOsc52Result('idle'), OSC52_COPIED_NOTICE_MS)
    }
    osc52ResultListeners.set(sessionId, onResult)
    return () => {
      clearTimeout(copiedTimer)
      if (osc52ResultListeners.get(sessionId) === onResult) osc52ResultListeners.delete(sessionId)
    }
  }, [sessionId])
  const [sending, setSending] = useState<'idle' | 'busy' | 'failed'>('idle')
  const toolbarRef = useRef<HTMLDivElement>(null)
  // The soft keys exist for one reason — no physical keyboard.
  const touchDevice = useIsTouchDevice()

  // Live socket state, so the view can surface a disconnected banner. The
  // banner shows in two cases: the terminal 'disconnected' state (backoff
  // ceiling reached), and while a USER-initiated reconnect is in flight — the
  // latter as a "Reconnecting…" presentation so a failing manual retry is not
  // silent. Ordinary automatic 'reconnecting' blips (tab hide/show) stay quiet
  // to avoid flicker; only a manual retry sets manualRetry.
  const connStatus = useTerminalConnStatus(sessionId)
  const invalidCwd = useTerminalInvalidCwd(sessionId)
  const wrongMachine = useTerminalWrongMachine(sessionId)
  const atLimit = useTerminalAtLimit(sessionId)
  const manualRetry = useTerminalManualRetry(sessionId)
  // The manual "Reconnecting…" state: the user clicked Reconnect and the dial
  // has not yet resolved. On failure the status flips back to 'disconnected'
  // (manualRetry clears with it), returning the banner to its disconnected
  // presentation; on success it flips to 'connected' and the banner is gone.
  const reconnecting = manualRetry && connStatus === 'reconnecting'
  const showBanner = connStatus === 'disconnected' || reconnecting
  // Parked because another window of this dashboard took the terminal (the
  // server said so explicitly). Not a failure: neutral icon and copy that
  // names the cause, so the user does not blame the network and does not
  // reflexively click Reconnect and bounce the other window.
  const displaced = useTerminalDisplaced(sessionId) && connStatus === 'disconnected'
  // Parked because the gateway said the terminal is turned off by
  // configuration: nothing failed, so the banner names the setting and where
  // to turn it on instead of offering the agent hand-off.
  const disabledByConfig = useTerminalDisabledByConfig(sessionId) && connStatus === 'disconnected'
  const lockedByPolicy = useTerminalEnabledCache().data?.locked_by_policy === true
  const showSwitchLink = useTerminalSwitchLink()

  if (!entryRef.current) {
    entryRef.current = getOrCreateTerm(sessionId)
  }
  const { term, fit, search, osc52 } = entryRef.current

  // Scrollback find (#10176): Cmd+F (macOS) / Ctrl+Shift+F (elsewhere) or the dock menu opens the bar, the SearchAddon walks
  // the full buffer (not just the rendered viewport the browser's find sees).
  // The addon is cached with the term, so the bar's state is the only per-pane
  // piece here.
  const termSearch = useTerminalSearch(term, search, visible)
  // The dock's overflow menu opens this pane's find bar by session id
  // (openTerminalSearch): on Linux/Windows the shell keeps Ctrl+F, so the menu
  // is the discoverable way in beside Ctrl+Shift+F.
  const openSearchFn = termSearch.openSearch
  useEffect(() => {
    searchOpeners.set(sessionId, openSearchFn)
    return () => { if (searchOpeners.get(sessionId) === openSearchFn) searchOpeners.delete(sessionId) }
  }, [sessionId, openSearchFn])
  // The menus' Copy all output (copyTerminalOutput), confirmed by the same
  // notices as an OSC 52 copy.
  useEffect(() => {
    const copyAll = () => {
      void copyToClipboard(bufferText(term)).then(ok => osc52ResultListeners.get(sessionId)?.(ok))
    }
    outputCopiers.set(sessionId, copyAll)
    return () => { if (outputCopiers.get(sessionId) === copyAll) outputCopiers.delete(sessionId) }
  }, [sessionId, term])

  // Touch scrolling with momentum, and long-press selection with drag handles.
  // xterm's own selection is mouse-only and its touch scroll stops on lift.
  // Inert on mouse devices, where xterm's drag-selection already works.
  const touchSelect = useTerminalTouchSelection(term, touchDevice, gridRef)

  // Re-measure + refit, gated on pane visibility (see remeasureAndFit). Stable
  // per cached term/fit, so the effects below don't re-subscribe.
  const doRefit = useCallback(() => remeasureAndFit(term, fit), [term, fit])

  // Persistent per-session WS: created once and kept alive across tab/chat/
  // panel/route unmounts; torn down only on explicit tab close. Unmounting this
  // component does not disconnect — the module-level manager owns the socket.
  useEffect(() => {
    ensureTerminalConnection(sessionId, term, fit, cwd, remoteSlot, chatSlot, osc52)
  }, [sessionId, term, fit, cwd, remoteSlot, chatSlot, osc52])

  // A terminal that has never been opened, while its host asks to wait (the
  // dock is still sliding in): xterm's first open, render and glyph measuring
  // would freeze the slide. A light stand-in field takes the focus instead, so
  // iOS still raises the keyboard inside the opening tap, and xterm opens and
  // takes the focus over once the host lets go. A terminal opened before is
  // cheap to re-attach and never waits.
  const holding = !!deferOpen && !term.element
  // A show a Run-in-terminal action asked for on a touch device leaves the
  // focus alone, through any hold and its hand-off, until the next show.
  const quietShow = useRef(false)
  useLayoutEffect(() => {
    if (!visible) { quietShow.current = false; return }
    if (takeSkipFocusOnShow(sessionId)) quietShow.current = true
  }, [visible, sessionId])
  // A pane that waited for this chunk (LazyCliPanel) must not take the focus
  // from a field the user moved to while it loaded. Read on the first show only.
  const lateFocus = useRef(focusBeforeLoad)
  const focusMovedDuringLoad = (): boolean => {
    const before = lateFocus.current
    lateFocus.current = undefined
    if (before === undefined) return false
    const active = document.activeElement
    return !!active && active !== document.body && active !== before && !wrapperRef.current?.contains(active)
  }
  const proxyRef = useRef<HTMLTextAreaElement>(null)
  const standIn = useStandInKeys(sessionId)
  const inputCapped = useTerminalInputCapped(sessionId)
  useLayoutEffect(() => {
    if (holding && visible && !quietShow.current && !focusMovedDuringLoad()) proxyRef.current?.focus({ preventScroll: true })
  }, [holding, visible])
  // Hand-off: the stand-in sends each key to the shell as typed (standInKeys),
  // so nothing is left to hand over; the focus moves to xterm's own field (the
  // focus effect below), field to field, so the keyboard stays up.
  const handingOff = useRef(false)
  // Only a hold the user could see hands off: a hidden held tab opens later
  // and takes focus like any tab switched to.
  useLayoutEffect(() => {
    if (holding) handingOff.current = visible
  }, [holding, visible])

  // Attach terminal to DOM
  useEffect(() => {
    if (holding || !containerRef.current) return
    const el = term.element
    if (el) {
      containerRef.current.appendChild(el)
      prewarmHosts.get(sessionId)?.remove()
      prewarmHosts.delete(sessionId)
    } else {
      term.open(containerRef.current)
      // open() has just measured the cell with the font as it is now, so the
      // re-measure toggle the visible effect runs next would only empty the
      // glyph cache and render every row twice more.
      measuredWith.set(term, cellKey(term))
    }
    fit.fit()
    // A paste into xterm before its first socket settles joins the early-input
    // queue as a paste, so it waits for bracketed paste like a stand-in's;
    // xterm's own handler would turn it into key bytes and its newlines would run.
    const field = term.textarea
    const onPaste = (ev: ClipboardEvent) => {
      if (!takesEarlyInput(sessionId)) return
      ev.preventDefault()
      ev.stopImmediatePropagation()
      const text = ev.clipboardData?.getData('text/plain')
      if (text) pasteIntoTerminal(sessionId, text)
    }
    field?.addEventListener('paste', onPaste, true)
    return () => field?.removeEventListener('paste', onPaste, true)
  }, [term, fit, holding, sessionId])

  // Focus + refit when becoming visible. Re-measure here too so a pane that
  // gained the web font while it was hidden (display:none) picks up the correct
  // cell metrics the moment it is shown.
  //
  // Until xterm's first render places its helper textarea at the cursor, the
  // stylesheet parks it at left:-9999em. iPhone Safari lifts the page to reveal
  // the field it focuses as the keyboard opens, and an off-screen field gives
  // it nothing to reveal, so a newly opened terminal stayed under the keyboard.
  // Seat it at the first cell instead; xterm overwrites both on its next sync.
  useEffect(() => {
    if (!visible || holding) return
    // Ending a hold must not take the focus back from a field the user moved
    // to meanwhile (the chat composer, say).
    const fromHold = handingOff.current
    handingOff.current = false
    const active = document.activeElement
    const movedDuringLoad = focusMovedDuringLoad()
    const movedAway = movedDuringLoad || (fromHold && !!active && active !== document.body && !wrapperRef.current?.contains(active))
    const raf = requestAnimationFrame(() => {
      doRefit()
      resyncViewportScroll(term)
    })
    const input = term.textarea
    if (input && !input.style.left) {
      input.style.left = '0px'
      input.style.top = '0px'
    }
    if (!movedAway && !quietShow.current) term.focus()
    return () => cancelAnimationFrame(raf)
  }, [visible, term, doRefit, holding])

  // Refit on container resize — always observe, not just when visible
  useEffect(() => {
    if (!containerRef.current) return
    const ro = new ResizeObserver(() => {
      if (containerRef.current?.offsetHeight) fit.fit()
    })
    ro.observe(containerRef.current)
    return () => ro.disconnect()
  }, [fit]) // stable — only depends on fit ref from cache

  // Refit after web fonts finish loading (see remeasureAndFit). `ready` resolves
  // once all pending @font-face loads settle; we also explicitly request the
  // terminal font in case it has not started loading when `ready` first fires.
  // doRefit no-ops on hidden panes — those are caught by the becoming-visible
  // refit above.
  useEffect(() => {
    const fonts = document.fonts
    if (!fonts) return
    let cancelled = false
    const onReady = () => { if (!cancelled) doRefit() }
    // `ready` resolves immediately (harmless no-op) if the font loaded before mount.
    fonts.ready.then(onReady)
    try {
      const px = term.options.fontSize ?? 13
      // Preload the family the terminal is actually configured to render. The
      // previous version hardcoded 'JetBrains Mono' — fine for the default
      // stack but silently miss for anyone who picked a different Terminal
      // Font Family (e.g. the bundled OpenDyslexicMono, or a custom Nerd Font):
      // @font-face fonts fetch lazily on first DOM use, so xterm's canvas
      // renderer would measure and draw against the generic monospace fallback
      // until some other var(--mono) surface pulled the resolved family in.
      // Using `term.options.fontFamily` (already the resolved stack from
      // resolveTerminalFontFamily — comma-separated with a generic fallback)
      // makes the load target follow the picker.
      const configuredFontFamily = term.options.fontFamily ?? 'monospace'
      fonts.load(`${px}px ${configuredFontFamily}`).then(onReady, () => {})
    } catch { /* invalid spec on some engines — `ready` handler covers it */ }
    return () => { cancelled = true }
  }, [term, doRefit]) // stable — term/doRefit come from the per-session cache

  // xterm instances persist in termCache across tab switches — only destroyed
  // on explicit tab close via disposeTerminalSession.

  // Selection toolbar lifecycle. We show the toolbar on mouseup (the drag is
  // finished and the selection is stable), anchored to the pointer, and hide it
  // whenever the selection is cleared or the viewport scrolls (which would leave
  // the toolbar floating over unrelated text). Text is snapshotted into state so
  // the button handlers survive xterm clearing its own selection.
  useEffect(() => {
    const wrap = wrapperRef.current
    if (!wrap) return
    // Copy on select acts on a left press that began on the terminal screen,
    // never on a right-click or a find-bar click over an older selection. The
    // press is read document-wide so a press anywhere else clears it.
    const doc = wrap.ownerDocument
    let leftPressOnScreen = false
    let pressOnToolbar = false
    const onMouseDown = (e: MouseEvent) => {
      leftPressOnScreen = e.button === 0 && !!term.element?.contains(e.target as Node)
      pressOnToolbar = !!toolbarRef.current?.contains(e.target as Node)
    }
    const onMouseUp = (e: MouseEvent) => {
      const fromScreen = leftPressOnScreen
      const fromToolbar = pressOnToolbar
      leftPressOnScreen = false
      pressOnToolbar = false
      // A click on the toolbar's own buttons leaves it in place, and a right or
      // middle release never places it.
      if (fromToolbar || e.button !== 0) return
      // Defer one frame: xterm finalises the selection on its own mouseup
      // handler, which may run after ours depending on listener order.
      requestAnimationFrame(() => {
        const text = term.hasSelection() ? term.getSelection() : ''
        if (!text.trim()) { setSel(null); return }
        const rect = wrap.getBoundingClientRect()
        setCopied('idle')
        setSending('idle')
        setSel({ x: e.clientX - rect.left, y: e.clientY - rect.top, text })
        // The toolbar Copy's own write and status; the toolbar stays up.
        if (fromScreen && getTerminalFont().copyOnSelect) {
          void copyToClipboard(text).then(ok => setCopied(ok ? 'done' : 'failed'))
        }
      })
    }
    // The browser's own menu takes over, and a word it selects on the way is
    // not the text the toolbar captured.
    const onContextMenu = () => setSel(null)
    doc.addEventListener('mousedown', onMouseDown, true)
    wrap.addEventListener('mouseup', onMouseUp)
    wrap.addEventListener('contextmenu', onContextMenu)
    const selDisp = term.onSelectionChange(() => { if (!term.hasSelection()) setSel(null) })
    const scrollDisp = term.onScroll(() => setSel(null))
    return () => {
      doc.removeEventListener('mousedown', onMouseDown, true)
      wrap.removeEventListener('mouseup', onMouseUp)
      wrap.removeEventListener('contextmenu', onContextMenu)
      selDisp.dispose()
      scrollDisp.dispose()
    }
  }, [term])

  const dismissSelection = useCallback(() => {
    term.clearSelection()
    setSel(null)
  }, [term])

  // Clamp the toolbar fully inside the terminal pane. Ancestor containers use
  // overflow-hidden, so any part that spills past an edge is clipped (the
  // "cut off" bug). We measure the rendered toolbar, center it on the pointer
  // horizontally but clamp both edges inside the pane, prefer sitting above the
  // selection, and flip below when there isn't room above. Runs before paint so
  // the toolbar never flashes at an unclamped position.
  useLayoutEffect(() => {
    if (!sel) { setPos(null); return }
    const wrap = wrapperRef.current
    const bar = toolbarRef.current
    if (!wrap || !bar) return
    const cw = wrap.clientWidth
    const ch = wrap.clientHeight
    const w = bar.offsetWidth
    const h = bar.offsetHeight
    const M = 8 // margin from the pane edges
    const left = Math.max(M, Math.min(sel.x - w / 2, cw - w - M))
    let top = sel.y - h - M            // preferred: above the pointer
    if (top < M) top = sel.y + 16      // no room above → drop below the line
    top = Math.max(M, Math.min(top, ch - h - M))
    setPos({ left, top })
  }, [sel])

  const handleSendToChat = useCallback(async () => {
    if (!sel?.text || !onSendToChat) return
    setSending('busy')
    // Server-side redaction of the COMPLETE selection before insertion.
    // Streamed PTY output is redacted per read chunk, so a secret straddling
    // a chunk boundary can evade both scans; the contiguous re-scan closes
    // that gap. Fail closed: nothing is inserted unless redaction succeeds.
    let redacted: string
    try {
      const res = await apiTransport.request('/api/terminal/redact', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: sel.text }),
      })
      if (!res.ok) throw new Error(`redact ${res.status}`)
      redacted = (await res.json()).text
    } catch {
      setSending('failed')
      return // keep the selection + toolbar so the user can retry
    }
    setSending('idle')
    // Annotate the handoff so the agent (and the reader) knows this is
    // literal terminal output and where it came from. The fence keeps the
    // output verbatim; backtick-runs inside are escaped by widening the
    // fence beyond the longest run.
    const runs = redacted.match(/`+/g)
    const fence = '`'.repeat(Math.max(3, ...(runs?.map(r => r.length + 1) ?? [0])))
    // Prefer the live cwd (backend polls the shell ~1/s) so the path is
    // correct after the user cd's around; fall back to the spawn dir.
    const path = getTerminalCwd(sessionId) ?? cwd
    const header = path ? `Terminal output (\`${path}\`):` : 'Terminal output:'
    onSendToChat(`${header}\n${fence}\n${redacted}\n${fence}`)
    dismissSelection()
  }, [sel, sessionId, cwd, onSendToChat, dismissSelection])

  const handleCopy = useCallback(() => {
    if (!sel?.text) return
    // Confirm only after the write actually lands; a denied/unavailable
    // clipboard shows "Copy failed" and keeps the selection so the user can
    // fall back to the native copy shortcut. Routed through the shared
    // helper, which falls back to execCommand('copy') on a plain-HTTP origin
    // or a permission refusal — its fallback restores focus and the document
    // selection afterwards, so it no longer costs this pane anything.
    copyToClipboard(sel.text).then(ok => {
      if (!ok) { setCopied('failed'); return }
      setCopied('done')
      // Keep the toolbar up briefly so the confirmation is visible.
      setTimeout(dismissSelection, 900)
    })
  }, [sel, dismissSelection])

  return (
    <div
      ref={wrapperRef}
      className="relative flex flex-col flex-1 min-h-0 h-full overflow-hidden"
      style={{ display: visible ? 'flex' : 'none' }}
    >
      {/* Positioning context for the completion menu, sized to the TERMINAL
          only. The menu clamps itself inside its `offsetParent`; anchoring it to
          the outer wrapper would let it count the key bar's height as free space
          and drop over the soft keys — covering Tab on exactly the devices the
          bar exists for.

          The touch hook binds its listeners on THIS div (gridRef), so the
          selection handles share the terminal's coordinate space. */}
      <div ref={gridRef} className="relative w-full flex-1 min-h-0 overflow-hidden">
        <div ref={containerRef} className="w-full h-full overflow-hidden" />
        {touchDevice && <TerminalTouchHandles handles={touchSelect.handles} />}
        {osc52Result === 'failed' && (
          <ErrorNotice
            variant="inline"
            askAgent
            testId="cli-panel-osc52-copy-error"
            className="absolute top-2 right-2 z-20 max-w-[calc(100%-1rem)] rounded-md border border-border bg-bg-elevated px-2 py-1 shadow-sm"
            message={i18nT('components.cliPanel.copy_failed')}
            onDismiss={() => setOsc52Result('idle')}
          />
        )}
        {inputCapped && (
          // No hand-off: a terminal pane sits beside the chat composer's unsent draft,
          // and the dropped input is gone; the notice only says so.
          <ErrorNotice
            variant="inline"
            testId="cli-panel-early-input-capped"
            className="absolute top-2 left-2 z-20 max-w-[calc(100%-1rem)] rounded-md border border-border bg-bg-elevated px-2 py-1 shadow-sm"
            message={i18nT('components.cliPanel.early_input_capped', { size: EARLY_INPUT_CAP / 1024 })}
            onDismiss={() => dismissTerminalInputCapped(sessionId)}
          />
        )}
        {osc52Result === 'copied' && (
          <div
            role="status"
            data-testid="cli-panel-osc52-copied"
            className="absolute top-2 right-2 z-20 max-w-[calc(100%-1rem)] rounded-md border border-border bg-bg-elevated px-2 py-1 shadow-sm text-[13px] text-text"
          >
            {i18nT('components.cliPanel.osc52_copied')}
          </div>
        )}
        {holding && (
          // 16px so iOS does not zoom on focus; on screen and non-zero so
          // Safari has a field to reveal above the keyboard.
          <textarea
            ref={proxyRef}
            data-testid="terminal-focus-proxy"
            aria-label={i18nT('app.terminal')}
            className="absolute left-0 top-0 w-px h-4 p-0 m-0 border-0 opacity-0 resize-none text-[16px]"
            autoCapitalize="off"
            autoCorrect="off"
            spellCheck={false}
            {...standIn}
          />
        )}
        {/* Owns xterm's SINGLE `attachCustomKeyEventHandler` slot for this term
            (it reserves Tab/arrows/Escape while its menu is open, and Enter only once
            a row has been arrowed onto). A later
            feature that attaches its own handler here would silently replace it —
            extend the handler inside TerminalCompletion instead. The find and
            fullscreen chords (#10176) are intercepted through that same handler,
            which is why they are passed down rather than bound on a new one.
            It is inactive while displaced: an open menu with a highlighted row
            would claim the Enter that takes the terminal back (registry onData). */}
        <TerminalCompletion
          term={term}
          sessionId={sessionId}
          active={visible && !displaced}
          onOpenSearch={termSearch.openSearch}
          onToggleFullscreen={onToggleFullscreen}
        />
        {/* Scrollback find bar (#10176): over the grid, top-right, only while
            open. Focus-scoped — the chord opens it only from a focused shell. */}
        <TerminalFindBar search={termSearch} bannerShowing={showBanner} onToggleFullscreen={onToggleFullscreen} />
        {showBanner && (
          <div
            className={`absolute inset-x-0 top-0 z-30 flex max-h-full gap-2 border-b border-border bg-bg-elevated/95 px-3 py-1.5 text-[12px] text-text shadow-sm backdrop-blur ${invalidCwd ? 'flex-col items-start overflow-hidden' : 'flex-wrap items-center overflow-y-auto'}`}
            role={displaced || reconnecting ? 'status' : undefined}
            aria-live={displaced || reconnecting ? 'polite' : undefined}
          >
            {disabledByConfig ? (
              <>
                <StatusNotice
                  className="min-w-0 flex-auto"
                  testId="cli-panel-disabled-by-config"
                  message={i18nT(lockedByPolicy ? 'components.cliPanel.terminal_off_policy_message' : 'components.cliPanel.terminal_off_message')}
                />
                {showSwitchLink && (
                  <SettingsLink {...TERMINAL_SWITCH_TARGET} className="shrink-0 text-[12px] text-accent">
                    {i18nT('components.terminalOffNotice.open_settings')}
                  </SettingsLink>
                )}
              </>
            ) : displaced || reconnecting ? (
              <>
                {/* Status, not failure: the terminal was handed to another
                    window on purpose, or the user's own retry is in flight. */}
                {displaced
                  ? <AppWindow className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
                  : <PlugZap className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />}
                <span className="min-w-0 flex-1 truncate">
                  {reconnecting
                    ? i18nT('components.cliPanel.reconnecting')
                    : i18nT('components.cliPanel.displaced_message')}
                </span>
                {/* Enter in the focused pane takes the terminal back (the
                    registry's onData). The hint names a hardware key, so it
                    is shown on keyboard devices only. */}
                {displaced && !touchDevice && (
                  <span className="shrink-0 text-muted" data-testid="cli-panel-displaced-enter-hint">
                    {i18nT('components.cliPanel.displaced_enter_hint')}
                  </span>
                )}
              </>
            ) : (
              /* Rejected opens and exhausted retries use the shared error
                 surface with the agent hand-off on. Existing shells and cached
                 xterm content survive navigating away. */
              <ErrorNotice
                variant={invalidCwd ? 'block' : 'inline'}
                askAgent
                actionPlacement="below"
                scrollMessage={invalidCwd}
                testId="cli-panel-disconnected"
                className={invalidCwd ? 'w-full min-w-0 min-h-0' : 'min-w-0 flex-auto'}
                message={invalidCwd
                  ? i18nT('components.cliPanel.invalid_cwd_message', { cwd })
                  : wrongMachine
                    ? i18nT('components.cliPanel.wrong_machine_message')
                    : atLimit
                      ? i18nT('components.cliPanel.at_limit_message')
                      : i18nT('components.cliPanel.disconnected_message')}
              />
            )}
            <div className="flex shrink-0 flex-wrap items-center gap-2">
              {!wrongMachine && !disabledByConfig && (
              <Btn
                type="button"
                onClick={() => retryTerminalConnection(sessionId)}
                disabled={reconnecting}
                aria-keyshortcuts={displaced && !touchDevice ? 'Enter' : undefined}
                className="px-2 py-0.5 text-[12px]"
              >
                {displaced
                  ? i18nT('components.cliPanel.use_here')
                  : i18nT('components.cliPanel.reconnect')}
              </Btn>
              )}
              {invalidCwd && (
                <Btn
                  type="button"
                  onClick={() => retryTerminalConnection(sessionId, true, '')}
                  title={i18nT('components.cliPanel.use_starting_directory_hint')}
                  className="px-2 py-0.5 text-[12px]"
                >
                  {i18nT('components.cliPanel.use_starting_directory')}
                </Btn>
              )}
            </div>
          </div>
        )}
      </div>
      {/* Below the terminal in flow, never over it: the shell prompt occupies the
          bottom row, so an overlay would hide the line being typed. The terminal
          shrinks by the bar's height and the ResizeObserver above refits it. */}
      {touchDevice && <TerminalKeyBar term={term} />}
      {sel && (
        // Positioning-only container; the interactive affordances are the
        // native <button>s inside. The mouse handlers merely guard the press
        // and its release, so this element carries no interactive role.
        // eslint-disable-next-line jsx-a11y/no-static-element-interactions
        <div
          ref={toolbarRef}
          className="absolute z-20 flex flex-wrap items-center gap-0.5 rounded-lg border border-border bg-bg-elevated p-0.5 shadow-lg transition-opacity"
          style={{
            left: pos?.left ?? 0,
            top: pos?.top ?? 0,
            // Hidden until measured/clamped so it never paints at the raw
            // (potentially clipped) pointer position for a frame.
            opacity: pos ? 1 : 0,
            pointerEvents: pos ? 'auto' : 'none',
          }}
          // A press here cannot start a drag or clear the selection. React runs
          // onMouseUp after the wrapper's native listener (which skips a press
          // that began here), so it only keeps it from document listeners.
          onMouseDown={e => e.preventDefault()}
          onMouseUp={e => e.stopPropagation()}
        >
          {onSendToChat && (
            <button
              type="button"
              onClick={handleSendToChat}
              disabled={sending === 'busy'}
              className={`flex items-center gap-1.5 rounded-md px-2 py-1 text-[12px] text-text hover:bg-bg-hover transition-colors ${sending === 'busy' ? 'opacity-60' : ''}`}
              title={sending === 'failed' ? i18nT('components.cliPanel.redaction_failed_retry') : i18nT('components.cliPanel.send_selection_to_chat')}
            >
              <MessageSquarePlus className={`h-3.5 w-3.5 ${sending === 'failed' ? 'text-danger' : ''}`} />
              {sending === 'busy' ? i18nT('components.cliPanel.sending') : sending === 'failed' ? i18nT('components.cliPanel.failed_retry') : i18nT('components.cliPanel.send_to_chat')}
            </button>
          )}
          <button
            type="button"
            onClick={handleCopy}
            className="flex items-center gap-1.5 rounded-md px-2 py-1 text-[12px] text-text hover:bg-bg-hover transition-colors"
            title={i18nT('components.cliPanel.copy_selection')}
          >
            {copied === 'done' ? <Check className="h-3.5 w-3.5 text-ok" /> : <Copy className={`h-3.5 w-3.5 ${copied === 'failed' ? 'text-danger' : ''}`} />}
            {copied === 'done' ? i18nT('components.cliPanel.copied') : copied === 'failed' ? i18nT('components.cliPanel.copy_failed') : i18nT('components.cliPanel.copy')}
          </button>
          {/* Failures take their own flex line (`basis-full`) beneath the two
              actions, so the notice's hand-off link never joins them in one
              button row. Neither holds a draft — the selection stays put for the
              retry — so the hand-off is on. */}
          {sending === 'failed' && (
            <ErrorNotice
              variant="inline"
              askAgent
              testId="cli-panel-send-error"
              className="basis-full px-2 pb-1"
              message={i18nT('components.cliPanel.redaction_failed_retry')}
            />
          )}
          {copied === 'failed' && (
            <ErrorNotice
              variant="inline"
              askAgent
              testId="cli-panel-copy-error"
              className="basis-full px-2 pb-1"
              message={i18nT('components.cliPanel.copy_failed')}
            />
          )}
        </div>
      )}
    </div>
  )
}

/**
 * One terminal tab in the activity bar: a single shell bound to `sessionId`,
 * spawned in `cwd` (the chat's working directory, if any). The tab chip owns
 * identity + close, so this is header-less — it just hosts the xterm view.
 * Sessions are chat-specific by virtue of living in usePanelTabs' per-slot
 * bucket; the module-level termCache keeps them warm across tab/chat switches.
 */
export default function CliPanel({ sessionId, cwd, remoteSlot, chatSlot, visible = true, onSendToChat, deferOpen, onToggleFullscreen, focusBeforeLoad }: {
  sessionId: string
  cwd?: string
  /** Open the shell in this chat's REMOTE session workspace instead of locally. */
  remoteSlot?: string
  /** The chat a local shell belongs to: the gateway refuses it if that chat is remote. */
  chatSlot?: string
  visible?: boolean
  onSendToChat?: (text: string) => void
  /** Hold a never-opened terminal behind a focus stand-in until this turns false. */
  deferOpen?: boolean
  /** Toggle the app-wide dock panel fullscreen (Cmd+Shift+F on macOS; the menu item elsewhere). Passed ONLY
   *  by the dock's TerminalTabsView — a chat side-panel terminal leaves it
   *  undefined so its chord does not maximize the unrelated dock panel. */
  onToggleFullscreen?: () => void
  /** Set by LazyCliPanel when this pane waited for its chunk: where the focus
   *  was when it asked. A focus moved elsewhere meanwhile is left alone. */
  focusBeforeLoad?: Element | null
}) {
  useEffect(() => { ensureThemeObserver(); ensureTerminalFontSync() }, [])
  return (
    // The wrapper's padding is painted with --term-bg (falling back to --bg) so
    // it matches the xterm canvas: a pack that gives the terminal its own
    // background no longer gets a frame of the app --bg around the terminal.
    <div
      className="flex flex-col w-full h-full overflow-hidden px-3 pt-2"
      style={{ background: 'var(--term-bg, var(--bg))' }}
    >
      {/* A crew pane opened through the relay has no terminal (the relay refuses
          its socket, since a shell could mint an owner credential), so it says
          so instead of dialling a connection that can never open. */}
      {isRelayedPane() ? (
        <div role="status" data-testid="cli-panel-relayed-pane" className="text-[12px] text-muted" style={{ display: visible ? undefined : 'none' }}>
          {i18nT('components.cliPanel.unavailable_in_relayed_pane')}
        </div>
      ) : (
        <TerminalView sessionId={sessionId} cwd={cwd} remoteSlot={remoteSlot} chatSlot={chatSlot} visible={visible} onSendToChat={onSendToChat} deferOpen={deferOpen} onToggleFullscreen={onToggleFullscreen} focusBeforeLoad={focusBeforeLoad} />
      )}
    </div>
  )
}
