/**
 * The Schedule job form's Model list follows the dashboard's model list.
 *
 * Every model picker reads `/api/models` under `['available-models']`, and the
 * dashboard re-reads that prefix when the list can have changed: a session spawn
 * or a `models_changed` frame (a cold list filled in), a saved harness or engine
 * switch (`rereadModelsAfterSwitch`), and a Kiro sign-in or sign-out. The job
 * form reads the same route, so it has to follow the same re-reads, or after a
 * harness switch it keeps offering the old harness's models while the chat's
 * picker already offers the new ones. Runs on the dashboard's own query client,
 * whose reads never go stale on their own.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { newQueryClient } from '../api/queryClient'
import { rereadModelsAfterSwitch } from '../providers/adapters/acp'

vi.mock('../api/client', () => ({
  api: {
    updateCron: vi.fn(),
    createCron: vi.fn(),
    models: vi.fn(),
    kirocrewConfig: vi.fn().mockResolvedValue({}),
    chatFolders: vi.fn().mockResolvedValue([]),
  },
}))

import JobForm from '../components/JobForm'
import { api } from '../api/client'

const KIRO = [{ model_name: 'auto', display_name: 'Auto' }, { model_name: 'kiro-model-a', display_name: 'Kiro Model A' }]
const OTHER = [{ model_name: 'auto', display_name: 'Auto' }, { model_name: 'other-model-b', display_name: 'Other Model B' }]
let served: unknown[] = KIRO
const clients: QueryClient[] = []

function renderForm() {
  const qc = newQueryClient()
  clients.push(qc)
  render(
    <QueryClientProvider client={qc}>
      <Provider store={createTestStore()}>
        <ThemeProvider>
          <MemoryRouter>
            <JobForm agents={[]} defaultAgent="" onSaved={() => {}} layout="vertical" />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return qc
}

/** Open the Model picker, wait until it offers `expected` after its Inherit row, close it. */
async function expectOffered(expected: string[]): Promise<void> {
  const picker = screen.getByRole('combobox', { name: 'Model' })
  fireEvent.click(picker)
  await waitFor(() => {
    const names = within(screen.getByRole('listbox')).getAllByRole('option').map(o => o.textContent ?? '')
    expect(names.slice(1)).toEqual(expected)
  })
  fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Escape' })
  await waitFor(() => expect(screen.queryByRole('listbox')).toBeNull())
  await waitFor(() => expect(picker).toHaveFocus())
}

describe('Schedule job form: the Model list follows the dashboard model list', () => {
  beforeEach(() => {
    served = KIRO
    vi.mocked(api.models).mockReset()
    vi.mocked(api.models).mockImplementation(() => Promise.resolve(served) as never)
  })

  afterEach(() => {
    cleanup()
    for (const qc of clients.splice(0)) qc.clear()
  })

  it('offers the new harness models after a saved harness switch', async () => {
    const qc = renderForm()
    await expectOffered(['Auto', 'Kiro Model A'])
    served = OTHER
    await act(async () => { await rereadModelsAfterSwitch(qc) })
    await expectOffered(['Auto', 'Other Model B'])
  })

  it('re-reads the list when the dashboard re-reads its model lists', async () => {
    const qc = renderForm()
    await expectOffered(['Auto', 'Kiro Model A'])
    served = OTHER
    // What the `models_changed` frame and a session spawn's `activity_event` run (useWebSocket.ts).
    await act(async () => { await qc.invalidateQueries({ queryKey: ['available-models'] }) })
    await expectOffered(['Auto', 'Other Model B'])
  })

  it('reads the list once when nothing changed', async () => {
    renderForm()
    await expectOffered(['Auto', 'Kiro Model A'])
    await expectOffered(['Auto', 'Kiro Model A'])
    expect(api.models).toHaveBeenCalledTimes(1)
  })
})
