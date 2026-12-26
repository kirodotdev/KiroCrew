/**
 * The desktop agent panel's one surface. The orb, the input pill, the mark
 * and the island are faces of it: the surface stays the same element while
 * its size moves from one face's to the next. Its corners are 18 pt on every
 * face, so a one-row face is a capsule and the orb a circle. The
 * ghost sits on the surface, not on a face, so it stays in the orb's spot the
 * whole way.
 *
 * The surface's edge follows what it shows. A change of face, or of a face's
 * size (a step's words that come or go, a reveal, a reply), is one motion
 * (`FACE_CHANGE`): the surface moves to the new size while a still copy of what
 * it showed fades out over the new face, which fades in, both clipped by the
 * moving edge. So the words that come grow the surface as they fade in, and
 * the words that go fade out as it shrinks to what stays. The copy and the face
 * add up (`plus-lighter`, in a group of their own), so what both show (the
 * slot's Stop, the field) stays steady through the fades. A change while that
 * motion is under way puts the face's look, as a frame last drew it, over it
 * at what it drew, and the move and every fade start again from where they
 * stand, so they still end together. Under reduced motion
 * the surface takes each size at once and the faces swap without a fade; it
 * is still the one surface, with the ghost in the same spot.
 *
 * A face is in view only inside room the window has, so the window's edge
 * never cuts it:
 * - Larger than the room the window answered for, the face waits out of view
 *   (`IslandFit.held`) while the window grows. What the last frame showed
 *   stays over it, still, the whole time: each copy where its fade stood, and
 *   the face's own look as that frame drew it, at the opacity it drew. So the
 *   surface is never empty and never shows a look no frame drew, and it keeps
 *   that size. Once the window took the room, the surface grows to the face
 *   and the copies give way to it in the one motion above.
 * - A click on that copy, pressed and let go on one thing, does what it would
 *   do on the face it shows: on a control, what the live face's control of the
 *   same name does (`actAs`), and nothing when it has none; on the capsule,
 *   opening the island (`coverPress`). A card's answers have no name, so no
 *   answer goes through a copy. A press already held as the copy
 *   comes ends on what it began on (`pressed`): a face that grows under the
 *   pointer, as a reveal does, takes no press from Stop.
 * - Kept to a room the window did not grow past (`IslandFit.clamp`), the face
 *   shows inside that room with its own overflow rules.
 * A face out of view keeps the keyboard focus, so words typed into its field
 * land there and show with it. Nothing else on it takes the keyboard, or a
 * click a screen reader makes: Tab stays where it is, and a control answers
 * only when the copy over it shows one of the same name, as for the pointer.
 *
 * The surface clips and never scrolls (`overflow: clip`), so no focus and no
 * `scrollIntoView` inside a face can slide the ghost or Stop out of view; a
 * face's own boxes scroll by themselves.
 *
 * A run's ending fades the whole surface out (`fading`, `MARK_FADE_MS`)
 * before the panel hides. Taken back by a summons, the surface holds where
 * that fade stood while the change it comes back with moves and fades, and
 * comes back up from there once it holds still, so what it showed only fades
 * and never shows more than the frame before. A surface the fade took to
 * nothing takes the new face at once, and comes up with it.
 */
