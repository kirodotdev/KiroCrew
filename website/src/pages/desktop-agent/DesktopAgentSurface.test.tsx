/**
 * The desktop agent panel's one surface (`DesktopAgentSurface.tsx`): it stays
 * the same element through every face, with the ghost on it, while its size
 * and corners move to each face's; it tells the fit only once it arrived; the
 * face it leaves fades out as a still copy that names nothing; and under
 * reduced motion it takes each size at once with no copy. A face larger than
 * the room waits out of view under what the surface showed, comes in once the
 * surface holds it, and keeps to the room when the window would not grow.
 * Then the surface with the real fit and a window that answers when told: at
 * every step, what shows is inside the size the window took. The page's faces
 * on it are `DesktopAgentPage.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'

/** Each `animate` the surface starts, finished when the test says so. */
interface Run { target: Element; keyframes: Record<string, unknown>; stopped: boolean; cancelled: boolean; finished: boolean; finish: () => void; to: (values: Record<string, number>) => void }
/** `frames`: what framer-motion writes to an element on its next frame,
 *  run when the test says a frame passed (`nextFrame`). */
const fx = vi.hoisted(() => ({ runs: [] as Run[], frames: [] as (() => void)[] }))
/** The opacity a fade under way stands at when it is let go: half way. */
const SAMPLED = '0.5'
vi.mock('framer-motion', async importOriginal => ({
  ...await importOriginal<typeof import('framer-motion')>(),
  animate: (target: Element, keyframes: Record<string, unknown>) => {
    let arrive = () => {}
    const done = new Promise<void>(resolve => { arrive = resolve })
    // Where an opacity fade begins: the element's own opacity as it starts.
    const from = (target as HTMLElement).style.opacity
    // Values on the element, as framer-motion sets them frame by frame.
    const to = (values: Record<string, unknown>) => {
      const style = (target as HTMLElement).style
      for (const [name, value] of Object.entries(values)) {
        if (name === 'opacity') style.opacity = String(value)
        else if (typeof value === 'number') style.setProperty(name === 'borderRadius' ? 'border-radius' : name, `${value}px`)
      }
    }
    // Finished, it leaves the end values on the element.
    const finish = () => {
      to(keyframes)
      run.finished = true
      arrive()
    }
    const run: Run = { target, keyframes, stopped: false, cancelled: false, finished: false, finish, to }
    fx.runs.push(run)
    const fades = 'opacity' in keyframes
    return {
      then: (onDone: () => void) => done.then(onDone),
      // A fade stopped part way writes the value it sampled to the element at
      // once, and again on the next frame, from its motion value.
      stop: () => {
        run.stopped = true
        if (!fades) return
        const style = (target as HTMLElement).style
        style.opacity = SAMPLED
        fx.frames.push(() => { style.opacity = SAMPLED })
      },
      // A cancelled fade goes back to where it began, on the next frame.
      cancel: () => {
        run.cancelled = true
        if (!fades) return
        fx.frames.push(() => { (target as HTMLElement).style.opacity = from })
      },
    }
  },
}))

/** A frame passes: framer-motion's writes for it land. */
const nextFrame = () => { for (const write of fx.frames.splice(0)) write() }

import DesktopAgentSurface from './DesktopAgentSurface'
import { ROOM_HEIGHT_VAR, ROOM_WIDTH_VAR, WINDOW_GROW_WAIT_MS, useIslandFit, type IslandFit, type IslandReport, type IslandSize } from './useIslandWindow'
import type { IslandView } from './useIslandView'

const PILL = { width: 480, height: 56 }
const MARK = { width: 160, height: 54 }
const drain = async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve() }

let settled: ReturnType<typeof vi.fn<(size: IslandSize) => void>>
const contentRef = vi.fn()
const fitAt = (box: IslandSize | null, held = false, clamp: IslandSize | null = null): IslandFit =>
  ({ box, held, clamp, contentRef, settled, check: () => ({ held, clamp, box }) })

