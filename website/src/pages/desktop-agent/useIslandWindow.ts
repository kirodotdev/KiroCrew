/**
 * The desktop agent panel's document as the panel window needs it: clear, so
 * only the panel's own surface shows on the transparent window (index.html
 * marks the document before its first paint), and sized, so the window holds
 * the surface through every change of face. The window clamps the size and
 * keeps its top-left corner, the orb's spot
 * (`runtime/desktop-agent/panel-window.js`, `fitSize`); it never animates
 * itself, since the surface does.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type RefObject } from 'react'
import { flushSync } from 'react-dom'
import './desktopAgentIsland.css'

/** The attribute on `<html>` that clears the document's background. index.html
 *  sets it, and holds the rule it selects, before the first paint. */
export const ISLAND_DOCUMENT_ATTR = 'data-desktop-agent-island'

/** The panel's window is a rectangle and its faces are round, so its corners are
 *  clear, and macOS gives a click on them to this window all the same. While the
 *  pointer is over one the app lets clicks through (`desktopAgentAPI.passClicks`),
 *  and the moves still come here. Where the pointer is, the browser says: every
 *  box from *frame* in has the face's round corners. It is asked again as the
 *  face changes size under a pointer that rests. */
export function useClearCorners(frame: RefObject<HTMLElement | null>, inView: boolean, passClicks: ((on: boolean) => void) | undefined): void {
  useEffect(() => {
    const el = frame.current
    if (!el || !inView || !passClicks) return
    let passing = false
    /** Where the pointer is in the window, and the window's left edge then. */
    let at: { x: number; y: number; left: number; held: boolean } | null = null
    const tell = (on: boolean) => {
      if (on === passing) return
      passing = on
      passClicks(on)
    }
    const move = (e: PointerEvent) => {
      // What a button went down on has it until it comes up.
      at = { x: e.clientX, y: e.clientY, left: window.screenX, held: e.buttons !== 0 }
      if (at.held) return
      // As a drag ends its events are still those of what was dragged, wherever the pointer is.
      const dragged = e.target instanceof Element && e.target.hasPointerCapture?.(e.pointerId)
      tell(!el.contains(dragged ? document.elementFromPoint(at.x, at.y) : e.target as Node))
    }
    const gone = () => { at = null; tell(false) }
    const again = () => { if (at && !at.held) tell(!el.contains(document.elementFromPoint(at.x - (window.screenX - at.left) / pageZoom(), at.y))) }
    const sizes = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(again)
    sizes?.observe(el)
    const heard = ['pointermove', 'pointerdown', 'pointerup', 'pointercancel'] as const
    for (const type of heard) window.addEventListener(type, move, true)
    document.documentElement.addEventListener('pointerleave', gone)
    return () => {
      sizes?.disconnect()
      for (const type of heard) window.removeEventListener(type, move, true)
      document.documentElement.removeEventListener('pointerleave', gone)
      tell(false)
    }
  }, [frame, inView, passClicks])
}

/** Marks the document as the island's while the page is mounted, which
 *  index.html already did for the panel's own path. */
export function useIslandDocument(): void {
  useLayoutEffect(() => {
    const root = document.documentElement
    root.setAttribute(ISLAND_DOCUMENT_ATTR, '')
    return () => root.removeAttribute(ISLAND_DOCUMENT_ATTR)
  }, [])
}

/** A size in whole CSS pixels: the surface's, or the window's. */
export interface IslandSize { width: number; height: number }

/** How long a face waits for the window to answer a larger size before it
 *  shows anyway, kept to the room the window has: long past a slow answer (the
 *  shell's gate awaits a port probe per call), so only a window that never
 *  answers shows it early. */
export const WINDOW_GROW_WAIT_MS = 2_000

/** The custom properties a face's own size limits read while it keeps to a
 *  room the window did not grow past (`IslandFit.clamp`): the island's width
 *  and height caps, the mark caption's width. */
export const ROOM_WIDTH_VAR = '--da-room-w'
export const ROOM_HEIGHT_VAR = '--da-room-h'

/** The page's zoom: the window's points for each pixel of the page. */
export const pageZoom = () => window.outerWidth / window.innerWidth || 1

