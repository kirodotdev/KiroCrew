import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, screen, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'

/**
 * Settings button-group labels that once lived in Display, rendered under the
 * `en-XA` pseudolocale: Mode (Display → Appearance), Interface (now Chat →
 * Transcript) and the session colors' Display Mode and Intensity (now Chat →
 * Sessions, SessionColorsSettings).
 *
 * Interface (Chat), Mode (Auto / Light / Dark) and the sidebar colors' Display Mode
 * (Solid Tint / Gradient) used to be English literals, and Intensity (Soft … Intense)
 * capitalised the stored id, so they stayed English in every language. The pseudolocale brackets and accents every catalog value: a label
 * read from the catalog renders as its `en-XA` value, a literal renders as plain
 * English. Each case asserts both halves, and pins that a click still writes the
 * wire value, not the translated label.
 */

const { patchConfigMock, kirocrewConfigMock, setThemeMock, setUIModeMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn((_path: string, _value: unknown) => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() => Promise.resolve({})),
  setThemeMock: vi.fn(),
  setUIModeMock: vi.fn(),
}))

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  }
  return {
    api: {
      kirocrewConfig: kirocrewConfigMock,
      patchConfig: patchConfigMock,
      installTheme: vi.fn(() => Promise.resolve({ ok: true })),
      // ChatPanel (the Interface case) reads these on mount; quiet defaults,
      // the same shape ChatPanel.plainDiff.test.tsx serves.
      dashboardConfig: () => Promise.resolve({
        restore_sessions: false, restore_window_minutes: 30, merge_queued_messages: false,
        widget_density: 'more', verbosity: 'default', quick_send: false, session_grid: false,
        tail_fork_enabled: false, link_previews: false,
      }),
      voiceConfig: () => Promise.resolve({ enabled: false, voice: 'Ruth', engine: 'neural', rate: '100%', autoSpeak: false, aws_profile: '', region: '' }),
      sttConfig: () => Promise.resolve({ enabled: false, provider: '', model: '', available: false, streaming: false, transcribe_region: '', transcribe_profile: '', language_code: 'en-US', models: {}, language_codes: [] }),
      models: () => Promise.resolve([{ model_name: 'auto', description: 'Default' }]),
      updateDashboardConfig: () => Promise.resolve({}),
      updateVoiceConfig: () => Promise.resolve({}),
      updateSttConfig: () => Promise.resolve({}),
      tipsStatus: () => Promise.resolve({ enabled_config: true, opted_out: false }),
      tipsFeedback: () => Promise.resolve({ ok: true }),
      featureVideoStatus: () => Promise.resolve({
        enabled: true, download_enabled: false, release: 'r1',
        cached: 0, total: 0, downloading: null,
      }),
      featureVideoFetchAll: () => Promise.resolve({ ok: true }),
    },
    ApiError,
  }
})

const zoomCtx = {
  zoom: 100,
  zoomSupported: true,
  zoomIn: vi.fn(),
  zoomOut: vi.fn(),
  reset: vi.fn(),
  family: 'sans',
  setFontFamily: vi.fn(),
  cycleFamily: vi.fn(),
}
vi.mock('../hooks/ZoomProvider', () => ({
  useZoomCtx: () => zoomCtx,
}))

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => ({
    preference: 'dark',
    setTheme: setThemeMock,
    colorTheme: 'default',
    setColorTheme: vi.fn(),
    allThemes: [{ value: 'default', label: 'Default', custom: false }],
    theme: 'dark',
    themeVersion: 0,
    themeSwitching: false,
    addCustomTheme: vi.fn(),
    deleteCustomTheme: vi.fn(),
    loadCustomThemes: vi.fn(),
  }),
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
  CUSTOM_THEMES_CHANGED_EVENT: 'custom-themes-changed',
}))

vi.mock('../hooks/useUIMode', () => ({
  useUIMode: () => ({
    uiMode: 'cli',
    setUIMode: setUIModeMock,
    toggleUIMode: vi.fn(),
  }),
  UIModeProvider: ({ children }: { children: React.ReactNode }) => children,
}))

vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({
    paletteColors: ['#ff0000', '#00ff00', '#0000ff'],
    colorMode: 'tint' as const,
    paletteName: 'trailhead',
    intensity: 'clear',
    boost: {
      activePct: [60, 60, 60],
      idlePct: [30, 30, 30],
    },
  }),
}))

