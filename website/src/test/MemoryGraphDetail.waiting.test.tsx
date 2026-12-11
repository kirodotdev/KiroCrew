import { act, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

vi.mock('../api/client', () => ({
  api: {
    memoryRecords: vi.fn(() => new Promise(() => {})),
    memoryRecordHistory: vi.fn(async () => ({ entries: [], has_more: false, current_revision: 1 })),
    memoryStores: vi.fn(async () => ({ stores: [] })),
  },
}))

import { api } from '../api/client'
import { GRAPH_LABEL_CHARS } from '../api/client/memory'
import { i18nT } from '../i18n/t'
import { MemoryGraphDetail } from '../pages/overview/memoryPage/MemoryGraphDetail'

// Each test starts from a record read that never answers; a one-shot answer a test queues ends with it.
beforeEach(() => { vi.mocked(api.memoryRecords).mockReset().mockImplementation((() => new Promise(() => {})) as never) })

/** The card a tap opens before its record answers (no ref yet: nothing is asked). */
function waiting(label: string, phone = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  onTestFinished(() => client.clear())
  render(<QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'episode', id: 'aa' }} nodeRef="" label={label} phone={phone} onClose={() => {}} /></QueryClientProvider>)
  return screen.getByTestId('memory-graph-detail-pending')
}

describe('the phone sheet of a tapped memory', () => {
  it('is one dialog from the tap to the record: it stays while its content changes', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryRecords).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    onTestFinished(() => client.clear())
    render(<QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'directive', id: 'bb' }} nodeRef="bb00000000" label="a title" phone onClose={() => {}} /></QueryClientProvider>)
    const sheet = screen.getByRole('dialog')
    expect(within(sheet).getByTestId('memory-graph-detail-pending')).toBeTruthy()
    await act(async () => { answer({ entries: [{ kind: 'directive', id: 'bb', text: 'bb the whole lesson', revision: 'r1', source: 'manual' }], total: 1, has_more: false }) })
    await waitFor(() => expect(within(screen.getByRole('dialog')).queryByTestId('memory-graph-detail-pending')).toBeNull())
    expect(screen.getByRole('dialog')).toBe(sheet)
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(within(sheet).getByRole('button', { name: i18nT('memoryV2.edit_action') })).toBeTruthy()
  })
})

describe('a waiting card whose record ref arrives after it mounted', () => {
  const RECORD = { kind: 'directive', id: 'bb', text: 'bb the whole lesson', revision: 'r1', source: 'manual' }
  /** The card opened at a tap (no ref), then the place read names its ref, as the graph does.
   *  `cached`: an answer for that ref already in the cache, as from an earlier open within gcTime. */
  async function refArrives(phone: boolean, cached: unknown) {
    // The app's own client keeps answers fresh for good (staleTime Infinity).
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    onTestFinished(() => client.clear())
    if (cached) client.setQueryData(['memory-records', 'member-a', 'graph-detail', 'bb00000000'], cached)
    const card = (nodeRef: string) => <QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'directive', id: 'bb' }} nodeRef={nodeRef} label="a title" phone={phone} onClose={() => {}} /></QueryClientProvider>
    const view = render(card(''))
    expect(screen.getByTestId('memory-graph-detail-pending')).toBeTruthy()
    vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [RECORD], total: 1, has_more: false } as never)
    view.rerender(card('bb00000000'))
    return view
  }

  it('reads the record again even when an earlier open left a fresh answer in the cache', async () => {
    // The cached answer is the one an open before a forget saw: it may be gone now.
    await refArrives(false, { entries: [RECORD], total: 1, has_more: false })
    await waitFor(() => expect(api.memoryRecords).toHaveBeenCalledTimes(1))
    await screen.findByTestId('memory-record-detail')
    expect(screen.queryByTestId('memory-graph-detail-pending')).toBeNull()
  })

  it('shows the record once a read after an error succeeds (an invalidation reads it again)', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    onTestFinished(() => client.clear())
    const card = (nodeRef: string) => <QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'directive', id: 'bb' }} nodeRef={nodeRef} label="a title" phone={false} onClose={() => {}} /></QueryClientProvider>
    const view = render(card(''))
    // A refusal the read does not retry, so its error shows at once.
    vi.mocked(api.memoryRecords).mockRejectedValue(Object.assign(new Error('busy'), { status: 409 }))
    view.rerender(card('bb00000000'))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-detail-pending')).toBeNull())
    vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [RECORD], total: 1, has_more: false } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-records', 'member-a'] }) })
    await screen.findByTestId('memory-record-detail')
  })

  // Without a cached answer the new key reads by itself: this pins one read, and one sheet.
  it('reads it once when nothing is cached, on a phone in the same sheet', async () => {
    await refArrives(true, null)
    const sheet = screen.getByRole('dialog')
    await waitFor(() => expect(within(sheet).queryByTestId('memory-graph-detail-pending')).toBeNull())
    expect(api.memoryRecords).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('dialog')).toBe(sheet)
  })

  it('never shows the cached answer while the new read runs', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    onTestFinished(() => client.clear())
    client.setQueryData(['memory-records', 'member-a', 'graph-detail', 'bb00000000'], { entries: [RECORD], total: 1, has_more: false })
    const card = (nodeRef: string) => <QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'directive', id: 'bb' }} nodeRef={nodeRef} label="a title" phone={false} onClose={() => {}} /></QueryClientProvider>
    const view = render(card(''))
    // The beforeEach read never answers.
    view.rerender(card('bb00000000'))
    await waitFor(() => expect(api.memoryRecords).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(screen.getByTestId('memory-graph-detail-pending')).toBeTruthy()
    expect(screen.queryByTestId('memory-record-detail')).toBeNull()
  })

  it('closes when the read finds the memory gone, whatever the cache held', async () => {
    const closed = vi.fn(), forgotten = vi.fn()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    onTestFinished(() => client.clear())
    client.setQueryData(['memory-records', 'member-a', 'graph-detail', 'bb00000000'], { entries: [RECORD], total: 1, has_more: false })
    const card = (nodeRef: string) => <QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'directive', id: 'bb' }} nodeRef={nodeRef} label="a title" phone={false} onClose={closed} onForgotten={forgotten} /></QueryClientProvider>
    const view = render(card(''))
    vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [], total: 0, has_more: false } as never)
    view.rerender(card('bb00000000'))
    await waitFor(() => expect(closed).toHaveBeenCalledTimes(1))
    expect(forgotten).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('memory-record-detail')).toBeNull()
  })
})

