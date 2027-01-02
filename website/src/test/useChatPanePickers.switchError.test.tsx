import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { createRef } from 'react'

// A refused pick settles when `gate.wait` does, so a test decides whether the
// refusal lands before or after the pane is rebound to another chat.
const gate = vi.hoisted(() => ({ wait: Promise.resolve() as Promise<void> }))

vi.mock('../lib/slotSwitch', async (importOriginal) => {
  const orig = await importOriginal<typeof import('../lib/slotSwitch')>()
  return {
    ...orig,
    performSlotSwitch: vi.fn(async (_field: string, slot: string) => {
      await gate.wait
      throw new Error(`refused for ${slot}`)
    }),
  }
})
vi.mock('../lib/agentSwitch', () => ({
  performAgentSlotSwitch: vi.fn(async (slot: string) => {
    await gate.wait
    throw new Error(`agent refused for ${slot}`)
  }),
}))

import { useChatPanePickerActions } from '../components/useChatPanePickers'

function dropdown() {
  return {
    open: false, setOpen: vi.fn(), filter: '', setFilter: vi.fn(), filtered: [],
    dropdownRef: createRef<HTMLDivElement>(), inputRef: createRef<HTMLInputElement>(),
  } as never
}

function mount(slotKey: string) {
  const queryClient = new QueryClient()
  return renderHook(({ slotKey: key }: { slotKey: string }) => useChatPanePickerActions({
    slotKey: key, paneSlot: undefined, dispatch: vi.fn() as never, queryClient,
    codexPairModels: false, advertisedModels: [], agentDD: dropdown(), modelDD: dropdown(), templatesOnly: false,
  }), { initialProps: { slotKey } })
}

/** Hold every pick until `release()`; the returned function lets it settle. */
function holdPicks() {
  let release = () => {}
  gate.wait = new Promise<void>(resolve => { release = resolve })
  return () => { release(); gate.wait = Promise.resolve() }
}

describe('the failed-setting notice belongs to the chat the pick was made in', () => {
  it('a refused model pick is not shown under the chat the pane is rebound to, and returns with its chat', async () => {
    const pane = mount('slot-A')
    await act(async () => { await pane.result.current.switchModel('model-x') })
    expect(pane.result.current.switchError).toBe('refused for slot-A')
    pane.rerender({ slotKey: 'slot-B' })
    expect(pane.result.current.switchError).toBe('')
    pane.rerender({ slotKey: 'slot-A' })
    expect(pane.result.current.switchError).toBe('refused for slot-A')
  })

  it('a model pick refused after the pane moved to another chat lands under the chat it was made in', async () => {
    const pane = mount('slot-A')
    const release = holdPicks()
    let pending: Promise<void> = Promise.resolve()
    act(() => { pending = pane.result.current.switchModel('model-x') })
    pane.rerender({ slotKey: 'slot-B' })
    release()
    await act(async () => { await pending })
    expect(pane.result.current.switchError).toBe('')
    pane.rerender({ slotKey: 'slot-A' })
    expect(pane.result.current.switchError).toBe('refused for slot-A')
  })

  it('a refused agent pick is not shown under the chat the pane is rebound to, and returns with its chat', async () => {
    const pane = mount('slot-A')
    await act(async () => { await pane.result.current.switchAgent('alpha') })
    expect(pane.result.current.switchError).toBe('agent refused for slot-A')
    pane.rerender({ slotKey: 'slot-B' })
    expect(pane.result.current.switchError).toBe('')
    pane.rerender({ slotKey: 'slot-A' })
    expect(pane.result.current.switchError).toBe('agent refused for slot-A')
  })

  it('an agent pick refused after the pane moved to another chat lands under the chat it was made in', async () => {
    const pane = mount('slot-A')
    const release = holdPicks()
    let pending: Promise<boolean> = Promise.resolve(true)
    act(() => { pending = pane.result.current.switchAgent('alpha') })
    pane.rerender({ slotKey: 'slot-B' })
    release()
    await act(async () => { await pending })
    expect(pane.result.current.switchError).toBe('')
    pane.rerender({ slotKey: 'slot-A' })
    expect(pane.result.current.switchError).toBe('agent refused for slot-A')
  })

  it('a project pick refused after the pane moved to another chat lands under the chat it was made in', async () => {
    const pane = mount('slot-A')
    const release = holdPicks()
    let pending: Promise<void> = Promise.resolve()
    act(() => { pending = pane.result.current.switchProject('/work/a') })
    pane.rerender({ slotKey: 'slot-B' })
    release()
    await act(async () => { await pending })
    expect(pane.result.current.switchError).toBe('')
    pane.rerender({ slotKey: 'slot-A' })
    expect(pane.result.current.switchError).toBe('refused for slot-A')
  })

  it('dismissing the notice on one chat leaves the other chat\'s message', async () => {
    const pane = mount('slot-A')
    await act(async () => { await pane.result.current.switchModel('model-x') })
    pane.rerender({ slotKey: 'slot-B' })
    await act(async () => { await pane.result.current.switchModel('model-y') })
    expect(pane.result.current.switchError).toBe('refused for slot-B')
    act(() => { pane.result.current.setSwitchError('') })
    expect(pane.result.current.switchError).toBe('')
    pane.rerender({ slotKey: 'slot-A' })
    expect(pane.result.current.switchError).toBe('refused for slot-A')
  })
})

describe('in the chat that made the pick, the notice behaves as before', () => {
  it('shows the refusal, clears it when a retry starts, and shows it again when the retry is refused', async () => {
    const pane = mount('slot-A')
    await act(async () => { await pane.result.current.switchModel('model-x') })
    expect(pane.result.current.switchError).toBe('refused for slot-A')
    const release = holdPicks()
    let retry: Promise<void> = Promise.resolve()
    act(() => { retry = pane.result.current.switchModel('model-x') })
    expect(pane.result.current.switchError).toBe('')
    release()
    await act(async () => { await retry })
    expect(pane.result.current.switchError).toBe('refused for slot-A')
  })

  it('dismiss clears the refusal', async () => {
    const pane = mount('slot-A')
    await act(async () => { await pane.result.current.switchAgent('alpha') })
    expect(pane.result.current.switchError).toBe('agent refused for slot-A')
    act(() => { pane.result.current.setSwitchError('') })
    expect(pane.result.current.switchError).toBe('')
  })
})