import { i18next } from '../i18n/all'
import { DisplayPanel } from '../pages/settings/DisplayPanel'
import { ChatPanel } from '../pages/settings/ChatPanel'
import { SessionColorsSettings } from '../pages/settings/SessionColorsSettings'

const XA = 'en-XA'
const xa = (key: string) => i18next.getFixedT(XA)(`pages.settings.displayPanel.${key}`)
const route = (sub: string) => `/settings?tab=display&sub=${sub}`
const SESSIONS_ROUTE = '/settings?tab=chat&sub=sessions'

beforeEach(async () => {
  vi.clearAllMocks()
  await i18next.changeLanguage(XA)
})

afterEach(async () => {
  // Unmount first: a language switch re-renders every mounted `useTranslation`
  // consumer, and doing it after the test's last barrier is an act() warning.
  cleanup()
  await i18next.changeLanguage('en')
})

describe('Settings button-group labels under the pseudolocale', () => {
  it('translates the Interface option Chat and keeps writing the wire value', async () => {
    // Chat → Transcript, where the Chat / CLI switch lives now.
    renderWithProviders(<ChatPanel />, { route: '/settings?tab=chat&sub=transcript' })
    const label = xa('interface_chat')
    expect(label).toMatch(/^\[/)
    fireEvent.click(await screen.findByRole('radio', { name: label }))
    expect(setUIModeMock).toHaveBeenCalledWith('chat')
    expect(screen.queryByRole('radio', { name: 'Chat' })).not.toBeInTheDocument()
  })

  it('translates the Mode options Auto / Light / Dark / Scheduled and keeps writing the wire values', async () => {
    renderWithProviders(<DisplayPanel />, { route: route('appearance') })
    for (const [key, english, wire] of [
      ['theme_mode_auto', 'Auto', 'system'],
      ['theme_mode_light', 'Light', 'light'],
      ['theme_mode_dark', 'Dark', 'dark'],
      ['theme_mode_scheduled', 'Scheduled', 'schedule'],
    ] as const) {
      const label = xa(key)
      expect(label).toMatch(/^\[/)
      fireEvent.click(await screen.findByRole('radio', { name: label }))
      expect(setThemeMock).toHaveBeenLastCalledWith(wire)
      expect(screen.queryByRole('radio', { name: english })).not.toBeInTheDocument()
    }
  })

  it('translates the session-color Display Mode options and keeps writing the wire values', async () => {
    const { store } = renderWithProviders(<SessionColorsSettings />, { route: SESSIONS_ROUTE })
    const gradient = xa('color_mode_gradient')
    const tint = xa('color_mode_solid_tint')
    const rowFill = xa('color_mode_row_fill')
    expect(rowFill).toMatch(/^\[/)
    expect(gradient).toMatch(/^\[/)
    expect(tint).toMatch(/^\[/)
    fireEvent.click(await screen.findByRole('radio', { name: gradient }))
    expect(store.getState().dashboard.sessionColorsMode).toBe('gradient')
    fireEvent.click(screen.getByRole('radio', { name: tint }))
    expect(store.getState().dashboard.sessionColorsMode).toBe('tint')
    fireEvent.click(screen.getByRole('radio', { name: rowFill }))
    expect(store.getState().dashboard.sessionColorsMode).toBe('row-fill')
    expect(screen.queryByRole('radio', { name: 'Row Fill' })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: 'Gradient' })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: 'Solid Tint' })).not.toBeInTheDocument()
  })

  it('translates the session-color Intensity options and keeps writing the wire values', async () => {
    const { store } = renderWithProviders(<SessionColorsSettings />, { route: SESSIONS_ROUTE })
    for (const [wire, english] of [
      ['soft', 'Soft'], ['clear', 'Clear'], ['vivid', 'Vivid'], ['bold', 'Bold'], ['intense', 'Intense'],
    ] as const) {
      const label = xa(`intensity_${wire}`)
      expect(label).toMatch(/^\[/)
      fireEvent.click(await screen.findByRole('radio', { name: label }))
      expect(store.getState().dashboard.sessionColorsIntensity).toBe(wire)
      expect(screen.queryByRole('radio', { name: english })).not.toBeInTheDocument()
    }
  })
})