import { Component, useCallback, useEffect, useLayoutEffect, useRef, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react'
import { animate } from 'framer-motion'
import { roomStyle, type IslandFit, type IslandSize } from './useIslandWindow'
import { MARK_FADE_MS, type IslandView } from './useIslandView'
import { FACE_CHANGE } from './desktopAgentMotion'
// Set on a face while it waits out of view; a card's arm waits on it too.
import { AWAY_ATTR } from '../../components/pressArm'
import { ACTS, actOf } from './desktopAgentActs'
import { useFirstClick } from './DesktopAgentHide'


/** A fade the surface started. One it takes back is cancelled, never stopped:
 *  framer-motion's `stop` writes the value it sampled back to the element on
 *  the next frame, after the surface set its own, so a face it put out of view
 *  would show again at that value. `cancel` returns the element to where the
 *  fade began: a face to out of view, a copy to full view. `pause` holds it
 *  where it stands, with nothing written. */
interface Fade { cancel: () => void; pause: () => void }

const sameSize = (a: IslandSize | null, b: IslandSize | null) => a !== null && b !== null && a.width === b.width && a.height === b.height

/** The opacity *el* draws at now, a fade under way included. */
function drawnOpacity(el: HTMLElement): number {
  const now = Number.parseFloat(getComputedStyle(el).opacity)
  if (Number.isFinite(now)) return now
  const own = Number.parseFloat(el.style.opacity)
  return Number.isFinite(own) ? own : 1
}

interface LeavingFace {
  copy: HTMLElement
  /** The face the copy shows. */
  face: IslandView
  /** The opacity the face drew at as it was copied. */
  shown: number
  /** Where each scrolled element of the face was, in document order. */
  scrolls: { index: number; top: number; left: number }[]
}

/**
 * A still copy of a face, to show over the surface: no ids, test ids or live
 * regions, nothing to focus or click (each node of it takes no pointer events,
 * whatever its own classes say, so a press goes through it to the face it
 * fades over), its fields holding the words they held. A face that drew
 * nothing has nothing to copy.
 */
function leavingFace(face: HTMLElement): LeavingFace | null {
  const box = face.getBoundingClientRect()
  if (!box.width || !box.height) return null
  const shows = face.dataset.desktopAgentFace
  if (shows !== 'orb' && shows !== 'pill' && shows !== 'island' && shows !== 'mark') return null
  const copy = face.cloneNode(true) as HTMLElement
  const from = [face, ...face.querySelectorAll<HTMLElement>('*')]
  const to = [copy, ...copy.querySelectorAll<HTMLElement>('*')]
  const scrolls: LeavingFace['scrolls'] = []
  to.forEach((node, index) => {
    for (const name of ['id', 'data-testid', 'data-desktop-agent-face', 'aria-live', 'role', AWAY_ATTR]) node.removeAttribute(name)
    node.style.pointerEvents = 'none'
    const source = from[index]
    if (node instanceof HTMLInputElement && source instanceof HTMLInputElement) node.value = source.value
    if (source && (source.scrollTop || source.scrollLeft)) scrolls.push({ index, top: source.scrollTop, left: source.scrollLeft })
  })
  copy.setAttribute('aria-hidden', 'true')
  copy.setAttribute('inert', '')
  // A copy shows in full whatever the face's fade had reached: a face fading
  // in carries the fade's start, not what it drew.
  copy.style.opacity = ''
  return { copy, face: shows, shown: drawnOpacity(face), scrolls }
}

interface FaceSwapProps {
  face: IslandView
  /** The room the face keeps to, or null. */
  clamp: IslandSize | null
  onContent: (el: HTMLElement | null) => void
  children: ReactNode
}

/** The face on the surface now. A class, because what the surface showed has
 *  to be copied before React changes it. */
class FaceSwap extends Component<FaceSwapProps> {
  content: HTMLElement | null = null

  /** The face the surface changed from, copied as it was in view; the surface takes it. */
  left: LeavingFace | null = null

  /** The face as it was in view before its newest change: what the surface
   *  fades out over it as its size changes, and keeps over it while the
   *  window makes room. Copied before a change only once a frame drew the
   *  change before it, so two changes in one frame keep the look the person
   *  saw, not one no frame drew. */
  look: LeavingFace | null = null

  /** A frame drew the face since its last change. */
  private drawn = true
  private frame = 0
  private painted: ReturnType<typeof setTimeout> | undefined

  private readonly setContent = (el: HTMLDivElement | null) => {
    this.content = el
    this.props.onContent(el)
  }

  /** The face changed: no frame drew it yet. A frame drew it once that
   *  frame's paint is past, in the task after its callbacks: a change made
   *  between the callbacks and the paint (a size the window's observer reads
   *  as the frame lays out) was never drawn. */
  private changed() {
    if (typeof requestAnimationFrame !== 'function') return
    this.drawn = false
    cancelAnimationFrame(this.frame)
    clearTimeout(this.painted)
    this.frame = requestAnimationFrame(() => {
      this.painted = setTimeout(() => { this.drawn = true })
    })
  }

  getSnapshotBeforeUpdate(): LeavingFace | null {
    const el = this.content
    return el && !el.hasAttribute(AWAY_ATTR) ? leavingFace(el) : null
  }

  componentDidMount() {
    this.changed()
  }

  componentDidUpdate(prev: FaceSwapProps, _state: unknown, before: LeavingFace | null) {
    if (prev.face !== this.props.face) {
      this.left = this.drawn || !this.look ? before : this.look
      this.look = null
    } else if (before && (this.drawn || !this.look)) {
      this.look = before
    }
    this.changed()
  }

  componentWillUnmount() {
    if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(this.frame)
    clearTimeout(this.painted)
  }

  render() {
    const { face, clamp, children } = this.props
    return (
      <div
        key={face}
        ref={this.setContent}
        className="absolute top-0 left-0 w-max"
        data-desktop-agent-face={face}
        style={clamp ? roomStyle(clamp) : undefined}
      >
        {children}
      </div>
    )
  }
}

/** A copy over the face: the face the surface left, or the face's own look
 *  before it changed size. */
interface Cover {
  node: HTMLElement
  /** The face the copy shows. */
  face: IslandView
  /** Its fade out, held while the face waits for room, or null while it
   *  stays where it stands. */
  fade: Fade | null
}

/** The control of *root* at a place: the smallest of those with a name there, as
 *  the opened run's orb is its whole head row under the row's controls, else the
 *  first of those without one. By their boxes: a copy takes no pointer. */
function controlAt(root: HTMLElement, x: number, y: number): { el: Element; box: DOMRect } | undefined {
  const under = (controls: NodeListOf<Element>) => [...controls]
    .map(el => ({ el, box: el.getBoundingClientRect() }))
    .filter(({ box }) => within(x, y, box))
    .sort((a, b) => a.box.width * a.box.height - b.box.width * b.box.height)[0]
  return under(root.querySelectorAll(ACTS)) ?? under(root.querySelectorAll('button, input, a'))
}
const within = (x: number, y: number, r: DOMRect) => x >= r.left && x < r.right && y >= r.top && y < r.bottom

export interface DesktopAgentSurfaceProps {
  face: IslandView
  fit: IslandFit
  still: boolean
  /** The ghost, which stays on the surface through every face. */
  ghost: ReactNode
  /** What a click on the background of a copy of a face does while that copy
   *  covers the face out of view: what one on the face it shows would. */
  coverPress?: Partial<Record<IslandView, () => void>>
  /** A run's ending: the whole surface fades out before the panel hides. */
  fading?: boolean
  /** Told in every commit, before a paint, whether the face is in view: not
   *  while it waits for the window's room. */
  onShow?: (shown: boolean) => void
  children: ReactNode
}

export default function DesktopAgentSurface({ face, fit, still, ghost, coverPress, fading = false, onShow, children }: DesktopAgentSurfaceProps) {
  /** What the ending's fade fades: the surface, its ghost and its edge. */
  const fader = useRef<HTMLDivElement | null>(null)
  /** That fade, or the surface's way back from it, and whether that way back
   *  is held; whether the surface is fading out, as of this commit; and
   *  whether it is back from a fade that took it to nothing, and not yet up
   *  in full. */
  const whole = useRef<Fade | null>(null)
  const held = useRef(false)
  const gone = useRef(fading)
  const bare = useRef(false)
  const surface = useRef<HTMLDivElement | null>(null)
  const layer = useRef<HTMLDivElement | null>(null)
  const swap = useRef<FaceSwap | null>(null)
  const content = useRef<HTMLElement | null>(null)
  const placed = useRef(false)
  /** The copies over the face, oldest first. */
  const covers = useRef<Cover[]>([])
  /** The face last in view, the box the surface was given for it then, and
   *  its fade in. */
  const inView = useRef<IslandView | null>(null)
  const inViewBox = useRef<IslandSize | null>(null)
  const fadeIn = useRef<Fade | null>(null)
  const { box, clamp, contentRef, settled, check } = fit

  const onContent = useCallback((el: HTMLElement | null) => {
    content.current = el
    contentRef(el)
  }, [contentRef])

  const dropCovers = useCallback(() => {
    for (const now of covers.current) {
      now.fade?.cancel()
      now.node.remove()
    }
    covers.current = []
  }, [])

  /** Shows *copy* over the face, over any copies there, at *opacity*. A copy
   *  adds up with what is under it (`plus-lighter`), so where the copies and
   *  the face show the same, their fades leave it steady. A copy already over
   *  the face stays where it stands. */
  const addCover = useCallback((copy: LeavingFace, opacity: number) => {
    const host = layer.current
    if (!host || opacity <= 0 || covers.current.some(now => now.node === copy.copy)) return
    copy.copy.style.mixBlendMode = 'plus-lighter'
    copy.copy.style.opacity = opacity >= 1 ? '' : String(opacity)
    host.appendChild(copy.copy)
    const nodes = [copy.copy, ...copy.copy.querySelectorAll<HTMLElement>('*')]
    for (const { index, top, left } of copy.scrolls) {
      const node = nodes[index]
      if (node) { node.scrollTop = top; node.scrollLeft = left }
    }
    covers.current.push({ node: copy.copy, face: copy.face, fade: null })
  }, [])

  /** The surface's way back from an ending's fade, held where it stands: a
   *  move or a change's fades come under way, or the face waits for room. */
  const holdRise = useCallback(() => {
    if (gone.current || !whole.current) return
    whole.current.pause()
    held.current = true
  }, [])

  /** The surface back from an ending's fade comes up from where it stands,
   *  in the one motion (`FACE_CHANGE`), once it holds still: no move and no
   *  fade of a change under way, and the face in view. Until then a copy of
   *  what it showed fades under a surface that holds, so what the screen
   *  shows of it only falls. */
  const riseWhenStill = useCallback(() => {
    const el = fader.current
    // Up in full, the surface has no opacity of its own; on its way up, it goes on.
    if (!el?.style.opacity || gone.current || (whole.current && !held.current)) return
    if (surface.current?.dataset.morphing === 'true' || fadeIn.current || covers.current.some(now => now.fade)) return
    if (content.current?.hasAttribute(AWAY_ATTR)) return
    const from = drawnOpacity(el)
    whole.current?.cancel()
    whole.current = null
    held.current = false
    if (from >= 1) {
      bare.current = false
      el.style.opacity = ''
      return
    }
    el.style.opacity = String(from)
    const fade = animate(el, { opacity: [from, 1] }, FACE_CHANGE)
    whole.current = fade
    void fade.then(() => {
      if (whole.current !== fade) return
      whole.current = null
      bare.current = false
      el.style.opacity = ''
    })
  }, [])

  /** A press is held down: the layer over a face that waits lets it end on the
   *  control it began on. */
  const pressed = useRef(false)
  const takePresses = useCallback(() => {
    if (layer.current) layer.current.style.pointerEvents = content.current?.hasAttribute(AWAY_ATTR) && !pressed.current ? 'auto' : ''
  }, [])
  useEffect(() => {
    const down = () => { pressed.current = true }
    // The click of this press comes with its release, before the next task.
    const up = () => { setTimeout(() => { pressed.current = false; takePresses() }, 0) }
    window.addEventListener('pointerdown', down, true)
    window.addEventListener('pointerup', up, true)
    window.addEventListener('pointercancel', up, true)
    return () => {
      window.removeEventListener('pointerdown', down, true)
      window.removeEventListener('pointerup', up, true)
      window.removeEventListener('pointercancel', up, true)
    }
  }, [takePresses])
  /** The press under way on a copy: aborted as it ends. */
  const coverHeld = useRef<AbortController | null>(null)
  useEffect(() => () => coverHeld.current?.abort(), [])
  /** A press on a copy is a whole click: it acts as it comes up on what it went
   *  down on, and a release elsewhere or a cancelled one does nothing. A copied
   *  control acts through the live one of its name (`actAs`), wherever the face
   *  under it has it; with none there, as when the words a Send names went, and
   *  for a control with no name, nothing happens. The copy's background, and an
   *  orb that opens the run as it does, are the face's (`coverPress`). */
  const pressCopy = (e: ReactPointerEvent<HTMLElement>) => {
    coverHeld.current?.abort()
    const copy = covers.current.at(-1)
    if (!copy || e.button !== 0) return
    const on = controlAt(copy.node, e.clientX, e.clientY)
    const act = on ? actOf(on.el) : 'open'
    const box = on?.box ?? copy.node.getBoundingClientRect()
    const held = new AbortController()
    coverHeld.current = held
    const end = (up: PointerEvent) => {
      if (up.pointerId !== e.pointerId) return
      held.abort()
      if (up.type !== 'pointerup' || !within(up.clientX, up.clientY, box)) return
      const opens = act === 'open' ? coverPress?.[copy.face] : undefined
      if (opens) opens()
      else if (on) [...content.current?.querySelectorAll<HTMLElement>(ACTS) ?? []].find(el => actOf(el) === act)?.click()
    }
    for (const type of ['pointerup', 'pointercancel'] as const) document.addEventListener(type, end, { capture: true, signal: held.signal })
  }

  // The click that activates the window lands on what the person sees: the copy
  // while it covers a face that waits, else the face.
  const actAt = useCallback((x: number, y: number) => {
    const copy = content.current?.hasAttribute(AWAY_ATTR) ? covers.current.at(-1) : undefined
    const el = copy ? controlAt(copy.node, x, y)?.el : document.elementFromPoint(x, y)?.closest(ACTS)
    return el ? actOf(el) : null
  }, [])
  useFirstClick(actAt)

  // The keyboard's half of `pressCopy`: a face nobody sees yet is reached by
  // neither Tab, wherever the keys are, nor a key's click (its `detail` is 0; a
  // pointer's click there began before the copy came), and no handler of the
  // face hears what is called off.
  const faces = useRef<HTMLDivElement | null>(null)
  const unplaced = fit.placed === false
  useEffect(() => {
    const el = faces.current
    if (!el) return
    const away = () => unplaced || content.current?.hasAttribute(AWAY_ATTR) === true
    const callOff = (e: Event) => { e.preventDefault(); e.stopPropagation() }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Tab' && away()) callOff(e) }
    const onClick = (e: MouseEvent) => {
      if (e.detail > 0 || !away()) return
      const control = e.target instanceof Element ? e.target.closest(ACTS) : null
      const act = control && actOf(control)
      const copy = unplaced ? undefined : covers.current.at(-1)
      if (!act || !copy || ![...copy.node.querySelectorAll(ACTS)].some(on => actOf(on) === act)) callOff(e)
    }
    window.addEventListener('keydown', onKey, true)
    el.addEventListener('click', onClick, true)
    return () => {
      window.removeEventListener('keydown', onKey, true)
      el.removeEventListener('click', onClick, true)
    }
  }, [unplaced])

  /** Holds every copy over the face where it stands, a fade under way
   *  included, and the surface's way back from an ending's fade. */
  const holdCovers = useCallback(() => {
    for (const now of covers.current) now.fade?.pause()
    holdRise()
  }, [holdRise])

  /** The fades of the one motion (`FACE_CHANGE`, the surface's move's time and
   *  easing), each from where it stands now: every copy over the face fades
   *  out, and the face fades in, from nothing when *fromNothing*. They start
   *  again with each change and each move, so the edge and what it shows end
   *  together. A surface on its way back from an ending's fade holds where
   *  it stands while they run, and comes up once they ended. */
  const inStep = useCallback((fromNothing: boolean) => {
    holdRise()
    for (const now of [...covers.current]) {
      const from = drawnOpacity(now.node)
      now.fade?.cancel()
      now.fade = null
      if (from <= 0) {
        covers.current = covers.current.filter(other => other !== now)
        now.node.remove()
        continue
      }
      now.node.style.opacity = from >= 1 ? '' : String(from)
      const fade = animate(now.node, { opacity: [from, 0] }, FACE_CHANGE)
      now.fade = fade
      void fade.then(() => {
        if (now.fade !== fade) return
        covers.current = covers.current.filter(other => other !== now)
        now.node.remove()
        riseWhenStill()
      })
    }
    const el = content.current
    if (!el) return
    const from = fromNothing ? 0 : drawnOpacity(el)
    fadeIn.current?.cancel()
    fadeIn.current = null
    if (from >= 1) {
      el.style.opacity = ''
      return
    }
    el.style.opacity = String(from)
    const fade = animate(el, { opacity: [from, 1] }, FACE_CHANGE)
    fadeIn.current = fade
    void fade.then(() => {
      if (fadeIn.current !== fade) return
      fadeIn.current = null
      if (!el.hasAttribute(AWAY_ATTR)) el.style.opacity = ''
      riseWhenStill()
    })
  }, [holdRise, riseWhenStill])

  /**
   * Puts the face in view or out of it, from what the fit says now, and starts
   * the fades of a change. Runs in every commit, before a paint.
   */
  const apply = useCallback(() => {
    const el = content.current
    const swapper = swap.current
    if (!el || !swapper) return
    const hold = check()
    onShow?.(!hold.held)
    // A face the surface changed from, as it was in view, covers the next one,
    // at what it drew.
    // A surface back from a fade that took it to nothing shows nothing of what
    // it showed before.
    const left = swapper.left
    swapper.left = null
    if (left && !bare.current) addCover(left, left.shown)
    if (hold.held) {
      const wasInView = !el.hasAttribute(AWAY_ATTR)
      fadeIn.current?.cancel()
      fadeIn.current = null
      el.setAttribute(AWAY_ATTR, '')
      takePresses()
      el.style.opacity = '0'
      // What the last frame showed stays, still, until the window has the
      // room: each copy where it stands, and over them, in place of a face
      // that was in view, its look as that frame drew it, at what it drew.
      if (wasInView && swapper.look && inView.current === face && !bare.current) addCover(swapper.look, swapper.look.shown)
      holdCovers()
      return
    }
    const away = el.hasAttribute(AWAY_ATTR)
    el.removeAttribute(AWAY_ATTR)
    takePresses()
    const before = inView.current
    const resized = !sameSize(inViewBox.current, hold.box)
    inView.current = face
    inViewBox.current = hold.box
    if (still || before === null || bare.current) {
      // At once: the first face, every face under reduced motion, and a face
      // on a surface that comes back from nothing, which comes up with it.
      fadeIn.current?.cancel()
      fadeIn.current = null
      el.style.opacity = ''
      dropCovers()
      riseWhenStill()
      return
    }
    if (before !== face || away) {
      // A new face, or one back in view, gives way to nothing: what showed
      // before fades out over it as it fades in. A new face's element is new,
      // so the fade under way was the face before's.
      if (before !== face) fadeIn.current = null
      inStep(true)
    } else if (resized && swapper.look) {
      // The face in view changed size: its look before the change, at what it
      // drew, fades out over it as it fades in again, while the surface moves.
      // A change while the fades are under way starts them again from there.
      addCover(swapper.look, drawnOpacity(el))
      inStep(true)
    }
    riseWhenStill()
  }, [check, onShow, addCover, inStep, riseWhenStill, face, still, holdCovers, dropCovers, takePresses])

  // A run's ending fades the whole surface out, at once under reduced motion.
  // Taken back, the surface holds where the fade stood, and comes up from
  // there once it holds still (`riseWhenStill`). Runs before the move and
  // `apply`, which read it.
  useLayoutEffect(() => {
    gone.current = fading
    const el = fader.current
    if (!el) return
    const from = drawnOpacity(el)
    whole.current?.cancel()
    whole.current = null
    held.current = false
    bare.current = !fading && !still && from <= 0
    if (!fading) {
      el.style.opacity = still || from >= 1 ? '' : String(from)
      return
    }
    if (still || from <= 0) {
      el.style.opacity = '0'
      return
    }
    el.style.opacity = String(from)
    whole.current = animate(el, { opacity: [from, 0] }, { duration: MARK_FADE_MS / 1000 })
  }, [fading, still])

  // Strict Mode runs this and then every effect again: a surface that was
  // just given its first box takes it at once then too.
  useEffect(() => () => { placed.current = false }, [])

  // The surface moves to the box the window has room for, in the one motion its fades take: fades under way start
  // again with the move, from where they stand, and a way back from an
  // ending's fade holds until it ends. The first box, every box under reduced
  // motion, and every box of a surface back from nothing, it takes at once.
  useLayoutEffect(() => {
    const el = surface.current
    if (!el || !box) return
    if (!placed.current || still || bare.current) {
      placed.current = true
      el.style.width = `${box.width}px`
      el.style.height = `${box.height}px`
      el.dataset.morphing = 'false'
      settled(box)
      return
    }
    el.dataset.morphing = 'true'
    holdRise()
    let current = true
    const morph = animate(el, { width: box.width, height: box.height }, FACE_CHANGE)
    const shown = content.current
    if (shown && !shown.hasAttribute(AWAY_ATTR) && (fadeIn.current || covers.current.some(now => now.fade))) inStep(false)
    void morph.then(() => {
      if (!current) return
      el.dataset.morphing = 'false'
      settled(box)
      riseWhenStill()
    })
    return () => {
      current = false
      morph.stop()
    }
  }, [box, face, still, settled, inStep, holdRise, riseWhenStill])

  // Every commit: the face in view only inside room the window has.
  useLayoutEffect(() => { apply() })

  return (
    <div ref={fader} data-testid="desktop-agent-fade">
      <div
        ref={surface}
        className="relative overflow-clip rounded-[18px] bg-bg-elevated text-text"
        data-testid="desktop-agent-surface"
        data-face={face}
        data-desktop-agent-surface=""
      >
        {/* The face and the copy over it, a group of their own: the copy adds
            up with the face, not with the surface under both. */}
        <div ref={faces} className="absolute inset-0 isolate" data-testid="desktop-agent-faces">
          <FaceSwap ref={swap} face={face} clamp={clamp} onContent={onContent}>
            {children}
          </FaceSwap>
          <div
            ref={layer}
            aria-hidden="true"
            className="pointer-events-none absolute inset-0"
            data-testid="desktop-agent-leaving"
            onPointerDown={pressCopy}
          />
        </div>
        {ghost}
        <span aria-hidden="true" className="pointer-events-none absolute inset-0 rounded-[inherit] border border-border-strong" data-desktop-agent-edge="" />
      </div>
    </div>
  )
}
