/**
 * An expanded reasoning trace that MOUNTS open in a running turn (#50269).
 *
 * A switch to another session clears the saved scroll state, so a block that
 * mounts open from "Reasoning starts expanded" while its model still reasons
 * has nothing to restore. `live` (the row is in the running turn) makes it start
 * at its end and follow, as in a turn watched from its start. A finished block,
 * and a block with a saved position, keep their behaviour.
 *
 * jsdom has no layout, so the geometry is stubbed and scrollTop is backed by a
 * real per-element value the component can read back.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import type { ReactNode } from 'react'
import type { ChatMessage } from '../types'
import ThinkingBlock from '../pages/chat/ThinkingBlock'
import { RowDisclosureProvider } from '../pages/chat/rowDisclosure'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'

const CONTENT_H = 1000
const VIEWPORT_H = 360 // the panel's max-h-[360px]

describe('ThinkingBlock mounted open in a running turn', () => {
  let scrollTops = new WeakMap<Element, number>()
  let writes: number[] = []
  let height = CONTENT_H
  const body = () => screen.getByTestId('thinking-body')
  const readerScrollsTo = (px: number) => {
    body().scrollTop = px
    fireEvent.scroll(body())
    writes = []
  }

  beforeEach(() => {
    vi.useFakeTimers()
    localStorage.setItem('mc-chat-config', JSON.stringify({ reasoningStartsExpanded: true }))
    scrollTops = new WeakMap()
    writes = []
    height = CONTENT_H
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(() => height)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(VIEWPORT_H)
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
      configurable: true,
      get(this: Element) { return scrollTops.get(this) ?? 0 },
      set(this: Element, v: number) { scrollTops.set(this, v); writes.push(v) },
    })
  })

  afterEach(() => {
    Reflect.deleteProperty(HTMLElement.prototype, 'scrollTop')
    vi.restoreAllMocks()
    vi.useRealTimers()
    localStorage.clear()
  })

  const Host = ({ children }: { children: ReactNode }) => <RowDisclosureProvider resetKey="s1">{children}</RowDisclosureProvider>

  it('starts at the end of an overflowing live trace and follows the next chunk', () => {
    const { rerender } = render(<Host><ThinkingBlock content="first" disclosureKey="t1" live /></Host>)
    expect(body().scrollTop).toBe(CONTENT_H)

    height = CONTENT_H + 400
    rerender(<Host><ThinkingBlock content="first second" disclosureKey="t1" live /></Host>)
    act(() => { vi.advanceTimersByTime(100) })

    expect(body().scrollTop).toBe(CONTENT_H + 400)
  })

  it('does not pull a reader who scrolled up back down', () => {
    const { rerender } = render(<Host><ThinkingBlock content="first" disclosureKey="t1" live /></Host>)
    readerScrollsTo(100)

    height = CONTENT_H + 400
    rerender(<Host><ThinkingBlock content="first second" disclosureKey="t1" live /></Host>)
    act(() => { vi.advanceTimersByTime(100) })

    expect(writes).toEqual([])
    expect(body().scrollTop).toBe(100)
  })

  it('starts a finished trace at its top, and a later chunk leaves it there', () => {
    const { rerender } = render(<Host><ThinkingBlock content="first" disclosureKey="t1" /></Host>)
    expect(writes).toEqual([])
    expect(body().scrollTop).toBe(0)

    rerender(<Host><ThinkingBlock content="first second" disclosureKey="t1" /></Host>)
    act(() => { vi.advanceTimersByTime(100) })

    expect(writes).toEqual([])
  })

  it('restores a saved position on a same-session remount instead of jumping to the end', () => {
    const { rerender } = render(<Host><ThinkingBlock key="a" content="first" disclosureKey="t1" live /></Host>)
    readerScrollsTo(100)

    // A new element key remounts the block, as a regroup or recycle does.
    rerender(<Host><ThinkingBlock key="b" content="first" disclosureKey="t1" live /></Host>)
    expect(body().scrollTop).toBe(100)

    rerender(<Host><ThinkingBlock key="b" content="first second" disclosureKey="t1" live /></Host>)
    act(() => { vi.advanceTimersByTime(100) })
    expect(body().scrollTop).toBe(100)
  })

  it('does not move a finished block when its turn turns live after mount', () => {
    // A reconnect warm or a server-started turn can flip `live` on a block the
    // reader is reading from its top; main never moves the box on that edge.
    const { rerender } = render(<ThinkingBlock content="first" disclosureKey="t1" />)
    expect(body().scrollTop).toBe(0)

    rerender(<ThinkingBlock content="first" disclosureKey="t1" live />)

    expect(writes).toEqual([])
    expect(body().scrollTop).toBe(0)
  })

  it('does not re-apply a saved following state when live flips', () => {
    const { rerender } = render(<Host><ThinkingBlock key="a" content="first" disclosureKey="t1" live /></Host>)
    // Remount with the saved following state, then hold the box mid-trace.
    rerender(<Host><ThinkingBlock key="b" content="first" disclosureKey="t1" live /></Host>)
    expect(body().scrollTop).toBe(CONTENT_H)
    body().scrollTop = 200
    writes = []

    rerender(<Host><ThinkingBlock key="b" content="first" disclosureKey="t1" /></Host>)
    rerender(<Host><ThinkingBlock key="b" content="first" disclosureKey="t1" live /></Host>)

    expect(writes).toEqual([])
    expect(body().scrollTop).toBe(200)
  })

  it('keeps main\'s path in a host with no disclosure store: a remount does not re-arm following', () => {
    // The Members thread and the bot sessions panel mount no RowDisclosureProvider,
    // so nothing tells a first mount from a remount there.
    const { rerender } = render(<ThinkingBlock key="a" content="first" disclosureKey="t1" live />)
    expect(body().scrollTop).toBe(0)
    readerScrollsTo(100)

    rerender(<ThinkingBlock key="b" content="first" disclosureKey="t1" live />)
    expect(writes).toEqual([])
    height = CONTENT_H + 400
    rerender(<ThinkingBlock key="b" content="first second" disclosureKey="t1" live />)
    act(() => { vi.advanceTimersByTime(100) })

    expect(writes).toEqual([])
    expect(body().scrollTop).toBe(0)
  })

  describe('the transcript row passes live only for the running last turn', () => {
    const msg = (role: string, content: string): ChatMessage => ({ role, content, cls: '' })
    const THOUGHT = msg('thinking', 'reasoning so far')
    const ctx = (messages: ChatMessage[], running: boolean): MessageRenderContext => ({
      index: 1,
      messages,
      running,
      key: 'think-1',
      hideCardOwnedOAuth: false,
      autoDeniedIds: new Set<string>(),
      wrapper: (children: ReactNode) => children,
      row: (children: ReactNode) => children,
    }) as MessageRenderContext
    const renderRow = (messages: ChatMessage[], running: boolean) => {
      const entry = resolveRenderer(THOUGHT, mergeRenderers(createTranscriptRenderers({ slot: 's1' })))
      expect(entry?.id).toBe('thinking_block')
      render(<Host>{entry?.render(THOUGHT, ctx(messages, running))}</Host>)
    }

    it('starts at the end while its turn runs', () => {
      renderRow([msg('user', 'q'), THOUGHT], true)
      expect(body().scrollTop).toBe(CONTENT_H)
    })

    it('starts at the top once the session is idle', () => {
      renderRow([msg('user', 'q'), THOUGHT], false)
      expect(body().scrollTop).toBe(0)
    })

    it('starts at the top when a later user row opened a new turn', () => {
      renderRow([msg('user', 'q'), THOUGHT, msg('assistant', 'a'), msg('user', 'next')], true)
      expect(body().scrollTop).toBe(0)
    })

    it('starts at the top when a later cron inject opened a new turn', () => {
      const cron: ChatMessage = { ...msg('inject', 'cron fired'), meta: { injectKind: 'cron' } }
      renderRow([msg('user', 'q'), THOUGHT, msg('assistant', 'a'), cron], true)
      expect(body().scrollTop).toBe(0)
    })
  })
})
