import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'
import { usePinnedPrompt } from '../pages/chat/usePinnedPrompt'
import { PROMPT_ABOVE_IDX } from '../utils/pinnedPrompt'

/**
 * The banner's answer when the prompt is older than every loaded row (handoff
 * f2a4a78d). A long session's first page can hold no prompt at all, so the
 * hook takes the prompt the page read carried (`promptAboveRef`) instead of
 * showing nothing until older pages load.
 */

const rect = (top: number, height: number): DOMRect => ({
  top, bottom: top + height, left: 0, right: 0, width: 0, height, x: 0, y: top, toJSON: () => ({}),
}) as DOMRect

function setRect(el: HTMLElement, top: number, height: number) {
  Object.defineProperty(el, 'getBoundingClientRect', { configurable: true, value: () => rect(top, height) })
}

const message = (role: string, content: string, ts: string, meta?: Record<string, unknown>): ChatMessage => ({ role, content, cls: '', ts, ...(meta ? { meta } : {}) })
const single = (idx: number, role: string, content: string): DisplayItem => ({
  kind: 'single', idx, msg: message(role, content, `2026-11-20T09:00:0${idx}.000Z`),
})

/** Five rows; the fold is at y=100, so rows 0-2 are above it and row 3 is the hand-off. */
function mountGeometry(tops: number[]) {
  const scroller = document.createElement('div')
  const fold = document.createElement('div')
  const card = document.createElement('div')
  scroller.append(fold, card)
  const rows = tops.map((top, index) => {
    const row = document.createElement('div')
    row.dataset.displayIndex = String(index)
    scroller.append(row)
    setRect(row, top, 40)
    return row
  })
  document.body.append(scroller)
  setRect(scroller, 0, 400)
  setRect(fold, 100, 0)
  setRect(card, 104, 60)
  return { scroller, fold, card, rows }
}

function renderPin() {
  const scrollerRef = { current: null as HTMLDivElement | null }
  const hook = renderHook(() => usePinnedPrompt({ scrollerRef, requiresMountedHandoff: true }))
  return { ...hook, scrollerRef }
}

function wire(h: ReturnType<typeof renderPin>, g: ReturnType<typeof mountGeometry>, items: DisplayItem[], above: ChatMessage | null) {
  act(() => {
    h.scrollerRef.current = g.scroller as HTMLDivElement
    h.result.current.pinFoldRef.current = g.fold as HTMLDivElement
    h.result.current.pinCardRef.current = g.card as HTMLDivElement
    h.result.current.displayItemsRef.current = items
    h.result.current.promptAboveRef.current = above
    h.result.current.onPinCollapsedHeight(60)
    h.result.current.updatePinnedPrompt()
  })
}

// The newest page of a babysit loop: replies and tools, the typed prompt behind it.
const NO_PROMPT_PAGE: DisplayItem[] = [
  single(0, 'assistant', 'step 1'),
  single(1, 'tool', 'ran tests'),
  single(2, 'assistant', 'step 2'),
  single(3, 'assistant', 'step 3'),
  single(4, 'assistant', 'step 4'),
]
const ABOVE = message('user', 'Refactor the parser module', '2026-11-20T08:59:00.000Z', { mid: 'm-above' })
const TOPS = [0, 50, 90, 160, 300]

let originalRaf: typeof requestAnimationFrame
beforeEach(() => {
  originalRaf = globalThis.requestAnimationFrame
  globalThis.requestAnimationFrame = (() => 0) as unknown as typeof requestAnimationFrame
  Object.defineProperty(window, 'matchMedia', {
    writable: true, configurable: true,
    value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
  })
})
afterEach(() => {
  globalThis.requestAnimationFrame = originalRaf
  document.body.replaceChildren()
})

describe('usePinnedPrompt: the prompt above the loaded rows', () => {
  it('shows nothing when the page holds no prompt and none is known above it', () => {
    const h = renderPin()
    wire(h, mountGeometry(TOPS), NO_PROMPT_PAGE, null)
    expect(h.result.current.pinned).toBeNull()
  })

  it('pins the prompt the page read carried when no loaded prompt is above the fold', () => {
    const h = renderPin()
    wire(h, mountGeometry(TOPS), NO_PROMPT_PAGE, ABOVE)
    expect(h.result.current.pinned).toMatchObject({
      idx: PROMPT_ABOVE_IDX,
      ts: ABOVE.ts,
      text: 'Refactor the parser module',
      push: 0,
    })
  })

  it('keeps a loaded prompt above the fold ahead of the one above the page', () => {
    const h = renderPin()
    const items = [single(0, 'assistant', 'step 1'), single(1, 'user', 'loaded ask'), ...NO_PROMPT_PAGE.slice(2)]
    wire(h, mountGeometry(TOPS), items, ABOVE)
    expect(h.result.current.pinned).toMatchObject({ idx: 1, text: 'loaded ask' })
  })

  it('lets the first loaded prompt push the banner out as it reaches the fold', () => {
    const h = renderPin()
    const items = [...NO_PROMPT_PAGE.slice(0, 3), single(3, 'user', 'newer ask'), single(4, 'assistant', 'reply')]
    // The newer prompt's top sits just below the card, so it pushes the card up.
    wire(h, mountGeometry([0, 50, 90, 130, 300]), items, ABOVE)
    expect(h.result.current.pinned?.idx).toBe(PROMPT_ABOVE_IDX)
    expect(h.result.current.pinned?.push).toBeGreaterThan(0)
  })

  it('never pins a steer the person took back or a sub-agent completion', () => {
    const h = renderPin()
    const retracted = message('user', 'take this back', ABOVE.ts, { steerState: 'retracted' })
    wire(h, mountGeometry(TOPS), NO_PROMPT_PAGE, retracted)
    expect(h.result.current.pinned).toBeNull()
  })
})
