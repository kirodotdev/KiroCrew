/**
 * The panel document as the transparent panel window needs it
 * (`useIslandWindow.ts`): the document marked clear while the page is
 * mounted, and the surface's size and the window's told in the order that
 * keeps the surface whole. The window grows before the surface does, and it
 * shrinks only once the surface has: a surface never draws past the window.
 * A face larger than the room is held while the window answers, and kept to
 * the room when the window says no or does not answer in time.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, render, renderHook } from '@testing-library/react'
import { useLayoutEffect, useRef } from 'react'
import { ICON_ROOM_ATTR, ISLAND_DOCUMENT_ATTR, WINDOW_GROW_WAIT_MS, besideIcon, roomStyle, useClearCorners, useIslandDocument, useIslandFit, useRoomBeside, type IslandFit, type IslandReport, type IslandSize } from './useIslandWindow'

/** A ResizeObserver whose callback the test fires. */
const observers: { fire: () => void; disconnected: boolean }[] = []
class FakeResizeObserver {
  private readonly entry: { fire: () => void; disconnected: boolean }
  constructor(cb: () => void) {
    this.entry = { fire: cb, disconnected: false }
    observers.push(this.entry)
  }
  observe() {}
  unobserve() {}
  disconnect() { this.entry.disconnected = true }
}

let content = { width: 0, height: 0 }
let fit: IslandFit

/** The content, kept to the room the fit names, as the surface keeps its face. */
function Content({ report }: { report?: IslandReport }) {
  const value = useIslandFit(report)
  useLayoutEffect(() => { fit = value })
  return <div ref={value.contentRef} style={value.clamp ? roomStyle(value.clamp) : undefined} />
}

/** The content takes *size*, as a ResizeObserver reports it. */
const resize = (size: IslandSize) => {
  content = size
  act(() => observers.at(-1)!.fire())
}
/** The surface reached *size*. */
const settle = (size: IslandSize) => act(() => fit.settled(size))
/** Lets every promise already settled run its handlers. */
const drain = async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve() }
/** A window that answers each size when the test says so. */
function windowAnswers() {
  const answers: ((value: boolean) => void)[] = []
  const report = vi.fn<IslandReport>(() => new Promise<boolean>(resolve => { answers.push(resolve) }))
  const answer = async (value = true) => { await act(async () => { answers.shift()?.(value); await drain() }) }
  return { report, answer }
}

const PILL = { width: 480, height: 56 }
const MARK = { width: 160, height: 54 }
const ISLAND = { width: 480, height: 300 }

/** Mounted with the content at *first*, the surface there and the window told. */
async function mounted(first: IslandSize, report: ReturnType<typeof vi.fn<IslandReport>>, answer: (value?: boolean) => Promise<void>) {
  content = first
  render(<Content report={report} />)
  settle(first)
  await answer()
  report.mockClear()
}

