// Feature: chat-virtualizer — a session ENTERED while its scroller has no box
// (a Remote Crew pane warming behind another tab: the pane's <iframe> is
// display:none, so every element inside it lays out at zero height) is placed
// once the box first gets a height.
//
// The slot-entry placement (restore the saved anchor, else pin to the bottom)
// runs once per entry. Run against a zero-height box it writes nothing that
// survives: a restore clamps to 0, a bottom pin targets 0. The re-placement
// for a collapsed box was wired only to `visibilitychange`, but a display:none
// iframe never fires one -- its document stays `visible` because the TOP
// window is visible. So the pane opened at the top of the transcript, both for
// a saved reading position and for a session with none.
//
// The browser's only signal is the scroller's own box resizing, so these tests
// grow the box and fire the ResizeObserver for the scroller, and fire no
// visibilitychange at all.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { type RefObject } from 'react'

import { useVirtualChat, type UseVirtualChatOptions } from '../hooks/virtualizer/useVirtualChat'
import { HEIGHT_SCHEMA_VERSION, SCHEMA_VERSION_KEY } from '../hooks/virtualizer/HeightCache'
import { loadScrollAnchor, saveScrollAnchor } from '../hooks/virtualizer/ScrollAnchorCache'
import { __resetRailWidth } from '../hooks/useRailWidth'
import { ANCHOR_SAVE_DEBOUNCE_MS } from '../hooks/virtualizer/readingPosition'
import { ENTRY_FILL_MAX_MS } from '../hooks/virtualizer/windowRange'

interface Geom { scrollTop: number; scrollHeight: number; clientHeight: number }

function makeScroller(initial: Geom) {
  const el = document.createElement('div')
  const state: Geom = { ...initial }
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get: () => state.scrollTop,
    // A real engine clamps to the live maximum: in a collapsed box that is 0.
    set: (v: number) => { state.scrollTop = Math.max(0, Math.min(v, state.scrollHeight - state.clientHeight)) },
  })
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => state.scrollHeight })
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => state.clientHeight })
  ;(el as unknown as { scrollTo: (o: { top: number }) => void }).scrollTo = (o) => { el.scrollTop = o.top }
  return { el, state }
}

interface Item { id: string }
const getKey = (it: Item) => it.id
const mkItems = (n: number): Item[] => Array.from({ length: n }, (_, i) => ({ id: `m${i}` }))

function seedHeights(sessionId: string, n: number, h: number) {
  const blob: Record<string, number | string> = { [SCHEMA_VERSION_KEY]: HEIGHT_SCHEMA_VERSION }
  for (let i = 0; i < n; i++) blob[`m${i}`] = h
  localStorage.setItem(`vc_heights_${sessionId}`, JSON.stringify(blob))
}