/** On the icon while its size changes (`iconSizer.ts`): the largest it can get, whose room the
 *  window keeps meanwhile. */
export const ICON_ROOM_ATTR = 'data-icon-room'
const iconEl = () => document.querySelector('[data-desktop-agent-icon]')
/** The icon's size, as drawn or, while that changes, the largest it can get. */
const iconSize = (icon: Element | null) => Math.ceil(Number(icon?.getAttribute(ICON_ROOM_ATTR)) || (icon?.getBoundingClientRect().width ?? 0))
/** The way from the icon to the pill beside it. */
const WAY = 8
/** The widest pill, and the narrowest, in which Stop is whole and the rest scrolls. */
const WIDEST_PILL = 352
const LEAST_PILL = 88
/** What the narrowest pill takes right of the icon. */
export const LEAST_BESIDE = WAY + LEAST_PILL
/** The most the window grows to (`PANEL_MAX_HEIGHT`, panel-window.js). */
const TALLEST = 360

/** The room for a pill between the icon and the display's right edge, in CSS pixels, or null
 *  where the widest pill fits, or not even Stop: a window without that room moves left for the
 *  pill, and the icon with it. While the icon's size changes nothing moves, and the pill has what
 *  the largest icon leaves it, however little. The icon's middle stays whatever its size. The
 *  window's places are points: the page's zoom apart. */
function roomBeside(): number | null {
  const { availLeft = 0, availWidth } = window.screen as Screen & { availLeft?: number }
  const icon = iconEl()
  const box = icon?.getBoundingClientRect()
  const middle = box ? box.left + box.width / 2 : 0
  const room = Math.floor((availLeft + availWidth - window.screenX) / pageZoom() - middle - iconSize(icon) / 2) - WAY
  if (room >= WIDEST_PILL) return null
  if (icon?.hasAttribute(ICON_ROOM_ATTR)) return Math.max(1, room)
  return room >= LEAST_PILL ? room : null
}

/** What the frame of a window that keeps its left edge (*stays*) tells its faces: that room, as
 *  their width's limit, so on a small display or at a large zoom they wrap in it, at the height
 *  that takes, and the icon does not move. Read again with each size, zoom and place the page
 *  hears of. */
export function useRoomBeside(stays: boolean): CSSProperties | undefined {
  const [room, setRoom] = useState<number | null>(null)
  useLayoutEffect(() => {
    if (!stays) return
    const read = () => setRoom(roomBeside())
    read()
    window.addEventListener('resize', read)
    return () => window.removeEventListener('resize', read)
  }, [stays])
  return room === null ? undefined : { [ROOM_WIDTH_VAR]: `${room}px` } as CSSProperties
}

/** Tells the window the size of the icon with *pill* beside it (*set*), and the icon's own, on
 *  which it is centered, and answers with the room that leaves the pill. A pill of 1 pt has drawn
 *  back: the window holds the icon alone. While the icon's size changes the window holds the
 *  largest of both, so none of that changes it (`iconSizer.ts`). */
export function besideIcon(pill: IslandSize, set: (size: IslandSize & { icon: number }) => unknown): unknown {
  const el = iconEl()
  const icon = iconSize(el)
  const changes = el?.hasAttribute(ICON_ROOM_ATTR) === true
  const beside = changes || pill.width > 1 ? icon + WAY : 0
  // A pill that keeps its top while its hint comes (`HideTip.top`) is not centered on the icon.
  const top = Number.parseFloat(document.querySelector<HTMLElement>('[data-desktop-agent-beside]')?.style.paddingTop ?? '') || 0
  const size = changes
    ? { width: beside + (roomBeside() ?? WIDEST_PILL), height: Math.max(icon, TALLEST) }
    : { width: beside + (beside ? pill.width : icon), height: Math.max(icon, Math.ceil(top + pill.height)) }
  return Promise.resolve(set({ ...size, icon })).then(value => {
    const room = roomIn(value)
    return room ? { width: beside ? Math.max(1, room.width - beside) : 1, height: Math.max(1, room.height - top) } : value
  })
}

/** Tells the window a size. Resolves once the window has taken it, when the
 *  bridge says so: `false` is a no (refused, or replaced by a newer size), a
 *  size is the room it has when the display holds less, and anything else
 *  counts as taken. */
