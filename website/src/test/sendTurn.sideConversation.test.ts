/**
 * A Side Chat question is not a message in the slot's own chat.
 *
 * Side Chat sends through `sendTurn` with the side wire (`/side/open` +
 * `/side/turn`) and the slot it is open on. `sendTurn` also does three things
 * that belong to a send into that slot's chat: it clears the slot's "steer not
 * recorded" note on submit, stamps the slot's Crewmates row as just written to
 * (`noteUserChat`), and reads the receipt for a Crew Mode steer record. A side
 * question is none of those, so it must leave the slot's state alone, while
 * the dashboard wire and an app embed's wire keep doing all three.
 *
 * Counts, not clocks: the roster rows stamped, the requests made, the note kept.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, renderHook } from '@testing-library/react'
import { SEND_ABORT_MS, sendTurn, type SendWire } from '../chat-core/transport/sendTurn'
import { SESSION_LOADING_WAIT_MS } from '../api/sessionLoading'
import { sideTurnWire } from '../pages/chat/sideTurnWire'
import { appApiSendWire } from '../app-sdk/appSendWire'
import type { AppApi } from '../app-sdk'
import { queryClient } from '../api/queryClient'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { __resetAuthRecoveryStateForTests, type MemberRosterRow } from '../api/client'
import { __resetCrewSteerNoticeForTests, noteCrewSteerReceipt, useCrewSteerNotice } from '../lib/crewSteerNotice'

const SLOT = 'member-radar'
const OTHER = 'member-scout'
const BEFORE = 1_000

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function seedRoster(): void {
  const row = (name: string, slot: string): MemberRosterRow => ({
    name, slug: name, slot_key: slot, last_active_ts: BEFORE, has_dm_message: false, has_user_dm_message: false,
  } as unknown as MemberRosterRow)
  queryClient.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, [row('radar', SLOT), row('scout', OTHER)])
}

/** Roster rows stamped as "the person just wrote to this DM". */
function stampedRows(): string[] {
  const rows = queryClient.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY) ?? []
  return rows.filter(r => (r.last_active_ts ?? 0) > BEFORE || r.has_user_dm_message === true).map(r => r.slot_key)
}

/** The "steer not recorded" note the slot's composer would render now. */
function currentNote(slot: string): string {
  const value = renderHook(() => useCrewSteerNotice(slot)).result.current
  cleanup()
  return value
}

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
  __resetAuthRecoveryStateForTests()
  __resetCrewSteerNoticeForTests()
  queryClient.clear()
  seedRoster()
})

afterEach(() => {
  vi.unstubAllGlobals()
  queryClient.clear()
  __resetCrewSteerNoticeForTests()
})

/** The side endpoints answer: open, then an accepted side turn. */
function sideEndpointsAccept(): void {
  fetchMock.mockImplementation(async (url: string) => {
    if (String(url).endsWith('/side/open')) return jsonResponse(200, { ok: true, open: true, messages: 0, last_run_id: '', created_at: '' })
    if (String(url).endsWith('/side/turn')) return jsonResponse(200, { ok: true, run_id: 'side-run-1', messages: 1 })
    return jsonResponse(404, { error: 'unexpected ' + String(url) })
  })
}

describe('a Side Chat question leaves the slot\'s own chat state alone', () => {
  it('does not stamp the crewmate\'s roster row as just written to', async () => {
    sideEndpointsAccept()
    const receipt = await sendTurn({ message: 'what does this function do?', slot: SLOT, wire: sideTurnWire(SLOT) })
    expect(receipt.status).toBe('dispatched')
    // The two calls of the side wire, and nothing on /api/chat.
    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual([
      `/api/chat/slots/${SLOT}/side/open`,
      `/api/chat/slots/${SLOT}/side/turn`,
    ])
    // The DM thread got no message: no row may read as just written to.
    expect(stampedRows()).toEqual([])
  })

  it('keeps the slot\'s "steer not recorded" note', async () => {
    noteCrewSteerReceipt(SLOT, { ledger_error: 'crew_log_off' })
    sideEndpointsAccept()
    await sendTurn({ message: 'side question', slot: SLOT, wire: sideTurnWire(SLOT) })
    expect(currentNote(SLOT)).toBe('crew_log_off')
  })

  it('a refused side question keeps the note too', async () => {
    noteCrewSteerReceipt(SLOT, { ledger_error: 'crew_log_off' })
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).endsWith('/side/open')) return jsonResponse(200, { ok: true, open: true, messages: 0, last_run_id: '', created_at: '' })
      return jsonResponse(409, { error: 'a side turn is already in flight' })
    })
    const receipt = await sendTurn({ message: 'side question', slot: SLOT, wire: sideTurnWire(SLOT) })
    expect(receipt.status).toBe('refused')
    expect(currentNote(SLOT)).toBe('crew_log_off')
  })
})

