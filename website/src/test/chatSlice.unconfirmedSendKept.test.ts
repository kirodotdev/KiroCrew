import { describe, it, expect, afterEach, vi } from 'vitest'
import './mockApiClient'
import { configureStore } from '@reduxjs/toolkit'
import reducer, { appendMessage, dropUnconfirmedRow, markSendUnconfirmed, OLDER_PAGE_LIMIT, refreshSlot, selectSlotPendingApproval, sseChatMessage, startLocalTurn, switchSlot } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import { api } from '../api/client'
import { __resetDeliveryWarningsForTests, warnDeliveryUnconfirmed } from '../utils/deliveryWarning'
import type { ChatMessage } from '../types'

/**
 * A send whose receipt missed the deadline and that the gateway never stored
 * (#53865). Its page strip is the one exit that hands the text back, so a slot
 * refresh or a chat switch whose page carries the send nowhere keeps the bubble
 * rather than rebuilding the view without it, while an idle page still ends
 * the run (Stop gives way to Send).
 */

const SLOT = 'open-slot'
const init = () => reducer(undefined, { type: '@@INIT' })

const user = (content: string, meta: Record<string, unknown>, ts = '2026-10-09T13:40:00.000Z'): ChatMessage =>
  ({ role: 'user', content, cls: '', ts, meta })
const reply = (content: string, mid: string, ts = '2026-10-09T13:00:01.000Z'): ChatMessage =>
  ({ role: 'assistant', content, cls: '', ts, meta: { mid } })
const history = () => [user('first', { sendId: 's-0', mid: 'm-0' }, '2026-10-09T13:00:00.000Z'), reply('first reply', 'm-0a')]

/** A row's identities as the thunks record them at dispatch (`rowIdentities`). */
const idsOf = (m: ChatMessage): string[] => [
  typeof m.meta?.mid === 'string' && m.meta.mid ? `mid:${m.meta.mid}` : '',
  typeof m.meta?.sendId === 'string' && m.meta.sendId ? `send:${m.meta.sendId}` : '',
].filter(Boolean)

let req = 0
function switchTo(state: ReturnType<typeof init>, key: string, messages: ChatMessage[], extra: Record<string, unknown> = {}) {
  req += 1
  let s = reducer(state, { type: 'chat/switchSlot/pending', meta: { arg: key, requestId: `sw${req}`, requestStatus: 'pending' } })
  const idsAtDispatch = s.messages.flatMap(idsOf)
  s = reducer(s, {
    type: 'chat/switchSlot/fulfilled',
    meta: { arg: key, requestId: `sw${req}`, requestStatus: 'fulfilled' },
    payload: { key, messages, running: false, hasMore: false, queue: [], idsAtDispatch, ...extra },
  })
  return s
}

function refreshLands(state: ReturnType<typeof init>, messages: ChatMessage[], extra: Record<string, unknown> = {}) {
  req += 1
  const idsAtDispatch = state.messages.flatMap(idsOf)
  return reducer(state, {
    type: 'chat/refreshSlot/fulfilled',
    meta: { arg: SLOT, requestId: `rf${req}`, requestStatus: 'fulfilled' },
    payload: {
      key: SLOT, messages, running: false, hasMore: false, queue: [],
      refreshSeq: req, liveFrameSeqAtDispatch: state.liveFrameSeq ?? 0, idsAtDispatch, ...extra,
    },
  })
}

/** The slot open with one finished exchange, then a send that went response-late. */
function lostSend(sendId = 's-lost', content = 'lost') {
  let s = switchTo(init(), SLOT, history())
  s = reducer(s, startLocalTurn(SLOT))
  s = reducer(s, appendMessage(user(content, { sendId, optimistic: true })))
  return reducer(s, markSendUnconfirmed({ slot: SLOT, sendId }))
}

const contents = (s: ReturnType<typeof init>) => s.messages.map(m => m.content)
/** The WARN row the delivery warning adds under the bubble. */
const notice = (sendId: string, content: string): ChatMessage => ({ role: 'notice', content, cls: '', meta: { deliveryNoticeFor: sendId } })

