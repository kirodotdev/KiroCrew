/**
 * A chat that waits on several approvals shows the OLDEST card until it is
 * answered. The newest one used to take its place, so a click meant for the
 * request being read could approve another one that arrived under the pointer.
 */
import { describe, expect, it } from 'vitest'
import { selectSlotOpenApprovalCount, selectSlotPendingApproval } from './chatSlice'
import type { ChatMessage } from '../types'

const SLOT = 'chat-1-1'
const user = (content = 'delete both'): ChatMessage => ({ role: 'user', content, cls: '' })
const card = (n: number, meta: Record<string, unknown> = {}): ChatMessage => ({
  role: 'permission', content: `delete dir_${n}`, cls: '',
  meta: { approval_id: `ap-${n}`, mid: `mid-${n}`, outlives_turn: '1', ...meta },
})
const coordinator = (n: number) => card(n, { registry: 'coordinator', mid: undefined, outlives_turn: undefined })
const listed = (n: number, over: object = {}) => ({
  origin: 'native', tool: `delete dir_${n}`, tool_input: '', tool_kind: 'execute', request_id: `ap-${n}`, request_mid: `mid-${n}`,
  outlives_turn: '1', card: { tool_input: '' }, ...over,
})
const state = (messages: ChatMessage[], ...waiting: object[]) => ({
  chat: { activeSlot: SLOT, messages, slotMessages: {} },
  dashboard: { slots: [{ key: SLOT, pending_approval_info: waiting.length ? { ...waiting[0], more: waiting.slice(1) } : null }] },
}) as never
const shown = (s: never) => [selectSlotPendingApproval(s, SLOT)?.meta?.approval_id ?? null, selectSlotOpenApprovalCount(s, SLOT)]

describe('several open approval cards in one chat', () => {
  it('keeps the first card when a second one arrives, before and after the chat row lists it', () => {
    expect(shown(state([user(), card(1)], listed(1)))).toEqual(['ap-1', 1])
    expect(shown(state([user(), card(1), card(2)], listed(1)))).toEqual(['ap-1', 2])
    expect(shown(state([user(), card(1), card(2)], listed(1), listed(2)))).toEqual(['ap-1', 2])
  })

  it('keeps it through a later message and shows the next one once it is answered', () => {
    expect(shown(state([user(), card(1), user('and?'), card(2)], listed(1), listed(2)))).toEqual(['ap-1', 2])
    expect(shown(state([user(), card(1, { resolved: 'approved' }), user('and?'), card(2)], listed(1), listed(2)))).toEqual(['ap-2', 1])
    expect(shown(state([user(), card(1, { resolved: 'approved' }), card(2, { resolved: 'rejected' })]))).toEqual([null, 0])
  })

  it('keeps the first of two cards that end with their turn', () => {
    const turn = { outlives_turn: undefined }
    expect(shown(state([user(), card(1, turn), card(2, turn)], listed(1, turn), listed(2, turn)))).toEqual(['ap-1', 2])
  })

  it('skips a card the chat row no longer lists while it lists a later one', () => {
    expect(shown(state([user(), card(1), card(2)], listed(2)))).toEqual(['ap-2', 1])
  })

  it('skips a card whose request id a later card reuses', () => {
    expect(shown(state([user(), card(1), card(1, { mid: 'mid-9' })]))).toEqual(['ap-1', 1])
    expect(selectSlotPendingApproval(state([user(), card(1), card(1, { mid: 'mid-9' })]), SLOT)?.meta?.mid).toBe('mid-9')
  })

  it('puts a card older than the loaded page first', () => {
    expect(shown(state([user(), card(2)], listed(1), listed(2)))).toEqual(['ap-1', 2])
  })

  it('keeps a sub-agent card in place when a card of the chat arrives after it', () => {
    expect(shown(state([user(), coordinator(1), card(2)], listed(2)))).toEqual(['ap-1', 2])
    // The chat's row can list the new card before its own row lands.
    expect(shown(state([user(), coordinator(1)], listed(2)))).toEqual(['ap-1', 2])
  })
})
