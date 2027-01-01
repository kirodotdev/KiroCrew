/**
 * Coverage pass over Settings ▸ Chat (`pages/settings/ChatPanel.tsx`).
 *
 * The existing ChatPanel specs pin a handful of rows in depth (default model,
 * About You, link previews, verbosity). What they leave cold
 * is the long tail: every OTHER row's `onChange`, the per-role model/effort
 * block, the two query-failure banners with their Retry buttons, the save-error
 * banner and its dismiss, and — most importantly — the `onError` arm of each
 * mutation, which is where an optimistic write gets rolled back.
 *
 * This file drives those. It deliberately does NOT re-assert what the sibling
 * specs already own.
 */

// SettingsSelect wraps Radix Select, whose portalled listbox jsdom cannot open;
// the repo's double (also used by SettingsSelect.test.tsx) makes every picker
// here driveable as real role="option" nodes.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

// The phone-layout case flips this; every other case is a desktop window.
const layout = vi.hoisted(() => ({ phone: false }))
vi.mock('../hooks/useIsMobile', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => layout.phone,
}))

// Chat > Sessions ends with the Session colors cards, whose palette reads the
// theme (useSessionPalette). A fixed theme stands in for <ThemeProvider>, which
// would fetch and apply the user's themes through API calls this file does not mock.
vi.mock('../hooks/useTheme', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/useTheme')>(),
  useTheme: () => ({ theme: 'dark', colorTheme: 'default', themeVersion: 0 }),
}))

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import { SETTINGS_CARD_STAGGER_MS } from '../components/settings'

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
  dashboard: { user_role: '', user_role_other: '', user_technical_level: '', prevent_sleep: false },
  knowledge: { embed_rate_limit: 120 },
}

const OPTIMIZER_PROMPT = vi.hoisted(() => ({
  framing: 'Fixed framing.\n\n',
  default_instructions: '## Rules\n1. Keep the intent.',
  max_chars: 4000,
}))

const {
  dashboardConfigMock,
  updateDashboardConfigMock,
  kirocrewConfigMock,
  patchConfigMock,
  modelsMock,
  tipsStatusMock,
  tipsFeedbackMock,
  optimizerInstructionsMock,
  agentResolvedModelMock,
} = vi.hoisted(() => ({
  dashboardConfigMock: vi.fn(),
  updateDashboardConfigMock: vi.fn(() => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(),
  patchConfigMock: vi.fn(() => Promise.resolve({})),
  modelsMock: vi.fn(() =>
    Promise.resolve([
      { model_name: 'auto', description: 'Default' },
      { model_name: 'claude-opus-4.8', description: 'Opus' },
      { model_name: 'claude-haiku-4.5', description: 'Haiku' },
    ])
  ),
  tipsStatusMock: vi.fn(() => Promise.resolve({ enabled_config: true, opted_out: false })),
  tipsFeedbackMock: vi.fn(() => Promise.resolve({ ok: true })),
  optimizerInstructionsMock: vi.fn(),
  agentResolvedModelMock: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    dashboardConfig: dashboardConfigMock,
    updateDashboardConfig: updateDashboardConfigMock,
    kirocrewConfig: kirocrewConfigMock,
    kirocrewAgents: () => Promise.resolve({ agents: [], default_agent: 'default' }),
    agentResolvedModel: agentResolvedModelMock,
    patchConfig: patchConfigMock,
    models: modelsMock,
    // The Title instructions editor on the Sessions page loads the built-in prompt.
    titlePrompt: () => Promise.resolve({ default_instructions: 'Short title.', max_chars: 1000, prompts: [] }),
    voiceConfig: () => Promise.resolve({ enabled: false, voice: 'Ruth', engine: 'neural', rate: '100%', autoSpeak: false, aws_profile: '', region: '' }),
    sttConfig: () => Promise.resolve({ enabled: false, provider: '', model: '', available: false, streaming: false, transcribe_region: '', transcribe_profile: '', language_code: 'en-US', models: {}, language_codes: [] }),
    updateVoiceConfig: () => Promise.resolve({}),
    updateSttConfig: () => Promise.resolve({}),
    tipsStatus: tipsStatusMock,
    tipsFeedback: tipsFeedbackMock,
    // The panel reads the feature-video cache on mount. Downloads OFF here, so
    // the readout renders its policy line and no button -- these files measure
    // other settings, and a live control would put a stray button in their reach.
    featureVideoStatus: () => Promise.resolve({
      enabled: true, download_enabled: false, release: 'r1',
      cached: 0, total: 0, downloading: null,
    }),
    featureVideoFetchAll: () => Promise.resolve({ ok: true }),
    optimizerInstructions: optimizerInstructionsMock,
  },
}))

import { ChatPanel } from '../pages/settings/ChatPanel'
import { UIModeProvider } from '../hooks/useUIMode'
import { OPTIMIZER_AGENT } from '../pages/settings/chatPanelOptions'
import { i18nT } from '../i18n/t'
import { ApiError } from '../api/apiError'
import { markModelsAuthRequired, markModelsDegraded } from '../providers/modelListHealth'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'
import { resolveDefaultMemoryMode } from '../api/queryClient'
import { CONTENT_WIDTH, MAX_MESSAGE_FONT_SIZE } from '../pages/chat/ChatSettings'
import { DURABLE_PREF_KEYS } from '../lib/uiPrefs'
import { useSettingHighlight } from '../hooks/useSettingHighlight'

import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

// ChatPanel reads the active slot from redux to name the session on its
// feature-video calls, so these renders need a store. A FRESH one per file,
// not the app singleton: a shared store would carry `activeSlot` across suites.
import { createTestStore } from './helpers'

const LS_KEY = 'mc-chat-config'

function wrap(sub = 'transcript', opts: { onCommit?: () => void; store?: ReturnType<typeof createTestStore> } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <MemoryRouter initialEntries={[`/settings?tab=chat&sub=${sub}`]}>
    <Provider store={opts.store ?? createTestStore()}>
    <QueryClientProvider client={qc}>
      {/* `onRender` runs in the commit phase, after the DOM is written and before
          passive effects, so a probe there sees exactly what one commit shows. */}
      <React.Profiler id="chat" onRender={() => opts.onCommit?.()}>
        <UIModeProvider><ChatPanel /></UIModeProvider>
      </React.Profiler>
    </QueryClientProvider>
    </Provider>
    </MemoryRouter>
  )
  return Object.assign(view, { qc })
}

/** The localStorage-backed chat config as the panel last wrote it. */
function storedChat(): Record<string, unknown> {
  return JSON.parse(localStorage.getItem(LS_KEY) || '{}')
}

/** Seed the Kiro Crew config query with a deep-merged override of BASE_MC. */
/** What the gateway says an unset Optimize Prompt Model and Effort run on. */
/** What the resolver says a new session of the optimizer's agent runs on: the rows' unset value. */
function inheritForOptimizer(model: string, effort: string) {
  agentResolvedModelMock.mockReset()
  agentResolvedModelMock.mockImplementation((agent: string) =>
    Promise.resolve(agent === OPTIMIZER_AGENT
      ? { model, reasoning_effort: effort, pinned: false }
      : { model: '', pinned: false })
  )
}

const optimizerResolverCalls = () =>
  agentResolvedModelMock.mock.calls.filter(([agent]) => agent === OPTIMIZER_AGENT).length

function seedMc(over: {
  session?: Record<string, unknown>
  agent?: Record<string, unknown>
  dashboard?: Record<string, unknown>
  knowledge?: Record<string, unknown>
} = {}) {
  kirocrewConfigMock.mockImplementation(() =>
    Promise.resolve({
      session: { ...BASE_MC.session, ...over.session },
      agent: { ...BASE_MC.agent, ...over.agent },
      dashboard: { ...BASE_MC.dashboard, ...over.dashboard },
      knowledge: { ...BASE_MC.knowledge, ...over.knowledge },
    }) as never
  )
}

/** A switch that has left its loading-disabled state. */
async function settledSwitch(name: string) {
  const sw = await screen.findByRole('switch', { name })
  await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
  return sw
}

/** Open a SettingsSelect by label once it is interactive; returns its options. */
async function openSelect(label: string) {
  const trigger = await screen.findByRole('combobox', { name: label })
  await waitFor(() => expect(trigger).not.toHaveAttribute('data-disabled'))
  fireEvent.click(trigger)
  // The settings rail is also a listbox; pick the dropdown's.
  return within(screen.getAllByRole('listbox').find(l => !l.closest('nav'))!).getAllByRole('option')
}

/** Open a select and click the option at `index`. */
async function pickOption(label: string, index: number) {
  const opts = await openSelect(label)
  fireEvent.click(opts[index])
}

/** A number input that has left its loading-disabled state. */
async function settledInput(name: string) {
  const input = (await screen.findByLabelText(name)) as HTMLInputElement
  await waitFor(() => expect(input).not.toBeDisabled())
  return input
}

const rejectOnce = (mock: { mockImplementationOnce: (fn: () => unknown) => unknown }) =>
  mock.mockImplementationOnce(() => Promise.reject(new Error('boom')))