afterEach(() => __resetDeliveryWarningsForTests())

describe('a refresh whose page carries the unconfirmed send nowhere', () => {
  it('keeps the bubble its page strip still offers, and ends the run', () => {
    const s = refreshLands(lostSend(), history(), { pageWarned: ['s-lost'] })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost'])
    expect(s.messages[2].meta?.deliveryUnconfirmed).toBe(true)
    expect(s.slotRunning).toBe(false)
    expect(s.pendingTurnSlot).toBeNull()
  })

  it('keeps two lost sends in order above a later delivered one', () => {
    let s = lostSend('s-a1', 'a1')
    s = reducer(s, appendMessage(user('a2', { sendId: 's-a2', optimistic: true })))
    s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: 's-a2' }))
    s = reducer(s, appendMessage(user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z')))
    s = reducer(s, appendMessage(reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')))
    const page = [...history(), user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z'), reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')]
    s = refreshLands(s, page, { pageWarned: ['s-a1', 's-a2'] })
    expect(contents(s)).toEqual(['first', 'first reply', 'a1', 'a2', 'b', 'b reply'])
  })

  it('stays above a card the tab never showed, so the approval bar still reads it', () => {
    // Another window's turn raised the card; this tab sees it first on the refresh page.
    const card: ChatMessage = {
      role: 'permission', content: 'approve rm?', cls: JSON.stringify({ request_id: 'req-9', tool_input: 'rm x', is_read_only: '' }),
      ts: '2026-10-09T13:45:00.000Z', meta: { mid: 'm-card', approval_id: 'req-9' },
    }
    const s = refreshLands(lostSend(), [...history(), card], { pageWarned: ['s-lost'] })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost', 'approve rm?'])
    expect(selectSlotPendingApproval({ chat: s } as never, SLOT)?.meta?.approval_id).toBe('req-9')
  })

  it('shows the send once when a later page starts below the kept bubble and carries the saved copy', () => {
    const elsewhere = () => [user('from elsewhere', { sendId: 's-x', mid: 'm-x' }, '2026-10-09T13:50:00.000Z'), reply('elsewhere reply', 'm-xr', '2026-10-09T13:50:01.000Z')]
    let s = refreshLands(lostSend(), [...history(), ...elsewhere()], { pageWarned: ['s-lost'] })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost', 'from elsewhere', 'elsewhere reply'])
    // The gateway stored the send after all and this tab missed its echo. Two saved rows sit above the page.
    const saved = user('lost', { sendId: 's-lost', mid: 'm-lost' }, '2026-10-09T13:51:00.000Z')
    s = refreshLands(s, [...elsewhere(), saved], { pageWarned: ['s-lost'], hasMore: true, nextBefore: 2 })
    expect(contents(s)).toEqual(['first', 'first reply', 'from elsewhere', 'elsewhere reply', 'lost'])
    expect(s.messages.filter(m => m.meta?.sendId === 's-lost').map(m => m.meta?.mid)).toEqual(['m-lost'])
    expect(s.slotHasMore).toBe(false)
  })

  it('a fresh chat\'s first send stays above a card the tab never showed', () => {
    // Nothing identified sits above the bubble, so it goes ahead of the first row written after it.
    let s = switchTo(init(), SLOT, [])
    s = reducer(s, startLocalTurn(SLOT))
    s = reducer(s, appendMessage(user('first try', { sendId: 's-new', optimistic: true }, '2026-10-09T13:40:00.000Z')))
    s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: 's-new' }))
    const card: ChatMessage = {
      role: 'permission', content: 'approve ls?', cls: JSON.stringify({ request_id: 'req-3', tool_input: 'ls', is_read_only: '' }),
      ts: '2026-10-09T13:42:00.000Z', meta: { mid: 'm-card3', approval_id: 'req-3' },
    }
    s = refreshLands(s, [card], { pageWarned: ['s-new'] })
    expect(contents(s)).toEqual(['first try', 'approve ls?'])
    expect(selectSlotPendingApproval({ chat: s } as never, SLOT)?.meta?.approval_id).toBe('req-3')
  })

  it('does not bring back a bubble the person removed before the page landed', () => {
    const s = reducer(lostSend(), dropUnconfirmedRow({ slot: SLOT, sendId: 's-lost' }))
    expect(contents(refreshLands(s, history(), { pageWarned: ['s-lost'] }))).toEqual(['first', 'first reply'])
  })

  it('leaves a send that raised no page strip to the page, as before', () => {
    expect(contents(refreshLands(lostSend(), history()))).toEqual(['first', 'first reply'])
  })

  it('does not keep a send the page carries inside a merged row', () => {
    const page = [...history(), user('merged', { sendId: 's-other', sendIds: ['s-lost', 's-other'], mid: 'm-merged' })]
    expect(contents(refreshLands(lostSend(), page, { pageWarned: ['s-lost'] }))).toEqual(['first', 'first reply', 'merged'])
  })

  it('does not double a send the page lists in its queue', () => {
    const s = refreshLands(lostSend(), history(), {
      pageWarned: ['s-lost'],
      queue: [{ sendId: 's-lost', queueId: 'q-1', content: 'lost', ts: '2026-10-09T13:40:00.000Z' }],
    })
    expect(s.messages.filter(m => m.content === 'lost').map(m => m.role)).toEqual(['queued'])
  })
})

