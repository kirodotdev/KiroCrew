// Settings ▸ Chat ▸ Model ▸ Task kinds: a model and an effort row for each kind of
// work `spawn_run` can name (`task_kind`), written to the owner's
// `agent.role_models.subagent_<kind>` / `agent.role_efforts.subagent_<kind>` pins.
// Built like the Subagent Model and Effort rows; an unset kind defers to them, so
// its unset value reads "Same as Subagent", never the provider's Auto.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import { Provider } from 'react-redux'

const { patchConfigMock, kirocrewConfigMock, modelsMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn(() => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(),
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
    kirocrewAgents: () => Promise.resolve({ agents: [], default_agent: 'default' }),
    agentResolvedModel: () => Promise.resolve({ model: '', pinned: false }),
    models: modelsMock,
    patchConfig: patchConfigMock,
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
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { createTestStore } from './helpers'

const KINDS = [
  ['Coding', 'coding'],
  ['Research', 'research'],
  ['Writing', 'writing'],
  ['Review', 'review'],
] as const

function seedAgent(agent: Record<string, unknown> = {}) {
  kirocrewConfigMock.mockImplementation(() =>
    Promise.resolve({ agent: { model: 'auto', reasoning_effort: '', ...agent } })
  )
}

function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={['/settings?tab=chat&sub=models']}>
      <Provider store={createTestStore()}>
        <QueryClientProvider client={qc}>
          <UIModeProvider><ChatPanel /></UIModeProvider>
        </QueryClientProvider>
      </Provider>
    </MemoryRouter>
  )
}

/** The open dropdown's listbox: the settings rail is also a listbox. */
const dropdown = () => screen.getAllByRole('listbox').find(l => !l.closest('nav'))!
/** The open dropdown's option labels, read fresh each call. */
const optionTexts = () => within(dropdown()).getAllByRole('option').map(o => o.textContent)

/** Open a SettingsSelect by label once it is interactive; returns its options. */
async function openSelect(label: string) {
  const trigger = await screen.findByRole('combobox', { name: label })
  await waitFor(() => expect(trigger).not.toHaveAttribute('data-disabled'))
  fireEvent.click(trigger)
  return within(dropdown()).getAllByRole('option')
}

/** Open *label* and click option *name* once the model list has drawn it. */
async function pickOption(label: string, name: string) {
  await openSelect(label)
  fireEvent.click(await within(dropdown()).findByRole('option', { name }))
}

beforeEach(() => {
  patchConfigMock.mockReset()
  patchConfigMock.mockImplementation(() => Promise.resolve({}))
  seedAgent()
})

