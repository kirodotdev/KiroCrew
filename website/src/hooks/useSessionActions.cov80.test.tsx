/**
 * useSessionActions — the surface-agnostic session actions shared by every menu.
 *
 * Each action reads its prior state from the store at CALL time and rolls back
 * on failure, so the tests drive the real global store (the hook reads
 * `store.getState()` directly) and assert both the optimistic write and the
 * rollback.
 */
import { describe, expect, it, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const apiMock = vi.hoisted(() => ({
  forkChatSlot: vi.fn(),
  setSlotPin: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: apiMock }))

const copySessionLink = vi.hoisted(() => vi.fn())
vi.mock('../utils/shareUrl', () => ({ copySessionLink }))

const moveSlotToFolder = vi.hoisted(() => vi.fn())
vi.mock('./useMoveSlotToFolder', () => ({ useMoveSlotToFolder: () => moveSlotToFolder }))

const chatConfig = vi.hoisted(() => ({ confirmCloseSession: true }))
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => chatConfig }))

// Thunk-shaped like the real `deleteSlot`: `close` awaits the dispatched close
// and reads `deleteSlot.rejected` to drop a refused close from ⌘⇧T reopen (#18969).
const deleteSlot = vi.hoisted(() => vi.fn((key: string) => async () => ({ type: 'zzq/deleteSlot/fulfilled', payload: key })))
const switchSlot = vi.hoisted(() => vi.fn((key: string) => ({ type: 'zzq/switchSlot', payload: key })))
vi.mock('../store/chatSlice', async (importOriginal) => {
  const real = await importOriginal<Record<string, unknown> & { deleteSlot: { fulfilled: unknown; rejected: unknown } }>()
  return {
    ...real,
    deleteSlot: Object.assign(deleteSlot, { fulfilled: real.deleteSlot.fulfilled, rejected: real.deleteSlot.rejected }),
    switchSlot,
  }
})

import { store } from '../store'
import { sseSlotPatch, sseSlots, markSlotUnread, markSlotRead, setSidebarOrder, updateSlot } from '../store/dashboardSlice'
import { PICK_MAX_MS, slotPicksDue } from '../store/dashboard/slotPicks'
import type { ChatSlot } from '../types'
import { pinMutationKeysInFlight, useSessionActions } from './useSessionActions'
import { stubAppConfirm } from '../test/appConfirmStub'

const KEY = 'zzq-slot-1'

function slots(patch: Partial<ChatSlot> = {}) {
  store.dispatch(sseSlots([{ key: KEY, messages: 0, running: false, ...patch } as ChatSlot]))
}

function harness(mode?: string, opts: { sessionSort?: string } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  // The saved session sort is read from the shared config cache.
  if (opts.sessionSort !== undefined) client.setQueryData(['kirocrewConfig'], { dashboard: { session_sort: opts.sessionSort } })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <Provider store={store}>{children}</Provider>
    </QueryClientProvider>
  )
  return { client, ...renderHook(() => useSessionActions(mode), { wrapper }) }
}

const slot = () => store.getState().dashboard.slots.find((s) => s.key === KEY)

