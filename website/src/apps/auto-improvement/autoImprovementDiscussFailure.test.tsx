/**
 * A Discuss button whose chat could not be started says why.
 *
 * `useAgentSession` records the failure in its `error`; the page used to read only
 * `openSession` and `busy`, so a refused folder or slot create, or a declined first turn,
 * left the person with a click that did nothing. These tests drive the real hook with the
 * store dispatch, the chat folder API and the send transport faked, and read what the page
 * shows.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'

const { dispatch, apiMock, sendTurn, createSlotResult } = vi.hoisted(() => ({
  dispatch: vi.fn(),
  apiMock: {
    chatFolders: vi.fn(),
    createChatFolder: vi.fn(),
    renameSlot: vi.fn(),
    chatSlotDetail: vi.fn(),
  },
  sendTurn: vi.fn(),
  createSlotResult: { next: [] as Array<() => Promise<unknown>> },
}))

vi.mock('../../store', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../store')>()
  return { ...real, useAppDispatch: () => dispatch }
})
vi.mock('../../store/chatSlice', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../store/chatSlice')>()
  return {
    ...real,
    createSlot: (arg: unknown) => ({ type: 'createSlot', arg }),
    switchSlot: (arg: unknown) => ({ type: 'switchSlot', arg }),
    deleteSlot: (arg: unknown) => ({ type: 'deleteSlot', arg }),
    requestSlotFolderOpen: (arg: unknown) => ({ type: 'requestSlotFolderOpen', arg }),
  }
})
vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return { ...real, api: { ...real.api, ...apiMock } }
})
vi.mock('../../chat-core/transport/sendTurn', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../chat-core/transport/sendTurn')>()
  return { ...real, sendTurn }
})

import { createTestStore } from '../../test/helpers'
import AutoImprovementPage from './AutoImprovementPage'

const FINDINGS = [
  { fp: 'f1', kind: 'bug', target: 'src/cache.py::get', status: 'filed', pr: 'https://github.com/zzq/fabric/pull/9' },
  { fp: 'f2', kind: 'perf', target: 'src/index.py::scan', status: 'filed' },
]

// Chain: GET /findings, then GET /pr-status for the row. Two sequential answers can exceed the
// 1000 ms default, so the wait on the PR row allows 5000 ms, as the page's coverage test does.
const PR_CHAIN = { timeout: 5000 }

function respond(url: string, init?: RequestInit) {
  const json = (body: unknown) => ({ ok: true, status: 200, json: async () => body })
  if (init?.method === 'PUT') return json({ session: { slot_key: 'slot-1', status: 'open' } })
  if (url.includes('/sessions/')) return json({ session: null })
  if (url.includes('/pr-status')) {
    return json({ ok: true, url: 'https://github.com/zzq/fabric/pull/9', number: 9, title: 'Tune the cache', verdict: 'READY' })
  }
  if (url.includes('/findings')) return json({ findings: FINDINGS })
  if (url.includes('/ruler')) return json({ status: 'calibrated', primary: { label: 'p95 latency' } })
  if (url.includes('/config')) {
    return json({ target_display: 'zzq/fabric', target_url: 'https://github.com/zzq/fabric', branch: 'origin/main' })
  }
  return json({})
}

function mountPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={createTestStore()}>
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <AutoImprovementPage />
        </QueryClientProvider>
      </MemoryRouter>
    </Provider>,
  )
}

/** Did the page's hook switch to the new slot, its last step after a chat starts? */
const openedChat = () =>
  dispatch.mock.calls.some((c) => (c[0] as { type: string }).type === 'switchSlot')

beforeEach(() => {
  vi.resetAllMocks()
  createSlotResult.next = []
  dispatch.mockImplementation((action: { type: string }) => ({
    unwrap: () => {
      if (action.type !== 'createSlot') return Promise.resolve(undefined)
      const next = createSlotResult.next.shift()
      return next ? next() : Promise.resolve({ key: 'slot-1' })
    },
  }))
  apiMock.chatFolders.mockResolvedValue([{ id: 'f1', name: 'Auto-Improve - zzq/fabric' }])
  sendTurn.mockResolvedValue({ status: 'dispatched', body: {} })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => respond(String(input), init)))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const rejectSlotCreate = (message: string) => {
  createSlotResult.next.push(() => Promise.reject(new Error(message)))
}