beforeEach(() => {
  localStorage.clear()
  dashboardConfigMock.mockReset()
  updateDashboardConfigMock.mockReset()
  kirocrewConfigMock.mockReset()
  patchConfigMock.mockReset()
  tipsStatusMock.mockReset()
  tipsFeedbackMock.mockReset()
  // The model list health store and the models mock are module-global; a test
  // that drives a degraded / auth-required fetch must not leak that state into
  // the next. Reset both to the healthy default before each test.
  modelsMock.mockReset()
  modelsMock.mockImplementation(() =>
    Promise.resolve([
      { model_name: 'auto', description: 'Default' },
      { model_name: 'claude-opus-4.8', description: 'Opus' },
      { model_name: 'claude-haiku-4.5', description: 'Haiku' },
    ]) as never
  )
  markModelsAuthRequired('acp', false)
  markModelsDegraded('acp', false)
  setTerminalEnabledFlag(false)
  dashboardConfigMock.mockImplementation(() => Promise.resolve({ ...BASE_DASH }) as never)
  updateDashboardConfigMock.mockImplementation(() => Promise.resolve({}) as never)
  patchConfigMock.mockImplementation(() => Promise.resolve({}) as never)
  tipsStatusMock.mockImplementation(() =>
    Promise.resolve({ enabled_config: true, opted_out: false }) as never
  )
  tipsFeedbackMock.mockImplementation(() => Promise.resolve({ ok: true }) as never)
  optimizerInstructionsMock.mockReset()
  optimizerInstructionsMock.mockImplementation(() => Promise.resolve(OPTIMIZER_PROMPT))
  inheritForOptimizer('', '')
  seedMc()
})

describe('ChatPanel — load failures', () => {
  it('surfaces a dashboard-config load failure and refetches on Retry', async () => {
    rejectOnce(dashboardConfigMock)
    wrap()
    expect(await screen.findByText('Failed to load dashboard config.')).toBeInTheDocument()
    expect(dashboardConfigMock).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(dashboardConfigMock).toHaveBeenCalledTimes(2))
    await waitFor(() =>
      expect(screen.queryByText('Failed to load dashboard config.')).not.toBeInTheDocument()
    )
  })

  it('surfaces a config load failure and refetches on Retry', async () => {
    rejectOnce(kirocrewConfigMock)
    wrap()
    expect(await screen.findByText('Failed to load config.')).toBeInTheDocument()
    expect(kirocrewConfigMock).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(kirocrewConfigMock).toHaveBeenCalledTimes(2))
    await waitFor(() =>
      expect(screen.queryByText('Failed to load config.')).not.toBeInTheDocument()
    )
  })

  it("names each failed read's own error under its load-failure notice", async () => {
    dashboardConfigMock.mockImplementationOnce(() => Promise.reject(new Error('dashboard.json is not valid JSON')))
    kirocrewConfigMock.mockImplementationOnce(() => Promise.reject(new Error('config.yaml line 3: bad indentation')))
    wrap()
    expect(await screen.findByText('dashboard.json is not valid JSON')).toBeInTheDocument()
    expect(await screen.findByText('config.yaml line 3: bad indentation')).toBeInTheDocument()
    expect(screen.getByText('Failed to load config.')).toBeInTheDocument()
  })

  it('keeps the lead alone when the failed read carries no error text', async () => {
    kirocrewConfigMock.mockImplementationOnce(() => Promise.reject(new Error('')))
    wrap()
    expect(await screen.findByText('Failed to load config.')).toBeInTheDocument()
  })

  it('shows one Retry per failed query when both fail', async () => {
    rejectOnce(dashboardConfigMock)
    rejectOnce(kirocrewConfigMock)
    wrap()
    await screen.findByText('Failed to load dashboard config.')
    await screen.findByText('Failed to load config.')
    expect(screen.getAllByRole('button', { name: 'Retry' })).toHaveLength(2)
  })

  it('offers the in-app kiro-cli sign-in when the model list is degraded by expired auth', async () => {
    // /api/models answers 503 with the sign-in code (expired kiro-cli login).
    // The acp adapter reads that code where the fetch error forms and flags the
    // provider auth-required; the banner must then show the one actionable
    // sign-in message, NOT the generic "Failed to load config."
    const authErr = new ApiError(
      503,
      'model list unavailable',
      JSON.stringify({ error: 'kiro-cli login', code: 'kiro_prerequisite_required' }),
    )
    modelsMock.mockImplementation(() => Promise.reject(authErr) as never)
    setTerminalEnabledFlag(true)
    wrap()
    expect(
      await screen.findByText(i18nT('pages.settings.chatPanel.failed_to_load_config_kiro_signed_out')),
    ).toBeInTheDocument()
    expect(screen.queryByText('Failed to load config.')).not.toBeInTheDocument()
    // The way out is in the app: no terminal to open, no command to type.
    expect(screen.queryByText(/in your terminal/i)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.kiroCliSignInInTerminal.sign_in') }))
    expect(screen.getByText('kiro-cli login')).toBeInTheDocument()
  })

  it('explains how to copy the sign-in command when the terminal is off', async () => {
    const authErr = new ApiError(
      503,
      'model list unavailable',
      JSON.stringify({ error: 'kiro-cli login', code: 'kiro_prerequisite_required' }),
    )
    modelsMock.mockImplementation(() => Promise.reject(authErr) as never)
    wrap()
    expect(await screen.findByRole('button', { name: i18nT('components.kiroCliSignInInTerminal.copy_sign_in') })).toBeInTheDocument()
    expect(screen.getByText("Kiro CLI isn't signed in or its login has expired. Copy the sign-in command, run it in a terminal, then click Retry.")).toBeInTheDocument()
    expect(screen.queryByText(/Click Sign in/)).not.toBeInTheDocument()
    expect(screen.queryByText('model list unavailable')).not.toBeInTheDocument()
  })

  it('keeps the generic config banner, with the fetch error under it, when /api/models is degraded for a non-auth reason', async () => {
    // A generic degraded 503 (code model_list_unavailable) is a transient blip,
    // not an auth wall: the banner leads with the generic "Failed to load config."
    // and never claims a sign-in is needed (fail-safe).
    const blip = new ApiError(503, 'model list timed out', JSON.stringify({ error: 'model list timed out', code: 'model_list_unavailable' }))
    modelsMock.mockImplementation(() => Promise.reject(blip) as never)
    wrap()
    expect(await screen.findByText('Failed to load config.')).toBeInTheDocument()
    expect(await screen.findByText('model list timed out')).toBeInTheDocument()
    expect(screen.queryByText(/kiro-cli login/i)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.kiroCliSignInInTerminal.sign_in') })).not.toBeInTheDocument()
  })
})

describe('ChatPanel — save-error banner', () => {
  it('rolls the optimistic write back and explains the failure', async () => {
    rejectOnce(updateDashboardConfigMock)
    wrap('composer')
    const sw = await settledSwitch('Quick Send')
    fireEvent.click(sw)
    expect(await screen.findByText(/Failed to save dashboard config/)).toBeInTheDocument()
    // onError restores the pre-mutation cache entry, so the switch goes back off.
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })

  it('clears the banner when dismissed', async () => {
    rejectOnce(updateDashboardConfigMock)
    wrap('composer')
    fireEvent.click(await settledSwitch('Quick Send'))
    const banner = await screen.findByText(/Failed to save dashboard config/)
    expect(banner).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    await waitFor(() =>
      expect(screen.queryByText(/Failed to save dashboard config/)).not.toBeInTheDocument()
    )
  })
})

describe('ChatPanel — Composer', () => {
  it('stores the picked send shortcut locally', async () => {
    wrap('composer')
    await pickOption('Send shortcut', 1)
    await waitFor(() => expect(storedChat().sendOnEnter).toBe('ctrl-enter'))
  })

  it('stores the follow-up bar layout from the button group', async () => {
    wrap('composer')
    const group = await screen.findByRole('radiogroup', { name: 'Follow-Up Bar Layout' })
    fireEvent.click(within(group).getByRole('radio', { name: 'Multiline' }))
    await waitFor(() => expect(storedChat().followUpLayout).toBe('multiline'))
  })

  it('persists Quick Send through the dashboard config, sending only that key', async () => {
    wrap('composer')
    fireEvent.click(await settledSwitch('Quick Send'))
    // ONLY the changed key. A full-object body rebuilt from this panel's cached
    // config would write every other setting back at its cached value, clobbering
    // one a second tab changed after we cached it. Siblings are preserved by the
    // handler, which applies only the keys present in the body -- see
    // test/test_session_card_source_links_knob.py::TestConfigEndpoint.
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ quick_send: true })
    )
  })

  it("turning Session summaries off refreshes the bell's inbox briefs, which carry a chat's summary intent", async () => {
    const { qc } = wrap('sessions')
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    fireEvent.click(await settledSwitch('Session summaries'))
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['notifications', 'inbox'] }))
  })

  it('persists Merge Queued Messages', async () => {
    wrap('composer')
    fireEvent.click(await settledSwitch('Merge Queued Messages'))
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({
        merge_queued_messages: true,
      })
    )
  })

  it('shows the stored soft-stop budget in the first commit that enables the input', async () => {
    // The row is seeded from the served config in the render that first has it,
    // not latched by a later effect: a commit with the input enabled and empty
    // is a frame a user can see and a test can land on.
    const commits: { enabled: boolean; value: string }[] = []
    wrap('composer', {
      onCommit: () => {
        const input = screen.queryByLabelText('Soft-stop budget (seconds)') as HTMLInputElement | null
        if (input) commits.push({ enabled: !input.disabled, value: input.value })
      },
    })
    await settledInput('Soft-stop budget (seconds)')
    const first = commits.find(c => c.enabled)
    expect(first).toEqual({ enabled: true, value: '10' })
  })

  it('PATCHes the soft-stop budget on blur with an in-range value', async () => {
    wrap('composer')
    const input = await settledInput('Soft-stop budget (seconds)')
    await waitFor(() => expect(input.value).toBe('10'))
    fireEvent.change(input, { target: { value: '20.5' } })
    fireEvent.blur(input)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('agent.soft_stop_budget_secs', 20.5)
    )
  })

  it.each([
    ['above the ceiling', '600'],
    ['below the floor', '0.1'],
    ['not a number', 'abc'],
  ])('reverts the soft-stop budget and writes nothing when %s', async (_case, typed) => {
    wrap('composer')
    const input = await settledInput('Soft-stop budget (seconds)')
    await waitFor(() => expect(input.value).toBe('10'))
    fireEvent.change(input, { target: { value: typed } })
    fireEvent.blur(input)
    expect(patchConfigMock).not.toHaveBeenCalled()
    expect(input.value).toBe('10')
  })

  it('keeps the typed soft-stop budget when the write fails, and a saved retry clears the banner', async () => {
    rejectOnce(patchConfigMock)
    wrap('composer')
    const input = await settledInput('Soft-stop budget (seconds)')
    await waitFor(() => expect(input.value).toBe('10'))
    fireEvent.change(input, { target: { value: '30' } })
    fireEvent.blur(input)
    expect(await screen.findByText(/Failed to save soft-stop budget/)).toBeInTheDocument()
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(1))
    expect(input.value).toBe('30')
    fireEvent.blur(input)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(2))
    expect(patchConfigMock).toHaveBeenLastCalledWith('agent.soft_stop_budget_secs', 30)
    await waitFor(() => expect(screen.queryByText(/Failed to save soft-stop budget/)).not.toBeInTheDocument())
  })
})

