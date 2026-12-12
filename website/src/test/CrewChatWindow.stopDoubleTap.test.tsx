/**
 * A double-tap on a crew window's Stop must stay one soft stop, as it does in
 * the chat pane and the embed. The peer's stop route hard-kills on ANY second
 * press (and drops its queued messages), so two presses inside the arming
 * window must reach it as one.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'

const mocks = vi.hoisted(() => ({
  crewPeerGet: vi.fn(), crewPeerPost: vi.fn(), listInstances: vi.fn(), instancesCapabilities: vi.fn(),
  instancesApprovalState: vi.fn(),
}))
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
import { openCrewWindow, closeCrewWindow, useCrewWindow, writeCrewDraft } from '../pages/chat/crew-window/crewWindowStore'
import { FORCE_KILL_ARMING_MS } from '../utils/stopDebounce'
import { ApiError } from '../api/apiError'

class FakeEventSource {
  static all: FakeEventSource[] = []
  static CLOSED = 2
  readyState = 0
  close = vi.fn()
  listeners: Record<string, ((e: MessageEvent) => void)[]> = {}
  constructor(public url: string) { FakeEventSource.all.push(this) }
  addEventListener(type: string, fn: (e: MessageEvent) => void) { (this.listeners[type] ||= []).push(fn) }
  emit(type: string, data: unknown) {
    for (const fn of this.listeners[type] || []) fn({ data: JSON.stringify(data) } as MessageEvent)
  }
}

function Host() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow target={target} /> : null
}

const PEER_ROW_WAIT = { timeout: 5000 }
let slotRow: Record<string, unknown>
const stopPosts = () => mocks.crewPeerPost.mock.calls.map(c => String(c[1])).filter(p => /\/stop(\?|$)/.test(p))

beforeEach(() => {
  FakeEventSource.all = []
  vi.stubGlobal('EventSource', FakeEventSource)
  sessionStorage.clear()
  writeCrewDraft({ instanceId: 'cd-1', key: 'k1' }, '')
  slotRow = { key: 'k1', title: 'Build fix', running: true, interrupted: false, turn: 1 }
  const detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }] }
  mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
  mocks.crewPeerGet.mockImplementation((_id: string, path: string) =>
    Promise.resolve(path === 'api/chat/slots?crew=all' ? [slotRow] : detail))
  mocks.crewPeerPost.mockResolvedValue({ ok: true })
  mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
  mocks.instancesApprovalState.mockResolvedValue({ yolo: false })
  openCrewWindow({ instanceId: 'cd-1', key: 'k1' })
})

afterEach(() => {
  act(() => { closeCrewWindow() })
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

/** Pin the clock the press protocol reads (`Date.now`); timers stay real. */
function pinClock(at: number) {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(at)
}
const T0 = Date.UTC(2026, 0, 1)

function renderWindow() {
  const store = createTestStore({
    instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>,
  )
}

describe('CrewChatWindow Stop double-tap', () => {
  it('sends one stop for two presses inside the arming window', async () => {
    renderWindow()
    const stop = await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT)
    pinClock(T0)
    fireEvent.click(stop)
    vi.setSystemTime(T0 + FORCE_KILL_ARMING_MS - 50)
    // Whatever control the first press left (the pending one, once fixed).
    fireEvent.click(screen.getByRole('button', { name: /Stop generation|Stopping|Force/ }))
    await waitFor(() => expect(stopPosts().length).toBeGreaterThan(0))
    expect(stopPosts()).toEqual(['api/chat/slots/k1/stop'])
  })

  it('starts over when the peer begins its next turn', async () => {
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop generation' })).toBeNull())
    act(() => FakeEventSource.all[0].emit('slots', [{ ...slotRow, turn: 2, stop_state: 'idle' }]))
    expect(await screen.findByRole('button', { name: 'Stop generation' })).toBeTruthy()
  })

  it('still shows the refused notice, and offers a fresh Stop, when the peer refuses the stop', async () => {
    mocks.crewPeerPost.mockRejectedValue(new ApiError(400, 'peer refused', JSON.stringify({ error: 'peer refused' })))
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT))
    expect(await screen.findByText(/refused that action/)).toBeTruthy()
    // A definite refusal armed nothing on the peer: the next press is a soft one.
    expect(await screen.findByRole('button', { name: 'Stop generation' })).toBeTruthy()
  })

  it('says nothing was stopped when the peer answers the stop with ok: false', async () => {
    mocks.crewPeerPost.mockResolvedValue({ ok: false, error: 'could not pause the scheduled run' })
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT))
    const notice = await screen.findByTestId('crew-window-stop-error')
    expect(notice.textContent).toMatch(/Couldn't stop this turn/)
    expect(notice.textContent).toMatch(/could not pause the scheduled run/)
    expect(await screen.findByRole('button', { name: 'Stop generation' })).toBeTruthy()
  })

  it('keeps the stop pending when the press got no answer', async () => {
    mocks.crewPeerPost.mockRejectedValue(new TypeError('Failed to fetch'))
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT))
    expect(await screen.findByText(/refused that action/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Stop generation' })).toBeNull()
  })

  it('keeps the stop pending when the crew proxy says the crew did not answer', async () => {
    mocks.crewPeerPost.mockRejectedValue(new ApiError(502, 'peer did not answer', JSON.stringify({ error: 'peer did not answer', code: 'proxy_peer_unreachable' })))
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT))
    const notice = await screen.findByTestId('crew-window-unreachable')
    // The press may have armed the crew's cancel, so the next one is a deliberate force.
    expect(screen.queryByRole('button', { name: 'Stop generation' })).toBeNull()
    // Closing that notice leaves no second, stale stop notice in its place.
    fireEvent.click(within(notice).getByRole('button', { name: /dismiss/i }))
    await waitFor(() => expect(screen.queryByTestId('crew-window-unreachable')).toBeNull())
    expect(screen.queryByTestId('crew-window-stop-error')).toBeNull()
  })

  it('sends the second press as a force stop once the arming window has passed', async () => {
    renderWindow()
    const stop = await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT)
    pinClock(T0)
    fireEvent.click(stop)
    vi.setSystemTime(T0 + FORCE_KILL_ARMING_MS + 50)
    fireEvent.click(screen.getByRole('button', { name: /Stop generation|Stopping|Force/ }))
    await waitFor(() => expect(stopPosts()).toHaveLength(2))
    expect(stopPosts()).toEqual(['api/chat/slots/k1/stop', 'api/chat/slots/k1/stop?force=true'])
  })
})
