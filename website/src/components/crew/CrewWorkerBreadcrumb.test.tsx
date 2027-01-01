/**
 * The worker breadcrumb on a phone: the root's name keeps a readable minimum and
 * a tooltip, the worker's name stays, and the status is a dot with its word for
 * readers. The root and sub-conductor crumbs are links; the current member is text. jsdom has no layout, so the rules are
 * pinned on the classes that carry them; the pod check measures the pixels.
 */
import { afterEach, describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from '../../test/helpers'

const mobile = vi.hoisted(() => ({ value: true }))
vi.mock('../../hooks/useIsMobile', () => ({ useIsMobile: () => mobile.value }))
const fail = vi.hoisted(() => ({ on: false, workers: [] as unknown[] }))
vi.mock('../../api/client', () => ({ api: { crewWorkers: () => (fail.on ? Promise.reject(new Error('down')) : Promise.resolve({ root: 'root', workers: fail.workers })) } }))

import { CrewWorkerBreadcrumb } from './CrewWorkerBreadcrumb'
import { CREW_WORKERS_FALLBACK_POLL_MS } from '../../pages/chat/command-center/CrewWorkerList'

function renderCrumb() {
  const store = createTestStore({ dashboard: { slots: [{ key: 'root', title: 'New Teammate Welcome Kit', crew_mode_root: true }] } } as never)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <MemoryRouter><QueryClientProvider client={qc}><Provider store={store}>
      <CrewWorkerBreadcrumb root="root" worker={{ key: 'w1', title: 'First-week checklist', running: false }} />
    </Provider></QueryClientProvider></MemoryRouter>,
  )
}

