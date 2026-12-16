import type React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import { render as rtlRender, screen, act, fireEvent, type RenderOptions } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

// Controllable useTheme mock — each test sets `mockTheme` before rendering.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
let mockTheme: any
const setColorTheme = vi.fn()
vi.mock('../hooks/useTheme', () => ({
  useTheme: () => mockTheme,
}))

import ThemeExperienceLayer from '../components/ThemeExperienceLayer'
import { saveExperienceChoice } from '../utils/themeConsent'
import { OVERLAY_Z_MAX, THEME_DECOR_SLOT_ID, registerThemeDecorBehindSlot, registerThemeDecorSlot, registerThemeMuteSlot, __resetThemeDecorSlot } from '../lib/themeDecorLayer'

// The layer reads `instances.activeId` (it unmounts when a remote Crew is active),
// so every mount needs a Redux Provider. Shim `render` through RTL's `wrapper`
// option — not a hand-wrapped element — so `rerender(<ThemeExperienceLayer />)`
// in the cases below keeps the Provider instead of dropping it.
let testStore = createTestStore()
const StoreWrapper = ({ children }: { children: React.ReactNode }) => (
  <Provider store={testStore}>{children}</Provider>
)
const render = (ui: React.ReactElement, options: Omit<RenderOptions, 'wrapper'> = {}) =>
  rtlRender(ui, { wrapper: StoreWrapper, ...options })

function mockMatchMedia(reduced: boolean) {
  const mql = {
    matches: reduced,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }
  window.matchMedia = vi.fn().mockReturnValue(mql) as unknown as typeof window.matchMedia
}

// Query-aware matchMedia: `match(query)` decides per-query, so a test can make
// the mobile breakpoint match while reduced-motion does not (or vice versa).
function mockMatchMediaBy(match: (q: string) => boolean) {
  window.matchMedia = vi.fn().mockImplementation((q: string) => ({
    matches: match(q),
    media: q,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })) as unknown as typeof window.matchMedia
}

function l2Assets(overrides: Record<string, unknown> = {}) {
  return {
    overlays: ['bubbles'],
    topbar: { dark: true, light: true },
    hasAudio: true,
    hasPersona: true,
    branding: { botName: 'Bubbles' },
    ...overrides,
  }
}

function setTheme(opts: {
  colorTheme?: string
  paintedTheme?: string
  theme?: 'dark' | 'light'
  level?: number
  assets?: Record<string, unknown> | null
} = {}) {
  const slug = 'bikini-bottom'
  const map = new Map<string, unknown>()
  if (opts.colorTheme !== 'emerald') {
    map.set(slug, {
      slug,
      name: 'Bikini Bottom',
      emoji: '🫧',
      level: opts.level ?? 2,
      assets: opts.assets === null ? undefined : opts.assets ?? l2Assets(),
    })
  }
  mockTheme = {
    theme: opts.theme ?? 'dark',
    colorTheme: opts.colorTheme ?? `custom-${slug}`,
    paintedTheme: opts.paintedTheme ?? opts.colorTheme ?? `custom-${slug}`,
    customThemeDataMap: map,
    setColorTheme,
  }
}

const frames = (c: HTMLElement) =>
  Array.from(c.querySelectorAll<HTMLIFrameElement>('iframe[data-theme-frame="1"]'))

const originalAudio = (globalThis as unknown as { Audio: unknown }).Audio