type CoverPress = NonNullable<Parameters<typeof DesktopAgentSurface>[0]['coverPress']>
function Faces({ face, box, still = false, held = false, clamp = null, coverPress }: { face: IslandView; box: IslandSize | null; still?: boolean; held?: boolean; clamp?: IslandSize | null; coverPress?: CoverPress }) {
  return (
    <DesktopAgentSurface face={face} fit={fitAt(box, held, clamp)} still={still} ghost={<span data-testid="ghost" />} coverPress={coverPress}>
      {face === 'mark' ? (
        <div data-testid="mark-face" role="status">Working</div>
      ) : (
        <div data-testid="pill-face" style={{ overflow: 'auto' }}>
          <input id="field" data-testid="field" defaultValue="" aria-label="Ask" />
          <div data-testid="steps" aria-live="polite" className="pointer-events-auto">Click in Notes</div>
        </div>
      )}
    </DesktopAgentSurface>
  )
}

const surface = () => screen.getByTestId('desktop-agent-surface')
const leaving = () => screen.getByTestId('desktop-agent-leaving')
const morphs = () => fx.runs.filter(run => run.target === surface())
const faceEl = () => document.querySelector<HTMLElement>('[data-desktop-agent-face]')!
/** The face is in view, or on its way in: not waiting away. */
const inView = (el: HTMLElement) => !el.hasAttribute('data-away')
/** The surface's drawn size, as its own style says. */
const drawnOf = (el: HTMLElement): IslandSize => ({ width: Number.parseFloat(el.style.width) || 0, height: Number.parseFloat(el.style.height) || 0 })

/** Faces draw nothing while set, as a face does before it laid out. */
let facesDrawNothing = false

beforeEach(() => {
  fx.runs.length = 0
  fx.frames.length = 0
  facesDrawNothing = false
  settled = vi.fn()
  contentRef.mockReset()
  // A face draws a box, the surface its own style's size, and each face's
  // corners come from its radius class.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const blank = facesDrawNothing && this.hasAttribute('data-desktop-agent-face')
    const { width, height } = this.hasAttribute('data-desktop-agent-surface') ? drawnOf(this) : blank ? { width: 0, height: 0 } : { width: 100, height: 50 }
    return { width, height, x: 0, y: 0, top: 0, left: 0, right: width, bottom: height, toJSON: () => ({}) } as DOMRect
  })
  const computed = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation((el: Element) => {
    const face = (el as HTMLElement).dataset?.desktopAgentFace
    if (!face) return computed(el)
    return { borderTopLeftRadius: face === 'mark' ? '32px' : '16px' } as CSSStyleDeclaration
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('DesktopAgentSurface', () => {
  it('stays one element through every face, and so does the ghost on it', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    const first = surface()
    const ghost = screen.getByTestId('ghost')
    for (const face of ['mark', 'island', 'mark', 'pill'] as const) {
      view.rerender(<Faces face={face} box={face === 'mark' ? MARK : PILL} />)
      expect(surface()).toBe(first)
      expect(surface()).toHaveAttribute('data-face', face)
      expect(screen.getByTestId('ghost')).toBe(ghost)
    }
  })

  it('takes its first box at once, with the face\'s corners, and tells the fit it is there', () => {
    render(<Faces face="pill" box={PILL} />)
    expect(surface().style.width).toBe('480px')
    expect(surface().style.height).toBe('56px')
    expect(surface().style.borderRadius).toBe('16px')
    expect(morphs()).toHaveLength(0)
    expect(settled.mock.calls).toEqual([[PILL]])
  })

  it('moves to a new box with the new face\'s corners, and tells the fit only once it arrived', async () => {
    const view = render(<Faces face="pill" box={PILL} />)
    settled.mockClear()
    view.rerender(<Faces face="mark" box={MARK} />)
    const morph = morphs().at(-1)!
    expect(morph.keyframes).toEqual({ width: 160, height: 54, borderRadius: 32 })
    expect(surface()).toHaveAttribute('data-morphing', 'true')
    expect(settled).not.toHaveBeenCalledWith(MARK)
    await act(async () => { morph.finish(); await drain() })
    expect(settled).toHaveBeenLastCalledWith(MARK)
    expect(surface()).toHaveAttribute('data-morphing', 'false')
  })

  it('a newer box stops the move under way, and the stopped one tells the fit nothing', async () => {
    const view = render(<Faces face="pill" box={PILL} />)
    settled.mockClear()
    view.rerender(<Faces face="mark" box={MARK} />)
    const first = morphs().at(-1)!
    view.rerender(<Faces face="mark" box={{ width: 200, height: 54 }} />)
    expect(first.stopped).toBe(true)
    await act(async () => { first.finish(); await drain() })
    expect(settled).not.toHaveBeenCalled()
  })

  it('fades the face it leaves out as a still copy that names nothing, then drops it', async () => {
    const view = render(<Faces face="pill" box={PILL} />)
    const steps = screen.getByTestId('pill-face')
    steps.scrollTop = 30
    ;(screen.getByTestId('field') as HTMLInputElement).value = 'open Notes'
    view.rerender(<Faces face="mark" box={MARK} />)
    const copy = leaving().firstElementChild as HTMLElement
    expect(copy).not.toBeNull()
    expect(copy).toHaveAttribute('aria-hidden', 'true')
    expect(copy).toHaveAttribute('inert')
    for (const node of [copy, ...copy.querySelectorAll<HTMLElement>('*')]) {
      for (const name of ['id', 'data-testid', 'data-desktop-agent-face', 'aria-live', 'role']) expect(node.hasAttribute(name)).toBe(false)
      // A press goes through every node of it, one with its own pointer class included.
      expect(node.style.pointerEvents).toBe('none')
    }
    expect(copy.querySelector('input')!.value).toBe('open Notes')
    expect((copy.firstElementChild as HTMLElement).scrollTop).toBe(30)
    // The live face is the new one, and only one field or status is named.
    expect(screen.getByTestId('mark-face')).toBeInTheDocument()
    expect(screen.queryByTestId('field')).toBeNull()
    const fade = fx.runs.find(run => run.target === copy)!
    expect(fade.keyframes).toEqual({ opacity: 0 })
    await act(async () => { fade.finish(); await drain() })
    expect(leaving().childElementCount).toBe(0)
  })

  it('under reduced motion it takes each box at once and swaps the faces with no copy', () => {
    const view = render(<Faces face="pill" box={PILL} still />)
    view.rerender(<Faces face="mark" box={MARK} still />)
    expect(fx.runs).toHaveLength(0)
    expect(leaving().childElementCount).toBe(0)
    expect(surface().style.width).toBe('160px')
    expect(surface().style.borderRadius).toBe('32px')
    expect(settled).toHaveBeenLastCalledWith(MARK)
  })

  it('a face that drew nothing leaves no copy', () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => ({
      width: 0, height: 0, x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, toJSON: () => ({}),
    }) as DOMRect)
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    expect(leaving().childElementCount).toBe(0)
  })

  it('waits for a box before it takes a size', () => {
    render(<Faces face="pill" box={null} />)
    expect(surface().style.width).toBe('')
    expect(settled).not.toHaveBeenCalled()
    expect(contentRef).toHaveBeenLastCalledWith(expect.objectContaining({ dataset: expect.objectContaining({ desktopAgentFace: 'pill' }) }))
  })
})