describe('ChatPanel — task-kind model and effort rows', () => {
  it('draws the Task kinds group after the Subagents rows', async () => {
    wrap()
    const heading = await screen.findByRole('heading', { name: 'Task kinds' })
    const subagentEffort = await screen.findByRole('combobox', { name: 'Subagent Effort' })
    expect(subagentEffort.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    for (const [label] of KINDS) {
      const model = await screen.findByRole('combobox', { name: `${label} Model` })
      const effort = await screen.findByRole('combobox', { name: `${label} Effort` })
      expect(heading.compareDocumentPosition(model) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(model.compareDocumentPosition(effort) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
  })

  it.each(KINDS)('%s Model PATCHes agent.role_models.subagent_%s', async (label, kind) => {
    wrap()
    await pickOption(`${label} Model`, 'claude-opus-4.8')
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith(`agent.role_models.subagent_${kind}`, 'claude-opus-4.8')
    )
  })

  it.each(KINDS)('%s Effort PATCHes agent.role_efforts.subagent_%s once its model can reason', async (label, kind) => {
    seedAgent({ role_models: { [`subagent_${kind}`]: 'claude-opus-4.8' } })
    wrap()
    await openSelect(`${label} Effort`)
    fireEvent.click(screen.getByRole('option', { name: 'High' }))
    await waitFor(() =>
      expect(patchConfigMock).toHaveBeenCalledWith(`agent.role_efforts.subagent_${kind}`, 'high')
    )
  })

  it('labels an unset kind as following the Subagent rows, not the provider', async () => {
    seedAgent({ role_models: { subagent_coding: 'claude-opus-4.8' } })
    wrap()
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    const research = await screen.findByRole('combobox', { name: 'Research Model' })
    await waitFor(() => expect(research).toHaveTextContent('Same as Subagent'))
    await openSelect('Research Model')
    await waitFor(() => expect(optionTexts()).toEqual(['Same as Subagent', 'claude-opus-4.8', 'claude-haiku-4.5']))
    expect(optionTexts()).not.toContain('Auto (provider picks)')
    fireEvent.click(within(dropdown()).getAllByRole('option')[1])
    fireEvent.click(screen.getByRole('combobox', { name: 'Coding Effort' }))
    const levels = within(screen.getAllByRole('listbox').find(l => !l.closest('nav'))!).getAllByRole('option')
    expect(levels[0].textContent).toBe('Same as Subagent')
    // The Subagent row itself keeps its own wording.
    expect(screen.getByRole('combobox', { name: 'Subagent Model' })).toHaveTextContent('Auto (provider picks)')
  })

  it('writes the unset values back: auto for a model, empty for an effort', async () => {
    seedAgent({
      role_models: { subagent_review: 'claude-opus-4.8' },
      role_efforts: { subagent_review: 'high' },
    })
    wrap()
    await pickOption('Review Effort', 'Same as Subagent')
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('agent.role_efforts.subagent_review', ''))
    // Before the model list arrives the picker lists only the pinned id, so the reset is picked by name.
    await openSelect('Review Model')
    await waitFor(() => expect(optionTexts()[0]).toBe('Same as Subagent'))
    fireEvent.click(within(dropdown()).getByRole('option', { name: 'Same as Subagent' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('agent.role_models.subagent_review', 'auto'))
  })

  it('keeps a kind effort row inert while the kind follows a Subagent row that cannot reason', async () => {
    wrap()
    const trigger = await screen.findByRole('combobox', { name: 'Writing Effort' })
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Subagent Model' })).not.toHaveAttribute('data-disabled'))
    expect(trigger).toHaveAttribute('data-disabled')
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('enables a kind effort row from the Subagent Model when the kind is unset', async () => {
    seedAgent({ role_models: { subagent: 'claude-opus-4.8' } })
    wrap()
    await openSelect('Writing Effort')
    fireEvent.click(screen.getByRole('option', { name: 'Low' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('agent.role_efforts.subagent_writing', 'low'))
  })

  it('surfaces a failed kind model write', async () => {
    patchConfigMock.mockImplementationOnce(() => Promise.reject(new Error('boom')))
    wrap()
    await pickOption('Coding Model', 'claude-haiku-4.5')
    expect(await screen.findByText(/Failed to save role model/)).toBeInTheDocument()
  })

  it('keeps a pinned kind model selectable when the backend stops listing it', async () => {
    seedAgent({ role_models: { subagent_research: 'claude-opus-4.7-retired' } })
    wrap()
    await waitFor(() => expect(modelsMock).toHaveBeenCalled())
    await openSelect('Research Model')
    await waitFor(() => expect(optionTexts()).toContain('claude-opus-4.7-retired'))
    expect(patchConfigMock).not.toHaveBeenCalled()
  })
})

describe('Settings search — task-kind rows', () => {
  it.each(KINDS)('indexes the %s rows on Chat > Model with their config keys', (label, kind) => {
    for (const [part, root] of [['model', 'role_models'], ['effort', 'role_efforts']] as const) {
      const entry = SETTINGS_REGISTRY.find(e => e.id === `chat.${kind}-${part}`)
      expect(entry).toMatchObject({
        label: `${label} ${part === 'model' ? 'Model' : 'Effort'}`,
        tab: 'chat',
        type: 'select',
        params: { sub: 'models' },
        configKey: `agent.${root}.subagent_${kind}`,
      })
      // The tip says a pin reaches only a subagent started with that kind, and
      // that an unset kind on a light run takes the light helper pins first.
      expect(entry?.hint).toContain(`started with the ${label} task kind`)
      expect(entry?.hint).toContain('or the light helper pins on a light run')
    }
  })
})