describe('a Side Chat question to a chat that is still loading', () => {
  const loading = () => jsonResponse(409, { error: 'Session is still loading', code: 'session_loading' })
  /** What reached the gateway, in order. */
  const asked = () => fetchMock.mock.calls.map(([url, init]) => [String(url).slice(`/api/chat/slots/${SLOT}/side/`.length), JSON.parse(String(init?.body)).question])
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it.each(['open', 'turn'])('refused on its %s is asked again until the chat takes it, once and in its order', async (refusedOn) => {
    sideEndpointsAccept()
    const answers = fetchMock.getMockImplementation()!
    let refusals = 2
    fetchMock.mockImplementation(async (url: string) => {
      if (!url.endsWith(`/side/${refusedOn}`) || refusals === 0) return answers(url)
      refusals -= 1
      // As the gateway holds it, inside each try's own deadline.
      await new Promise(resolve => setTimeout(resolve, SEND_ABORT_MS - 2_000))
      return loading()
    })
    const first = sendTurn({ message: 'first', slot: SLOT, wire: sideTurnWire(SLOT) })
    await vi.advanceTimersByTimeAsync(SEND_ABORT_MS)
    const second = sendTurn({ message: 'second', slot: SLOT, wire: sideTurnWire(SLOT) })
    await vi.runAllTimersAsync()
    await expect(Promise.all([first, second])).resolves.toMatchObject([{ status: 'dispatched' }, { status: 'dispatched' }])
    const turns = asked().filter(([what]) => what === 'turn').map(([, question]) => question)
    expect(turns).toEqual(refusedOn === 'turn' ? ['first', 'first', 'first', 'second'] : ['first', 'second'])
  })

  it('is handed back with the gateway\'s reason once the wait is used up', async () => {
    fetchMock.mockImplementation(async () => loading())
    const receipt = sendTurn({ message: 'first', slot: SLOT, wire: sideTurnWire(SLOT) })
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS + 5_000)
    await expect(receipt).resolves.toMatchObject({ status: 'refused', reason: 'Session is still loading' })
    expect(asked().every(([what]) => what === 'open')).toBe(true)
  })
})

describe('a send into the slot\'s own chat keeps its slot bookkeeping (as on the pin)', () => {
  it('the dashboard wire stamps the row and clears the old note on submit', async () => {
    noteCrewSteerReceipt(SLOT, { ledger_error: 'crew_log_off' })
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }))
    const receipt = await sendTurn({ message: 'hello', slot: SLOT })
    expect(receipt.status).toBe('dispatched')
    expect(stampedRows()).toEqual([SLOT])
    expect(currentNote(SLOT)).toBe('')
  })

  it('the dashboard wire still notes a steer\'s ledger error from its receipt', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true, steered: true, ledger_error: 'crew_log_off' }))
    await sendTurn({ message: 'steer', slot: SLOT, steer: true })
    expect(currentNote(SLOT)).toBe('crew_log_off')
  })

  it('an app embed\'s wire stamps the row and clears the old note on submit', async () => {
    noteCrewSteerReceipt(SLOT, { ledger_error: 'crew_log_off' })
    const post = vi.fn().mockResolvedValue({ ok: true })
    const wire = appApiSendWire({ post } as unknown as AppApi, 'radar', 'demo-app')
    const receipt = await sendTurn({ message: 'hello', slot: SLOT, wire })
    expect(receipt.status).toBe('dispatched')
    expect(post).toHaveBeenCalledTimes(1)
    expect(stampedRows()).toEqual([SLOT])
    expect(currentNote(SLOT)).toBe('')
  })

  it('any other injected wire keeps the same slot bookkeeping', async () => {
    const wire: SendWire = () => Promise.resolve(jsonResponse(200, { ok: true }))
    await sendTurn({ message: 'hello', slot: OTHER, wire })
    expect(stampedRows()).toEqual([OTHER])
  })
})
