/* The crew window reads the peer's slot over HTTP and then follows the peer's event feed. The feed's
 * frames are fire-and-forget, so a row the peer sent while the feed was down is never replayed: when
 * the feed opens again the window has to read the peer's page again, as the chat page does on a
 * reconnect (hooks/websocket/reconnectCatchUp.ts). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'

const mocks = vi.hoisted(() => ({
  crewPeerGet: vi.fn(), crewPeerPost: vi.fn(), listInstances: vi.fn(), instancesCapabilities: vi.fn(),
  // The LOCAL slot routes. A crew window must never reach them: on a remote
  // slot they are what answered 409.
  continueSlot: vi.fn(), regenerateSlot: vi.fn(), rewind: vi.fn(), approveChatSlot: vi.fn(),
  chatSlotModel: vi.fn(), chatSlotAgent: vi.fn(), chatMode: vi.fn(), instancesApprovalState: vi.fn(),
}))
// Every other client call (the shared composer's own reads) answers empty.
vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/client')>('../api/client')).ApiError,
  api: new Proxy(mocks as Record<string | symbol, unknown>, {
    get: (t, prop) => {
      if (!(prop in t)) t[prop] = vi.fn().mockResolvedValue(prop === 'slashCommands' ? [] : {})
      return t[prop]
    },
  }),
  SEARCH_MIN_CHARS: 2,
}))

import CrewChatWindow from '../pages/chat/crew-window/CrewChatWindow'
import {
  openCrewWindow, closeCrewWindow, useCrewWindow, writeCrewDraft,
} from '../pages/chat/crew-window/crewWindowStore'

class FakeEventSource {
  static all: FakeEventSource[] = []
  static CLOSED = 2
  readyState = 0
  onopen?: () => void
  onerror?: () => void
  listeners: Record<string, ((e: MessageEvent) => void)[]> = {}
  close = vi.fn()
  constructor(public url: string) { FakeEventSource.all.push(this) }
  addEventListener(type: string, fn: (e: MessageEvent) => void) { (this.listeners[type] ||= []).push(fn) }
  emit(type: string, data: unknown) {
    for (const fn of this.listeners[type] || []) fn({ data: JSON.stringify(data) } as MessageEvent)
  }
}

function Host() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow target={target} /> : <div data-testid="no-window" />
}

let slotRow: Record<string, unknown>
let detail: Record<string, unknown>

function renderWindow() {
  const store = createTestStore({
    instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(
    <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>,
  )
  return qc
}

const PEER_ROW_WAIT = { timeout: 5000 }

beforeEach(() => {
  FakeEventSource.all = []
  vi.stubGlobal('EventSource', FakeEventSource)
  sessionStorage.clear()
  writeCrewDraft({ instanceId: 'cd-1', key: 'k1' }, '')
  slotRow = { key: 'k1', title: 'Build fix', running: false, interrupted: false }
  detail = { running: false, messages: [{ role: 'user', content: 'hi', ts: 't1' }, { role: 'assistant', content: 'hello', ts: 't2' }] }
  mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
  // The slot read asks the peer for `?crew=all`, so a Crew Mode root's crew
  // members are in the list the window picks its row from.
  mocks.crewPeerGet.mockImplementation((_id: string, path: string) =>
    Promise.resolve(path === 'api/chat/slots?crew=all' ? [{ key: 'other' }, slotRow] : detail))
  mocks.crewPeerPost.mockResolvedValue({ ok: true })
  mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
  mocks.instancesApprovalState.mockResolvedValue({ yolo: false })
  openCrewWindow({ instanceId: 'cd-1', key: 'k1' })
})

afterEach(() => {
  // Host subscribes to the store while the tree is still mounted here (RTL unmounts after this hook).
  act(() => { closeCrewWindow() })
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('CrewChatWindow after its event feed opens again', () => {
  it('shows a reply the peer sent while the feed was down, when EventSource retries by itself', async () => {
    renderWindow()
    await screen.findByText('hello', {}, PEER_ROW_WAIT)
    const es = FakeEventSource.all[0]
    act(() => { es.onopen?.() })
    // The tunnel blips: EventSource goes back to CONNECTING and the peer answers meanwhile.
    act(() => { es.readyState = 0; es.onerror?.() })
    detail = { ...detail, messages: [...(detail.messages as object[]), { role: 'assistant', content: 'sent while away', ts: 't3' }] }
    act(() => { es.readyState = 1; es.onopen?.() })
    expect(await screen.findByText('sent while away', {}, PEER_ROW_WAIT)).toBeTruthy()
  })

  it('shows it when the feed first fails to connect and EventSource then opens it', async () => {
    renderWindow()
    await screen.findByText('hello', {}, PEER_ROW_WAIT)
    const es = FakeEventSource.all[0]
    act(() => { es.readyState = 0; es.onerror?.() })
    detail = { ...detail, messages: [...(detail.messages as object[]), { role: 'assistant', content: 'sent while away', ts: 't3' }] }
    act(() => { es.readyState = 1; es.onopen?.() })
    expect(await screen.findByText('sent while away', {}, PEER_ROW_WAIT)).toBeTruthy()
  })

  it('shows it after the Lost live updates notice is retried', async () => {
    renderWindow()
    await screen.findByText('hello', {}, PEER_ROW_WAIT)
    act(() => { FakeEventSource.all[0].onopen?.() })
    act(() => { FakeEventSource.all[0].readyState = 2; FakeEventSource.all[0].onerror?.() })
    await screen.findByText('Lost live updates from devbox.')
    detail = { ...detail, messages: [...(detail.messages as object[]), { role: 'assistant', content: 'sent while away', ts: 't3' }] }
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(FakeEventSource.all).toHaveLength(2))
    act(() => { FakeEventSource.all[1].onopen?.() })
    expect(await screen.findByText('sent while away', {}, PEER_ROW_WAIT)).toBeTruthy()
  })

  it('reads nothing more when the feed opens for the first time, and both reads on a reopen', async () => {
    renderWindow()
    await screen.findByText('hello', {}, PEER_ROW_WAIT)
    const es = FakeEventSource.all[0]
    const before = mocks.crewPeerGet.mock.calls.length
    await act(async () => { es.onopen?.() })
    expect(mocks.crewPeerGet.mock.calls.length).toBe(before)
    // The same flush is enough to see a reopen's reads (the slot row and the page),
    // so the count above stayed flat because nothing was asked for.
    act(() => { es.readyState = 0; es.onerror?.() })
    await act(async () => { es.readyState = 1; es.onopen?.() })
    expect(mocks.crewPeerGet.mock.calls.map(c => c[1]).slice(before).sort())
      .toEqual(['api/chat/slots/k1?limit=200', 'api/chat/slots?crew=all'])
  })

  it('keeps a slots frame that lands while the reopen read of the slot is still out', async () => {
    const qc = renderWindow()
    await screen.findByText('hello', {}, PEER_ROW_WAIT)
    const es = FakeEventSource.all[0]
    let answerStale: (rows: unknown) => void = () => {}
    const stale = new Promise(r => { answerStale = r })
    const answer = mocks.crewPeerGet.getMockImplementation()!
    let held = false
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => {
      if (path !== 'api/chat/slots?crew=all' || held) return answer(id, path)
      held = true
      return stale
    })
    const slotReads = () => mocks.crewPeerGet.mock.calls.filter(c => c[1] === 'api/chat/slots?crew=all').length
    act(() => { es.readyState = 0; es.onerror?.() })
    await act(async () => { es.readyState = 1; es.onopen?.() })
    const afterReopen = slotReads()
    // The turn finishes while that read is out: the peer's frame says so first.
    slotRow = { ...slotRow, running: false, title: 'Done' }
    act(() => { es.emit('slots', [slotRow]) })
    await act(async () => { answerStale([{ ...slotRow, running: true, title: 'Build fix' }]) })
    // The stale answer settles, then the owed read runs and answers the current row.
    await waitFor(() => expect(qc.getQueryData(['crew-window', 'cd-1', 'k1', 'slot'])).toMatchObject({ running: false, title: 'Done' }), PEER_ROW_WAIT)
    expect(slotReads()).toBe(afterReopen + 1)
  })
})