describe('useVirtualChat: entry into a collapsed (display:none pane) scroller', () => {
  let origRaf: typeof requestAnimationFrame
  let origRO: typeof ResizeObserver | undefined
  let fire: ((entries: { target: Element }[]) => void) | undefined

  beforeEach(() => {
    localStorage.clear()
    __resetRailWidth()
    origRaf = globalThis.requestAnimationFrame
    globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => { cb(0); return 0 }) as typeof requestAnimationFrame
    origRO = globalThis.ResizeObserver
    globalThis.ResizeObserver = class {
      constructor(cb: ResizeObserverCallback) {
        fire = (entries) => cb(entries as unknown as ResizeObserverEntry[], this as unknown as ResizeObserver)
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver
    Object.defineProperty(document, 'hidden', { value: false, configurable: true })
  })
  afterEach(() => {
    vi.useRealTimers()
    __resetRailWidth()
    globalThis.requestAnimationFrame = origRaf
    if (origRO) globalThis.ResizeObserver = origRO
    fire = undefined
  })

  function mountCollapsed(sessionId: string, n: number) {
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 0, clientHeight: 0 })
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    const view = renderHook(
      (props: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(props),
      { initialProps: { items: mkItems(n), sessionId, getKey, externalScrollerRef: ref } },
    )
    return { el, state, view, ref }
  }

  /** The pane is shown: the box gets its real height and the ResizeObserver
   *  reports the scroller. No visibilitychange -- an iframe never gets one. */
  function reveal(el: HTMLElement, state: Geom, scrollHeight: number) {
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = scrollHeight
      fire?.([{ target: el }])
    })
  }

  /** The pane is hidden behind another tab: display:none collapses the box and
   *  the engine clamps scrollTop to 0, with the scroll event that clamp fires. */
  function collapse(el: HTMLElement, state: Geom) {
    act(() => {
      state.clientHeight = 0
      state.scrollHeight = 0
      state.scrollTop = 0
      el.dispatchEvent(new Event('scroll'))
      fire?.([{ target: el }])
    })
  }

  /** The pane is shown again, as Electron did it: the document comes back
   *  shorter, the scroller lands at its end, and that scroll fires BEFORE the
   *  ResizeObserver reports the box. */
  function revealClamped(el: HTMLElement, state: Geom, scrollHeight: number) {
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = scrollHeight
      state.scrollTop = scrollHeight - 400
      el.dispatchEvent(new Event('scroll'))
    })
    act(() => { fire?.([{ target: el }]) })
  }

  function mountVisible(sessionId: string, n: number) {
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: n * 100, clientHeight: 400 })
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    // `restoreGate` of every render, so a gate raised and dropped within one act still shows.
    const gates: boolean[] = []
    const view = renderHook(
      (props: UseVirtualChatOptions<Item>) => {
        const chat = useVirtualChat<Item>(props)
        gates.push(chat.restoreGate)
        return chat
      },
      { initialProps: { items: mkItems(n), sessionId, getKey, externalScrollerRef: ref } },
    )
    return { el, state, view, gates, ref }
  }

  it('keeps the saved reading position when a pending save fires after the pane is hidden', () => {
    // Fake only the timer the debounced save uses: the rAF stub above stays
    // synchronous, and the save's intent window reads the real clock.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    seedHeights('sess-pane-keep', 50, 100)
    saveScrollAnchor('sess-pane-keep', { key: 'm20', top: -30 })
    const { el, state } = mountVisible('sess-pane-keep', 50)
    expect(state.scrollTop).toBe(2030)
    // The reader nudges the transcript by hand, which arms the debounced save...
    act(() => {
      el.dispatchEvent(new Event('wheel'))
      el.scrollTop = 2000
      el.dispatchEvent(new Event('scroll'))
    })
    // ...and switches to another tab before it fires: the box collapses, so
    // the save reads a zero-height box, which looks like "at the bottom".
    collapse(el, state)
    act(() => { vi.advanceTimersByTime(ANCHOR_SAVE_DEBOUNCE_MS + 1) })
    expect(loadScrollAnchor('sess-pane-keep')).not.toBeNull()
  })

  it('returns a reader scrolled up to their row when the pane is hidden and shown again', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    // The reader's row is saved (jsdom has no rects to capture one from).
    seedHeights('sess-pane-back', 50, 100)
    saveScrollAnchor('sess-pane-back', { key: 'm20', top: -30 })
    const { el, state, view, gates } = mountVisible('sess-pane-back', 50)
    expect(state.scrollTop).toBe(2030)
    collapse(el, state)
    const shownAt = gates.length
    revealClamped(el, state, 3000)
    // The rows are already mounted: no skeleton over them while the row lands.
    expect(gates.slice(shownAt)).not.toContain(true)
    act(() => { vi.advanceTimersByTime(1000) })
    expect(gates.slice(shownAt)).not.toContain(true)
    expect(view.result.current.restoreGate).toBe(false)
    expect(state.scrollTop).toBe(2030)
    expect(view.result.current.getFollow()).toBe(false)
  })

  it('returns a reader to the row they jumped to when the pane is hidden and shown again', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    // Row A is the one the reader scrolled to by hand earlier, so it is stored.
    seedHeights('sess-pane-jump', 50, 100)
    saveScrollAnchor('sess-pane-jump', { key: 'm20', top: -30 })
    const { el, state, view, gates } = mountVisible('sess-pane-jump', 50)
    expect(state.scrollTop).toBe(2030)
    // Mounted rows with rects from the live scrollTop, so a settle can read
    // which row is on screen (jsdom lays nothing out).
    for (let i = 8; i <= 24; i++) {
      const node = document.createElement('div')
      Object.defineProperty(node, 'offsetHeight', { configurable: true, get: () => 100 })
      node.getBoundingClientRect = () =>
        ({ top: i * 100 - state.scrollTop, bottom: i * 100 - state.scrollTop + 100, height: 100 } as DOMRect)
      act(() => { view.result.current.measureRef(i)(node) })
    }
    // A jump to row B (a search hit, a jump-to-turn control): a scroller write
    // with no wheel, touch, key or scrollbar input before it.
    act(() => {
      el.scrollTop = 1000
      el.dispatchEvent(new Event('scroll'))
    })
    act(() => { vi.advanceTimersByTime(ANCHOR_SAVE_DEBOUNCE_MS + 1) })
    // The intent gate did not persist B: the stored row is still A.
    expect(loadScrollAnchor('sess-pane-jump')).toEqual({ key: 'm20', top: -30 })
    collapse(el, state)
    const writes: number[] = []
    const setTop = Object.getOwnPropertyDescriptor(el, 'scrollTop')!.set!
    Object.defineProperty(el, 'scrollTop', {
      configurable: true,
      get: () => state.scrollTop,
      set: (v: number) => { writes.push(v); setTop(v) },
    })
    const shownAt = gates.length
    revealClamped(el, state, 3000)
    act(() => { vi.advanceTimersByTime(1000) })
    // Back on B, not on the stored A.
    expect(state.scrollTop).toBe(1000)
    expect(writes).not.toContain(2030)
    expect(gates.slice(shownAt)).not.toContain(true)
    expect(view.result.current.restoreGate).toBe(false)
    expect(view.result.current.getFollow()).toBe(false)
  })

  it('returns a reader to their row when their offset still fits the shorter reshown document', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    seedHeights('sess-pane-fits', 50, 100)
    saveScrollAnchor('sess-pane-fits', { key: 'm20', top: -30 })
    const { el, state, view, gates } = mountVisible('sess-pane-fits', 50)
    expect(state.scrollTop).toBe(2030)
    collapse(el, state)
    // Log the hook's writes from here on: in Electron the surviving offset shows
    // another row (rows above re-laid out from estimates), so only a write puts
    // the reader back, even when it lands on the same number.
    const writes: number[] = []
    const setTop = Object.getOwnPropertyDescriptor(el, 'scrollTop')!.set!
    Object.defineProperty(el, 'scrollTop', {
      configurable: true,
      get: () => state.scrollTop,
      set: (v: number) => { writes.push(v); setTop(v) },
    })
    const shownAt = gates.length
    // Shown again shorter, but the old offset fits, so nothing clamps it to the end.
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = 4000
      state.scrollTop = 2030
      el.dispatchEvent(new Event('scroll'))
    })
    act(() => { fire?.([{ target: el }]) })
    act(() => { vi.advanceTimersByTime(1000) })
    // The restore re-placed the reader at their row's offset against the reshown heights.
    expect(writes).toContain(2030)
    expect(state.scrollTop).toBe(2030)
    expect(gates.slice(shownAt)).not.toContain(true)
    expect(view.result.current.restoreGate).toBe(false)
    expect(view.result.current.getFollow()).toBe(false)
  })

  it('keeps a reader at the newest message when the pane is hidden and shown again', () => {
    seedHeights('sess-pane-tail', 50, 100)
    const { el, state, view } = mountVisible('sess-pane-tail', 50)
    expect(state.scrollTop).toBe(4600)
    // A stale row stored for the session: only follow keeps it unused.
    saveScrollAnchor('sess-pane-tail', { key: 'm20', top: -30 })
    collapse(el, state)
    revealClamped(el, state, 5000)
    expect(state.scrollTop).toBe(4600)
    expect(view.result.current.getFollow()).toBe(true)
  })

  it('keeps a reader at the newest message when the hidden pane fires no scroll event either way', () => {
    // Chromium hides a display:none box (the local pane behind a remote Crew
    // tab) without a scroll event, and shows it again without one. Before the
    // fix nothing re-placed a follower then: the chat opened far above the
    // newest message, with follow released.
    seedHeights('sess-pane-quiet', 50, 100)
    const { el, state, view } = mountVisible('sess-pane-quiet', 50)
    expect(state.scrollTop).toBe(4600)
    act(() => {
      state.clientHeight = 0
      state.scrollHeight = 0
      state.scrollTop = 0
      fire?.([{ target: el }])
    })
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = 5000
      fire?.([{ target: el }])
    })
    expect(state.scrollTop).toBe(4600)
    expect(view.result.current.getFollow()).toBe(true)
  })

  it('leaves a reader who scrolls up right after the pane comes back where they scrolled', () => {
    seedHeights('sess-pane-upnow', 50, 100)
    const { el, state, view } = mountVisible('sess-pane-upnow', 50)
    // In the document, as a real pane is: the next-frame pin skips a detached scroller.
    document.body.appendChild(el)
    expect(state.scrollTop).toBe(4600)
    act(() => {
      state.clientHeight = 0
      state.scrollHeight = 0
      state.scrollTop = 0
      fire?.([{ target: el }])
    })
    // Hold frames, so the reader can scroll between the regrow's pin and the
    // pin it repeats on the next frame.
    const frames: FrameRequestCallback[] = []
    globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => { frames.push(cb); return frames.length }) as typeof requestAnimationFrame
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = 5000
      fire?.([{ target: el }])
    })
    expect(state.scrollTop).toBe(4600)
    act(() => {
      el.dispatchEvent(new WheelEvent('wheel', { deltaY: -400 }))
      el.scrollTop = 3000
      el.dispatchEvent(new Event('scroll'))
    })
    act(() => { while (frames.length) frames.shift()!(0) })
    expect(state.scrollTop).toBe(3000)
    expect(view.result.current.getFollow()).toBe(false)
    el.remove()
  })

  /** A follower's pane hidden with the engine's clamp event, then shown at its
   *  old offset with none: follow's own records still hold the hidden box's 0. */
  function hideAndShowQuietly(sessionId: string, options: Partial<UseVirtualChatOptions<Item>> = {}) {
    seedHeights(sessionId, 50, 100)
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 5000, clientHeight: 400 })
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    const view = renderHook((props: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(props), {
      initialProps: { items: mkItems(50), sessionId, getKey, externalScrollerRef: ref, runActive: false, ...options },
    })
    expect(state.scrollTop).toBe(4600)
    collapse(el, state)
    const show = () => { state.clientHeight = 400; state.scrollHeight = 5000; state.scrollTop = 4600 }
    return { el, state, view, show }
  }
  const wheelUpTo = (el: HTMLElement, top: number) => {
    el.dispatchEvent(new WheelEvent('wheel', { deltaY: top - el.scrollTop }))
    el.scrollTop = top
    el.dispatchEvent(new Event('scroll'))
  }

  it('lets go of a reader who scrolls up after the pane came back', () => {
    const { el, state, view, show } = hideAndShowQuietly('sess-pane-later')
    act(() => { show(); fire?.([{ target: el }]) })
    expect(view.result.current.getFollow()).toBe(true)
    act(() => { wheelUpTo(el, 4300) })
    expect(view.result.current.getFollow()).toBe(false)
    expect(state.scrollTop).toBe(4300)
  })

  it('lets go of a reader who is already scrolling up as the pane comes back', () => {
    const { el, state, view, show } = hideAndShowQuietly('sess-pane-already')
    act(() => {
      show()
      // The wheel holds the regrow's own pin; the scroll it causes comes after.
      el.dispatchEvent(new WheelEvent('wheel', { deltaY: -300 }))
      fire?.([{ target: el }])
    })
    act(() => { wheelUpTo(el, 4300) })
    expect(view.result.current.getFollow()).toBe(false)
    expect(state.scrollTop).toBe(4300)
  })

  it('keeps a follower at the newest message when a row above is measured before the observer sees the shown pane', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
    const { el, state, view, show } = hideAndShowQuietly('sess-pane-measured', { eagerFirstMeasure: true })
    act(() => { vi.advanceTimersByTime(ENTRY_FILL_MAX_MS + 1) })
    const node = document.createElement('div')
    Object.defineProperty(node, 'offsetHeight', { configurable: true, get: () => 250 })
    act(() => {
      show()
      state.scrollHeight = 5150
      view.result.current.measureRef(40)(node)
      vi.advanceTimersByTime(120)
    })
    expect(view.result.current.getFollow()).toBe(true)
    act(() => { fire?.([{ target: el }]) })
    expect(state.scrollTop).toBe(4750)
  })

  /** A pane whose width scope can change, which attaches the observer again. */
  function mountScoped(sessionId: string) {
    // The clock too: how long a wheel counts as the reader's own is a time.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
    seedHeights(sessionId, 50, 100)
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 5000, clientHeight: 400 })
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    const props = (over: Partial<UseVirtualChatOptions<Item>>) => ({
      items: mkItems(50), sessionId, getKey, externalScrollerRef: ref, runActive: false, heightScopeKey: sessionId, ...over,
    })
    const view = renderHook((p: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(p), { initialProps: props({}) })
    /** Render *over* in the commit that *change*s the pane; the observer that was
     *  there is gone afterwards. */
    const reattach = (change: () => void, over: Partial<UseVirtualChatOptions<Item>>) => {
      const before = fire
      act(() => { change(); view.rerender(props(over)) })
      expect(fire).not.toBe(before)
    }
    return { el, state, view, props, reattach }
  }

  it('keeps a follower at the newest message when the observer is attached again before it saw the pane hide', () => {
    const { el, state, view, props, reattach } = mountScoped('sess-pane-again')
    expect(state.scrollTop).toBe(4600)
    // One commit hides the pane and moves the width scope: the observer that
    // would have reported the hide is replaced, and a box with no size gives the
    // new one no first delivery.
    reattach(() => {
      state.clientHeight = 0
      state.scrollHeight = 0
      state.scrollTop = 0
    }, { heightScopeKey: 'sess-pane-again:w0' })
    // Rows arrive meanwhile, so follow writes to the hidden box.
    act(() => { view.rerender(props({ heightScopeKey: 'sess-pane-again:w0', items: mkItems(70) })) })
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = 7000
      state.scrollTop = 4600
      fire?.([{ target: el }])
    })
    expect(view.result.current.getFollow()).toBe(true)
    expect(state.scrollTop).toBe(6600)
  })

  it('returns a reader to their row when the observer is attached again in the commit that shows the pane', () => {
    saveScrollAnchor('sess-pane-shown', { key: 'm20', top: -30 })
    const { el, state, view, reattach } = mountScoped('sess-pane-shown')
    seedHeights('sess-pane-shown:w1', 50, 100)
    expect(state.scrollTop).toBe(2030)
    collapse(el, state)
    // Laid out again from estimates, the document no longer holds their offset.
    reattach(() => {
      state.clientHeight = 400
      state.scrollHeight = 5000
      state.scrollTop = 1200
    }, { heightScopeKey: 'sess-pane-shown:w1' })
    act(() => { fire?.([{ target: el }]) })
    act(() => { vi.advanceTimersByTime(1000) })
    expect(state.scrollTop).toBe(2030)
    expect(view.result.current.getFollow()).toBe(false)
  })

  it('lets go of a reader whose wheel moved the pane before a row was appended to it', () => {
    const { el, state, view, props } = mountScoped('sess-pane-wheel')
    const hide = () => { state.clientHeight = 0; state.scrollHeight = 0; state.scrollTop = 0; fire?.([{ target: el }]) }
    act(hide)
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = 5000
      state.scrollTop = 4600
      // The wheel has moved the box; its scroll event comes with the next frame.
      el.dispatchEvent(new WheelEvent('wheel', { deltaY: -300 }))
      state.scrollTop = 4300
      state.scrollHeight = 5100
      view.rerender(props({ items: mkItems(51) }))
    })
    act(() => {
      el.dispatchEvent(new Event('scroll'))
      fire?.([{ target: el }])
    })
    expect(view.result.current.getFollow()).toBe(false)
    expect(state.scrollTop).toBe(4300)
  })

  it('lets go of a reader who goes to the end and up again after their pane was hidden and shown', () => {
    saveScrollAnchor('sess-pane-later', { key: 'm20', top: -30 })
    const { el, state, view, props } = mountScoped('sess-pane-later')
    expect(state.scrollTop).toBe(2030)
    collapse(el, state)
    revealClamped(el, state, 5000)
    act(() => { vi.advanceTimersByTime(1000) })
    expect(state.scrollTop).toBe(2030)
    const scrollTo = (top: number) => act(() => {
      el.dispatchEvent(new WheelEvent('wheel', { deltaY: top - state.scrollTop }))
      state.scrollTop = top
      el.dispatchEvent(new Event('scroll'))
      vi.advanceTimersByTime(1000)
    })
    scrollTo(4600)
    expect(view.result.current.getFollow()).toBe(true)
    // One scroll event for the whole way up, as a busy page merges them.
    act(() => {
      el.dispatchEvent(new WheelEvent('wheel', { deltaY: -300 }))
      state.scrollTop = 4300
      el.dispatchEvent(new Event('scroll'))
    })
    expect(view.result.current.getFollow()).toBe(false)
    act(() => {
      state.scrollHeight = 5100
      view.rerender(props({ items: mkItems(51) }))
      fire?.([{ target: el }])
      vi.advanceTimersByTime(1000)
    })
    expect(state.scrollTop).toBe(4300)
  })

  it('lets go of a reader in the chat that was opened while the pane was hidden', () => {
    const { el, state, view, props } = mountScoped('sess-pane-old')
    collapse(el, state)
    seedHeights('sess-pane-new', 50, 100)
    act(() => { view.rerender(props({ sessionId: 'sess-pane-new', heightScopeKey: 'sess-pane-new' })) })
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = 5000
      fire?.([{ target: el }])
      vi.advanceTimersByTime(1000)
    })
    expect(state.scrollTop).toBe(4600)
    act(() => {
      el.dispatchEvent(new WheelEvent('wheel', { deltaY: -300 }))
      state.scrollTop = 4300
      el.dispatchEvent(new Event('scroll'))
    })
    expect(view.result.current.getFollow()).toBe(false)
  })

  it('lets go of a reader whose scroll event comes before the observer sees the shown pane', () => {
    const { el, state, view, props } = mountScoped('sess-pane-first')
    act(() => { state.clientHeight = 0; state.scrollHeight = 0; state.scrollTop = 0; fire?.([{ target: el }]) })
    // Rows arrived meanwhile, so follow's last write went to the hidden box.
    act(() => { view.rerender(props({ items: mkItems(70) })) })
    act(() => {
      state.clientHeight = 400
      state.scrollHeight = 7000
      state.scrollTop = 4600
      wheelUpTo(el, 4300)
      fire?.([{ target: el }])
    })
    expect(view.result.current.getFollow()).toBe(false)
    expect(state.scrollTop).toBe(4300)
  })

  it('keeps the skeleton up when the pane is hidden and shown while an entry restore waits for its row', () => {
    // The hold reads performance.now(): fake it with the timers so
    // RESTORE_HYDRATE_WAIT_MS cannot run out between the steps below.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
    seedHeights('sess-pane-hold', 50, 100)
    // The saved row comes with a later hydration chunk: only the first 20 rows
    // are on hand, so the entry restore holds the position.
    saveScrollAnchor('sess-pane-hold', { key: 'm40', top: -30 })
    const { el, state, view, gates, ref } = mountVisible('sess-pane-hold', 20)
    expect(view.result.current.restoreGate).toBe(true)
    collapse(el, state)
    const shownAt = gates.length
    revealClamped(el, state, 2000)
    act(() => { vi.advanceTimersByTime(500) })
    // The entry still owns the position: the partly loaded, unplaced
    // transcript stays behind the skeleton while its row is missing.
    expect(gates.length).toBeGreaterThan(shownAt)
    expect(gates.slice(shownAt)).not.toContain(false)
    // The rest of the transcript arrives, with the saved row in it.
    act(() => {
      state.scrollHeight = 5000
      view.rerender({ items: mkItems(50), sessionId: 'sess-pane-hold', getKey, externalScrollerRef: ref })
    })
    act(() => { vi.advanceTimersByTime(1000) })
    // Row 40 starts at 4000px; it sat 30px above the viewport top.
    expect(state.scrollTop).toBe(4030)
    expect(view.result.current.restoreGate).toBe(false)
    expect(view.result.current.getFollow()).toBe(false)
  })

  it('lands a session with no saved position at the newest message', () => {
    const { el, state, view } = mountCollapsed('sess-pane-fresh', 50)
    expect(state.scrollTop).toBe(0)
    reveal(el, state, 5000)
    expect(state.scrollTop).toBe(4600)
    expect(view.result.current.getFollow()).toBe(true)
  })

  it('lands at the newest message when the transcript arrives while the box is collapsed', () => {
    const { el, state, view, ref } = mountCollapsed('sess-pane-late', 0)
    act(() => {
      view.rerender({ items: mkItems(50), sessionId: 'sess-pane-late', getKey, externalScrollerRef: ref })
    })
    expect(state.scrollTop).toBe(0)
    reveal(el, state, 5000)
    expect(state.scrollTop).toBe(4600)
    expect(view.result.current.getFollow()).toBe(true)
  })

  it('restores the saved reading position when the scroller mounts after a switch made without one', () => {
    // Split View: another session with a saved position becomes the active one
    // while the chat's own scroller is not mounted, then the scroller mounts.
    seedHeights('sess-split-saved', 50, 100)
    saveScrollAnchor('sess-split-saved', { key: 'm20', top: -30 })
    const first = makeScroller({ scrollTop: 0, scrollHeight: 5000, clientHeight: 400 })
    const ref: RefObject<HTMLDivElement | null> = { current: first.el }
    const view = renderHook(
      (props: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(props),
      { initialProps: { items: mkItems(50), sessionId: 'sess-split-first', getKey, externalScrollerRef: ref } },
    )
    act(() => {
      ref.current = null
      view.rerender({ items: mkItems(50), sessionId: 'sess-split-first', getKey, externalScrollerRef: ref })
    })
    act(() => {
      view.rerender({ items: mkItems(50), sessionId: 'sess-split-saved', getKey, externalScrollerRef: ref })
    })
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 5000, clientHeight: 400 })
    act(() => {
      ref.current = el
      view.rerender({ items: mkItems(50), sessionId: 'sess-split-saved', getKey, externalScrollerRef: ref })
    })
    // Row 20 starts at 2000px; it sat 30px above the viewport top.
    expect(state.scrollTop).toBe(2030)
    expect(view.result.current.getFollow()).toBe(false)
  })

  it('lands at the newest message when the scroller mounts after a switch made without one', () => {
    // Split View: the chat's own scroller is not mounted while another
    // session becomes the active one, then comes back when Split View closes.
    const first = makeScroller({ scrollTop: 0, scrollHeight: 5000, clientHeight: 400 })
    const ref: RefObject<HTMLDivElement | null> = { current: first.el }
    const view = renderHook(
      (props: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(props),
      { initialProps: { items: mkItems(50), sessionId: 'sess-split-a', getKey, externalScrollerRef: ref } },
    )
    expect(first.state.scrollTop).toBe(4600)
    act(() => {
      ref.current = null
      view.rerender({ items: mkItems(50), sessionId: 'sess-split-a', getKey, externalScrollerRef: ref })
    })
    act(() => {
      view.rerender({ items: mkItems(50), sessionId: 'sess-split-b', getKey, externalScrollerRef: ref })
    })
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 5000, clientHeight: 400 })
    act(() => {
      ref.current = el
      view.rerender({ items: mkItems(50), sessionId: 'sess-split-b', getKey, externalScrollerRef: ref })
    })
    expect(state.scrollTop).toBe(4600)
    expect(view.result.current.getFollow()).toBe(true)
  })

  /** The chat's own scroller goes away (Split View opens, or a cleared chat
   *  shows the welcome screen) and a new one mounts later for the same
   *  session, at its top. `close` takes the rows the chat goes through while
   *  no scroller is mounted; the new scroller shows the last of them. */
  function unmountScroller(sessionId: string, items: Item[]) {
    const first = makeScroller({ scrollTop: 0, scrollHeight: items.length * 100, clientHeight: 400 })
    const ref: RefObject<HTMLDivElement | null> = { current: first.el }
    const props = (list: Item[]) => ({ items: list, sessionId, getKey, externalScrollerRef: ref })
    const view = renderHook(
      (p: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(p),
      { initialProps: props(items) },
    )
    const before = first.state.scrollTop
    act(() => {
      ref.current = null
      view.rerender(props(items))
    })
    const close = (...lists: Item[][]) => {
      for (const list of lists) act(() => { view.rerender(props(list)) })
      const shown = lists.length ? lists[lists.length - 1] : items
      const next = makeScroller({ scrollTop: 0, scrollHeight: shown.length * 100, clientHeight: 400 })
      act(() => {
        ref.current = next.el
        view.rerender(props(shown))
      })
      return next.state
    }
    return { before, view, close }
  }

  it('lands at the newest message when Split View closes back onto the same chat', () => {
    const split = unmountScroller('sess-split-same', mkItems(50))
    expect(split.before).toBe(4600)
    // A row stored for the session while the reader followed: only follow keeps it unused.
    saveScrollAnchor('sess-split-same', { key: 'm20', top: -30 })
    const after = split.close()
    expect(after.scrollTop).toBe(4600)
    expect(split.view.result.current.getFollow()).toBe(true)
  })

  it('lands at the newest message when the chat grew while Split View was open', () => {
    const split = unmountScroller('sess-split-grow', mkItems(50))
    const after = split.close(mkItems(60))
    expect(after.scrollTop).toBe(5600)
    const rows = split.view.result.current.virtualItems
    expect(rows[rows.length - 1].index).toBe(59)
  })

  it('returns a reader to their saved row when Split View closes back onto the same chat', () => {
    seedHeights('sess-split-read', 50, 100)
    saveScrollAnchor('sess-split-read', { key: 'm20', top: -30 })
    const split = unmountScroller('sess-split-read', mkItems(50))
    // Row 20 starts at 2000px; it sat 30px above the viewport top.
    expect(split.before).toBe(2030)
    const after = split.close()
    expect(after.scrollTop).toBe(2030)
    expect(split.view.result.current.getFollow()).toBe(false)
    expect(split.view.result.current.restoreGate).toBe(false)
  })

  it('lands at the newest message when a cleared chat mounts its scroller again', () => {
    // The reader's saved row is from before the clear: no row answers to it now.
    seedHeights('sess-cleared', 50, 100)
    saveScrollAnchor('sess-cleared', { key: 'm20', top: -30 })
    const chat = unmountScroller('sess-cleared', mkItems(50))
    expect(chat.before).toBe(2030)
    const fresh: Item[] = Array.from({ length: 6 }, (_, i) => ({ id: `n${i}` }))
    const after = chat.close([], fresh)
    expect(after.scrollTop).toBe(200)
    expect(chat.view.result.current.restoreGate).toBe(false)
    expect(chat.view.result.current.getFollow()).toBe(true)
  })

  it('lifts the skeleton when a session with a saved position opens empty and without a scroller', () => {
    // The welcome screen mounts no scroller. With no rows there is nothing to
    // wait for, so the saved position's hold still runs out.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
    saveScrollAnchor('sess-welcome', { key: 'm20', top: -30 })
    const ref: RefObject<HTMLDivElement | null> = { current: null }
    const view = renderHook(
      (props: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(props),
      { initialProps: { items: [] as Item[], sessionId: 'sess-welcome', getKey, externalScrollerRef: ref } },
    )
    expect(view.result.current.restoreGate).toBe(true)
    act(() => { vi.advanceTimersByTime(2000) })
    expect(view.result.current.restoreGate).toBe(false)
  })

  it('restores the saved reading position', () => {
    seedHeights('sess-pane-anchor', 50, 100)
    saveScrollAnchor('sess-pane-anchor', { key: 'm20', top: -30 })
    const { el, state, view } = mountCollapsed('sess-pane-anchor', 50)
    // Nothing a zero-height box can hold.
    expect(state.scrollTop).toBe(0)
    reveal(el, state, 5000)
    // Row 20 starts at 2000px; it sat 30px above the viewport top.
    expect(state.scrollTop).toBe(2030)
    expect(view.result.current.getFollow()).toBe(false)
  })

  it('DISCRIMINATOR: a box that already has a height is not re-placed by a later resize', () => {
    // A normal dashboard entry: placed at entry. A later viewport grow (the
    // composer collapsing) must not re-run entry placement over a reader who
    // has since moved.
    const { el, state } = makeScroller({ scrollTop: 0, scrollHeight: 5000, clientHeight: 400 })
    const ref: RefObject<HTMLDivElement | null> = { current: el }
    renderHook(
      (props: UseVirtualChatOptions<Item>) => useVirtualChat<Item>(props),
      { initialProps: { items: mkItems(50), sessionId: 'sess-dash', getKey, externalScrollerRef: ref } },
    )
    expect(state.scrollTop).toBe(4600)
    act(() => {
      el.dispatchEvent(new Event('wheel'))
      el.scrollTop = 1000
      el.dispatchEvent(new Event('scroll'))
    })
    act(() => {
      state.clientHeight = 500
      fire?.([{ target: el }])
    })
    expect(state.scrollTop).toBe(1000)
  })
})