export type IslandReport = (size: IslandSize) => unknown

/** What the face may show now. */
export interface IslandHold {
  /** The face is larger than the room the window answered for and waits for
   *  the window: it stays out of view, and the surface keeps what it showed. */
  held: boolean
  /** The room the face keeps to after the window said no or did not answer in
   *  WINDOW_GROW_WAIT_MS, or null. */
  clamp: IslandSize | null
  /** The size the surface was given last, or null before any. */
  box: IslandSize | null
}

const NOT_HELD = { held: false, clamp: null } as const
const sameSize = (a: IslandSize | null, b: IslandSize) => a !== null && a.width === b.width && a.height === b.height
const fitsIn = (size: IslandSize, room: IslandSize) => size.width <= room.width && size.height <= room.height
/** The smallest size that holds every one of *sizes*. */
function union(...sizes: (IslandSize | null)[]): IslandSize {
  let width = 0
  let height = 0
  for (const size of sizes) {
    if (!size) continue
    width = Math.max(width, size.width)
    height = Math.max(height, size.height)
  }
  return { width, height }
}
/** The room *value* names, or null when it names none. */
function roomIn(value: unknown): IslandSize | null {
  const { width, height } = (value ?? {}) as Partial<IslandSize>
  return typeof width === 'number' && typeof height === 'number' ? { width, height } : null
}
/** *size*, no larger than *room* in either dimension. */
const within = (size: IslandSize, room: IslandSize): IslandSize =>
  ({ width: Math.min(size.width, room.width), height: Math.min(size.height, room.height) })

/** The style that keeps a face to *room*: it lays out no wider or taller than
 *  the room (its own limits read the custom properties), and what is still
 *  larger scrolls inside it instead of being drawn past the window. */
export function roomStyle(room: IslandSize): CSSProperties {
  return {
    maxWidth: `${room.width}px`,
    maxHeight: `${room.height}px`,
    overflow: 'auto',
    [ROOM_WIDTH_VAR]: `${room.width}px`,
    [ROOM_HEIGHT_VAR]: `${room.height}px`,
  } as CSSProperties
}

/** *content*'s own border box, as it lays out with no room kept, rounded up to
 *  whole CSS pixels, or null while it has no size. A face kept to a room is let
 *  go for the reading and kept again before anything paints. */
function measure(content: HTMLElement): IslandSize | null {
  const style = content.style
  const kept = style.maxWidth || style.maxHeight ? style.cssText : null
  if (kept !== null) {
    style.maxWidth = 'none'
    style.maxHeight = 'none'
    style.removeProperty(ROOM_WIDTH_VAR)
    style.removeProperty(ROOM_HEIGHT_VAR)
  }
  const box = content.getBoundingClientRect()
  if (kept !== null) style.cssText = kept
  const size = { width: Math.ceil(box.width), height: Math.ceil(box.height) }
  return size.width > 0 && size.height > 0 ? size : null
}

export interface IslandFit extends Omit<IslandHold, 'box'> {
  /** The size the surface takes, or null before the content was measured. */
  box: IslandSize | null
  /** The window took a size this document told it, or did not answer within
   *  WINDOW_GROW_WAIT_MS. Until then the page shows nothing: a document that
   *  replaced one (its renderer died, it reloaded) starts in the window at the
   *  size the one before left it. */
  placed: boolean
  /** Set on the face's content, whose size the surface takes. */
  contentRef: (el: HTMLElement | null) => void
  /** The surface reached *size*: the window takes it, and redraws its shadow. */
  settled: (size: IslandSize) => void
  /** The window is told its size again, once it was told one: the icon beside the surface has
   *  another size, or another look for its shadow. Resolves once it answered the newest size it was told. */
  retell: () => Promise<void>
  /** Measures the face now and answers what it may show, for the surface to
   *  read in the commit that changed it, before anything paints. */
  check: () => IslandHold
}

