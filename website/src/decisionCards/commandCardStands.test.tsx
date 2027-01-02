/**
 * When a command card stands and when it leaves: one rule (`stands`), read from the gateway's list of
 * waiting requests, whatever this page knows of the chat.
 *
 * Each way a request can end is taken with each way this page can stand to its chat. The gateway's own
 * tests (`test_deferred_approvals.py`, `test_coordinator_approval_slot_lane.py`) hold that an answer, a
 * timeout, a stop and a closed chat take the request off that list.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { createTestStore, renderWithProviders } from '../test/helpers'
import { stateWithApproval } from '../test/approvalCardFixtures'
import { resolveApprovalRow } from '../store/chatSlice'
import { sseConnected, sseDisconnected, sseSlots, sseSlotsPartial, sseSlotsRestoring } from '../store/dashboardSlice'
import type { ChatSlot, PendingApproval } from '../types'
import { CommandCards, commandOf, stands, useCommandCards } from './useCommandCards'
import { CommandCardBody } from './CommandCardBody'

const { decideApproval, chatSlot, ApiError } = vi.hoisted(() => ({
  decideApproval: vi.fn(), chatSlot: vi.fn(),
  ApiError: class extends Error { constructor(public status: number, message: string, public body = '') { super(message) } },
}))
vi.mock('../api/client', () => ({ api: { decideApproval, chatSlotDetail: chatSlot }, ApiError }))
vi.mock('@radix-ui/react-dropdown-menu', async () => await import('../test/__mocks__/@radix-ui/react-dropdown-menu'))

const ASKED: PendingApproval = { origin: 'native', request_id: 'ap-123', request_mid: 'mid-123', tool: '', tool_input: '{"command":"ls /tmp"}', tool_kind: 'execute', is_shell: '1' }
const LATER: PendingApproval = { ...ASKED, request_id: 'ap-9', request_mid: 'mid-9', tool_input: '{"command":"make"}' }
const TARGET = { origin: 'native', id: 'ap-123', slot: 'slot-1', mid: 'mid-123' } as const
const other = { key: 'slot-2', messages: 1 } as ChatSlot
const row = (info: PendingApproval | null) => ({ key: 'slot-1', messages: 2, running: true, pending_approval: !!info, pending_approval_info: info }) as ChatSlot

let seen: ReturnType<typeof useCommandCards>
let setShut: (shut: boolean) => void
function Tray() {
  seen = useCommandCards(true)
  const [shut, set] = useState(false)
  setShut = set
  return (
    <CommandCards.Provider value={{ hold: seen.hold, release: seen.release, finish: seen.drop, tell: () => {} }}>
      {!shut && seen.cards.map(c => <CommandCardBody key={c.card_id} card={c} command={commandOf(c)!} botName="Ada" titleId={c.card_id} front />)}
    </CommandCards.Provider>
  )
}
type Page = ReturnType<typeof createTestStore>
/** The ways this page can stand to the chat whose request waits. */
const PAGES: [string, (store: Page) => void, boolean][] = [
  ['its chat is loaded', () => {}, true],
  ['its chat is being read', () => { chatSlot.mockReturnValue(new Promise(() => {})) }, false],
  ['its chat is not open and cannot be read', () => { chatSlot.mockRejectedValue(new ApiError(500, 'no')) }, false],
  ['the connection was lost and came back', store => { store.dispatch(sseDisconnected()); store.dispatch(sseConnected()) }, true],
]
async function draw(before: (store: Page) => void = () => {}, loaded = true, info = ASKED) {
  const state = stateWithApproval()
  if (!loaded) state.chat = { ...createTestStore().getState().chat, activeSlot: 'slot-2' }
  Object.assign(state.dashboard!, { slots: [row(info), other], slotsLoaded: true })
  const store = createTestStore(state)
  before(store)
  renderWithProviders(<Tray />, { store })
  await waitFor(() => expect(says()).toEqual(['ls /tmp']))
  return store
}
const says = () => seen.cards.map(c => c.subtitle)
const list = (store: Page, rows: ChatSlot[], restoring = false) => act(async () => { store.dispatch(sseSlotsPartial(restoring)); store.dispatch(sseSlotsRestoring(restoring ? [1, 2] : null)); store.dispatch(sseSlots(rows)) })

