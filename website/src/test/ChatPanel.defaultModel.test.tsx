// SettingsSelect wraps Radix Select, which needs pointer APIs jsdom lacks —
// use the same lightweight mock the SettingsSelect unit tests use so options
// are real role="option" nodes.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

const { patchConfigMock, kirocrewConfigMock, modelsMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn(() => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() =>
    Promise.resolve({ agent: { model: 'auto', reasoning_effort: '' } })
  ),
  modelsMock: vi.fn(() =>
    Promise.resolve([
      { model_name: 'auto', description: 'Default' },
      { model_name: 'claude-opus-4.8', description: 'Opus' },
      { model_name: 'claude-haiku-4.5', description: 'Haiku' },
    ])
  ),
}))

vi.mock('../api/client', () => ({
  api: {
    dashboardConfig: () => Promise.resolve({ restore_sessions: false, restore_window_minutes: 30, merge_queued_messages: false, widget_density: 'more' }),
    kirocrewConfig: kirocrewConfigMock,
    models: modelsMock,
    patchConfig: patchConfigMock,
    updateDashboardConfig: () => Promise.resolve({}),
    tipsStatus: () => Promise.resolve({ enabled_config: true, opted_out: false }),
    tipsFeedback: () => Promise.resolve({ ok: true }),
    // The panel reads the feature-video cache on mount. Downloads OFF here, so
    // the readout renders its policy line and no button -- these files measure
    // other settings, and a live control would put a stray button in their reach.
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

// ChatPanel reads the active slot from redux to name the session on its
// feature-video calls, so these renders need a store. A FRESH one per file,
// not the app singleton: a shared store would carry `activeSlot` across suites.
import { createTestStore } from './helpers'

function wrap(ui: React.ReactElement, sub = 'models') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<MemoryRouter initialEntries={[`/settings?tab=chat&sub=${sub}`]}><Provider store={createTestStore()}><QueryClientProvider client={qc}><UIModeProvider>{ui}</UIModeProvider></QueryClientProvider></Provider></MemoryRouter>)
}

const seed = (agent: Record<string, unknown>) =>
  kirocrewConfigMock.mockImplementation(() => Promise.resolve({ agent }) as never)

/** Open a SettingsSelect by label and return its option nodes.
 *  Waits for the control to leave its loading-disabled state first — the
 *  trigger exists (inert) while the config query is still in flight. */
async function openSelect(label: string) {
  const trigger = await screen.findByRole('combobox', { name: label })
  await waitFor(() => expect(trigger).not.toHaveAttribute('data-disabled'))
  fireEvent.click(trigger)
  // The settings rail is also a listbox of options; count only the dropdown's.
  return screen.getAllByRole('option').filter(o => !o.closest('nav'))
}

/** Assert a SettingsSelect is inert: it stays closed when clicked. */
async function expectSelectInert(label: string) {
  const trigger = await screen.findByRole('combobox', { name: label })
  await waitFor(() => expect(trigger).toHaveAttribute('data-disabled'))
  fireEvent.click(trigger)
  expect(screen.queryAllByRole('option').filter(o => !o.closest('nav'))).toHaveLength(0)
  return trigger
}

describe('ChatPanel — default model', () => {
  beforeEach(() => {
    patchConfigMock.mockClear()
    seed({ model: 'auto', reasoning_effort: '' })
  })

  it('renders the Model section with both controls', async () => {
    wrap(<ChatPanel />)
    expect(await screen.findByText('Model')).toBeInTheDocument()
    expect(await screen.findByRole('combobox', { name: 'Default Model' })).toBeInTheDocument()
    expect(
      await screen.findByRole('combobox', { name: 'Default Reasoning Effort' })
    ).toBeInTheDocument()
  })

  it('lists the models the backend advertises', async () => {
    wrap(<ChatPanel />)
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    const opts = await openSelect('Default Model')
    const labels = opts.map(o => o.textContent)
    expect(labels).toContain('Default (auto)')
    expect(labels).toContain('claude-opus-4.8')
  })

  it('PATCHes agent.model on selection', async () => {
    wrap(<ChatPanel />)
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect('Default Model')
    fireEvent.click(screen.getByRole('option', { name: 'claude-opus-4.8' }))
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('agent.model', 'claude-opus-4.8')
    )
  })

  it('shows the stored model in the trigger', async () => {
    seed({ model: 'claude-opus-4.8', reasoning_effort: '' })
    wrap(<ChatPanel />)
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Default Model' })).toHaveTextContent(
        'claude-opus-4.8'
      )
    )
  })

  it('keeps a stored model selectable when the backend no longer lists it', async () => {
    // A model that dropped off /api/models must stay in the option list —
    // otherwise the select shows a foreign value and a stray change event
    // would silently overwrite the user's stored choice.
    seed({ model: 'claude-opus-4.7-retired', reasoning_effort: '' })
    wrap(<ChatPanel />)
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    const opts = await openSelect('Default Model')
    expect(opts.map(o => o.textContent)).toContain('claude-opus-4.7-retired')
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('treats an empty stored model as the auto default', async () => {
    seed({ model: '', reasoning_effort: '' })
    wrap(<ChatPanel />)
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Default Model' })).toHaveTextContent(
        'Default (auto)'
      )
    )
  })

  it('surfaces an error banner when the write fails', async () => {
    patchConfigMock.mockImplementationOnce(() => Promise.reject(new Error('boom')) as never)
    wrap(<ChatPanel />)
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect('Default Model')
    fireEvent.click(screen.getByRole('option', { name: 'claude-opus-4.8' }))
    expect(await screen.findByText(/Failed to save default model/)).toBeInTheDocument()
  })

  it('names config.local.json when the overlay owns the key, and keeps the stored model', async () => {
    const { ApiError } = await import('../api/apiError')
    const reason = 'agent.model is set in config.local.json, which overrides this setting. Change or remove it there.'
    patchConfigMock.mockImplementationOnce(() => Promise.reject(new ApiError(
      409, reason, JSON.stringify({ error: reason, code: 'config_overlay_owned', overlay_override: true }),
    )) as never)
    wrap(<ChatPanel />)
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect('Default Model')
    fireEvent.click(screen.getByRole('option', { name: 'claude-opus-4.8' }))
    expect(await screen.findByText(`Failed to save default model: ${reason}`)).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Default Model' })).toHaveTextContent('Default (auto)')
    )
  })

  it('keeps a plain failure message unchanged for any other refusal', async () => {
    const { ApiError } = await import('../api/apiError')
    patchConfigMock.mockImplementationOnce(() => Promise.reject(new ApiError(
      409, 'agent.model is already set', JSON.stringify({ error: 'agent.model is already set', code: 'already_set' }),
    )) as never)
    wrap(<ChatPanel />)
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect('Default Model')
    fireEvent.click(screen.getByRole('option', { name: 'claude-opus-4.8' }))
    expect(await screen.findByText('Failed to save default model')).toBeInTheDocument()
  })
})

