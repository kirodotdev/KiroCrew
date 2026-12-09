/**
 * `useCrewApiDataRefresh`: flipping "Load data through the Crew API" reads the chat
 * list, the active transcript and every other open pane's transcript again, and
 * the first render reads nothing.
 */
import * as React from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider, QueryObserver } from '@tanstack/react-query'

const sent = vi.hoisted(() => [] as unknown[])
const chatState = vi.hoisted(() => ({ activeSlot: 'active' as string | null }))
vi.mock('../store', () => ({
  useAppDispatch: () => (a: unknown) => { sent.push(a); return Promise.resolve(a) },
  useAppStore: () => ({ getState: () => ({ chat: chatState }) }),
}))
vi.mock('../store/dashboardSlice', () => ({ fetchSlots: () => ({ type: 'fetchSlots' }) }))
vi.mock('../store/chatSlice', () => ({
  refreshSlot: (slot: string) => ({ type: 'refreshSlot', slot }),
  warmSlotCache: (slot: string) => ({ type: 'warmSlotCache', slot }),
}))

import { useCrewApiDataRefresh } from './useCrewApiDataRefresh'
import { PREVIEW_CREW_API_DATA, cachePreviewFlag } from '../utils/previewFlags'
import { slotMessagesQueryKey } from '../api/slotMessagesQuery'

function mount() {
  const queryClient = new QueryClient()
  // Two mounted panes: the active slot's and a split member's.
  for (const slot of ['active', 'other']) {
    new QueryObserver(queryClient, { queryKey: slotMessagesQueryKey(slot, 50), queryFn: () => null, enabled: false })
      .subscribe(() => {})
  }
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  return renderHook(() => useCrewApiDataRefresh(), { wrapper })
}

beforeEach(() => {
  sent.length = 0
  chatState.activeSlot = 'active'
})

afterEach(() => localStorage.removeItem(PREVIEW_CREW_API_DATA))

describe('useCrewApiDataRefresh', () => {
  it('reads nothing on the first render', () => {
    mount()
    expect(sent).toEqual([])
  })

  it('reads the list and every open transcript again when the switch flips, each way', () => {
    mount()
    act(() => { cachePreviewFlag(PREVIEW_CREW_API_DATA, true) })
    expect(sent).toEqual([
      { type: 'fetchSlots' },
      { type: 'refreshSlot', slot: 'active' },
      { type: 'warmSlotCache', slot: 'other' },
    ])
    sent.length = 0
    act(() => { cachePreviewFlag(PREVIEW_CREW_API_DATA, false) })
    expect(sent.map(a => (a as { type: string }).type)).toEqual(['fetchSlots', 'refreshSlot', 'warmSlotCache'])
  })

  it('warms every open pane when no slot is active', () => {
    chatState.activeSlot = null
    mount()
    act(() => { cachePreviewFlag(PREVIEW_CREW_API_DATA, true) })
    expect(sent).toEqual([
      { type: 'fetchSlots' },
      { type: 'warmSlotCache', slot: 'active' },
      { type: 'warmSlotCache', slot: 'other' },
    ])
  })
})