describe('ThemeExperienceLayer', () => {
  beforeEach(() => {
    localStorage.clear()
    setColorTheme.mockReset()
    mockMatchMedia(false)
    testStore = createTestStore()
    __resetThemeDecorSlot()
  })

  afterEach(() => {
    vi.useRealTimers()
    // The vitest config leaves unstubGlobals off, so a test that swaps in a fake Audio
    // would otherwise hand it to every later test in this worker.
    ;(globalThis as unknown as { Audio: unknown }).Audio = originalAudio
  })

  it('renders nothing for a built-in (non-L2) theme', () => {
    setTheme({ colorTheme: 'emerald' })
    const { container } = render(<ThemeExperienceLayer />)
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the consent gate (no iframes) for an unconsented persona/audio pack', () => {
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /Enable .*experience/i })).toBeInTheDocument()
    expect(frames(container)).toHaveLength(0) // gated — nothing mounted yet
  })

  const RECORD_KEY = 'mc-theme-experience-bikini-bottom'
  const GRANT_KEY = 'mc-theme-consent-bikini-bottom'
  const record = () => JSON.parse(localStorage.getItem(RECORD_KEY) ?? 'null')
  const checkbox = (name: RegExp) => screen.getByRole('checkbox', { name })
  const muteButton = () => screen.queryByRole('button', { name: /mute|unmute/i })
  const ALL_OFF = { sounds: false, overlays: false, persona: false }

  it('asks with one checked checkbox per shipped part, and Save turns them all on', async () => {
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    expect(screen.getAllByRole('checkbox').map((c) => c.getAttribute('aria-label') ?? c.parentElement?.textContent)).toEqual([
      'Sounds',
      'Overlays',
      'Persona',
    ])
    for (const c of screen.getAllByRole('checkbox')) expect(c).toBeChecked()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(record()).toEqual({ sounds: true, overlays: true, persona: true })
    expect(localStorage.getItem(GRANT_KEY)).toBe('consented-v2')
    const fs = frames(container)
    // overlay (bubbles) + topbar (dark)
    expect(fs).toHaveLength(2)
    for (const f of fs) expect(f.getAttribute('sandbox')).toBe('allow-scripts')
    expect(fs.some((f) => f.getAttribute('src') === '/api/theme/bikini-bottom/overlay/bubbles')).toBe(true)
    expect(fs.some((f) => f.getAttribute('src') === '/api/theme/bikini-bottom/topbar/dark')).toBe(true)
    expect(muteButton()).toBeInTheDocument()
  })

  it('shows only the parts the pack ships', () => {
    setTheme({ assets: l2Assets({ hasPersona: false, overlays: [], topbar: undefined }) })
    render(<ThemeExperienceLayer />)
    expect(screen.getAllByRole('checkbox')).toHaveLength(1)
    expect(checkbox(/^Sounds$/)).toBeChecked()
  })

  it('Sounds off keeps the overlays and drops the mute button', async () => {
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    await userEvent.click(checkbox(/^Sounds$/))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(record()).toEqual({ sounds: false, overlays: true, persona: true })
    expect(frames(container)).toHaveLength(2)
    expect(muteButton()).not.toBeInTheDocument()
  })

  it('Overlays off mounts no frame and keeps the sounds', async () => {
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    await userEvent.click(checkbox(/^Overlays$/))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(record()).toEqual({ sounds: true, overlays: false, persona: true })
    expect(frames(container)).toHaveLength(0)
    expect(muteButton()).toBeInTheDocument()
  })

  it('Persona off with sounds and overlays on writes no grant and mounts the overlays', async () => {
    setTheme({ assets: l2Assets({ personaInfo: { sha256: 'sha-abc', chars: 4, text: 'boo!' } }) })
    const { container } = render(<ThemeExperienceLayer />)
    await userEvent.click(checkbox(/^Persona$/))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(record()).toEqual({ sounds: true, overlays: true, persona: false })
    expect(localStorage.getItem(GRANT_KEY)).toBeNull()
    expect(frames(container)).toHaveLength(2)
    expect(muteButton()).toBeInTheDocument()
  })

  it('a pack without a persona never writes a grant', async () => {
    setTheme({ assets: l2Assets({ hasPersona: false }) })
    render(<ThemeExperienceLayer />)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(record()).toEqual({ sounds: true, overlays: true, persona: false })
    expect(localStorage.getItem(GRANT_KEY)).toBeNull()
  })

  it('"Keep colors only" keeps the theme and mounts nothing of the experience', async () => {
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    expect(screen.queryByRole('button', { name: /keep persona off/i })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Keep colors only' }))
    // The selection stays: the palette is useTheme's, and nothing switches it away.
    expect(setColorTheme).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(frames(container)).toHaveLength(0)
    expect(muteButton()).not.toBeInTheDocument()
    // No grant is written, so the persona is never sent on the chat wire.
    expect(localStorage.getItem(GRANT_KEY)).toBeNull()
    expect(record()).toEqual(ALL_OFF)
  })

  it('"Keep colors only" closes the dialog when localStorage refuses the write', async () => {
    setTheme()
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    try {
      const { container } = render(<ThemeExperienceLayer />)
      await userEvent.click(screen.getByRole('button', { name: /keep colors only/i }))
      expect(record()).toBeNull()
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(frames(container)).toHaveLength(0)
      expect(muteButton()).not.toBeInTheDocument()
    } finally {
      setItem.mockRestore()
      // A stored save drops the choice kept for this tab, so it cannot leak into later cases.
      saveExperienceChoice('bikini-bottom', {}, null)
    }
  })

  it.each(['button', 'Escape'])('revokes a grant stored while the dialog is open via %s and stays colors-only after reload', async (answer) => {
    setTheme({ assets: l2Assets({ personaInfo: { sha256: 'sha-abc', chars: 4, text: 'boo!' } }) })
    const { container, unmount } = render(<ThemeExperienceLayer />)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    // Another tab grants consent after this tab has already opened its dialog.
    localStorage.setItem(GRANT_KEY, 'sha-abc')
    if (answer === 'button') {
      await userEvent.click(screen.getByRole('button', { name: /keep colors only/i }))
    } else {
      await userEvent.keyboard('{Escape}')
    }
    expect(localStorage.getItem(GRANT_KEY)).toBeNull()
    expect(record()).toEqual(ALL_OFF)
    expect(setColorTheme).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(frames(container)).toHaveLength(0)
    unmount()

    const { container: reloaded } = render(<ThemeExperienceLayer />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(frames(reloaded)).toHaveLength(0)
    expect(muteButton()).not.toBeInTheDocument()
  })

  it('Escape keeps only the colors, like the button', async () => {
    setTheme()
    render(<ThemeExperienceLayer />)
    await userEvent.keyboard('{Escape}')
    expect(setColorTheme).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(record()).toEqual(ALL_OFF)
  })

  describe('consent dialog focus', () => {
    // jsdom does no layout, so every element reports a null offsetParent and the
    // trap would see no visible Tab stops. Report one for the dialog's controls.
    let offsetParent: PropertyDescriptor | undefined
    beforeEach(() => {
      offsetParent = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetParent')
      Object.defineProperty(HTMLElement.prototype, 'offsetParent', { configurable: true, get: () => document.body })
    })
    afterEach(() => {
      if (offsetParent) Object.defineProperty(HTMLElement.prototype, 'offsetParent', offsetParent)
    })

    it('opens on Save and keeps Tab and Shift+Tab inside the dialog', () => {
      setTheme()
      render(<ThemeExperienceLayer />)
      const save = screen.getByRole('button', { name: 'Save' })
      const first = screen.getAllByRole('checkbox')[0]
      expect(save).toHaveFocus()

      fireEvent.keyDown(save, { key: 'Tab' })
      expect(first).toHaveFocus()

      fireEvent.keyDown(first, { key: 'Tab', shiftKey: true })
      expect(save).toHaveFocus()
    })

    it('hands focus back to what was focused before the dialog opened', async () => {
      setTheme({ colorTheme: 'emerald' })
      const { rerender } = render(<button type="button">outside</button>)
      const outside = screen.getByRole('button', { name: 'outside' })
      outside.focus()

      setTheme()
      rerender(<><button type="button">outside</button><ThemeExperienceLayer /></>)
      expect(screen.getByRole('button', { name: 'Save' })).toHaveFocus()

      await userEvent.click(screen.getByRole('button', { name: 'Save' }))
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'outside' })).toHaveFocus()
    })
  })

  it('a stored record suppresses the dialog on the next load', () => {
    localStorage.setItem(RECORD_KEY, JSON.stringify(ALL_OFF))
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(frames(container)).toHaveLength(0)
  })

  it.each([
    ['the persona changes', { personaInfo: { sha256: 'new-sha', chars: 4, text: 'boo!' } }],
    ['the persona is removed', { hasPersona: false }],
    ['audio is removed', { hasAudio: false, personaInfo: { sha256: 'sha-abc', chars: 4, text: 'boo!' } }],
    ['persona and audio are removed', { hasAudio: false, hasPersona: false }],
  ])('"Keep colors only" holds when %s', async (_label, changed) => {
    setTheme({ assets: l2Assets({ personaInfo: { sha256: 'sha-abc', chars: 4, text: 'boo!' } }) })
    const { container, rerender, unmount } = render(<ThemeExperienceLayer />)
    await userEvent.click(screen.getByRole('button', { name: /keep colors only/i }))
    const expectColorsOnly = (c: HTMLElement) => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(frames(c)).toHaveLength(0)
      expect(muteButton()).not.toBeInTheDocument()
      expect(record()).toEqual(ALL_OFF)
      expect(localStorage.getItem(GRANT_KEY)).toBeNull()
    }
    // The pack is re-installed under the same slug while the layer is mounted.
    setTheme({ assets: l2Assets(changed) })
    act(() => {
      rerender(<ThemeExperienceLayer />)
    })
    expectColorsOnly(container)
    unmount()
    // And on the next load.
    const { container: reloaded } = render(<ThemeExperienceLayer />)
    expectColorsOnly(reloaded)
  })

  it('an all-off record keeps an overlays-only pack colors-only; without a record it mounts', () => {
    setTheme({ assets: l2Assets({ hasAudio: false, hasPersona: false }) })
    const { container: plain, unmount } = render(<ThemeExperienceLayer />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(frames(plain).length).toBeGreaterThan(0)
    unmount()

    localStorage.setItem(RECORD_KEY, JSON.stringify(ALL_OFF))
    const { container } = render(<ThemeExperienceLayer />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(frames(container)).toHaveLength(0)
  })

  it('a part a re-install adds stays off and is not asked about', () => {
    setTheme({ assets: l2Assets({ hasAudio: false, hasPersona: false }) })
    localStorage.setItem(RECORD_KEY, JSON.stringify({ overlays: true }))
    const { container, rerender } = render(<ThemeExperienceLayer />)
    expect(frames(container)).toHaveLength(2)
    setTheme({ assets: l2Assets({ hasPersona: false }) })
    act(() => {
      rerender(<ThemeExperienceLayer />)
    })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(frames(container)).toHaveLength(2)
    expect(muteButton()).not.toBeInTheDocument()
  })

  it('follows a choice saved elsewhere without a theme switch', () => {
    localStorage.setItem(RECORD_KEY, JSON.stringify(ALL_OFF))
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    expect(frames(container)).toHaveLength(0)
    act(() => saveExperienceChoice('bikini-bottom', { overlays: true }, null))
    expect(frames(container)).toHaveLength(2)
    expect(muteButton()).not.toBeInTheDocument()
    act(() => saveExperienceChoice('bikini-bottom', { sounds: true }, null))
    expect(frames(container)).toHaveLength(0)
    expect(muteButton()).toBeInTheDocument()
  })

  it('ignores a change for another slug', () => {
    localStorage.setItem(RECORD_KEY, JSON.stringify(ALL_OFF))
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    act(() => saveExperienceChoice('other-pack', { overlays: true }, null))
    expect(frames(container)).toHaveLength(0)
  })

  it('draws no pack overlay or top-bar strip while High Contrast is painted', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    setTheme({ paintedTheme: 'highcontrast' })
    const { container, rerender } = render(<ThemeExperienceLayer />)
    expect(frames(container)).toHaveLength(0)
    expect(muteButton()).not.toBeInTheDocument()
    // Contrast off again: the same stored pick draws overlay + top-bar strip.
    setTheme()
    act(() => {
      rerender(<ThemeExperienceLayer />)
    })
    expect(frames(container)).toHaveLength(2)
  })

  it('still asks for the persona grant while High Contrast is painted, and keeps overlays and the strip off', () => {
    // What the Persona switch in Theme settings stores: wanted, no grant yet.
    localStorage.setItem('mc-theme-experience-bikini-bottom', JSON.stringify({ sounds: false, overlays: true, persona: true }))
    setTheme({ paintedTheme: 'highcontrast' })
    const { container } = render(<ThemeExperienceLayer />)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(frames(container)).toHaveLength(0)
    expect(muteButton()).not.toBeInTheDocument()
  })

  it('draws a pack the same under Normal, where the painted theme is the stored pick', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    setTheme({ paintedTheme: 'custom-bikini-bottom' })
    const { container } = render(<ThemeExperienceLayer />)
    expect(frames(container).map((f) => f.getAttribute('src'))).toContain('/api/theme/bikini-bottom/topbar/dark')
    expect(frames(container)).toHaveLength(2)
  })

  it('suppresses motion overlays under prefers-reduced-motion (topbar still shown)', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    mockMatchMedia(true)
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    const srcs = frames(container).map((f) => f.getAttribute('src'))
    expect(srcs).toContain('/api/theme/bikini-bottom/topbar/dark')
    expect(srcs).not.toContain('/api/theme/bikini-bottom/overlay/bubbles')
  })

  it('renders overlays immediately for an overlays-only L2 pack (no consent needed)', () => {
    setTheme({ assets: { overlays: ['bubbles'], hasAudio: false, hasPersona: false } })
    const { container } = render(<ThemeExperienceLayer />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(frames(container).some((f) => f.getAttribute('src')?.includes('/overlay/bubbles'))).toBe(true)
  })

  it('shows a mute toggle when a consented pack ships audio', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    setTheme()
    render(<ThemeExperienceLayer />)
    expect(screen.getByRole('button', { name: /mute theme sounds/i })).toBeInTheDocument()
  })

  // #43431: on a phone the composer dock fills the bottom edge, so a toggle in
  // the bottom-right corner lands on its send/stop button. On a narrow screen
  // with a dock mounted, the toggle lives in the dock's slot (which rides the
  // dock's top edge); otherwise it keeps the fixed corner.
  describe('mute toggle placement (#43431)', () => {
    const muteButton = () => screen.getByRole('button', { name: /mute theme sounds/i })
    const narrow = () => mockMatchMediaBy((q) => /max-width:\s*767px/.test(q))
    function mountSlot() {
      const slot = document.createElement('div')
      document.body.appendChild(slot)
      act(() => registerThemeMuteSlot(slot))
      return slot
    }
    beforeEach(() => {
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
      setTheme()
    })

    it('portals into the composer dock slot on a narrow screen', () => {
      narrow()
      const slot = mountSlot()
      try {
        render(<ThemeExperienceLayer />)
        expect(slot).toContainElement(muteButton())
        const classes = muteButton().className.split(/\s+/)
        expect(classes).not.toContain('fixed')
        expect(classes).toContain('pointer-events-auto')
        expect(classes).toContain('mc-touch-hit')
      } finally {
        slot.remove()
      }
    })

    it('keeps the fixed desktop corner on a wide screen, even with a dock mounted', () => {
      const slot = mountSlot()
      try {
        render(<ThemeExperienceLayer />)
        expect(slot).not.toContainElement(muteButton())
        const classes = muteButton().className.split(/\s+/)
        for (const c of ['fixed', 'bottom-safe-offset-4', 'right-safe-offset-4', 'z-[50]', 'mc-touch-hit']) expect(classes).toContain(c)
      } finally {
        slot.remove()
      }
    })

    it('keeps the fixed corner on a narrow screen with no composer dock', () => {
      narrow()
      render(<ThemeExperienceLayer />)
      const classes = muteButton().className.split(/\s+/)
      expect(classes).toContain('fixed')
      expect(classes).toContain('bottom-safe-offset-4')
    })
  })

  it('message router honours theme:resize from a theme frame and ignores other types', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    const topbar = frames(container).find((f) => f.getAttribute('src')?.includes('/topbar/'))
    // jsdom may not expose a live contentWindow; only assert when it does.
    if (topbar?.contentWindow) {
      window.dispatchEvent(
        new MessageEvent('message', {
          data: { type: 'theme:resize', height: 123 },
          source: topbar.contentWindow as unknown as Window,
        }),
      )
      expect(topbar.style.height).toBe('123px')
      // A non-allowlisted type must be a no-op (height unchanged).
      window.dispatchEvent(
        new MessageEvent('message', {
          data: { type: 'theme:evil', height: 999 },
          source: topbar.contentWindow as unknown as Window,
        }),
      )
      expect(topbar.style.height).toBe('123px')
    }
  })

  it('theme:resize clamps a pointer-interactive topbar to the security ceiling (no viewport takeover)', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    const topbar = frames(container).find((f) => f.getAttribute('src')?.includes('/topbar/'))
    if (topbar?.contentWindow) {
      // A malicious runtime resize far beyond the 200px topbar ceiling must be
      // clamped — the topbar is click-through (pointer-events:none) but a
      // full-width z=45 strip must still not grow to cover the viewport.
      // Height is clamped by its declared ceiling regardless.
      window.dispatchEvent(
        new MessageEvent('message', {
          data: { type: 'theme:resize', height: 9999 },
          source: topbar.contentWindow as unknown as Window,
        }),
      )
      expect(topbar.style.height).toBe('200px')
      // A within-ceiling resize is still honoured verbatim.
      window.dispatchEvent(
        new MessageEvent('message', {
          data: { type: 'theme:resize', height: 48 },
          source: topbar.contentWindow as unknown as Window,
        }),
      )
      expect(topbar.style.height).toBe('48px')
    }
  })

  it('decorative topbar iframe is click-through (pointer-events:none) so it cannot eat clicks meant for the dashboard controls beneath it', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    const topbar = frames(container).find((f) => f.getAttribute('src')?.includes('/topbar/'))
    expect(topbar).toBeTruthy()
    // The topbar is a fixed, full-width, z=45 branding strip over the real
    // dashboard header — it must not intercept pointer events.
    expect(topbar!.style.pointerEvents).toBe('none')
  })

  it('message router drops a message from a non-theme source (source spoof)', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    const topbar = frames(container).find((f) => f.getAttribute('src')?.includes('/topbar/'))
    if (!topbar) return
    const before = topbar.style.height
    // `window` is not one of our theme-frame contentWindows -> must be ignored.
    window.dispatchEvent(
      new MessageEvent('message', {
        data: { type: 'theme:resize', height: 500 },
        source: window as unknown as Window,
      }),
    )
    expect(topbar.style.height).toBe(before)
  })

  it('theme:sound plays a safe audio file and rejects unsafe names', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    const AudioMock = vi.fn(() => ({
      loop: false,
      play: () => Promise.resolve(),
      pause() {},
      addEventListener() {},
    }))
    ;(globalThis as unknown as { Audio: unknown }).Audio = AudioMock
    setTheme() // audioEnabled: consented + hasAudio + not muted + not reduced
    const { container } = render(<ThemeExperienceLayer />)
    const frame = frames(container)[0]
    if (!frame?.contentWindow) return
    const post = (name: string) =>
      window.dispatchEvent(
        new MessageEvent('message', {
          data: { type: 'theme:sound', name },
          source: frame.contentWindow as unknown as Window,
        }),
      )
    // Unsafe names (traversal, wrong/blocked extension) never reach `new Audio`.
    post('../evil.mp3')
    post('x.js')
    post('beep.exe')
    expect(AudioMock).not.toHaveBeenCalled()
    // A safe bare filename with an allowed extension plays.
    post('chime.wav')
    expect(AudioMock).toHaveBeenCalledTimes(1)
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/chime.wav'))
  })

  it('routes message-received + notification app events to the theme manifest chime', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    const AudioMock = vi.fn(() => ({
      loop: false,
      play: () => Promise.resolve(),
      pause() {},
      addEventListener() {},
    }))
    ;(globalThis as unknown as { Audio: unknown }).Audio = AudioMock
    // Manifest with the two event-driven triggers (no `activate`, no ambient) —
    // so nothing plays on mount; only a real app event should chime.
    setTheme({
      assets: l2Assets({
        audio: {
          triggers: {
            'message-received': { src: 'audio/chime.wav', volume: 0.4 },
            notification: { src: 'audio/chime.wav', volume: 0.5 },
          },
          ambient: null,
        },
      }),
    })
    render(<ThemeExperienceLayer />)
    // No `activate` trigger + null ambient → activation is silent.
    expect(AudioMock).not.toHaveBeenCalled()
    // An agent reply arriving fires the `message-received` chime.
    window.dispatchEvent(
      new CustomEvent('mc-theme-sound', { detail: { trigger: 'message-received' } }),
    )
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/chime.wav'))
    // The shared notification event maps to the `notification` trigger.
    AudioMock.mockClear()
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'info' } }))
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/chime.wav'))
    // An unknown trigger with no manifest entry is a silent no-op.
    AudioMock.mockClear()
    window.dispatchEvent(new CustomEvent('mc-theme-sound', { detail: { trigger: 'nope' } }))
    expect(AudioMock).not.toHaveBeenCalled()
  })

  it('plays a category trigger before the generic one and leaves a user-chosen category alone', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    const AudioMock = vi.fn(() => ({
      loop: false,
      play: () => Promise.resolve(),
      pause() {},
      addEventListener() {},
    }))
    ;(globalThis as unknown as { Audio: unknown }).Audio = AudioMock
    setTheme({
      assets: l2Assets({
        audio: {
          triggers: {
            'category:approval': { src: 'audio/approve.wav', volume: 0.5 },
            notification: { src: 'audio/chime.wav', volume: 0.5 },
          },
          ambient: null,
        },
      }),
    })
    const { unmount } = render(<ThemeExperienceLayer />)
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'approval' } }))
    expect(AudioMock).toHaveBeenCalledTimes(1)
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/approve.wav'))
    AudioMock.mockClear()
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'cron' } }))
    expect(AudioMock).toHaveBeenCalledTimes(1)
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/chime.wav'))
    // A sound the user picked for this category in Settings keeps playing;
    // the theme stays silent for it.
    AudioMock.mockClear()
    localStorage.setItem('mc-notification-sound', JSON.stringify({ perCategory: { all: 'chime', approval: 'ding' } }))
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'approval' } }))
    expect(AudioMock).not.toHaveBeenCalled()
    unmount()
  })

  it('keeps the theme app-event sounds silent while a timed mute runs', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    localStorage.setItem('mc-notification-sound', JSON.stringify({ perCategory: { all: 'chime' }, mutedUntil: Number.MAX_SAFE_INTEGER }))
    const AudioMock = vi.fn(() => ({
      loop: false,
      play: () => Promise.resolve(),
      pause() {},
      addEventListener() {},
    }))
    ;(globalThis as unknown as { Audio: unknown }).Audio = AudioMock
    setTheme({
      assets: l2Assets({
        audio: {
          triggers: {
            'message-received': { src: 'audio/chime.wav', volume: 0.4 },
            notification: { src: 'audio/chime.wav', volume: 0.5 },
          },
          ambient: null,
        },
      }),
    })
    const { unmount } = render(<ThemeExperienceLayer />)
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'cron' } }))
    window.dispatchEvent(new CustomEvent('mc-theme-sound', { detail: { trigger: 'message-received' } }))
    expect(AudioMock).not.toHaveBeenCalled()
    unmount()
  })

  it('plays no theme notification sound while notification sound is switched off', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    localStorage.setItem('mc-notification-sound', JSON.stringify({ enabled: false, perCategory: { all: 'chime' } }))
    const AudioMock = vi.fn(() => ({
      loop: false,
      play: () => Promise.resolve(),
      pause() {},
      addEventListener() {},
    }))
    ;(globalThis as unknown as { Audio: unknown }).Audio = AudioMock
    setTheme({
      assets: l2Assets({
        audio: {
          triggers: { notification: { src: 'audio/chime.wav', volume: 0.5 } },
          ambient: null,
        },
      }),
    })
    const { unmount } = render(<ThemeExperienceLayer />)
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'cron' } }))
    expect(AudioMock).not.toHaveBeenCalled()
    // Switched back on, the same notification plays the theme's sound once.
    localStorage.setItem('mc-notification-sound', JSON.stringify({ enabled: true, perCategory: { all: 'chime' } }))
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'cron' } }))
    expect(AudioMock).toHaveBeenCalledTimes(1)
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/chime.wav'))
    unmount()
  })

  it('plays no theme message-received sound while notification sound is switched off', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    localStorage.setItem('mc-notification-sound', JSON.stringify({ enabled: false, perCategory: { all: 'chime' } }))
    const AudioMock = vi.fn(() => ({
      loop: false,
      play: () => Promise.resolve(),
      pause() {},
      addEventListener() {},
    }))
    ;(globalThis as unknown as { Audio: unknown }).Audio = AudioMock
    setTheme({
      assets: l2Assets({
        audio: {
          triggers: { 'message-received': { src: 'audio/reply.wav', volume: 0.4 } },
          ambient: null,
        },
      }),
    })
    const { unmount } = render(<ThemeExperienceLayer />)
    window.dispatchEvent(new CustomEvent('mc-theme-sound', { detail: { trigger: 'message-received' } }))
    expect(AudioMock).not.toHaveBeenCalled()
    // Switched back on, the next reply plays the theme's sound once.
    localStorage.setItem('mc-notification-sound', JSON.stringify({ enabled: true, perCategory: { all: 'chime' } }))
    window.dispatchEvent(new CustomEvent('mc-theme-sound', { detail: { trigger: 'message-received' } }))
    expect(AudioMock).toHaveBeenCalledTimes(1)
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/reply.wav'))
    unmount()
  })

  it('plays no theme app-event sound at notification volume 0, and plays it again above 0', () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    localStorage.setItem('mc-notification-sound', JSON.stringify({ volume: 0, perCategory: { all: 'chime' } }))
    const AudioMock = vi.fn(() => ({
      loop: false,
      play: () => Promise.resolve(),
      pause() {},
      addEventListener() {},
    }))
    ;(globalThis as unknown as { Audio: unknown }).Audio = AudioMock
    setTheme({
      assets: l2Assets({
        audio: {
          triggers: {
            'message-received': { src: 'audio/reply.wav', volume: 0.4 },
            notification: { src: 'audio/chime.wav', volume: 0.5 },
          },
          ambient: null,
        },
      }),
    })
    const { unmount } = render(<ThemeExperienceLayer />)
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'cron' } }))
    window.dispatchEvent(new CustomEvent('mc-theme-sound', { detail: { trigger: 'message-received' } }))
    expect(AudioMock).not.toHaveBeenCalled()
    // Turned back up, the same two events play the theme's sounds once each.
    localStorage.setItem('mc-notification-sound', JSON.stringify({ volume: 0.35, perCategory: { all: 'chime' } }))
    window.dispatchEvent(new CustomEvent('mc-notification', { detail: { kind: 'cron' } }))
    window.dispatchEvent(new CustomEvent('mc-theme-sound', { detail: { trigger: 'message-received' } }))
    expect(AudioMock).toHaveBeenCalledTimes(2)
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/chime.wav'))
    expect(AudioMock).toHaveBeenCalledWith(expect.stringContaining('/audio/reply.wav'))
    unmount()
  })

  it('sees the original Audio constructor after the app-event sound tests', () => {
    expect((globalThis as unknown as { Audio: unknown }).Audio).toBe(originalAudio)
  })

  // ── §3.1 manifest-driven overlay placement ──
  it('renders a declared corner overlay with corner placement and a legacy string overlay fullscreen', () => {
    setTheme({
      assets: {
        overlays: [
          { id: 'corner', position: 'bottom-right', zIndex: 30, pointerEvents: true, trigger: 'continuous' },
          'legacy',
        ],
        hasAudio: false,
        hasPersona: false,
      },
    })
    const { container } = render(<ThemeExperienceLayer />)
    const fs = frames(container)
    const corner = fs.find((f) => f.getAttribute('src')?.endsWith('/overlay/corner'))
    const legacy = fs.find((f) => f.getAttribute('src')?.endsWith('/overlay/legacy'))
    expect(corner).toBeTruthy()
    expect(legacy).toBeTruthy()
    // Declared corner box: fixed, anchored bottom-right, 40% box, zIndex 30, interactive.
    expect(corner!.style.position).toBe('fixed')
    expect(corner!.style.bottom).toBe('0px')
    expect(corner!.style.right).toBe('0px')
    expect(corner!.style.width).toBe('40%')
    expect(corner!.style.height).toBe('40%')
    expect(corner!.style.zIndex).toBe('30')
    expect(corner!.style.pointerEvents).toBe('auto')
    // Legacy string overlay → fullscreen default, non-interactive, default zIndex 40.
    expect(legacy!.style.width).toBe('100%')
    expect(legacy!.style.height).toBe('100%')
    expect(legacy!.style.zIndex).toBe('40')
    expect(legacy!.style.pointerEvents).toBe('none')
  })

  // ── #7377 overlays render inside the shell's decor slot, below the header ──
  it('portals overlays into the registered decor slot and clamps zIndex below the top bar', () => {
    const slot = document.createElement('div')
    slot.id = THEME_DECOR_SLOT_ID
    document.body.appendChild(slot)
    try {
      registerThemeDecorSlot(slot)
      setTheme({
        assets: {
          overlays: [{ id: 'scan', position: 'fullscreen', zIndex: 9999, pointerEvents: false, trigger: 'continuous' }],
          topbar: { dark: true, light: true },
          hasAudio: false,
          hasPersona: false,
        },
      })
      const { container } = render(<ThemeExperienceLayer />)
      const inSlot = frames(slot)
      const inline = frames(container)
      // The overlay lives in the slot (the shell's stacking context)...
      expect(inSlot).toHaveLength(1)
      expect(inSlot[0].getAttribute('src')).toMatch(/\/overlay\/scan$/)
      // ...clamped to the derived ceiling, however much the manifest asked for.
      expect(inSlot[0].style.zIndex).toBe(String(OVERLAY_Z_MAX))
      // The topbar branding strip is MEANT to paint over the header, so it stays inline at the root.
      expect(inline).toHaveLength(1)
      expect(inline[0].getAttribute('src')).toMatch(/\/topbar\/dark$/)
      expect(inline[0].style.zIndex).toBe('45')
    } finally {
      slot.remove()
    }
  })

  it('portals behind-layer overlays into the behind slot and keeps them click-through', () => {
    const slot = document.createElement('div')
    const behind = document.createElement('div')
    document.body.append(slot, behind)
    try {
      registerThemeDecorSlot(slot)
      registerThemeDecorBehindSlot(behind)
      setTheme({
        assets: {
          overlays: [
            { id: 'web', position: 'fullscreen', zIndex: 1, pointerEvents: true, layer: 'behind', trigger: 'continuous' },
            { id: 'sign', position: 'top-right', zIndex: 2, pointerEvents: true, trigger: 'continuous' },
          ],
          hasAudio: false,
          hasPersona: false,
        },
      })
      render(<ThemeExperienceLayer />)
      const under = frames(behind)
      expect(under).toHaveLength(1)
      expect(under[0].getAttribute('src')).toMatch(/\/overlay\/web$/)
      // A stale descriptor asking for clicks on the behind layer is ignored.
      expect(under[0].style.pointerEvents).toBe('none')
      const above = frames(slot)
      expect(above).toHaveLength(1)
      expect(above[0].getAttribute('src')).toMatch(/\/overlay\/sign$/)
      expect(above[0].style.pointerEvents).toBe('auto')
    } finally {
      slot.remove()
      behind.remove()
    }
  })

  it('renders overlays inline when no shell has registered a slot (onboarding, bootstrap)', () => {
    setTheme({
      assets: { overlays: ['stars'], hasAudio: false, hasPersona: false },
    })
    const { container } = render(<ThemeExperienceLayer />)
    const fs = frames(container)
    expect(fs).toHaveLength(1)
    expect(fs[0].getAttribute('src')).toMatch(/\/overlay\/stars$/)
  })

  it('skips behind-layer overlays when no shell registered a behind slot (popout, embed)', () => {
    setTheme({
      assets: {
        overlays: [
          { id: 'web', position: 'fullscreen', zIndex: 1, pointerEvents: false, layer: 'behind', trigger: 'continuous' },
          'stars',
        ],
        hasAudio: false,
        hasPersona: false,
      },
    })
    const { container } = render(<ThemeExperienceLayer />)
    const fs = frames(container)
    // Inline there is nothing on top to cover it, so the behind overlay would paint over the text.
    expect(fs).toHaveLength(1)
    expect(fs[0].getAttribute('src')).toMatch(/\/overlay\/stars$/)
  })

  // ── §3.1 topbar height + hideOnMobile ──
  it('applies a declared topbar height and hides the topbar on mobile', () => {
    const assets = {
      overlays: [],
      topbar: { dark: true, light: true, height: '40px', hideOnMobile: true },
      hasAudio: false,
      hasPersona: false,
    }
    // Wide viewport (beforeEach mocks matchMedia → not narrow, not reduced).
    setTheme({ assets })
    const { container, unmount } = render(<ThemeExperienceLayer />)
    const bar = frames(container).find((f) => f.getAttribute('src')?.includes('/topbar/'))
    expect(bar).toBeTruthy()
    expect(bar!.style.height).toBe('40px')
    unmount()
    // Narrow viewport: (max-width: 767px) matches → hideOnMobile removes the topbar.
    mockMatchMediaBy((q) => /max-width:\s*767px/.test(q))
    setTheme({ assets })
    const { container: c2 } = render(<ThemeExperienceLayer />)
    expect(frames(c2).some((f) => f.getAttribute('src')?.includes('/topbar/'))).toBe(false)
  })

  // ── §3.1 idle-<N>s overlay trigger ──
  it('mounts an idle-5s overlay only after 5s idle and unmounts it on activity', () => {
    vi.useFakeTimers()
    try {
      setTheme({
        assets: {
          overlays: [{ id: 'idler', position: 'center', zIndex: 20, pointerEvents: false, trigger: 'idle-5s' }],
          hasAudio: false,
          hasPersona: false,
        },
      })
      const { container } = render(<ThemeExperienceLayer />)
      const idlerSrc = '/api/theme/bikini-bottom/overlay/idler'
      const mounted = () => frames(container).some((f) => f.getAttribute('src') === idlerSrc)
      // Not mounted initially (no idle elapsed yet).
      expect(mounted()).toBe(false)
      // After 5s with no activity → mounts.
      act(() => {
        vi.advanceTimersByTime(5000)
      })
      expect(mounted()).toBe(true)
      // Any activity hides it and restarts the countdown.
      act(() => {
        window.dispatchEvent(new Event('pointerdown'))
      })
      expect(mounted()).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  // Scrolling and typing are activity wherever they happen. The terminal (xterm)
  // stops propagation of the keys and wheel events it consumes, so each case
  // dispatches from an element whose own listener does exactly that.
  describe('idle-<N>s activity', () => {
    const idleAssets = {
      overlays: [{ id: 'idler', position: 'center', zIndex: 20, pointerEvents: false, trigger: 'idle-5s' }],
      hasAudio: false,
      hasPersona: false,
    }
    const idlerSrc = '/api/theme/bikini-bottom/overlay/idler'
    let swallower: HTMLElement
    const spies: { mockRestore: () => void }[] = []
    beforeEach(() => {
      vi.useFakeTimers()
      swallower = document.createElement('div')
      for (const type of ['keydown', 'wheel', 'touchmove', 'pointerdown']) {
        swallower.addEventListener(type, (e) => e.stopPropagation())
      }
      document.body.appendChild(swallower)
    })
    afterEach(() => {
      spies.splice(0).forEach((spy) => spy.mockRestore())
      swallower.remove()
      vi.useRealTimers()
    })

    it.each([
      ['a key press in the terminal', () => new KeyboardEvent('keydown', { key: 'a', bubbles: true })],
      ['a wheel scroll inside a scroll container', () => new WheelEvent('wheel', { deltaY: 40, bubbles: true })],
      ['a touch scroll', () => new Event('touchmove', { bubbles: true })],
    ])('counts %s as activity', (_name, makeEvent) => {
      setTheme({ assets: idleAssets })
      const { container } = render(<ThemeExperienceLayer />)
      const mounted = () => frames(container).some((f) => f.getAttribute('src') === idlerSrc)
      act(() => { vi.advanceTimersByTime(3000) })
      act(() => { swallower.dispatchEvent(makeEvent()) })
      // 5s after mount, but only 2s after the input: still counting down.
      act(() => { vi.advanceTimersByTime(2000) })
      expect(mounted()).toBe(false)
      act(() => { vi.advanceTimersByTime(3000) })
      expect(mounted()).toBe(true)
      // The same input hides a showing overlay.
      act(() => { swallower.dispatchEvent(makeEvent()) })
      expect(mounted()).toBe(false)
    })

    it('listens in the capture phase without blocking scrolling', () => {
      const add = vi.spyOn(window, 'addEventListener')
      spies.push(add)
      setTheme({ assets: idleAssets })
      render(<ThemeExperienceLayer />)
      for (const type of ['keydown', 'pointerdown', 'wheel', 'touchmove']) {
        expect(add).toHaveBeenCalledWith(type, expect.any(Function), { capture: true, passive: true })
      }
    })

    // Wheel and touchmove fire many times a second: an input only records its
    // time, and the countdown already running checks it when it comes due.
    it('arms no timer per input during a burst of scrolling and typing', () => {
      setTheme({ assets: idleAssets })
      render(<ThemeExperienceLayer />)
      const setTimeoutSpy = vi.spyOn(window, 'setTimeout')
      spies.push(setTimeoutSpy)
      act(() => {
        for (let i = 0; i < 25; i++) {
          window.dispatchEvent(new WheelEvent('wheel', { deltaY: 4 }))
          window.dispatchEvent(new KeyboardEvent('keydown', { key: 'j' }))
        }
      })
      expect(setTimeoutSpy).not.toHaveBeenCalled()
    })
  })

  // ── §4.3 theme:state downlink ──
  it('posts theme:state to each theme iframe and re-posts when the mute toggles', async () => {
    localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
    setTheme()
    const { container } = render(<ThemeExperienceLayer />)
    const fs = frames(container)
    expect(fs.length).toBeGreaterThan(0)
    // Give each frame a stub contentWindow so the router/downlink can post to it.
    const spies = fs.map((f) => {
      const spy = vi.fn()
      Object.defineProperty(f, 'contentWindow', { configurable: true, value: { postMessage: spy } })
      return spy
    })
    // Toggling mute changes postThemeState identity → the downlink effect re-runs
    // and posts the fresh {type, mode, muted, reducedMotion} to every theme frame.
    await userEvent.click(screen.getByRole('button', { name: /mute theme sounds/i }))
    for (const spy of spies) {
      expect(spy).toHaveBeenCalledWith(
        expect.objectContaining({ type: 'theme:state', mode: 'dark', muted: true, reducedMotion: false }),
        '*',
      )
    }
  })

  // ── §3.3/§4.3 audio trigger engine ──
  it('plays a manifest audio trigger at its volume, stops it after maxDuration, ignores unknown triggers, and still plays legacy names', () => {
    vi.useFakeTimers()
    const origAudio = (globalThis as unknown as { Audio: unknown }).Audio
    class FakeAudio {
      src: string
      loop = false
      volume = 1
      ended = false
      play = vi.fn(() => Promise.resolve())
      pause = vi.fn()
      addEventListener = vi.fn()
      constructor(src: string) {
        this.src = src
        instances.push(this)
      }
    }
    const instances: FakeAudio[] = []
    ;(globalThis as unknown as { Audio: unknown }).Audio = FakeAudio
    try {
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
      setTheme({
        assets: l2Assets({
          overlays: [],
          audio: {
            triggers: { notification: { src: 'notify.mp3', volume: 0.5, maxDuration: 3 } },
            ambient: null,
          },
        }),
      })
      const { container } = render(<ThemeExperienceLayer />)
      const frame = frames(container)[0]
      const win = {} as unknown as Window
      Object.defineProperty(frame, 'contentWindow', { configurable: true, value: win })
      const send = (data: unknown) =>
        act(() => {
          window.dispatchEvent(new MessageEvent('message', { data, source: win }))
        })
      // No `activate`/ambient in the manifest → nothing plays on mount.
      expect(instances).toHaveLength(0)
      // Unknown trigger → silent (no Audio created).
      send({ type: 'theme:sound', trigger: 'does-not-exist' })
      expect(instances).toHaveLength(0)
      // Declared trigger → plays the manifest src at its declared volume.
      send({ type: 'theme:sound', trigger: 'notification' })
      expect(instances).toHaveLength(1)
      expect(instances[0].src).toContain('/api/theme/bikini-bottom/assets/notify.mp3')
      expect(instances[0].volume).toBe(0.5)
      expect(instances[0].play).toHaveBeenCalled()
      // Stops (pause + src cleared) once maxDuration (3s) elapses.
      act(() => {
        vi.advanceTimersByTime(3000)
      })
      expect(instances[0].pause).toHaveBeenCalled()
      expect(instances[0].src).toBe('')
      // Legacy bare `name` filename still plays (backward-compat).
      send({ type: 'theme:sound', name: 'chime.wav' })
      expect(instances).toHaveLength(2)
      expect(instances[1].src).toContain('/audio/chime.wav')
    } finally {
      ;(globalThis as unknown as { Audio: unknown }).Audio = origAudio
      vi.useRealTimers()
    }
  })

  const silentSoundCards: Array<[string, Record<string, unknown>]> = [
    ['at notification volume 0', { volume: 0 }],
    ['while notification sound is switched off', { enabled: false }],
    ['while a timed mute runs', { mutedUntil: Number.MAX_SAFE_INTEGER }],
    ['outside the sound hours', { schedule: { on: true, days: [null, null, null, null, null, null, null] } }],
  ]
  it.each(silentSoundCards)('plays no frame-requested sound %s, and plays it again once sound is back', (_, silent) => {
    const origAudio = (globalThis as unknown as { Audio: unknown }).Audio
    const srcs: string[] = []
    class FakeAudio {
      src: string
      loop = false
      volume = 1
      play = vi.fn(() => Promise.resolve())
      pause = vi.fn()
      addEventListener = vi.fn()
      constructor(src: string) {
        this.src = src
        srcs.push(src)
      }
    }
    ;(globalThis as unknown as { Audio: unknown }).Audio = FakeAudio
    try {
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
      localStorage.setItem('mc-notification-sound', JSON.stringify(silent))
      setTheme({
        assets: l2Assets({
          overlays: [],
          audio: { triggers: { notification: { src: 'notify.mp3', volume: 0.5 } }, ambient: null },
        }),
      })
      const { container } = render(<ThemeExperienceLayer />)
      const frame = frames(container)[0]
      const win = {} as unknown as Window
      Object.defineProperty(frame, 'contentWindow', { configurable: true, value: win })
      const send = (data: unknown) =>
        act(() => {
          window.dispatchEvent(new MessageEvent('message', { data, source: win }))
        })
      send({ type: 'theme:sound', trigger: 'notification' })
      send({ type: 'theme:sound', name: 'chime.wav' })
      expect(srcs).toHaveLength(0)
      localStorage.setItem('mc-notification-sound', JSON.stringify({ volume: 0.35 }))
      send({ type: 'theme:sound', trigger: 'notification' })
      send({ type: 'theme:sound', name: 'chime.wav' })
      expect(srcs).toHaveLength(2)
      expect(srcs[0]).toContain('/assets/notify.mp3')
      expect(srcs[1]).toContain('/audio/chime.wav')
    } finally {
      ;(globalThis as unknown as { Audio: unknown }).Audio = origAudio
    }
  })

  // ── M2: activation effects must NOT re-fire on a theme-list rebuild ──
  // Installing/creating/deleting any theme rebuilds customThemeDataMap, handing
  // back a fresh `active`/`assets` object with identical content. That must not
  // replay the activate cue or stack a duplicate ambient loop.
  it('does not replay activate / duplicate the ambient loop when the theme list rebuilds with identical content', () => {
    const origAudio = (globalThis as unknown as { Audio: unknown }).Audio
    class FakeAudio {
      src: string
      loop = false
      volume = 1
      ended = false
      play = vi.fn(() => Promise.resolve())
      pause = vi.fn()
      addEventListener = vi.fn()
      constructor(src: string) {
        this.src = src
        instances.push(this)
      }
    }
    const instances: FakeAudio[] = []
    ;(globalThis as unknown as { Audio: unknown }).Audio = FakeAudio
    try {
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'consented-v2')
      const audioAssets = l2Assets({
        overlays: [],
        audio: {
          triggers: { activate: { src: 'act.mp3', volume: 1, maxDuration: 2 } },
          ambient: { src: 'amb.mp3', volume: 0.3, loop: true },
        },
      })
      setTheme({ assets: audioAssets })
      const { rerender } = render(<ThemeExperienceLayer />)
      // On activation: the activate cue + the ambient bed are constructed once.
      expect(instances).toHaveLength(2)
      const activateCount = () => instances.filter((a) => a.src.includes('act.mp3')).length
      const ambientCount = () => instances.filter((a) => a.src.includes('amb.mp3')).length
      expect(activateCount()).toBe(1)
      expect(ambientCount()).toBe(1)
      // Simulate a theme-list rebuild: a BRAND-NEW map + theme object whose
      // `assets` is a fresh object graph with byte-identical content.
      setTheme({ assets: JSON.parse(JSON.stringify(audioAssets)) })
      act(() => {
        rerender(<ThemeExperienceLayer />)
      })
      // No second Audio was constructed; activate not replayed, no extra loop.
      expect(instances).toHaveLength(2)
      expect(activateCount()).toBe(1)
      expect(ambientCount()).toBe(1)
    } finally {
      ;(globalThis as unknown as { Audio: unknown }).Audio = origAudio
    }
  })

  it('still tears down old audio and plays the new theme activate on a real slug change', () => {
    const origAudio = (globalThis as unknown as { Audio: unknown }).Audio
    class FakeAudio {
      src: string
      loop = false
      volume = 1
      ended = false
      play = vi.fn(() => Promise.resolve())
      pause = vi.fn()
      addEventListener = vi.fn()
      constructor(src: string) {
        this.src = src
        instances.push(this)
      }
    }
    const instances: FakeAudio[] = []
    ;(globalThis as unknown as { Audio: unknown }).Audio = FakeAudio
    try {
      localStorage.setItem('mc-theme-consent-alpha-town', 'consented-v2')
      localStorage.setItem('mc-theme-consent-beta-town', 'consented-v2')
      const entry = (slug: string, actSrc: string) => ({
        slug,
        name: slug,
        emoji: '🎨',
        level: 2,
        assets: l2Assets({
          overlays: [],
          audio: { triggers: { activate: { src: actSrc, volume: 1, maxDuration: 2 } }, ambient: null },
        }),
      })
      const mapA = new Map<string, unknown>([['alpha-town', entry('alpha-town', 'actA.mp3')]])
      mockTheme = {
        theme: 'dark',
        colorTheme: 'custom-alpha-town',
        paintedTheme: 'custom-alpha-town',
        customThemeDataMap: mapA,
        setColorTheme,
      }
      const { rerender } = render(<ThemeExperienceLayer />)
      // Theme A activated → its activate cue plays.
      const aInstance = instances.find((a) => a.src.includes('actA.mp3'))
      expect(aInstance).toBeTruthy()
      // Real slug change → new map + theme B.
      const mapB = new Map<string, unknown>([['beta-town', entry('beta-town', 'actB.mp3')]])
      mockTheme = {
        theme: 'dark',
        colorTheme: 'custom-beta-town',
        paintedTheme: 'custom-beta-town',
        customThemeDataMap: mapB,
        setColorTheme,
      }
      act(() => {
        rerender(<ThemeExperienceLayer />)
      })
      // A's audio was stopped …
      expect(aInstance!.pause).toHaveBeenCalled()
      // … and B's activate cue now plays.
      expect(instances.some((a) => a.src.includes('actB.mp3'))).toBe(true)
    } finally {
      ;(globalThis as unknown as { Audio: unknown }).Audio = origAudio
    }
  })

  it.each(silentSoundCards)('plays no activate, deactivate or ambient sound %s, and plays them once sound is back', (_, silent) => {
    const origAudio = (globalThis as unknown as { Audio: unknown }).Audio
    class FakeAudio {
      src: string
      loop = false
      volume = 1
      ended = false
      play = vi.fn(() => Promise.resolve())
      pause = vi.fn()
      addEventListener = vi.fn()
      constructor(src: string) {
        this.src = src
        instances.push(this)
      }
    }
    const instances: FakeAudio[] = []
    ;(globalThis as unknown as { Audio: unknown }).Audio = FakeAudio
    try {
      localStorage.setItem('mc-theme-consent-alpha-town', 'consented-v2')
      localStorage.setItem('mc-theme-consent-beta-town', 'consented-v2')
      const entry = (slug: string, prefix: string) => ({
        slug,
        name: slug,
        emoji: '🎨',
        level: 2,
        assets: l2Assets({
          overlays: [],
          audio: {
            triggers: {
              activate: { src: `${prefix}-act.mp3`, volume: 1, maxDuration: 2 },
              deactivate: { src: `${prefix}-deact.mp3`, volume: 1, maxDuration: 2 },
            },
            ambient: { src: `${prefix}-amb.mp3`, volume: 0.3, loop: true },
          },
        }),
      })
      const showTheme = (slug: string, prefix: string) => {
        mockTheme = {
          theme: 'dark',
          colorTheme: `custom-${slug}`,
          paintedTheme: `custom-${slug}`,
          customThemeDataMap: new Map<string, unknown>([[slug, entry(slug, prefix)]]),
          setColorTheme,
        }
      }
      localStorage.setItem('mc-notification-sound', JSON.stringify(silent))
      showTheme('alpha-town', 'a')
      const { rerender } = render(<ThemeExperienceLayer />)
      showTheme('beta-town', 'b')
      act(() => {
        rerender(<ThemeExperienceLayer />)
      })
      // Activating A, leaving it and activating B made no sound at all.
      expect(instances).toHaveLength(0)
      // With sound back on, leaving B and activating A play all three sounds.
      localStorage.setItem('mc-notification-sound', JSON.stringify({ volume: 0.35 }))
      showTheme('alpha-town', 'a')
      act(() => {
        rerender(<ThemeExperienceLayer />)
      })
      expect(instances.map((a) => a.src.split('/').pop()).sort()).toEqual(['a-act.mp3', 'a-amb.mp3', 'b-deact.mp3'])
    } finally {
      ;(globalThis as unknown as { Audio: unknown }).Audio = origAudio
    }
  })

  // ── §8.2 persona-content-bound consent ──
  // Consent is bound to the persona's sha256 so a changed persona.md re-prompts,
  // legacy '1' grants are rejected, and the modal shows exactly what gets injected.
  describe('persona-bound consent', () => {
    const persona = (sha256: string, text = 'You are Karen, a sardonic computer.') => ({
      sha256,
      chars: text.length,
      text,
    })

    it('treats a legacy "1" grant as NOT consented and re-prompts', () => {
      localStorage.setItem('mc-theme-consent-bikini-bottom', '1')
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-abc') }) })
      const { container } = render(<ThemeExperienceLayer />)
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      expect(frames(container)).toHaveLength(0)
    })

    it('honours a stored grant whose hash matches the current persona', () => {
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'sha-abc')
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-abc') }) })
      const { container } = render(<ThemeExperienceLayer />)
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(frames(container).length).toBeGreaterThan(0)
    })

    it('re-prompts when the stored hash no longer matches (persona changed)', () => {
      // Grant recorded for an OLD persona hash; pack now ships a new one.
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'sha-OLD')
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-NEW') }) })
      const { container } = render(<ThemeExperienceLayer />)
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      expect(frames(container)).toHaveLength(0)
    })

    it('REVOKES the stale grant from localStorage when the persona sha256 changes (before the user answers)', () => {
      // A live grant for the OLD persona is present; the pack now ships a new sha.
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'sha-OLD')
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-NEW') }) })
      const { container } = render(<ThemeExperienceLayer />)
      // Revoke-on-mismatch: the stale grant is deleted on mount, so it can't be
      // transmitted on the wire in the window before the re-prompt is answered.
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBeNull()
      // …and the re-prompt is shown, nothing L2 mounted.
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      expect(frames(container)).toHaveLength(0)
    })

    it('REVOKES a legacy "1" grant from localStorage on mount (still re-prompts)', () => {
      localStorage.setItem('mc-theme-consent-bikini-bottom', '1')
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-abc') }) })
      const { container } = render(<ThemeExperienceLayer />)
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBeNull()
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      expect(frames(container)).toHaveLength(0)
    })

    it('re-prompts after a re-install swaps the persona under a live grant', () => {
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-v1') }) })
      const { container, rerender } = render(<ThemeExperienceLayer />)
      // User consents to v1 → experience mounts, grant stored as the v1 hash.
      act(() => {
        screen.getByRole('button', { name: 'Save' }).click()
      })
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBe('sha-v1')
      expect(frames(container).length).toBeGreaterThan(0)
      // Re-install swaps persona.md → new hash → the old grant no longer applies.
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-v2', 'You are Karen v2.') }) })
      act(() => {
        rerender(<ThemeExperienceLayer />)
      })
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBeNull()
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      expect(frames(container)).toHaveLength(0)
      // Only the persona is asked again; sounds and overlays keep their answer.
      expect(screen.getAllByRole('checkbox')).toHaveLength(1)
      expect(screen.getByRole('checkbox', { name: /^Persona$/ })).toBeChecked()
      expect(screen.getByTestId('consent-persona-text').textContent).toBe('You are Karen v2.')
      act(() => {
        screen.getByRole('button', { name: 'Save' }).click()
      })
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBe('sha-v2')
      expect(JSON.parse(localStorage.getItem('mc-theme-experience-bikini-bottom') as string)).toEqual({
        sounds: true, overlays: true, persona: true,
      })
      expect(frames(container).length).toBeGreaterThan(0)
    })

    it('unchecking the persona when it is asked again keeps sounds and overlays on', async () => {
      localStorage.setItem('mc-theme-experience-bikini-bottom', JSON.stringify({ sounds: true, overlays: true, persona: true }))
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'sha-OLD')
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-NEW') }) })
      const { container } = render(<ThemeExperienceLayer />)
      await userEvent.click(screen.getByRole('checkbox', { name: /^Persona$/ }))
      await userEvent.click(screen.getByRole('button', { name: 'Save' }))
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBeNull()
      expect(JSON.parse(localStorage.getItem('mc-theme-experience-bikini-bottom') as string)).toEqual({
        sounds: true, overlays: true, persona: false,
      })
      expect(frames(container)).toHaveLength(2)
    })

    it.each(['button', 'Escape'])('"Keep persona off" via %s on a persona-only ask turns only the persona off', async (answer) => {
      // Persona turned on in Settings: wanted, no grant yet.
      localStorage.setItem(RECORD_KEY, JSON.stringify({ sounds: true, overlays: false, persona: true }))
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-abc') }) })
      const { container } = render(<ThemeExperienceLayer />)
      expect(screen.getByRole('checkbox', { name: /^Persona$/ })).toBeInTheDocument()
      expect(screen.queryByRole('checkbox', { name: /^Sounds$/ })).not.toBeInTheDocument()
      // The decline button names what it does here: the colors are not all that is kept.
      expect(screen.queryByRole('button', { name: /keep colors only/i })).not.toBeInTheDocument()
      if (answer === 'button') {
        await userEvent.click(screen.getByRole('button', { name: 'Keep persona off' }))
      } else {
        await userEvent.keyboard('{Escape}')
      }
      expect(record()).toEqual({ sounds: true, overlays: false, persona: false })
      expect(localStorage.getItem(GRANT_KEY)).toBeNull()
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(muteButton()).toBeInTheDocument()
      expect(frames(container)).toHaveLength(0)
    })

    it('a Save that storage refuses keeps the dialog open and shows an error', async () => {
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-abc') }) })
      const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new DOMException('full', 'QuotaExceededError')
      })
      try {
        const { container } = render(<ThemeExperienceLayer />)
        expect(screen.queryByText("Couldn't save. Browser storage is full or turned off.")).not.toBeInTheDocument()
        await userEvent.click(screen.getByRole('button', { name: 'Save' }))
        expect(screen.getByRole('dialog')).toBeInTheDocument()
        expect(screen.getByText("Couldn't save. Browser storage is full or turned off.")).toBeInTheDocument()
        expect(screen.getByRole('checkbox', { name: /^Persona$/ })).toBeInTheDocument()
        expect(localStorage.getItem(GRANT_KEY)).toBeNull()
        // The grant is missing, so the dialog asks about the persona alone.
        expect(screen.getAllByRole('checkbox')).toHaveLength(1)
        // Nothing of the experience runs while the dialog is open.
        expect(frames(container)).toHaveLength(0)
        expect(muteButton()).not.toBeInTheDocument()
        // Keeping the persona off closes it; the parts kept for this tab apply.
        await userEvent.click(screen.getByRole('button', { name: /keep persona off/i }))
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
        expect(frames(container).length).toBeGreaterThan(0)
        expect(localStorage.getItem(GRANT_KEY)).toBeNull()
      } finally {
        setItem.mockRestore()
        saveExperienceChoice('bikini-bottom', {}, null)
      }
    })

    it('a Save that storage refuses with the persona unchecked closes the dialog and applies the parts', async () => {
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-abc') }) })
      const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new DOMException('full', 'QuotaExceededError')
      })
      try {
        const { container } = render(<ThemeExperienceLayer />)
        await userEvent.click(screen.getByRole('checkbox', { name: /^Persona$/ }))
        await userEvent.click(screen.getByRole('button', { name: 'Save' }))
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
        expect(frames(container).length).toBeGreaterThan(0)
        expect(localStorage.getItem(GRANT_KEY)).toBeNull()
      } finally {
        setItem.mockRestore()
        saveExperienceChoice('bikini-bottom', {}, null)
      }
    })

    it('renders the persona text verbatim in the consent modal', () => {
      const text = 'You are Karen. You disdain krabby patties.'
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-abc', text) }) })
      render(<ThemeExperienceLayer />)
      const pre = screen.getByTestId('consent-persona-text')
      expect(pre).toBeInTheDocument()
      expect(pre.textContent).toContain(text)
    })

    it('persists the persona sha256 (not "1") when consent is granted', async () => {
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-xyz') }) })
      render(<ThemeExperienceLayer />)
      await userEvent.click(screen.getByRole('button', { name: 'Save' }))
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBe('sha-xyz')
    })

    it('does NOT revoke a valid grant on a render-cache Level-1 seed, then honours it once the L2 detail arrives', () => {
      // Cold load: the render cache seeds the Level-1 projection of an L2 pack
      // (level capped to 1, personaInfo stripped) before the server detail
      // arrives. A valid grant for the pack's persona is stored.
      localStorage.setItem('mc-theme-consent-bikini-bottom', 'sha-abc')
      setTheme({ level: 1, assets: { branding: { botName: 'Bubbles' } } })
      const { container, rerender } = render(<ThemeExperienceLayer />)
      // The seed has no consent to read or revoke: grant intact, no re-prompt.
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBe('sha-abc')
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(frames(container)).toHaveLength(0)
      // Server detail lands: full L2 entry with the matching persona sha256.
      setTheme({ assets: l2Assets({ personaInfo: persona('sha-abc') }) })
      act(() => {
        rerender(<ThemeExperienceLayer />)
      })
      expect(localStorage.getItem('mc-theme-consent-bikini-bottom')).toBe('sha-abc')
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(frames(container).length).toBeGreaterThan(0)
    })
  })
})