beforeEach(() => {
  observers.length = 0
  content = { width: 0, height: 0 }
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  // The content lays out at its size, no larger than the limits its style sets.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const maxWidth = Number.parseFloat(this.style.maxWidth)
    const maxHeight = Number.parseFloat(this.style.maxHeight)
    const width = Number.isFinite(maxWidth) ? Math.min(content.width, maxWidth) : content.width
    const height = Number.isFinite(maxHeight) ? Math.min(content.height, maxHeight) : content.height
    return { width, height, x: 0, y: 0, top: 0, left: 0, right: width, bottom: height, toJSON: () => ({}) } as DOMRect
  })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('useIslandFit', () => {
  it('gives the surface its first size at once, rounded up, and tells the window once the surface is there', async () => {
    const report = vi.fn()
    content = { width: 479.5, height: 55.2 }
    render(<Content report={report} />)
    expect(fit.box).toEqual(PILL)
    expect(report).not.toHaveBeenCalled()
    settle(PILL)
    expect(report.mock.calls).toEqual([[PILL]])
    await act(async () => { await drain() })
    expect(fit.placed).toBe(true)
  })

  it('a yes that names a smaller room keeps the face to it, until a zoom the display holds', async () => {
    let gives: IslandSize | true = true
    const report = vi.fn<IslandReport>(async () => gives)
    content = MARK
    render(<Content report={report} />)
    settle(MARK)
    await act(async () => { await drain() })
    gives = { width: 480, height: 200 }
    resize(ISLAND)
    await act(async () => { await drain() })
    expect(fit.clamp).toEqual(gives)
    expect(fit.box).toEqual(gives)
    report.mockClear()
    gives = true
    // The window's own new size, at the same zoom.
    vi.stubGlobal('innerHeight', 200)
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(report).not.toHaveBeenCalled()
    vi.stubGlobal('devicePixelRatio', window.devicePixelRatio * 0.5)
    act(() => { window.dispatchEvent(new Event('resize')) })
    await act(async () => { await drain() })
    expect(report.mock.calls).toEqual([[ISLAND]])
    expect(fit.clamp).toBeNull()
    expect(fit.box).toEqual(ISLAND)
  })

  it('a clamped face follows its display\'s room at one zoom, larger and smaller, and a steady window is told nothing', async () => {
    // As the shell does: the window takes what the display holds of the size,
    // the page hears a resize only when it changed, and the answer comes after.
    let display = 200
    let asked = MARK
    const place = () => {
      const [width, height] = [asked.width, Math.min(asked.height, display)]
      if (window.innerWidth === width && window.innerHeight === height) return
      vi.stubGlobal('innerWidth', width)
      vi.stubGlobal('innerHeight', height)
      window.dispatchEvent(new Event('resize'))
    }
    const report = vi.fn<IslandReport>(async size => {
      asked = size
      place()
      return size.height > display ? { width: size.width, height: display } : true
    })
    const displayHolds = async (height: number) => {
      display = height
      report.mockClear()
      await act(async () => { place(); await drain() })
    }
    content = MARK
    render(<Content report={report} />)
    settle(MARK)
    await act(async () => { await drain() })
    report.mockClear()
    resize(ISLAND)
    await act(async () => { await drain() })
    expect(fit.clamp).toEqual({ width: 480, height: 200 })
    // Its own growth, which the page hears before the answer, asks for nothing more.
    expect(report.mock.calls).toEqual([[ISLAND]])
    for (const [height, clamp] of [[250, 250], [1000, null], [220, 220], [180, 180]] as const) {
      await displayHolds(height)
      expect(fit.clamp).toEqual(clamp === null ? null : { width: 480, height: clamp })
      expect(fit.box).toEqual({ width: 480, height: Math.min(height, ISLAND.height) })
      expect(report.mock.calls).toEqual([[ISLAND]])
    }
    // Room the face has no use for, and the same room again, ask for nothing.
    report.mockClear()
    act(() => { window.dispatchEvent(new Event('resize')) })
    await displayHolds(1000)
    vi.stubGlobal('innerHeight', 900)
    report.mockClear()
    act(() => { window.dispatchEvent(new Event('resize')) })
    await act(async () => { await drain() })
    expect(report).not.toHaveBeenCalled()
  })

  it('never takes a content with no size', () => {
    const report = vi.fn()
    render(<Content report={report} />)
    resize({ width: 160, height: 0 })
    resize({ width: 0, height: 140 })
    expect(fit.box).toBeNull()
    expect(report).not.toHaveBeenCalled()
  })

  it('a larger content: the window takes the room first, and the surface grows only once it answered', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    resize(ISLAND)
    expect(report.mock.calls).toEqual([[ISLAND]])
    expect(fit.box).toEqual(MARK)
    await answer()
    expect(fit.box).toEqual(ISLAND)
    settle(ISLAND)
    expect(report).toHaveBeenLastCalledWith(ISLAND)
  })

  it('wider and shorter: the window takes the larger of each first, then the content\'s size once the surface is there', async () => {
    const { report, answer } = windowAnswers()
    await mounted(PILL, report, answer)
    resize({ width: 200, height: 300 })
    expect(report.mock.calls).toEqual([[{ width: 480, height: 300 }]])
    await answer()
    expect(fit.box).toEqual({ width: 200, height: 300 })
    settle({ width: 200, height: 300 })
    expect(report).toHaveBeenLastCalledWith({ width: 200, height: 300 })
  })

  it('a smaller content: the surface shrinks first, and the window only once the surface got there', async () => {
    const { report, answer } = windowAnswers()
    await mounted(ISLAND, report, answer)
    resize(MARK)
    expect(fit.box).toEqual(MARK)
    expect(report).not.toHaveBeenCalled()
    settle(MARK)
    expect(report.mock.calls).toEqual([[MARK]])
  })

  it('a larger content is held while the window answers, and shows once it said yes', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    resize(ISLAND)
    expect(fit.held).toBe(true)
    expect(fit.clamp).toBeNull()
    expect(fit.check()).toEqual({ held: true, clamp: null, box: MARK })
    await answer()
    expect(fit.held).toBe(false)
    expect(fit.clamp).toBeNull()
  })

  it('a window that never answers holds the face for WINDOW_GROW_WAIT_MS at most, then shows it kept to the room, and a late yes still grows it', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    vi.useFakeTimers()
    resize(ISLAND)
    await act(async () => { await vi.advanceTimersByTimeAsync(WINDOW_GROW_WAIT_MS - 1) })
    expect(fit.held).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(fit.held).toBe(false)
    expect(fit.clamp).toEqual(MARK)
    expect(fit.box).toEqual(MARK)
    // The room the window has is all the face keeps to: the window is told
    // nothing smaller, which would take the place of the size still waiting.
    settle(MARK)
    expect(report.mock.calls).toEqual([[ISLAND]])
    await answer()
    expect(fit.clamp).toBeNull()
    expect(fit.box).toEqual(ISLAND)
  })

  it('a slow window: the surface waits past 250 ms for the answer, and grows once it comes', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    vi.useFakeTimers()
    resize(ISLAND)
    await act(async () => { await vi.advanceTimersByTimeAsync(900) })
    expect(fit.box).toEqual(MARK)
    await answer()
    expect(fit.box).toEqual(ISLAND)
  })

  it('a content that grew is held in the task its ResizeObserver reports it, before a paint', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    content = ISLAND
    // Outside act, as a browser runs the observer between layout and paint.
    const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
    const was = env.IS_REACT_ACT_ENVIRONMENT
    env.IS_REACT_ACT_ENVIRONMENT = false
    try {
      observers.at(-1)!.fire()
      expect(fit.held).toBe(true)
    } finally {
      env.IS_REACT_ACT_ENVIRONMENT = was
    }
    await answer()
  })

  it('a window that says no leaves the surface where it is, and the face shows kept to the room', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    resize(ISLAND)
    await answer(false)
    expect(fit.box).toEqual(MARK)
    expect(fit.held).toBe(false)
    expect(fit.clamp).toEqual(MARK)
  })

  it('a face kept to the room is measured as it lays out on its own, so it asks for nothing new', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    resize(ISLAND)
    await answer(false)
    // Kept to the room, the face lays out at the mark's size; it still wants the island.
    resize(ISLAND)
    act(() => { fit.check() })
    expect(report.mock.calls).toEqual([[ISLAND]])
    expect(fit.clamp).toEqual(MARK)
    // Its limits are back on it once read.
    const el = document.querySelector<HTMLElement>('div[style]')!
    expect(el.style.maxWidth).toBe('160px')
  })

  it('a wider, shorter content the window would not take shows no wider than the room', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    resize({ width: 200, height: 30 })
    expect(report.mock.calls).toEqual([[{ width: 200, height: 54 }]])
    await answer(false)
    expect(fit.box).toEqual({ width: 160, height: 30 })
    expect(fit.clamp).toEqual(MARK)
  })

  it('a content that changes while a growth waits grows only into room the window answered for', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    const tall = { width: 480, height: 280 }
    resize(ISLAND)
    // No larger than the size asked for, but the window has not taken that yet.
    resize(tall)
    expect(fit.box).toEqual(MARK)
    expect(report.mock.calls).toEqual([[ISLAND], [tall]])
    // The answer for the older size says nothing of the room now.
    await answer()
    expect(fit.box).toEqual(MARK)
    resize(ISLAND)
    expect(fit.box).toEqual(MARK)
    await answer()
    expect(fit.box).toEqual(MARK)
    await answer()
    expect(fit.box).toEqual(ISLAND)
  })

  it('a size the window was told to shrink to is the room at once, before it answers', async () => {
    const { report, answer } = windowAnswers()
    await mounted(ISLAND, report, answer)
    resize(MARK)
    settle(MARK)
    expect(report.mock.calls).toEqual([[MARK]])
    const tall = { width: 480, height: 280 }
    resize(tall)
    expect(fit.box).toEqual(MARK)
    expect(report).toHaveBeenLastCalledWith(tall)
  })

  it('before the window answered anything, the surface grows only into the size it shows', async () => {
    const { report, answer } = windowAnswers()
    content = PILL
    render(<Content report={report} />)
    settle(PILL)
    expect(report.mock.calls).toEqual([[PILL]])
    resize(ISLAND)
    expect(fit.box).toEqual(PILL)
    resize(MARK)
    expect(fit.box).toEqual(MARK)
    await answer()
  })

  it('a report that throws counts as taken, so the surface still grows', async () => {
    let calls = 0
    const report = vi.fn<IslandReport>(() => {
      calls += 1
      if (calls > 1) throw new Error('bridge gone')
      return true
    })
    content = MARK
    render(<Content report={report} />)
    settle(MARK)
    resize(ISLAND)
    await act(drain)
    expect(fit.box).toEqual(ISLAND)
  })

  it('a newer content wins over a growth still waiting on the window', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    resize(ISLAND)
    resize(MARK)
    // The surface never left the mark, so the window gives the room back now.
    expect(report.mock.calls).toEqual([[ISLAND], [MARK]])
    await answer()
    expect(fit.box).toEqual(MARK)
  })

  it('a surface that arrives on its way to a newer, larger size leaves the window the room it was given', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    const smaller = { width: 120, height: 54 }
    resize(smaller)
    expect(fit.box).toEqual(smaller)
    resize(ISLAND)
    expect(report.mock.calls).toEqual([[ISLAND]])
    // The shrink lands after the content asked for more: the window keeps its room.
    settle(smaller)
    expect(report.mock.calls).toEqual([[ISLAND]])
    await answer()
    expect(fit.box).toEqual(ISLAND)
  })

  it('sizes the surface without a bridge, and stops observing on unmount', () => {
    content = PILL
    const view = render(<Content />)
    expect(fit.box).toEqual(PILL)
    expect(() => settle(PILL)).not.toThrow()
    view.unmount()
    expect(observers.at(-1)?.disconnected).toBe(true)
  })
})