describe('CrewWorkerBreadcrumb on a phone', () => {
  afterEach(() => { vi.useRealTimers() })

  it('reads as text: no ghost, no accent, a link only on hover or focus', () => {
    renderCrumb()
    const root = screen.getByTestId('crew-breadcrumb-root')
    expect(root).toHaveTextContent('New Teammate Welcome Kit')
    expect(root).not.toHaveClass('crew-grad-text')
    expect(root).toHaveClass('hover:underline', 'focus-visible:underline', 'cursor-pointer')
    expect(root).not.toHaveClass('underline')
    expect(screen.queryByTestId('crew-ghost-badge')).toBeNull()
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' })).toBe(screen.getByTestId('crew-worker-breadcrumb'))
  })

  it('goes back to the main chat from the root crumb', () => {
    const store = createTestStore({ dashboard: { slots: [{ key: 'root', title: 'New Teammate Welcome Kit', crew_mode_root: true }, { key: 'w1', title: 'First-week checklist', crew_root: 'root' }] } } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter><QueryClientProvider client={qc}><Provider store={store}>
        <CrewWorkerBreadcrumb root="root" worker={{ key: 'w1', title: 'First-week checklist', running: false }} />
      </Provider></QueryClientProvider></MemoryRouter>,
    )
    const back = screen.getByRole('button', { name: 'Back to New Teammate Welcome Kit' })
    expect(back).toBe(screen.getByTestId('crew-breadcrumb-root'))
    expect(store.getState().chat.activeSlot).not.toBe('root')
    fireEvent.click(back)
    expect(store.getState().chat.activeSlot).toBe('root')
  })

  it('keeps the current member and its status as plain text', () => {
    renderCrumb()
    const worker = screen.getByTestId('crew-breadcrumb-worker')
    expect(worker.tagName).toBe('SPAN')
    expect(worker).toHaveAttribute('aria-current', 'page')
    expect(screen.getByTestId('crew-status').closest('button')).toBeNull()
    expect(screen.getAllByRole('button')).toHaveLength(1)
  })

  it('draws the session menu right after the worker name, before its status', () => {
    const store = createTestStore({ dashboard: { slots: [{ key: 'root', title: 'New Teammate Welcome Kit', crew_mode_root: true }] } } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter><QueryClientProvider client={qc}><Provider store={store}>
        <CrewWorkerBreadcrumb root="root" worker={{ key: 'w1', title: 'First-week checklist', running: false }} menu={<span data-testid="worker-menu" />} />
      </Provider></QueryClientProvider></MemoryRouter>,
    )
    const name = screen.getByTestId('crew-breadcrumb-worker')
    const menu = screen.getByTestId('worker-menu')
    const status = screen.getByTestId('crew-status')
    expect(name.compareDocumentPosition(menu) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(menu.compareDocumentPosition(status) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('keeps the root readable and names both', () => {
    renderCrumb()
    const rootCrumb = screen.getByTestId('crew-breadcrumb-root')
    expect(rootCrumb).toHaveClass('min-w-0', '@[18rem]/crumb:min-w-[5.5rem]')
    expect(rootCrumb).toHaveAttribute('title', 'New Teammate Welcome Kit')
    const worker = screen.getByTestId('crew-breadcrumb-worker')
    expect(worker).toHaveTextContent('First-week checklist')
    expect(worker).toHaveAttribute('title', 'First-week checklist')
    // The status word is for readers only on a phone; the dot carries it.
    expect(screen.getByTestId('crew-status').querySelector('.sr-only')).not.toBeNull()
  })

  it('keeps the status word accessible and yields its drawn label to a narrow pane', () => {
    mobile.value = false
    try {
      renderCrumb()
      const label = screen.getByTestId('crew-status').querySelector('span:not([aria-hidden])')
      expect(label).toHaveTextContent('Waiting')
      expect(screen.getByTestId('crew-status')).toHaveClass('[&>span:last-child]:sr-only', '@[40rem]/crumb:[&>span:last-child]:not-sr-only')
      expect(screen.getByTestId('crew-breadcrumb-worker')).not.toHaveClass('@[30rem]/crumb:shrink-0')
    } finally {
      mobile.value = true
    }
  })

  it('says a failed worker-list read beside the status it fell back to', async () => {
    fail.on = true
    try {
      renderCrumb()
      expect(await screen.findByText('Could not load the crew.')).toBeInTheDocument()
      expect(screen.getByTestId('crew-worker-breadcrumb')).toBeInTheDocument()
    } finally {
      fail.on = false
    }
  })

  it('uses the new worker row state when switching workers after a failed read', async () => {
    fail.workers = [{ key: 'w1', group: 'done' }]
    const store = createTestStore({ dashboard: { slots: [{ key: 'root', title: 'Sample goal', crew_mode_root: true }] } } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = (worker: { key: string; title: string; running: boolean }) => (
      <MemoryRouter><QueryClientProvider client={qc}><Provider store={store}>
        <CrewWorkerBreadcrumb root="root" worker={worker} />
      </Provider></QueryClientProvider></MemoryRouter>
    )
    const { rerender, unmount } = render(view({ key: 'w1', title: 'Finished worker', running: false }))
    try {
      expect(await screen.findByText('Done')).toBeInTheDocument()
      fail.on = true
      await act(async () => { await qc.refetchQueries({ queryKey: ['crew-workers', 'root'] }) })
      expect(await screen.findByText('Could not load the crew.')).toBeInTheDocument()
      expect(screen.getByTestId('crew-status')).toHaveAttribute('data-group', 'done')
      rerender(view({ key: 'w2', title: 'Active worker', running: true }))
      expect(screen.getByTestId('crew-breadcrumb-worker')).toHaveTextContent('Active worker')
      expect(screen.getByTestId('crew-status')).toHaveAttribute('data-group', 'working')
    } finally {
      unmount()
      qc.clear()
      fail.on = false
      fail.workers = []
    }
  })

  it('keeps an OPEN worker Done and a closed dispatcher reopenable when a re-read fails', async () => {
    // The worker is an open slot of this root, so a failed read once handed the
    // breadcrumb its live row (group Waiting) and dropped the closed dispatcher.
    fail.workers = [
      { key: 'w1', title: 'Finished worker', group: 'done', status: 'idle', dispatched_by: 'd1' },
      { key: 'd1', title: 'Sub conductor', group: 'done', status: 'closed', dispatched_by: 'root' },
    ]
    const store = createTestStore({ dashboard: { slots: [
      { key: 'root', title: 'Sample goal', crew_mode_root: true },
      { key: 'w1', title: 'Finished worker', crew_root: 'root', created_by: 'd1', running: false },
    ] } } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { unmount } = render(
      <MemoryRouter><QueryClientProvider client={qc}><Provider store={store}>
        <CrewWorkerBreadcrumb root="root" worker={{ key: 'w1', title: 'Finished worker', running: false }} />
      </Provider></QueryClientProvider></MemoryRouter>,
    )
    try {
      expect(await screen.findByText('Done')).toBeInTheDocument()
      expect(screen.getByTestId('crew-breadcrumb-via')).toHaveTextContent('Sub conductor')
      fail.on = true
      await act(async () => { await qc.refetchQueries({ queryKey: ['crew-workers', 'root'] }) })
      expect(await screen.findByText('Could not load the crew.')).toBeInTheDocument()
      expect(screen.getByTestId('crew-status')).toHaveAttribute('data-group', 'done')
      // The closed dispatcher is still the saved record, named and reachable.
      expect(screen.getByTestId('crew-breadcrumb-via')).toHaveTextContent('Sub conductor')
    } finally {
      unmount()
      qc.clear()
      fail.on = false
      fail.workers = []
    }
  })

  it('keeps the last group read when a later poll fails: a done worker stays Done', async () => {
    // The list answered once (the worker is done); a 5s poll then fails. The
    // row's own flags cannot say done, so the last read stands under the notice.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    fail.workers = [{ key: 'w1', title: 'First-week checklist', agent: 'kirocrew-worker', status: 'idle', group: 'done', last_activity: '', ledger_item: '', summary: '', created_by: '' }]
    try {
      renderCrumb()
      expect(await screen.findByText('Done')).toBeInTheDocument()
      fail.on = true
      await act(async () => { vi.advanceTimersByTime(CREW_WORKERS_FALLBACK_POLL_MS + 1_000) })
      expect(await screen.findByText('Could not load the crew.')).toBeInTheDocument()
      expect(screen.getByTestId('crew-status')).toHaveAttribute('data-group', 'done')
    } finally {
      vi.useRealTimers()
      fail.on = false
      fail.workers = []
    }
  })
})

describe('CrewWorkerBreadcrumb for a sub-conductor\'s crew (C)', () => {
  it('keeps a dispatcher the list does not hold yet as a label', async () => {
    fail.on = false
    fail.workers = [{ key: 'w1', title: 'First-week checklist', agent: 'kirocrew-worker', status: 'idle', group: 'done', last_activity: '', ledger_item: '', created_by: 'gone', dispatched_by: 'gone' }]
    try {
      renderCrumb()
      const via = await screen.findByTestId('crew-breadcrumb-via')
      expect(via.tagName).toBe('SPAN')
      expect(screen.getAllByRole('button')).toHaveLength(1)
    } finally {
      fail.workers = []
    }
  })

  it('reads main chat > sub-conductor > member; the sub-conductor crumb opens it', async () => {
    mobile.value = false
    fail.on = false
    fail.workers = [
      { key: 'sub', title: 'Sub conductor', agent: 'kirocrew-conductor', status: 'idle', group: 'done', last_activity: '', ledger_item: '', created_by: 'root', dispatched_by: 'root' },
      { key: 'w1', title: 'First-week checklist', agent: 'kirocrew-worker', status: 'idle', group: 'done', last_activity: '', ledger_item: '', created_by: 'sub', dispatched_by: 'sub' },
    ]
    const store = createTestStore({ dashboard: { slots: [{ key: 'root', title: 'New Teammate Welcome Kit', crew_mode_root: true }, { key: 'sub', title: 'Sub conductor', crew_root: 'root' }] } } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter><QueryClientProvider client={qc}><Provider store={store}>
        <CrewWorkerBreadcrumb root="root" worker={{ key: 'w1', title: 'First-week checklist', running: false }} />
      </Provider></QueryClientProvider></MemoryRouter>,
    )
    const via = await screen.findByTestId('crew-breadcrumb-via')
    const crumbs = [screen.getByTestId('crew-breadcrumb-root'), via, screen.getByTestId('crew-breadcrumb-worker')]
    expect(crumbs.map(c => c.textContent)).toEqual(['New Teammate Welcome Kit', 'Sub conductor', 'First-week checklist'])
    // The middle crumb gives way first on a narrow header.
    expect(via.className).toContain('shrink-[3]')
    // The root and the sub-conductor are links; the member on screen is not.
    expect(via.tagName).toBe('BUTTON')
    expect(screen.getByTestId('crew-breadcrumb-root').tagName).toBe('BUTTON')
    expect(screen.getByTestId('crew-breadcrumb-worker').tagName).toBe('SPAN')
    expect(store.getState().chat.activeSlot).not.toBe('root')
    fireEvent.click(via)
    expect(store.getState().chat.activeSlot).toBe('sub')
    fail.workers = []
    mobile.value = true
  })
})

describe('CrewWorkerBreadcrumb for a crewmate session (mate sessions preview)', () => {
  it("names the crewmate and goes to its Profile on Sessions, not the main chat", async () => {
    fail.on = false
    const { Routes, Route, useLocation } = await import('react-router-dom')
    function Where() { const l = useLocation(); return <span data-testid="where" data-state={JSON.stringify(l.state)}>{l.pathname + l.search}</span> }
    const store = createTestStore({ dashboard: { slots: [
      { key: 'mate', title: 'Generated topic', mode: 'member', agent: 'ada' },
      { key: 'w1', title: 'Fix the flaky test', mate_root: 'mate' },
    ] } } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter initialEntries={['/chat']}><QueryClientProvider client={qc}><Provider store={store}>
        <Routes><Route path="*" element={<><Where /><CrewWorkerBreadcrumb root="mate" worker={{ key: 'w1', title: 'Fix the flaky test', running: false }} mate /></>} /></Routes>
      </Provider></QueryClientProvider></MemoryRouter>,
    )
    const back = screen.getByTestId('crew-breadcrumb-root')
    expect(back).toHaveTextContent('ada')
    fireEvent.click(back)
    expect(screen.getByTestId('where')).toHaveTextContent('/members?member=ada')
    // The Mates page reads this to open the crewmate's Profile on Sessions.
    expect(screen.getByTestId('where')).toHaveAttribute('data-state', JSON.stringify({ openMateSessions: true }))
    expect(store.getState().chat.activeSlot).not.toBe('mate')
  })
})
