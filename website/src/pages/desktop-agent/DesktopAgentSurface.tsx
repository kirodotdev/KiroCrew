/**
 * The desktop agent panel's one surface. The input pill, the mark and the
 * island are three faces of it: the surface stays the same element while its
 * size and corners move from one face's to the next, the face it leaves fades
 * out over it, and the new face fades in. The ghost sits on the surface, not
 * on a face, so it stays in view the whole way. Under reduced motion the
 * surface takes each size at once and the faces swap without a fade; it is
 * still the one surface, with the ghost in the same spot.
 *
 * A face is in view only inside room it fits, so no face is ever cut by the
 * window's edge or the surface's:
 * - Larger than the room the window answered for, the face waits out of view
 *   (`IslandFit.held`) while the window grows, and while the surface then
 *   grows toward it. What the surface showed stays over it in full the whole
 *   time, a still copy, so the surface is never empty: the copy goes only as
 *   the face comes in. A face the surface changed to fades in as the copy
 *   fades out; a face that only grew shows at once in place of its copy.
 * - A press on that copy does what a press on the face it shows would do
 *   (`coverPress`): a press on a copy of the capsule opens the island. A copy
 *   of any other face takes the press and does nothing, so no press lands on
 *   a control nobody can see.
 * - Kept to a room the window did not grow past (`IslandFit.clamp`), the face
 *   shows inside that room with its own overflow rules.
 * A face out of view keeps the keyboard focus, so words typed into its field
 * land there and show with it.
 */
