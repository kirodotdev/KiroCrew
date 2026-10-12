import { act, render } from '@testing-library/react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import React from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { UseVirtualChatOptions, UseVirtualChatResult } from '../hooks/virtualizer/types'
import type { DisplayItem } from '../pages/chat/types'

const observedCalls = vi.hoisted(() => [] as { sessionId: string; scope: string }[])

vi.mock('../hooks/virtualizer/useVirtualChat', () => ({
  useVirtualChat: (options: UseVirtualChatOptions<DisplayItem>) => {
    observedCalls.push({ sessionId: options.sessionId, scope: options.heightScopeKey ?? '' })
    return {
      scrollToBottom: vi.fn(),
      mountIndex: vi.fn(() => false),
      estimateRowTop: vi.fn(() => null),
      isAtBottom: true,
      virtualItems: [],
      measureRef: vi.fn(),
      topSentinelRef: { current: null },
      bottomSentinelRef: { current: null },
      offsetBefore: 0,
      offsetAfter: 0,
    } as unknown as UseVirtualChatResult<DisplayItem>
  },
}))

vi.mock('../pages/chat/TranscriptScrollShell', async importOriginal => {
  const original = await importOriginal<typeof import('../pages/chat/TranscriptScrollShell')>()
  const { createElement, useLayoutEffect } = await import('react')
  // Keeps the shell's element-binding contract so the real width hook runs.
  function MockShell({ scrollerRef, onScrollerElement, children }: {
    scrollerRef: React.MutableRefObject<HTMLDivElement | null>
    onScrollerElement?: (el: HTMLDivElement | null) => void
    children: React.ReactNode
  }) {
    useLayoutEffect(() => {
      onScrollerElement?.(scrollerRef.current)
      return () => onScrollerElement?.(null)
    }, [scrollerRef, onScrollerElement])
    return createElement('div', { ref: scrollerRef }, children)
  }
  return {
    ...original,
    default: MockShell,
  }
})

import VirtualTranscript from '../chat-core/transcript/VirtualTranscript'
import { PANE_WIDTH_PROPERTY } from '../pages/chat/TranscriptScrollShell'
import { HeightCache } from '../hooks/virtualizer/HeightCache'
import { gcOrphanedStorage } from '../utils/storageGc'

// ChatPage composes owners under pages/chat/page/ (and its useChatPage* siblings),
// so the pins read the page and those owners.
function chatPageSource(): string {
  const pages = join(__dirname, '../pages')
  const owners = join(pages, 'chat', 'page')
  return [
    readFileSync(join(pages, 'ChatPage.tsx'), 'utf8'),
    ...readdirSync(owners).filter(f => /\.tsx?$/.test(f) && !/\.test\./.test(f)).sort()
      .map(f => readFileSync(join(owners, f), 'utf8')),
    ...readdirSync(pages).filter(f => /^useChatPage.*\.ts$/.test(f) && !/\.test\./.test(f)).sort()
      .map(f => readFileSync(join(pages, f), 'utf8')),
  ].join('\n')
}

class FakeResizeObserver {
  static instance: FakeResizeObserver | undefined
  readonly callback: ResizeObserverCallback

  constructor(callback: ResizeObserverCallback) {
    this.callback = callback
    FakeResizeObserver.instance = this
  }

  // A browser delivers once for each new target after its next layout, and the
  // width observers take their first width from that delivery.
  observe() { this.fire() }
  disconnect() {}

  fire() {
    this.callback([], this as unknown as ResizeObserver)
  }
}

let paneWidth = 1220
let originalResizeObserver: typeof ResizeObserver | undefined
let clientWidthDescriptor: PropertyDescriptor | undefined

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  observedCalls.length = 0
  paneWidth = 1220
  FakeResizeObserver.instance = undefined
  originalResizeObserver = globalThis.ResizeObserver
  globalThis.ResizeObserver = FakeResizeObserver as unknown as typeof ResizeObserver
  clientWidthDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth')
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
    configurable: true,
    get: () => paneWidth,
  })
})

afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  globalThis.ResizeObserver = originalResizeObserver as typeof ResizeObserver
  if (clientWidthDescriptor) Object.defineProperty(HTMLElement.prototype, 'clientWidth', clientWidthDescriptor)
  else delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth
})

it.each([
  ['chat-1-1', 'chat-1-1:tables1'],
  ['pane:chat-1-1', 'chat-1-1:tables1:pane'],
  ['pane:chat-1-1:topdown', 'chat-1-1:tables1:pane:topdown'],
  ['side:chat-1-1', 'chat-1-1:tables1:side'],
  ['embed:chat-1-1', 'chat-1-1:tables1:embed'],
])('keeps %s anchor identity while rescoping desktop widths above the prose cap', (sessionId, scope) => {
  const { container, unmount } = render(<VirtualTranscript items={[]} renderRow={() => null} sessionId={sessionId} />)
  expect(observedCalls.at(-1)).toEqual({ sessionId, scope: `${scope}:w1216` })

  act(() => {
    paneWidth = 1020
    // The real shell publishes the pane width on the same resize.
    ;(container.firstElementChild as HTMLElement).style.setProperty(PANE_WIDTH_PROPERTY, '1020px')
    FakeResizeObserver.instance?.fire()
    vi.advanceTimersByTime(199)
  })
  expect(observedCalls.at(-1)?.scope).toBe(`${scope}:w1216`)
  act(() => { vi.advanceTimersByTime(1) })
  expect(observedCalls.at(-1)).toEqual({ sessionId, scope: `${scope}:w1024` })
  expect(observedCalls.every(call => call.sessionId === sessionId)).toBe(true)
  unmount()
})

it('keeps the main chat host uncapped at initialization and resize', () => {
  const source = chatPageSource()
  expect(source).toContain('widthBucket: scrollerWidthBucket, canMeasure, bindScroller, scroller: liveScroller } = useTranscriptWidth()')
  expect(source).toContain('onScrollerElement={bindScroller}')
  expect(source).toMatch(/heightScopeKey:.*\n\s+canMeasure,/)
  const shell = readFileSync(join(__dirname, '../pages/chat/TranscriptScrollShell.tsx'), 'utf8')
  expect(shell).toContain("bucketWidth(typeof window !== 'undefined' ? window.innerWidth : 944)")
  expect(shell).toContain('setWidthBucket(bucketWidth(scroller.clientWidth))')
})

function sharedScope(sessionId: string): string {
  const { unmount } = render(<VirtualTranscript items={[]} renderRow={() => null} sessionId={sessionId} />)
  const call = observedCalls.at(-1)!
  expect(call.sessionId).toBe(sessionId)
  unmount()
  return call.scope
}

// Actual ChatPane / SideChat / ChatEmbed input forms. The existing
// chatCoreTranscript.contract test also pins the callers' prefix wiring.
const HOSTS = ['ChatPage', 'VirtualTranscript', 'pane', 'side', 'embed'] as const
type Host = typeof HOSTS[number]

/** Shared scopes come from the real component; the main page's unchanged
 *  template is read from source to avoid mounting the whole dashboard. */
