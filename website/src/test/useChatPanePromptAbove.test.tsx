import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'
import { nextPromptAboveRead, notePromptAbove, resetPromptAboveForTests } from '../api/promptAbove'
import { useChatPanePromptAbove, type PanePromptAboveOptions } from '../components/useChatPanePromptAbove'
import { PROMPT_ABOVE_IDX } from '../utils/pinnedPrompt'

/**
 * A split-view pane hands the page read's prompt above its rows to the pinned
 * banner, and a click on that banner walks the pane's older pages until the
 * prompt's row is loaded, then glides to it (handoff f2a4a78d).
 */

const ASK: ChatMessage = { role: 'user', content: 'the real ask', cls: 'msg msg-u', ts: '2026-11-20T09:01:00+00:00', meta: { mid: 'm-ask' } }
const reply = (n: number): DisplayItem => ({ kind: 'single', idx: n, msg: { role: 'assistant', content: `step ${n}`, cls: '', ts: `2026-11-20T09:0${n}:30+00:00`, meta: { mid: `m-${n}` } } })

function fakePin() {
  return {
    promptAboveRef: { current: null as ChatMessage | null },
    displayItemsRef: { current: [reply(1), reply(2)] as DisplayItem[] },
    updatePinnedPrompt: vi.fn(),
    jumpToPinnedPromptInPlace: vi.fn(),
  }
}

type Props = Omit<PanePromptAboveOptions, 'pin'> & { pin: ReturnType<typeof fakePin> }
const steer = { mountIndex: () => false, estimateRowTop: () => null }

function render(initial: Partial<Props> = {}) {
  const pin = fakePin()
  const load = vi.fn()
  const props: Props = {
    slotKey: 's1', pin, pageStart: 120, messages: [], steer,
    older: { hasMore: true, loading: false, failed: false, load },
    ...initial,
  }
  const hook = renderHook((p: Props) => useChatPanePromptAbove(p as unknown as PanePromptAboveOptions), { initialProps: props })
  return { hook, pin, load, props }
}

afterEach(() => resetPromptAboveForTests())

describe('useChatPanePromptAbove', () => {
  it('hands the prompt recorded for the pane\'s page start to the banner', () => {
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 9, message: ASK } }, nextPromptAboveRead())
    const { pin } = render()
    expect(pin.promptAboveRef.current?.content).toBe('the real ask')
    expect(pin.updatePinnedPrompt).toHaveBeenCalled()
  })

  it('a click on the prompt above pages older history in, then glides to its row', () => {
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 9, message: ASK } }, nextPromptAboveRead())
    const { hook, pin, load, props } = render()
    act(() => { hook.result.current(PROMPT_ABOVE_IDX) })
    expect(load).toHaveBeenCalledTimes(1)
    expect(pin.jumpToPinnedPromptInPlace).not.toHaveBeenCalled()
    // The older page lands with the prompt's row in it.
    pin.displayItemsRef.current = [{ kind: 'single', idx: 0, msg: ASK }, reply(1), reply(2)]
    hook.rerender({ ...props, messages: [ASK] })
    expect(pin.jumpToPinnedPromptInPlace).toHaveBeenCalledWith(0, steer)
    expect(load).toHaveBeenCalledTimes(1)
  })

  it('lands on the prompt by its mid when an older prompt shares its ts', () => {
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 9, message: ASK } }, nextPromptAboveRead())
    const { hook, pin, props } = render()
    act(() => { hook.result.current(PROMPT_ABOVE_IDX) })
    const twin: ChatMessage = { ...ASK, content: 'an older ask', meta: { mid: 'm-older' } }
    // The page decodes its own copy of the prompt, so the object differs from ASK.
    pin.displayItemsRef.current = [{ kind: 'single', idx: 0, msg: twin }, { kind: 'single', idx: 1, msg: { ...ASK } }, reply(2)]
    hook.rerender({ ...props, messages: [twin, ASK] })
    expect(pin.jumpToPinnedPromptInPlace).toHaveBeenCalledWith(1, steer)
  })

  it('a superseded steer above lands on the row that ran in its place', () => {
    const steerRow: ChatMessage = { ...ASK, meta: { mid: 'm-steer', steer: true, steerState: 'superseded', supersededBy: 'm-ask' } }
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 9, message: steerRow } }, nextPromptAboveRead())
    const { hook, pin, load, props } = render()
    act(() => { hook.result.current(PROMPT_ABOVE_IDX) })
    expect(load).toHaveBeenCalledTimes(1)
    // The list does not draw the old steer once its successor is loaded.
    pin.displayItemsRef.current = [{ kind: 'single', idx: 1, msg: ASK }, reply(2)]
    hook.rerender({ ...props, pageStart: 9, messages: [{ ...steerRow }, ASK] })
    expect(pin.jumpToPinnedPromptInPlace).toHaveBeenCalledWith(0, steer)
  })

  it('stops walking when history runs out', () => {
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 9, message: ASK } }, nextPromptAboveRead())
    const { hook, pin, load, props } = render()
    act(() => { hook.result.current(PROMPT_ABOVE_IDX) })
    hook.rerender({ ...props, older: { hasMore: false, loading: false, failed: false, load } })
    hook.rerender({ ...props, older: { hasMore: false, loading: false, failed: false, load }, messages: [] })
    expect(load).toHaveBeenCalledTimes(1)
    expect(pin.jumpToPinnedPromptInPlace).not.toHaveBeenCalled()
  })

  it('stops once the loaded rows start at the prompt\'s own index, never paging past it', () => {
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 9, message: ASK } }, nextPromptAboveRead())
    const { hook, pin, load, props } = render()
    act(() => { hook.result.current(PROMPT_ABOVE_IDX) })
    expect(load).toHaveBeenCalledTimes(1)
    // A page lands that starts at the prompt's index, but the list holds no row for it.
    hook.rerender({ ...props, pageStart: 9, messages: [] })
    hook.rerender({ ...props, pageStart: 9, messages: [ASK] })
    hook.rerender({ ...props, pageStart: 9, messages: [] })
    expect(load).toHaveBeenCalledTimes(1)
    expect(pin.jumpToPinnedPromptInPlace).not.toHaveBeenCalled()
  })

  it('a prompt with neither ts nor mid starts no walk', () => {
    const bare = { role: 'user', content: 'imported ask', cls: 'msg msg-u' } as ChatMessage
    notePromptAbove('s1', { next_before: 120, prompt_above: { index: 9, message: bare } }, nextPromptAboveRead())
    const { hook, load } = render()
    act(() => { hook.result.current(PROMPT_ABOVE_IDX) })
    expect(load).not.toHaveBeenCalled()
  })

  it('a loaded prompt keeps the in-place glide', () => {
    const { hook, pin, load } = render()
    act(() => { hook.result.current(1) })
    expect(pin.jumpToPinnedPromptInPlace).toHaveBeenCalledWith(1, steer)
    expect(load).not.toHaveBeenCalled()
  })
})
