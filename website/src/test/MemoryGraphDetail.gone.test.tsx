import { render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', () => ({
  api: {
    memoryRecords: vi.fn(async () => ({ entries: [], total: 0, has_more: false })),
    memoryRecordHistory: vi.fn(async () => ({ entries: [], has_more: false, current_revision: 1 })),
    memoryStores: vi.fn(async () => ({ stores: [] })),
  },
}))

import { MemoryGraphDetail } from '../pages/overview/memoryPage/MemoryGraphDetail'

describe('an opened graph detail whose memory is gone', () => {
  it('drops the memory and closes once, however often the parent renders before it unmounts', async () => {
    const forgotten = vi.fn(), closed = vi.fn()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    // The graph hands new callbacks on every render, as MemoryGraphTab does.
    const detail = () => <QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'fact', id: 'aa' }} nodeRef="aa00000000" phone={false}
      onClose={() => closed()} onForgotten={() => forgotten()} /></QueryClientProvider>
    const view = render(detail())
    await waitFor(() => expect(forgotten).toHaveBeenCalledTimes(1))
    // One more render of the parent before the close lands.
    view.rerender(detail())
    view.rerender(detail())
    await waitFor(() => expect(closed).toHaveBeenCalled())
    expect(forgotten).toHaveBeenCalledTimes(1)
    expect(closed).toHaveBeenCalledTimes(1)
    view.unmount()
    client.clear()
  })
})