describe('ChatPanel — default reasoning effort', () => {
  beforeEach(() => {
    patchConfigMock.mockClear()
    seed({ model: 'claude-opus-4.8', reasoning_effort: '' })
  })

  it('offers the model-default sentinel plus every concrete level', async () => {
    wrap(<ChatPanel />)
    const opts = await openSelect('Default Reasoning Effort')
    expect(opts.map(o => o.textContent)).toEqual([
      'Model default',
      'Low',
      'Medium',
      'High',
      'Extra High',
      'Max',
    ])
  })

  it('PATCHes agent.reasoning_effort on selection', async () => {
    wrap(<ChatPanel />)
    await openSelect('Default Reasoning Effort')
    fireEvent.click(screen.getByRole('option', { name: 'Extra High' }))
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith('agent.reasoning_effort', 'xhigh')
    )
  })

  it('clears back to the model default with an empty value, not a sentinel', async () => {
    seed({ model: 'claude-opus-4.8', reasoning_effort: 'high' })
    wrap(<ChatPanel />)
    await openSelect('Default Reasoning Effort')
    fireEvent.click(screen.getByRole('option', { name: 'Model default' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('agent.reasoning_effort', ''))
  })

  it('is inert when the default model cannot reason', async () => {
    // kiro-cli rejects effort on 'auto' and Haiku. The row stays visible but
    // inert with an explanatory hint, rather than vanishing.
    seed({ model: 'auto', reasoning_effort: '' })
    wrap(<ChatPanel />)
    await expectSelectInert('Default Reasoning Effort')
    expect(screen.getByTitle(/pick a specific model to set it/)).toBeInTheDocument()
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('is inert for a non-reasoning concrete model too', async () => {
    seed({ model: 'claude-haiku-4.5', reasoning_effort: '' })
    wrap(<ChatPanel />)
    await expectSelectInert('Default Reasoning Effort')
    expect(screen.getByTitle(/model selected above does not support it/)).toBeInTheDocument()
  })

  it('surfaces an error banner when the write fails', async () => {
    patchConfigMock.mockImplementationOnce(() => Promise.reject(new Error('boom')) as never)
    wrap(<ChatPanel />)
    await openSelect('Default Reasoning Effort')
    fireEvent.click(screen.getByRole('option', { name: 'High' }))
    expect(await screen.findByText(/Failed to save default reasoning effort/)).toBeInTheDocument()
  })
})