function productionScope(host: Host, slot: string, topDown = false): string {
  if (host !== 'ChatPage') {
    const sessionId = host === 'VirtualTranscript' ? slot : `${host}:${slot}${topDown ? ':topdown' : ''}`
    return sharedScope(sessionId)
  }
  const source = chatPageSource()
  const template = /heightScopeKey: `\$\{activeSlot \?\? '__no_slot__'\}([^`]*)`/.exec(source)
  expect(template, 'ChatPage heightScopeKey template').not.toBeNull()
  return slot + template![1]
    .replace("${topDown ? 'topdown:' : ''}", topDown ? 'topdown:' : '')
    .replace('${scrollerWidthBucket}', '1216')
}

function persistHeight(scope: string, height = 120): void {
  const cache = new HeightCache(scope)
  cache.set('row-a', height)
  cache.flush()
  expect(localStorage.getItem(`vc_heights_${scope}`)).not.toBeNull()
}

it('keeps bottom-layout scope keys byte-identical', () => {
  expect(productionScope('ChatPage', 'chat-1-1')).toBe('chat-1-1:tables1:w1216')
  expect(productionScope('VirtualTranscript', 'chat-1-1')).toBe('chat-1-1:tables1:w1216')
  expect(productionScope('pane', 'chat-1-1')).toBe('chat-1-1:tables1:pane:w1216')
  expect(productionScope('side', 'chat-1-1')).toBe('chat-1-1:tables1:side:w1216')
  expect(productionScope('embed', 'chat-1-1')).toBe('chat-1-1:tables1:embed:w1216')
})

it.each(HOSTS)('%s retains live raw-slot heights across startup GC', host => {
  const scope = productionScope(host, 'chat-1-1')
  persistHeight(scope)
  expect(gcOrphanedStorage(new Set(['chat-1-1']))).toBe(0)
  expect(new HeightCache(scope).peek('row-a')).toBe(120)
})

it.each(HOSTS)('%s sweeps only orphaned raw-slot heights', host => {
  const scope = productionScope(host, 'chat-1-1')
  const sibling = productionScope(host, 'chat-1-10')
  persistHeight(scope)
  persistHeight(sibling)
  expect(gcOrphanedStorage(new Set(['chat-1-10']))).toBe(1)
  expect(localStorage.getItem(`vc_heights_${scope}`)).toBeNull()
  expect(new HeightCache(sibling).peek('row-a')).toBe(120)
})

it('partitions main, pane, side and embed heights for the same raw slot', () => {
  const scopes = (['ChatPage', 'pane', 'side', 'embed'] as const).map(host => productionScope(host, 'chat-1-1'))
  expect(new Set(scopes).size).toBe(4)
  scopes.forEach((scope, i) => persistHeight(scope, 100 + i))
  expect(gcOrphanedStorage(new Set(['chat-1-1']))).toBe(0)
  scopes.forEach((scope, i) => expect(new HeightCache(scope).peek('row-a')).toBe(100 + i))
  expect(gcOrphanedStorage(new Set())).toBe(4)
  scopes.forEach(scope => expect(localStorage.getItem(`vc_heights_${scope}`)).toBeNull())
})

it('retains top-down height scopes with the raw slot and removes them with the slot', () => {
  const scopes = [
    productionScope('ChatPage', 'chat-1-1', true),
    productionScope('pane', 'chat-1-1', true),
    productionScope('side', 'chat-1-1', true),
    productionScope('embed', 'chat-1-1', true),
  ]
  expect(scopes).toEqual([
    'chat-1-1:tables1:topdown:w1216',
    'chat-1-1:tables1:pane:topdown:w1216',
    'chat-1-1:tables1:side:topdown:w1216',
    'chat-1-1:tables1:embed:topdown:w1216',
  ])
  scopes.forEach((scope, index) => persistHeight(scope, 200 + index))
  expect(gcOrphanedStorage(new Set(['chat-1-1']))).toBe(0)
  scopes.forEach((scope, index) => expect(new HeightCache(scope).peek('row-a')).toBe(200 + index))
  expect(gcOrphanedStorage(new Set())).toBe(scopes.length)
  scopes.forEach(scope => expect(localStorage.getItem(`vc_heights_${scope}`)).toBeNull())
})

it.each(['custom:chat-1-1', 'pane:', 'pane:custom:chat-1-1', 'chat-1-1:pane', 'pane'])('keeps unrelated or incomplete caller ID %s opaque', sessionId => {
  expect(sharedScope(sessionId)).toBe(`${sessionId}:tables1:w1216`)
})

it.each(['pane', 'side', 'embed'])('separates the %s host from an opaque caller with the reversed ID', host => {
  const hosted = sharedScope(`${host}:chat-1-1`)
  const opaque = sharedScope(`chat-1-1:${host}`)
  expect(hosted).not.toBe(opaque)
  persistHeight(hosted, 120)
  persistHeight(opaque, 360)
  expect(new HeightCache(hosted).peek('row-a')).toBe(120)
  expect(new HeightCache(opaque).peek('row-a')).toBe(360)
})
