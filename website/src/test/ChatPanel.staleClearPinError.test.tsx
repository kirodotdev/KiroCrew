// Recon 50 probe: a refused "remove the agent's pin" line outlives the notice it was shown in.
// SettingsSelect wraps Radix Select, which needs pointer APIs jsdom lacks.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

const { cfg, kirocrewAgentsMock, agentResolvedModelMock, updateKirocrewAgentMock, patchConfigMock } = vi.hoisted(() => {
  const cfg = { model: 'claude-opus-5.5', effort: '' }
  return {
    cfg,
    kirocrewAgentsMock: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'default' })),
    agentResolvedModelMock: vi.fn(() => Promise.resolve({ model: 'claude-opus-5', pinned: true })),
    updateKirocrewAgentMock: vi.fn(() => Promise.resolve({ ok: true })),
    patchConfigMock: vi.fn((path: string, v: string) => {
      if (path === 'agent.model') cfg.model = v
      if (path === 'agent.reasoning_effort') cfg.effort = v
      return Promise.resolve({})
    }),
  }
})

vi.mock('../api/client', () => ({
  api: {
    dashboardConfig: () => Promise.resolve({ restore_sessions: false, restore_window_minutes: 30, merge_queued_messages: false, widget_density: 'more' }),
    kirocrewConfig: () => Promise.resolve({ agent: { model: cfg.model, reasoning_effort: cfg.effort } }),
    kirocrewAgents: kirocrewAgentsMock,
    agentResolvedModel: agentResolvedModelMock,
    updateKirocrewAgent: updateKirocrewAgentMock,
    models: () => Promise.resolve([
      { model_name: 'auto', description: 'Default' },
      { model_name: 'claude-opus-5.5', description: 'Opus 5.5' },
      { model_name: 'claude-opus-5', description: 'Opus 5' },
    ]),
    patchConfig: patchConfigMock,
    listApps: () => Promise.resolve([]),
    updateDashboardConfig: () => Promise.resolve({}),
    tipsStatus: () => Promise.resolve({ enabled_config: true, opted_out: false }),
    tipsFeedback: () => Promise.resolve({ ok: true }),
    featureVideoStatus: () => Promise.resolve({
      enabled: true, download_enabled: false, release: 'r1',
      cached: 0, total: 0, downloading: null,
    }),
    featureVideoFetchAll: () => Promise.resolve({ ok: true }),
  },
}))

import { ChatPanel } from '../pages/settings/ChatPanel'
import { UIModeProvider } from '../hooks/useUIMode'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'

function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<MemoryRouter initialEntries={['/settings?tab=chat&sub=models']}><Provider store={createTestStore()}><QueryClientProvider client={qc}><UIModeProvider><ChatPanel /></UIModeProvider></QueryClientProvider></Provider></MemoryRouter>)
  return qc
}

const CLEAR_BUTTON = { name: 'Clear its pin' }

async function pick(model: string) {
  fireEvent.click(await screen.findByRole('combobox', { name: 'Default Model' }))
  fireEvent.click(screen.getAllByRole('option', { name: model }).filter(o => !o.closest('nav'))[0])
}

describe('ChatPanel: a refused pin clear does not outlive its notice', () => {
  beforeEach(() => {
    cfg.model = 'claude-opus-5.5'
    cfg.effort = ''
    updateKirocrewAgentMock.mockReset()
    patchConfigMock.mockClear()
    kirocrewAgentsMock.mockImplementation(() => Promise.resolve({ agents: [{ name: 'default', model: 'claude-opus-5' }], default_agent: 'default' }) as never)
    agentResolvedModelMock.mockImplementation(() => Promise.resolve({ model: 'claude-opus-5', pinned: true }) as never)
  })

  it('an old "could not clear" line does not return with the notice when nothing was retried', async () => {
    updateKirocrewAgentMock.mockImplementation(() => Promise.reject(new Error('agent is read-only')) as never)
    wrap()
    await screen.findByTestId('agent-model-pin-notice')
    fireEvent.click(await screen.findByRole('button', CLEAR_BUTTON))
    expect(await screen.findByTestId('agent-model-pin-clear-error')).toBeInTheDocument()
    // The user makes the setting equal the pin: nothing overrides anything, the notice is gone.
    await pick('claude-opus-5')
    await waitFor(() => expect(screen.queryByTestId('agent-model-pin-notice')).toBeNull())
    // They change their mind again: the notice returns for a button nobody has pressed since.
    await pick('claude-opus-5.5')
    await screen.findByTestId('agent-model-pin-notice')
    expect(screen.queryByTestId('agent-model-pin-clear-error')).toBeNull()
  })
})

async function pickEffort(label: string) {
  fireEvent.click(await screen.findByRole('combobox', { name: 'Default Reasoning Effort' }))
  fireEvent.click(screen.getAllByRole('option', { name: label }).filter(o => !o.closest('nav'))[0])
}

describe('ChatPanel: a refused effort-pin clear does not outlive its notice', () => {
  beforeEach(() => {
    cfg.model = 'claude-opus-5.5'
    cfg.effort = 'medium'
    updateKirocrewAgentMock.mockReset()
    kirocrewAgentsMock.mockImplementation(() => Promise.resolve({ agents: [{ name: 'default', model: '', reasoning_effort: 'high' }], default_agent: 'default' }) as never)
    agentResolvedModelMock.mockImplementation(() => Promise.resolve({ model: 'claude-opus-5.5', pinned: false, reasoning_effort: 'high', effort_pinned: true }) as never)
  })

  it('an old "could not clear" line does not return with the notice when nothing was retried', async () => {
    updateKirocrewAgentMock.mockImplementation(() => Promise.reject(new Error('agent is read-only')) as never)
    wrap()
    await screen.findByTestId('agent-effort-pin-notice')
    fireEvent.click(await screen.findByRole('button', { name: "Clear the agent's effort pin" }))
    expect(await screen.findByTestId('agent-effort-pin-clear-error')).toBeInTheDocument()
    await pickEffort('High')
    await waitFor(() => expect(screen.queryByTestId('agent-effort-pin-notice')).toBeNull())
    await pickEffort('Medium')
    await screen.findByTestId('agent-effort-pin-notice')
    expect(screen.queryByTestId('agent-effort-pin-clear-error')).toBeNull()
  })
})