describe('ChatPanel — Messages', () => {
  it('stores the text streaming style from the button group', async () => {
    wrap()
    const group = await screen.findByRole('radiogroup', { name: 'Text Streaming Style' })
    fireEvent.click(within(group).getByRole('radio', { name: 'Immediate' }))
    await waitFor(() => expect(storedChat().streamMode).toBe('immediate'))
  })

  it('stores the content width from the button group', async () => {
    wrap()
    const group = await screen.findByRole('radiogroup', { name: 'Content Width' })
    fireEvent.click(within(group).getByRole('radio', { name: 'Full' }))
    await waitFor(() => expect(storedChat().contentWidth).toBe('full'))
  })

  it('in the phone layout keeps the Content Width control and shows the phone line under it', async () => {
    layout.phone = true
    try {
      wrap()
      const group = await screen.findByRole('radiogroup', { name: 'Content Width' })
      // The control stays: the choice still applies when this browser is in the desktop layout.
      const widths = Object.keys(CONTENT_WIDTH)
      expect(widths.length).toBeGreaterThan(0)
      const radios = within(group).getAllByRole('radio')
      expect(radios).toHaveLength(widths.length)
      for (const width of widths) {
        expect(within(group).getByRole('radio', { name: i18nT(`pages.settings.chatPanel.${width}`) })).toBeVisible()
      }
      expect(within(group.closest('[data-setting-label]') as HTMLElement).getByText(i18nT('pages.settings.chatPanel.content_width_phone_note'))).toBeInTheDocument()
    } finally {
      layout.phone = false
    }
  })

  it('off the phone layout shows no phone line', async () => {
    wrap()
    await screen.findByRole('radiogroup', { name: 'Content Width' })
    expect(screen.queryByText(i18nT('pages.settings.chatPanel.content_width_phone_note'))).toBeNull()
  })

  it('steps the message font size up and down from the default', async () => {
    wrap()
    await screen.findByText('Message Font Size')
    fireEvent.click(screen.getByRole('button', { name: 'Increase' }))
    await waitFor(() => expect(storedChat().messageFontSize).toBe(15))
    fireEvent.click(screen.getByRole('button', { name: 'Decrease' }))
    fireEvent.click(screen.getByRole('button', { name: 'Decrease' }))
    await waitFor(() => expect(storedChat().messageFontSize).toBe(13))
  })

  it('clamps the message font size at MAX_MESSAGE_FONT_SIZE and does not exceed it', async () => {
    wrap()
    const increase = await screen.findByRole('button', { name: 'Increase' })
    for (let i = 0; i < 20; i++) fireEvent.click(increase)
    await waitFor(() => expect(storedChat().messageFontSize).toBe(MAX_MESSAGE_FONT_SIZE))
  })

  it.each([
    ['Show Timestamps', 'showTimestamps', false],
    ['Double-click to edit your messages', 'doubleClickToEdit', true],
    ['Pin the latest turn', 'pinLastPrompt', false],
    ['Simplified Tool Call Names', 'simplifiedToolNames', false],
    ['Tool calls start expanded', 'toolCallsStartExpanded', true],
    ['Reasoning starts expanded', 'reasoningStartsExpanded', true],
    ['Show Context Percentage', 'showContextPct', true],
  ])('stores %s locally when flipped', async (label, key, expected) => {
    wrap()
    fireEvent.click(await screen.findByRole('switch', { name: label }))
    await waitFor(() => expect(storedChat()[key]).toBe(expected))
  })

  it('stores Copy on select under its own device-only key, not the synced chat config', async () => {
    wrap()
    const sw = await screen.findByRole('switch', { name: 'Copy on select' })
    expect(sw).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(sw)
    await waitFor(() => expect(localStorage.getItem('mc-chat-copy-on-select')).toBe('1'))
    expect(sw).toHaveAttribute('aria-checked', 'true')
    expect(JSON.parse(localStorage.getItem('mc-chat-config') || '{}')).not.toHaveProperty('copyOnSelect')
    // Not backed up to the host, so another browser of the same owner never
    // inherits a clipboard-overwriting setting.
    expect(DURABLE_PREF_KEYS).not.toContain('mc-chat-copy-on-select')
    fireEvent.click(sw)
    await waitFor(() => expect(localStorage.getItem('mc-chat-copy-on-select')).toBe('0'))
  })

  it('stores one-click follow-up send under its own device-only key, off by default and never backed up', async () => {
    wrap('composer')
    const sw = await screen.findByRole('switch', { name: 'Send follow-ups with one click' })
    expect(sw).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(sw)
    await waitFor(() => expect(localStorage.getItem('mc-followup-start-sends')).toBe('1'))
    expect(sw).toHaveAttribute('aria-checked', 'true')
    expect(JSON.parse(localStorage.getItem('mc-chat-config') || '{}')).not.toHaveProperty('followupStartSends')
    // The uiPrefs host backup lives in the agent-writable data home, so a
    // restorable value would let an agent turn on one-click running of its own
    // prompts in the person's next fresh browser.
    expect(DURABLE_PREF_KEYS).not.toContain('mc-followup-start-sends')
    fireEvent.click(sw)
    await waitFor(() => expect(localStorage.getItem('mc-followup-start-sends')).toBe('0'))
  })

  it('inverts the stored collapse flag behind Show Thinking Inline', async () => {
    wrap()
    // The row shows the INVERSE of collapseAllSteps, so turning it on must
    // write `false` — a straight passthrough would flip the meaning.
    const sw = await screen.findByRole('switch', { name: 'Show Thinking Inline' })
    expect(sw).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(sw)
    await waitFor(() => expect(storedChat().collapseAllSteps).toBe(false))
  })

  it('stores the file-change chip style', async () => {
    wrap()
    await pickOption('File Change Chips', 1)
    await waitFor(() => expect(storedChat().fileChipStyle).toBe('minimal'))
  })

  it('persists the widget density', async () => {
    wrap()
    await pickOption('Widget Density', 1)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ widget_density: 'less' })
    )
  })

  it('persists the response verbosity', async () => {
    wrap()
    await pickOption('Response Verbosity', 1)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ verbosity: 'concise' })
    )
  })

  it('persists the MCP app side-panel toggle', async () => {
    wrap('sidepanel')
    fireEvent.click(await settledSwitch('MCP Apps in Side Panel'))
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ mcp_app_panel: true })
    )
  })

  it.each([
    ['Keep Side Panel Open', 'side_panel_always_open'],
    ['Pin Summary in Side Panel', 'side_panel_pin_summary'],
  ])('shows %s off by default and persists turning it on', async (label, key) => {
    wrap('sidepanel')
    const sw = await settledSwitch(label)
    expect(sw).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(sw)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ [key]: true })
    )
  })

  it('shows Auto-Open Board in Side Panel on by default and persists turning it off', async () => {
    wrap('sidepanel')
    const sw = await settledSwitch('Auto-Open Board in Side Panel')
    expect(sw).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(sw)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ auto_open_conductor_board: false })
    )
  })

  it('shows Swipe to Open and Close Side Panel on by default and stores turning it off locally', async () => {
    wrap('sidepanel')
    const sw = await screen.findByRole('switch', { name: 'Swipe to Open and Close Side Panel' })
    expect(sw).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(sw)
    await waitFor(() => expect(storedChat().sidePanelSwipe).toBe(false))
  })

  it('shows Click Active Session to Open and Close Side Panel on by default and stores turning it off locally', async () => {
    wrap('sidepanel')
    const sw = await screen.findByRole('switch', { name: 'Click Active Session to Open and Close Side Panel' })
    expect(sw).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(sw)
    await waitFor(() => expect(storedChat().sidePanelReclick).toBe(false))
  })

  it('saving one chat switch keeps a change another tab stored after this one loaded', async () => {
    wrap('sidepanel')
    const sw = await screen.findByRole('switch', { name: 'Click Active Session to Open and Close Side Panel' })
    // Another tab turns swipe off after this panel read the config.
    localStorage.setItem('mc-chat-config', JSON.stringify({ ...storedChat(), sidePanelSwipe: false }))
    fireEvent.click(sw)
    await waitFor(() => expect(storedChat().sidePanelReclick).toBe(false))
    expect(storedChat().sidePanelSwipe).toBe(false)
  })

  it('offers no old Approval Mode for New Chats picker: Default Approval Mode sets the start mode', async () => {
    wrap('sessions')
    await screen.findByRole('switch', { name: /Previous Chat's Working Directory/i })
    expect(screen.queryByTestId('new-chat-mode-moved')).toBeNull()
    expect(screen.queryByRole('combobox', { name: 'Approval Mode for New Chats' })).toBeNull()
  })

  it('offers Start New Chats in conductor mode with no preview turned on, and persists it', async () => {
    const label = 'Start New Chats in conductor mode'
    wrap('sessions')
    const sw = await settledSwitch(label)
    expect(sw).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(sw)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ new_chat_crew_mode: true })
    )
  })

  it('offers the previous chat\'s working directory for New chats off by default, and persists turning it on', async () => {
    wrap('sessions')
    const sw = await settledSwitch("Use the Previous Chat's Working Directory for New Chats")
    expect(sw).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(sw)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ new_chat_previous_project: true })
    )
  })

  it.each([
    ['PR and Issue Chips on Session Cards', 'sessions', 'Checks linked pull requests for updates with your provider account.'],
    ['Style Markdown While Typing', 'composer', 'Uses a message editor that is still in beta.'],
  ])('%s says on the row what the name does not', async (label, page, text) => {
    wrap(page)
    const row = (await screen.findByRole('switch', { name: label })).closest('[data-setting-label]') as HTMLElement
    expect(within(row).getByText(text)).toBeInTheDocument()
  })

  it("keeps where a bot's sessions show in the row's tip, not in a line on the page", async () => {
    wrap('sessions')
    const row = (await screen.findByRole('switch', { name: "Show every bot's sessions in Sessions" })).closest('[data-setting-label]') as HTMLElement
    expect(row.querySelector('[data-settings-hint]')).not.toBeNull()
    expect(within(row).queryByText("The sessions your bots open, each in its bot's folder.")).toBeNull()
  })

  it('names Session summaries on the Pin Summary row while they are off, and drops it once they are on', async () => {
    const { qc } = wrap('sidepanel')
    const row = () => document.querySelector('[data-setting-key="dashboard.side_panel_pin_summary"]') as HTMLElement
    const needs = () => within(row()).queryByRole('button', { name: 'Session summaries' })
    // BASE_MC carries no session_summary section: summaries are off.
    await waitFor(() => expect(needs()).toBeInTheDocument())
    expect(row()).toHaveTextContent('Turn on Session summaries first.')
    // The toggle stays usable while they are off.
    fireEvent.click(await settledSwitch('Pin Summary in Side Panel'))
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ side_panel_pin_summary: true })
    )
    act(() => { qc.setQueryData(['kirocrewConfig'], { ...BASE_MC, session_summary: { enabled: true } }) })
    await waitFor(() => expect(needs()).toBeNull())
  })

  it('opens the page of Session summaries from the Pin Summary row, inside the same settings', async () => {
    wrap('sidepanel')
    const row = await waitFor(() => document.querySelector('[data-setting-key="dashboard.side_panel_pin_summary"]') as HTMLElement)
    fireEvent.click(await within(row).findByRole('button', { name: 'Session summaries' }))
    expect(await settledSwitch('Session summaries')).toHaveAttribute('aria-checked', 'false')
    expect(updateDashboardConfigMock).not.toHaveBeenCalled()
  })

  it('refreshes every chat\'s cached summary state when Session summaries saves', async () => {
    const { qc } = wrap('sessions')
    // The side panel's + menu row and Pin Summary read this per-chat query,
    // which never goes stale on its own.
    qc.setQueryData(['session-summary', 'chat-1'], { enabled: false })
    fireEvent.click(await settledSwitch('Session summaries'))
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('session_summary.enabled', true)
    )
    await waitFor(() =>
      expect(qc.getQueryState(['session-summary', 'chat-1'])?.isInvalidated).toBe(true)
    )
  })

  it('shows Since you left briefs right after Session summaries, off by default, and PATCHes it on', async () => {
    wrap('sessions')
    const sw = await settledSwitch('Since you left briefs')
    const switches = screen.getAllByRole('switch')
    expect(switches.indexOf(sw)).toBe(switches.indexOf(screen.getByRole('switch', { name: 'Session summaries' })) + 1)
    expect(sw).toHaveAttribute('aria-checked', 'false')
    expect(document.querySelector('[data-setting-key="dashboard.warm_task_brief"]')).toContainElement(sw)
    fireEvent.click(sw)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('dashboard.warm_task_brief', true)
    )
  })

  it('reflects a stored-on Since you left briefs flag and turns it back off', async () => {
    seedMc({ dashboard: { warm_task_brief: true } })
    wrap('sessions')
    const sw = await settledSwitch('Since you left briefs')
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    fireEvent.click(sw)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('dashboard.warm_task_brief', false)
    )
  })

  it('surfaces a failed Since you left briefs write', async () => {
    rejectOnce(patchConfigMock)
    wrap('sessions')
    fireEvent.click(await settledSwitch('Since you left briefs'))
    expect(await screen.findByText(/Failed to save Since you left briefs setting/)).toBeInTheDocument()
  })

  it('persists the folder-suggestions toggle', async () => {
    wrap('sessions')
    fireEvent.click(await settledSwitch('Folder suggestions'))
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({
        folder_suggestions_enabled: false,
      })
    )
  })

  it('shows project tags on by default and persists turning them off', async () => {
    wrap('sessions')
    const sw = await settledSwitch('Project tags')
    expect(sw).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(sw)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({
        project_tags_enabled: false,
      })
    )
  })

  it('shows topic tags off by default and persists turning them on', async () => {
    wrap('sessions')
    const sw = await settledSwitch('Topic tags')
    expect(sw).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(sw)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({
        topic_tags_enabled: true,
      })
    )
  })

  it('rolls the Feature Tips preference back when the write fails', async () => {
    rejectOnce(tipsFeedbackMock)
    wrap('discovery')
    const sw = await settledSwitch('Feature Tips')
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    fireEvent.click(sw)
    expect(await screen.findByText(/Failed to save tips preference/)).toBeInTheDocument()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
  })
})

