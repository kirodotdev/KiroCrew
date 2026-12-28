/**
 * A pending coordinator approval stays on its chat (#28691).
 *
 * A sub-agent's tool approval is raised by the coordinator registry
 * (`interaction_coordinator.ApprovalCoordinator.request`): it is broadcast as an
 * `approval` frame and listed by `GET /api/approvals`, but it is never a row of
 * the parent slot's server transcript. The only copy of its permission row is
 * the one the socket wrote into this tab. A transcript read that rebuilds the
 * view from the server page -- switching back to the chat, or warming its
 * cache in the background -- therefore must carry that row over, and a send
 * made after the card arrived must not hide it: it stays until the registry
 * retires it (`approval_resolved`, or a reconnect that no longer lists it).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

vi.mock('../api/client', () => ({ api: { chatSlotDetail: vi.fn() } }))

import chatReducer, { refreshSlot, resolveApprovalRow, selectSlotPendingApproval, sseChatMessage, switchSlot, warmSlotCache } from './chatSlice'
import { api } from '../api/client'
import { keepPendingCoordinatorApprovals } from './chat/coordinatorApprovals'
import type { ChatMessage } from '../types'

const PARENT = 'chat-parent'
const OTHER = 'chat-other'
const APPROVAL_ID = 'sub-approval-1'

const detail = vi.mocked(api.chatSlotDetail)

const ts = (s: number) => new Date(Date.UTC(2026, 10, 2, 22, 0, s)).toISOString()

/** The parent's server transcript: the user's request and the reply that
 *  started the sub-agents. No permission row: the coordinator never writes one. */
const parentPage = (extra: Array<Record<string, unknown>> = []) => ({
  key: PARENT, running: false, has_more: false, next_before: 0, queue: [], stopping: false,
  messages: [
    { role: 'user', content: 'run the backtests', ts: ts(0), meta: { mid: 'u-1' } },
    { role: 'assistant', content: 'started two sub-agents', ts: ts(1), meta: { mid: 'a-1' } },
    ...extra,
  ],
  total: 2 + extra.length,
})
const otherPage = {
  key: OTHER, running: false, has_more: false, next_before: 0, queue: [], stopping: false,
  messages: [{ role: 'user', content: 'elsewhere', ts: ts(0), meta: { mid: 'o-1' } }],
  total: 1,
}

/** The row `useWebSocket` writes for a coordinator `approval` frame. */
const approvalFrame = (slot: string, id = APPROVAL_ID) => sseChatMessage({
  slot, role: 'permission', content: '[subagent] Write File', ts: ts(5),
  meta: {
    tool_input: '{}', approval_id: id, source: 'subagent', registry: 'coordinator',
    approval_target: { origin: 'coordinator', id, slot, instance: `inst-${id}` },
  },
})

function makeStore() {
  return configureStore({ reducer: { chat: chatReducer } })
}
type Store = ReturnType<typeof makeStore>

const pendingId = (store: Store, slot: string) =>
  (selectSlotPendingApproval(store.getState() as never, slot)?.meta as { approval_id?: string } | undefined)?.approval_id