describe('a chat switch after the unconfirmed send\'s run settled', () => {
  it('keeps the bubble and does not bring Stop back', () => {
    let s = refreshLands(lostSend(), history(), { pageWarned: ['s-lost'] })
    s = switchTo(s, 'other-slot', [])
    const page = history()
    s = switchTo(s, SLOT, page, { pageWarned: ['s-lost'] })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost'])
    expect(s.messages[2].meta?.deliveryUnconfirmed).toBe(true)
    expect(s.slotRunning).toBe(false)
    // The bubble went into the view, not into the action's own page.
    expect(page).toHaveLength(2)
  })

  it('draws the bubble once when the head kept above the page already holds it', () => {
    let s = lostSend()
    s = reducer(s, appendMessage(user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z')))
    s = reducer(s, appendMessage(reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')))
    s = refreshLands(s, [...history(), user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z'), reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')], { pageWarned: ['s-lost'] })
    s = switchTo(s, 'other-slot', [])
    // A bounded window that starts at `b`: the cache above it is kept as the head.
    s = switchTo(s, SLOT, [user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z'), reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')], { pageWarned: ['s-lost'] })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost', 'b', 'b reply'])
  })

  it('leaves the bubble out of the kept head\'s count, so Load earlier still reaches the oldest row', () => {
    let s = lostSend()
    s = reducer(s, appendMessage(user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z')))
    s = reducer(s, appendMessage(reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')))
    s = refreshLands(s, [...history(), user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z'), reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')], { pageWarned: ['s-lost'] })
    s = switchTo(s, 'other-slot', [])
    // Three saved rows sit above `b`; the kept head holds two of them and the bubble.
    s = switchTo(s, SLOT, [user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z'), reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')], { pageWarned: ['s-lost'], hasMore: true, nextBefore: 3 })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost', 'b', 'b reply'])
    expect(s.slotHasMore).toBe(true)
    expect(s.slotOldestIndex).toBe(1)
  })
  it('does not let a bubble seated below a live card hide the approval bar', () => {
    // The switch back placed the lost send under a card the gateway still waits on.
    const card: ChatMessage = {
      role: 'permission', content: 'approve rm?', cls: JSON.stringify({ request_id: 'req-7', tool_input: 'rm x', is_read_only: '' }),
      ts: '2026-10-09T13:39:00.000Z', meta: { mid: 'm-card7', approval_id: 'req-7' },
    }
    let s = switchTo(init(), SLOT, [...history(), card], { running: true })
    s = reducer(s, appendMessage(user('lost', { sendId: 's-lost', optimistic: true })))
    expect(selectSlotPendingApproval({ chat: s } as never, SLOT)).toBeNull()
    s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: 's-lost' }))
    expect(contents(s)).toEqual(['first', 'first reply', 'approve rm?', 'lost'])
    expect(selectSlotPendingApproval({ chat: s } as never, SLOT)?.meta?.approval_id).toBe('req-7')
  })
})

describe('a background pane\'s warm read while the unconfirmed send waits', () => {
  /** Another window's turn on the slot, still waiting on its card. Fresh rows per payload: a
   *  reducer freezes the rows it stores. */
  const later = (): ChatMessage[] => [
    user('from elsewhere', { sendId: 's-x', mid: 'm-x' }, '2026-10-09T13:50:00.000Z'),
    { role: 'permission', content: 'approve cat?', cls: JSON.stringify({ request_id: 'req-5', tool_input: 'cat x', is_read_only: '' }),
      ts: '2026-10-09T13:50:01.000Z', meta: { mid: 'm-card5', approval_id: 'req-5' } },
  ]
  const warm = (s: ReturnType<typeof init>, hasMore = false, extra: Record<string, unknown> = {}) => reducer(s, {
    type: 'chat/warmSlotCache/fulfilled',
    meta: { arg: SLOT, requestId: `warm${++req}`, requestStatus: 'fulfilled' },
    payload: { key: SLOT, messages: [...history(), ...later()], running: true, hasMore, queue: [], ...extra },
  })

  it('keeps the bubble above a turn the pane never showed, so the switch back still reads its card', () => {
    let s = refreshLands(lostSend(), history(), { pageWarned: ['s-lost'] })
    s = switchTo(s, 'other-slot', [])
    s = warm(s)
    // The next warm anchors below the seated bubble, and still keeps it there.
    s = warm(s)
    expect((s.slotMessages[SLOT] ?? []).map(m => m.content)).toEqual(['first', 'first reply', 'lost', 'from elsewhere', 'approve cat?'])
    s = switchTo(s, SLOT, [...history(), ...later()], { pageWarned: ['s-lost'], running: true })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost', 'from elsewhere', 'approve cat?'])
    expect(selectSlotPendingApproval({ chat: s } as never, SLOT)?.meta?.approval_id).toBe('req-5')
  })

  it('keeps the bubble and its notice when a rewind elsewhere replaces the cache with a shorter history', () => {
    // A settled lost send with its WARN notice, seated above the other window's turn by a first warm
    // whose bounded read retains the server's count.
    let s = switchTo(init(), SLOT, history())
    s = reducer(s, appendMessage(user('lost', { sendId: 's-lost', optimistic: true })))
    s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: 's-lost' }))
    s = reducer(s, appendMessage(notice('s-lost', 'lost not confirmed')))
    s = switchTo(s, 'other-slot', [])
    s = warm(s, false, { total: 4, boundedRead: true })
    // Edit & Resend in another tab rewrote the chat from its first message: the count falls and no row is shared.
    const rewound = (): ChatMessage[] => [
      user('edited', { sendId: 's-e', mid: 'm-e' }, '2026-10-09T13:55:00.000Z'), reply('edited reply', 'm-er', '2026-10-09T13:55:01.000Z')]
    s = warm(s, false, { messages: rewound(), total: 2, boundedRead: true })
    expect((s.slotMessages[SLOT] ?? []).map(m => m.content)).toEqual(['lost', 'lost not confirmed', 'edited', 'edited reply'])
    s = switchTo(s, SLOT, rewound(), { pageWarned: ['s-lost'] })
    expect(contents(s)).toEqual(['lost', 'lost not confirmed', 'edited', 'edited reply'])
    expect(s.messages[0].meta?.deliveryUnconfirmed).toBe(true)
  })

  it('keeps each WARN notice under its bubble', () => {
    // Two lost sends whose run already settled (no pending turn), each with its WARN notice.
    let s = switchTo(init(), SLOT, history())
    for (const [id, text] of [['s-lost', 'lost'], ['s-lost2', 'lost 2']]) {
      s = reducer(s, appendMessage(user(text, { sendId: id, optimistic: true })))
      s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: id }))
      s = reducer(s, appendMessage(notice(id, `${text} not confirmed`)))
    }
    s = switchTo(s, 'other-slot', [])
    s = warm(s, true)
    expect((s.slotMessages[SLOT] ?? []).map(m => m.content))
      .toEqual(['first', 'first reply', 'lost', 'lost not confirmed', 'lost 2', 'lost 2 not confirmed', 'from elsewhere', 'approve cat?'])
  })

  it('keeps each notice under its own bubble in the head the switch back keeps', () => {
    let s = switchTo(init(), SLOT, history())
    for (const [id, text] of [['s-lost', 'lost'], ['s-lost2', 'lost 2']]) {
      s = reducer(s, appendMessage(user(text, { sendId: id, optimistic: true })))
      s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: id }))
      s = reducer(s, appendMessage(notice(id, `${text} not confirmed`)))
    }
    s = switchTo(s, 'other-slot', [])
    s = warm(s, true)
    s = switchTo(s, SLOT, later(), { pageWarned: ['s-lost', 's-lost2'], running: true, hasMore: true, nextBefore: 3 })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost', 'lost not confirmed', 'lost 2', 'lost 2 not confirmed', 'from elsewhere', 'approve cat?'])
  })

  it('leaves the bubble and its notice out of the kept head\'s count on the switch back', () => {
    let s = switchTo(init(), SLOT, history())
    s = reducer(s, appendMessage(user('lost', { sendId: 's-lost', optimistic: true })))
    s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: 's-lost' }))
    s = reducer(s, appendMessage(notice('s-lost', 'lost not confirmed')))
    s = switchTo(s, 'other-slot', [])
    s = warm(s, true)
    // Three saved rows sit above `from elsewhere`; the kept head holds two of them, the bubble and its notice.
    s = switchTo(s, SLOT, later(), { pageWarned: ['s-lost'], running: true, hasMore: true, nextBefore: 3 })
    expect(contents(s)).toEqual(['first', 'first reply', 'lost', 'lost not confirmed', 'from elsewhere', 'approve cat?'])
    expect(s.slotHasMore).toBe(true)
    expect(s.slotOldestIndex).toBe(1)
  })

  it('leaves a send whose turn is still pending last, where the switch back looks for it', () => {
    let s = switchTo(lostSend(), 'other-slot', [])
    s = warm(s)
    expect((s.slotMessages[SLOT] ?? []).map(m => m.content)).toEqual(['first', 'first reply', 'from elsewhere', 'approve cat?', 'lost'])
    // No page strip record: the switch keeps it as the turn's live send, as before.
    const idle = switchTo(s, SLOT, [...history(), ...later()])
    expect(idle.messages.filter(m => m.content === 'lost')).toHaveLength(1)
    expect(idle.pendingTurnSlot).toBe(SLOT)
    const running = switchTo(s, SLOT, [...history(), ...later()], { running: true })
    expect(running.messages.filter(m => m.content === 'lost')).toHaveLength(1)
  })

  it('draws a pending send once when the switch back\'s page carries it inside a merged row', () => {
    const s = switchTo(lostSend(), 'other-slot', [])
    const page = [...history(), user('merged', { sendId: 's-other', sendIds: ['s-lost', 's-other'], mid: 'm-merged' })]
    expect(contents(switchTo(s, SLOT, page))).toEqual(['first', 'first reply', 'merged'])
  })

  it('keeps the bubble and its notice through the background trim, outside the cursor\'s count', () => {
    // A fresh chat's lost first send, parked; the other window's turns then fill the cache no pane holds
    // past the trim's bound (`SLOT_RETAIN_LIMIT`, which is `OLDER_PAGE_LIMIT`).
    let s = switchTo(init(), SLOT, [])
    s = reducer(s, appendMessage(user('first try', { sendId: 's-new', optimistic: true })))
    s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: 's-new' }))
    s = reducer(s, appendMessage(notice('s-new', 'first try not confirmed')))
    s = switchTo(s, 'other-slot', [])
    for (let n = 1; n <= OLDER_PAGE_LIMIT / 2 + 1; n++) {
      const at = (i: number) => new Date(Date.UTC(2026, 9, 9, 14, 0, 2 * n + i)).toISOString()
      s = reducer(s, sseChatMessage({ slot: SLOT, role: 'user', content: `q${n}`, ts: at(0), meta: { mid: `m-q${n}` } }))
      s = reducer(s, sseChatMessage({ slot: SLOT, role: 'assistant', content: `a${n}`, ts: at(1), meta: { mid: `m-a${n}` } }))
      s = reducer(s, sseChatMessage({ slot: SLOT, role: '_done', content: '', turn: n, turn_gen: 'gw' }))
    }
    const cached = s.slotMessages[SLOT] ?? []
    expect(cached.slice(0, 3).map(m => m.content)).toEqual(['first try', 'first try not confirmed', 'q2'])
    expect(cached[0].meta?.deliveryUnconfirmed).toBe(true)
    // Only q1 and a1 left the window, so Load earlier starts at saved row 2.
    expect(s.slotPaneHasMore?.[SLOT]).toBe(true)
    expect(s.slotPaneNextBefore?.[SLOT]).toBe(2)
  })
})