describe('a command card stands while the gateway lists its request', () => {
  beforeEach(() => { decideApproval.mockReset().mockResolvedValue({}); chatSlot.mockReset() })

  it('knows two things, the list and a press on the card itself', () => {
    expect([stands(true), stands(false)]).toEqual([true, false])
    expect([stands(true, 'sent'), stands(false, 'sent')]).toEqual([true, true])
    expect([stands(true, 'ended'), stands(false, 'ended')]).toEqual([false, false])
  })

  describe.each(PAGES)('%s', (_name, before, loaded) => {
    it('stays while it waits', async () => {
      const store = await draw(before, loaded)
      await list(store, [row({ ...ASKED }), other])
      expect(says()).toEqual(['ls /tmp'])
    })

    it('leaves when the request is off the list: answered elsewhere, timed out, withdrawn or stopped', async () => {
      const store = await draw(before, loaded)
      await list(store, [row(null), other])
      expect(says()).toEqual([])
    })

    it('leaves with its chat when that is closed', async () => {
      const store = await draw(before, loaded)
      await list(store, [other])
      expect(says()).toEqual([])
    })

    it('stays while a restarted gateway still brings its chat back, and leaves when the request did not come back', async () => {
      const store = await draw(before, loaded)
      await list(store, [other], true)
      expect(says()).toEqual(['ls /tmp'])
      await list(store, [row(null), other])
      expect(says()).toEqual([])
    })

    it('stays when a later request comes to stand before it, and gives way to it once it is over', async () => {
      const store = await draw(before, loaded)
      await list(store, [row({ ...LATER, more: [ASKED] }), other])
      expect(says()).toEqual(['ls /tmp'])
      expect(commandOf(seen.cards[0])!.waiting).toBe(2)
      await list(store, [row(LATER), other])
      expect(says()).toEqual(['make'])
    })
  })

  it('stays when the chat says that it is over and the list does not', async () => {
    const store = await draw()
    act(() => { store.dispatch(resolveApprovalRow({ target: TARGET, decision: 'approved' })) })
    expect(says()).toEqual(['ls /tmp'])
  })

  describe('with its answer on the way', () => {
    let end: { yes: (v: unknown) => void; no: (e: unknown) => void }
    const pressed = async (info = ASKED) => {
      decideApproval.mockReturnValue(new Promise((yes, no) => { end = { yes, no } }))
      const store = await draw(undefined, true, info)
      fireEvent.click(screen.getByRole('button', { name: 'Allow once' }))
      await waitFor(() => expect(decideApproval).toHaveBeenCalledTimes(1))
      return store
    }

    it.each([['the request is off the list', [row(null), other]], ['its chat is closed', [other]]])('stays though %s, and leaves with the answer', async (_name, rows) => {
      const store = await pressed()
      await list(store, rows)
      expect(says()).toEqual(['ls /tmp'])
      await act(async () => { end.yes({}) })
      expect(says()).toEqual([])
    })

    it('stays through a lost connection and a restart, and leaves with the answer', async () => {
      const store = await pressed()
      act(() => { store.dispatch(sseDisconnected()); store.dispatch(sseConnected()) })
      await list(store, [other], true)
      await list(store, [row(null), other])
      expect(says()).toEqual(['ls /tmp'])
      await act(async () => { end.yes({}) })
      expect(says()).toEqual([])
    })

    it('follows the list again when it is closed before the answer is back', async () => {
      const store = await pressed()
      act(() => { setShut(true) })
      expect(says()).toEqual(['ls /tmp'])
      await list(store, [row(null), other])
      expect(says()).toEqual([])
    })

    it.each([
      ['taken', () => end.yes({})],
      ['given by someone else before', () => end.no(new ApiError(409, '', JSON.stringify({ code: 'already_resolved', decision: { decision_id: 'd', outcome: 'rejected' } })))],
      ['too late', () => end.no(new ApiError(404, '', '{}'))],
    ])('leaves at once when the answer was %s, and an older list does not bring it back', async (_name, back) => {
      const store = await pressed()
      await act(async () => { back() })
      expect(says()).toEqual([])
      await list(store, [row({ ...ASKED }), other])
      expect(says()).toEqual([])
    })

    it.each([
      ['did not get through', new ApiError(500, '')],
      ['met a chat that is still loading', new ApiError(409, '', JSON.stringify({ code: 'session_loading' }))],
    ])('follows the list again when the answer %s', async (_name, said) => {
      vi.spyOn(console, 'error').mockImplementation(() => {})
      const store = await pressed()
      await act(async () => { end.no(said) })
      expect(says()).toEqual(['ls /tmp'])
      await list(store, [row(null), other])
      expect(says()).toEqual([])
    })

    it('shows the next request of its chat at once', async () => {
      await pressed({ ...ASKED, more: [LATER] })
      await act(async () => { end.yes({}) })
      expect(says()).toEqual(['make'])
    })
  })
})
