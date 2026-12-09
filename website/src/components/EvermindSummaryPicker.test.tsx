/**
 * The Evermind chat's "Summaries: <model>" picker beside the composer's model
 * chip: drawn only on the `evermind` slot while Evermind is enabled, it writes
 * `agent.role_models.evermind` -- the setting Settings > Evermind edits -- and
 * the two stay in step through the shared config cache.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../test/helpers'

vi.mock('@radix-ui/react-dropdown-menu', async () => await import('../test/__mocks__/@radix-ui/react-dropdown-menu'))
vi.mock('@radix-ui/react-select', async () => await import('../test/__mocks__/@radix-ui/react-select'))

const api = vi.hoisted(() => ({
  evermind: vi.fn(),
  kirocrewConfig: vi.fn(),
  patchConfig: vi.fn(),
  models: vi.fn(),
  evermindView: vi.fn(),
  chatSlots: vi.fn(),
}))
vi.mock('../api/client', () => ({ api }))

import { EvermindSummaryPicker } from './EvermindSummaryPicker'
import { EvermindPanel } from '../pages/settings/EvermindPanel'

const INFO = { enabled: true, slot_exists: true, messages: 3, pending_summaries: 0, view_bytes: 0, view_lines: 0, summary_model: 'auto' }
let cfg: { agent: { role_models: Record<string, string> } }

function renderTree(ui: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}><Provider store={createTestStore({})}>{ui}</Provider></QueryClientProvider>,
  )
}

beforeEach(() => {
  cfg = { agent: { role_models: { evermind: '' } } }
  api.evermind.mockResolvedValue(INFO)
  api.kirocrewConfig.mockImplementation(() => Promise.resolve(structuredClone(cfg)))
  api.patchConfig.mockImplementation((path: string, value: string) => {
    if (path === 'agent.role_models.evermind') cfg.agent.role_models.evermind = value
    return Promise.resolve({})
  })
  api.models.mockResolvedValue([{ model_name: 'auto' }, { model_name: 'model-small' }, { model_name: 'model-large' }])
  api.evermindView.mockResolvedValue({ count: 0, lines: [] })
  api.chatSlots.mockResolvedValue([])
})
afterEach(() => vi.clearAllMocks())

const chip = () => screen.findByTestId('composer-evermind-summary-chip')

describe('composer — Evermind summary model picker', () => {
  it('renders nothing on any other slot, and reads nothing', async () => {
    renderTree(<EvermindSummaryPicker slotKey="k1" />)
    expect(screen.queryByTestId('composer-evermind-summary-chip')).toBeNull()
    expect(api.evermind).not.toHaveBeenCalled()
  })

  it('renders nothing on the evermind slot while Evermind is disabled', async () => {
    api.evermind.mockResolvedValue({ ...INFO, enabled: false })
    renderTree(<EvermindSummaryPicker slotKey="evermind" />)
    await waitFor(() => expect(api.evermind).toHaveBeenCalled())
    expect(screen.queryByTestId('composer-evermind-summary-chip')).toBeNull()
  })

  it('enabled: shows the summary model and writes agent.role_models.evermind', async () => {
    renderTree(<EvermindSummaryPicker slotKey="evermind" />)
    const trigger = await chip()
    await waitFor(() => expect(trigger).not.toBeDisabled())
    expect(trigger).toHaveTextContent('Summaries: Auto (provider picks)')
    fireEvent.click(trigger)
    const menu = await screen.findByTestId('composer-evermind-summary-menu')
    // The advertised list plus Auto; nothing hardcoded.
    await waitFor(() => expect(within(menu).getAllByRole('menuitemradio').map(i => i.textContent))
      .toEqual(['Auto (provider picks)', 'model-small', 'model-large']))
    fireEvent.click(within(menu).getByRole('menuitemradio', { name: 'model-large' }))
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('agent.role_models.evermind', 'model-large'))
    await waitFor(() => expect(trigger).toHaveTextContent('Summaries: model-large'))
  })

  it('stays in step with Settings > Evermind (one config cache)', async () => {
    renderTree(<>
      <EvermindSummaryPicker slotKey="evermind" />
      <EvermindPanel />
    </>)
    const trigger = await chip()
    await waitFor(() => expect(trigger).not.toBeDisabled())
    fireEvent.click(trigger)
    const menu = await screen.findByTestId('composer-evermind-summary-menu')
    fireEvent.click(await within(menu).findByRole('menuitemradio', { name: 'model-small' }))
    const select = await screen.findByRole('combobox', { name: 'Summary model' })
    await waitFor(() => expect(select).toHaveTextContent('model-small'))
  })
})