/**
 * The surface's size and the window's, in the order that keeps what shows
 * inside the window: the window grows before a face that needs the room shows,
 * and shrinks only after the surface has.
 *
 * - The face's content is measured as it lays out on its own, on every change
 *   (a ResizeObserver, and `check` in the surface's commit). The first size is
 *   taken at once: the window was placed at the pill's size.
 * - The room is the size the window answered for last, narrowed at once by
 *   every smaller size it is told since, as it may take that one any moment.
 *   A size asked for but not answered yet is not room.
 * - A content that fits the room is taken at once: the surface moves to it
 *   and then calls `settled`, and only then is the window told the smaller
 *   size. A larger content asked for before that wins, and the smaller size is
 *   never told.
 * - A content larger in either dimension is `held`: the surface keeps what it
 *   showed while the window takes the room the surface needs on its way (each
 *   dimension's largest of the new size and the sizes the surface was given
 *   and reached), and takes the new size once the window answered yes.
 * - A no, or no answer within WINDOW_GROW_WAIT_MS, shows the content anyway,
 *   kept to the room (`clamp`): the surface takes the new size no larger than
 *   the room. A yes that comes later still grows it.
 * - A yes that names a smaller room, on a display that does not hold the size
 *   at the page's zoom, keeps the content to that room the same way.
 * - A new zoom (the dashboard's, which this page has too) changes how large the
 *   window is in CSS pixels, and a display that changed can take room from the
 *   window or give it more: the window is told its size again.
 * - A newer content wins over one still waiting on the window.
 * - Nothing shows (`placed`) until the window took a size it was told, or
 *   gave no answer within WINDOW_GROW_WAIT_MS of the mount.
 */
