/**
 * An archive that finishes after the Knowledge item view moved on must not
 * close the item the user opened since: the page's `onBack` clears whichever
 * item is selected, so only the view still showing the archived item may call it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import DetailView from '../pages/knowledge/DetailView'
import * as api from '../pages/knowledge/api'
import type { KnowledgeItem } from '../pages/knowledge/types'

vi.mock('../pages/knowledge/api', () => ({ knowledgeApi: vi.fn() }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div>{content}</div>,
}))

const first: KnowledgeItem = {
  id: 'i1', title: 'First notes', item_type: 'design_doc', status: 'active', content: 'a', tags: '',
  created_at: '2026-01-01T00:00:00Z', updated_at: '2026-02-03T00:00:00Z', entities: [],
}
const second: KnowledgeItem = { ...first, id: 'i2', title: 'Second notes' }

let release!: () => void

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.knowledgeApi).mockImplementation(((path: string, opts?: RequestInit) => {
    if (opts?.method === 'PATCH' && path === '/items/i1') return new Promise(resolve => { release = () => resolve({ ok: true }) })
    if (path.endsWith('/related')) return Promise.resolve([])
    if (path === '/items/i2') return Promise.resolve(second)
    return Promise.resolve(first)
  }) as typeof api.knowledgeApi)
})

const makeClient = () => new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
const patched = () => vi.mocked(api.knowledgeApi).mock.calls.some(([, o]) => o?.method === 'PATCH')

/** Resolves once the archive has settled: its success handler refreshes the lists. */
const settled = (qc: QueryClient) => {
  const invalidate = vi.spyOn(qc, 'invalidateQueries')
  return () => waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['knowledge-items'] }))
}

describe('DetailView archive settling', () => {
  it('goes back once when the view still shows the archived item', async () => {
    const qc = makeClient()
    const waitSettled = settled(qc)
    const onBack = vi.fn()
    render(<QueryClientProvider client={qc}><DetailView itemId="i1" onBack={onBack} /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: 'Archive' }))
    await waitFor(() => expect(patched()).toBe(true))
    await act(async () => { release() })
    await waitSettled()
    expect(onBack).toHaveBeenCalledTimes(1)
  })

  it('does not close a later item when the archived item\'s view unmounted before the archive finished', async () => {
    const qc = makeClient()
    const waitSettled = settled(qc)
    const onBackFirst = vi.fn()
    const view = render(<QueryClientProvider client={qc}><DetailView itemId="i1" onBack={onBackFirst} /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: 'Archive' }))
    await waitFor(() => expect(patched()).toBe(true))
    view.unmount()
    render(<QueryClientProvider client={qc}><DetailView itemId="i2" onBack={vi.fn()} /></QueryClientProvider>)
    await screen.findByRole('heading', { name: 'Second notes' })
    await act(async () => { release() })
    await waitSettled()
    expect(onBackFirst).not.toHaveBeenCalled()
  })

  it('does not close a view that was pointed at another item before the archive finished', async () => {
    const qc = makeClient()
    const waitSettled = settled(qc)
    const onBack = vi.fn()
    const view = render(<QueryClientProvider client={qc}><DetailView itemId="i1" onBack={onBack} /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: 'Archive' }))
    await waitFor(() => expect(patched()).toBe(true))
    view.rerender(<QueryClientProvider client={qc}><DetailView itemId="i2" onBack={onBack} /></QueryClientProvider>)
    await screen.findByRole('heading', { name: 'Second notes' })
    await act(async () => { release() })
    await waitSettled()
    expect(onBack).not.toHaveBeenCalled()
  })
})
