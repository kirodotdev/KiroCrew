/**
 * The chat panel's Artifacts tab keeps its "This session" section current.
 *
 * The section lists what this chat made, read or edited (`?touched_by=<slot>`).
 * The library read beside it refreshes on the `artifact_update` frame, on a
 * refresh frame and after a reconnect through the shared `['artifacts']` prefix; the session read has
 * to follow the same frames, or an artifact the agent saves in this chat shows
 * up in the library count while "This session" stays as first opened. Runs on
 * the dashboard's own query client, whose reads never go stale on their own.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import chatReducer from '../../store/chatSlice'
import dashboardReducer, { sseSlots } from '../../store/dashboardSlice'
import notificationsReducer from '../../store/notificationsSlice'

vi.mock('../../api/client', () => ({
  api: {
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
    artifacts: vi.fn().mockResolvedValue({ artifacts: [] }),
    artifactSessionDocs: vi.fn().mockResolvedValue({ docs: [] }),
    setArtifactPinned: vi.fn().mockResolvedValue({}),
  },
}))

import ActivityViewer from '../../pages/chat/ActivityViewer'
import { api } from '../../api/client'
import { newQueryClient } from '../../api/queryClient'
import { handleArtifactUpdate, invalidateRefreshQueries, refreshServerStateAfterReconnect } from './serverState'

const OLDER = { slug: 'older', name: 'From Last Week', kind: 'markdown', pinned: true }
const FIRST = { slug: 'first', name: 'First Report', kind: 'markdown', pinned: true }
const SAVED = { slug: 'saved-now', name: 'Saved Just Now', kind: 'markdown', pinned: true }

let touched: unknown[] = []
let library: unknown[] = []
const clients: QueryClient[] = []

function client(): QueryClient {
  const qc = newQueryClient()
  clients.push(qc)
  return qc
}

function renderTab(qc: QueryClient, view: 'artifacts' | 'tools' = 'artifacts') {
  const store = configureStore({
    reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer },
  })
  store.dispatch(sseSlots([{ key: 'test-slot', title: 'Report chat', messages: 1, running: true }] as never))
  const tree = (v: 'artifacts' | 'tools') => (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/chat']}>
          <ActivityViewer subagents={{}} toolLog={[]} open onToggle={vi.fn()} slot="test-slot" view={v} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  const utils = render(tree(view))
  return { ...utils, show: (v: 'artifacts' | 'tools') => utils.rerender(tree(v)) }
}

/** The agent in this chat saves a new artifact: the store now lists it in both reads. */
function agentSaves() {
  touched = [FIRST, SAVED]
  library = [OLDER, FIRST, SAVED]
}

const touchedReads = () => vi.mocked(api.artifacts).mock.calls.filter(([f]) => (f as { touchedBy?: string } | undefined)?.touchedBy).length

describe('ActivityViewer Artifacts tab: This session follows the artifact frames', () => {
  beforeEach(() => {
    vi.mocked(api.artifacts).mockReset()
    touched = [FIRST]
    library = [OLDER, FIRST]
    vi.mocked(api.artifacts).mockImplementation((filters?: { touchedBy?: string }) =>
      Promise.resolve({ artifacts: filters?.touchedBy ? touched : library }) as never,
    )
  })

  afterEach(() => {
    cleanup()
    for (const qc of clients.splice(0)) qc.clear()
  })

  it('lists an artifact the agent saves in this chat once its artifact_update frame lands', async () => {
    const qc = client()
    renderTab(qc)
    expect(await screen.findByText('First Report')).toBeInTheDocument()
    agentSaves()
    await act(async () => { handleArtifactUpdate(qc, { slug: SAVED.slug, version: 1 }) })
    // The library beside it follows the frame: the new artifact is counted there.
    expect(await screen.findByRole('button', { name: /Browse all \(3\)/ })).toBeInTheDocument()
    expect(await screen.findByText('Saved Just Now')).toBeInTheDocument()
  })

  it('re-reads the session list on a refresh frame, as the library does', async () => {
    const qc = client()
    renderTab(qc)
    expect(await screen.findByText('First Report')).toBeInTheDocument()
    agentSaves()
    await act(async () => { invalidateRefreshQueries(qc, undefined) })
    expect(await screen.findByRole('button', { name: /Browse all \(3\)/ })).toBeInTheDocument()
    expect(await screen.findByText('Saved Just Now')).toBeInTheDocument()
  })

  it('re-reads the session list after the socket reconnects, as the library does', async () => {
    const qc = client()
    renderTab(qc)
    expect(await screen.findByText('First Report')).toBeInTheDocument()
    agentSaves()
    await act(async () => { refreshServerStateAfterReconnect(qc) })
    expect(await screen.findByRole('button', { name: /Browse all \(3\)/ })).toBeInTheDocument()
    expect(await screen.findByText('Saved Just Now')).toBeInTheDocument()
  })

  it('shows the saved artifact when the person comes back to the tab after the frame', async () => {
    const qc = client()
    const { show } = renderTab(qc)
    expect(await screen.findByText('First Report')).toBeInTheDocument()
    show('tools')
    expect(screen.queryByText('First Report')).not.toBeInTheDocument()
    agentSaves()
    await act(async () => { handleArtifactUpdate(qc, { slug: SAVED.slug, version: 1 }) })
    show('artifacts')
    expect(await screen.findByText('Saved Just Now')).toBeInTheDocument()
  })

  it('reads the session list once when nothing changed', async () => {
    const qc = client()
    const { show } = renderTab(qc)
    expect(await screen.findByText('First Report')).toBeInTheDocument()
    show('tools')
    show('artifacts')
    expect(await screen.findByText('First Report')).toBeInTheDocument()
    expect(touchedReads()).toBe(1)
  })

  it('still re-reads the session list after the tab saves a widget permanently', async () => {
    touched = [{ slug: 'w1', name: 'Chart Widget', kind: 'widget', pinned: false, auto_registered: true }]
    const qc = client()
    renderTab(qc)
    expect(await screen.findByText('Chart Widget')).toBeInTheDocument()
    const before = touchedReads()
    const save = screen.getAllByRole('button').find(b => (b.getAttribute('aria-label') ?? '').includes('Chart Widget') && b.getAttribute('title'))
    expect(save).toBeDefined()
    await act(async () => { fireEvent.click(save as HTMLElement) })
    await vi.waitFor(() => expect(touchedReads()).toBeGreaterThan(before))
  })
})