import { Component, useCallback, useLayoutEffect, useRef, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react'
import { animate } from 'framer-motion'
import { roomStyle, type IslandFit, type IslandSize } from './useIslandWindow'
import type { IslandView } from './useIslandView'

/** The surface's change of size and corners. It eases out without overshoot,
 *  so it never draws past the room the window made for it. */
const MORPH = { duration: 0.32, ease: [0.32, 0.72, 0, 1] as [number, number, number, number] }
/** How long the face the surface leaves takes to fade out. */
const LEAVE_S = 0.12
/** How the face the surface takes fades in. */
const ENTER = { duration: 0.18 }

/** Each face's corners, from the theme's radius scale. The mark is one row, so
 *  its corners round it into a capsule. */
const FACE_CORNERS: Record<IslandView, string> = {
  pill: 'rounded-xl',
  island: 'rounded-xl',
  mark: 'rounded-4xl',
}

/** Set on a face while it waits out of view. */
const AWAY_ATTR = 'data-away'

/** A fade the surface started. One it takes back is cancelled, never stopped:
 *  framer-motion's `stop` writes the value it sampled back to the element on
 *  the next frame, after the surface set its own, so a face it put out of view
 *  would show again at that value. `cancel` returns the element to where the
 *  fade began: a face to out of view, a copy to full view. */
interface Fade { cancel: () => void }

/** The corner radius a face's content asks for, in px, or null where no style
 *  sets one. */
function cornerRadius(content: HTMLElement): number | null {
  const radius = Number.parseFloat(getComputedStyle(content).borderTopLeftRadius)
  return Number.isFinite(radius) ? radius : null
}

/** Whether *target* is larger than *now* in either dimension. */
const growsPast = (target: IslandSize, now: IslandSize) => target.width > now.width || target.height > now.height

interface LeavingFace {
  copy: HTMLElement
  /** The face the copy shows. */
  face: IslandView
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
  if (shows !== 'pill' && shows !== 'island' && shows !== 'mark') return null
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
  return { copy, face: shows, scrolls }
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
   *  keeps over it while it grows into room. */
  look: LeavingFace | null = null

  private readonly setContent = (el: HTMLDivElement | null) => {
    this.content = el
    this.props.onContent(el)
  }

  getSnapshotBeforeUpdate(): LeavingFace | null {
    const el = this.content
    return el && !el.hasAttribute(AWAY_ATTR) ? leavingFace(el) : null
  }

  componentDidUpdate(prev: FaceSwapProps, _state: unknown, before: LeavingFace | null) {
    if (prev.face !== this.props.face) {
      this.left = before
      this.look = null
    } else if (before) {
      this.look = before
    }
  }

  render() {
    const { face, clamp, children } = this.props
    return (
      <div
        key={face}
        ref={this.setContent}
        className={`absolute top-0 left-0 w-max ${FACE_CORNERS[face]}`}
        data-desktop-agent-face={face}
        style={clamp ? roomStyle(clamp) : undefined}
      >
        {children}
      </div>
    )
  }
}

/** A copy over the face: the face the surface left, or the face's own look. */
interface Cover {
  node: HTMLElement
  /** `left`: the face the surface changed from; `look`: this face before it grew. */
  kind: 'left' | 'look'
  /** The face the copy shows. */
  face: IslandView
  fading: boolean
  fade: Fade | null
}

export interface DesktopAgentSurfaceProps {
  face: IslandView
  fit: IslandFit
  still: boolean
  /** The ghost, which stays on the surface through every face. */
  ghost: ReactNode
  /** What a press on a copy of a face does while that copy covers the face
   *  out of view: the press the face it shows would take. A face with none
   *  here takes no press as a copy. */
  coverPress?: Partial<Record<IslandView, (e: ReactPointerEvent<HTMLElement>) => void>>
  children: ReactNode
}

export default function DesktopAgentSurface({ face, fit, still, ghost, coverPress, children }: DesktopAgentSurfaceProps) {
  const surface = useRef<HTMLDivElement | null>(null)
  const layer = useRef<HTMLDivElement | null>(null)
  const swap = useRef<FaceSwap | null>(null)
  const content = useRef<HTMLElement | null>(null)
  const placed = useRef(false)
  /** The surface is moving to a box larger than it was in some dimension. */
  const growing = useRef(false)
  /** The copy over the face, or null. */
  const cover = useRef<Cover | null>(null)
  /** The face last brought into view, and its fade in. */
  const inView = useRef<IslandView | null>(null)
  const fadeIn = useRef<Fade | null>(null)
  /** `apply` as of the newest commit, for the surface's arrival to run. */
  const applied = useRef<() => void>(() => {})
  const { box, clamp, contentRef, settled, check } = fit

  const onContent = useCallback((el: HTMLElement | null) => {
    content.current = el
    contentRef(el)
  }, [contentRef])

  /** The surface's size now, as drawn, or null before it has one. */
  const drawn = useCallback((): IslandSize | null => {
    const el = surface.current
    if (!el || !placed.current) return null
    const rect = el.getBoundingClientRect()
    return { width: Math.ceil(rect.width), height: Math.ceil(rect.height) }
  }, [])

  const dropCover = useCallback(() => {
    const now = cover.current
    cover.current = null
    if (!now) return
    now.fade?.cancel()
    now.node.remove()
  }, [])

  const fadeCover = useCallback(() => {
    const now = cover.current
    if (!now || now.fading) return
    if (still) {
      dropCover()
      return
    }
    now.fading = true
    const fade = animate(now.node, { opacity: 0 }, { duration: LEAVE_S })
    now.fade = fade
    void fade.then(() => {
      if (cover.current === now) cover.current = null
      now.node.remove()
    })
  }, [still, dropCover])

  /** Shows *copy* over the face, in place of any copy there. */
  const coverWith = useCallback((copy: LeavingFace, kind: Cover['kind']) => {
    const host = layer.current
    if (!host) return
    dropCover()
    host.appendChild(copy.copy)
    const nodes = [copy.copy, ...copy.copy.querySelectorAll<HTMLElement>('*')]
    for (const { index, top, left } of copy.scrolls) {
      const node = nodes[index]
      if (node) { node.scrollTop = top; node.scrollLeft = left }
    }
    cover.current = { node: copy.copy, kind, face: copy.face, fading: false, fade: null }
  }, [dropCover])

  /** Keeps the copy over the face in full view, a fade under way included. */
  const holdCover = useCallback(() => {
    const now = cover.current
    if (!now || !now.fading) return
    now.fade?.cancel()
    now.fading = false
    now.fade = null
    now.node.style.opacity = ''
  }, [])

  /**
   * Puts the face in view or out of it, from what the fit and the surface say
   * now. Runs in every commit and once the surface arrives, before a paint.
   */
  const apply = useCallback(() => {
    const el = content.current
    const swapper = swap.current
    if (!el || !swapper) return
    const hold = check()
    // A face the surface changed from, as it was in view, covers the next one.
    if (swapper.left) {
      coverWith(swapper.left, 'left')
      swapper.left = null
    }
    const now = drawn()
    const grows = !still && now !== null && hold.box !== null && growsPast(hold.box, now)
    const away = hold.held || growing.current || grows
    // The layer over the face takes the presses meant for a face out of view.
    if (layer.current) layer.current.style.pointerEvents = away ? 'auto' : ''
    if (away) {
      fadeIn.current?.cancel()
      fadeIn.current = null
      el.setAttribute(AWAY_ATTR, '')
      el.style.opacity = '0'
      // A face that was in view, its fade in included, is what showed last:
      // its look covers it, in place of a copy fading out over it.
      if (swapper.look && inView.current === face && (!cover.current || cover.current.fading)) coverWith(swapper.look, 'look')
      // What the surface showed stays in full until the face comes in.
      holdCover()
      return
    }
    if (el.hasAttribute(AWAY_ATTR) || inView.current !== face) {
      el.removeAttribute(AWAY_ATTR)
      const changed = inView.current !== null && inView.current !== face
      if (changed && !still) {
        el.style.opacity = '0'
        const fade = animate(el, { opacity: 1 }, ENTER)
        fadeIn.current = fade
        void fade.then(() => {
          if (fadeIn.current === fade) fadeIn.current = null
          if (!el.hasAttribute(AWAY_ATTR)) el.style.opacity = ''
        })
      } else {
        el.style.opacity = ''
      }
      inView.current = face
    }
    if (cover.current?.kind === 'look') dropCover()
    else fadeCover()
  }, [check, coverWith, drawn, face, still, holdCover, fadeCover, dropCover])

  // The surface moves to the box the window has room for, with the corners of
  // the face it shows. The first box, and every box under reduced motion, it
  // takes at once.
  useLayoutEffect(() => {
    const el = surface.current
    if (!el || !box) return
    const radius = content.current ? cornerRadius(content.current) : null
    if (!placed.current || still) {
      placed.current = true
      el.style.width = `${box.width}px`
      el.style.height = `${box.height}px`
      if (radius !== null) el.style.borderRadius = `${radius}px`
      el.dataset.morphing = 'false'
      growing.current = false
      settled(box)
      return
    }
    const now = drawn()
    growing.current = now !== null && growsPast(box, now)
    el.dataset.morphing = 'true'
    let current = true
    const morph = animate(el, radius === null ? { width: box.width, height: box.height } : { width: box.width, height: box.height, borderRadius: radius }, MORPH)
    void morph.then(() => {
      if (!current) return
      el.dataset.morphing = 'false'
      growing.current = false
      settled(box)
      applied.current()
    })
    return () => {
      current = false
      morph.stop()
    }
  }, [box, face, still, settled, drawn])

  // Every commit: the face in view only inside room it fits.
  useLayoutEffect(() => {
    applied.current = apply
    apply()
  })

  return (
    <div
      ref={surface}
      className="relative overflow-hidden rounded-xl bg-bg-elevated text-text"
      data-testid="desktop-agent-surface"
      data-face={face}
      data-desktop-agent-surface=""
    >
      <FaceSwap ref={swap} face={face} clamp={clamp} onContent={onContent}>
        {children}
      </FaceSwap>
      <div
        ref={layer}
        aria-hidden="true"
        className="pointer-events-none absolute inset-0"
        data-testid="desktop-agent-leaving"
        onPointerDown={e => {
          const shown = cover.current?.face
          const press = shown ? coverPress?.[shown] : undefined
          press?.(e)
        }}
      />
      {ghost}
      <span aria-hidden="true" className="pointer-events-none absolute inset-0 rounded-[inherit] border border-border" data-desktop-agent-edge="" />
    </div>
  )
}
