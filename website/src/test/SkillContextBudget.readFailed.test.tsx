import { defaultScheduler, notifyManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mockApi = vi.hoisted(() => ({
  skillsBudget: vi.fn(),
  setSkillInjectOnTrigger: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import SkillContextBudget from '../pages/overview/SkillContextBudget'

// A failed read of the budget is not "no budget data yet": the empty state tells
// the reader that no skill has been measured, which is a claim about the data.

const ROW = {
  key: 'code-review', name: 'code-review', size_bytes: 21728, deliveries: 664, chars: 14427392,
  inject_on_trigger: true, always: false, owned: true, source: 'local', idle_days: 0.0,
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <SkillContextBudget onBack={() => {}} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return { qc, view }
}

// Query updates land in microtasks, so the render after a refetch inside `act`
// is the one the assertions read.
beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  notifyManager.setScheduler(queueMicrotask)
})
afterEach(() => { notifyManager.setScheduler(defaultScheduler) })

describe('SkillContextBudget: a failed read is an error, not an empty budget', () => {
  it('does not say "no budget data yet" when the read was refused', async () => {
    mockApi.skillsBudget.mockRejectedValue(new Error('budget read refused'))
    mount()
    await waitFor(() => expect(mockApi.skillsBudget).toHaveBeenCalled())
    // The loading spinner is gone: the read has settled.
    await waitFor(() => expect(document.querySelector('.animate-spin')).toBeNull())
    expect(screen.queryByText('No budget data yet')).toBeNull()
  })

  it('shows the refusal where the table would be', async () => {
    mockApi.skillsBudget.mockRejectedValue(new Error('budget read refused'))
    mount()
    expect(await screen.findByText('budget read refused', { exact: false })).toBeTruthy()
  })

  it('guard: an empty answer still reads as no budget data', async () => {
    mockApi.skillsBudget.mockResolvedValue({ window_days: 30, total_chars: 0, rows: [] })
    mount()
    expect(await screen.findByText('No budget data yet')).toBeTruthy()
    expect(screen.queryByTestId('skill-budget-read-failure')).toBeNull()
  })

  it('guard: a good answer shows its rows', async () => {
    mockApi.skillsBudget.mockResolvedValue({ window_days: 30, total_chars: ROW.chars, rows: [ROW] })
    mount()
    expect(await screen.findByText('Code Review', { exact: false })).toBeTruthy()
    expect(screen.queryByText('No budget data yet')).toBeNull()
  })

  it('guard: a failed refetch over held rows keeps the table', async () => {
    mockApi.skillsBudget.mockResolvedValueOnce({ window_days: 30, total_chars: ROW.chars, rows: [ROW] })
    mockApi.skillsBudget.mockRejectedValue(new Error('budget read refused'))
    const { qc } = mount()
    expect(await screen.findByText('Code Review', { exact: false })).toBeTruthy()
    await act(async () => {
      await qc.refetchQueries({ queryKey: ['skills-budget'] })
    })
    expect(mockApi.skillsBudget).toHaveBeenCalledTimes(2)
    expect(screen.getByText('Code Review', { exact: false })).toBeTruthy()
    expect(screen.queryByTestId('skill-budget-read-failure')).toBeNull()
  })

  it('guard: a failed refetch over a held empty answer keeps that answer', async () => {
    mockApi.skillsBudget.mockResolvedValueOnce({ window_days: 30, total_chars: 0, rows: [] })
    mockApi.skillsBudget.mockRejectedValue(new Error('budget read refused'))
    const { qc } = mount()
    expect(await screen.findByText('No budget data yet')).toBeTruthy()
    await act(async () => {
      await qc.refetchQueries({ queryKey: ['skills-budget'] })
    })
    expect(mockApi.skillsBudget).toHaveBeenCalledTimes(2)
    expect(screen.getByText('No budget data yet')).toBeTruthy()
    expect(screen.queryByTestId('skill-budget-read-failure')).toBeNull()
  })
})
