/**
 * Settings panels: a Retry drawn beside a load-failure notice hides with that
 * notice while the gateway is offline and the offline band is on the page
 * (#48925).
 *
 * Every `ErrorNotice` draws nothing during an outage the band reports. A Retry
 * the panel draws NEXT TO its notice is wrapped in `<OnlineOnly message=...>`
 * so it does not stay on screen alone. Each row renders the real panel in the
 * error state that shows one notice and its Retry, checks both are there while
 * online, then takes the gateway offline and checks both are gone.
 *
 * Only a failure a gateway call produced hides, so each such row's read rejects
 * the way api/client.ts rejects: journaled as `api`, its report pinned. The
 * external-terminal probe runs in the desktop shell, not the gateway: its notice
 * and Retry stay while offline.
 *
 * One file mounts four panels, so it carries one `api` mock (the shape
 * ChatPanel's and ComputerUsePanel's own specs use) and the module doubles the
 * DisplayPanel specs use; each row seeds only the reads its panel makes.
 */

// SettingsSelect wraps Radix Select; the repo's double keeps every picker in
// these panels free of Radix's deferred open/close work.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

const { apiMock, themeState, brandingEnv } = vi.hoisted(() => ({
  apiMock: {
    // ChatPanel
    dashboardConfig: vi.fn(),
    updateDashboardConfig: vi.fn(),
    kirocrewConfig: vi.fn(),
    kirocrewAgents: vi.fn(),
    agentResolvedModel: vi.fn(),
    patchConfig: vi.fn(),
    models: vi.fn(),
    titlePrompt: vi.fn(),
    voiceConfig: vi.fn(),
    sttConfig: vi.fn(),
    updateVoiceConfig: vi.fn(),
    updateSttConfig: vi.fn(),
    tipsStatus: vi.fn(),
    tipsFeedback: vi.fn(),
    featureVideoStatus: vi.fn(),
    featureVideoFetchAll: vi.fn(),
    optimizerInstructions: vi.fn(),
    // ComputerUsePanel
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
    // DisplayPanel
    installTheme: vi.fn(),
    installThemeZip: vi.fn(),
    // VoicePanel
    voiceVoices: vi.fn(),
    voiceSystemVoices: vi.fn(),
  },
  // What DisplayPanel's theme provider reports about the installed-theme catalog.
  themeState: { customThemesLoaded: false, customThemesLoadError: null as Error | null },
  brandingEnv: { directLocal: true },
}))

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  api: apiMock,
}))

vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({ botName: 'Test', avatar: '', directLocal: brandingEnv.directLocal }),
}))

vi.mock('../hooks/ZoomProvider', () => ({
  useZoomCtx: () => ({
    zoom: 100,
    zoomSupported: true,
    zoomIn: vi.fn(),
    zoomOut: vi.fn(),
    reset: vi.fn(),
    family: 'sans',
    setFontFamily: vi.fn(),
    cycleFamily: vi.fn(),
  }),
}))

vi.mock('../hooks/useTheme', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/useTheme')>()),
  useTheme: () => ({
    preference: 'dark',
    setTheme: vi.fn(),
    colorTheme: 'default',
    setColorTheme: vi.fn(),
    allThemes: [{ value: 'default', label: 'Default', custom: false }],
    theme: 'dark',
    themeVersion: 0,
    themeSwitching: false,
    addCustomTheme: vi.fn(),
    deleteCustomTheme: vi.fn(),
    loadCustomThemes: vi.fn(() => Promise.resolve()),
    customThemesLoaded: themeState.customThemesLoaded,
    customThemesLoadError: themeState.customThemesLoadError,
    customThemeDataMap: {},
  }),
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
}))

vi.mock('../hooks/useUIMode', () => ({
  useUIMode: () => ({ uiMode: 'chat', setUIMode: vi.fn(), toggleUIMode: vi.fn() }),
  UIModeProvider: ({ children }: { children: React.ReactNode }) => children,
}))

vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({
    paletteColors: ['#ff0000', '#00ff00', '#0000ff'],
    colorMode: 'tint' as const,
    paletteName: 'trailhead',
    intensity: 'clear',
    boost: { activePct: [60, 60, 60], idlePct: [30, 30, 30] },
  }),
}))

vi.mock('../pages/settings/SttSettings', () => ({
  default: () => <div data-testid="stt-settings-stub" />,
}))

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, screen, waitFor } from '@testing-library/react'
import type React from 'react'
import { renderWithProviders } from './helpers'
import { setupDoc } from './computerUseSetupFixtures'
import { i18nT } from '../i18n/t'
import { ApiError } from '../api/apiError'
import type { ComputerUseConfigData } from '../api/client'
import { markModelsAuthRequired, markModelsDegraded } from '../providers/modelListHealth'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'
import { ChatPanel } from '../pages/settings/ChatPanel'
import { ComputerUsePanel } from '../pages/settings/ComputerUsePanel'
import { DisplayPanel } from '../pages/settings/DisplayPanel'
import { VoicePanel } from '../pages/settings/VoicePanel'

/** Bound for every wait here: chained reads (config, then a panel's own list)
 *  can outlast the 1 s default on a loaded coverage worker. */
const WAIT = { timeout: 5000 }

const BASE_DASH = {
  restore_sessions: false,
  restore_window_minutes: 30,
  merge_queued_messages: false,
  default_memory_mode: 'persistent' as const,
  widget_density: 'more' as const,
  verbosity: 'default' as const,
  quick_send: false,
  session_grid: false,
  tail_fork_enabled: false,
  fork_inherits_pin: true,
  link_previews: false,
  mcp_app_panel: false,
  folder_suggestions_enabled: true,
}

const BASE_MC = {
  session: { autocompact_pct: 90 },
  agent: {
    model: 'auto',
    reasoning_effort: '',
    completion_keep: 'head',
    completion_keep_chars: 3000,
    soft_stop_budget_secs: 10,
  },
  dashboard: { user_role: '', user_role_other: '', user_technical_level: '', prevent_sleep: false, terminal: {} },
  knowledge: { embed_rate_limit: 120 },
}

function cuSnapshot(overrides: Partial<ComputerUseConfigData> = {}): ComputerUseConfigData {
  return {
    enabled: false,
    supported: true,
    platform: 'macos',
    reason: '',
    max_tree_nodes: 1200,
    max_tree_depth: 64,
    text_limit: 500,
    attach_screenshot: true,
    screenshot_max_px: 1280,
    screenshot_jpeg_quality: 55,
    allowed_apps: [],
    extra_denied_apps: [],
    permissions: { accessibility: 'granted', screen_recording: 'granted', responsible_hint: '' },
    limits: { max_tree_nodes: [1, 5000], screenshot_max_px: [320, 4096] },
    ...overrides,
  }
}

const VOICE_CONFIG = {
  enabled: false,
  provider: 'system',
  voice: 'Ruth',
  engine: 'generative',
  rate: '100%',
  autoSpeak: false,
  aws_profile: '',
  region: '',
  system_voice: '',
}

/** A failed read as api/client.ts hands it back: journaled as a gateway (`api`) failure, report pinned. */
function gatewayError<E extends Error>(error: E, endpoint: string, status = 500): E {
  return attachReport(error, recordError({ source: 'api', message: error.message, status, endpoint }))
}