describe('ChatPanel — Sessions', () => {
  it('says in the memory menu what a mode does with memory, never that the chat is not saved', async () => {
    wrap('sessions')
    const options = await openSelect('Default Memory Mode')
    expect(options.map(o => o.textContent)).toEqual([
      expect.stringContaining('Uses memory, learns new things'),
      expect.stringContaining('Uses memory, learns nothing new'),
      expect.stringContaining('No memory, learns nothing new'),
    ])
  })

  it('makes an in-flight default mode authoritative for new chats', async () => {
    let settle!: (value: unknown) => void
    updateDashboardConfigMock.mockImplementationOnce(
      () => new Promise(resolve => { settle = resolve }) as never,
    )
    const view = wrap('sessions')
    await pickOption('Default Memory Mode', 2)
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalled())
    expect(screen.getByRole('combobox', { name: 'Default Memory Mode' }))
      .toHaveAttribute('data-disabled')
    view.unmount()

    const staleRead = vi.fn(() => Promise.resolve({ default_memory_mode: 'persistent' }))
    await expect(resolveDefaultMemoryMode(staleRead)).resolves.toBe('temporary')
    expect(staleRead).not.toHaveBeenCalled()

    settle({})
    await waitFor(async () => {
      const settledRead = vi.fn(() => Promise.resolve({ default_memory_mode: 'persistent' }))
      await expect(resolveDefaultMemoryMode(settledRead)).resolves.toBe('persistent')
      expect(settledRead).toHaveBeenCalled()
    })
  })

  it('stays locked when an unrelated dashboard mutation settles first', async () => {
    let settleMode!: (value: unknown) => void
    let settleQuickSend!: (value: unknown) => void
    updateDashboardConfigMock
      .mockImplementationOnce(() => new Promise(resolve => { settleMode = resolve }) as never)
      .mockImplementationOnce(() => new Promise(resolve => { settleQuickSend = resolve }) as never)
    wrap('sessions')

    await pickOption('Default Memory Mode', 2)
    // Quick Send lives on the Composer page; panel state survives the switch.
    fireEvent.click(screen.getByRole('option', { name: 'Composer' }))
    fireEvent.click(await settledSwitch('Quick Send'))
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalledTimes(2))
    settleQuickSend({})
    await waitFor(() => expect(dashboardConfigMock.mock.calls.length).toBeGreaterThan(1))
    fireEvent.click(screen.getByRole('option', { name: 'Sessions' }))
    expect(screen.getByRole('combobox', { name: 'Default Memory Mode' }))
      .toHaveAttribute('data-disabled')

    settleMode({})
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Default Memory Mode' }))
        .not.toHaveAttribute('data-disabled')
    )
  })

  it('reports a failed mode save after an unrelated dashboard save settles', async () => {
    let rejectMode!: (reason?: unknown) => void
    let settleQuickSend!: (value: unknown) => void
    updateDashboardConfigMock
      .mockImplementationOnce(
        () => new Promise((_resolve, reject) => { rejectMode = reject }) as never,
      )
      .mockImplementationOnce(() => new Promise(resolve => { settleQuickSend = resolve }) as never)
    wrap('sessions')

    await pickOption('Default Memory Mode', 2)
    fireEvent.click(screen.getByRole('option', { name: 'Composer' }))
    fireEvent.click(await settledSwitch('Quick Send'))
    await waitFor(() => expect(updateDashboardConfigMock).toHaveBeenCalledTimes(2))
    settleQuickSend({})
    rejectMode(new Error('mode save failed'))

    expect(await screen.findByText(/Failed to save dashboard config/)).toBeInTheDocument()
  })

  it('persists the default memory mode', async () => {
    wrap('sessions')
    await pickOption('Default Memory Mode', 1)
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({
        default_memory_mode: 'incognito',
      })
    )
  })

  it.each([
    ['Split View (Session Grid)', 'session_grid', true],
    ['Tail-only Fork', 'tail_fork_enabled', true],
    ['Pin forks of pinned sessions', 'fork_inherits_pin', false],
    ['Restore Sessions', 'restore_sessions', true],
  ])('persists %s through the dashboard config', async (label, key, expected) => {
    wrap('sessions')
    fireEvent.click(await settledSwitch(label))
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({ [key]: expected })
    )
  })

  it.each([
    ['Confirm Before Closing Session', 'confirmCloseSession', true],
    ['Open Sessions in Their Own Tab', 'sidebarClickOpensTab', true],
  ])('stores %s locally when flipped', async (label, key, expected) => {
    wrap('sessions')
    fireEvent.click(await screen.findByRole('switch', { name: label }))
    await waitFor(() => expect(storedChat()[key]).toBe(expected))
  })

  it('greys out Dim Inactive Panes until split view is on', async () => {
    wrap('sessions')
    await settledSwitch('Split View (Session Grid)')
    expect(screen.getByRole('switch', { name: 'Dim Inactive Panes' })).toHaveAttribute('aria-disabled', 'true')
  })

  it('stores Dim Inactive Panes locally once split view is on', async () => {
    dashboardConfigMock.mockImplementation(
      () => Promise.resolve({ ...BASE_DASH, session_grid: true }) as never
    )
    wrap('sessions')
    fireEvent.click(await settledSwitch('Dim Inactive Panes'))
    await waitFor(() => expect(storedChat().dimInactivePanes).toBe(false))
  })

  it('hides the restore window until session restore is on', async () => {
    wrap('sessions')
    await settledSwitch('Restore Sessions')
    expect(screen.queryByRole('combobox', { name: 'Restore Window' })).not.toBeInTheDocument()
  })

  it('offers a no-limit window and persists the picked one', async () => {
    dashboardConfigMock.mockImplementation(
      () => Promise.resolve({ ...BASE_DASH, restore_sessions: true }) as never
    )
    wrap('sessions')
    const opts = await openSelect('Restore Window')
    expect(opts.map(o => o.textContent)).toEqual([
      '15m',
      '30m',
      '1h',
      '2h',
      '6h',
      '12h',
      '24h',
      'No limit',
    ])
    fireEvent.click(opts[2])
    await waitFor(() =>
      expect(updateDashboardConfigMock).toHaveBeenCalledWith({
        restore_window_minutes: 60,
      })
    )
  })
})