describe('an open card tapped again on a dot whose ref the picture lost (after a Refresh)', () => {
  it('waits, then reads the record again: one forgotten meanwhile closes', async () => {
    const RECORD = { kind: 'directive', id: 'bb', text: 'bb the whole lesson', revision: 'r1', source: 'manual' }
    const closed = vi.fn()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    onTestFinished(() => client.clear())
    const card = (nodeRef: string) => <QueryClientProvider client={client}><MemoryGraphDetail store="member-a" record={{ kind: 'directive', id: 'bb' }} nodeRef={nodeRef} label="a title" phone={false} onClose={closed} onForgotten={() => {}} /></QueryClientProvider>
    vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [RECORD], total: 1, has_more: false } as never)
    const view = render(card('bb00000000'))
    await screen.findByTestId('memory-record-detail')
    // The second tap: the card waits (no ref), then the place read names the same ref again.
    view.rerender(card(''))
    expect(screen.getByTestId('memory-graph-detail-pending')).toBeTruthy()
    vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [], total: 0, has_more: false } as never)
    view.rerender(card('bb00000000'))
    await waitFor(() => expect(closed).toHaveBeenCalledTimes(1))
    expect(api.memoryRecords).toHaveBeenCalledTimes(2)
  })
})

describe('the waiting card of a tapped memory', () => {
  it('ends a title the server cut with an ellipsis', () => {
    const cut = 'w'.repeat(GRAPH_LABEL_CHARS)
    expect(waiting(cut).textContent).toContain(`${cut}…`)
  })

  it('leaves a title shorter than the cut as it is', () => {
    const short = 'w'.repeat(GRAPH_LABEL_CHARS - 1)
    const card = waiting(short)
    expect(within(card).getByText(short).textContent).toBe(short)
  })

  it('cuts at the same length the server cuts a label to', () => {
    const source = readFileSync(join(__dirname, '../../../src/kiro_crew/memory_graph_files.py'), 'utf8')
    expect(Number(/^LABEL_CHARS = (\d+)$/m.exec(source)?.[1])).toBe(GRAPH_LABEL_CHARS)
  })

  it('says more is coming with the words the full card shows while its history loads', () => {
    const card = waiting('a title')
    expect(within(card).getByRole('status').textContent).toBe(i18nT('pages.overview.memoryTab.loading'))
  })
})
