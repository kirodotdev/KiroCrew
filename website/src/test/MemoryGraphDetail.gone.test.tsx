import { render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', () => ({
  api: {
    memoryRecords: vi.fn(async () => ({ entries: [], total: 0, has_more: false })),
    memoryRecordHistory: vi.fn(async () => ({ entries: [], has_more: false, current_revision: 1 })),
    memoryStores: vi.fn(async () => ({ stores: [] })),
  },
}))

import { api } from '../api/client'
import { MemoryGraphDetail } from '../pages/overview/memoryPage/MemoryGraphDetail'

describe('an opened graph detail whose memory is gone', () => {
  // A reset keeps the vi.fn default above and drops an answer a test queued.
  beforeEach(() => { vi.mocked(api.memoryRecords).mockReset() })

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

  it('treats a removed memory the owner list returns for its proposal as gone', async () => {
    vi.mocked(api.memoryRecords).mockResolvedValueOnce({
      entries: [{ kind: 'fact', id: 'aa', text: 'Seattle', revision: 'r1', removed: true }], total: 1, has_more: false, removed: 1,
    })
    const forgotten = vi.fn(), closed = vi.fn()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = render(<QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'fact', id: 'aa' }} nodeRef="aa00000000" phone={false}
      onClose={() => closed()} onForgotten={() => forgotten()} /></QueryClientProvider>)
    await waitFor(() => expect(closed).toHaveBeenCalled())
    expect(forgotten).toHaveBeenCalledTimes(1)
    expect(closed).toHaveBeenCalledTimes(1)
    view.unmount()
    client.clear()
  })
})