describe('ChatPanel — Context', () => {
  it('PATCHes the auto-compact threshold as a number', async () => {
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 1)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('session.autocompact_pct', 40)
    )
  })

  it('offers the shipped default as an option, labelled and bound', async () => {
    // The control renders a value from config against a fixed option list, so a
    // default with no matching option yields a select bound to nothing. Asserts
    // the full list rather than membership so the '(default)' marker cannot sit
    // on two options at once, or drift onto one that is no longer the default.
    wrap('advanced')
    const opts = await openSelect('Auto-Compact Threshold')
    expect(opts.map(o => o.textContent)).toEqual([
      '20%',
      '40%',
      '60%',
      '70% (Default)',
      '80%',
      '90%',
      'Custom…',
    ])
  })

  const exactField = () => screen.findByRole('spinbutton', { name: 'Exact Threshold (%)' })

  it('shows a stored value off the presets as Custom, with the exact value typed out', async () => {
    seedMc({ session: { autocompact_pct: 63.5 } })
    wrap('advanced')
    const trigger = await screen.findByRole('combobox', { name: 'Auto-Compact Threshold' })
    await waitFor(() => expect(trigger).toHaveTextContent('Custom…'))
    const input = await exactField()
    await waitFor(() => expect(input).toHaveValue(63.5))
    expect(input).toHaveAttribute('min', '5')
    expect(input).toHaveAttribute('max', '90')
  })

  it('hides the exact field while a preset is picked, and opens it from Custom… without saving', async () => {
    wrap('advanced')
    await screen.findByRole('combobox', { name: 'Auto-Compact Threshold' })
    expect(screen.queryByRole('spinbutton', { name: 'Exact Threshold (%)' })).not.toBeInTheDocument()
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    expect(input).toHaveValue(90)
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('PATCHes a typed exact value on Enter', async () => {
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    await waitFor(() => expect(input).not.toBeDisabled())
    fireEvent.change(input, { target: { value: '63.5' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('session.autocompact_pct', 63.5)
    )
    expect(screen.queryByText(/outside the allowed range/)).not.toBeInTheDocument()
  })

  it('clamps a typed value into 5-90 before saving, and says so', async () => {
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    await waitFor(() => expect(input).not.toBeDisabled())
    fireEvent.change(input, { target: { value: '2' } })
    fireEvent.blur(input)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('session.autocompact_pct', 5)
    )
    expect(input).toHaveValue(5)
    expect(await screen.findByRole('status')).toHaveTextContent('Saved 5%. 2% is outside the allowed range (5% to 90%).')
  })

  it('says "Saved" for a clamped value only once the server took it', async () => {
    seedMc({ session: { autocompact_pct: 70 } })
    let settle: (v: unknown) => void = () => {}
    patchConfigMock.mockImplementationOnce(() => new Promise(r => { settle = r }) as never)
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    await waitFor(() => expect(input).not.toBeDisabled())
    fireEvent.change(input, { target: { value: '95' } })
    fireEvent.blur(input)
    await waitFor(() => expect(input).toBeDisabled())
    expect(screen.queryByText(/outside the allowed range/)).not.toBeInTheDocument()
    settle({})
    expect(await screen.findByText('Saved 90%. 95% is outside the allowed range (5% to 90%).')).toBeInTheDocument()
  })

  it('keeps the field and its notice when a typed value clamps onto a preset', async () => {
    // Stored off the presets, so Custom… shows only because of the stored value.
    let stored = 63.5
    kirocrewConfigMock.mockImplementation(() =>
      Promise.resolve({ ...BASE_MC, session: { autocompact_pct: stored } })
    )
    patchConfigMock.mockImplementation(((_p: string, v: number) => { stored = v; return Promise.resolve({}) }) as never)
    wrap('advanced')
    const input = await exactField()
    await waitFor(() => expect(input).toHaveValue(63.5))
    fireEvent.change(input, { target: { value: '95' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('session.autocompact_pct', 90))
    await waitFor(() => expect(kirocrewConfigMock.mock.calls.length).toBeGreaterThan(1))
    expect(await screen.findByText('Saved 90%. 95% is outside the allowed range (5% to 90%).')).toBeInTheDocument()
    expect(await exactField()).toHaveValue(90)
    expect(screen.getByRole('combobox', { name: 'Auto-Compact Threshold' })).toHaveTextContent('Custom…')
  })

  it('sends a preset pick only after a pending typed save settles', async () => {
    let settle: (v: unknown) => void = () => {}
    patchConfigMock.mockImplementationOnce(() => new Promise(r => { settle = r }) as never)
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    await waitFor(() => expect(input).not.toBeDisabled())
    fireEvent.change(input, { target: { value: '63.5' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(1))
    await pickOption('Auto-Compact Threshold', 3)
    // The 70 pick waits behind the pending 63.5 write instead of racing it.
    for (let i = 0; i < 5; i++) await act(async () => {})
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
    settle({})
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(2))
    expect(patchConfigMock.mock.calls.map(c => (c as unknown[])[1])).toEqual([63.5, 70])
  })

  it('keeps a preset picked while a typed save was pending, when that save fails', async () => {
    let stored = 90
    kirocrewConfigMock.mockImplementation(() =>
      Promise.resolve({ ...BASE_MC, session: { autocompact_pct: stored } })
    )
    let fail: (e: unknown) => void = () => {}
    patchConfigMock.mockImplementationOnce(() => new Promise((_r, rej) => { fail = rej }) as never)
    patchConfigMock.mockImplementation(((_p: string, v: number) => { stored = v; return Promise.resolve({}) }) as never)
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    await waitFor(() => expect(input).not.toBeDisabled())
    fireEvent.change(input, { target: { value: '63.5' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(1))
    await pickOption('Auto-Compact Threshold', 3)
    fail(new Error('boom'))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(kirocrewConfigMock.mock.calls.length).toBeGreaterThan(1))
    // Reopening the field and leaving it must not write the failed 63.5 over the 70.
    await pickOption('Auto-Compact Threshold', 6)
    const reopened = await exactField()
    await waitFor(() => expect(reopened).toHaveValue(70))
    fireEvent.blur(reopened)
    for (let i = 0; i < 5; i++) await act(async () => {})
    expect(patchConfigMock.mock.calls.map(c => (c as unknown[])[1])).toEqual([63.5, 70])
  })

  it('opens Custom… for a deep link to the exact field, without saving', async () => {
    // A preset is stored (90), so only the deep link can reveal the field.
    function Highlighter() { useSettingHighlight(); return null }
    render(
      <MemoryRouter initialEntries={['/settings?tab=chat&sub=advanced&highlight=chat.exact-threshold']}>
        <Provider store={createTestStore()}>
          <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
            <Highlighter />
            <UIModeProvider><ChatPanel /></UIModeProvider>
          </QueryClientProvider>
        </Provider>
      </MemoryRouter>
    )
    const input = await exactField()
    await waitFor(() => expect(input).toHaveValue(90))
    expect(screen.getByRole('combobox', { name: 'Auto-Compact Threshold' })).toHaveTextContent('Custom…')
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('shows no "Saved" notice when the clamped save fails', async () => {
    rejectOnce(patchConfigMock)
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    await waitFor(() => expect(input).not.toBeDisabled())
    fireEvent.change(input, { target: { value: '2' } })
    fireEvent.blur(input)
    expect(await screen.findByText(/Failed to save auto-compact threshold/)).toBeInTheDocument()
    expect(screen.queryByText(/outside the allowed range/)).not.toBeInTheDocument()
  })

  it('keeps a typed exact threshold after a failed write and retries it on the next blur', async () => {
    rejectOnce(patchConfigMock)
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    await waitFor(() => expect(input).not.toBeDisabled())
    fireEvent.change(input, { target: { value: '40' } })
    fireEvent.blur(input)
    expect(await screen.findByText(/Failed to save auto-compact threshold/)).toBeInTheDocument()
    expect(input).toHaveValue(40)
    patchConfigMock.mockClear()
    fireEvent.blur(input)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('session.autocompact_pct', 40))
  })

  it('clears its own failure banner when a retry saves', async () => {
    rejectOnce(patchConfigMock)
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 0)
    expect(await screen.findByText(/Failed to save auto-compact threshold/)).toBeInTheDocument()
    await pickOption('Auto-Compact Threshold', 1)
    await waitFor(() =>
      expect(screen.queryByText(/Failed to save auto-compact threshold/)).not.toBeInTheDocument()
    )
  })

  it('saves nothing for an empty or unchanged exact value', async () => {
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 6)
    const input = await exactField()
    await waitFor(() => expect(input).not.toBeDisabled())
    fireEvent.change(input, { target: { value: '' } })
    fireEvent.blur(input)
    await waitFor(() => expect(input).toHaveValue(90))
    fireEvent.change(input, { target: { value: '90' } })
    fireEvent.blur(input)
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('shows a stored 90 without calling it the default', async () => {
    // An install predating the default change keeps 90; this is not migrated,
    // so the control must display it and must not mark it as the default.
    wrap('advanced')
    const trigger = await screen.findByRole('combobox', { name: 'Auto-Compact Threshold' })
    await waitFor(() => expect(trigger).toHaveTextContent('90%'))
    expect(trigger).not.toHaveTextContent('default')
  })

  it('surfaces a failed auto-compact write', async () => {
    rejectOnce(patchConfigMock)
    wrap('advanced')
    await pickOption('Auto-Compact Threshold', 0)
    expect(await screen.findByText(/Failed to save auto-compact threshold/)).toBeInTheDocument()
  })

  it('PATCHes the compaction method with the picked value', async () => {
    wrap('advanced')
    await pickOption('Compaction Method', 1)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('session.compaction_method', 'soft')
    )
    await waitFor(() => expect(kirocrewConfigMock).toHaveBeenCalledTimes(2))
  })

  it('shows a picked compaction method immediately, before the PATCH settles', async () => {
    let release!: () => void
    patchConfigMock.mockImplementationOnce(
      () => new Promise(res => { release = () => res({}) }) as never
    )
    wrap('advanced')
    await openSelect('Compaction Method')
    fireEvent.click(screen.getByRole('option', { name: 'Soft — rotate session, keep recent turns' }))
    // The PATCH is still in flight — the trigger must already show the choice.
    const trigger = screen.getByRole('combobox', { name: 'Compaction Method' })
    await waitFor(() => expect(trigger).toHaveTextContent('Soft'))
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
    release()
    await waitFor(() => expect(kirocrewConfigMock).toHaveBeenCalledTimes(2))
  })

  it('offers native and soft, with native as the marked default', async () => {
    // The backend's PATCH allowlist accepts exactly native/soft; the full list is
    // asserted so the '(Default)' marker cannot drift onto a second option. Each
    // label is one catalog value.
    wrap('advanced')
    const opts = await openSelect('Compaction Method')
    expect(opts.map(o => o.textContent)).toEqual([
      'Native (Default)',
      'Soft — rotate session, keep recent turns',
    ])
  })

  it('shows the whole selected label on the trigger, with no hover-only copy', async () => {
    // The trigger text is the whole label, and the hover title SettingsSelect puts
    // on every trigger repeats it, so no copy lives only in the title (a title is
    // invisible to keyboard and touch).
    seedMc({ session: { compaction_method: 'soft' } })
    wrap('advanced')
    const trigger = await screen.findByRole('combobox', { name: 'Compaction Method' })
    await waitFor(() =>
      expect(trigger).toHaveTextContent('Soft — rotate session, keep recent turns')
    )
    expect(trigger).toHaveAttribute('title', 'Soft — rotate session, keep recent turns')
  })

  it('shows the stored method, surfaces a failed write and rolls the pick back', async () => {
    seedMc({ session: { compaction_method: 'soft' } })
    rejectOnce(patchConfigMock)
    wrap('advanced')
    const trigger = await screen.findByRole('combobox', { name: 'Compaction Method' })
    await waitFor(() => expect(trigger).toHaveTextContent('Soft'))
    await pickOption('Compaction Method', 0)
    expect(await screen.findByText(/Failed to save compaction method/)).toBeInTheDocument()
    await waitFor(() => expect(trigger).toHaveTextContent('Soft'))
  })
})

describe('ChatPanel — Compaction Wait Budget', () => {
  const field = () => screen.findByRole('spinbutton', { name: 'Compaction Time Limit (seconds)' })

  it('shows the stored value, including one off the presets', async () => {
    seedMc({ session: { compact_wait_secs: 450 } })
    wrap('advanced')
    const input = await field()
    await waitFor(() => expect(input).toHaveValue(450))
  })

  it('PATCHes a typed value on blur and shows no notice when it is kept', async () => {
    seedMc({ session: { compact_wait_secs: 0 } })
    patchConfigMock.mockImplementationOnce(() => Promise.resolve({}))
    wrap('advanced')
    const input = await field()
    await waitFor(() => expect(input).toHaveValue(0))
    fireEvent.change(input, { target: { value: '900' } })
    fireEvent.blur(input)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('session.compact_wait_secs', 900)
    )
    expect(screen.queryByText(/outside the allowed range/)).not.toBeInTheDocument()
  })

  it('shows the value the server clamped to, with a notice', async () => {
    seedMc({ session: { compact_wait_secs: 0 } })
    patchConfigMock.mockImplementationOnce(() =>
      Promise.resolve({
        clamp_notice: { path: 'session.compact_wait_secs', requested: 20, stored: 60, min: 60, max: 3600 },
      }) as never
    )
    wrap('advanced')
    const input = await field()
    await waitFor(() => expect(input).toHaveValue(0))
    fireEvent.change(input, { target: { value: '20' } })
    fireEvent.blur(input)
    expect(await screen.findByRole('status')).toHaveTextContent(/outside the allowed range/)
    expect(input).toHaveValue(60)
  })

  it('locks the field while a save is in flight, so its result cannot erase a newer draft', async () => {
    seedMc({ session: { compact_wait_secs: 0 } })
    let settle: (v: unknown) => void = () => {}
    patchConfigMock.mockImplementationOnce(() => new Promise(r => { settle = r }) as never)
    wrap('advanced')
    const input = await field()
    await waitFor(() => expect(input).toHaveValue(0))
    fireEvent.change(input, { target: { value: '20' } })
    fireEvent.blur(input)
    await waitFor(() => expect(input).toBeDisabled())
    settle({ clamp_notice: { path: 'session.compact_wait_secs', requested: 20, stored: 60, min: 60, max: 3600 } })
    await waitFor(() => expect(input).not.toBeDisabled())
    expect(input).toHaveValue(60)
  })

  it('never writes an untouched field back over a value saved elsewhere', async () => {
    seedMc({ session: { compact_wait_secs: 0 } })
    wrap('advanced')
    const input = await field()
    await waitFor(() => expect(input).toHaveValue(0))
    // Another client saves 900; this panel's config query refetches.
    seedMc({ session: { compact_wait_secs: 900 } })
    await pickOption('Auto-Compact Threshold', 1)
    await waitFor(() => expect(input).toHaveValue(900))
    patchConfigMock.mockClear()
    fireEvent.focus(input)
    fireEvent.blur(input)
    expect(patchConfigMock).not.toHaveBeenCalledWith('session.compact_wait_secs', expect.anything())
  })

  it('surfaces a failed write, keeps the typed value, and retries it on the next blur', async () => {
    seedMc({ session: { compact_wait_secs: 300 } })
    rejectOnce(patchConfigMock)
    wrap('advanced')
    const input = await field()
    await waitFor(() => expect(input).toHaveValue(300))
    fireEvent.change(input, { target: { value: '600' } })
    fireEvent.blur(input)
    expect(await screen.findByText(/Failed to save compaction wait budget/)).toBeInTheDocument()
    await waitFor(() => expect(input).not.toBeDisabled())
    expect(input).toHaveValue(600)
    patchConfigMock.mockClear()
    fireEvent.focus(input)
    fireEvent.blur(input)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('session.compact_wait_secs', 600))
    await waitFor(() => expect(screen.queryByText(/Failed to save compaction wait budget/)).not.toBeInTheDocument())
  })

  it('keeps a typed turn time limit after a failed write and retries it on the next blur', async () => {
    seedMc({ agent: { chat_turn_timeout_secs: 3600 } })
    rejectOnce(patchConfigMock)
    wrap('advanced')
    const input = await screen.findByRole('spinbutton', { name: 'Turn Time Limit (seconds)' })
    await waitFor(() => expect(input).toHaveValue(3600))
    fireEvent.change(input, { target: { value: '7200' } })
    fireEvent.blur(input)
    expect(await screen.findByText(/Failed to save turn time limit/)).toBeInTheDocument()
    await waitFor(() => expect(input).not.toBeDisabled())
    expect(input).toHaveValue(7200)
    patchConfigMock.mockClear()
    fireEvent.focus(input)
    fireEvent.blur(input)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('agent.chat_turn_timeout_secs', 7200))
    // The retry landed, so its failure banner goes.
    await waitFor(() => expect(screen.queryByText(/Failed to save turn time limit/)).not.toBeInTheDocument())
  })
})

describe('ChatPanel — typed numbers with no Save button', () => {
  it.each([
    ['Turn Time Limit (seconds)', 'advanced', 'agent.chat_turn_timeout_secs', 7200],
    ['Compaction Time Limit (seconds)', 'advanced', 'session.compact_wait_secs', 600],
    ['Completion event characters', 'advanced', 'agent.completion_keep_chars', 8000],
    ['Soft-stop budget (seconds)', 'composer', 'agent.soft_stop_budget_secs', 12],
  ] as const)('saves %s on Enter, once', async (label, tab, path, value) => {
    wrap(tab)
    const input = await settledInput(label)
    input.focus()
    fireEvent.change(input, { target: { value: String(value) } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(path, value))
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['Completion event characters', 'advanced', 'agent.completion_keep_chars', 8000],
    ['Soft-stop budget (seconds)', 'composer', 'agent.soft_stop_budget_secs', 12],
  ] as const)('saves %s only when edited, and locks it while the save runs', async (label, tab, path, value) => {
    let failSave!: (err: Error) => void
    patchConfigMock.mockImplementationOnce(() => new Promise((_resolve, reject) => { failSave = reject }))
    wrap(tab)
    const input = await settledInput(label)
    const enter = () => { input.focus(); fireEvent.keyDown(input, { key: 'Enter' }) }
    enter() // untouched: a save here would be the first call below
    fireEvent.change(input, { target: { value: String(value) } })
    enter()
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(input).toBeDisabled())
    failSave(new Error('boom'))
    await screen.findByText(/Failed to save/)
    await waitFor(() => expect(input).toBeEnabled())
    expect(input).toHaveValue(value)
    enter() // the failed edit goes again
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(input).toBeEnabled())
    enter() // saved: nothing left to send
    fireEvent.change(input, { target: { value: String(value + 1) } })
    enter()
    await waitFor(() => expect(patchConfigMock).toHaveBeenLastCalledWith(path, value + 1))
    expect(patchConfigMock.mock.calls).toEqual([[path, value], [path, value], [path, value + 1]])
  })

  it('leaves the Enter that commits an IME composition to the IME', async () => {
    wrap('advanced')
    const input = await settledInput('Turn Time Limit (seconds)')
    input.focus()
    fireEvent.compositionStart(input)
    fireEvent.change(input, { target: { value: '7200' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(input).toHaveFocus()
    expect(patchConfigMock).not.toHaveBeenCalled()
  })
})

describe('ChatPanel — Subagents', () => {
  it('PATCHes the completion-keep mode on selection', async () => {
    wrap('advanced')
    const opts = await openSelect('Completion Event Truncation')
    expect(opts.map(o => o.textContent)).toEqual([
      'Head (preserve start of stream)',
      'Tail (preserve end / final summary)',
      'Both (head + tail with truncation marker)',
    ])
    fireEvent.click(opts[1])
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('agent.completion_keep', 'tail'))
  })

  it('surfaces a failed completion-keep-mode write', async () => {
    rejectOnce(patchConfigMock)
    wrap('advanced')
    await pickOption('Completion Event Truncation', 2)
    expect(await screen.findByText(/Failed to save completion-keep mode/)).toBeInTheDocument()
  })

  it('shows the stored completion-keep characters in the first commit that enables the input', async () => {
    // Same render-phase seed as the soft-stop budget: the first enabled commit
    // already carries the served number, never an empty frame.
    const commits: { enabled: boolean; value: string }[] = []
    wrap('advanced', {
      onCommit: () => {
        const input = screen.queryByLabelText('Completion event characters') as HTMLInputElement | null
        if (input) commits.push({ enabled: !input.disabled, value: input.value })
      },
    })
    await settledInput('Completion event characters')
    const first = commits.find(c => c.enabled)
    expect(first).toEqual({ enabled: true, value: '3000' })
  })

  it('keeps the typed completion-keep characters when the write fails', async () => {
    rejectOnce(patchConfigMock)
    wrap('advanced')
    const input = await settledInput('Completion event characters')
    await waitFor(() => expect(input.value).toBe('3000'))
    fireEvent.change(input, { target: { value: '8000' } })
    fireEvent.blur(input)
    expect(await screen.findByText(/Failed to save completion-keep characters/)).toBeInTheDocument()
    // The failed number stays to retry, not the stored 3000.
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(1))
    expect(input.value).toBe('8000')
  })
})

describe('ChatPanel — per-role models', () => {
  it.each([
    ['Background Model', 'agent.role_models.background'],
    ['Subagent Model', 'agent.role_models.subagent'],
  ])('%s PATCHes its own config path', async (label, path) => {
    wrap('models')
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect(label)
    fireEvent.click(screen.getByRole('option', { name: 'claude-opus-4.8' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(path, 'claude-opus-4.8'))
  })

  it.each([['Background Model'], ['Subagent Model']])(
    '%s surfaces a failed write',
    async label => {
      rejectOnce(patchConfigMock)
      wrap('models')
      await waitFor(() => expect(modelsMock).toHaveBeenCalled())
      await openSelect(label)
      fireEvent.click(screen.getByRole('option', { name: 'claude-haiku-4.5' }))
      expect(await screen.findByText(/Failed to save role model/)).toBeInTheDocument()
    }
  )

  it('labels the unset role model as the provider default', async () => {
    // Deliberately NOT the chat row's 'Default (auto)': a role on auto lets the
    // provider pick and never inherits agent.model (RoleModels.resolve_model),
    // so sharing that label claimed an inheritance that does not exist.
    wrap('models')
    const opts = await openSelect('Background Model')
    expect(opts.map(o => o.textContent)).toEqual([
      'Auto (provider picks)',
      'claude-opus-4.8',
      'claude-haiku-4.5',
    ])
  })

  it('keeps the chat row on its own "Default (auto)" spelling', async () => {
    // The two spellings are the whole point of the split — if the role label
    // ever leaks into the chat picker, the panel is back to implying that
    // per-role work inherits the global default.
    wrap('models')
    const opts = await openSelect('Default Model')
    expect(opts.map(o => o.textContent)).toContain('Default (auto)')
    expect(opts.map(o => o.textContent)).not.toContain('Auto (provider picks)')
  })

  it('keeps a pinned role model selectable when the backend stops listing it', async () => {
    // Dropping it would move the select to a foreign value, and the resulting
    // change event would overwrite the operator's pin.
    seedMc({ agent: { role_models: { background: 'claude-opus-4.7-retired' } } })
    wrap('models')
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    const opts = await openSelect('Background Model')
    expect(opts.map(o => o.textContent)).toContain('claude-opus-4.7-retired')
    expect(patchConfigMock).not.toHaveBeenCalled()
  })
})

describe('ChatPanel — per-role reasoning effort', () => {
  it.each([
    ['Background Effort', 'background', 'agent.role_efforts.background'],
    ['Subagent Effort', 'subagent', 'agent.role_efforts.subagent'],
  ])('%s PATCHes its own config path once the role model can reason', async (label, role, path) => {
    seedMc({ agent: { role_models: { [role]: 'claude-opus-4.8' } } })
    wrap('models')
    await openSelect(label)
    fireEvent.click(screen.getByRole('option', { name: 'High' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(path, 'high'))
  })

  it.each([
    ['Background Effort', 'background'],
    ['Subagent Effort', 'subagent'],
  ])('%s surfaces a failed write', async (label, role) => {
    seedMc({ agent: { role_models: { [role]: 'claude-opus-4.8' } } })
    rejectOnce(patchConfigMock)
    wrap('models')
    await openSelect(label)
    fireEvent.click(screen.getByRole('option', { name: 'Max' }))
    expect(await screen.findByText(/Failed to save role effort/)).toBeInTheDocument()
  })

  it.each([['Background Effort'], ['Subagent Effort']])(
    '%s is inert while the role inherits a non-reasoning chat default',
    async label => {
      // Role model 'auto' resolves to the chat default, which is 'auto' here —
      // not reasoning-capable, so the row stays visible but cannot be opened.
      wrap('models')
      const trigger = await screen.findByRole('combobox', { name: label })
      await waitFor(() => expect(trigger).toHaveAttribute('data-disabled'))
      fireEvent.click(trigger)
      expect(screen.queryAllByRole('listbox').filter(l => !l.closest('nav'))).toHaveLength(0)
      expect(patchConfigMock).not.toHaveBeenCalled()
    }
  )

  it('enables the role effort row from the chat default when the role is on auto', async () => {
    // The gate reads the RESOLVED model: no pin, so the chat default decides.
    seedMc({ agent: { model: 'claude-opus-4.8' } })
    wrap('models')
    await openSelect('Background Effort')
    fireEvent.click(screen.getByRole('option', { name: 'Low' }))
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('agent.role_efforts.background', 'low')
    )
  })
})

describe('ChatPanel — Optimize prompt model and effort', () => {
  it.each([
    ['Optimize Prompt Model', 'claude-opus-4.8', 'agent.role_models.optimizer', 'claude-opus-4.8'],
    ['Optimize Prompt Effort', 'High', 'agent.role_efforts.optimizer', 'high'],
  ])('%s PATCHes its own config path', async (label, option, path, value) => {
    // A reasoning-capable Background model, so the effort row is live unset.
    seedMc({ agent: { role_models: { background: 'claude-opus-4.8' } } })
    wrap('composer')
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect(label)
    fireEvent.click(await screen.findByRole('option', { name: option }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(path, value))
  })

  it.each([
    ['Optimize Prompt Model', 'Same as Background (claude-sonnet-4.6)'],
    ['Optimize Prompt Effort', 'Same as Background (Low)'],
  ])(
    '%s labels its unset value with what the gateway resolves: %s',
    async (label, unsetLabel) => {
      // The Background and Default rows say Opus; the gateway's resolver answers
      // for the optimizer session (a template pin here), and the label follows it.
      seedMc({ agent: { model: 'claude-opus-4.8', role_models: { background: 'claude-opus-4.8' } } })
      inheritForOptimizer('claude-sonnet-4.6', 'low')
      wrap('composer')
      await waitFor(() => expect(screen.getByRole('combobox', { name: label })).toHaveTextContent(unsetLabel))
      const opts = await openSelect(label)
      expect(opts[0].textContent).toBe(unsetLabel)
    }
  )

  it.each([
    ['Optimize Prompt Model', 'Same as Background (Auto)'],
    ['Optimize Prompt Effort', 'Same as Background (Model default)'],
  ])('%s reads %s while nothing is inherited', async (label, unsetLabel) => {
    wrap('composer')
    await waitFor(() => expect(screen.getByRole('combobox', { name: label })).toHaveTextContent(unsetLabel))
  })

  it('saves Optimize Prompt Instructions to its own config path', async () => {
    seedMc()
    wrap('composer')
    const box = await screen.findByLabelText('Optimize Prompt Instructions')
    await waitFor(() => expect(box).not.toBeDisabled())
    expect(box).toHaveValue(OPTIMIZER_PROMPT.default_instructions)
    fireEvent.change(box, { target: { value: 'One short paragraph.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('agent.optimizer_instructions', 'One short paragraph.')
    )
  })

  it('takes the saved instructions from the PATCH reply when the config re-read fails', async () => {
    seedMc()
    wrap('composer')
    const box = await screen.findByLabelText('Optimize Prompt Instructions')
    await waitFor(() => expect(box).not.toBeDisabled())
    patchConfigMock.mockImplementation((() => Promise.resolve({
      ...BASE_MC, agent: { ...BASE_MC.agent, optimizer_instructions: 'Custom rules.' },
    })) as never)
    kirocrewConfigMock.mockImplementation(() => Promise.reject(new Error('gateway restarting')))
    fireEvent.change(box, { target: { value: 'Custom rules.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled())
    fireEvent.click(screen.getByRole('button', { name: 'Fill with default text' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenLastCalledWith('agent.optimizer_instructions', ''))
  })

  it('shows a failed Optimize prompt resolver read in the load-error banner, whose Retry re-asks it', async () => {
    agentResolvedModelMock.mockImplementation((agent: string) =>
      agent === OPTIMIZER_AGENT ? Promise.reject(new Error('gateway restarting')) : Promise.resolve({ model: '', pinned: false }))
    wrap('composer')
    expect(await screen.findByText(i18nT('pages.settings.chatPanel.failed_to_load_config'))).toBeInTheDocument()
    const asked = optimizerResolverCalls()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.chatPanel.retry') }))
    await waitFor(() => expect(optimizerResolverCalls()).toBeGreaterThan(asked))
  })

  it('replaces Optimize Prompt Instructions with the load error when the first read fails', async () => {
    optimizerInstructionsMock.mockImplementation(() => Promise.reject(new Error('gateway restarting')))
    wrap('composer')
    expect(await screen.findByText(i18nT('pages.settings.chatPanel.failed_to_load_optimize_prompt_instructions'))).toBeInTheDocument()
    expect(screen.queryByLabelText('Optimize Prompt Instructions')).toBeNull()
    // The Composer page's soft-stop draft stays on screen, so the notice offers no hand-off.
    expect(screen.queryByText(i18nT('components.askAgent.ask_the_agent'))).toBeNull()
  })
})

describe('ChatPanel — About You and Power', () => {
  it('PATCHes the technical comfort level', async () => {
    wrap('aboutyou')
    await pickOption('Technical Comfort', 2)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith(
        'dashboard.user_technical_level',
        'somewhat-technical'
      )
    )
  })

  it('surfaces a failed profile write', async () => {
    rejectOnce(patchConfigMock)
    wrap('aboutyou')
    await pickOption('Technical Comfort', 1)
    expect(await screen.findByText(/Failed to save profile/)).toBeInTheDocument()
  })

  it('PATCHes the prevent-sleep flag', async () => {
    wrap('advanced')
    fireEvent.click(await settledSwitch('Prevent sleep while running'))
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('dashboard.prevent_sleep', true)
    )
  })

  it('reflects a stored prevent-sleep flag and turns it back off', async () => {
    seedMc({ dashboard: { prevent_sleep: true } })
    wrap('advanced')
    const sw = await settledSwitch('Prevent sleep while running')
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    fireEvent.click(sw)
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('dashboard.prevent_sleep', false)
    )
  })

  it('surfaces a failed prevent-sleep write', async () => {
    rejectOnce(patchConfigMock)
    wrap('advanced')
    fireEvent.click(await settledSwitch('Prevent sleep while running'))
    expect(await screen.findByText(/Failed to save dashboard config/)).toBeInTheDocument()
  })
})

describe('ChatPanel — optimistic model selection (#6848)', () => {
  /** A patchConfig that stays pending until `release()` is called. */
  function pendingPatch() {
    let release!: () => void
    patchConfigMock.mockImplementationOnce(
      () => new Promise(res => { release = () => res({}) }) as never
    )
    return () => release()
  }

  /**
   * Answer the held PATCH and wait until that save has settled. The stubbed
   * gateway still serves the seeded config, so the re-read that ends the save
   * takes the picked value off the trigger again.
   */
  async function settle(release: () => void, trigger: HTMLElement, picked: string) {
    release()
    await waitFor(() => expect(trigger).not.toHaveTextContent(picked))
  }

  it.each([
    ['Default Model', 'claude-opus-4.8'],
    ['Background Model', 'claude-opus-4.8'],
    ['Subagent Model', 'claude-opus-4.8'],
    ['Fallback model', 'claude-opus-4.8'],
  ])('%s shows the picked value immediately, before the PATCH settles', async (label, model) => {
    const release = pendingPatch()
    wrap('models')
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect(label)
    fireEvent.click(screen.getByRole('option', { name: model }))
    // The PATCH is still in flight — the trigger must already show the choice.
    const trigger = screen.getByRole('combobox', { name: label })
    await waitFor(() => expect(trigger).toHaveTextContent(model))
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
    await settle(release, trigger, model)
  })

  it('shows a picked reasoning effort immediately, before the PATCH settles', async () => {
    seedMc({ agent: { model: 'claude-opus-4.8' } })
    const release = pendingPatch()
    wrap('models')
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect('Default Reasoning Effort')
    fireEvent.click(screen.getByRole('option', { name: 'High' }))
    const trigger = screen.getByRole('combobox', { name: 'Default Reasoning Effort' })
    await waitFor(() => expect(trigger).toHaveTextContent('High'))
    expect(patchConfigMock).toHaveBeenCalledTimes(1)
    await settle(release, trigger, 'High')
  })

  it('rolls the selector back to the server value when the PATCH fails', async () => {
    rejectOnce(patchConfigMock)
    wrap('models')
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect('Default Model')
    fireEvent.click(screen.getByRole('option', { name: 'claude-haiku-4.5' }))
    expect(await screen.findByText(/Failed to save default model/)).toBeInTheDocument()
    const trigger = screen.getByRole('combobox', { name: 'Default Model' })
    await waitFor(() => expect(trigger).toHaveTextContent('Default (auto)'))
    expect(trigger).not.toHaveTextContent('claude-haiku-4.5')
  })

  it('rolls a role model back when the PATCH fails', async () => {
    seedMc({ agent: { role_models: { background: 'claude-opus-4.8' } } })
    rejectOnce(patchConfigMock)
    wrap('models')
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect('Background Model')
    fireEvent.click(screen.getByRole('option', { name: 'claude-haiku-4.5' }))
    expect(await screen.findByText(/Failed to save role model/)).toBeInTheDocument()
    const trigger = screen.getByRole('combobox', { name: 'Background Model' })
    await waitFor(() => expect(trigger).toHaveTextContent('claude-opus-4.8'))
  })
})

describe('ChatPanel — page structure', () => {
  it.each([
    ['models', ['Background', 'Subagents', 'Rate-limit fallback', 'Content-filter fallback']],
    ['advanced', ['Power', 'Context', 'Subagents']],
  ])('%s exposes its group titles as headings', async (sub, titles) => {
    wrap(sub)
    for (const title of titles) {
      expect(await screen.findByRole('heading', { name: title })).toBeInTheDocument()
    }
  })

  // Each rail page is its own scroll, so its first card must rise at once and
  // the rest follow in page order. Ordinals carried over from the pre-rail
  // single scroll left a page blank for index*60ms after a rail click.
  it.each(['transcript', 'composer', 'sessions', 'sidepanel', 'models', 'aboutyou', 'advanced'])(
    '%s staggers its cards from zero in page order',
    async sub => {
      const { container } = wrap(sub)
      await waitFor(() =>
        expect(container.querySelectorAll('.animate-rise').length).toBeGreaterThan(0)
      )
      const delays = [...container.querySelectorAll<HTMLElement>('.animate-rise')].map(
        el => el.style.animationDelay
      )
      expect(delays).toEqual(delays.map((_, i) => (i === 0 ? '' : `${i * SETTINGS_CARD_STAGGER_MS}ms`)))
    }
  )
})
