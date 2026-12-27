/**
 * The desktop agent panel's one surface (`DesktopAgentSurface.tsx`): it stays
 * the same element through every face, with the ghost on it, while its size
 * and keeps its 18 pt corners on every face; it tells the fit only once it arrived; the
 * face it leaves fades out as a still copy that names nothing; and under
 * reduced motion it takes each size at once with no copy. Its edge follows
 * what it shows: a change of face or of size is one motion, the move and both
 * fades with the same time and easing, so a face fades in as the surface grows
 * to it and a look fades out as the surface shrinks from it. A face larger
 * than the room waits out of view under what the surface showed, at that
 * size, until the window has the room, and keeps to the room when the window
 * would not grow. Then the surface with the real fit and a window that answers
 * when told: at every step, what shows is inside the size the window took. The
 * page's faces on it are `DesktopAgentPage.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'

/** Each `animate` the surface starts, finished when the test says so.
 *  `start`: the opacity a fade draws as it begins. */
interface Run { target: Element; keyframes: Record<string, unknown>; options: unknown; start: number; stopped: boolean; cancelled: boolean; paused: boolean; finished: boolean; finish: () => void; to: (values: Record<string, number>) => void }
/** `frames`: what framer-motion writes to an element on its next frame,
 *  run when the test says a frame passed (`nextFrame`). `values`: the opacity
 *  framer-motion keeps for each element it faded, where its last fade left it. */