/** Every read the four panels make answers healthy; a row then fails one. */
function seedHealthy() {
  for (const fn of Object.values(apiMock)) fn.mockReset()
  apiMock.dashboardConfig.mockResolvedValue({ ...BASE_DASH })
  apiMock.updateDashboardConfig.mockResolvedValue({})
  apiMock.kirocrewConfig.mockResolvedValue(structuredClone(BASE_MC))
  apiMock.kirocrewAgents.mockResolvedValue({ agents: [], default_agent: 'default' })
  apiMock.agentResolvedModel.mockResolvedValue({ model: '', pinned: false })
  apiMock.patchConfig.mockResolvedValue({})
  apiMock.models.mockResolvedValue([{ model_name: 'auto', description: 'Default' }])
  apiMock.titlePrompt.mockResolvedValue({ default_instructions: 'Short title.', max_chars: 1000, prompts: [] })
  apiMock.voiceConfig.mockResolvedValue({ ...VOICE_CONFIG })
  apiMock.sttConfig.mockResolvedValue({ enabled: false, provider: '', model: '', available: false, streaming: false, transcribe_region: '', transcribe_profile: '', language_code: 'en-US', models: {}, language_codes: [] })
  apiMock.updateVoiceConfig.mockResolvedValue({ ...VOICE_CONFIG })
  apiMock.updateSttConfig.mockResolvedValue({})
  apiMock.tipsStatus.mockResolvedValue({ enabled_config: true, opted_out: false })
  apiMock.tipsFeedback.mockResolvedValue({ ok: true })
  apiMock.featureVideoStatus.mockResolvedValue({ enabled: true, download_enabled: false, release: 'r1', cached: 0, total: 0, downloading: null })
  apiMock.featureVideoFetchAll.mockResolvedValue({ ok: true })
  apiMock.optimizerInstructions.mockResolvedValue({ framing: 'Fixed framing.\n\n', default_instructions: '## Rules', max_chars: 4000 })
  apiMock.getComputerUseConfig.mockResolvedValue(cuSnapshot())
  apiMock.saveComputerUseConfig.mockResolvedValue(cuSnapshot())
  apiMock.getComputerUseSetup.mockResolvedValue(setupDoc('disabled'))
  apiMock.runComputerUseSetupAction.mockResolvedValue(setupDoc('disabled'))
  apiMock.installTheme.mockResolvedValue({ ok: true })
  apiMock.installThemeZip.mockResolvedValue({ ok: true })
  apiMock.voiceVoices.mockResolvedValue({ voices: [] })
  apiMock.voiceSystemVoices.mockResolvedValue({ available: true, voices: [{ id: 'Alex', name: 'Alex', language: 'en-US' }] })
}

/** One wrapped site: render its panel in the error state, and name what it shows. */
interface Site {
  /** file:line of the wrapped Retry, under website/src. */
  site: string
  /** What the row shows; the test title. */
  name: string
  /** Render the panel and wait until the notice and its Retry are on screen. */
  arrange: () => Promise<void>
  /** The notice's lead text. */
  notice: () => string
  /** The Retry beside it, or null once gone. */
  retry: () => HTMLElement | null
  /** Other controls inside the same wrapper (kiro-cli sign-in). */
  alsoHidden?: () => HTMLElement | null
  /** Set when the failure never went to the gateway: notice and Retry stay offline. */
  local?: boolean
}

const byName = (name: string) => () => screen.queryByRole('button', { name })
const retryLabel = () => i18nT('pages.settings.chatPanel.retry')

