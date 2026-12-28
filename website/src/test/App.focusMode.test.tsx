/**
 * Focus mode — the shell's chrome (top bar + nav rail) leaves the grid and
 * becomes two edge-triggered hover overlays.
 *
 * What is worth pinning here is the part that is invisible in the markup and
 * silently wrong if it regresses: the setting BROADCASTS, so the top-bar toggle
 * and the cross-pane relay (InstancesViewport adopting a remote pane's toggle)
 * cannot disagree, and the
 * shell actually collapses its chrome TRACKS rather than merely hiding the
 * chrome — a hidden header over a 42px reserved row looks identical in a
 * screenshot and reclaims nothing.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, act } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { readIndexCss } from './indexCssSource'
import { FOCUS_INSET, focusModeEnabled, setFocusModeEnabled, __resetFocusMode } from '../hooks/useFocusMode'
import { OVERLAY_Z_MAX, THEME_DECOR_BEHIND_SLOT_ID, THEME_DECOR_SLOT_ID, TOPBAR_FOCUS_Z, TOPBAR_Z, useThemeDecorBehindSlot, useThemeDecorSlot } from '../lib/themeDecorLayer'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
import { isEmbeddedPane } from '../lib/embedded'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { available: false } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) { super(message); this.status = status }
  },
}))

// `extra` lists the media features a case adds to the dark scheme.
const mediaMatching = (extra: readonly string[]) => (query: string) => ({
  matches: query === '(prefers-color-scheme: dark)' || extra.includes(query),
  addEventListener: vi.fn(),
  removeEventListener: vi.fn(),
})
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation(mediaMatching([])),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import App from '../App'

const setWindowWidth = (w: number) => {
  Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: w })
}

const cssSource = () => readIndexCss()

describe('focus mode — shared session state', () => {
  beforeEach(() => { __resetFocusMode(); localStorage.clear() })

  it('starts off and is never persisted', () => {
    expect(focusModeEnabled()).toBe(false)

    setFocusModeEnabled(true)
    expect(focusModeEnabled()).toBe(true)
    // Deliberately NOT persisted: focus mode is a view state that resets on
    // reload, and that is also what lets it be ONE shared value across an
    // embedded remote pane — a cross-origin iframe whose localStorage the host
    // can never reach, so a stored preference could not have been shared.
    expect(localStorage.length).toBe(0)

    setFocusModeEnabled(false)
    expect(focusModeEnabled()).toBe(false)
  })

  it('relays a pane-driven toggle up to the host, and does not echo an adopted one', () => {
    const posted: unknown[] = []
    const parent = { postMessage: (m: unknown) => { posted.push(m) } }
    Object.defineProperty(window, 'parent', { value: parent, configurable: true })
    vi.mocked(isEmbeddedPane).mockReturnValue(true)
    try {
      // A toggle the USER drove inside the pane has to reach the host, which owns
      // the shared value and re-broadcasts it to every other pane.
      setFocusModeEnabled(true)
      expect(posted).toEqual([{ type: 'mc-set-focus-mode', v: 1, on: true }])

      // Adopting the host's relayed value must NOT travel back up: that return
      // trip is what would make the two frames ping-pong.
      __resetFocusMode()
      posted.length = 0
      setFocusModeEnabled(true, { echo: false })
      expect(posted).toEqual([])
    } finally {
      vi.mocked(isEmbeddedPane).mockReturnValue(false)
      Object.defineProperty(window, 'parent', { value: window, configurable: true })
    }
  })
})

describe('focus mode — shell layout', () => {
  beforeEach(() => {
    __resetFocusMode()
    localStorage.clear()
    // These tests read the expanded rail; the rail starts collapsed.
    localStorage.setItem('mc-nav', '0')
    setWindowWidth(1400)
  })

  it('leaves the chrome docked and the peek strips unmounted when off', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    expect(toggle.getAttribute('aria-pressed')).toBe('false')

    const shell = screen.getByTestId('dashboard-shell')
    // Not focus mode: the rows come from the Tailwind class and the style object
    // must not override them.
    expect(shell.style.gridTemplateRows).toBe('')
    expect(shell.style.gridTemplateColumns).toMatch(/^236px /)
    expect(screen.queryByTestId('focus-peek-top')).toBeNull()
    expect(screen.queryByTestId('focus-peek-rail')).toBeNull()
    const content = document.querySelector('[style*="grid-area: content"]') as HTMLElement
    expect(content.style.paddingLeft).toBe('')
  })

  // #7377: a theme pack's decorative overlay painted over the top bar. The shell
  // is its own stacking context (`z-[1]`), so an overlay rendered outside it
  // outranks the header at ANY z-index; the fix is a slot INSIDE the shell that
  // the overlays portal into, pinned strictly below the header in both layouts.
  it('keeps the theme decoration slot inside the shell and strictly below the header', async () => {
    expect(OVERLAY_Z_MAX).toBeLessThan(TOPBAR_Z)
    expect(OVERLAY_Z_MAX).toBeLessThan(TOPBAR_FOCUS_Z)

    let seen: HTMLElement | null = null
    function SlotProbe() { seen = useThemeDecorSlot(); return null }
    renderWithProviders(<><SlotProbe /><App /></>, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')

    const shell = screen.getByTestId('dashboard-shell')
    const slot = screen.getByTestId('theme-decor-slot')
    const header = document.querySelector('header.topbar') as HTMLElement
    expect(slot.id).toBe(THEME_DECOR_SLOT_ID)
    // Same stacking context as the header, and published to the layer that
    // portals into it (mounted outside the router, so it cannot take a prop).
    expect(shell.contains(slot)).toBe(true)
    expect(shell.contains(header)).toBe(true)
    expect(seen).toBe(slot)
    // Earlier in DOM order too, so even an equal z-index could not flip the win.
    expect(slot.compareDocumentPosition(header) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // Click-through, and a stacking context whose own z-index is the ceiling.
    expect(slot.className).toContain('pointer-events-none')
    expect(slot.className).toContain('fixed')
    expect(slot.style.zIndex).toBe(String(OVERLAY_Z_MAX))

    // Docked header: z from the shared constant, above the slot.
    expect(header.style.zIndex).toBe(String(TOPBAR_Z))
    // Focus mode (the absolute-overlay path that stands in for the native
    // fullscreen stacking change reported on macOS): still above the slot.
    await act(async () => { fireEvent.click(toggle) })
    expect(header.style.zIndex).toBe(String(TOPBAR_FOCUS_Z))
    expect(Number(header.style.zIndex)).toBeGreaterThan(Number(slot.style.zIndex))
  })

  it('mounts the behind-content slot inside the shell, under the content and click-through', async () => {
    let seen: HTMLElement | null = null
    function SlotProbe() { seen = useThemeDecorBehindSlot(); return null }
    renderWithProviders(<><SlotProbe /><App /></>, { route: '/chat' })
    await screen.findByTestId('focus-mode-toggle')

    const shell = screen.getByTestId('dashboard-shell')
    const behind = screen.getByTestId('theme-decor-slot-behind')
    expect(behind.id).toBe(THEME_DECOR_BEHIND_SLOT_ID)
    expect(shell.contains(behind)).toBe(true)
    expect(seen).toBe(behind)
    // -1 inside the shell's own stacking context: over the shell background, under the content.
    expect(behind.style.zIndex).toBe('-1')
    expect(behind.className).toContain('pointer-events-none')
    expect(behind.className).toContain('fixed')
  })

  it('collapses both chrome tracks and mounts the peek strips when on', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    await act(async () => { fireEvent.click(toggle) })

    expect(focusModeEnabled()).toBe(true)
    expect(screen.getByTestId('focus-mode-toggle').getAttribute('aria-pressed')).toBe('true')

    const shell = screen.getByTestId('dashboard-shell')
    // The rail TRACK collapses to nothing, but the top row keeps FOCUS_INSET
    // rather than going to zero: the content row's own cards are inset 8px at the
    // bottom and zero at the top (they relied on the 42px top bar row for top
    // clearance), so a zeroed row leaves them flush against the window edge and
    // still inset below. Asserting the exact value is what stops that being
    // "fixed" back to 0 by someone reading the row as pure chrome.
    expect(shell.style.gridTemplateRows).toBe(`${FOCUS_INSET}px minmax(0,1fr)`)
    expect(shell.style.gridTemplateColumns).toMatch(/^0px /)

    // Same reasoning on the LEFT edge, which the reclaimed rail column exposed:
    // the inset lands on the content column, not on the sessions drawer, because
    // the drawer's collapse clip-path is computed against its own width and
    // padding it would desync the morph from the toggle it converges on.
    const content = document.querySelector('[style*="grid-area: content"]') as HTMLElement
    expect(content).toBeTruthy()
    expect(content.style.paddingLeft).toBe(`${FOCUS_INSET}px`)

    // Chrome stays MOUNTED and slides out of view. Unmounting the header would
    // tear down the notification and metrics popovers it owns.
    const header = document.querySelector('header.topbar') as HTMLElement
    expect(header).toBeTruthy()
    expect(header.style.transform).toBe('translateY(-100%)')
    // Hidden chrome must not eat clicks aimed at the content beneath it.
    expect(header.style.pointerEvents).toBe('none')

    const rail = document.querySelector('nav.focus-chrome-rail') as HTMLElement
    expect(rail.style.transform).toBe('translateX(calc(-100% - 12px))')
    expect(rail.style.pointerEvents).toBe('none')

    expect(screen.getByTestId('focus-peek-top')).toBeTruthy()
    expect(screen.getByTestId('focus-peek-rail')).toBeTruthy()
  })

  // Sliding the chrome off screen hides it from sighted pointer users only: a
  // mounted header with `transform` and `pointer-events: none` is still in the
  // accessibility tree and every control in it is still a Tab stop, so a keyboard
  // or screen-reader user lands on invisible controls. The hidden surfaces must
  // be `inert` (focus order + a11y tree) and `aria-hidden` (the floor where
  // `inert` is unsupported), and both must lift the moment a peek shows them.
  it('takes hidden chrome out of the Tab order and the a11y tree, and restores it on peek', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    const header = document.querySelector('header.topbar') as HTMLElement
    const rail = screen.getByRole('navigation', { name: 'Main navigation' })

    // Docked: ordinary chrome, nothing hidden from anyone.
    expect(header.hasAttribute('inert')).toBe(false)
    expect(header.hasAttribute('aria-hidden')).toBe(false)
    expect(rail.hasAttribute('inert')).toBe(false)
    expect(rail.hasAttribute('aria-hidden')).toBe(false)

    await act(async () => { fireEvent.click(toggle) })
    // Hidden: off screen for the eye AND for the focus order and assistive tech.
    expect(header.style.transform).toBe('translateY(-100%)')
    expect(header.getAttribute('inert')).toBe('')
    expect(header.getAttribute('aria-hidden')).toBe('true')
    expect(rail.getAttribute('inert')).toBe('')
    expect(rail.getAttribute('aria-hidden')).toBe('true')

    // Peek the header: it comes back for everyone; the rail stays hidden.
    vi.useFakeTimers()
    try {
      fireEvent.mouseEnter(screen.getByTestId('focus-peek-top'))
      act(() => { vi.advanceTimersByTime(150) })
    } finally {
      vi.useRealTimers()
    }
    expect(header.style.transform).toBe('translateY(0)')
    expect(header.hasAttribute('inert')).toBe(false)
    expect(header.hasAttribute('aria-hidden')).toBe(false)
    expect(rail.getAttribute('inert')).toBe('')
    expect(rail.getAttribute('aria-hidden')).toBe('true')

    // Peek the rail: one overlay at a time, so the header goes back to hidden
    // and the rail is the reachable one.
    vi.useFakeTimers()
    try {
      fireEvent.mouseEnter(screen.getByTestId('focus-peek-rail'))
      act(() => { vi.advanceTimersByTime(150) })
    } finally {
      vi.useRealTimers()
    }
    expect(rail.style.transform).toBe('translateX(0)')
    expect(rail.hasAttribute('inert')).toBe(false)
    expect(rail.hasAttribute('aria-hidden')).toBe(false)
    expect(header.getAttribute('inert')).toBe('')
    expect(header.getAttribute('aria-hidden')).toBe('true')

    // Off again: both surfaces dock and nothing is hidden.
    await act(async () => { fireEvent.click(screen.getByTestId('focus-mode-toggle')) })
    expect(header.hasAttribute('inert')).toBe(false)
    expect(header.hasAttribute('aria-hidden')).toBe(false)
    expect(rail.hasAttribute('inert')).toBe(false)
    expect(rail.hasAttribute('aria-hidden')).toBe(false)
  })

  // The toggle that hides the header lives IN the header, so the click that
  // turns focus mode on happens with focus on an element that is about to turn
  // inert. Left alone, the browser drops that focus to <body>: the next Tab
  // restarts from the top of the page and a screen reader hears nothing. Focus
  // must be handed to the main landmark instead, and the same holds when a
  // pointer peek closes while a header control has focus.
  it('hands focus to the main landmark when the chrome hides while holding it', async () => {
    // The first-run chapters (AgentImportFlow) own focus while they are open:
    // their heading effect re-focuses the <h1> on every re-render, which is
    // correct for a modal flow but would mask where the shell sends focus.
    // Mark onboarding done so the shell is the only focus mover here.
    localStorage.setItem('mc-onboarded', '1')
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    const main = document.getElementById('main-content') as HTMLElement
    expect(main.tabIndex).toBe(-1)
    // A programmatic focus target, like the tabIndex={-1} page headings: no
    // accent ring around the whole window when focus is handed to it.
    expect(main.classList.contains('outline-hidden')).toBe(true)

    toggle.focus()
    expect(document.activeElement).toBe(toggle)
    await act(async () => { fireEvent.click(toggle) })
    const header = document.querySelector('header.topbar') as HTMLElement
    expect(header.getAttribute('inert')).toBe('')
    expect(document.activeElement).toBe(main)

    // Pointer path: peek the header, put focus on one of its controls, then
    // let the positional close (a mousemove below the header band) hide it.
    vi.useFakeTimers()
    try {
      fireEvent.mouseEnter(screen.getByTestId('focus-peek-top'))
      act(() => { vi.advanceTimersByTime(150) })
      expect(header.hasAttribute('inert')).toBe(false)
      toggle.focus()
      expect(document.activeElement).toBe(toggle)

      fireEvent.mouseMove(document, { clientX: 500, clientY: 500 })
      act(() => { vi.advanceTimersByTime(300) })
      expect(header.getAttribute('inert')).toBe('')
      expect(document.activeElement).toBe(main)
    } finally {
      vi.useRealTimers()
    }
  })

  // The connection capsule's role="status" region is the only screen-reader
  // carrier of the gateway going offline, and it sits inside the header that is
  // now aria-hidden while focus mode hides it. A stand-in region outside the
  // header carries the same message for exactly that interval, and only then,
  // so a change is never announced twice.
  it('keeps the gateway status announced from outside the hidden header', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    expect(screen.queryByTestId('focus-gateway-status')).toBeNull()

    await act(async () => { fireEvent.click(toggle) })
    const header = document.querySelector('header.topbar') as HTMLElement
    expect(header.getAttribute('aria-hidden')).toBe('true')
    const standIn = screen.getByTestId('focus-gateway-status')
    expect(standIn.getAttribute('role')).toBe('status')
    expect(header.contains(standIn)).toBe(false)
    // Same words as the capsule's own region, so the two never disagree.
    const inHeader = header.querySelector('[aria-expanded] [role="status"]') as HTMLElement
    expect(inHeader).toBeTruthy()
    expect(standIn.textContent).not.toBe('')
    expect(standIn.textContent).toBe(inHeader.textContent)

    // Header peeked back: its own region is reachable again and the stand-in
    // leaves, so a status change speaks once.
    vi.useFakeTimers()
    try {
      fireEvent.mouseEnter(screen.getByTestId('focus-peek-top'))
      act(() => { vi.advanceTimersByTime(150) })
    } finally {
      vi.useRealTimers()
    }
    expect(header.hasAttribute('aria-hidden')).toBe(false)
    expect(screen.queryByTestId('focus-gateway-status')).toBeNull()
  })

  // With the header inert the toggle chord is the only keyboard route out of
  // focus mode, and nothing used to say so: the chord lived in the toggle's
  // `title` only. A permanently mounted live region outside the header speaks
  // the LIVE binding when focus mode turns on, and the toggle declares the same
  // chord as `aria-keyshortcuts`. A rebound or unbound shortcut must change both.
  it('announces the live chord that turns focus mode off, and declares it on the toggle', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    const announce = screen.getByTestId('focus-mode-announce')
    const header = document.querySelector('header.topbar') as HTMLElement
    expect(announce.getAttribute('role')).toBe('status')
    expect(header.contains(announce)).toBe(false)
    expect(announce.textContent).toBe('')
    // ARIA spelling, not the display glyphs: a screen reader has names for these.
    expect(toggle.getAttribute('aria-keyshortcuts')).toBe('Alt+Shift+M')

    await act(async () => { fireEvent.click(toggle) })
    expect(announce.textContent).toBe('Focus mode on. Press Alt+Shift+M to turn it off.')

    await act(async () => { fireEvent.click(screen.getByTestId('focus-mode-toggle')) })
    expect(announce.textContent).toBe('')
  })

  it('speaks a rebound chord, and says nothing about a chord when it is unbound', async () => {
    localStorage.setItem('mc-shortcut-overrides', JSON.stringify({ 'toggle-focus-mode': { key: 'f', mod: true, shift: true } }))
    const { unmount } = renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    expect(toggle.getAttribute('aria-keyshortcuts')).toBe('Control+Shift+F')
    await act(async () => { fireEvent.click(toggle) })
    expect(screen.getByTestId('focus-mode-announce').textContent).toBe('Focus mode on. Press Control+Shift+F to turn it off.')
    unmount()
    __resetFocusMode()

    // Unbound. No product surface can write this today (the overrides store has
    // no writer until the Settings > Keyboard UI exists), so the carriers stay
    // silent rather than name a chord that does nothing or a page the inert
    // chrome cannot reach.
    localStorage.setItem('mc-shortcut-overrides', JSON.stringify({ 'toggle-focus-mode': null }))
    renderWithProviders(<App />, { route: '/chat' })
    const toggle2 = await screen.findByTestId('focus-mode-toggle')
    expect(toggle2.hasAttribute('aria-keyshortcuts')).toBe(false)
    await act(async () => { fireEvent.click(toggle2) })
    expect(screen.getByTestId('focus-mode-announce').textContent).toBe('')
    // No chord can bring the chrome back, so it stays reachable (not inert).
    expect((document.querySelector('header.topbar') as HTMLElement).hasAttribute('inert')).toBe(false)
    expect((document.querySelector('nav.focus-chrome-rail') as HTMLElement).hasAttribute('inert')).toBe(false)
  })

  // Shortcuts switched off globally: the keydown handler never reaches the
  // focus-mode chord, so naming it would point at a dead key, and an inert
  // header would leave a keyboard user no way out. Same as unbound.
  it('neither names the chord nor makes the chrome inert while shortcuts are off', async () => {
    localStorage.setItem('mc-keyboard-shortcuts', '0')
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    expect(toggle.hasAttribute('aria-keyshortcuts')).toBe(false)
    await act(async () => { fireEvent.click(toggle, { detail: 0 }) })
    expect(focusModeEnabled()).toBe(true)
    expect(screen.getByTestId('focus-mode-announce').textContent).toBe('')
    expect(screen.queryByText(/Focus mode on\./)).toBeNull()
    const header = document.querySelector('header.topbar') as HTMLElement
    const rail = document.querySelector('nav.focus-chrome-rail') as HTMLElement
    expect(header.hasAttribute('inert')).toBe(false)
    expect(header.hasAttribute('aria-hidden')).toBe(false)
    expect(rail.hasAttribute('inert')).toBe(false)
    // The header is not aria-hidden, so its capsule's own status region is live
    // and the stand-in would announce every gateway change twice.
    expect(screen.queryByTestId('focus-gateway-status')).toBeNull()

    // Switching shortcuts back on (the Settings toggle fires the event) restores
    // the chord and the inert chrome without a reload.
    localStorage.setItem('mc-keyboard-shortcuts', '1')
    await act(async () => { window.dispatchEvent(new Event('mc-keyboard-shortcuts-changed')) })
    expect(screen.getByTestId('focus-mode-toggle').getAttribute('aria-keyshortcuts')).toBe('Alt+Shift+M')
    expect(header.getAttribute('inert')).toBe('')
    expect(rail.getAttribute('inert')).toBe('')
    expect(screen.getByTestId('focus-gateway-status')).toBeTruthy()
  })

  // A sighted keyboard user who pressed Enter on the toggle saw the chrome vanish
  // and nothing else: the chord was only in the toggle's hover title. For THAT
  // activation (a keyboard click has detail 0) the shared shell notice shows the
  // sentence in display spelling; a pointer click (detail 1) shows nothing, since
  // a pointer user can hover an edge. The notice is not aria-hidden (its dismiss
  // button must announce itself), and the sr-only region stays the spoken
  // carrier. The card leaves on the shared notice's own 6s timer or its dismiss.
  it('shows the exit chord in the shell notice for a keyboard activation only', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    const notice = () => screen.queryByText('Focus mode on. Press Alt + Shift + M to turn it off.')
    expect(notice()).toBeNull()

    // Pointer: no card.
    await act(async () => { fireEvent.click(toggle, { detail: 1 }) })
    expect(focusModeEnabled()).toBe(true)
    expect(notice()).toBeNull()
    await act(async () => { fireEvent.click(screen.getByTestId('focus-mode-toggle'), { detail: 1 }) })
    expect(focusModeEnabled()).toBe(false)

    // Keyboard (Enter/Space synthesise a click with detail 0): the card, in the
    // product's display spelling, not the ARIA one the live region uses.
    await act(async () => { fireEvent.click(screen.getByTestId('focus-mode-toggle'), { detail: 0 }) })
    const card = notice()
    expect(card).toBeTruthy()
    const cardRoot = card!.closest('[role="status"]') as HTMLElement
    expect(cardRoot).toBeTruthy()
    expect(cardRoot.getAttribute('aria-hidden')).toBeNull()
    expect((document.querySelector('header.topbar') as HTMLElement).contains(cardRoot)).toBe(false)
    expect(screen.getByTestId('focus-mode-announce').textContent).toBe('Focus mode on. Press Alt+Shift+M to turn it off.')
    // Its dismiss is a named, reachable button.
    const dismiss = cardRoot.querySelector('button[aria-label]') as HTMLElement
    expect(dismiss).toBeTruthy()
  })

  it('reserves the native caption strip in focus mode, from CSS alone', () => {
    // The reserve is now pure CSS: .win-electron/.linux-electron already sit on
    // the shell root (App.tsx), so nothing has to compute a width at runtime.
    // jsdom applies no stylesheet, so the rules are pinned against index.css
    // source the same way the side-panel corner masks are.
    const css = cssSource()

    // Windows: the reserve is zoom-aware. The docked header and the focus-mode
    // reserve both reference the single --mc-win-caption-reserve custom
    // property, which the main process sets inline on <html> from its own zoom
    // factor (142/zoom px, so it paints to a constant 142 DIP). :root defaults
    // that property to a static 142px for the first paint and non-Electron
    // contexts. The default MUST be on :root, not .win-electron: .win-electron
    // sits on the inner shell div, so a default there would shadow the inline
    // <html> value for the header subtree and defeat the zoom fix.
    const rootDefault = css.match(/:root\{--mc-win-caption-reserve:142px\}/)
    expect(rootDefault, 'the 142px default is on :root, not .win-electron').not.toBeNull()
    const winHeader = css.match(
      /\.win-electron header\.topbar-glass\{\s*padding-right:var\(--mc-win-caption-reserve\)/,
    )
    const winReserve = css.match(
      /body\.mc-focus-mode \.win-electron \.focus-caption-reserve\{padding-right:var\(--mc-win-caption-reserve\)\}/,
    )
    expect(winHeader, 'win-electron docked header uses the shared reserve var').not.toBeNull()
    expect(winReserve, 'win-electron focus-mode reserve uses the shared reserve var').not.toBeNull()

    // Linux: a fixed-width injected caption cluster, so the reserve stays a
    // static px value. The docked header and the focus reserve must not drift.
    const reserve = (platform: string) => css.match(
      new RegExp(`body\\.mc-focus-mode \\.${platform}-electron \\.focus-caption-reserve\\{padding-right:(\\d+)px\\}`),
    )
    const header = (platform: string) => css.match(
      new RegExp(`\\.${platform}-electron header\\.topbar-glass\\{[\\s\\S]*?padding-right:(\\d+)px`),
    )
    const linuxReserve = reserve('linux')
    expect(linuxReserve, 'linux-electron focus-mode caption reserve').not.toBeNull()
    expect(linuxReserve![1]).toBe(header('linux')![1])

    // Deliberately NO platform-agnostic rule. It would out-specify the strip's
    // Tailwind px-2 (0,2,1 vs 0,1,0) and zero the gutter on macOS and in the
    // browser, where nothing is painted over that corner to begin with.
    expect(css).not.toContain('body.mc-focus-mode .focus-caption-reserve{')
  })

  it('hides the Electron chrome with the header and brings it back on peek', async () => {
    const setFocusModeChrome = vi.fn()
    ;(window as Window & { electronAPI?: unknown }).electronAPI = { setFocusModeChrome }
    try {
      renderWithProviders(<App />, { route: '/chat' })
      const toggle = await screen.findByTestId('focus-mode-toggle')

      // Off: nothing is claimed, so the drag bar keeps its full height and the
      // native buttons stay put.
      expect(document.body.classList.contains('mc-focus-mode')).toBe(false)
      expect(setFocusModeChrome).toHaveBeenLastCalledWith(true)

      await act(async () => { fireEvent.click(toggle) })
      // On, header hidden. BOTH signals flip together: the body class the
      // injected #electron-drag-bar rules key on, and the traffic-light bridge.
      // Left at 42px the drag region covers the content focus mode just
      // reclaimed, and a drag region is resolved before hit-testing — the top
      // band stops answering hover, including the hover that summons the header
      // back. That is unobservable in jsdom, hence pinning the handshake here.
      expect(document.body.classList.contains('mc-focus-mode')).toBe(true)
      expect(document.body.classList.contains('mc-focus-chrome')).toBe(false)
      expect(setFocusModeChrome).toHaveBeenLastCalledWith(false)

      // Peeked: the header is the drag surface the user expects, and the native
      // buttons belong on it again.
      vi.useFakeTimers()
      try {
        fireEvent.mouseEnter(screen.getByTestId('focus-peek-top'))
        act(() => { vi.advanceTimersByTime(150) })
      } finally {
        vi.useRealTimers()
      }
      expect(document.body.classList.contains('mc-focus-chrome')).toBe(true)
      expect(setFocusModeChrome).toHaveBeenLastCalledWith(true)
    } finally {
      delete (window as Window & { electronAPI?: unknown }).electronAPI
    }
  })

  it('flips focus mode from the native View menu item, and unsubscribes on unmount', async () => {
    let fromMenu: (() => void) | null = null
    const unsubscribe = vi.fn()
    const onToggleFocusMode = vi.fn((cb: () => void) => { fromMenu = cb; return unsubscribe })
    ;(window as Window & { electronAPI?: unknown }).electronAPI = { setFocusModeChrome: vi.fn(), onToggleFocusMode }
    try {
      const { unmount } = renderWithProviders(<App />, { route: '/chat' })
      await screen.findByTestId('focus-mode-toggle')
      expect(onToggleFocusMode).toHaveBeenCalledTimes(1)

      // The way back out is the case the item exists for: with the top bar
      // hidden, the menu is the only visible control left.
      await act(async () => { fromMenu!() })
      expect(focusModeEnabled()).toBe(true)
      expect(document.body.classList.contains('mc-focus-mode')).toBe(true)
      await act(async () => { fromMenu!() })
      expect(focusModeEnabled()).toBe(false)
      expect(document.body.classList.contains('mc-focus-mode')).toBe(false)

      unmount()
      expect(unsubscribe).toHaveBeenCalled()
    } finally {
      delete (window as Window & { electronAPI?: unknown }).electronAPI
    }
  })

  it('opens the overlay when the pointer overshoots OUT of the window through its edge', async () => {
    // The edge-slam reveal is NOT gated on the desktop shell: this suite runs
    // un-mocked (`isElectron` is false — the browser case, which is also what
    // an embedded instance pane sees, since the Electron bridge does not reach
    // into its iframe). A document mouseout with relatedTarget null is a
    // genuine exit; its coordinates say which edge. In-window travel
    // (relatedTarget non-null) must not summon anything.
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    await act(async () => { fireEvent.click(toggle) })

    const rail = document.querySelector('nav.focus-chrome-rail') as HTMLElement
    const header = document.querySelector('header.topbar') as HTMLElement
    expect(rail.style.transform).toBe('translateX(calc(-100% - 12px))')

    // In-window travel near the edge is not an exit.
    await act(async () => {
      document.dispatchEvent(new MouseEvent('mouseout', {
        bubbles: true, relatedTarget: document.body, clientX: 4, clientY: 400,
      }))
    })
    expect(rail.style.transform).toBe('translateX(calc(-100% - 12px))')

    // Out through the LEFT edge → the rail opens immediately, no dwell.
    await act(async () => {
      document.dispatchEvent(new MouseEvent('mouseout', {
        bubbles: true, relatedTarget: null, clientX: 4, clientY: 400,
      }))
    })
    expect(rail.style.transform).toBe('translateX(0)')
    expect(header.style.transform).toBe('translateY(-100%)')
  })

  it('dismisses an edge-revealed rail once the cursor is reported far from the window', async () => {
    // The rail is opened by a gesture that ENDS outside the window, so no
    // in-window event is coming and the positional close has nobody to hear
    // from. Left alone it sat over the content the user left to glance at.
    //
    // Distance decides it, measured in the Electron main process: the renderer
    // gets no mouse events off-window, so this bridge is the only thing that can
    // tell "parked just outside the rail" from "gone to another window".
    let reply: ((away: boolean) => void) | null = null
    let stops = 0
    ;(window as Window & { electronAPI?: unknown }).electronAPI = {
      watchCursorAway: (cb: (away: boolean) => void) => {
        reply = cb
        return () => { stops += 1; reply = null }
      },
    }
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    await act(async () => { fireEvent.click(toggle) })
    const rail = document.querySelector('nav.focus-chrome-rail') as HTMLElement

    vi.useFakeTimers()
    try {
      const leave = () => act(() => {
        document.dispatchEvent(new MouseEvent('mouseout', {
          bubbles: true, relatedTarget: null, clientX: 4, clientY: 400,
        }))
      })
      leave()
      expect(rail.style.transform).toBe('translateX(0)')

      // Only the distance answer dismisses it. The cursor may be an inch
      // outside the rail it just summoned, and it stays up.
      act(() => { vi.advanceTimersByTime(10_000) })
      expect(rail.style.transform).toBe('translateX(0)')

      // Cursor came back inside instead: reported by main, because the band it
      // re-enters through can be a drag region the page never sees.
      act(() => { reply?.(false) })
      act(() => { vi.advanceTimersByTime(10_000) })
      expect(rail.style.transform).toBe('translateX(0)')

      // Now it genuinely travels away.
      leave()
      act(() => { reply?.(true) })
      expect(rail.style.transform).toBe('translateX(calc(-100% - 12px))')

      // The window losing focus hides it immediately — the user is in another
      // app, which is not a distance question — and releases the poll. The same
      // edge exit re-opens the rail (that overshoot IS the reveal gesture), so
      // one `leave()` sets the state this needs.
      leave()
      expect(rail.style.transform).toBe('translateX(0)')
      act(() => { window.dispatchEvent(new Event('blur')) })
      expect(rail.style.transform).toBe('translateX(calc(-100% - 12px))')
      expect(stops).toBeGreaterThan(0)
    } finally {
      vi.useRealTimers()
      delete (window as Window & { electronAPI?: unknown }).electronAPI
    }
  })

  it('stays open off-window with no Electron bridge until blur', async () => {
    // A browser tab (and an embedded pane) cannot see the cursor off-window, so
    // leaving the window does not dismiss; blur does.
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    await act(async () => { fireEvent.click(toggle) })
    const rail = document.querySelector('nav.focus-chrome-rail') as HTMLElement

    vi.useFakeTimers()
    try {
      act(() => {
        document.dispatchEvent(new MouseEvent('mouseout', {
          bubbles: true, relatedTarget: null, clientX: 4, clientY: 400,
        }))
      })
      expect(rail.style.transform).toBe('translateX(0)')
      act(() => { vi.advanceTimersByTime(10_000) })
      expect(rail.style.transform).toBe('translateX(0)')
      act(() => { window.dispatchEvent(new Event('blur')) })
      expect(rail.style.transform).toBe('translateX(calc(-100% - 12px))')
    } finally {
      vi.useRealTimers()
    }
  })

  it('reveals the chrome when the pointer settles on a peek strip', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    await act(async () => { fireEvent.click(toggle) })

    const strip = screen.getByTestId('focus-peek-rail')
    const rail = document.querySelector('nav.focus-chrome-rail') as HTMLElement

    // Fake timers are installed HERE, not at the top of the test: testing
    // library's `findBy*` polls on real timers, so faking them before the render
    // deadlocks the query against a clock nothing advances.
    vi.useFakeTimers()
    try {
      // Hover intent: a pointer SWEEPING across the edge on its way elsewhere
      // must not summon the rail, so the reveal waits out a settle delay.
      // Advancing to just SHORT of it is what makes this assertion falsifiable —
      // merely checking the state right after mouseEnter passes for any delay at
      // all, including zero, because the open is scheduled either way.
      fireEvent.mouseEnter(strip)
      act(() => { vi.advanceTimersByTime(100) })
      expect(rail.style.transform).toBe('translateX(calc(-100% - 12px))')

      act(() => { vi.advanceTimersByTime(50) })
      expect(rail.style.transform).toBe('translateX(0)')
      expect(rail.style.pointerEvents).toBe('auto')
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps the header on screen while a header popover is open', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    await act(async () => { fireEvent.click(toggle) })

    const header = document.querySelector('header.topbar') as HTMLElement
    const bell = screen.getByLabelText('Notifications')
    expect(header.style.transform).toBe('translateY(-100%)')

    // The instance switcher's menu is portaled to document.body, so the pointer
    // moving into it counts as leaving the header and the close grace would slide
    // the header out from under its own anchor. The pin is keyed on a header
    // control REPORTING an open popup, which is why the Bell exercises it here:
    // same signal, different control.
    await act(async () => { fireEvent.click(bell) })
    expect(bell.getAttribute('aria-expanded')).toBe('true')
    expect(header.style.transform).toBe('translateY(0)')
    expect(header.style.pointerEvents).toBe('auto')

    // ...and it lets go again once nothing is open, rather than latching.
    await act(async () => { fireEvent.click(bell) })
    expect(header.style.transform).toBe('translateY(-100%)')
  })

  it('does not pin the header for an inline expander that is open by default', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    await act(async () => { fireEvent.click(toggle) })

    // The readout capsule's connection dot is an INLINE expand/collapse and ships
    // aria-expanded="true" from first paint with nothing popped open. An
    // aria-expanded-only signal would pin the header permanently and focus mode
    // would look broken on load — so the query also requires aria-haspopup, and
    // this is the case that proves it.
    const dot = await screen.findByLabelText(/Gateway (connected|offline)|Connecting to the gateway/)
    expect(dot.getAttribute('aria-expanded')).toBe('true')
    expect(dot.hasAttribute('aria-haspopup')).toBe(false)
    expect((document.querySelector('header.topbar') as HTMLElement).style.transform).toBe('translateY(-100%)')
  })

  it('gates the drop-shadow and drag classes on the chrome actually being on screen', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')
    await act(async () => { fireEvent.click(toggle) })

    // Both surfaces stay MOUNTED and slide out of view, so a shadow that is always
    // on keeps painting its tail into the content — the header's reaches 28px past
    // its box, which is further than the 42px it slides, leaving a permanent smudge
    // across the top of the transcript. The CSS hangs the shadow (and the revealed
    // header's window-drag region) off these classes, so the class IS the contract.
    expect(document.body.classList.contains('mc-focus-mode')).toBe(true)
    expect(document.body.classList.contains('mc-focus-chrome')).toBe(false)
    expect(document.body.classList.contains('mc-focus-rail')).toBe(false)

    // The strips sit BELOW the chrome they summon, so the chrome covers them while
    // it is up. That is what lets them keep a constant size: an earlier version
    // resized them on reveal, and a hit target that changes under a resting pointer
    // flickered the chrome open/closed indefinitely (mouseleave from the shrink →
    // close grace → close → regrow under the pointer → re-open). jsdom applies no
    // CSS, so the layer is the part a test can hold.
    const header = document.querySelector('header.topbar') as HTMLElement
    expect(header.style.zIndex).toBe('62')
    expect(screen.getByTestId('focus-peek-top').className).toContain('z-[61]')
    expect(screen.getByTestId('focus-peek-rail').className).toContain('z-[61]')

    vi.useFakeTimers()
    try {
      fireEvent.mouseEnter(screen.getByTestId('focus-peek-top'))
      act(() => { vi.advanceTimersByTime(150) })
      expect(document.body.classList.contains('mc-focus-chrome')).toBe(true)

      fireEvent.mouseEnter(screen.getByTestId('focus-peek-rail'))
      act(() => { vi.advanceTimersByTime(150) })
      expect(document.body.classList.contains('mc-focus-rail')).toBe(true)
      // One overlay at a time: the rail opened last, so the header is put away.
      expect(document.body.classList.contains('mc-focus-chrome')).toBe(false)

      // ...and the other way round: re-summoning the header puts the rail away.
      fireEvent.mouseEnter(screen.getByTestId('focus-peek-top'))
      act(() => { vi.advanceTimersByTime(150) })
      expect(document.body.classList.contains('mc-focus-chrome')).toBe(true)
      expect(document.body.classList.contains('mc-focus-rail')).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('honours the collapse preference and toggles it from the collapse control', async () => {
    // The overlay rail is as wide as the docked rail would be, and the brand row's
    // collapse control flips the preference exactly as it does outside focus mode.
    localStorage.setItem('mc-nav', '1')
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')

    const rail = screen.getByRole('navigation', { name: 'Main navigation' })
    const shell = screen.getByTestId('dashboard-shell')
    expect(shell.style.gridTemplateColumns).toMatch(/^74px /)

    await act(async () => { fireEvent.click(toggle) })
    // Collapsed overlay: 74px track minus the rail's 16px of margin.
    expect(rail.style.width).toBe('58px')

    vi.useFakeTimers()
    try {
      fireEvent.mouseEnter(screen.getByTestId('focus-peek-rail'))
      act(() => { vi.advanceTimersByTime(150) })
      expect(rail.style.transform).toBe('translateX(0)')
      act(() => { fireEvent.click(screen.getByLabelText('Expand sidebar')) })
      // Expanded, still shown, and the preference written.
      expect(rail.style.width).toBe('220px')
      expect(rail.style.transform).toBe('translateX(0)')
      expect(localStorage.getItem('mc-nav')).toBe('0')

      act(() => { fireEvent.click(screen.getByLabelText('Collapse sidebar')) })
      expect(rail.style.width).toBe('58px')
      expect(localStorage.getItem('mc-nav')).toBe('1')
    } finally {
      vi.useRealTimers()
    }
  })

  it('relays its chrome visibility to the host when embedded', async () => {
    const posted: Array<Record<string, unknown>> = []
    Object.defineProperty(window, 'parent', {
      value: { postMessage: (m: Record<string, unknown>) => { posted.push(m) } },
      configurable: true,
    })
    vi.mocked(isEmbeddedPane).mockReturnValue(true)
    try {
      renderWithProviders(<App />, { route: '/chat' })
      const toggle = await screen.findByTestId('focus-mode-toggle')
      await act(async () => { fireEvent.click(toggle) })

      // A pane cannot reach the host window's chrome itself — cross-origin iframe,
      // no preload — so the native traffic lights only appear over a PANE's peeked
      // header if the pane says so and the host acts on it.
      const chrome = posted.filter(m => m.type === 'mc-focus-chrome')
      expect(chrome.at(-1)).toEqual({ type: 'mc-focus-chrome', v: 1, on: false })

      vi.useFakeTimers()
      try {
        fireEvent.mouseEnter(screen.getByTestId('focus-peek-top'))
        act(() => { vi.advanceTimersByTime(150) })
      } finally {
        vi.useRealTimers()
      }
      expect(posted.filter(m => m.type === 'mc-focus-chrome').at(-1)).toEqual({ type: 'mc-focus-chrome', v: 1, on: true })
    } finally {
      vi.mocked(isEmbeddedPane).mockReturnValue(false)
      Object.defineProperty(window, 'parent', { value: window, configurable: true })
    }
  })
})

// A tablet in landscape: no hover and a coarse pointer, but wide enough for the
// desktop form. The peek strips answer hover only (a tap's replayed mouseenter
// opens nothing, see useTouchReplay), so focus mode there would hide the top bar
// and the rail with no touch route back. It stays off, as on the phone form.
describe('focus mode — a touch-only screen at desktop width', () => {
  beforeEach(() => {
    __resetFocusMode()
    localStorage.clear()
    setWindowWidth(1024)
    vi.mocked(window.matchMedia).mockImplementation(mediaMatching(['(pointer: coarse)', '(hover: none)']))
  })
  afterEach(() => { vi.mocked(window.matchMedia).mockImplementation(mediaMatching([])) })

  it('does not offer the focus-mode toggle', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    // Still the desktop top bar, so the toggle's absence is the gate and not the phone form.
    expect(document.querySelector('header.topbar:not(.topbar-phone)')).toBeTruthy()
    expect(screen.queryByTestId('focus-mode-toggle')).toBeNull()
  })

  it('keeps the chrome docked when focus mode is turned on anyway', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    // The chord, or a remote pane relaying its own toggle, still sets the shared value.
    await act(async () => { setFocusModeEnabled(true) })

    const shell = screen.getByTestId('dashboard-shell')
    expect(shell.style.gridTemplateRows).toBe('')
    expect(screen.queryByTestId('focus-peek-top')).toBeNull()
    expect(screen.queryByTestId('focus-peek-rail')).toBeNull()
    const header = document.querySelector('header.topbar') as HTMLElement
    expect(header.style.transform).toBe('')
    expect(header.hasAttribute('inert')).toBe(false)
    expect(document.body.classList.contains('mc-focus-mode')).toBe(false)
  })
})