beforeEach(() => {
  localStorage.clear()
  apiMock.forkChatSlot.mockReset().mockResolvedValue({ ok: true, key: 'zzq-forked' })
  apiMock.setSlotPin.mockReset().mockResolvedValue({ ok: true })
  copySessionLink.mockClear()
  moveSlotToFolder.mockClear()
  deleteSlot.mockClear()
  switchSlot.mockClear()
  chatConfig.confirmCloseSession = true
  store.dispatch(sseSlots([]))
  store.dispatch(markSlotRead(KEY))
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('duplicate', () => {
  it('forks the slot and switches to the new one', async () => {
    slots()
    const { result } = harness()
    act(() => result.current.duplicate(KEY))
    await waitFor(() => expect(apiMock.forkChatSlot).toHaveBeenCalledWith(KEY))
    // The switch names the fork's request number, so a later click still wins (`forkMayOpen`).
    await waitFor(() => expect(switchSlot).toHaveBeenCalledWith({ key: 'zzq-forked', requestSeq: expect.any(Number) }))
  })

  it('switches nowhere when the fork is refused', async () => {
    apiMock.forkChatSlot.mockResolvedValue({ ok: false })
    slots()
    const { result } = harness()
    act(() => result.current.duplicate(KEY))
    await waitFor(() => expect(apiMock.forkChatSlot).toHaveBeenCalled())
    expect(switchSlot).not.toHaveBeenCalled()
  })
})

describe('toggleRead', () => {
  it('marks an unread session read', () => {
    slots()
    store.dispatch(markSlotUnread(KEY))
    const { result } = harness()
    act(() => result.current.toggleRead(KEY))
    expect(store.getState().dashboard.unreadSlots).not.toContain(KEY)
  })

  it('marks a read session unread', () => {
    slots()
    const { result } = harness()
    act(() => result.current.toggleRead(KEY))
    expect(store.getState().dashboard.unreadSlots).toContain(KEY)
  })
})

describe('togglePin', () => {
  it('pins optimistically and persists the new value', async () => {
    slots({ pinned: false })
    const { result } = harness()
    act(() => result.current.togglePin(KEY))
    expect(slot()?.pinned).toBe(true)
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledWith(KEY, true))
  })

  it('unpins a pinned session', async () => {
    store.dispatch(sseSlots([
      { key: 'before', messages: 0, running: false, pinned: true } as ChatSlot,
      { key: KEY, messages: 0, running: false, pinned: true } as ChatSlot,
      { key: 'after', messages: 0, running: false, pinned: true } as ChatSlot,
    ]))
    store.dispatch(setSidebarOrder(['before', KEY, 'after']))
    const { result } = harness()
    act(() => result.current.togglePin(KEY))
    expect(slot()?.pinned).toBe(false)
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledWith(KEY, false))
  })

  it('rolls the pin back when the write fails', async () => {
    apiMock.setSlotPin.mockRejectedValue(new Error('zzq offline'))
    slots({ pinned: false })
    const { result } = harness()
    act(() => result.current.togglePin(KEY))
    expect(slot()?.pinned).toBe(true)
    expect(pinMutationKeysInFlight()).toEqual([KEY])
    await waitFor(() => expect(slot()?.pinned).toBe(false))
    expect(pinMutationKeysInFlight()).toEqual([])
  })

  it('rolls back a rejected pin after an unrelated slot update', async () => {
    let rejectPin: (reason?: unknown) => void = () => undefined
    apiMock.setSlotPin.mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectPin = reject }))
    slots({ pinned: false, title: 'before' })
    const { result } = harness()

    act(() => result.current.togglePin(KEY))
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledWith(KEY, true))
    act(() => store.dispatch(updateSlot({ key: KEY, title: 'after' })))
    await act(async () => { rejectPin(new Error('zzq rejected')); await Promise.resolve() })

    await waitFor(() => expect(slot()?.pinned).toBe(false))
    expect(slot()?.title).toBe('after')
  })

  it('puts back only the chat whose write was refused when another one was taken', async () => {
    const other = 'zzq-slot-2'
    let rejectFirst: (reason?: unknown) => void = () => undefined
    let resolveSecond: (value: { ok: boolean }) => void = () => undefined
    apiMock.setSlotPin
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectFirst = reject }))
      .mockImplementationOnce(() => new Promise(resolve => { resolveSecond = resolve }))
    store.dispatch(sseSlots([
      { key: KEY, messages: 0, running: false, pinned: true } as ChatSlot,
      { key: other, messages: 0, running: false, pinned: true } as ChatSlot,
    ]))
    store.dispatch(setSidebarOrder([KEY, other]))
    const { result } = harness()

    act(() => {
      result.current.togglePin(KEY)
      result.current.togglePin(other)
    })

    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledTimes(2))
    expect(apiMock.setSlotPin).toHaveBeenNthCalledWith(1, KEY, false)
    expect(apiMock.setSlotPin).toHaveBeenNthCalledWith(2, other, false)
    expect(store.getState().dashboard.slots.find(s => s.key === KEY)?.pinned).toBe(false)
    expect(store.getState().dashboard.slots.find(s => s.key === other)?.pinned).toBe(false)

    await act(async () => { resolveSecond({ ok: true }); await Promise.resolve() })

    await act(async () => { rejectFirst(new Error('zzq offline')); await Promise.resolve() })

    await waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === KEY)?.pinned).toBe(true))
    expect(store.getState().dashboard.slots.find(s => s.key === other)?.pinned).toBe(false)
  })

  it('goes back to pinned when the unpin right after a taken pin is refused', async () => {
    apiMock.setSlotPin
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(new Error('zzq unpin rejected'))
    store.dispatch(sseSlots([
      { key: 'a', messages: 0, running: false, pinned: true } as ChatSlot,
      { key: KEY, messages: 0, running: false, pinned: false } as ChatSlot,
    ]))
    store.dispatch(setSidebarOrder(['a', KEY]))
    const { result } = harness()

    act(() => {
      result.current.togglePin(KEY)
      result.current.togglePin(KEY)
    })

    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(slot()?.pinned).toBe(true))
  })

  it('serializes overlapping same-key writes and restores membership when both fail', async () => {
    let rejectFirst: (reason?: unknown) => void = () => undefined
    let rejectSecond: (reason?: unknown) => void = () => undefined
    apiMock.setSlotPin
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectFirst = reject }))
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectSecond = reject }))
    slots({ pinned: false })
    const { result } = harness()

    act(() => {
      result.current.togglePin(KEY)
      result.current.togglePin(KEY)
    })

    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledTimes(1))
    expect(apiMock.setSlotPin).toHaveBeenNthCalledWith(1, KEY, true)
    expect(slot()?.pinned).toBe(false)

    await act(async () => { rejectFirst(new Error('zzq first')); await Promise.resolve() })
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledTimes(2))
    expect(apiMock.setSlotPin).toHaveBeenNthCalledWith(2, KEY, false)
    await act(async () => { rejectSecond(new Error('zzq second')); await Promise.resolve() })

    await waitFor(() => expect(slot()?.pinned).toBe(false))
  })

  it('keeps the second of two toggles over a list from between them', async () => {
    slots({ pinned: false })
    const { result } = harness()

    act(() => {
      result.current.togglePin(KEY)
      result.current.togglePin(KEY)
    })
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenLastCalledWith(KEY, false))
    await waitFor(() => expect(pinMutationKeysInFlight()).toEqual([]))

    act(() => slots({ pinned: true }))

    expect(slot()?.pinned).toBe(false)
  })

  it.each([['pin', true], ['unpin', false]])('keeps a %s over a list from before it, until and after the answer', async (_name, pinned) => {
    let answer: (value: { ok: boolean }) => void = () => undefined
    apiMock.setSlotPin.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    slots({ pinned: !pinned })
    const { result } = harness()

    act(() => result.current.togglePin(KEY))
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledWith(KEY, pinned))
    act(() => slots({ pinned: !pinned }))
    expect(slot()?.pinned).toBe(pinned)
    await act(async () => { answer({ ok: true }); await Promise.resolve() })
    await waitFor(() => expect(pinMutationKeysInFlight()).toEqual([]))
    act(() => slots({ pinned: !pinned }))

    expect(slot()?.pinned).toBe(pinned)
  })

  it('ends on a newer unpin by another window when its own answer arrives later', async () => {
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    onTestFinished(() => { vi.useRealTimers() })
    let resolvePin: (value: { ok: boolean }) => void = () => undefined
    apiMock.setSlotPin.mockImplementationOnce(() => new Promise(resolve => { resolvePin = resolve }))
    slots({ pinned: false, title: 'original title' })
    const { result } = harness()

    act(() => result.current.togglePin(KEY))
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledWith(KEY, true))
    // One list brings what both windows did. All but the pin shows at once: that one reads as
    // it did before this window's pin, so the list can be older than the pin.
    act(() => store.dispatch(sseSlots([
      { key: KEY, title: 'newer title', messages: 0, running: false, pinned: false } as ChatSlot,
      { key: 'zzq-newer-slot', messages: 0, running: false, pinned: false } as ChatSlot,
    ])))
    await act(async () => { resolvePin({ ok: true }); await Promise.resolve() })

    await waitFor(() => expect(pinMutationKeysInFlight()).toEqual([]))
    expect(slot()).toMatchObject({ title: 'newer title', pinned: true })
    expect(store.getState().dashboard.slots.some(slot => slot.key === 'zzq-newer-slot')).toBe(true)
    vi.setSystemTime(Date.now() + PICK_MAX_MS)
    act(() => store.dispatch(slotPicksDue()))
    expect(slot()?.pinned).toBe(false)
  })

  it('stays pinned when a list carries the pin and only its answer is lost', async () => {
    let rejectPin: (reason?: unknown) => void = () => undefined
    apiMock.setSlotPin.mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectPin = reject }))
    slots({ pinned: false })
    const { result } = harness()

    act(() => result.current.togglePin(KEY))
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledWith(KEY, true))
    act(() => slots({ pinned: true }))
    await act(async () => { rejectPin(new Error('zzq response lost')); await Promise.resolve() })

    await waitFor(() => expect(store.getState().chat.agentSwitchNotice?.message).toBe('zzq response lost'))
    expect(slot()?.pinned).toBe(true)
  })

  it('puts back a refused pin while another chat follows another window', async () => {
    const other = 'zzq-slot-2'
    let resolveFirst: (value: { ok: boolean }) => void = () => undefined
    let rejectSecond: (reason?: unknown) => void = () => undefined
    apiMock.setSlotPin
      .mockImplementationOnce(() => new Promise(resolve => { resolveFirst = resolve }))
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectSecond = reject }))
    store.dispatch(sseSlots([
      { key: KEY, messages: 0, running: false, pinned: false } as ChatSlot,
      { key: other, messages: 0, running: false, pinned: false } as ChatSlot,
    ]))
    const { result } = harness()

    act(() => {
      result.current.togglePin(KEY)
      result.current.togglePin(other)
    })
    await waitFor(() => expect(apiMock.setSlotPin).toHaveBeenCalledTimes(2))
    act(() => {
      for (const pinned of [true, false]) store.dispatch(sseSlotPatch({ slots: [{ key: KEY, pinned }] }))
    })
    await act(async () => {
      resolveFirst({ ok: true })
      rejectSecond(new Error('zzq rejected'))
      await Promise.resolve()
    })

    await waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === other)?.pinned).toBe(false))
    expect(slot()?.pinned).toBe(false)
  })
})

  it('preserves manual rank when an optimistic unpin is rejected', async () => {
    const other = 'zzq-slot-2'
    apiMock.setSlotPin.mockRejectedValue(new Error('zzq offline'))
    store.dispatch(sseSlots([
      { key: 'before', messages: 0, running: false, pinned: true } as ChatSlot,
      { key: KEY, messages: 0, running: false, pinned: true } as ChatSlot,
      { key: other, messages: 0, running: false, pinned: true } as ChatSlot,
    ]))
    store.dispatch(setSidebarOrder(['before', KEY, other]))
    const { result } = harness()

    act(() => result.current.togglePin(KEY))
    expect(slot()?.pinned).toBe(false)

    await waitFor(() => expect(slot()?.pinned).toBe(true))
  })