const SITES: Site[] = [
  {
    site: 'pages/settings/ChatPanel.tsx:440',
    name: 'Chat: dashboard config load failure',
    arrange: async () => {
      apiMock.dashboardConfig.mockRejectedValue(gatewayError(new Error('boom'), '/api/dashboard/config'))
      renderWithProviders(<ChatPanel />, { route: '/settings?tab=chat&sub=transcript' })
      await screen.findByText(i18nT('pages.settings.chatPanel.failed_to_load_dashboard_config'), undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.chatPanel.failed_to_load_dashboard_config'),
    retry: () => screen.queryByRole('button', { name: retryLabel() }),
  },
  {
    site: 'pages/settings/ChatPanel.tsx:462',
    name: 'Chat: config load failure',
    arrange: async () => {
      apiMock.kirocrewConfig.mockRejectedValue(gatewayError(new Error('boom'), '/api/kirocrew/config'))
      renderWithProviders(<ChatPanel />, { route: '/settings?tab=chat&sub=transcript' })
      await screen.findByText(i18nT('pages.settings.chatPanel.failed_to_load_config'), undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.chatPanel.failed_to_load_config'),
    retry: () => screen.queryByRole('button', { name: retryLabel() }),
  },
  {
    site: 'pages/settings/ChatPanel.tsx:492',
    name: 'Chat: model list needs a kiro-cli sign-in',
    arrange: async () => {
      // /api/models answers 503 with the sign-in code: the banner offers the
      // kiro-cli sign-in (copy form, the terminal is off) beside its Retry.
      apiMock.models.mockRejectedValue(gatewayError(new ApiError(
        503,
        'model list unavailable',
        JSON.stringify({ error: 'kiro-cli login', code: 'kiro_prerequisite_required' }),
      ), '/api/models', 503))
      renderWithProviders(<ChatPanel />, { route: '/settings?tab=chat&sub=transcript' })
      await screen.findByText(i18nT('pages.settings.chatPanel.failed_to_load_config_kiro_signed_out_copy'), undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.chatPanel.failed_to_load_config_kiro_signed_out_copy'),
    retry: () => screen.queryByRole('button', { name: retryLabel() }),
    alsoHidden: byName(i18nT('components.kiroCliSignInInTerminal.copy_sign_in')),
  },
  {
    site: 'pages/settings/ComputerUsePanel.tsx:122',
    name: 'Computer Use: setup read failed on an unsupported Mac',
    arrange: async () => {
      apiMock.getComputerUseConfig.mockResolvedValue(
        cuSnapshot({ supported: false, platform: 'macos', reason: 'the open-source desktop driver is not offered on macOS yet' }),
      )
      apiMock.getComputerUseSetup.mockRejectedValue(gatewayError(new Error('connection reset'), '/api/computer-use/setup'))
      renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
      await screen.findByTestId('cu-mac-recovery-error', undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.computerUseSetup.status_load_error'),
    retry: byName(i18nT('pages.settings.computerUseSetup.check_again')),
  },
  {
    site: 'pages/settings/ComputerUsePanel.tsx:275',
    name: 'Computer Use: first config read failed',
    arrange: async () => {
      apiMock.getComputerUseConfig.mockRejectedValue(gatewayError(new Error('gateway down'), '/api/computer-use/config'))
      renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
      await screen.findByText(i18nT('pages.settings.computerUsePanel.could_not_load_computer_use_settings'), undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.computerUsePanel.could_not_load_computer_use_settings'),
    retry: byName(i18nT('pages.settings.computerUsePanel.retry')),
  },
  {
    site: 'pages/settings/ComputerUsePanel.tsx:303',
    name: 'Computer Use: a re-read failed while the last answer is shown',
    arrange: async () => {
      const unsupported = cuSnapshot({ supported: false, platform: 'windows', reason: 'the Windows UI Automation driver could not be loaded on this host' })
      apiMock.getComputerUseConfig.mockResolvedValue(unsupported)
      const { queryClient } = renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
      await screen.findByText(/could not be loaded on this host/i, undefined, WAIT)
      apiMock.getComputerUseConfig.mockRejectedValue(gatewayError(new Error('gateway restarting'), '/api/computer-use/config'))
      void queryClient.invalidateQueries({ queryKey: ['computer-use-config'] })
      await screen.findByTestId('cu-reread-error', undefined, WAIT)
    },
    notice: () => i18nT('pages.sessionsTab.could_not_refresh'),
    retry: byName(i18nT('pages.settings.computerUsePanel.retry')),
  },
  {
    site: 'pages/settings/DisplayPanel.tsx:834',
    name: 'Display: installed-theme list refresh failed',
    arrange: async () => {
      themeState.customThemesLoaded = true
      themeState.customThemesLoadError = gatewayError(new Error('catalog unreachable'), '/api/themes')
      renderWithProviders(<DisplayPanel />, { route: '/settings?tab=display&sub=appearance' })
      await screen.findByText(i18nT('pages.settings.displayPanel.installed_themes_refresh_failed'), undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.displayPanel.installed_themes_refresh_failed'),
    retry: byName(i18nT('pages.settings.displayPanel.retry_theme_list')),
  },
  {
    site: 'pages/settings/DisplayPanel.tsx:1222',
    name: 'Display: external terminal detection failed, not a gateway failure',
    local: true,
    arrange: async () => {
      const detect = vi.fn().mockRejectedValue(new Error('probe failed'))
      ;(window as { externalTerminalAPI?: unknown }).externalTerminalAPI = { detect, open: vi.fn() }
      renderWithProviders(<DisplayPanel />, { route: '/settings?tab=display&sub=terminal' })
      await screen.findByTestId('settings-external-terminal-detect-error', undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.displayPanel.terminal_external_app_detect_failed'),
    retry: byName(i18nT('pages.settings.displayPanel.terminal_external_app_detect_retry')),
  },
  {
    site: 'pages/settings/VoicePanel.tsx:201',
    name: 'Voice: voice config load failure',
    arrange: async () => {
      apiMock.voiceConfig.mockRejectedValue(gatewayError(new Error('config unavailable'), '/api/voice/config'))
      renderWithProviders(<VoicePanel />)
      await screen.findByText(i18nT('pages.settings.voicePanel.failed_to_load_voice_config'), undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.voicePanel.failed_to_load_voice_config'),
    retry: byName(i18nT('pages.settings.voicePanel.retry')),
  },
  {
    site: 'pages/settings/VoicePanel.tsx:242',
    name: "Voice: the host's voice list could not be read",
    arrange: async () => {
      apiMock.voiceSystemVoices.mockRejectedValue(gatewayError(new Error('probe failed'), '/api/voice/system-voices'))
      renderWithProviders(<VoicePanel />)
      await screen.findByText(i18nT('pages.settings.voicePanel.could_not_read_the_hosts_voice_list_only_the_operat'), undefined, WAIT)
    },
    notice: () => i18nT('pages.settings.voicePanel.could_not_read_the_hosts_voice_list_only_the_operat'),
    retry: byName(i18nT('pages.settings.voicePanel.retry')),
  },
]

describe('Settings: a Retry beside a load-failure notice goes or stays with it while offline', () => {
  let unmountBand: () => void
  beforeEach(() => {
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
    unmountBand = registerOfflineBand()
    localStorage.clear()
    seedHealthy()
    themeState.customThemesLoaded = false
    themeState.customThemesLoadError = null
    brandingEnv.directLocal = true
    delete (window as { externalTerminalAPI?: unknown }).externalTerminalAPI
    markModelsAuthRequired('acp', false)
    markModelsDegraded('acp', false)
    setTerminalEnabledFlag(false)
  })
  afterEach(() => {
    // Unmount the panel first: the band and gateway resets below notify every
    // mounted notice, and an update after the test's last act() is a warning.
    cleanup()
    unmountBand()
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
    delete (window as { externalTerminalAPI?: unknown }).externalTerminalAPI
    markModelsAuthRequired('acp', false)
    markModelsDegraded('acp', false)
  })

  it.each(SITES.map(s => [`${s.site} ${s.name}`, s] as const))('%s', async (_title, s) => {
    await s.arrange()
    // Online: the notice and its Retry (and any control in the same wrapper) show.
    await waitFor(() => expect(s.retry()).not.toBeNull(), WAIT)
    expect(screen.getByText(s.notice())).toBeInTheDocument()
    if (s.alsoHidden) expect(s.alsoHidden()).not.toBeNull()

    act(() => { setGatewayConnected(false) })

    if (s.local) {
      expect(screen.getByText(s.notice())).toBeInTheDocument()
      expect(s.retry()).not.toBeNull()
      return
    }
    expect(screen.queryByText(s.notice())).toBeNull()
    expect(s.retry()).toBeNull()
    if (s.alsoHidden) expect(s.alsoHidden()).toBeNull()
  })
})
