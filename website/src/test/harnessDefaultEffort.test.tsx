/** A harness-chosen Default level in a Split View pane, and the capability re-read both composers make. */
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
  const key = (slot: string) => ['slot-selection-capabilities', slot]
  const reads = (...slots: string[]) => slots.map(slot => [{ queryKey: key(slot) }])
  type Props = { slot: string | null; served?: string; incarnation?: string }

  function mount(initial: Props, cached: Record<string, { known: boolean }>) {
    const queryClient = new QueryClient()
    for (const [slot, answer] of Object.entries(cached)) queryClient.setQueryData(key(slot), answer)
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    const hook = renderHook(({ slot, served, incarnation }: Props) => useRereadCapabilitiesWhenServed(slot, served, incarnation),
      { initialProps: initial, wrapper })
    return { hook, invalidate, queryClient }
  }

  function readOnItsWay(queryClient: QueryClient, slot: string) {
    let answer!: (value: { known: boolean }) => void
    const read = queryClient.fetchQuery({ queryKey: key(slot), queryFn: () => new Promise<{ known: boolean }>((resolve) => { answer = resolve }) })
    return (value: { known: boolean }) => { answer(value); return read }
  }

  it('reads the answer again when the chat\'s session names the model it serves', () => {
    const { hook, invalidate } = mount({ slot: 'chat-1' }, { 'chat-1': { known: false } })
    expect(invalidate).not.toHaveBeenCalled()
    hook.rerender({ slot: 'chat-1', served: 'opus' })
    expect(invalidate.mock.calls).toEqual(reads('chat-1'))
  })

  it('reads it again when the view returns to a chat whose session started while it was away', () => {
    const { hook, invalidate } = mount({ slot: 'chat-1', served: 'opus' }, { 'chat-1': { known: true }, 'chat-2': { known: false } })
    hook.rerender({ slot: 'chat-2', served: 'sonnet' })
    expect(invalidate.mock.calls).toEqual(reads('chat-2'))
  })

  it('adds no read for a chat whose cached answer came from its live session', () => {
    const { hook, invalidate } = mount({ slot: 'chat-1' }, { 'chat-1': { known: true } })
    hook.rerender({ slot: 'chat-1', served: 'opus' })
    expect(invalidate).not.toHaveBeenCalled()
  })

  it('reads it again when the view returns to a chat whose session moved to another model or was reopened meanwhile', () => {
    const { hook, invalidate } = mount({ slot: 'chat-1', served: 'opus', incarnation: 'a' }, { 'chat-1': { known: true }, 'chat-2': { known: true } })
    hook.rerender({ slot: 'chat-2', served: 'sonnet' })
    hook.rerender({ slot: 'chat-1', served: 'haiku', incarnation: 'a' })
    hook.rerender({ slot: 'chat-1', served: 'haiku', incarnation: 'b' })
    expect(invalidate.mock.calls).toEqual(reads('chat-1', 'chat-1'))
  })

  it('reads it again each time the chat\'s session serves another model or comes back after serving none', () => {
    const { hook, invalidate } = mount({ slot: 'chat-1', served: 'opus' }, { 'chat-1': { known: true } })
    hook.rerender({ slot: 'chat-1', served: 'sonnet' })
    hook.rerender({ slot: 'chat-1', served: undefined })
    hook.rerender({ slot: 'chat-1', served: 'sonnet' })
    expect(invalidate.mock.calls).toEqual(reads('chat-1', 'chat-1'))
  })

  it('forgets what a chat served once its cached answer leaves the cache', () => {
    const { hook, invalidate, queryClient } = mount({ slot: 'chat-1', served: 'opus' }, { 'chat-1': { known: true } })
    queryClient.removeQueries({ queryKey: key('chat-1') })
    queryClient.setQueryData(key('chat-1'), { known: true })
    hook.rerender({ slot: 'chat-1', served: 'sonnet' })
    expect(invalidate).not.toHaveBeenCalled()
  })

  it('reads it when the first reads left no answer, and once more after a read on its way answers without the session', async () => {
    const { hook, invalidate, queryClient } = mount({ slot: null }, {})
    await queryClient.fetchQuery({ queryKey: key('chat-1'), queryFn: () => Promise.reject(new Error('404')), retry: false }).catch(() => undefined)
    const answerLive = readOnItsWay(queryClient, 'chat-2')
    const answerCold = readOnItsWay(queryClient, 'chat-3')
    hook.rerender({ slot: 'chat-2', served: 'sonnet' })
    hook.rerender({ slot: 'chat-3', served: 'haiku' })
    expect(invalidate).not.toHaveBeenCalled()
    hook.rerender({ slot: 'chat-1', served: 'opus' })
    await answerLive({ known: true })
    await answerCold({ known: false })
    expect(invalidate.mock.calls).toEqual(reads('chat-1', 'chat-3'))
  })
})