describe('copyLink', () => {
  it('copies the link with the slot title and the caller mode', async () => {
    slots({ title: 'zzq title' })
    copySessionLink.mockResolvedValueOnce(true)
    const { result } = harness('zzq-mode')
    await expect(result.current.copyLink(KEY)).resolves.toBe(true)
    expect(copySessionLink).toHaveBeenCalledWith(KEY, 'zzq title', undefined, 'zzq-mode')
  })

  it('copies a link for an unknown slot with no title', async () => {
    copySessionLink.mockResolvedValueOnce(true)
    const { result } = harness()
    await expect(result.current.copyLink('zzq-missing')).resolves.toBe(true)
    expect(copySessionLink).toHaveBeenCalledWith('zzq-missing', undefined, undefined, undefined)
  })

  it('resolves the refused copy as false, so the caller can say it failed', async () => {
    copySessionLink.mockResolvedValueOnce(false)
    const { result } = harness()
    await expect(result.current.copyLink(KEY)).resolves.toBe(false)
  })
})

describe('move', () => {
  it('delegates to the shared optimistic move', () => {
    const { result } = harness()
    act(() => result.current.move(KEY, 'zzq-folder'))
    expect(moveSlotToFolder).toHaveBeenCalledWith(KEY, 'zzq-folder')
  })

  it('passes null through for a move to root', () => {
    const { result } = harness()
    act(() => result.current.move(KEY, null))
    expect(moveSlotToFolder).toHaveBeenCalledWith(KEY, null)
  })
})

describe('close', () => {
  it('closes without a prompt when the confirm preference is off', () => {
    chatConfig.confirmCloseSession = false
    const ask = stubAppConfirm(false)
    const { result } = harness()
    act(() => result.current.close(KEY))
    expect(ask).not.toHaveBeenCalled()
    expect(deleteSlot).toHaveBeenCalledWith(KEY)
  })

  it('closes after an accepted confirm', async () => {
    stubAppConfirm(true)
    const { result } = harness()
    act(() => result.current.close(KEY))
    await waitFor(() => expect(deleteSlot).toHaveBeenCalledWith(KEY))
  })

  it('keeps the session on a declined confirm', async () => {
    const ask = stubAppConfirm(false)
    const { result } = harness()
    await act(async () => { result.current.close(KEY); await ask.mock.results[0]?.value })
    expect(ask).toHaveBeenCalledTimes(1)
    expect(deleteSlot).not.toHaveBeenCalled()
  })
})
