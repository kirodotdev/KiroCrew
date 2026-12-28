/**
 * Settings > Chat > Advanced, Context card: the background compaction switch
 * (`session.background_compaction`), right below Auto-compact threshold.
 *
 * The claims: the switch is on when nothing is stored and off only for a stored
 * false; it sits directly below the Auto-compact threshold row; a click saves the
 * new value through the config API; a failed save says so and shows the stored
 * value again.
 */

// SettingsSelect wraps Radix Select, whose portalled listbox jsdom cannot open.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'

const { kirocrewConfigMock, patchConfigMock } = vi.hoisted(() => ({
  kirocrewConfigMock: vi.fn(),
  patchConfigMock: vi.fn(() => Promise.resolve({})),
}))

vi.mock('../api/client', () => ({
  api: {
    dashboardConfig: () => Promise.resolve({
      restore_sessions: false, restore_window_minutes: 30, merge_queued_messages: false,
      default_memory_mode: 'persistent', widget_density: 'more', verbosity: 'default',
      quick_send: false, session_grid: false, tail_fork_enabled: false, link_previews: false,
      mcp_app_panel: false, folder_suggestions_enabled: true,
    }),
    updateDashboardConfig: () => Promise.resolve({}),
    kirocrewConfig: kirocrewConfigMock,
    kirocrewAgents: () => Promise.resolve({ agents: [], default_agent: 'default' }),
    agentResolvedModel: () => Promise.resolve({ model: '', pinned: false }),
    patchConfig: patchConfigMock,
    models: () => Promise.resolve([{ model_name: 'auto', description: 'Default' }]),
    voiceConfig: () => Promise.resolve({ enabled: false, voice: 'Ruth', engine: 'neural', rate: '100%', autoSpeak: false, aws_profile: '', region: '' }),
    sttConfig: () => Promise.resolve({ enabled: false, provider: '', model: '', available: false, streaming: false, transcribe_region: '', transcribe_profile: '', language_code: 'en-US', models: {}, language_codes: [] }),
    updateVoiceConfig: () => Promise.resolve({}),
    updateSttConfig: () => Promise.resolve({}),
    tipsStatus: () => Promise.resolve({ enabled_config: true, opted_out: false }),
    tipsFeedback: () => Promise.resolve({ ok: true }),
    featureVideoStatus: () => Promise.resolve({
      enabled: true, download_enabled: false, release: 'r1', cached: 0, total: 0, downloading: null,
    }),
    featureVideoFetchAll: () => Promise.resolve({ ok: true }),
  },
}))

import { ChatPanel } from '../pages/settings/ChatPanel'
import { UIModeProvider } from '../hooks/useUIMode'

const SWITCH = 'Compact long chats in the background'
const PATH = 'session.background_compaction'

function seedSession(session: Record<string, unknown>) {
  kirocrewConfigMock.mockImplementation(() => Promise.resolve({
    session: { autocompact_pct: 70, ...session },
    agent: { model: 'auto', reasoning_effort: '', completion_keep: 'head', completion_keep_chars: 3000, soft_stop_budget_secs: 10 },
    dashboard: { user_role: '', user_role_other: '', user_technical_level: '', prevent_sleep: false },
    knowledge: { embed_rate_limit: 120 },
  }) as never)
}

function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={['/settings?tab=chat&sub=advanced']}>
      <Provider store={createTestStore()}>
        <QueryClientProvider client={qc}>
          <UIModeProvider><ChatPanel /></UIModeProvider>
        </QueryClientProvider>
      </Provider>
    </MemoryRouter>,
  )
}

async function settledSwitch() {
  const sw = await screen.findByRole('switch', { name: SWITCH })
  await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
  return sw
}

beforeEach(() => {
  localStorage.clear()
  kirocrewConfigMock.mockReset()
  patchConfigMock.mockReset()
  patchConfigMock.mockImplementation(() => Promise.resolve({}) as never)
  seedSession({})
})

describe('ChatPanel — background compaction switch', () => {
  it('is on when nothing is stored', async () => {
    wrap()
    expect(await settledSwitch()).toHaveAttribute('aria-checked', 'true')
  })

  it('is off for a stored false', async () => {
    seedSession({ background_compaction: false })
    wrap()
    const sw = await settledSwitch()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })

  it('sits directly below the Auto-compact threshold row', async () => {
    const { container } = wrap()
    await settledSwitch()
    const rows = [...container.querySelectorAll('[data-setting-key]')].map(el => el.getAttribute('data-setting-key'))
    const at = rows.indexOf('session.autocompact_pct')
    expect(at).toBeGreaterThanOrEqual(0)
    expect(rows[at + 1]).toBe(PATH)
  })

  it('saves off through the config API', async () => {
    wrap()
    const sw = await settledSwitch()
    // The refetch after the save reads what the server now stores.
    seedSession({ background_compaction: false })
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(PATH, false))
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })

  it('keeps showing a saved value when the refetch after it fails', async () => {
    seedSession({ background_compaction: false })
    wrap()
    const sw = await settledSwitch()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    seedSession({ background_compaction: true })
    kirocrewConfigMock.mockImplementation(() => Promise.reject(new Error('refetch down')))
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(PATH, true))
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
  })

  it('surfaces a failed save and shows the stored value again', async () => {
    patchConfigMock.mockImplementationOnce(() => Promise.reject(new Error('boom')))
    wrap()
    const sw = await settledSwitch()
    fireEvent.click(sw)
    expect(await screen.findByText(/Failed to save background compaction$/)).toBeInTheDocument()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
  })
})
