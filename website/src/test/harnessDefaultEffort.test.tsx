/**
 * The level Default runs when the harness chose it itself, in a Split View pane,
 * and the capability re-read both composers make once a session serves.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHookWithProviders, createTestStore } from './helpers'

const apiMock = vi.hoisted(() => ({ chatSlotSelectionCapabilities: vi.fn(), kirocrewConfig: vi.fn() }))
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { ...actual.api, ...apiMock } }
})

import { useChatPanePickerModels } from '../components/useChatPanePickers'
import { useRereadCapabilitiesWhenServed } from '../hooks/useRereadCapabilitiesWhenServed'
import { useProvider } from '../providers'
import { useAppDispatch } from '../store'
import type { ChatSlot } from '../types'

beforeEach(() => {
  apiMock.chatSlotSelectionCapabilities.mockReset()
  apiMock.kirocrewConfig.mockReset()
})

describe('a Split View pane', () => {
  it('names the level the harness chose as its default, as the main composer does', async () => {
    apiMock.kirocrewConfig.mockResolvedValue({ agent: { reasoning_effort: '' } })
    apiMock.chatSlotSelectionCapabilities.mockResolvedValue({
      known: true, effort_supported: true, effort_levels: ['default', 'low', 'high'], effort_harness_default: 'low',
    })
    const paneSlot = { key: 'chat-1', agent: 'builder', model: 'opus' } as ChatSlot
    const { result } = renderHookWithProviders(() => useChatPanePickerModels({
      slotKey: 'chat-1', paneSlot: paneSlot as never, provider: useProvider(), dispatch: useAppDispatch(), dashCfg: undefined,
    }), { store: createTestStore() })
    await waitFor(() => expect(result.current.defaultEffort).toBe('low'))
    expect(result.current.effectiveEffort).toBe('low')
  })
})

describe('the capability re-read once a session serves', () => {
  function mount(initial: { slot: string | null; served?: string }, cached: Record<string, { known: boolean }>) {
    const queryClient = new QueryClient()
    for (const [slot, answer] of Object.entries(cached)) queryClient.setQueryData(['slot-selection-capabilities', slot], answer)
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    )
    const hook = renderHook(
      ({ slot, served }: { slot: string | null; served?: string }) => useRereadCapabilitiesWhenServed(slot, served),
      { initialProps: initial, wrapper },
    )
    return { hook, invalidate }
  }

  it('reads the answer again when the chat\'s session names the model it serves', () => {
    const { hook, invalidate } = mount({ slot: 'chat-1' }, { 'chat-1': { known: false } })
    expect(invalidate).not.toHaveBeenCalled()
    hook.rerender({ slot: 'chat-1', served: 'opus' })
    expect(invalidate).toHaveBeenCalledTimes(1)
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['slot-selection-capabilities', 'chat-1'] })
  })

  it('reads it again when the view returns to a chat whose session started while it was away', () => {
    const { hook, invalidate } = mount({ slot: 'chat-1', served: 'opus' }, { 'chat-1': { known: true }, 'chat-2': { known: false } })
    hook.rerender({ slot: 'chat-2', served: 'sonnet' })
    expect(invalidate).toHaveBeenCalledTimes(1)
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['slot-selection-capabilities', 'chat-2'] })
  })

  it('adds no read for a chat whose cached answer came from its live session', () => {
    const { hook, invalidate } = mount({ slot: 'chat-1', served: 'opus' }, { 'chat-1': { known: true } })
    hook.rerender({ slot: 'chat-1', served: 'sonnet' })
    expect(invalidate).not.toHaveBeenCalled()
  })
})