describe('DesktopAgentSurface: a face only inside room it fits', () => {
  const ISLAND = { width: 480, height: 300 }

  it('a face the window has no room for yet waits out of view under what the surface showed, which takes no press', () => {
    const view = render(<Faces face="mark" box={MARK} />)
    view.rerender(<Faces face="pill" box={MARK} held />)
    expect(inView(faceEl())).toBe(false)
    const copy = leaving().firstElementChild as HTMLElement
    expect(copy).not.toBeNull()
    // Held in full: no fade has started on it.
    expect(fx.runs.some(run => run.target === copy)).toBe(false)
    // The layer over the face takes the presses meant for it, and the copy none.
    expect(leaving().style.pointerEvents).toBe('auto')
    expect(copy.style.pointerEvents).toBe('none')
    // The face is in the document, so its field can hold the focus and the words typed.
    const field = screen.getByTestId('field')
    field.focus()
    expect(document.activeElement).toBe(field)
  })

  it('once the window answered: the copy stays in full while the surface grows, and fades out only as the face comes in', async () => {
    const view = render(<Faces face="mark" box={MARK} />)
    view.rerender(<Faces face="pill" box={MARK} held />)
    const copy = leaving().firstElementChild as HTMLElement
    view.rerender(<Faces face="pill" box={ISLAND} />)
    // The surface is on its way to the larger box: the face waits, under the copy in full.
    expect(inView(faceEl())).toBe(false)
    expect(fx.runs.some(run => run.target === copy)).toBe(false)
    expect(copy.style.opacity).toBe('')
    expect(leaving().style.pointerEvents).toBe('auto')
    await act(async () => { morphs().at(-1)!.finish(); await drain() })
    expect(inView(faceEl())).toBe(true)
    expect(leaving().style.pointerEvents).toBe('')
    // A face the surface changed to fades in as the copy fades out.
    expect(fx.runs.find(run => run.target === faceEl())?.keyframes).toEqual({ opacity: 1 })
    expect(fx.runs.find(run => run.target === copy)?.keyframes).toEqual({ opacity: 0 })
  })

  it('a face changed to and held again before it showed keeps the copy of what showed over it the whole time', async () => {
    const view = render(<Faces face="mark" box={MARK} />)
    view.rerender(<Faces face="island" box={MARK} held />)
    const copy = leaving().firstElementChild as HTMLElement
    // The window answered: the surface grows toward the island.
    view.rerender(<Faces face="island" box={PILL} />)
    expect(fx.runs.some(run => run.target === copy)).toBe(false)
    // A card came before the island showed: it needs more room, and waits again.
    view.rerender(<Faces face="island" box={PILL} held />)
    expect(inView(faceEl())).toBe(false)
    expect(leaving().firstElementChild).toBe(copy)
    expect(copy.style.opacity).toBe('')
    view.rerender(<Faces face="island" box={ISLAND} />)
    await act(async () => { morphs().at(-1)!.finish(); await drain() })
    expect(leaving().firstElementChild).toBe(copy)
    expect(inView(faceEl())).toBe(true)
  })

  it('a face put out of view while it fades in stays out of view, under its own look in full, after the fade lets go', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    // The mark fits: it fades in while the pill's copy fades out over it.
    expect(fx.runs.find(run => run.target === faceEl())?.keyframes).toEqual({ opacity: 1 })
    // Its caption grew it past the room before the fade ended.
    act(() => { view.rerender(<Faces face="mark" box={MARK} held />) })
    act(() => nextFrame())
    expect(inView(faceEl())).toBe(false)
    expect(faceEl().style.opacity).toBe('0')
    // What shows over it is the mark as it was in view, in full, not the pill.
    const copy = leaving().firstElementChild as HTMLElement
    expect(leaving().childElementCount).toBe(1)
    expect(copy.textContent).toBe('Working')
    expect(copy.style.opacity).toBe('')
  })

  it('a copy fading out that comes back over a face put out of view stays in full after the fade lets go', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    const copy = leaving().firstElementChild as HTMLElement
    expect(fx.runs.find(run => run.target === copy)?.keyframes).toEqual({ opacity: 0 })
    // The mark has no look of its own to show: the pill's copy comes back.
    facesDrawNothing = true
    act(() => { view.rerender(<Faces face="mark" box={MARK} held />) })
    act(() => nextFrame())
    expect(leaving().firstElementChild).toBe(copy)
    expect(copy.style.opacity).toBe('')
    expect(faceEl().style.opacity).toBe('0')
  })

  it('a press on a copy of the capsule does what a press on the capsule does, and one on a copy of another face does nothing', async () => {
    const opens = vi.fn()
    const press = { mark: opens }
    const view = render(<Faces face="mark" box={MARK} coverPress={press} />)
    view.rerender(<Faces face="pill" box={MARK} held coverPress={press} />)
    fireEvent.pointerDown(leaving(), { pointerId: 1, button: 0 })
    expect(opens).toHaveBeenCalledTimes(1)
    // The pill shows, then waits for the island under a copy of the pill.
    view.rerender(<Faces face="pill" box={PILL} coverPress={press} />)
    await act(async () => { morphs().at(-1)!.finish(); await drain() })
    expect(inView(faceEl())).toBe(true)
    view.rerender(<Faces face="island" box={PILL} held coverPress={press} />)
    expect(leaving().style.pointerEvents).toBe('auto')
    fireEvent.pointerDown(leaving(), { pointerId: 1, button: 0 })
    expect(opens).toHaveBeenCalledTimes(1)
  })

  it('a face that only grew keeps its own look over it while the window makes room and the surface grows, then shows at once', async () => {
    const view = render(<Faces face="pill" box={MARK} />)
    // A change that grew the face: the look it had before stays over it.
    view.rerender(<Faces face="pill" box={MARK} held />)
    const look = leaving().firstElementChild as HTMLElement
    expect(look).not.toBeNull()
    expect(inView(faceEl())).toBe(false)
    view.rerender(<Faces face="pill" box={ISLAND} />)
    // Only growing: the look stays in full while the surface grows around it.
    expect(fx.runs.some(run => run.target === look)).toBe(false)
    expect(inView(faceEl())).toBe(false)
    await act(async () => { morphs().at(-1)!.finish(); await drain() })
    expect(inView(faceEl())).toBe(true)
    expect(leaving().childElementCount).toBe(0)
    expect(fx.runs.some(run => run.target === faceEl())).toBe(false)
  })

  it('a face waits until the surface\'s move to its box has finished, even within a pixel of it', async () => {
    const view = render(<Faces face="pill" box={MARK} />)
    view.rerender(<Faces face="pill" box={ISLAND} />)
    const morph = morphs().at(-1)!
    act(() => morph.to({ width: 479.4, height: 299.6 }))
    view.rerender(<Faces face="pill" box={ISLAND} />)
    expect(inView(faceEl())).toBe(false)
    await act(async () => { morph.finish(); await drain() })
    expect(inView(faceEl())).toBe(true)
  })

  it('a face that fits shows at once while the surface shrinks around it', () => {
    const view = render(<Faces face="pill" box={ISLAND} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    expect(inView(faceEl())).toBe(true)
    expect(leaving().style.pointerEvents).toBe('')
  })

  it('kept to a room the window did not grow past, the face shows inside that room with its own overflow rules', () => {
    const view = render(<Faces face="mark" box={MARK} />)
    view.rerender(<Faces face="pill" box={MARK} clamp={MARK} />)
    const el = faceEl()
    expect(inView(el)).toBe(true)
    expect(el.style.maxWidth).toBe('160px')
    expect(el.style.maxHeight).toBe('54px')
    expect(el.style.overflow).toBe('auto')
    expect(el.style.getPropertyValue(ROOM_WIDTH_VAR)).toBe('160px')
    expect(el.style.getPropertyValue(ROOM_HEIGHT_VAR)).toBe('54px')
    view.rerender(<Faces face="pill" box={MARK} />)
    expect(faceEl().style.maxWidth).toBe('')
    expect(faceEl().style.getPropertyValue(ROOM_WIDTH_VAR)).toBe('')
  })

  it('under reduced motion a held face waits under what the surface showed, and swaps in at once', () => {
    const view = render(<Faces face="mark" box={MARK} still />)
    view.rerender(<Faces face="pill" box={MARK} held still />)
    expect(inView(faceEl())).toBe(false)
    expect(leaving().childElementCount).toBe(1)
    view.rerender(<Faces face="pill" box={ISLAND} still />)
    expect(inView(faceEl())).toBe(true)
    expect(leaving().childElementCount).toBe(0)
    expect(fx.runs).toHaveLength(0)
  })
})