describe('a pending coordinator approval stays on its chat (#28691)', () => {
  beforeEach(() => {
    detail.mockReset()
    detail.mockImplementation((key: string) => Promise.resolve((key === PARENT ? parentPage() : otherPage) as never))
  })

  it('survives switching away and back to the chat', async () => {
    const store = makeStore()
    await store.dispatch(switchSlot(PARENT))
    store.dispatch(approvalFrame(PARENT))
    expect(pendingId(store, PARENT)).toBe(APPROVAL_ID)

    await store.dispatch(switchSlot(OTHER))
    await store.dispatch(switchSlot(PARENT))

    expect(pendingId(store, PARENT)).toBe(APPROVAL_ID)
  })

  it('survives a background warm of the chat cache before the switch back', async () => {
    const store = makeStore()
    await store.dispatch(switchSlot(PARENT))
    store.dispatch(approvalFrame(PARENT))
    await store.dispatch(switchSlot(OTHER))

    await store.dispatch(warmSlotCache(PARENT))
    await store.dispatch(switchSlot(PARENT))

    expect(pendingId(store, PARENT)).toBe(APPROVAL_ID)
  })

  it('a chat-runner row on the page with the same id does not stand in for the card', async () => {
    // A chat-runner request id is connection-scoped and can equal a
    // coordinator id; it is a different request, so the card is kept.
    const store = makeStore()
    await store.dispatch(switchSlot(PARENT))
    store.dispatch(approvalFrame(PARENT))
    detail.mockImplementation((key: string) => Promise.resolve((key === PARENT
      ? parentPage([{ role: 'permission', content: 'Shell', ts: ts(4), meta: { approval_id: APPROVAL_ID, resolved: 'approved' } }])
      : otherPage) as never))

    await store.dispatch(switchSlot(OTHER))
    await store.dispatch(switchSlot(PARENT))

    expect(pendingId(store, PARENT)).toBe(APPROVAL_ID)
    expect((selectSlotPendingApproval(store.getState() as never, PARENT)?.meta as { registry?: string }).registry).toBe('coordinator')
  })

  it('keeps the live reply last, so a later switch still re-attaches newer reply text', async () => {
    // A card seated after the streaming reply would be the row `switchSlot`
    // reads as the live reply, and a chunk that landed during the next fetch
    // would then be replaced by the older page copy.
    const store = makeStore()
    await store.dispatch(switchSlot(PARENT))
    store.dispatch(approvalFrame(PARENT))
    const streamingPage = () => Promise.resolve({
      ...parentPage([{ role: 'streaming', content: 'A', ts: ts(7) }]), running: true,
    } as never)
    detail.mockImplementation((key: string) => (key === PARENT ? streamingPage() : Promise.resolve(otherPage as never)))
    await store.dispatch(switchSlot(OTHER))
    await store.dispatch(switchSlot(PARENT))
    const rows = store.getState().chat.messages
    expect(rows[rows.length - 1].role).toBe('streaming')
    expect(pendingId(store, PARENT)).toBe(APPROVAL_ID)

    const card = { role: 'permission', content: '[subagent] Write File', ts: ts(5), meta: { approval_id: 'x', registry: 'coordinator' } } as ChatMessage
    const reply = { role: 'assistant', content: 'done', ts: ts(8) } as ChatMessage
    const queued = { role: 'queued', content: 'next', ts: ts(9) } as ChatMessage
    expect(keepPendingCoordinatorApprovals([card], [reply, queued]).map(m => m.role)).toEqual(['permission', 'assistant', 'queued'])
  })

  it('is written once: a list that already carries the card gets no second copy', () => {
    const card = { role: 'permission', content: '[subagent] Write File', ts: ts(5), meta: { approval_id: APPROVAL_ID, registry: 'coordinator' } } as ChatMessage
    const kept = keepPendingCoordinatorApprovals([card], [card])
    expect(kept.filter(m => m.meta?.approval_id === APPROVAL_ID)).toHaveLength(1)
  })

  it.each([
    ['the open chat', true],
    ['a background chat', false],
  ])('stays the pending approval after a later user message in %s', async (_label, open) => {
    const store = makeStore()
    if (open) await store.dispatch(switchSlot(PARENT))
    store.dispatch(approvalFrame(PARENT))
    store.dispatch(sseChatMessage({ slot: PARENT, role: 'user', content: 'how is it going?', ts: ts(6), meta: { mid: 'u-2' } }))

    expect(pendingId(store, PARENT)).toBe(APPROVAL_ID)
  })

  it('leaves once the registry retires it, and a retired card is not carried over', async () => {
    const store = makeStore()
    await store.dispatch(switchSlot(PARENT))
    store.dispatch(approvalFrame(PARENT))
    store.dispatch(resolveApprovalRow({
      target: { origin: 'coordinator', id: APPROVAL_ID, slot: PARENT, instance: `inst-${APPROVAL_ID}` },
      decision: 'approved',
    }))
    expect(pendingId(store, PARENT)).toBeUndefined()

    await store.dispatch(switchSlot(OTHER))
    await store.dispatch(switchSlot(PARENT))

    expect(pendingId(store, PARENT)).toBeUndefined()
  })

  it.each([
    ['the open chat', true],
    ['a background chat', false],
  ])('a chat-runner permission row behind a later user message stays retired in %s', async (_label, open) => {
    // The turn boundary still retires a card that is not the registry's: a
    // chat-runner approval from an earlier turn cannot be answered any more.
    const store = makeStore()
    if (open) await store.dispatch(switchSlot(PARENT))
    store.dispatch(sseChatMessage({
      slot: PARENT, role: 'permission', content: 'Shell', ts: ts(5),
      meta: { tool_input: 'ls', approval_id: 'runner-1' },
    }))
    store.dispatch(sseChatMessage({ slot: PARENT, role: 'user', content: 'next', ts: ts(6), meta: { mid: 'u-2' } }))

    expect(pendingId(store, PARENT)).toBeUndefined()
  })
})