describe('Discuss buttons report a chat that could not be started', () => {
  it('shows the reason when the ruler discussion cannot create its slot', async () => {
    rejectSlotCreate('chat is unavailable right now')
    mountPage()
    // The folder name comes from /config and the button from /ruler: wait for both.
    await screen.findByText('zzq/fabric')
    await screen.findByText(/p95 latency/)
    fireEvent.click(screen.getByRole('button', { name: 'Discuss the ruler' }))
    expect(await screen.findByText(/chat is unavailable right now/)).toBeTruthy()
    // The notice names the action that failed, not only the host's raw reason.
    expect(screen.getByText('Could not start a new session')).toBeTruthy()
  })

  it('shows the reason beside a pull request whose discussion cannot start', async () => {
    apiMock.chatFolders.mockRejectedValue(new Error('folder list refused'))
    mountPage()
    const discuss = await screen.findByRole('button', { name: 'Discuss this pull request' }, PR_CHAIN)
    fireEvent.click(discuss)
    const row = discuss.closest('tr') as HTMLElement
    expect(await within(row).findByText(/folder list refused/)).toBeTruthy()
  })

  it('shows the reason under the finding whose discussion cannot create its slot', async () => {
    rejectSlotCreate('slot create refused')
    mountPage()
    // The folder name comes from /config: wait for it before pressing.
    await screen.findByText('zzq/fabric')
    const buttons = await screen.findAllByRole('button', { name: 'Discuss this finding' })
    expect(buttons).toHaveLength(FINDINGS.length)
    const pressed = buttons[buttons.length - 1]
    fireEvent.click(pressed)
    const row = pressed.closest('li') as HTMLElement
    expect(await within(row).findByText(/slot create refused/)).toBeTruthy()
    // Only the pressed row and nowhere else: not the other finding, not the ruler card.
    expect(screen.getAllByText(/slot create refused/)).toHaveLength(1)
  })

  it('shows each failure beside its own button when two opens overlap', async () => {
    let rejectRuler: (e: Error) => void = () => {}
    createSlotResult.next.push(() => new Promise((_, reject) => { rejectRuler = reject }))
    rejectSlotCreate('slot create refused')
    mountPage()
    await screen.findByText('zzq/fabric')
    await screen.findByText(/p95 latency/)
    fireEvent.click(screen.getByRole('button', { name: 'Discuss the ruler' }))
    await waitFor(() => expect(createSlotResult.next).toHaveLength(1))
    const finding = (await screen.findAllByRole('button', { name: 'Discuss this finding' }))[0]
    fireEvent.click(finding)
    const row = finding.closest('li') as HTMLElement
    await within(row).findByText(/slot create refused/)
    rejectRuler(new Error('ruler chat refused'))
    const rulerReason = await screen.findByText(/ruler chat refused/)
    // The ruler's failure lands in the ruler card, never under the finding row.
    expect(rulerReason.closest('li')).toBeNull()
    expect(within(row).queryByText(/slot create refused/)).toBeNull()
  })

  it('still shows the reason when the repository loads while the open is pending', async () => {
    let releaseConfig: () => void = () => {}
    const configHeld = new Promise<void>((resolve) => { releaseConfig = resolve })
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes('/config')) await configHeld
      return respond(String(input), init)
    }))
    // Before /config answers, the page names the repository 'repository'.
    apiMock.chatFolders.mockResolvedValue([{ id: 'f0', name: 'Auto-Improve - repository' }])
    let rejectRuler: (e: Error) => void = () => {}
    createSlotResult.next.push(() => new Promise((_, reject) => { rejectRuler = reject }))
    mountPage()
    await screen.findByText(/p95 latency/)
    fireEvent.click(screen.getByRole('button', { name: 'Discuss the ruler' }))
    await waitFor(() => expect(createSlotResult.next).toHaveLength(0))
    releaseConfig()
    await screen.findByText('zzq/fabric')
    rejectRuler(new Error('chat is unavailable right now'))
    expect(await screen.findByText(/chat is unavailable right now/)).toBeTruthy()
  })

  it('shows the reason when the host declines the first turn', async () => {
    sendTurn.mockResolvedValue({ status: 'refused', body: {}, reason: 'host is busy' })
    mountPage()
    // The folder name comes from /config and the button from /ruler: wait for both.
    await screen.findByText('zzq/fabric')
    await screen.findByText(/p95 latency/)
    fireEvent.click(screen.getByRole('button', { name: 'Discuss the ruler' }))
    expect(await screen.findByText(/host is busy/)).toBeTruthy()
    // The refused turn's message already opens with the failed action, so it is said once.
    expect(screen.getAllByText(/Could not start a new session/)).toHaveLength(1)
    expect(dispatch.mock.calls.some((c) => (c[0] as { type: string }).type === 'deleteSlot')).toBe(true)
  })

  it('clears the reason when a later try starts the chat', async () => {
    rejectSlotCreate('chat is unavailable right now')
    mountPage()
    // The folder name comes from /config and the button from /ruler: wait for both.
    await screen.findByText('zzq/fabric')
    await screen.findByText(/p95 latency/)
    const discuss = screen.getByRole('button', { name: 'Discuss the ruler' })
    fireEvent.click(discuss)
    await screen.findByText(/chat is unavailable right now/)
    fireEvent.click(discuss)
    await waitFor(() => expect(openedChat()).toBe(true))
    expect(screen.queryByText(/chat is unavailable right now/)).toBeNull()
  })

  it('lets a person dismiss the notice, in the pull request row and on the ruler', async () => {
    apiMock.chatFolders.mockRejectedValue(new Error('folder list refused'))
    mountPage()
    await screen.findByText('zzq/fabric')
    const prDiscuss = await screen.findByRole('button', { name: 'Discuss this pull request' }, PR_CHAIN)
    fireEvent.click(prDiscuss)
    const row = prDiscuss.closest('tr') as HTMLElement
    await within(row).findByText(/folder list refused/)
    fireEvent.click(within(row).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(within(row).queryByText(/folder list refused/)).toBeNull())

    await screen.findByText(/p95 latency/)
    fireEvent.click(screen.getByRole('button', { name: 'Discuss the ruler' }))
    await screen.findByText(/folder list refused/)
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(screen.queryByText(/folder list refused/)).toBeNull())
  })

  it('shows nothing when the chat starts', async () => {
    mountPage()
    // The folder name comes from /config and the button from /ruler: wait for both.
    await screen.findByText('zzq/fabric')
    await screen.findByText(/p95 latency/)
    fireEvent.click(screen.getByRole('button', { name: 'Discuss the ruler' }))
    await waitFor(() => expect(openedChat()).toBe(true))
    expect(screen.queryByRole('alert')).toBeNull()
  })
})