describe('useIslandFit: nothing shows until the window took a size', () => {
  it('a new document shows once the window took the size it told, and not before', async () => {
    const { report, answer } = windowAnswers()
    content = PILL
    render(<Content report={report} />)
    expect(fit.placed).toBe(false)
    settle(PILL)
    expect(report.mock.calls).toEqual([[PILL]])
    expect(fit.placed).toBe(false)
    await answer()
    expect(fit.placed).toBe(true)
  })

  it('a no keeps it out of view, and a later yes shows it', async () => {
    const { report, answer } = windowAnswers()
    content = PILL
    render(<Content report={report} />)
    settle(PILL)
    await answer(false)
    expect(fit.placed).toBe(false)
    resize(MARK)
    settle(MARK)
    await answer()
    expect(fit.placed).toBe(true)
  })

  it('a window that never answers shows it after WINDOW_GROW_WAIT_MS, not before', async () => {
    vi.useFakeTimers()
    const { report } = windowAnswers()
    content = PILL
    render(<Content report={report} />)
    settle(PILL)
    await act(async () => { await vi.advanceTimersByTimeAsync(WINDOW_GROW_WAIT_MS - 1) })
    expect(fit.placed).toBe(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(fit.placed).toBe(true)
  })
})

describe('useIslandDocument', () => {
  it('marks the document clear while mounted', () => {
    const hook = renderHook(() => useIslandDocument())
    expect(document.documentElement.hasAttribute(ISLAND_DOCUMENT_ATTR)).toBe(true)
    hook.unmount()
    expect(document.documentElement.hasAttribute(ISLAND_DOCUMENT_ATTR)).toBe(false)
  })
})

describe('useClearCorners', () => {
  const passClicks = vi.fn()
  function Panel({ inView = true }: { inView?: boolean }) {
    const frame = useRef<HTMLDivElement | null>(null)
    useClearCorners(frame, inView, passClicks)
    return <div data-testid="corner"><div ref={frame}><button type="button">face</button></div></div>
  }
  function shown() {
    passClicks.mockReset()
    const view = render(<Panel />)
    return { ...view, corner: view.getByTestId('corner'), face: view.getByRole('button') }
  }

  it('lets clicks through over a clear corner only, told once for each change', () => {
    const { corner, face } = shown()
    fireEvent.pointerMove(face)
    expect(passClicks).not.toHaveBeenCalled()
    fireEvent.pointerMove(corner)
    fireEvent.pointerMove(corner)
    fireEvent.pointerMove(face)
    expect(passClicks.mock.calls).toEqual([[true], [false]])
  })

  it('takes them again as the pointer leaves the window, the panel goes out of view or the page goes', () => {
    for (const end of [
      () => fireEvent.pointerLeave(document.documentElement),
      (view: ReturnType<typeof shown>) => view.rerender(<Panel inView={false} />),
      (view: ReturnType<typeof shown>) => view.unmount(),
    ]) {
      const view = shown()
      fireEvent.pointerMove(view.corner)
      end(view)
      expect(passClicks.mock.calls).toEqual([[true], [false]])
      view.unmount()
    }
  })

  it('changes nothing under a button held down, until it comes up', () => {
    const { corner } = shown()
    fireEvent.pointerMove(corner, { buttons: 1 })
    expect(passClicks).not.toHaveBeenCalled()
    fireEvent.pointerUp(corner, { buttons: 0 })
    expect(passClicks.mock.calls).toEqual([[true]])
  })

  it('asks nothing of a face that changes size under a button held down, until it comes up', () => {
    const { corner } = shown()
    fireEvent.pointerMove(corner, { buttons: 1, clientX: 35, clientY: 1 })
    document.elementFromPoint = vi.fn(() => corner)
    try {
      act(() => observers.at(-1)!.fire())
      expect(passClicks).not.toHaveBeenCalled()
      fireEvent.pointerUp(corner, { buttons: 0, clientX: 35, clientY: 1 })
      expect(passClicks.mock.calls).toEqual([[true]])
    } finally {
      delete (document as { elementFromPoint?: unknown }).elementFromPoint
    }
  })

  it('asks again as the face changes size under a pointer that rests', () => {
    const { corner, face } = shown()
    fireEvent.pointerMove(corner, { clientX: 35, clientY: 1 })
    const at = vi.fn(() => face)
    document.elementFromPoint = at
    try {
      act(() => observers.at(-1)!.fire())
      expect(at).toHaveBeenCalledWith(35, 1)
      expect(passClicks.mock.calls).toEqual([[true], [false]])
    } finally {
      delete (document as { elementFromPoint?: unknown }).elementFromPoint
    }
  })

  it('finds the pointer again as the window moved under it', () => {
    const { corner, face } = shown()
    const left = vi.spyOn(window, 'screenX', 'get').mockReturnValue(700)
    fireEvent.pointerMove(corner, { clientX: 135, clientY: 1 })
    left.mockReturnValue(644)
    const at = vi.fn(() => face)
    document.elementFromPoint = at
    try {
      act(() => observers.at(-1)!.fire())
      expect(at).toHaveBeenCalledWith(191, 1)
    } finally {
      delete (document as { elementFromPoint?: unknown }).elementFromPoint
    }
  })

  it('reads what is under the pointer as a drag ends, not what was dragged', () => {
    const { corner, face } = shown()
    face.hasPointerCapture = () => true
    document.elementFromPoint = vi.fn(() => corner)
    try {
      fireEvent.pointerUp(face, { buttons: 0, clientX: 35, clientY: 1 })
      expect(passClicks.mock.calls).toEqual([[true]])
    } finally {
      delete (document as { elementFromPoint?: unknown }).elementFromPoint
    }
  })

  it('does nothing on an app that cannot let clicks through', () => {
    const frame = { current: document.body }
    const { unmount } = renderHook(() => useClearCorners(frame, true, undefined))
    fireEvent.pointerMove(document.documentElement)
    unmount()
  })
})

describe('retell: the window is told its size again', () => {
  it('has the size once the newest one told was answered, not with the no to the one it took the place of', async () => {
    const { report, answer } = windowAnswers()
    await mounted(MARK, report, answer)
    const has = vi.fn()
    void fit.retell().then(has)
    void fit.retell()
    expect(report).toHaveBeenCalledTimes(2)
    await answer(false)
    expect(has).not.toHaveBeenCalled()
    await answer(true)
    expect(has).toHaveBeenCalledOnce()
  })
})

describe('besideIcon: the window holds the icon and the pill beside it', () => {
  /** The icon as the page draws it, 112 pt. */
  beforeEach(() => {
    const icon = document.createElement('div')
    icon.setAttribute('data-desktop-agent-icon', '')
    icon.getBoundingClientRect = () => new DOMRect(0, 0, 112, 112)
    document.body.appendChild(icon)
    onTestFinished(() => { icon.remove() })
  })

  it.each([
    ['a pill that has drawn back is the icon alone', { width: 1, height: 44 }, { width: 112, height: 112 }],
    ['a pill lower than the icon adds its width and the way', { width: 272, height: 44 }, { width: 392, height: 112 }],
    ['a taller one gives the window its height', { width: 352, height: 160 }, { width: 472, height: 160 }],
  ])('%s', (_what, pill, size) => {
    const set = vi.fn()
    void besideIcon(pill, set)
    expect(set).toHaveBeenCalledExactlyOnceWith({ ...size, icon: 112 })
  })

  it.each([
    ['a pill that has drawn back', { width: 1, height: 44 }],
    ['the widest pill', { width: 352, height: 160 }],
  ])('while the icon changes its size the window has the room of the largest one and the widest pill, whatever is beside it: %s', async (_what, pill) => {
    document.querySelector('[data-desktop-agent-icon]')!.setAttribute(ICON_ROOM_ATTR, '224')
    const set = vi.fn(() => ({ width: 500, height: 300 }))
    const room = await besideIcon(pill, set)
    expect(set).toHaveBeenCalledExactlyOnceWith({ width: 584, height: 360, icon: 224 })
    expect(room).toEqual({ width: 268, height: 300 })
  })

  it('asks for no more than the display has right of the icon while that changes its size, so the window stays', () => {
    // From the icon's middle at 56 to the display's edge: 112 for the largest icon, the way and 72.
    vi.stubGlobal('screen', { availLeft: 0, availWidth: 248 })
    document.querySelector('[data-desktop-agent-icon]')!.setAttribute(ICON_ROOM_ATTR, '224')
    const set = vi.fn()
    void besideIcon({ width: 272, height: 44 }, set)
    expect(set).toHaveBeenCalledExactlyOnceWith({ width: 304, height: 360, icon: 224 })
  })

  it.each([
    ['no', false, false],
    ['a plain yes', true, true],
    ['less room than asked', { width: 300, height: 100 }, { width: 180, height: 100 }],
    ['no room beside the icon', { width: 90, height: 90 }, { width: 1, height: 90 }],
  ])('answers what is left for the pill: %s', async (_what, answer, room) => {
    expect(await besideIcon({ width: 352, height: 160 }, () => answer)).toEqual(room)
  })
})

describe('useRoomBeside: a pill keeps to the room right of the icon', () => {
  beforeEach(() => {
    const icon = document.createElement('div')
    icon.setAttribute('data-desktop-agent-icon', '')
    icon.getBoundingClientRect = () => new DOMRect(0, 0, 112, 112)
    document.body.appendChild(icon)
    // At 200 %, the icon's left edge at 528 points.
    vi.spyOn(window, 'screenX', 'get').mockReturnValue(528)
    vi.stubGlobal('outerWidth', 224)
    vi.stubGlobal('innerWidth', 112)
    onTestFinished(() => { icon.remove(); vi.unstubAllGlobals(); vi.restoreAllMocks() })
  })
  const on = (availWidth: number) => vi.stubGlobal('screen', { availLeft: 0, availWidth })

  it.each([
    ['1,280 points wide leaves 256', 1280, true, { '--da-room-w': '256px' }],
    ['with room for the widest pill has no limit', 1600, true, undefined],
    ['with no room for Stop has none either: the window moves', 900, true, undefined],
    ['on a window that keeps its center has none', 1280, false, undefined],
  ])('a display %s', (_what, avail, stays, style) => {
    on(avail)
    expect(renderHook(() => useRoomBeside(stays)).result.current).toEqual(style)
  })

  it('is what the largest icon leaves while the size changes, wherever in the window the icon is', () => {
    on(1280)
    const icon = document.querySelector('[data-desktop-agent-icon]')!
    icon.setAttribute(ICON_ROOM_ATTR, '144')
    expect(renderHook(() => useRoomBeside(true)).result.current).toEqual({ '--da-room-w': '240px' })
    // The window took its room: its left edge moved 32 points, the icon's middle did not.
    vi.spyOn(window, 'screenX', 'get').mockReturnValue(496)
    icon.getBoundingClientRect = () => new DOMRect(16, 0, 112, 112)
    expect(renderHook(() => useRoomBeside(true)).result.current).toEqual({ '--da-room-w': '240px' })
  })

  it('is read again as the page hears of another size or place', () => {
    on(1600)
    const { result } = renderHook(() => useRoomBeside(true))
    on(1280)
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(result.current).toEqual({ '--da-room-w': '256px' })
  })
})