describe('Load earlier bringing in the saved copy of an unconfirmed send', () => {
  const later = (): ChatMessage[] => [user('b', { sendId: 's-b', mid: 'm-b' }, '2026-10-09T13:41:00.000Z'), reply('b reply', 'm-br', '2026-10-09T13:41:01.000Z')]
  /** A fresh chat's timed-out first send and its notice, parked above another window's exchange. The
   *  gateway stored the send as row 0 after all and this tab missed its echo. */
  function parkedLostSend() {
    let s = switchTo(init(), SLOT, [])
    s = reducer(s, appendMessage(user('lost', { sendId: 's-lost', optimistic: true })))
    s = reducer(s, markSendUnconfirmed({ slot: SLOT, sendId: 's-lost' }))
    s = reducer(s, appendMessage(notice('s-lost', 'lost not confirmed')))
    for (const m of later()) s = reducer(s, appendMessage(m))
    return switchTo(s, 'other-slot', [])
  }
  const saved = (): ChatMessage[] => [user('lost', { sendId: 's-lost', mid: 'm-lost' })]
  const mergedSaved = (): ChatMessage[] => [user('merged', { sendId: 's-other', sendIds: ['s-lost', 's-other'], mid: 'm-merged' })]
  const unconfirmedRows = (rows: readonly ChatMessage[]) => rows.filter(m => m.meta?.deliveryUnconfirmed || m.meta?.deliveryNoticeFor)

  it('shows the send once in the active chat, also when the saved row merged it', () => {
    // The switch back's bounded page starts at `b`, so the bubble and its notice stay above it.
    const s = switchTo(parkedLostSend(), SLOT, later(), { pageWarned: ['s-lost'], hasMore: true, nextBefore: 1 })
    expect(contents(s)).toEqual(['lost', 'lost not confirmed', 'b', 'b reply'])
    expect(s.slotOldestIndex).toBe(1)
    for (const page of [saved(), mergedSaved()]) {
      const after = reducer(s, { type: 'chat/loadOlder/fulfilled', payload: { slot: SLOT, nextBefore: 0, messages: page, hasMore: false, total: 3 } })
      expect(contents(after)).toEqual([page[0].content, 'b', 'b reply'])
      expect(unconfirmedRows(after.messages)).toEqual([])
    }
  })

  it('shows the send once in a background pane, and its bounded rows still end at the warm\'s page', () => {
    // A warm seats the bubble and its notice inside the pane's bounded page; a live row then lands below it.
    let s = reducer(parkedLostSend(), {
      type: 'chat/warmSlotCache/fulfilled',
      meta: { arg: SLOT, requestId: `warm${++req}`, requestStatus: 'fulfilled' },
      payload: { key: SLOT, messages: later(), running: false, hasMore: true, nextBefore: 1, queue: [] },
    })
    s = reducer(s, sseChatMessage({ slot: SLOT, role: 'user', content: 'c', ts: '2026-10-09T13:42:00.000Z', meta: { sendId: 's-c', mid: 'm-c' } }))
    expect((s.slotMessages[SLOT] ?? []).map(m => m.content)).toEqual(['lost', 'lost not confirmed', 'b', 'b reply', 'c'])
    expect(s.slotPaneBounded?.[SLOT]).toBe(4)
    s = reducer(s, {
      type: 'chat/loadOlderSlot/fulfilled',
      meta: { arg: SLOT, requestId: `older${++req}`, requestStatus: 'fulfilled' },
      payload: { slot: SLOT, before: 1, nextBefore: 0, messages: saved(), hasMore: false },
    })
    const pane = s.slotMessages[SLOT] ?? []
    expect(pane.map(m => m.content)).toEqual(['lost', 'b', 'b reply', 'c'])
    expect(unconfirmedRows(pane)).toEqual([])
    // The saved row and the warm's page; `c` stays the live tail.
    expect(s.slotPaneBounded?.[SLOT]).toBe(3)
  })
})