/** A chat-runner card whose turn went on without the answer: the server keeps it open
 *  and says so on its row (`outlives_turn`) and on the chat's row. */
describe('a card that outlives its turn stays answerable', () => {
  const cls = JSON.stringify({ request_id: 'late-1', tool_input: 'make deploy', outlives_turn: '1' })
  const card = { slot: PARENT, role: 'permission', content: 'make deploy', cls, ts: ts(5), meta: { mid: 'p-1' } } as const

  beforeEach(() => {
    detail.mockReset()
  })

  it.each([['the open chat', true], ['a background chat', false]])('through a later message in %s', async (_name, open) => {
    detail.mockResolvedValue(parentPage() as never)
    const store = makeStore()
    if (open) await store.dispatch(switchSlot(PARENT))
    store.dispatch(sseChatMessage(card))
    store.dispatch(sseChatMessage({ slot: PARENT, role: 'user', content: 'next', ts: ts(6), meta: { mid: 'u-2' } }))
    expect(pendingId(store, PARENT)).toBe('late-1')

    store.dispatch(resolveApprovalRow({ target: { origin: 'native', id: 'late-1', slot: PARENT, mid: 'p-1' }, decision: 'approved' }))
    expect(pendingId(store, PARENT)).toBeUndefined()
  })

  it('through opening the chat after its turn ended', async () => {
    detail.mockResolvedValue(parentPage([
      { role: 'permission', content: 'make deploy', ts: ts(2), meta: { mid: 'p-1', approval_id: 'late-1', tool_input: 'make deploy', outlives_turn: '1' } },
      { role: 'permission', content: 'ls', ts: ts(3), meta: { mid: 'p-2', approval_id: 'gone-1', tool_input: 'ls' } },
    ]) as never)
    const store = makeStore()
    await store.dispatch(switchSlot(PARENT))
    expect(pendingId(store, PARENT)).toBe('late-1')
  })

  it('until a refreshed page no longer lists it', async () => {
    // A gateway restart drops the open card and has no frame left to send for it.
    const row = { role: 'permission', content: 'make deploy', ts: ts(2), meta: { mid: 'p-1', approval_id: 'late-1', outlives_turn: '1' } }
    const reply = { role: 'assistant', content: 'done', ts: ts(3), meta: { mid: 'a-2' } }
    const store = makeStore()
    detail.mockResolvedValue(parentPage([row, reply]) as never)
    await store.dispatch(switchSlot(PARENT))
    await store.dispatch(refreshSlot(PARENT))
    expect(pendingId(store, PARENT)).toBe('late-1')
    detail.mockResolvedValue(parentPage([reply]) as never)
    await store.dispatch(refreshSlot(PARENT))
    expect(pendingId(store, PARENT)).toBeUndefined()
  })

  it('when it is older than the loaded page', async () => {
    detail.mockResolvedValue(parentPage() as never)
    const store = makeStore()
    await store.dispatch(switchSlot(PARENT))
    const info = { origin: 'native', tool: 'make deploy', tool_input: 'make deploy', tool_kind: 'execute', request_id: 'late-1', request_mid: 'p-1', outlives_turn: '1', card: { tool_input: 'make deploy', outlives_turn: '1', soft_confirm_always: '1' } }
    const at = (over: object) => ({ ...store.getState(), dashboard: { slots: [{ key: PARENT, pending_approval_info: { ...info, ...over } }] } }) as never
    const state = at({})
    const shown = selectSlotPendingApproval(state, PARENT)
    expect(shown).toMatchObject({ role: 'permission', content: 'make deploy', meta: { approval_id: 'late-1', mid: 'p-1', soft_confirm_always: '1' } })
    expect(selectSlotPendingApproval(state, PARENT)).toBe(shown)
    expect(selectSlotPendingApproval(at({ outlives_turn: undefined }), PARENT)).toBeNull()
  })
})