/**
 * The surface with the real fit, and a window that takes a size only when the
 * test answers it. Each face's content says its own size; a face kept to a
 * room is no larger than its limits; the surface draws its style's size, which
 * a move sets once it finished.
 */
describe('DesktopAgentSurface with the fit: nothing shows past the size the window took', () => {
  const PILL_FACE = { width: 480, height: 56 }
  const ISLAND_FACE = { width: 480, height: 300 }
  const CAPSULE = { width: 146, height: 54 }
  const DONE = { width: 320, height: 98 }

  /** Sizes an element as a face (from its content's `data-natural`, within its
   *  own limits), as the surface (its style), or not at all. */
  function sizeOf(el: Element): IslandSize {
    const html = el as HTMLElement
    if (html.hasAttribute('data-desktop-agent-surface')) return drawnOf(html)
    const natural = (html.firstElementChild as HTMLElement | null)?.dataset?.natural
    if (!natural) return { width: 0, height: 0 }
    const [width, height] = natural.split('x').map(Number)
    const maxWidth = Number.parseFloat(html.style.maxWidth)
    const maxHeight = Number.parseFloat(html.style.maxHeight)
    return {
      width: Number.isFinite(maxWidth) ? Math.min(width, maxWidth) : width,
      height: Number.isFinite(maxHeight) ? Math.min(height, maxHeight) : height,
    }
  }
  const within = (size: IslandSize, room: IslandSize | null) => room !== null && size.width <= room.width && size.height <= room.height

  /** A window that takes a size once the test answers yes, and keeps its size on a no. */
  function fakeWindow() {
    let size: IslandSize | null = null
    const asks: { size: IslandSize; resolve: (value: boolean) => void }[] = []
    const report = vi.fn<IslandReport>(asked => new Promise<boolean>(resolve => { asks.push({ size: asked, resolve }) }))
    const answer = async (yes = true) => {
      await act(async () => {
        const next = asks.shift()!
        if (yes) size = next.size
        next.resolve(yes)
        await drain()
      })
    }
    return { report, asks, answer, size: () => size }
  }
  type Win = ReturnType<typeof fakeWindow>

  function Panel({ face, size, win, still = false }: { face: IslandView; size: IslandSize; win: Win; still?: boolean }) {
    const fit = useIslandFit(win.report)
    return (
      <DesktopAgentSurface face={face} fit={fit} still={still} ghost={<span data-testid="ghost" />}>
        <div data-natural={`${size.width}x${size.height}`}><input aria-label="Ask" data-testid="field" /></div>
      </DesktopAgentSurface>
    )
  }

  /** What shows now is inside the size the window took, the surface included,
   *  and the face also inside the surface. */
  function whole(win: Win) {
    const room = win.size()
    expect(within(drawnOf(surface()), room), `surface ${JSON.stringify(drawnOf(surface()))} in window ${JSON.stringify(room)}`).toBe(true)
    const face = faceEl()
    if (inView(face)) {
      expect(within(sizeOf(face), room), `face ${JSON.stringify(sizeOf(face))} in window ${JSON.stringify(room)}`).toBe(true)
      expect(within(sizeOf(face), drawnOf(surface())), `face ${JSON.stringify(sizeOf(face))} in surface ${JSON.stringify(drawnOf(surface()))}`).toBe(true)
    }
    for (const node of [...leaving().children] as HTMLElement[]) {
      if (node.style.opacity === '0') continue
      expect(within(sizeOf(node), room), `copy ${JSON.stringify(sizeOf(node))} in window ${JSON.stringify(room)}`).toBe(true)
    }
  }

  /** Mounted on *face* at *size*, the window holding it. */
  async function mounted(face: IslandView, size: IslandSize) {
    const win = fakeWindow()
    const view = render(<Panel face={face} size={size} win={win} />)
    await win.answer()
    win.report.mockClear()
    const show = async (nextFace: IslandView, nextSize: IslandSize) => {
      await act(async () => { view.rerender(<Panel face={nextFace} size={nextSize} win={win} />); await drain() })
      whole(win)
    }
    /** Finishes every move and fade under way, the ones they start included,
     *  one step at a time, checking each. */
    const arrive = async () => {
      const open = (r: Run) => !r.stopped && !r.cancelled && !r.finished
      for (let run = fx.runs.find(open); run; run = fx.runs.find(open)) {
        const next = run
        await act(async () => { next.finish(); await drain() })
        whole(win)
      }
    }
    whole(win)
    return { win, view, show, arrive }
  }

  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const { width, height } = sizeOf(this)
      return { width, height, x: 0, y: 0, top: 0, left: 0, right: width, bottom: height, toJSON: () => ({}) } as DOMRect
    })
  })

  it('pill to island: the pill stays until the window took the island, which shows once the surface holds it', async () => {
    const { win, show, arrive } = await mounted('pill', PILL_FACE)
    await show('island', ISLAND_FACE)
    expect(inView(faceEl())).toBe(false)
    expect(win.report.mock.calls).toEqual([[ISLAND_FACE]])
    await arrive()
    expect(inView(faceEl())).toBe(false)
    await win.answer()
    whole(win)
    await arrive()
    expect(inView(faceEl())).toBe(true)
    expect(drawnOf(surface())).toEqual(ISLAND_FACE)
  })

  it('capsule to done: the capsule stays until the window took the done mark', async () => {
    const { win, show, arrive } = await mounted('mark', CAPSULE)
    await show('mark', DONE)
    expect(inView(faceEl())).toBe(false)
    expect(win.report.mock.calls).toEqual([[DONE]])
    await win.answer()
    whole(win)
    await arrive()
    expect(inView(faceEl())).toBe(true)
    expect(drawnOf(surface())).toEqual(DONE)
  })

  it('island to done: the done mark fits, shows at once, and the window shrinks only once the surface did', async () => {
    const { win, show, arrive } = await mounted('island', ISLAND_FACE)
    await show('mark', DONE)
    expect(inView(faceEl())).toBe(true)
    expect(win.report).not.toHaveBeenCalled()
    await arrive()
    expect(win.report.mock.calls).toEqual([[DONE]])
    await win.answer()
    whole(win)
  })

  it('island to capsule to done while the capsule is on its way: the window is never told the capsule', async () => {
    const { win, show, arrive } = await mounted('island', ISLAND_FACE)
    await show('mark', CAPSULE)
    expect(inView(faceEl())).toBe(true)
    await show('mark', DONE)
    expect(inView(faceEl())).toBe(true)
    await arrive()
    expect(win.report.mock.calls).toEqual([[DONE]])
    await win.answer()
    whole(win)
  })

  it('island to capsule to done after the window was told the capsule: the capsule stays until it took the done mark', async () => {
    const { win, show, arrive } = await mounted('island', ISLAND_FACE)
    await show('mark', CAPSULE)
    await arrive()
    expect(win.report.mock.calls).toEqual([[CAPSULE]])
    await show('mark', DONE)
    expect(inView(faceEl())).toBe(false)
    expect(win.report.mock.calls).toEqual([[CAPSULE], [DONE]])
    await win.answer()
    whole(win)
    await win.answer()
    whole(win)
    await arrive()
    expect(inView(faceEl())).toBe(true)
  })

  it('a face changed to a larger box the room holds waits for the surface, then fades in', async () => {
    const { win, show, arrive } = await mounted('island', ISLAND_FACE)
    await show('mark', CAPSULE)
    // The capsule is part way there when the island comes back.
    act(() => morphs().at(-1)!.to({ width: 300, height: 150 }))
    await show('island', ISLAND_FACE)
    expect(inView(faceEl())).toBe(false)
    expect(win.report).not.toHaveBeenCalled()
    const before = fx.runs.length
    await act(async () => { morphs().at(-1)!.finish(); await drain() })
    const fade = fx.runs.slice(before).find(run => run.target === faceEl())
    expect(fade?.keyframes).toEqual({ opacity: 1 })
    expect(fade?.stopped).toBe(false)
    await arrive()
    expect(inView(faceEl())).toBe(true)
  })

  it('no smaller size is told between two larger ones', async () => {
    const { win, show, arrive } = await mounted('pill', PILL_FACE)
    await show('island', ISLAND_FACE)
    await win.answer()
    await arrive()
    win.report.mockClear()
    // The capsule is on its way when the island is asked for again.
    await show('mark', CAPSULE)
    await show('island', ISLAND_FACE)
    await arrive()
    // The window may hear the island again, as the surface reached it, but never the capsule.
    for (const [size] of win.report.mock.calls) expect(size.width >= ISLAND_FACE.width && size.height >= ISLAND_FACE.height, JSON.stringify(size)).toBe(true)
    expect(inView(faceEl())).toBe(true)
  })

  it('a window that says no: the new face shows anyway, inside the room the window has', async () => {
    const { win, show, arrive } = await mounted('mark', CAPSULE)
    await show('mark', DONE)
    await win.answer(false)
    whole(win)
    await arrive()
    expect(inView(faceEl())).toBe(true)
    expect(sizeOf(faceEl())).toEqual(CAPSULE)
    expect(faceEl().style.overflow).toBe('auto')
  })

  it('a window that does not answer in time: the new face shows inside the room, and grows once a late yes comes', async () => {
    const { win, show, arrive } = await mounted('mark', CAPSULE)
    vi.useFakeTimers()
    try {
      await show('mark', DONE)
      await act(async () => { await vi.advanceTimersByTimeAsync(WINDOW_GROW_WAIT_MS - 1) })
      expect(inView(faceEl())).toBe(false)
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      whole(win)
      await arrive()
      expect(inView(faceEl())).toBe(true)
      expect(sizeOf(faceEl())).toEqual(CAPSULE)
      await win.answer()
      whole(win)
      await arrive()
      expect(inView(faceEl())).toBe(true)
      expect(sizeOf(faceEl())).toEqual(DONE)
      expect(drawnOf(surface())).toEqual(DONE)
    } finally {
      vi.useRealTimers()
    }
  })
})