const fx = vi.hoisted(() => ({ runs: [] as Run[], frames: [] as (() => void)[], values: new WeakMap<Element, number>() }))
/** The opacity a fade under way stands at when it is let go: half way. */
const SAMPLED = '0.5'
/** A keyframe's end: the last of a list, or the one value. */
const endOf = (value: unknown) => (Array.isArray(value) ? value.at(-1) : value)
vi.mock('framer-motion', async importOriginal => ({
  ...await importOriginal<typeof import('framer-motion')>(),
  animate: (target: Element, keyframes: Record<string, unknown>, options: unknown) => {
    let arrive = () => {}
    const done = new Promise<void>(resolve => { arrive = resolve })
    // The element's own opacity as the fade starts: where a cancel puts it back.
    const from = (target as HTMLElement).style.opacity
    // Where it draws from: a first keyframe if one is given, or else the value
    // framer-motion keeps for the element, not the style the surface set.
    const named = keyframes.opacity
    const start = Array.isArray(named) ? Number(named[0]) : fx.values.get(target) ?? (from === '' ? 1 : Number(from))
    // Values on the element, as framer-motion sets them frame by frame.
    const to = (values: Record<string, unknown>) => {
      const style = (target as HTMLElement).style
      for (const [name, value] of Object.entries(values)) {
        if (name === 'opacity') {
          style.opacity = String(value)
          fx.values.set(target, Number(value))
        } else if (typeof value === 'number') (style as unknown as Record<string, string>)[name] = `${value}px`
      }
    }
    // Finished, it leaves the end values on the element.
    const finish = () => {
      to(Object.fromEntries(Object.entries(keyframes).map(([name, value]) => [name, endOf(value)])))
      run.finished = true
      arrive()
    }
    const run: Run = { target, keyframes, options, start, stopped: false, cancelled: false, paused: false, finished: false, finish, to }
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
      // A paused fade holds where it stands, and writes nothing.
      pause: () => { run.paused = true },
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
/** A frame draws the page: its callbacks run, then its paint is past. */
const painted = () => act(async () => {
  await new Promise<void>(resolve => { requestAnimationFrame(() => resolve()) })
  await new Promise<void>(resolve => { setTimeout(resolve) })
})

import DesktopAgentSurface from './DesktopAgentSurface'
import { FACE_CHANGE } from './desktopAgentMotion'
import { ROOM_HEIGHT_VAR, ROOM_WIDTH_VAR, WINDOW_GROW_WAIT_MS, useIslandFit, type IslandFit, type IslandReport, type IslandSize } from './useIslandWindow'
import { MARK_FADE_MS, type IslandView } from './useIslandView'

const PILL = { width: 480, height: 56 }
const MARK = { width: 160, height: 54 }
const drain = async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve() }

let settled: ReturnType<typeof vi.fn<(size: IslandSize) => void>>
const contentRef = vi.fn()
const fitAt = (box: IslandSize | null, held = false, clamp: IslandSize | null = null): IslandFit =>
  ({ box, held, clamp, contentRef, settled, check: () => ({ held, clamp, box }) })

type CoverPress = NonNullable<Parameters<typeof DesktopAgentSurface>[0]['coverPress']>
function Faces({ face, box, still = false, held = false, clamp = null, coverPress, words = 'Working', fading = false, onShow }: { face: IslandView; box: IslandSize | null; still?: boolean; held?: boolean; clamp?: IslandSize | null; coverPress?: CoverPress; words?: string; fading?: boolean; onShow?: (shown: boolean) => void }) {
  return (
    <DesktopAgentSurface onShow={onShow} face={face} fit={fitAt(box, held, clamp)} still={still} ghost={<span data-testid="ghost" />} coverPress={coverPress} fading={fading}>
      {face === 'mark' ? (
        <div data-testid="mark-face" role="status">{words}</div>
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
/** A move or fade still under way: not let go, held or done. */
const open = (run: Run) => !run.stopped && !run.cancelled && !run.paused && !run.finished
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
  // A face draws a box, and the surface its own style's size.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const blank = facesDrawNothing && this.hasAttribute('data-desktop-agent-face')
    const { width, height } = this.hasAttribute('data-desktop-agent-surface') ? drawnOf(this) : blank ? { width: 0, height: 0 } : { width: 100, height: 50 }
    return { width, height, x: 0, y: 0, top: 0, left: 0, right: width, bottom: height, toJSON: () => ({}) } as DOMRect
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('DesktopAgentSurface', () => {
  it('says in each commit whether its face is in view: not while it waits for the window\'s room', () => {
    const onShow = vi.fn()
    const view = render(<Faces face="mark" box={MARK} onShow={onShow} />)
    expect(onShow).toHaveBeenLastCalledWith(true)
    view.rerender(<Faces face="pill" box={MARK} held onShow={onShow} />)
    expect(onShow).toHaveBeenLastCalledWith(false)
    view.rerender(<Faces face="pill" box={PILL} onShow={onShow} />)
    expect(onShow).toHaveBeenLastCalledWith(true)
  })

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

  it('rounds every face, the orb included, at 18 pt', () => {
    const view = render(<Faces face="orb" box={{ width: 36, height: 36 }} />)
    for (const face of ['orb', 'pill', 'mark', 'island'] as const) {
      view.rerender(<Faces face={face} box={PILL} still />)
      expect(surface()).toHaveClass('rounded-[18px]')
    }
  })

  it('takes its first box at once, and tells the fit it is there', () => {
    render(<Faces face="pill" box={PILL} />)
    expect(surface().style.width).toBe('480px')
    expect(surface().style.height).toBe('56px')
    expect(morphs()).toHaveLength(0)
    expect(settled.mock.calls).toEqual([[PILL]])
  })

  it('takes its first box at once under Strict Mode too, which runs its effects twice', () => {
    render(<Faces face="pill" box={PILL} />, { reactStrictMode: true })
    expect(morphs()).toHaveLength(0)
    expect(surface()).toHaveAttribute('data-morphing', 'false')
  })

  it('moves to a new box, and tells the fit only once it arrived', async () => {
    const view = render(<Faces face="pill" box={PILL} />)
    settled.mockClear()
    view.rerender(<Faces face="mark" box={MARK} />)
    const morph = morphs().at(-1)!
    expect(morph.keyframes).toEqual({ width: 160, height: 54 })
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
    expect(fade.keyframes).toEqual({ opacity: [1, 0] })
    await act(async () => { fade.finish(); await drain() })
    expect(leaving().childElementCount).toBe(0)
  })

  it('under reduced motion it takes each box at once and swaps the faces with no copy', () => {
    const view = render(<Faces face="pill" box={PILL} still />)
    view.rerender(<Faces face="mark" box={MARK} still />)
    expect(fx.runs).toHaveLength(0)
    expect(leaving().childElementCount).toBe(0)
    expect(surface().style.width).toBe('160px')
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

describe('DesktopAgentSurface: a run\'s ending fades the whole surface', () => {
  const fader = () => screen.getByTestId('desktop-agent-fade')
  const fadesOf = (el: Element) => fx.runs.filter(run => run.target === el && 'opacity' in run.keyframes)
  /** The ending's fade out, started, and stood at *at* when a frame drew it. */
  const fadedTo = async (at: number) => {
    const view = render(<Faces face="mark" box={MARK} />)
    view.rerender(<Faces face="mark" box={MARK} fading />)
    const out = fadesOf(fader())
    expect(out).toHaveLength(1)
    expect(out[0].keyframes).toEqual({ opacity: [1, 0] })
    expect(out[0].options).toEqual({ duration: MARK_FADE_MS / 1000 })
    if (at <= 0) out[0].finish()
    else out[0].to({ opacity: at })
    await painted()
    return { view, out: out[0] }
  }

  /** Every move and fade under way ends. */
  const endAll = () => act(async () => { for (const run of fx.runs.filter(open)) run.finish(); await drain() })

  it('taken back with a new face, the surface holds where its fade stood while the face it ended with fades out and the new one in, then comes up from there', async () => {
    const { view, out } = await fadedTo(0.05)
    // A summons as the fade nears its end: the ended run's face gives way to the pill.
    view.rerender(<Faces face="pill" box={PILL} />)
    expect(out.cancelled).toBe(true)
    // What the screen shows of the face it ended with only falls: the surface
    // holds while its copy fades out over the new face, as the surface moves.
    expect(fader().style.opacity).toBe('0.05')
    expect(fadesOf(fader()).filter(open)).toHaveLength(0)
    const copy = leaving().firstElementChild as HTMLElement
    const fade = fadesOf(copy).filter(open)
    expect(fade.map(run => [run.keyframes, run.options])).toEqual([[{ opacity: [1, 0] }, FACE_CHANGE]])
    expect(fadesOf(faceEl()).filter(open).map(run => run.keyframes)).toEqual([{ opacity: [0, 1] }])
    const morph = morphs().filter(open)
    expect(morph).toHaveLength(1)
    // It comes up once the last of them ended, not before.
    await act(async () => { morph[0].finish(); fade[0].finish(); await drain() })
    expect(fadesOf(fader()).filter(open)).toHaveLength(0)
    await endAll()
    const back = fadesOf(fader()).filter(open)
    expect(back.map(run => [run.keyframes, run.options])).toEqual([[{ opacity: [0.05, 1] }, FACE_CHANGE]])
    await endAll()
    expect(fader().style.opacity).toBe('')
  })

  it('a move while it comes up holds it where it stands, and it comes up from there once the move ended', async () => {
    const { view } = await fadedTo(0.05)
    view.rerender(<Faces face="pill" box={PILL} />)
    await endAll()
    const rise = fadesOf(fader()).filter(open)[0]
    act(() => rise.to({ opacity: 0.4 }))
    // The words heard grow the face: the surface moves, and the way up holds.
    view.rerender(<Faces face="pill" box={{ width: 480, height: 80 }} />)
    expect(rise.paused).toBe(true)
    expect(fadesOf(fader()).filter(open)).toHaveLength(0)
    await endAll()
    expect(rise.cancelled).toBe(true)
    expect(fadesOf(fader()).filter(open).map(run => run.keyframes)).toEqual([{ opacity: [0.4, 1] }])
  })

  it('taken back once it faded out in full, nothing of the face it ended with comes back: the new face and its box come at once, and the surface comes up with them', async () => {
    const { view } = await fadedTo(0)
    expect(fader().style.opacity).toBe('0')
    const moves = morphs().length
    view.rerender(<Faces face="pill" box={PILL} />)
    expect(leaving().childElementCount).toBe(0)
    expect(morphs()).toHaveLength(moves)
    expect(drawnOf(surface())).toEqual(PILL)
    expect(settled).toHaveBeenLastCalledWith(PILL)
    expect(faceEl().style.opacity).toBe('')
    expect(fadesOf(faceEl())).toHaveLength(0)
    expect(fadesOf(fader()).filter(open).map(run => [run.keyframes, run.options])).toEqual([[{ opacity: [0, 1] }, FACE_CHANGE]])
    // Up in full, it moves again as any surface does.
    await endAll()
    view.rerender(<Faces face="pill" box={{ width: 480, height: 80 }} />)
    expect(morphs().filter(open)).toHaveLength(1)
  })

  it('taken back with a face that waits for room, the surface holds where the fade left it under what the last frame showed, then comes up once the face is in view and still', async () => {
    const { view } = await fadedTo(0.05)
    view.rerender(<Faces face="pill" box={MARK} held />)
    expect(inView(faceEl())).toBe(false)
    expect(fader().style.opacity).toBe('0.05')
    expect(fadesOf(fader()).filter(open)).toHaveLength(0)
    const copy = leaving().firstElementChild as HTMLElement
    expect(copy.style.opacity).toBe('')
    expect(fadesOf(copy).filter(open)).toHaveLength(0)
    await painted()
    expect(fadesOf(fader()).filter(open)).toHaveLength(0)
    // The window answered: the copy fades out under a surface that holds.
    view.rerender(<Faces face="pill" box={PILL} />)
    expect(fadesOf(fader()).filter(open)).toHaveLength(0)
    expect(fadesOf(copy).filter(open).map(run => run.keyframes)).toEqual([{ opacity: [1, 0] }])
    await endAll()
    expect(fadesOf(fader()).filter(open).map(run => run.keyframes)).toEqual([{ opacity: [0.05, 1] }])
  })

  it('under reduced motion the surface fades out and comes back at once', () => {
    const view = render(<Faces face="mark" box={MARK} still />)
    view.rerender(<Faces face="mark" box={MARK} still fading />)
    expect(fader().style.opacity).toBe('0')
    view.rerender(<Faces face="pill" box={PILL} still />)
    expect(fader().style.opacity).toBe('')
    expect(fadesOf(fader())).toHaveLength(0)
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

  it('once the window answered, the surface grows to the face as the copy fades out and the face fades in, all in one motion', async () => {
    const view = render(<Faces face="mark" box={MARK} />)
    view.rerender(<Faces face="pill" box={MARK} held />)
    const copy = leaving().firstElementChild as HTMLElement
    view.rerender(<Faces face="pill" box={ISLAND} />)
    // The face is in view on the surface's way to it, not after.
    expect(inView(faceEl())).toBe(true)
    expect(leaving().style.pointerEvents).toBe('')
    const morph = morphs().at(-1)!
    const fadeIn = fx.runs.find(run => run.target === faceEl())!
    const fadeOut = fx.runs.find(run => run.target === copy)!
    expect(open(morph) && open(fadeIn) && open(fadeOut)).toBe(true)
    expect(morph.keyframes).toMatchObject({ width: 480, height: 300 })
    expect(fadeIn.keyframes).toEqual({ opacity: [0, 1] })
    expect(fadeOut.keyframes).toEqual({ opacity: [1, 0] })
    for (const run of [morph, fadeIn, fadeOut]) expect(run.options).toEqual(FACE_CHANGE)
    await act(async () => { for (const run of [morph, fadeIn, fadeOut]) run.finish(); await drain() })
    expect(leaving().childElementCount).toBe(0)
    expect(faceEl().style.opacity).toBe('')
  })

  it('a face held again while it fades in waits again under a still copy in full, then fades in once there is room', async () => {
    const view = render(<Faces face="mark" box={MARK} />)
    view.rerender(<Faces face="island" box={MARK} held />)
    // The window answered: the surface grows toward the island as it fades in.
    view.rerender(<Faces face="island" box={PILL} />)
    expect(inView(faceEl())).toBe(true)
    // A card came before the fade ended: it needs more room, and waits again.
    act(() => { view.rerender(<Faces face="island" box={PILL} held />) })
    act(() => nextFrame())
    expect(inView(faceEl())).toBe(false)
    expect(faceEl().style.opacity).toBe('0')
    const copy = leaving().firstElementChild as HTMLElement
    expect(leaving().childElementCount).toBe(1)
    expect(copy.style.opacity).toBe('')
    expect(fx.runs.filter(open).some(run => run.target === copy)).toBe(false)
    view.rerender(<Faces face="island" box={ISLAND} />)
    expect(inView(faceEl())).toBe(true)
    expect(fx.runs.filter(open).find(run => run.target === copy)?.keyframes).toEqual({ opacity: [1, 0] })
    expect(fx.runs.filter(open).find(run => run.target === faceEl())?.keyframes).toEqual({ opacity: [0, 1] })
  })

  it('a face put out of view while it fades in stays out of view, under what the frame drew: each copy where it stands, its own look at what it drew', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    // The mark fits: it fades in while the pill's copy fades out over it.
    const pill = leaving().firstElementChild as HTMLElement
    const pillFade = fx.runs.find(run => run.target === pill)!
    const faceFade = fx.runs.find(run => run.target === faceEl())!
    expect(faceFade.keyframes).toEqual({ opacity: [0, 1] })
    act(() => { pillFade.to({ opacity: 0.6 }); faceFade.to({ opacity: 0.4 }) })
    // Its caption grew it past the room before the fade ended.
    act(() => { view.rerender(<Faces face="mark" box={MARK} held />) })
    act(() => nextFrame())
    expect(inView(faceEl())).toBe(false)
    expect(faceEl().style.opacity).toBe('0')
    // Over it, still: the pill where its fade stood, and the mark as the frame
    // drew it, at what it drew, not in full.
    expect(leaving().childElementCount).toBe(2)
    expect(pillFade.paused).toBe(true)
    expect(pill.style.opacity).toBe('0.6')
    const look = leaving().lastElementChild as HTMLElement
    expect(look.textContent).toBe('Working')
    expect(look.style.opacity).toBe('0.4')
    expect(fx.runs.filter(open).filter(run => run.target !== surface())).toHaveLength(0)
  })

  it('a face held for room just as it fades in keeps the words the frame showed, not its own look in full', async () => {
    const view = render(<Faces face="mark" box={MARK} words="Type in Notes" />)
    // The step's words go: the face shrinks to the orb and Stop, its look with
    // the words fading out over it as it fades in from nothing.
    view.rerender(<Faces face="mark" box={{ width: 70, height: 36 }} words="" />)
    const words = leaving().lastElementChild as HTMLElement
    expect(words.textContent).toBe('Type in Notes')
    await painted()
    // A frame later the next step's words come, and need more room.
    view.rerender(<Faces face="mark" box={{ width: 70, height: 36 }} words="Press Return in Notes" held />)
    act(() => nextFrame())
    expect(inView(faceEl())).toBe(false)
    // The words still show in full, where their fade stood; the face's look
    // without words, drawn at nothing, adds nothing.
    expect(leaving().childElementCount).toBe(1)
    expect(leaving().firstElementChild).toBe(words)
    expect(words.style.opacity).toBe('')
    expect(fx.runs.filter(run => run.target === words).at(-1)?.paused).toBe(true)
  })

  it('a copy fading out that comes back over a face put out of view stays in full after the fade lets go', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    const copy = leaving().firstElementChild as HTMLElement
    expect(fx.runs.find(run => run.target === copy)?.keyframes).toEqual({ opacity: [1, 0] })
    // The mark has no look of its own to show: the pill's copy comes back.
    facesDrawNothing = true
    act(() => { view.rerender(<Faces face="mark" box={MARK} held />) })
    act(() => nextFrame())
    expect(leaving().firstElementChild).toBe(copy)
    expect(copy.style.opacity).toBe('')
    expect(faceEl().style.opacity).toBe('0')
  })

  /** A press held down, or let go, anywhere in the window. */
  const pointer = (type: 'pointerdown' | 'pointerup' | 'pointercancel') => act(() => { window.dispatchEvent(new Event(type)) })

  it.each(['pointerup', 'pointercancel'] as const)('a press held as a face starts to wait ends on what it began on; the layer takes the next one (%s)', end => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const view = render(<Faces face="mark" box={MARK} />)
    pointer('pointerdown')
    view.rerender(<Faces face="mark" box={MARK} held words="Working in Notes" />)
    expect(inView(faceEl())).toBe(false)
    expect(leaving().style.pointerEvents).toBe('')
    pointer(end)
    // The click comes with the release, before the next task.
    expect(leaving().style.pointerEvents).toBe('')
    act(() => { vi.runOnlyPendingTimers() })
    expect(leaving().style.pointerEvents).toBe('auto')
  })

  it('a press on a copy of the capsule does what a press on the capsule does, and one on a copy of another face does nothing', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const opens = vi.fn()
    const press = { mark: opens }
    const view = render(<Faces face="mark" box={MARK} coverPress={press} />)
    view.rerender(<Faces face="pill" box={MARK} held coverPress={press} />)
    fireEvent.pointerDown(leaving(), { pointerId: 1, button: 0 })
    expect(opens).not.toHaveBeenCalled()
    fireEvent.pointerUp(leaving(), { pointerId: 1, button: 0 })
    expect(opens).toHaveBeenCalledTimes(1)
    pointer('pointerup')
    act(() => { vi.runOnlyPendingTimers() })
    // The pill shows, then waits for the island under a copy of the pill.
    view.rerender(<Faces face="pill" box={PILL} coverPress={press} />)
    await act(async () => { for (const run of fx.runs.filter(open)) run.finish(); await drain() })
    expect(inView(faceEl())).toBe(true)
    view.rerender(<Faces face="island" box={PILL} held coverPress={press} />)
    expect(leaving().style.pointerEvents).toBe('auto')
    fireEvent.pointerDown(leaving(), { pointerId: 1, button: 0 })
    fireEvent.pointerUp(leaving(), { pointerId: 1, button: 0 })
    expect(opens).toHaveBeenCalledTimes(1)
  })

  it('a face that grew past the room keeps its own look over it in full while the window makes room, then grows into view in one motion', async () => {
    const view = render(<Faces face="pill" box={MARK} />)
    // A change that grew the face: the look it had before stays over it.
    view.rerender(<Faces face="pill" box={MARK} held />)
    const look = leaving().firstElementChild as HTMLElement
    expect(look).not.toBeNull()
    expect(inView(faceEl())).toBe(false)
    expect(fx.runs.some(run => run.target === look)).toBe(false)
    view.rerender(<Faces face="pill" box={ISLAND} />)
    expect(inView(faceEl())).toBe(true)
    const fades = fx.runs.filter(open).filter(run => run.target === look || run.target === faceEl())
    expect(fades.map(run => run.keyframes)).toEqual([{ opacity: [1, 0] }, { opacity: [0, 1] }])
    for (const run of [...fades, morphs().at(-1)!]) expect(run.options).toEqual(FACE_CHANGE)
  })

  it('a face that grew with room: its words fade in as the surface grows to them, its look before fading out, in one motion', () => {
    const view = render(<Faces face="pill" box={MARK} />)
    view.rerender(<Faces face="pill" box={ISLAND} />)
    expect(inView(faceEl())).toBe(true)
    const look = leaving().firstElementChild as HTMLElement
    expect(look).not.toBeNull()
    const morph = morphs().at(-1)!
    const fadeIn = fx.runs.find(run => run.target === faceEl())!
    const fadeOut = fx.runs.find(run => run.target === look)!
    expect(morph.keyframes).toMatchObject({ width: 480, height: 300 })
    expect(fadeIn.keyframes).toEqual({ opacity: [0, 1] })
    expect(fadeOut.keyframes).toEqual({ opacity: [1, 0] })
    for (const run of [morph, fadeIn, fadeOut]) expect(run.options).toEqual(FACE_CHANGE)
    // The face starts from nothing, so the surface is never wider than what shows.
    expect(fadeIn.cancelled || fadeIn.stopped).toBe(false)
  })

  it('a face that shrank: what left fades out as the surface shrinks to what stays, in one motion', async () => {
    const view = render(<Faces face="pill" box={ISLAND} />)
    view.rerender(<Faces face="pill" box={MARK} />)
    expect(inView(faceEl())).toBe(true)
    const look = leaving().firstElementChild as HTMLElement
    expect(look).not.toBeNull()
    expect(look.textContent).toBe('Click in Notes')
    const morph = morphs().at(-1)!
    expect(morph.keyframes).toMatchObject({ width: 160, height: 54 })
    const fadeOut = fx.runs.find(run => run.target === look)!
    const fadeIn = fx.runs.find(run => run.target === faceEl())!
    expect(fadeOut.keyframes).toEqual({ opacity: [1, 0] })
    expect(fadeIn.keyframes).toEqual({ opacity: [0, 1] })
    for (const run of [morph, fadeIn, fadeOut]) expect(run.options).toEqual(FACE_CHANGE)
    await act(async () => { for (const run of [morph, fadeIn, fadeOut]) run.finish(); await drain() })
    expect(leaving().childElementCount).toBe(0)
    expect(faceEl().style.opacity).toBe('')
  })

  it('a face that fades in again starts from nothing, not from where its last fade left it', async () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    await act(async () => { for (const run of fx.runs.filter(open)) run.finish(); await drain() })
    // Its words grew it: it fades in again, and draws nothing as that starts.
    view.rerender(<Faces face="mark" box={{ width: 200, height: 54 }} words="Working in Notes" />)
    const fadeIn = fx.runs.filter(open).find(run => run.target === faceEl())!
    expect(fadeIn.start).toBe(0)
    expect(fadeIn.keyframes).toEqual({ opacity: [0, 1] })
  })

  it('a face that changed size while the fades are under way: its look goes over it at what it drew, and every fade starts again from where it stands, with the move', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} words="Working in Notes" />)
    const pill = leaving().firstElementChild as HTMLElement
    const pillFade = fx.runs.find(run => run.target === pill)!
    const faceFade = fx.runs.find(run => run.target === faceEl())!
    act(() => { pillFade.to({ opacity: 0.3 }); faceFade.to({ opacity: 0.7 }) })
    // The words went before the fades ended: the face shrinks to the orb and Stop.
    view.rerender(<Faces face="mark" box={{ width: 70, height: 36 }} words="" />)
    expect(pillFade.cancelled).toBe(true)
    expect(faceFade.cancelled).toBe(true)
    const look = leaving().lastElementChild as HTMLElement
    expect(look).not.toBe(pill)
    expect(look.textContent).toBe('Working in Notes')
    expect(look.style.opacity).toBe('0.7')
    const fades = fx.runs.filter(open).filter(run => run.target !== surface())
    expect(fades.find(run => run.target === pill)?.keyframes).toEqual({ opacity: [0.3, 0] })
    expect(fades.find(run => run.target === look)?.keyframes).toEqual({ opacity: [0.7, 0] })
    expect(fades.find(run => run.target === faceEl())?.keyframes).toEqual({ opacity: [0, 1] })
    const morph = morphs().filter(open).at(-1)!
    expect(morph.keyframes).toMatchObject({ width: 70, height: 36 })
    for (const run of [...fades, morph]) expect(run.options).toEqual(FACE_CHANGE)
  })

  it('a new box while the fades are under way starts them again with the move, from where they stand', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    const pill = leaving().firstElementChild as HTMLElement
    const pillFade = fx.runs.find(run => run.target === pill)!
    const faceFade = fx.runs.find(run => run.target === faceEl())!
    act(() => { pillFade.to({ opacity: 0.6 }); faceFade.to({ opacity: 0.4 }) })
    // A box the face asked for once it laid out, with no look of its own to show.
    facesDrawNothing = true
    view.rerender(<Faces face="mark" box={{ width: 200, height: 54 }} />)
    expect(leaving().childElementCount).toBe(1)
    const fades = fx.runs.filter(open).filter(run => run.target !== surface())
    expect(fades.find(run => run.target === pill)?.keyframes).toEqual({ opacity: [0.6, 0] })
    expect(fades.find(run => run.target === faceEl())?.keyframes).toEqual({ opacity: [0.4, 1] })
    for (const run of [...fades, morphs().filter(open).at(-1)!]) expect(run.options).toEqual(FACE_CHANGE)
  })

  it('two changes in one frame keep the look the person saw, not one no frame drew', async () => {
    const view = render(<Faces face="mark" box={MARK} words="Look at Notes" />)
    await painted()
    // The step's words go, and the next step's come, before a frame draws.
    view.rerender(<Faces face="mark" box={MARK} words="" />)
    view.rerender(<Faces face="mark" box={MARK} words="Press Return in Notes" held />)
    const copy = leaving().lastElementChild as HTMLElement
    expect(copy.textContent).toBe('Look at Notes')
    expect(copy.style.opacity).toBe('')
  })

  it('a change made as a frame lays out, after its callbacks and before its paint, keeps the look that frame drew', async () => {
    const view = render(<Faces face="mark" box={MARK} words="Add milk to my gr" />)
    await painted()
    // A key: the words change, and the face keeps its size.
    view.rerender(<Faces face="mark" box={MARK} words="Add milk to my gro" />)
    // The frame's callbacks run, and as it lays out the face is read wider.
    await act(async () => {
      await new Promise<void>(resolve => {
        requestAnimationFrame(() => {
          view.rerender(<Faces face="mark" box={{ width: 200, height: 54 }} words="Add milk to my gro" />)
          resolve()
        })
      })
    })
    // No frame drew the words of that key: the look is the one before it.
    const look = leaving().lastElementChild as HTMLElement
    expect(look.textContent).toBe('Add milk to my gr')
  })

  it('a face that changed but kept its size swaps at once, with no fade', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="pill" box={PILL} />)
    expect(fx.runs).toHaveLength(0)
    expect(leaving().childElementCount).toBe(0)
  })

  it('the copy adds up with the face under it, in a group of their own, so what both show stays steady', () => {
    const view = render(<Faces face="pill" box={PILL} />)
    view.rerender(<Faces face="mark" box={MARK} />)
    const copy = leaving().firstElementChild as HTMLElement
    expect(copy.style.mixBlendMode).toBe('plus-lighter')
    expect(leaving().parentElement).toHaveClass('isolate')
    expect(leaving().parentElement).toContainElement(faceEl())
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

  /** What shows now is inside the size the window took, the surface included.
   *  A face in view larger than the surface is one the surface is on its way
   *  to: its edge moves out to a box that holds the face as the face fades in. */
  function whole(win: Win) {
    const room = win.size()
    const drawn = drawnOf(surface())
    expect(within(drawn, room), `surface ${JSON.stringify(drawn)} in window ${JSON.stringify(room)}`).toBe(true)
    const face = faceEl()
    if (inView(face)) {
      expect(within(sizeOf(face), room), `face ${JSON.stringify(sizeOf(face))} in window ${JSON.stringify(room)}`).toBe(true)
      if (!within(sizeOf(face), drawn)) {
        const move = morphs().filter(open).at(-1)
        const to = move ? { width: Number(move.keyframes.width), height: Number(move.keyframes.height) } : null
        expect(within(sizeOf(face), to), `face ${JSON.stringify(sizeOf(face))} past surface ${JSON.stringify(drawn)} moving to ${JSON.stringify(to)}`).toBe(true)
        expect(fx.runs.filter(open).some(run => run.target === face && endOf(run.keyframes.opacity) === 1), 'a face past the surface fades in').toBe(true)
      }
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
     *  one step at a time, checking each. A move and the fades it started end
     *  together (`FACE_CHANGE`), so the move is let finish first. */
    const arrive = async () => {
      const first = () => morphs().find(open) ?? fx.runs.find(open)
      for (let run = first(); run; run = first()) {
        const now = run
        await act(async () => { now.finish(); await drain() })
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

  it('pill to island: the pill stays until the window took the island, then the surface grows to it as it fades in', async () => {
    const { win, show, arrive } = await mounted('pill', PILL_FACE)
    await show('island', ISLAND_FACE)
    expect(inView(faceEl())).toBe(false)
    expect(win.report.mock.calls).toEqual([[ISLAND_FACE]])
    await arrive()
    expect(inView(faceEl())).toBe(false)
    await win.answer()
    whole(win)
    expect(inView(faceEl())).toBe(true)
    await arrive()
    expect(inView(faceEl())).toBe(true)
    expect(drawnOf(surface())).toEqual(ISLAND_FACE)
  })

  it('capsule to done: the capsule stays until the window took the done mark, which grows into view', async () => {
    const { win, show, arrive } = await mounted('mark', CAPSULE)
    await show('mark', DONE)
    expect(inView(faceEl())).toBe(false)
    expect(win.report.mock.calls).toEqual([[DONE]])
    await win.answer()
    whole(win)
    expect(inView(faceEl())).toBe(true)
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

  it('a face changed to a larger box the room holds fades in as the surface grows back to it', async () => {
    const { win, show, arrive } = await mounted('island', ISLAND_FACE)
    await show('mark', CAPSULE)
    // The capsule is part way there when the island comes back.
    act(() => morphs().at(-1)!.to({ width: 300, height: 150 }))
    const before = fx.runs.length
    await show('island', ISLAND_FACE)
    expect(inView(faceEl())).toBe(true)
    expect(win.report).not.toHaveBeenCalled()
    // The fade the move started again with it is the one under way.
    const fade = fx.runs.slice(before).filter(open).find(run => run.target === faceEl())
    expect(fade?.keyframes).toEqual({ opacity: [0, 1] })
    expect(fade?.options).toEqual(FACE_CHANGE)
    expect(morphs().filter(open).at(-1)?.keyframes).toMatchObject(ISLAND_FACE)
    await arrive()
    expect(inView(faceEl())).toBe(true)
    expect(drawnOf(surface())).toEqual(ISLAND_FACE)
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