describe('the refresh and switch thunks read the page strip when their page lands', () => {
  afterEach(() => { vi.mocked(api.chatSlotDetail).mockReset() })

  it('keep the bubble through the real thunks, and drop it once no page strip holds it', async () => {
    vi.mocked(api.chatSlotDetail).mockImplementation(((slot: string) => Promise.resolve(
      { messages: slot === SLOT ? history() : [], running: false, has_more: false, total: slot === SLOT ? 2 : 0 },
    )) as never)
    const store = configureStore({
      reducer: { chat: reducer, dashboard: dashboardReducer },
      middleware: g => g({ serializableCheck: false, immutableCheck: false }),
    })
    await store.dispatch(switchSlot(SLOT))
    store.dispatch(startLocalTurn(SLOT))
    store.dispatch(appendMessage(user('lost', { sendId: 's-lost', optimistic: true })))
    store.dispatch(markSendUnconfirmed({ slot: SLOT, sendId: 's-lost' }))
    warnDeliveryUnconfirmed(SLOT, { sendId: 's-lost', surface: 'page', epoch: 0, sent: {} })
    const shown = () => store.getState().chat.messages.map(m => m.content)
    await store.dispatch(refreshSlot(SLOT))
    expect(shown()).toEqual(['first', 'first reply', 'lost'])
    expect(store.getState().chat.slotRunning).toBe(false)
    await store.dispatch(switchSlot('other-slot'))
    await store.dispatch(switchSlot(SLOT))
    expect(shown()).toEqual(['first', 'first reply', 'lost'])
    __resetDeliveryWarningsForTests()
    await store.dispatch(switchSlot('other-slot'))
    await store.dispatch(switchSlot(SLOT))
    expect(shown()).toEqual(['first', 'first reply'])
  })

  it('drop a bubble whose only record is a pane strip\'s, as before', async () => {
    vi.mocked(api.chatSlotDetail).mockImplementation((() => Promise.resolve(
      { messages: history(), running: false, has_more: false, total: 2 },
    )) as never)
    const store = configureStore({
      reducer: { chat: reducer, dashboard: dashboardReducer },
      middleware: g => g({ serializableCheck: false, immutableCheck: false }),
    })
    await store.dispatch(switchSlot(SLOT))
    store.dispatch(startLocalTurn(SLOT))
    store.dispatch(appendMessage(user('lost', { sendId: 's-lost', optimistic: true })))
    store.dispatch(markSendUnconfirmed({ slot: SLOT, sendId: 's-lost' }))
    warnDeliveryUnconfirmed(SLOT, { sendId: 's-lost', surface: 'pane', epoch: 0, sent: {} })
    await store.dispatch(refreshSlot(SLOT))
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['first', 'first reply'])
  })
})
