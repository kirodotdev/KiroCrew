import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import type { UsageSeriesPayload } from '../api/client'
import { TokenStackedAreaChart } from '../pages/overview/TokenStackedAreaChart'

const { usageSeries } = vi.hoisted(() => ({ usageSeries: vi.fn() }))

vi.mock('../api/client', () => ({ api: { usageSeries } }))
vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({ paletteColors: ['#ff0000', '#00ff00', '#0000ff'] }),
}))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

function payload(overrides: Partial<UsageSeriesPayload> = {}): UsageSeriesPayload {
  return {
    dates: ['2026-09-30', '2026-10-01', '2026-10-02'],
    series: [
      { key: 'dashboard', kind: 'bucket', values: [5, 0, 10], total: 15 },
      { key: 'cron', kind: 'bucket', values: [1, 1, 1], total: 3 },
    ],
    total: 18,
    truncated: false,
    dropped_rows: 0,
    complete_from: null,
    ...overrides,
  }
}

let client: QueryClient

beforeEach(() => {
  localStorage.clear()
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})
afterEach(() => {
  cleanup()
  client.clear()
})

// The chart is showing the channel stack. Layer by agent fails, so the card is
// the failure with Try again. Pressing it reads the agent view again: the
// failure and the pressed button must stay up while it reads, as they do for a
// first load (#32868), and the channel stack must not come back under an
// "agent" select.
describe('Layer by a dimension that failed, then Try again', () => {
  it('keeps the failure and the pressed button mounted and focused while the retry reads', async () => {
    let settle!: (value: UsageSeriesPayload) => void
    usageSeries
      .mockReset()
      .mockResolvedValueOnce(payload())
      .mockRejectedValueOnce(new Error('agent series unavailable'))
      .mockImplementationOnce(() => new Promise<UsageSeriesPayload>(resolve => { settle = resolve }))
    render(
      <QueryClientProvider client={client}>
        <Provider store={createTestStore()}>
          <TokenStackedAreaChart />
        </Provider>
      </QueryClientProvider>,
    )
    await screen.findByTestId('usage-series-chart')

    fireEvent.change(screen.getByRole('combobox', { name: 'Layer by' }), { target: { value: 'agent' } })
    const retry = await screen.findByRole('button', { name: 'Try again' })
    retry.focus()
    fireEvent.click(retry)
    await waitFor(() => expect(usageSeries).toHaveBeenCalledTimes(3))

    expect(retry).toBeInTheDocument()
    expect(retry).toHaveFocus()
    expect(retry).toHaveTextContent('Retrying…')
    expect(screen.getByRole('alert')).toHaveTextContent('agent series unavailable')
    expect(screen.queryByTestId('usage-series-legend')).toBeNull()

    settle(payload({ series: [{ key: 'reviewer', kind: 'bucket', values: [1, 1, 1], total: 3 }], total: 3 }))
    await waitFor(() => expect(screen.getByTestId('usage-series-legend')).toHaveTextContent('reviewer'))
  })

  it('first load: keeps the pressed button while the retry reads', async () => {
    let settle!: (value: UsageSeriesPayload) => void
    usageSeries
      .mockReset()
      .mockRejectedValueOnce(new Error('series unavailable'))
      .mockImplementationOnce(() => new Promise<UsageSeriesPayload>(resolve => { settle = resolve }))
    render(
      <QueryClientProvider client={client}>
        <Provider store={createTestStore()}>
          <TokenStackedAreaChart />
        </Provider>
      </QueryClientProvider>,
    )
    const retry = await screen.findByRole('button', { name: 'Try again' })
    fireEvent.click(retry)
    await waitFor(() => expect(usageSeries).toHaveBeenCalledTimes(2))
    expect(retry).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('series unavailable')
    settle(payload())
    await waitFor(() => expect(screen.getByTestId('usage-series-legend')).toBeInTheDocument())
  })
})