export function useIslandFit(report: IslandReport | undefined): IslandFit {
  const [content, setContent] = useState<HTMLElement | null>(null)
  const contentEl = useRef<HTMLElement | null>(null)
  const [box, setBox] = useState<IslandSize | null>(null)
  const [hold, setHoldState] = useState<Omit<IslandHold, 'box'>>(NOT_HELD)
  const holding = useRef<Omit<IslandHold, 'box'>>(NOT_HELD)
  /** The size the window was last told, and how many sizes it was told. */
  const told = useRef<IslandSize | null>(null)
  const tells = useRef(0)
  /** The window has not answered the size it was told last. */
  const waits = useRef(false)
  const newest = useRef<Promise<unknown> | null>(null)
  /** The size the window answered for, narrowed by every smaller size told since; null before any answer. */
  const room = useRef<IslandSize | null>(null)
  /** The newest size the content asked for. */
  const wanted = useRef<IslandSize | null>(null)
  /** The size the surface was last given, and the one it last reached. */
  const shown = useRef<IslandSize | null>(null)
  const reached = useRef<IslandSize | null>(null)
  /** Counts the asks, so an answer applies only while its ask is the newest. */
  const turn = useRef(0)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => { alive.current = false }
  }, [])
  const [placed, setPlaced] = useState(false)
  // A window that never answers still shows the page, as it shows a held face.
  useEffect(() => {
    const timer = setTimeout(() => setPlaced(true), WINDOW_GROW_WAIT_MS)
    return () => clearTimeout(timer)
  }, [])

  const setHold = useCallback((next: Omit<IslandHold, 'box'>) => {
    const now = holding.current
    if (now.held === next.held && (now.clamp === next.clamp || (now.clamp !== null && next.clamp !== null && sameSize(now.clamp, next.clamp)))) return
    holding.current = next
    setHoldState(next)
  }, [])

  /** Tells the window *size*; resolves the room it has now, or null for a no. */
  const tell = useCallback((size: IslandSize): Promise<IslandSize | null> => {
    told.current = size
    tells.current += 1
    waits.current = true
    const mine = tells.current
    if (room.current) {
      room.current = { width: Math.min(room.current.width, size.width), height: Math.min(room.current.height, size.height) }
    }
    let answer: Promise<unknown>
    try {
      answer = Promise.resolve(report?.(size))
    } catch {
      answer = Promise.resolve()
    }
    const result = answer.catch(() => undefined).then(value => {
      const given = value === false ? null : within(size, roomIn(value) ?? size)
      if (given && alive.current) setPlaced(true)
      // An answer for a size told before the newest says nothing of the room now.
      if (tells.current === mine) {
        waits.current = false
        if (given) room.current = given
      }
      return given
    })
    newest.current = result
    return result
  }, [report])

  /** Gives the surface *next*. A surface already resting there moves no more,
   *  so the window is told at once, unless *quiet* (a size kept to the room,
   *  which the window already has, while a larger one may still be answered). */
  const take = useCallback((next: IslandSize, quiet = false) => {
    if (!sameSize(shown.current, next)) {
      shown.current = next
      setBox(next)
    } else if (!quiet && sameSize(reached.current, next) && !sameSize(told.current, next)) {
      void tell(next)
    }
  }, [tell])

  /** Shows the newest content in the room the window *given*, kept to it when
   *  that is less than it needs. */
  const land = useCallback((given: IslandSize) => {
    const next = wanted.current
    if (!next) return
    const fits = fitsIn(next, given)
    setHold(fits ? NOT_HELD : { held: false, clamp: given })
    take(within(next, given), !fits)
  }, [take, setHold])
  /** Tells the window *size*, and lands the content it was told for. */
  const refit = useCallback((size: IslandSize) => {
    const mine = turn.current
    return tell(size).then(given => { if (given && alive.current && turn.current === mine) land(given) })
  }, [tell, land])
  const retell = useCallback(async () => {
    if (!told.current) return
    void refit(told.current)
    // A size told meanwhile takes this one's place, which is then answered with a no.
    for (let last: Promise<unknown> | null = null; last !== newest.current;) {
      last = newest.current
      await last
    }
  }, [refit])
  useEffect(() => {
    let zoom = window.devicePixelRatio
    const onResize = () => {
      if (!told.current) return
      // The room the window has now, of the size it was told, is the one it
      // answered, or its answer is still to come and says it. Read against that
      // size, so a refit that changes nothing leaves nothing to tell.
      const now = within(told.current, { width: window.innerWidth, height: window.innerHeight })
      if (window.devicePixelRatio === zoom && (waits.current || sameSize(room.current, now))) return
      zoom = window.devicePixelRatio
      void refit(told.current)
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [refit])

  const ask = useCallback((next: IslandSize) => {
    if (sameSize(wanted.current, next)) return
    wanted.current = next
    turn.current += 1
    const mine = turn.current
    // Before any answer, the surface's own size is all the window is known to hold.
    const limit = told.current === null ? null : room.current ?? shown.current
    if (!limit || fitsIn(next, limit)) {
      setHold(NOT_HELD)
      take(next)
      return
    }
    setHold({ held: true, clamp: null })
    const keep = () => {
      const kept = room.current ?? shown.current ?? next
      setHold({ held: false, clamp: kept })
      take(within(next, kept), true)
    }
    let late = false
    const timer = setTimeout(() => {
      late = true
      if (alive.current && turn.current === mine) keep()
    }, WINDOW_GROW_WAIT_MS)
    void tell(union(next, shown.current, reached.current)).then(given => {
      clearTimeout(timer)
      if (!alive.current || turn.current !== mine) return
      if (given) land(given)
      else if (!late) keep()
    })
  }, [tell, take, land, setHold])

  const read = useCallback(() => {
    const el = contentEl.current
    const size = el ? measure(el) : null
    if (size) ask(size)
  }, [ask])

  const check = useCallback((): IslandHold => {
    read()
    return { ...holding.current, box: shown.current }
  }, [read])

  const contentRef = useCallback((el: HTMLElement | null) => {
    contentEl.current = el
    setContent(el)
  }, [])

  useLayoutEffect(() => {
    if (!content) return
    read()
    if (typeof ResizeObserver === 'undefined') return
    // Taken before the next paint, so a face that grew is out of view by then.
    const observer = new ResizeObserver(() => flushSync(read))
    observer.observe(content)
    return () => observer.disconnect()
  }, [content, read])

  // A surface that reached a size the content no longer wants is on its way
  // to a newer one, which may still be waiting on the window: telling the
  // window this size would take that room away.
  const settled = useCallback((size: IslandSize) => {
    reached.current = size
    if (sameSize(wanted.current, size)) void refit(size)
  }, [refit])

  return { box, held: hold.held, clamp: hold.clamp, placed, contentRef, settled, retell, check }
}
