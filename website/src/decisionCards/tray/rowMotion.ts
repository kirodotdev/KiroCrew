/**
 * The row's open, close and switch motions, on one clock for the whole row (the approved
 * mock's `twFrame`): each frame every moving value comes from its own path, then the row's one
 * layout function (`motionFrame.rowPack`, `phonePack` on a phone) places every card from the
 * widths and one anchor, then each card is drawn where the layout puts it.
 *
 * - A frame writes transforms and opacity only (and the clips that cut a box): the page is read,
 *   and the row laid out, when a motion starts or is taken over and when it ends (`commit`), never
 *   on a frame between, but for the row's scroll while a withdrawn card leaves (`readScroll`). Each moving card is drawn by `cardFrame` inside one box it is given for
 *   the motion.
 * - Wide page: the slots keep the widths they had when the motion began, and each resting slot is
 *   moved by its own translate to where the layout puts it, so the cards at rest move with the
 *   moving ones and every gap is the row's gap; the tray is held as wide as the widest it is drawn
 *   at and draws its width with transforms (`trayHold`). The scroll is held, the translates take
 *   its place while the motion runs, and the slots take their widths and the scroll its place
 *   when it ends. A lifted card stands exactly on its slot; one larger than a small card is
 *   narrowed at the row's ends, never cut.
 * - Phone: an open card is `phoneRow(...).card` wide and centred. The cards beside it are their own
 *   open faces drawn at `PEEK_SCALE`, one gap from it: they grow from their small cards with it, on
 *   its curve, and go back with it. While they stand open the row is one number (`slide`): how far, in
 *   cards, it is from a card's place. Every card's centre, size and dimming come from that number
 *   (`spots`), whether a finger or a switch moves it, so nothing of the row has a time of its own.
 * - A request takes over every value from where it is drawn and how fast it moves
 *   (`motionFrame.pathTo`): nothing jumps, stops, turns round or passes its end.
 */
import { cubicBezier } from 'framer-motion'
import { EASE_GROW, WITHDRAW_LAST_SINK_PX, PEEK_IN_MS, PEEK_SCALE, REPLACE_MS, ROW_BLEED_PX, ROW_CLOSES_MS, ROW_FADE_MS, SMALL_H } from './constants'
import {
  at, boxHeight, carry, coverScale, FADE_STEP, gone as wayGone, histSpeed, histSpeedC, look as lookAt, opennessOf, pathTo, phonePack, revealScroll, rowPack, sm, speed, type Path, type RowItem,
} from './motionFrame'
import { phoneCentre, phoneRow } from './openFit'
import { computerPace, drawsFrame, letGoPace, phonePace, switchPace, type Pace, type PaceOf } from './pace'
import { LAST_WITHDRAW } from './dockReserve'
import { drawCard, liftCard, readCard, settleCard, type CardDraw, type CardFrame } from './cardFrame'
import { besideEvidence, clearStretch, drawFold, drawStretch, layFold, leaveFold, type Fold } from './stretchFace'
import { drawTray, holdTray, readTray, releaseTray, restLeft, trayEnd, trayLeftAt, trayWidth, type TrayHold } from './trayHold'
import { stickLeft } from './rowPan'
import { cutTo, dimmed, shown, uncut } from './cardShown'
import { STILL_MS } from './cardSwipe'
import { inView, rowSight } from './rowSight'
import { BESIDE_VAR, faces, holdOpen, laterLines, rest, titleEnds, titleOnHeading, withdrawFrame, withdrawLastFrame, type CardParts, type Motion, type TitleBox } from './trayMotion'

export { titleSize } from './cardFrame'

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const easeGrow = cubicBezier(...EASE_GROW)
/** A phone's card drawn *far* from the open place (0 in it, 1 a card or more away): its size there. */
const sizeAt = (far: number) => 1 - (1 - PEEK_SCALE) * far
/** A title's two places with the open one drawn at *k* of its size. */
const sized = (ends: [TitleBox, TitleBox] | null, k: number): [TitleBox, TitleBox] | null => {
  if (!ends || k === 1) return ends
  const b = ends[1]
  return [ends[0], { ...b, l: b.l * k, t: b.t * k, w: b.w * k, fs: b.fs * k, lh: b.lh * k, first: b.first * k }]
}
const now = () => performance.now()
/** A phone's row this near its card's place, in cards, is as good as there (`nearly`). */
const NEARLY = 0.1
/** One frame of a 60 Hz screen. */
const FRAME_MS = 1000 / 60

/** What the driver needs of the tray each time it is asked to move. */
export interface RowHost {
  tray: HTMLElement
  strip: HTMLElement
  /** The row's content (the flex box of slots) and its gap. */
  content: HTMLElement
  gap: number
  /** The row's cards in row order. */
  order: readonly { id: string; parts: CardParts }[]
  /** A small card's width, and whether the page is a phone's. */
  w0: number
  narrow: boolean
  /** How a card opens and closes here: as the page's own sidebar does (a computer's unless given). */
  pace?: PaceOf
  reduced: boolean
  /** A card's parts as they are now: a face mounted after the motion began is in them. */
  fresh: (id: string) => CardParts | null
  /** Called after each frame the row draws, once everything of that frame is written. */
  drawn?: () => void
}

/** The card to open: its width and height open. */
export interface Target {
  id: string
  W: number
  H: number
}

/** A card the motion grows or shrinks. */
interface Mover {
  id: string
  p: CardParts
  opening: boolean
  /** Its drawn size open, and the scale its open face is drawn at there (`PEEK_SCALE` beside a phone's open card). */
  W: number
  H: number
  k: number
  /** Its width; on a phone also its left edge (it moves alone, not on its slot), its opacity, and how far it is dimmed as a card beside the open one. */
  w: Path
  x: Path | null
  o?: Path
  far?: Path
  /** Wide page: how far it is drawn from its place in the row, back to 0: the row was scrolled on under it while it stood open (`rowPan`). */
  off?: Path
  t0: number
  ms: number
  content0: number
  face0: number
  /** What was drawn last: rule M across a take-over, and where a take-over starts. *l* and *w* are its place in the row; *d* is the box drawn, which differs while *off* runs. */
  drawn: { T: number; content: number; face: number; l: number; w: number; d: CardDraw } | null
  /** What its frames read of the page, and the box it is drawn in; null until the motion lays it out (`lift`). */
  f: CardFrame | null
  hist: { T: number; l: number }[]
  ends: [TitleBox, TitleBox] | null
  /** The scroll the row goes back to when it closes. */
  scroll: number
  done: (() => void)[]
}

/** A card drawn in a phone's row while a card is open: its centre and size from the row's place (`spots`), its opacity from a path. */
interface Peek {
  id: string
  p: CardParts
  o: Path
  hist: { T: number; c: number }[]
  /** Withdrawn: it keeps its place in the row while its frame collapses about its middle and fades. */
  gone?: Leave
  /** The box it is laid out on (`liftPeek`): its left edge on the page and its offset parent's, its top in that parent, its size. */
  box: { pl: number; cpl: number; top: number; w: number; h: number } | null
}

/** How a withdrawn card leaves, on the row's clock, and what is told when it has gone. */
interface Leave {
  /** When it starts; null while a close still lands it in its row. */
  t0: number | null
  since: number
  ms: number
  done: () => void
  resolve: () => void
}

/** A withdrawn card leaving the row from its slot: an item of the row whose width (its slot and the gap after it) goes to 0. */
interface Leaver extends Leave {
  id: string
  p: CardParts
  last: boolean
  W0: number
  /** How opaque it was when it began to leave (a phone card still fading back into view is part way). */
  o0: number
  /** The tray's pin it slides back to 0 from, and the leave's progress then; null while a row motion owns the pin. */
  pinFrom: { off: number; e: number } | null
  /** Wide page: the open card it holds on screen while the row changes under it, while that card stays open and still. *off*: where it is drawn when that is not on its place: at the row's end. */
  hold: { id: string; p: CardParts; x0: number; off?: (slot: DOMRect) => number; W: number; H: number } | null
}

/** The open card on its way to another height (a keyboard comes or goes): its bottom edge stands, its top edge moves. */
interface Stretch { id: string; p: CardParts; face: HTMLElement; h: Path; beside: number; resolve: () => void; /** The height its face may have, put back at the end. */ room: string; /** Its reply box, on its way with it. */ fold?: Fold | null; /** The cards beside it, which the keyboard gives another height too. */ nextTo: Beside[] }
/** A card beside the open one on its way to another height with it. *room*: the height its face may have at the end; *drawn*: the one it was given last. */
interface Beside { k: Peek; face: HTMLElement; from: number; to: number; beside: number; room: string; drawn: string }

/** A card withdrawn while open, whose close has not begun, waits this long at most before it leaves from where it stands. */
const LEAVE_WAIT_MS = phonePace(false).ms + 400

const ended = (q: Path | null, T: number) => !q || T >= q.t0 + q.ms
/** A leave's eased progress at *T* (0 before it starts). */
const leaveAt = (L: { t0: number | null; ms: number }, T: number) => (L.t0 == null ? 0 : L.ms <= 0 ? 1 : easeGrow(clamp((T - L.t0) / L.ms, 0, 1)))
/** A resting slot's place in the row: its width and the margin a leave takes from the gap after it (both its own style: no layout is read). */
const slotWidth = (slot: HTMLElement) => (parseFloat(slot.style.width) || Number(slot.dataset.w) || 0) + (parseFloat(slot.style.marginRight) || 0)
/** A card's offset parent's box on the page. */
const parentBox = (p: CardParts) => ((p.card.offsetParent as HTMLElement | null) ?? p.tray).getBoundingClientRect()

export class RowMotion {
  private host: RowHost | null = null
  private movers = new Map<string, Mover>()
  private peeks = new Map<string, Peek>()
  /** Wide page: the card every other one is placed from; its left edge follows this path. */
  private anchor: { id: string; x: Path } | null = null
  /** Phone, while its row of open faces is drawn: how far the row is from *id*'s place, in cards (1 is the next card's). */
  private slide: { id: string; off: Path } | null = null
  /** Phone: how many px the row still is from there since it got or lost a card, and the row and the sizes that was read for (`follow`). */
  private nudge: Path | null = null
  /** Phone: the card that took off (`flies`), and the row closing its place: how far each card still is from its own place in the row without it, all on one path from 1 to 0. */
  private flown: string | null = null
  private closing: { from: ReadonlyMap<string, { c: number; far: number }>; k: Path; drawn: number } | null = null
  /** Wide page: when the motion was last drawn, and how many frames it has had (`wideWaits`). */
  private wideAt: { T: number; n: number } | null = null
  private rowKey = ''
  private rowSize = ''
  private open: string | null = null
  /** Wide page: whether the row scrolls in this motion, its held scroll, and where it ends. */
  private scrolls = false
  private scroll0 = 0
  private scrollEnd = 0
  private rest = new Map<string, { l: number; r: number }>()
  private pin: Path | null = null
  /** Wide page: the left edge the tray keeps while a card is open, and its path to where it rests (`plan`). */
  private trayLeft: number | null = null
  private trayPath: Path | null = null
  /**
   * Wide page: how far past the row's right end a card reaches where the row's view is narrower than an open card, each on
   * its own path *p*. *l* is its left edge where it reaches the most (*most*): where an opening card comes to rest, where a
   * closing one starts. It reaches past the end only as far as that edge is in the row, so a card the row slides in or
   * out is never drawn beside the tray. *now* is what the last frame gave it.
   */
  private past = new Map<string, { p: Path; l: number; most: number; now: number }>()
  /** Phone: the open card's width, and the resting row's fade. */
  private phoneW = 0
  private rowFades: Animation[] = []
  private raf = 0
  private settled: (() => void)[] = []
  private leavers = new Map<string, Leaver>()
  /** The clock's frame is being drawn; a stop moves the epoch so that frame does not ask for another. */
  private inFrame = false
  private epoch = 0
  private takeover = false
  /** The one curve everything of an open or a close goes on (`pace`); none in a switch, which has its own. */
  private curve: Pace['curve'] | undefined
  /** Whether an open, close or switch has frames left to settle (`finish`); a leave alone does not. */
  private settling = false
  /** Wide page: the tray held for the motion, the row's content total where it ends, and the row as the last frame drew it. */
  private held: TrayHold | null = null
  private endTotal = 0
  private lastRow: { x: Map<string, number>; left: number; w: number; Sl: number } | null = null
  private stretching: Stretch | null = null
  /** The open card's new size, asked for (`still`) while a motion still settled: it is laid out once that has ended. */
  private owed: { id: string; W: number; H: number } | null = null
  /** The window's width, read when the row is given. */
  private vw = 0
  /** A finger holds the phone's row (`grab`): how far the row was from the open card's place when it took it. */
  private pulled: { id: string; off0: number } | null = null
  /** The row's speed under the finger, in cards per ms, at its last move. */
  private fling: { T: number; off: number; v: number } | null = null

  /** Whether a motion runs now. */
  get busy(): boolean { return this.raf !== 0 }

  /** A phone's row, let go or switched, is on the soft last part of its way: the open card is where it will stand, but for a little, and takes a press. */
  get nearly(): boolean {
    return !!this.host?.narrow && !!this.slide && this.slide.id === this.open && !this.pulled && !this.closing && !this.stretching
      && this.movers.size === 0 && this.leavers.size === 0 && Math.abs(this.offNow(now())) < NEARLY
  }

  /**
   * Make *target* the open card (null: none open). The card open before closes in the same
   * frames; a card already moving goes on from where it is drawn and how fast it moves.
   */
  go(host: RowHost, target: Target | null, done?: () => void): Motion {
    // The motions a crossing ends report their end with this one's: it takes them over.
    this.useHost(host, false)
    const T = now()
    this.pulled = null
    this.leaveStretch()
    // A motion taken over is laid out as it is drawn now, so the page is read where its cards stand; one no frame has drawn yet is drawn first, with none of its way gone (`wideWaits`).
    if (this.held && !this.lastRow && !host.narrow) {
      if (this.wideAt) this.wideAt.n = -1
      this.wideWaits(T)
      this.wideFrame(host, T)
    }
    this.commit(host)
    const prev = this.open
    this.open = target?.id ?? null
    // A motion that takes over another goes on from that one's scroll; a leave alone is not one.
    this.takeover = this.settling
    if (!this.settling) this.scroll0 = host.strip.scrollLeft
    this.settling = true
    const pace = target && prev && prev !== target.id ? switchPace(host.narrow) : (host.pace ?? computerPace)(target !== null)
    this.curve = pace.curve
    const ms = host.reduced ? 0 : pace.ms
    const finished = new Promise<void>(res => { this.settled.push(() => { done?.(); res() }) })
    if (host.narrow) this.phoneGo(host, target, prev, T, ms)
    else this.wideGo(host, target, prev, T, ms)
    this.wideAt = { T, n: this.raf ? 0 : -1 }
    this.lift(host, T)
    this.start()
    // Stopping this motion lets go of its own card only: the other cards of the row go on.
    const own = target?.id ?? prev
    return { stop: () => (own ? this.drop(own) : this.stopAll()), finished }
  }

  // ── Wide page ──

  private wideGo(host: RowHost, target: Target | null, prev: string | null, T: number, ms: number): void {
    const parts = (id: string) => host.order.find(o => o.id === id)?.parts
    if (prev && prev !== target?.id) {
      const p = parts(prev), m = this.movers.get(prev)
      if (p) this.retarget(host, p, prev, false, m?.W ?? (p.card.getBoundingClientRect().width || target?.W || host.w0), m?.H ?? (p.card.getBoundingClientRect().height || SMALL_H), T, ms)
    }
    if (target) {
      const p = parts(target.id)
      if (p) {
        this.retarget(host, p, target.id, true, target.W, target.H, T, ms)
        // The card opened in a switch closes back to the scroll the first one opened at.
        const mp = prev ? this.movers.get(prev) : null, mt = this.movers.get(target.id)
        if (mp && mt) { mt.scroll = mp.scroll; p.slot.dataset.scroll = String(mp.scroll) }
      }
    }
    this.plan(host, target, prev, T, ms)
  }

  /** A card's path to open (*W* wide) or to rest, from where it is drawn and how fast it moves. */
  private retarget(host: RowHost, p: CardParts, id: string, opening: boolean, W: number, H: number, T: number, ms: number): void {
    const m = this.movers.get(id)
    const end = opening ? W : host.w0
    // From the width it is drawn at: a card the row's end narrows starts its new path there, so
    // a close never widens it back first.
    const wNow = m ? (m.drawn?.w ?? at(m.w, T)) : p.slot.getBoundingClientRect().width
    if (m && m.opening === opening && Math.abs(m.w.to - end) < 0.5) return
    const look = m?.drawn ?? { content: opening ? 0 : 1, face: opening ? 1 : 0 }
    if (!m && opening) p.slot.dataset.scroll = String(host.strip.scrollLeft)
    const off0 = m ? (m.off ? at(m.off, T) : 0) : p.card.style.position === 'absolute' ? p.card.getBoundingClientRect().left - p.slot.getBoundingClientRect().left : 0
    if (p.large) p.large.style.width = `${W}px`
    this.movers.set(id, {
      id, p, opening, W, H, k: 1, x: null, off: Math.abs(off0) > 0.5 ? pathTo(T, ms, off0, 0, m?.off ? speed(m.off, T) : 0, this.curve) : undefined,
      w: pathTo(T, ms, wNow, end, m ? speed(m.w, T) : 0, this.curve),
      t0: T, ms, content0: look.content, face0: look.face,
      drawn: m?.drawn ?? null, hist: m?.hist ?? [], ends: m?.ends ?? titleEnds(p, host.w0),
      scroll: m?.scroll ?? Number(p.slot.dataset.scroll ?? host.strip.scrollLeft), done: m?.done ?? [], f: null,
    })
  }

  /**
   * Every card the motion moves that has no box for it yet is read, then laid out in it, and on a
   * wide page the tray is held (`trayHold`): all the reads first, then all the writes, so the page
   * is laid out once for them.
   */
  private lift(host: RowHost, T: number): void {
    const todo = [...this.movers.values()].filter(m => !m.f)
    const box = todo.map(m => {
      const w = m.drawn?.d.w ?? at(m.w, T)
      const h = m.drawn?.d.h ?? boxHeight(opennessOf(w, host.w0, m.W), m.H)
      return { w, h, l: m.drawn?.d.l ?? (m.x ? at(m.x, T) : m.p.slot.getBoundingClientRect().left + (m.off ? at(m.off, T) : 0)) }
    })
    // A moving card's slot is never moved (`placeRest`): a slot moved while it rested stands where
    // the row lays it out before its card is read, so it is not the card's containing block.
    for (const m of todo) if (m.p.slot.style.translate) m.p.slot.style.translate = ''
    todo.forEach((m, i) => { m.f = readCard(m.p, { opening: m.opening, ...box[i], W: m.W, H: m.H, k: m.k, dots: !host.narrow, ends: m.ends }) })
    const hold = !host.narrow && this.movers.size > 0 ? readTray(host) : null
    for (const m of todo) {
      this.unfade(m.p.card)
      uncut(m.p.card)
      liftCard(m.p, m.f as CardFrame, m.opening, host.w0, m.ends)
      // The cards that open beside a phone's open one stand under it.
      if (host.narrow && m.id !== this.open) m.p.card.style.zIndex = '2'
    }
    if (hold) { holdTray(hold, this.endTotal); this.held = hold }
  }

  /** A moving card's last frame written as its own layout; it is read and laid out again if it moves on. */
  private settle(m: Mover): void {
    if (m.f && m.drawn) settleCard(m.p, m.f, m.drawn.d, m.ends)
    m.f = null
  }

  /**
   * The frame drawn last, written as the page's own layout: each moving card on the box it is
   * drawn at and, on a wide page, its slot at the width it is drawn at, the resting slots moved
   * from there to where they are drawn, and the tray laid out at its drawn width where it stands.
   */
  private commit(host: RowHost): void {
    for (const m of this.movers.values()) this.settle(m)
    const hd = this.held, row = this.lastRow
    this.held = this.lastRow = null
    if (!hd) return
    for (const o of host.order) { const m = this.movers.get(o.id); if (m?.drawn) o.parts.slot.style.width = `${m.drawn.w.toFixed(2)}px` }
    releaseTray(hd, row?.left ?? hd.L0, row?.w ?? hd.W0)
    if (row) { this.readScroll(host); this.placeRest(host, row.x, row.Sl) }
  }

  /** The widths each slot ends at. */
  private endWidths(host: RowHost): number[] {
    return host.order.map(o => this.movers.get(o.id)?.w.to ?? (this.leavers.has(o.id) ? -host.gap : slotWidth(o.parts.slot)))
  }

  /** The anchor, where the row's scroll ends, where each moving card rests, and the tray's pin. */
  private plan(host: RowHost, target: Target | null, prev: string | null, T: number, ms: number): void {
    const { strip, gap, order } = host
    const endW = this.endWidths(host)
    const cx = (i: number) => ROW_BLEED_PX + endW.slice(0, i).reduce((s, v) => s + v + gap, 0)
    const total = cx(endW.length) - gap + ROW_BLEED_PX
    this.endTotal = total
    // The tray, and with it the row's view, grows or shrinks with the row as the motion runs: the
    // row's end is planned on the tray as it will be (`trayEnd`), not as it stands now.
    const end = target ? trayEnd(host, total, this.trayLeft) : null
    const view = end?.room ?? strip.clientWidth
    // As far as the browser scrolls it once it is laid out: past that, the row would jump back on the last frame.
    const max = Math.max(0, total - (end?.view ?? view))
    const idx = (id: string | null) => order.findIndex(o => o.id === id)
    const ti = idx(target?.id ?? null), pi = idx(prev)
    const from = this.takeover ? this.scrollEnd : strip.scrollLeft
    if (target && ti >= 0) this.scrollEnd = revealScroll(from, cx(ti) - ROW_BLEED_PX, endW[ti], view - 2 * ROW_BLEED_PX, max)
    // It closes to the scroll it opened at; one reached by a switch from there may lie past the row's end, and the row then ends on it.
    else if (prev && pi >= 0) this.scrollEnd = revealScroll(clamp(this.movers.get(prev)?.scroll ?? from, 0, max), cx(pi) - ROW_BLEED_PX, endW[pi], view - 2 * ROW_BLEED_PX, max)
    else if (prev) this.scrollEnd = clamp(this.movers.get(prev)?.scroll ?? from, 0, max)
    else this.scrollEnd = clamp(from, 0, max)
    this.scrolls = total > view + 0.5 || host.content.scrollWidth > view + 0.5
    // The tray keeps its left edge while a card is open, and goes back to its centre on a close. A
    // tray that grows into its area's edge is kept inside it: it moves over the motion, on the
    // curve the row grows on, to where it rests, so no frame after the motion moves it (or the row).
    const pinNow = Number(host.tray.dataset.pin || 0)
    if (target && end) {
      this.pin = null
      this.trayLeft = end.keep
      this.trayPath = pathTo(T, ms, end.left0, end.left, this.trayPath ? speed(this.trayPath, T) : 0, this.curve)
    } else { this.pin = pathTo(T, ms, pinNow, 0, 0, this.curve); this.trayLeft = null; this.trayPath = null }
    // Where each moving card rests, on the page as it will be.
    const SL = strip.getBoundingClientRect().left + (end ? end.left - end.left0 : -pinNow)
    this.rest.clear()
    for (const id of this.movers.keys()) { const i = idx(id); if (i >= 0) this.rest.set(id, { l: SL + cx(i) - this.scrollEnd, r: SL + cx(i) - this.scrollEnd + endW[i] }) }
    // As far past the row's end as the card rests: narrowed at the end, it would jump to its width on the last frame.
    const right = target && end ? (this.rest.get(target.id)?.r ?? 0) - (SL + end.view - ROW_BLEED_PX) : 0
    const was = this.past
    this.past = new Map()
    for (const id of this.movers.keys()) {
      const v = was.get(id)?.now ?? 0, to = id === target?.id ? Math.max(0, right) : 0
      const l = to > 0 ? this.rest.get(id)?.l : this.movers.get(id)?.drawn?.d.l ?? order[idx(id)]?.parts.card.getBoundingClientRect().left
      if ((v > 0 || to > 0) && l != null) this.past.set(id, { p: pathTo(T, ms, v, to, 0, this.curve), l, most: Math.max(v, to), now: v })
    }
    // The anchor is the open card; in a switch to the card beside the old one, or to a small card the
    // row cuts on its right, the old card, so the new one grows from it one gap away.
    let an = target?.id ?? prev
    if (target && prev && pi >= 0 && ti >= 0) {
      const S = strip.getBoundingClientRect(), s = order[ti].parts.slot.getBoundingClientRect()
      if (Math.abs(ti - pi) === 1 || (ti > pi && s.right > S.right - ROW_BLEED_PX + 0.5)) an = prev
    }
    const ai = idx(an)
    if (!an || ai < 0 || !this.scrolls) { this.anchor = null; return }
    const m = this.movers.get(an)
    const l0 = m?.drawn?.l ?? order[ai].parts.slot.getBoundingClientRect().left
    const v0 = this.anchor?.id === an ? speed(this.anchor.x, T) : m ? histSpeed(m.hist, T) : 0
    this.anchor = { id: an, x: pathTo(T, ms, l0, SL + cx(ai) - this.scrollEnd, v0, this.curve) }
  }

  /** The tray's pin on its way back to the centre. */
  private drawPin(host: RowHost, T: number): void {
    if (!this.pin) return
    const off = at(this.pin, T)
    host.tray.dataset.pin = String(off)
    host.tray.style.transform = Math.abs(off) > 0.01 ? `translateX(${off.toFixed(2)}px)` : ''
  }

  /**
   * The row's cards at rest, each moved from where the row lays its slot out (from *Sl*, the
   * strip's left edge, at the held scroll, by the slots' own widths) to where the layout puts it
   * (*x*, by card id). Each resting slot is moved, never the row's content: a transform on an
   * ancestor of a lifted card would make it the card's containing block, and the strip's clip would
   * then cut the card where it grows above the row.
   */
  private placeRest(host: RowHost, x: ReadonlyMap<string, number>, Sl: number): void {
    let fx = Sl - this.scroll0 + ROW_BLEED_PX
    for (const o of host.order) {
      const lifted = this.movers.has(o.id) || o.parts.card.style.position === 'absolute'
      const to = x.get(o.id)
      const d = !lifted && to != null ? to - fx : 0
      const v = Math.abs(d) > 0.01 ? `${d.toFixed(2)}px 0px` : ''
      if (o.parts.slot.style.translate !== v) o.parts.slot.style.translate = v
      fx += slotWidth(o.parts.slot) + host.gap
    }
  }

  /** Every resting slot back where the row lays it out. */
  private unshiftRow(host: RowHost): void {
    for (const o of host.order) if (o.parts.slot.style.translate) o.parts.slot.style.translate = ''
  }

  /** The scroll the cards are placed from: the browser scrolls a row that got shorter back to its end, which a slot still moved would hide. */
  private readScroll(host: RowHost): void { this.unshiftRow(host); this.scroll0 = host.strip.scrollLeft }

  private wideFrame(host: RowHost, T: number): void {
    const hd = this.held
    if (!hd) return
    const { gap, order, w0 } = host
    let ai = -1
    const items: RowItem[] = order.map((o, i) => {
      if (o.id === this.anchor?.id) ai = i
      const m = this.movers.get(o.id)
      if (!m) return { w: slotWidth(o.parts.slot) }
      const r = this.rest.get(o.id)
      return { w: at(m.w, T), wT: w0, trim: !m.opening && !m.off, nb: m.opening && !m.off && o.id !== this.anchor?.id, lim: r?.r, limL: r?.l }
    })
    // The row's view as wide as its cards are drawn, up to the widest the tray lets it be.
    const viewOf = (ws: readonly number[]) => clamp(ws.reduce((t, v) => t + v, 0) + gap * Math.max(0, ws.length - 1) + 2 * ROW_BLEED_PX, 0, hd.most)
    // The widths first (the tray grows from them or holds its pin), then where the row is.
    const view1 = viewOf(items.map(q => q.w)), W1 = trayWidth(hd, view1)
    // The tray on its path; what the area's edge still moves it past that path, the open card moves with.
    let left = hd.L0, drift = 0
    if (this.pin) left = restLeft(hd, W1) + at(this.pin, T)
    else if (this.trayLeft != null) {
      const want = this.trayPath ? at(this.trayPath, T) : this.trayLeft
      left = trayLeftAt(hd, want, W1)
      if (this.trayPath) drift = left - want
    }
    // Where each moving card rests moves with it too.
    if (Math.abs(drift) > 0.01) order.forEach((o, i) => { const r = this.rest.get(o.id); if (r && this.movers.has(o.id)) { items[i].lim = r.r + drift; items[i].limL = r.l + drift } })
    // The strip as the tray draws it this frame: everything of the tray moves with its left edge.
    const dT = left - hd.L0, Sl = hd.S0 + dT
    const A = { l: Sl + ROW_BLEED_PX, r: Sl + view1 - ROW_BLEED_PX }
    // The row's right end for one card, its left edge at *x*.
    const endOf = (id: string, x: number) => {
      const q = this.past.get(id)
      if (!q) return A.r
      q.now = Math.min(at(q.p, T), q.most * clamp((A.r - x) / Math.max(1, A.r - q.l - drift), 0, 1))
      return A.r + q.now
    }
    order.forEach((o, i) => { if (this.past.has(o.id)) items[i].end = v => endOf(o.id, v) })
    let x: number[], w: number[]
    if (ai >= 0 && this.anchor) {
      // An opening card is narrowed at the row's end it reaches, never below a small card, so the
      // row never cuts it while it is larger than one (R1): the one beside the anchor at the end it
      // may reach (its own resting edge when that is past the end), any other at the row's end.
      items.forEach((q, i) => {
        if (!q.nb) return
        if (Math.abs(i - ai) !== 1) { q.lim = A.r; q.limL = A.l; return }
        q.lim = Math.max(A.r, q.lim ?? A.r)
        q.limL = Math.min(A.l, q.limL ?? A.l)
      })
      // The anchor itself, when it closes and is larger than a small card, is narrowed at the
      // row's end it reaches, never below a small card, so the row never cuts it.
      let ax = at(this.anchor.x, T) + drift
      const qa = items[ai], ma = this.movers.get(order[ai].id)
      if (qa.w > w0 && !ma?.off && (qa.trim || ma?.opening)) {
        const room = qa.w - w0, cl = clamp(A.l - ax, 0, room), cr = clamp(ax + qa.w - endOf(order[ai].id, ax), 0, room - cl)
        ax += cl
        qa.w -= cl + cr
      }
      qa.l = ax
      ;({ x, w } = rowPack(items, ai, gap, A))
    } else {
      w = items.map(q => q.w)
      x = []
      let c = Sl - this.scroll0 + ROW_BLEED_PX
      for (const v of w) { x.push(c); c += v + gap }
    }
    const xs = new Map(order.map((o, i) => [o.id, x[i]]))
    this.placeRest(host, xs, Sl)
    const swaps = [...this.movers.values()].some(m => !m.opening)
    order.forEach((o, i) => {
      const m = this.movers.get(o.id)
      if (!m) return
      // A card opened from the row while the row's end still holds it at a small card's width starts to grow
      // once it comes into view: on its own curve, never at the speed the row slides it in. It waits no longer
      // than the request's time. One that reaches past a short row (`past`) grows with the slide. So does one opened in
      // a switch: grown later than the old one shrinks, it would let the cards beside it go too far and come back.
      const held = !swaps && w[i] <= w0 + 0.01 && at(m.w, T) > w0 + 0.5 && !this.past.get(o.id)?.p.to
      if (m.opening && m.w.ms > 0 && held && T < m.t0 + m.ms) m.w = pathTo(T, m.w.ms, w0, m.w.to, 0, m.w.ease)
      const l = x[i] + (m.off ? at(m.off, T) : 0)
      this.draw(m, T, l, w[i], { l: A.l, r: endOf(o.id, l) }, w0, (m.f?.pl ?? 0) + dT)
    })
    // The tray as wide as the row is drawn.
    const W2 = trayWidth(hd, viewOf(w))
    drawTray(hd, left, W2)
    this.lastRow = { x: xs, left, w: W2, Sl }
  }

  /** A card the motion draws is not under the resting row's fade (that fade is for the cards it does not draw). */
  private unfade(card: HTMLElement): void {
    if (!this.rowFades.length) return
    this.rowFades = this.rowFades.filter(a => {
      if ((a.effect as KeyframeEffect | null)?.target !== card) return true
      a.cancel()
      return false
    })
  }

  /** One card drawn at *l*, *w* wide, standing on the row's bottom edge; *pl* is its offset parent's left edge on the page this frame. */
  private draw(m: Mover, T: number, l: number, w: number, A: { l: number; r: number } | null, w0: number, pl: number): void {
    if (!m.f) return
    const at0 = m.off ? l - at(m.off, T) : l, wide = w
    // Off its place, it is narrowed by where it is drawn, not by where the row has it: never cut while larger than a small card.
    if (m.off && A && w > w0) {
      const cl = clamp(A.l - l, 0, w - w0)
      l += cl
      w -= cl + clamp(l + w - cl - A.r, 0, w - cl - w0)
    }
    const { content, face } = lookAt(m.opening, m.content0, m.face0, wayGone(m.w, T), m.drawn, m.drawn ? T - m.drawn.T : 0, this.host?.narrow ? FADE_STEP : 1)
    const v = opennessOf(w, w0, m.W)
    const h = boxHeight(v, m.H), s = coverScale(w, h, m.W, m.H)
    // The row's ends trim what passes them, as they trim any small card; the layout narrows a card
    // larger than a small one before it would reach an end, so that trim is the small card's own.
    const cutL = A ? Math.max(0, A.l - l) : 0, cutR = A ? Math.max(0, l + w - A.r) : 0
    const d: CardDraw = { l, w, h, pl, cutL, cutR, v, s, content, face, opening: m.opening, w0, W: m.W }
    drawCard(m.p, m.f, d, m.ends)
    if (m.o) { const o = at(m.o, T); m.p.card.style.opacity = o < 0.999 ? o.toFixed(3) : '' }
    if (m.far) dimmed(m.p.card, at(m.far, T))
    m.drawn = { T, content, face, l: at0, w: wide, d }
    if (m.hist.length && m.hist[m.hist.length - 1].T >= T) m.hist.pop()
    m.hist.push({ T, l: at0 })
    if (m.hist.length > 2) m.hist.shift()
  }

  // ── Phone ──

  private phoneGo(host: RowHost, target: Target | null, prev: string | null, T: number, ms: number): void {
    if (target) this.phoneW = target.W
    if (target && prev && this.peeks.has(prev)) {
      // A switch while the row is drawn: the whole row moves sideways, or closes the place of a card that flew off.
      if (this.flown === prev) this.phoneClose(host, target, prev, T)
      else this.phoneSwitch(host, target, prev, T)
      return
    }
    const W = this.phoneW || phoneRow(this.vw).card
    const parts = new Map(host.order.map(o => [o.id, o.parts]))
    const back = prev && !target ? parts.get(prev) : undefined
    if (prev && back) {
      // It goes back to its slot; the row is scrolled to where the slot shows first.
      host.strip.scrollLeft = this.movers.get(prev)?.scroll ?? Number(back.slot.dataset.scroll ?? host.strip.scrollLeft)
      // One reached by a switch may lie past the row's end there: the row is brought to it, unseen under the open card.
      const S = host.strip.getBoundingClientRect(), b = back.slot.getBoundingClientRect(), from = host.strip.scrollLeft
      const to = revealScroll(from, b.left - S.left + from - ROW_BLEED_PX, b.width, S.width - 2 * ROW_BLEED_PX, host.strip.scrollWidth - S.width)
      if (Math.abs(to - from) > 1) host.strip.scrollLeft = to
      this.scroll0 = host.strip.scrollLeft
    }
    // Where each card of the open row will stand: the open one and those beside it, all on one curve
    // from their small cards (or from where they are drawn). Every other card drawn goes to its slot.
    const seen = this.spots(host, T), goal = new Map<string, number>()
    if (target) {
      this.slide = { id: target.id, off: pathTo(T, 0, 0, 0) }
      this.nudge = this.closing = null
      const ends = this.spots(host, T)
      for (const o of this.besideOpen(host)) if (o.id === target.id || (o.parts.large && !this.peeks.get(o.id)?.gone)) goal.set(o.id, ends.get(o.id)?.c ?? this.vw / 2)
    }
    const drawn = [...this.peeks.values()].filter(k => !k.gone).map(k => k.id)
    const S = host.strip.getBoundingClientRect(), rl = S.left + ROW_BLEED_PX, rr = S.right - ROW_BLEED_PX, see = rowSight(rr - rl, host.w0, host.gap)
    // All of the page is read before any of it is written.
    const todo = [...new Set([...goal.keys(), ...this.movers.keys(), ...(target ? [] : drawn), ...(back && prev ? [prev] : [])])].flatMap(id => {
      const p = parts.get(id)
      return p ? [{ id, p, slot: p.slot.getBoundingClientRect(), op: +getComputedStyle(p.card).opacity, h: this.faceH(p), ends: titleEnds(p, host.w0) }] : []
    })
    for (const { id, p, slot, op, h, ends } of todo) {
      const m = this.movers.get(id), q = this.peeks.get(id), spot = q && seen.get(id), c = goal.get(id), opening = c !== undefined
      const front = id === target?.id || (!target && id === prev), k = opening ? (front ? 1 : PEEK_SCALE) : m?.k ?? (front ? 1 : PEEK_SCALE)
      const w0 = spot ? W * sizeAt(spot.far) : m?.drawn?.w ?? slot.width, l0 = spot ? spot.c - w0 / 2 : m?.drawn?.l ?? slot.left
      const w1 = opening ? W * k : host.w0, l1 = opening ? c - w1 / 2 : slot.left
      const go = (from: number, to: number, v = 0) => pathTo(T, ms, from, to, v, this.curve)
      if (!m && !q && front && opening) p.slot.dataset.scroll = String(host.strip.scrollLeft)
      if (opening && p.large) p.large.style.width = `${W}px`
      if (q) this.peeks.delete(id)
      // Closing under another card it goes unseen; closing with the row it is seen as much as the row shows its place.
      const shows = opening || front ? 1 : target ? 0 : see(inView(slot, rl, rr))
      p.card.inert = !opening && !!target
      this.movers.set(id, {
        id, p, opening, k, W: W * k, H: (id === target?.id ? target.H : m ? m.H / m.k : h) * k,
        w: go(w0, w1, m ? speed(m.w, T) : 0), x: go(l0, l1, m ? histSpeed(m.hist, T) : q ? histSpeedC(q.hist, T) : 0),
        o: go(q ? at(q.o, T) : m?.o ? at(m.o, T) : Number.isFinite(op) ? op : 1, shows), far: go(spot ? spot.far : m?.far ? at(m.far, T) : 0, opening && !front ? 1 : 0),
        t0: T, ms, content0: m?.drawn?.content ?? (q ? 1 : 0), face0: m?.drawn?.face ?? (q ? 0 : 1),
        drawn: m?.drawn ?? null, hist: m?.hist ?? [], ends: m ? sized(m.ends, k / m.k) : sized(ends, k),
        scroll: m?.scroll ?? Number(p.slot.dataset.scroll ?? host.strip.scrollLeft), done: m?.done ?? [], f: null,
      })
    }
    this.fadeRow(host, !!target)
  }

  /** The phone's resting row fades out under an open card, and back in as it closes. */
  private fadeRow(host: RowHost, out: boolean): void {
    for (const a of this.rowFades) a.cancel()
    this.rowFades = []
    const S = host.strip.getBoundingClientRect(), rl = S.left + ROW_BLEED_PX, rr = S.right - ROW_BLEED_PX
    const see = rowSight(rr - rl, host.w0, host.gap)
    // A card still drawn where it stood (an answered one holding its done face) is not one of
    // the resting row, whatever its slot shows: only its flight takes it away (`cutRow` too).
    const row = host.order.filter(o => !(this.movers.has(o.id) || this.peeks.has(o.id) || o.parts.card.dataset.leaving || o.parts.card.style.position === 'absolute'))
      // All of it is read before any of it is written, so the page is styled once for them.
      .map(({ parts: { card: c, slot } }) => ({ c, from: +getComputedStyle(c).opacity, f: out ? 0 : inView(slot.getBoundingClientRect(), rl, rr) }))
    for (const { c, from, f } of row) {
      // Hidden under an open card it is out of reach at once; coming back it is in reach at once.
      delete c.dataset.cut
      shown(c, !out)
      let to = out ? 0 : 1
      if (!out) {
        // Coming back: as much of it as the row shows where it stands (`phoneCut`).
        to = see(f)
        cutTo(c, to, f >= 0.5)
        if (to <= 0) continue
      }
      // Reduced motion: the same states, with no fade.
      if (host.reduced) continue
      this.rowFades.push(c.animate([{ opacity: from }, { opacity: to }], { duration: ROW_FADE_MS, easing: 'ease-out', fill: out ? 'forwards' : 'none' }))
    }
  }

  /**
   * The row goes from where it is, at the speed it has (a finger's, or its own on the way), to *target*'s
   * place on the drawer's curve, sooner when it goes fast already. A row at rest sets off as the drawer does at a tap.
   */
  private phoneSwitch(host: RowHost, target: Target, prev: string, T: number): void {
    const row = this.openRow(host), idx = (id: string) => row.findIndex(o => o.id === id)
    const ti = idx(target.id), v = this.rowSpeed(T)
    // How far the row is from the new card's place now: it slides the whole way, also from a card further than the one beside.
    const from = [this.slide?.id ?? prev, prev].map(idx).find(i => i >= 0) ?? ti, off = this.offNow(T) + from - ti
    this.neighbours(host, T, 1, off)
    const px = this.stepPx(off > 0 ? ti : ti - 1, row.length), { ms, curve } = letGoPace(off * px, v * px)
    this.slide = { id: target.id, off: carry(pathTo(T, host.reduced || Math.abs(off) < 1e-4 ? 0 : ms, off, 0, 0, curve), v) }
    this.fling = null
  }

  /** *id* takes off from the row: its flight draws it from now on, and the next card opened comes in its place. */
  flies(id: string): void { this.flown = id }

  /**
   * *prev* has flown off, and *target* opens in its place. The row has one card less from this frame on: every
   * other card goes from where it is drawn to its own place in that row, all on a switch's one ease-out, so
   * none leaves the screen to come back and none waits for the flight to end.
   */
  private phoneClose(host: RowHost, target: Target, prev: string, T: number): void {
    const was = this.spots(host, T), p = this.peeks.get(prev)?.p, ms = host.reduced ? 0 : ROW_CLOSES_MS
    this.peeks.delete(prev)
    if (p) { p.card.dataset.leaving = '1'; p.card.inert = true }
    this.flown = this.fling = this.nudge = this.closing = null
    this.slide = { id: target.id, off: pathTo(T, 0, 0, 0) }
    this.neighbours(host, T, 1, 0)
    const from = new Map([...this.spots(host, T)].flatMap(([id, to]) => {
      const a = was.get(id)
      return a ? [[id, { c: a.c - to.c, far: a.far - to.far }] as const] : []
    }))
    this.closing = { from, k: pathTo(T, ms, 1, 0, ms ? -2 / ms : 0), drawn: T }
    this.rowKey = this.openRow(host).map(o => o.id).join('\n')
  }

  /**
   * The slide of `phoneClose` waits for a late frame: it goes on by two frames' time at most from one drawn
   * frame to the next. The next card is built and painted as the slide starts, which on a phone can take
   * longer than the slide does: by the clock alone the row would stand still and then jump most of its way.
   */
  private closingWaits(T: number): void {
    const c = this.closing
    if (!c) return
    c.k.t0 += Math.max(0, T - c.drawn - 2 * FRAME_MS)
    c.drawn = T
  }

  /**
   * A wide page's motion waits for a late frame too. Its first frame shows one frame of the way, as the
   * sidebar's does, whatever the press took to lay the card out, and so do the two after it, which are the
   * ones that paint it; each later one goes on by two at most. The sidebar's curve is fastest at its start:
   * by the clock alone a card on a busy page went from a sliver to nearly open in one frame. What `go`
   * draws itself (*n* -1) shows none of the way, however long the page took to be laid out.
   */
  private wideWaits(T: number): void {
    const was = this.wideAt
    if (!was || this.host?.narrow) return
    const late = T - was.T - (was.n < 0 ? 0 : was.n < 3 ? 1 : 2) * FRAME_MS
    this.wideAt = { T, n: was.n + 1 }
    if (late <= 0) return
    for (const m of this.movers.values()) { m.t0 += late; m.w.t0 += late; if (m.x) m.x.t0 += late; if (m.off) m.off.t0 += late }
    for (const p of [this.anchor?.x, this.pin, this.trayPath, ...[...this.past.values()].map(q => q.p)]) if (p) p.t0 += late
  }

  /** How far the row is from its card's place, in cards, and how fast that changes: under a finger, by its last moves. */
  private offNow(T: number): number { return this.slide ? at(this.slide.off, T) : 0 }
  private rowSpeed(T: number): number { return this.fling ? (T - this.fling.T <= STILL_MS ? this.fling.v : 0) : this.slide ? speed(this.slide.off, T) : 0 }

  /** The cards of the row of open faces: one that leaves is not one of them, but while the row still draws it, it keeps its side. */
  private openRow(host: RowHost): RowHost['order'] {
    return host.order.filter(o => o.id === this.open || this.peeks.has(o.id) || (!o.parts.card.dataset.leaving && !this.leavers.has(o.id)))
  }

  /** The open card and those near enough beside it to show (`phoneRow`), and *more* on each side. */
  private besideOpen(host: RowHost, more = 0): RowHost['order'] {
    const row = this.openRow(host), i = row.findIndex(o => o.id === this.open), n = phoneRow(this.vw).reach + more
    return i < 0 ? [] : row.slice(Math.max(0, i - n), i + n + 1)
  }

  /**
   * Every card of a phone's open row now: its centre, and how far it is from the open place (0 in it, 1 a card
   * or more away). Between two cards' places everything is as far between as the row is, so one number
   * moves it all: the row under a finger, on its way, and at rest.
   */
  private spots(host: RowHost, T: number): Map<string, { c: number; far: number }> {
    const row = this.openRow(host), n = row.length, i0 = row.findIndex(o => o.id === this.slide?.id)
    if (i0 < 0) return new Map()
    const W = this.phoneW || phoneRow(this.vw).card, q = i0 + this.offNow(T), k = clamp(Math.floor(q), 0, n - 1), t = q - k
    const far = (i: number) => Math.min(1, Math.abs(i - q))
    // Card *k*'s own place, less its share of the way to where it stands with the next card open.
    const c = this.placeOf(k, n) - t * this.stepPx(t > 0 ? k : -1, n) + (this.nudge ? at(this.nudge, T) : 0)
    const C = phonePack(row.map((_, i) => ({ w: W, s: sizeAt(far(i)), c })), k, phoneRow(this.vw).gap)
    // A place that closes: sizes and centres go on one path, so every gap but the closing one stays the row's gap.
    const left = this.closing ? at(this.closing.k, T) : 0
    return new Map(row.map((o, i) => {
      const d = left ? this.closing?.from.get(o.id) : undefined
      return [o.id, d ? { c: C[i] + d.c * left, far: clamp(far(i) + d.far * left, 0, 1) } : { c: C[i], far: far(i) }]
    }))
  }

  /** Where the centre of card *i* of *n* rests once it is the open one. */
  private placeOf(i: number, n: number): number { return phoneCentre(this.vw, this.phoneW || phoneRow(this.vw).card, clamp(i, 0, n - 1), n) }

  /** How far the row's cards go as it goes from card *i* of *n* to the next: less than from centre to centre where a card at an end rests at that side. */
  private stepPx(i: number, n: number): number {
    const pitch = ((this.phoneW || phoneRow(this.vw).card) * (1 + PEEK_SCALE)) / 2 + phoneRow(this.vw).gap
    return i < 0 || i >= n - 1 ? pitch : this.placeOf(i, n) - this.placeOf(i + 1, n) + pitch
  }

  /** How far a finger takes the row from the open card to the one that *way*, in px. */
  stepTo(host: RowHost, way: -1 | 1): number {
    const row = this.openRow(host), i = row.findIndex(o => o.id === this.open)
    return this.stepPx(way > 0 ? i : i - 1, row.length)
  }

  /** The row got or lost a card, so its cards rest elsewhere: it slides there from where the open card is drawn. */
  private follow(host: RowHost, T: number): void {
    const key = this.openRow(host).map(o => o.id).join('\n'), size = `${this.vw}:${this.phoneW}`, changed = key !== this.rowKey
    const c = this.peeks.get(this.open ?? '')?.hist.at(-1)?.c
    // On a page of another width it stands in its new place at once.
    if (size !== this.rowSize) this.nudge = null
    else if (changed && c !== undefined && !host.reduced) {
      this.nudge = null
      const d = c - (this.spots(host, T).get(this.open as string)?.c ?? c)
      if (Math.abs(d) >= 0.5) this.nudge = pathTo(T, REPLACE_MS, d, 0)
    }
    this.rowKey = key
    this.rowSize = size
  }

  /** The row of a phone's open card and the cards beside it, laid out to be moved as one. *came*: those that have come open with it; any other fades in (null: all stand there at once). */
  private enterPhoneRow(host: RowHost, T: number, came: ReadonlySet<string> | null): void {
    const o = host.order.find(x => x.id === this.open)
    if (!o) return
    this.slide = { id: o.id, off: pathTo(T, 0, 0, 0) }
    this.nudge = this.closing = null
    this.rowKey = ''
    const k: Peek = { id: o.id, p: o.parts, o: pathTo(T, 0, 1, 1), hist: [], box: null }
    this.peeks.set(o.id, k)
    this.liftPeek(host, k)
    this.neighbours(host, T)
    for (const q of this.peeks.values()) if (!q.gone && (!came || came.has(q.id))) q.o = pathTo(T, 0, 1, 1)
    // Laid out in the middle of the screen, drawn where it rests in this same frame: a card at an
    // end of the row rests at that side, and a frame between would show it jump there and back.
    this.phoneFrame(host, T)
  }

  /** A card beside a phone's open one whose face got taller or shorter (its details came) is laid out again round it. */
  refit(host: RowHost): void {
    if (!host.narrow) return
    let any = false
    for (const k of this.peeks.values()) {
      if (k.id === this.open || k.gone || !k.box || this.movers.has(k.id) || Math.abs(this.faceH(k.p) - k.box.h) < 0.5) continue
      this.liftPeek(host, k)
      any = true
    }
    if (!any) return
    this.phoneFrame(host, now())
    this.laidOut()
  }

  /**
   * The phone's open card has the cards beside it in the row (a card that leaves is not one of
   * them): one the row does not draw yet fades in at its place, or is there at once (*o0* 1), and a
   * drawn card no longer beside it goes back to the row. While the row moves (*off* from the open
   * card's place) every card it passes is drawn, and one more on each side, which come in from
   * outside the screen. True when a card was added.
   */
  private neighbours(host: RowHost, T = now(), o0 = 0, off?: number): boolean {
    const row = this.openRow(host), ai = row.findIndex(o => o.id === this.open)
    if (ai < 0) return false
    const n = phoneRow(this.vw).reach + (off === undefined ? 0 : 1), d = off ?? 0
    const beside = row.slice(Math.max(0, ai - n + Math.floor(Math.min(0, d))), ai + n + Math.ceil(Math.max(0, d)) + 1), near = new Set(beside.map(o => o.id))
    for (const k of [...this.peeks.values()]) if (!k.gone && !near.has(k.id)) { this.restPeek(host, k); this.peeks.delete(k.id) }
    let added = false
    for (const n of beside) {
      if (this.peeks.has(n.id)) continue
      if (n.parts.large) n.parts.large.style.width = `${this.phoneW}px`
      const k: Peek = { id: n.id, p: n.parts, o: pathTo(T, host.reduced || o0 >= 1 ? 0 : PEEK_IN_MS, o0, 1, 0, sm), hist: [], box: null }
      this.peeks.set(n.id, k)
      this.liftPeek(host, k)
      added = true
    }
    return added
  }

  /**
   * Take *host* as the row. A page that crossed the phone breakpoint since the last one ends every
   * motion and every drawn card of the old layout first: the new layout's frames cannot draw them.
   */
  private useHost(host: RowHost, report = true): boolean {
    const crossed = !!this.host && this.host.narrow !== host.narrow
    if (crossed && this.host) this.crossBreakpoint(this.host, report)
    this.host = host
    this.vw = window.innerWidth
    return crossed
  }

  /**
   * A card drawn in a phone's row of open faces laid out once: absolute, its open face at the open
   * width, standing on the row's bottom, its left edge where a centred open card's is. Its frames
   * then only move and scale it (`phoneFrame`).
   */
  private liftPeek(host: RowHost, k: Peek): void {
    if (this.movers.has(k.id)) return
    const p = k.p, W = this.phoneW || phoneRow(this.vw).card
    const h = this.faceH(p), R = p.slot.getBoundingClientRect(), Cp = parentBox(p)
    const ends = titleEnds(p, host.w0)
    const base = (this.vw - W) / 2, top = R.bottom - Cp.top - h
    this.unfade(p.card)
    uncut(p.card)
    Object.assign(p.card.style, {
      position: 'absolute', left: `${(base - Cp.left).toFixed(2)}px`, top: `${top.toFixed(2)}px`, width: `${W.toFixed(2)}px`, height: `${h.toFixed(2)}px`,
      clipPath: '', transformOrigin: '50% 100%', pointerEvents: '',
    })
    // Its small face is the card's one open control: it covers the whole drawn card, so a tap on
    // the part the row shows (its left or its right edge) opens it. It is not seen (opacity 0).
    if (p.small) for (const q of ['width', 'right', 'height', 'bottom', 'transform'] as const) p.small.style[q] = ''
    if (p.large) for (const q of ['top', 'bottom', 'transformOrigin'] as const) p.large.style[q] = ''
    if (p.cover) for (const q of ['transform', 'transformOrigin', 'borderRadius', 'boxShadow'] as const) p.cover.style[q] = ''
    if (p.layer) p.layer.style.clipPath = ''
    laterLines(p, null)
    // A card beside the open one is not seen until the row first draws it where it stands
    // (`phoneFrame`); the open card stays drawn.
    const seen = k.id === this.open
    // An answered card's question stays as gone as it is.
    faces(p, W, W, 0, p.card.dataset.stage === 'done' ? parseFloat(p.large?.style.opacity || '0') : 1, 1)
    if (!seen) { p.card.style.opacity = '0'; if (p.large) p.large.style.opacity = '0' }
    titleOnHeading(p, ends)
    k.box = { pl: base, cpl: Cp.left, top, w: W, h }
  }

  /** Every motion and every drawn card of a layout the page has left, back at rest; the open card is laid out again by `still`. */
  private crossBreakpoint(old: RowHost, report: boolean): void {
    if (this.raf) cancelAnimationFrame(this.raf)
    this.raf = 0
    this.epoch++
    this.settling = false
    // No motion takes an open card's way with a keyboard across: its face is at its own size again.
    if (this.stretching) clearStretch(this.stretching.face)
    this.leaveStretch()
    this.commit(old)
    for (const a of this.rowFades) a.cancel()
    this.rowFades = []
    const back = (p: CardParts) => { rest(p); faces(p, old.w0, this.phoneW || old.w0, 1, 0, 0) }
    for (const m of this.movers.values()) {
      if (m.id !== this.open) { back(m.p); delete m.p.slot.dataset.scroll; continue }
      if (m.p.large) for (const k of ['top', 'bottom', 'transformOrigin'] as const) m.p.large.style[k] = ''
      if (m.p.small) for (const k of ['width', 'right', 'height', 'bottom'] as const) m.p.small.style[k] = ''
      faces(m.p, m.W, m.W, 0, 1, 1)
      titleOnHeading(m.p, m.ends)
    }
    // A withdrawn card is at its end at once: the new layout does not draw the old one's leave.
    this.endAllLeaves(old)
    for (const k of this.peeks.values()) {
      if (k.id !== this.open) { back(k.p); continue }
      if (k.p.small) for (const q of ['width', 'right'] as const) k.p.small.style[q] = ''
    }
    for (const o of old.order) {
      if (o.parts.card.dataset.cut) { delete o.parts.card.dataset.cut; shown(o.parts.card, true) }
      if (o.id !== this.open && !this.movers.has(o.id) && !o.parts.card.dataset.leaving) shown(o.parts.card, true)
    }
    this.movers.clear()
    this.peeks.clear()
    this.anchor = this.slide = this.nudge = this.closing = null
    if (this.open) old.order.find(o => o.id === this.open)?.parts.card.style.removeProperty(BESIDE_VAR)
    this.unshiftRow(old)
    if (this.pin) { old.tray.style.transform = ''; old.tray.dataset.pin = '0'; this.pin = null }
    this.trayLeft = null
    this.trayPath = null
    if (!report) return
    const s = this.settled
    this.settled = []
    for (const d of s) d()
  }

  private faceH(p: CardParts): number {
    const room = parseFloat(p.large?.style.maxHeight || '') || 1e9
    return Math.min(p.large?.offsetHeight || SMALL_H, room)
  }

  /** The phone's row: each card that opens or closes on its own way, and every other drawn card where the row's place puts it (`spots`). */
  private phoneFrame(host: RowHost, T: number): void {
    for (const m of this.movers.values()) {
      const w = at(m.w, T), l = at(m.x as Path, T)
      this.draw(m, T, l, w, null, host.w0, m.f?.pl ?? 0)
    }
    if (!this.peeks.size) return
    this.follow(host, T)
    const spots = this.spots(host, T), order = [...spots.keys()], ai = order.indexOf(this.slide?.id ?? '')
    order.forEach((id, j) => {
      const k = this.peeks.get(id)
      if (!k || this.movers.has(id)) return
      // A card the switch passes through may have mounted its open face after the switch began:
      // it is laid out once, on the frame its face is first there.
      if (!k.p.large) { const q = host.fresh(id); if (q?.large) { k.p = q; k.box = null } }
      if (!k.box && !k.gone) this.liftPeek(host, k)
      const b = k.box
      if (!b) return
      const { c: C, far } = spots.get(id) as { c: number; far: number }
      const p = k.p, s = sizeAt(far)
      const g = k.gone ? leaveAt(k.gone, T) : 0
      const op = at(k.o, T) * (1 - sm(g))
      const right = j > ai
      dimmed(p.card, far)
      const z = id === this.open ? '3' : '2'
      if (p.card.style.zIndex !== z) p.card.style.zIndex = z
      const sc = Math.abs(s - 1) > 1e-4 ? `scale(${s.toFixed(4)})` : ''
      if (!k.gone) {
        // Moved from the box it is laid out on to its centre, scaled about its bottom centre.
        const dx = C - b.w / 2 - b.pl
        p.card.style.transform = `translate(${dx.toFixed(2)}px, 0px)${sc ? ` ${sc}` : ''}`
      } else {
        // A withdrawn card keeps its place (W) in the row; its frame narrows towards the open card,
        // its edge beside it standing still, so that gap stays the row's gap in every frame and its
        // content keeps its place, cut by the narrowing frame. The leave lays its frame out each frame.
        const wd = b.w * (1 - g)
        const left = right ? C - (b.w * s) / 2 : C + (b.w * s) / 2 - wd
        Object.assign(p.card.style, {
          left: `${(left - b.cpl).toFixed(2)}px`, width: `${wd.toFixed(2)}px`, transformOrigin: right ? '0% 100%' : '100% 100%', transform: sc,
        })
        // Everything of it keeps its place (its Bot's avatar too), cut by the frame's moving edge
        // only, so its avatar's overhang above the card and beside the still edge stays drawn.
        const c = right ? 0 : -(b.w - wd)
        for (const e of [p.small, p.large, p.title, p.rider]) if (e) e.style.translate = Math.abs(c) > 0.005 ? `${c.toFixed(2)}px 0px` : ''
        p.card.style.clipPath = g > 0 ? (right ? 'inset(-60px 0px -20px -60px)' : 'inset(-60px -60px -20px 0px)') : ''
      }
      p.card.style.opacity = op < 0.999 ? op.toFixed(3) : ''
      // An answered card shows its done face: its question stays gone.
      if (p.large && p.large.style.opacity !== '1.000' && p.card.dataset.stage !== 'done')p.large.style.opacity = '1.000'
      // A card drawn beside the open one is in reach (its small face opens it); one that
      // leaves is not, nor one faded out (a close fades it before it goes back to its slot).
      const inert = !!k.gone || op <= 0.001
      if (p.card.inert !== inert) p.card.inert = inert
      if (k.hist.length && k.hist[k.hist.length - 1].T >= T) k.hist.pop()
      k.hist.push({ T, c: C })
      if (k.hist.length > 2) k.hist.shift()
    })
  }

  /**
   * The open card *id* to *H* tall, from the height and speed it is drawn at, as a keyboard comes or
   * goes under it: at the tray's own *pace*. One still opening lands first. Its face is laid out at *H* already.
   * *fold*: its reply box, which opens or shuts on the same way.
   */
  stretch(host: RowHost, id: string, H: number, pace: Pace, fold?: Fold | null): Motion {
    this.useHost(host, false)
    const T = now(), p = host.fresh(id), face = p?.large, was = this.stretching?.h
    if (!p || !face) return { stop: () => {}, finished: Promise.resolve() }
    const from = this.movers.get(id)?.H ?? parseFloat(p.card.style.height)
    this.leaveStretch(fold)
    clearStretch(face)
    const nextTo = !host.reduced ? this.roomsBeside() : []
    let resolve = () => {}
    const finished = new Promise<void>(done => { resolve = done })
    const own: Stretch = { id, p, face, h: pathTo(T + (pace.wait ?? 0), host.reduced ? 0 : pace.ms, from, H, was ? speed(was, T) : 0, pace.curve), beside: besideEvidence(face), resolve, room: face.style.maxHeight, fold, nextTo }
    this.stretching = own
    this.drawStretch(T)
    this.start()
    this.laidOut()
    return { stop: () => { if (this.stretching === own) this.leaveStretch() }, finished }
  }

  /** The cards beside the open one that have been given another room: how tall each is drawn, and how tall it will be. */
  private roomsBeside(): Beside[] {
    const out: Beside[] = []
    for (const k of this.peeks.values()) {
      const face = k.p.large
      if (k.id === this.open || k.gone || !k.box || !face || this.movers.has(k.id)) continue
      const from = k.box.h, to = this.faceH(k.p)
      if (Math.abs(to - from) >= 0.5) out.push({ k, face, from, to, beside: besideEvidence(face), room: face.style.maxHeight, drawn: '' })
    }
    return out
  }

  /** The room the open card *id* is on its way to with a keyboard (`stretch`), or none. */
  stretchRoom(id: string): string | undefined { return this.stretching?.id === id ? this.stretching.room : undefined }

  /** Its face at its own size, to be measured for the room it has been given now. The `stretch` to that goes on from the height it is drawn at. */
  loosen(): void {
    const q = this.stretching
    if (!q) return
    clearStretch(q.face)
    // Leaving the way it was on gives the face this room, not the one that was for.
    q.room = q.face.style.maxHeight
  }

  /** Its reply box opens or shuts while it is on its way with a keyboard (*fold*): from where both are drawn they go the rest of that way to the height it has then (*tall*). */
  refold(id: string, fold: Fold, tall: () => number): void {
    const q = this.stretching
    if (q?.id !== id) return
    const T = now(), left = 1 - this.shareOf(q, T), h = at(q.h, T)
    if (left < 0.001) { clearStretch(q.face); this.leaveStretch(); return }
    const from = (at0: number, to: number) => to + (at0 - to) / left
    clearStretch(q.face)
    q.face.style.maxHeight = q.room
    layFold(fold)
    const H = tall()
    q.beside = besideEvidence(q.face)
    q.fold = { ...fold, from: from(fold.from, fold.to) }
    q.h = { ...q.h, from: from(h, H), to: H, v: 0 }
    this.drawStretch(T)
  }

  /** How much of its way the stretch has gone, for what goes with it. */
  private shareOf(q: Stretch, T: number): number { return at({ ...q.h, from: 0, to: 1, v: 0 }, T) }

  private drawStretch(T: number): void {
    const q = this.stretching
    if (!q) return
    const wait = this.movers.has(q.id)
    if (wait) q.h.t0 = T
    const h = at(q.h, T), s = q.p.card.style
    // The whole face is laid out for the height it has now, its answers too: nothing of it stands past the card's edges.
    q.face.style.maxHeight = `${h.toFixed(2)}px`
    const share = this.shareOf(q, T)
    const folds = q.fold ? q.fold.from + (q.fold.to - q.fold.from) * share : 0
    if (q.fold) drawFold(q.fold, folds)
    drawStretch(q.face, h, q.beside + (q.fold ? folds - q.fold.to : 0))
    for (const b of q.nextTo) this.drawBeside(b, b.from + (b.to - b.from) * share)
    if (wait) return
    s.top = `${(parseFloat(s.top) + parseFloat(s.height) - h).toFixed(2)}px`
    s.height = `${h.toFixed(2)}px`
    for (const L of this.leavers.values()) if (L.hold?.id === q.id) L.hold.H = h
    if (!ended(q.h, T)) return
    clearStretch(q.face)
    this.leaveStretch()
  }

  /** A card beside the open one *h* tall, on the bottom edge it stands on. */
  private drawBeside(b: Beside, h: number): void {
    const { k } = b
    if (!k.box || k.gone || this.peeks.get(k.id) !== k) return
    b.face.style.maxHeight = `${h.toFixed(2)}px`
    b.drawn = b.face.style.maxHeight
    drawStretch(b.face, h, b.beside)
    k.box.top += k.box.h - h
    k.box.h = h
    k.p.card.style.top = `${k.box.top.toFixed(2)}px`
    k.p.card.style.height = `${h.toFixed(2)}px`
  }

  /** It ends here, or another motion takes the card: its face stays as drawn until that one ends (`finish`). *fold*: what that one takes on. */
  private leaveStretch(fold?: Fold | null): void {
    const q = this.stretching
    if (!q) return
    q.face.style.maxHeight = q.room
    if (q.fold && q.fold.el !== fold?.el) leaveFold(q.fold)
    // One given yet another room meanwhile keeps that.
    for (const b of q.nextTo) {
      if (b.face.style.maxHeight === b.drawn) b.face.style.maxHeight = b.room
      clearStretch(b.face)
    }
    q.resolve()
    this.stretching = null
  }

  // ── A finger on a phone's row ──

  /**
   * A finger takes the phone's row where it is drawn, also in the middle of a switch: the row then
   * follows it (`pull`) until it lets go (`letGo`, or a `go` to the card it was pulled to, which goes
   * on from where the row is drawn and how fast it moves). False when no open card stands in the row.
   */
  grab(host: RowHost): boolean {
    this.useHost(host, false)
    const id = this.open, k = id ? this.peeks.get(id) : undefined
    if (!host.narrow || !id || !k || k.gone || this.movers.size > 0 || this.stretching) return false
    const T = now(), off0 = this.offNow(T)
    // A switch it takes over is told of its end with the motion that runs when the finger lets go.
    this.settling = false
    this.pulled = { id, off0 }
    this.fling = null
    this.neighbours(host, T, 1, off0)
    this.pull(host, 0)
    return true
  }

  /** The row under the finger, *dx* px from where it was taken, and never more than one card from the open one's place. */
  pull(host: RowHost, dx: number): void {
    const q = this.pulled, row = this.openRow(host), i = row.findIndex(o => o.id === q?.id)
    if (!q || this.open !== q.id || i < 0) return
    // Between two cards' places the row goes as many px a card as they are apart (`stepPx`).
    const way = dx < 0 ? 1 : -1
    let at0 = i + q.off0, left = Math.abs(dx)
    for (;;) {
      const seg = way > 0 ? Math.floor(at0 + 1e-9) : Math.ceil(at0 - 1e-9) - 1, px = this.stepPx(seg, row.length), end = way > 0 ? seg + 1 : seg
      const need = Math.abs(end - at0) * px
      if (left <= need || seg < -1 || seg > row.length) { at0 += (way * left) / px; break }
      left -= need
      at0 = end
    }
    const T = now(), off = clamp(at0 - i, -1, 1), f = this.fling
    this.slide = { id: q.id, off: pathTo(T, 0, off, off) }
    if (!f) this.fling = { T, off, v: 0 }
    else if (T - f.T >= 4) this.fling = { T, off, v: (off - f.off) / (T - f.T) }
    this.start()
  }

  /** The finger lets go and the open card stays: the row goes back under it. */
  letGo(host: RowHost): Motion {
    const q = this.pulled
    this.pulled = null
    if (!q || this.open !== q.id) return { stop: () => {}, finished: Promise.resolve() }
    this.settling = true
    const finished = new Promise<void>(res => { this.settled.push(res) })
    this.phoneSwitch(host, { id: q.id, W: this.phoneW, H: 0 }, q.id, now())
    this.start()
    return { stop: () => this.drop(q.id), finished }
  }

  // ── The clock ──

  /**
   * One clock: a start asked for while a frame is drawn (that frame keeps the clock going by its
   * answer) or while the clock runs does nothing, and a stop during a frame is not undone by it.
   */
  /**
   * Layout written outside the clock (an open card at rest that grows or shrinks, a card dropped
   * or stopped where it stands, a page that crossed the phone breakpoint): what is drawn over the
   * row from the cards' boxes (a lifted card's ring and shadow, `host.drawn`) follows it at once,
   * as each frame of the clock does. A frame draws it itself, after the frame.
   */
  private laidOut(): void {
    if (!this.inFrame) this.host?.drawn?.()
  }

  private start(): void {
    if (this.raf || this.inFrame || !this.host) return
    const run = (T: number, first = false) => {
      const epoch = this.epoch
      this.inFrame = true
      let more = false
      try { more = this.frame(T) } finally { this.inFrame = false }
      // A stop during the frame ends this clock; a motion asked for after that stop starts its own.
      const stopped = epoch !== this.epoch
      this.raf = more && !stopped ? requestAnimationFrame(frame => { drawsFrame(frame); const t = now(); this.closingWaits(t); this.wideWaits(t); run(t) }) : 0
      // What a wide page's press draws is drawn over by the next frame before it is seen: the row is not read for it.
      if (!first || !this.raf || this.host?.narrow) this.host?.drawn?.()
      if (stopped && (this.settling || this.leavers.size > 0)) this.start()
      const o = this.owed
      if (this.raf || !o) return
      this.owed = null
      if (this.host && this.open === o.id) this.still(this.host, o.id, o.W, o.H)
    }
    // Drawn now, so the next frame on screen shows one frame of motion. With reduced motion every path is 0 ms long and ends here.
    if (this.wideAt && this.wideAt.n < 0) this.wideWaits(now())
    run(now(), true)
  }

  /** Draw the row at *T*; false once every motion has ended. */
  private frame(T: number): boolean {
    const host = this.host
    if (!host) return false
    // A withdrawn card first: the row is laid out from its slot's width this frame.
    this.leaveFrame(host, T)
    // A leave that landed the last card a wide motion moved lets go of the tray it held.
    if (this.held && !this.movers.size) this.commit(host)
    else if (this.held && this.leavers.size) this.readScroll(host)
    // The cards a leave slides into a phone's row show as they come clear, not once it has ended.
    if (host.narrow && !this.open && !this.movers.size && this.leavers.size) this.cutRow(host)
    if (host.narrow) this.phoneFrame(host, T)
    else if (this.movers.size) this.wideFrame(host, T)
    else this.drawPin(host, T)
    const moving = [...this.movers.values()].some(m => !ended(m.w, T) || !ended(m.x, T)) || !ended(this.pin, T)
      || (this.anchor != null && !ended(this.anchor.x, T)) || (this.slide != null && !ended(this.slide.off, T)) || !ended(this.nudge, T) || !ended(this.closing?.k ?? null, T)
      || [...this.peeks.values()].some(k => !k.gone && !ended(k.o, T))
    if (!moving && this.settling) { this.settling = false; this.finish(host, T) }
    this.drawStretch(T)
    this.endLeaves(host, T)
    return moving || !!this.stretching || this.settling || this.leavers.size > 0 || [...this.peeks.values()].some(k => !!k.gone)
  }

  /** Every withdrawn card at *T*: one a close still moves waits for it to land, then leaves from its slot. */
  private leaveFrame(host: RowHost, T: number): void {
    for (const L of this.leavers.values()) {
      if (L.t0 == null) {
        const m = this.movers.get(L.id)
        if (m) {
          // Its own close lands it in its row, then the leave takes the card from that mover.
          if (m.opening || !ended(m.w, T) || !ended(m.x, T) || this.anchor?.id === L.id) continue
          this.land(host, m)
        } else if (this.open === L.id && T - L.since < LEAVE_WAIT_MS) continue
        this.begin(host, L, T)
      }
      const e = leaveAt(L, T)
      // The tray fades and sinks on the progress its room closes on (`LAST_WITHDRAW`), its card on the leave's.
      if (L.last) withdrawLastFrame(L.p, L.W0, WITHDRAW_LAST_SINK_PX, e, L.t0 == null ? 0 : L.ms <= 0 ? 1 : LAST_WITHDRAW.ease(clamp((T - L.t0) / L.ms, 0, 1)))
      else withdrawFrame(L.p, L.W0, host.gap, e)
      if (L.o0 < 1) L.p.card.style.opacity = (parseFloat(L.p.card.style.opacity || '1') * L.o0).toFixed(3)
      if (L.last) continue
      // The open card it holds is let go once it closes or moves.
      // It holds the card that stands open now, from where that card stands when it is first still:
      // one still opening (or closing) is held once its motion has settled.
      this.holdFor(host, L)
      if (L.hold) holdOpen(L.hold.p, L.hold.x0, L.hold.W, L.hold.H, L.hold.off)
      else if (!host.narrow) {
        // An open, close or switch owns the tray's pin while it runs; after it the leave goes on
        // from the pin that motion left, so the tray never steps.
        if (this.pin || this.trayLeft != null || this.movers.size > 0) { L.pinFrom = null; continue }
        L.pinFrom ??= { off: Number(host.tray.dataset.pin || 0), e }
        const k = L.pinFrom.e < 1 - 1e-6 ? (1 - e) / (1 - L.pinFrom.e) : 0
        const off = L.pinFrom.off * k
        host.tray.dataset.pin = String(off)
        host.tray.style.transform = Math.abs(off) > 0.01 ? `translateX(${off.toFixed(2)}px)` : ''
      }
    }
  }

  /** A closing card whose own paths have ended, back in its row (as `finish` puts it), before the rest of the row settles. */
  private land(host: RowHost, m: Mover): void {
    rest(m.p)
    faces(m.p, host.w0, m.W, 1, 0, 0)
    delete m.p.slot.dataset.scroll
    this.movers.delete(m.id)
  }

  /** A withdrawn card starts to leave from where it rests now. */
  private begin(host: RowHost, L: Leaver, T: number): void {
    L.t0 = T
    const p = L.p
    p.card.dataset.leaving = '1'
    // It leaves from how it is drawn now, on the leave's own fade: a card the row hides stays
    // hidden, and one still fading back into view goes on from where that fade got to.
    const o = +getComputedStyle(p.card).opacity
    L.o0 = Number.isFinite(o) ? clamp(o, 0, 1) : 1
    // Every fade on it (back into view, or the resting row's) ends: only the leave draws it now.
    this.unfade(p.card)
    if (L.last) { L.W0 = p.card.getBoundingClientRect().width; return }
    L.W0 = p.slot.getBoundingClientRect().width
    L.pinFrom = { off: Number(host.tray.dataset.pin || 0), e: 0 }
    L.hold = null
    this.holdFor(host, L)
  }

  /** The open card a leave holds on screen: the one open and still now, kept from the first frame it is so. */
  private holdFor(host: RowHost, L: Leaver): void {
    const id = !host.narrow && this.open !== L.id ? this.open : null
    const q = id && !this.movers.has(id) ? host.fresh(id) : null
    if (!id || !q || q.card.style.position !== 'absolute') { L.hold = null; return }
    if (L.hold?.id === id) return
    const x0 = q.slot.getBoundingClientRect().left, l = q.card.getBoundingClientRect().left
    L.hold = { id, p: q, x0, off: Math.abs(l - x0) > 0.5 ? s => stickLeft(host.strip.getBoundingClientRect(), s.left, s.width, this.past.get(id)?.p.to) : undefined, W: parseFloat(q.card.style.width) || q.card.offsetWidth, H: parseFloat(q.card.style.height) || q.card.offsetHeight }
  }

  /** The leaves that have run their time: each is told it has gone, after its last frame. */
  private endLeaves(host: RowHost, T: number): void {
    const gone: Leave[] = []
    for (const L of [...this.leavers.values()]) if (L.t0 != null && T >= L.t0 + L.ms) { this.leavers.delete(L.id); gone.push(L) }
    let peeked = false
    for (const k of [...this.peeks.values()]) {
      const g = k.gone
      if (!g || g.t0 == null || T < g.t0 + g.ms) continue
      k.p.card.style.opacity = '0'
      this.peeks.delete(k.id)
      gone.push(g)
      peeked = true
    }
    // The card next to a phone's open card fades in beside it once the one it replaces has gone, and the row goes to its new place (`follow`).
    if (peeked && host.narrow && this.open && !this.movers.size) {
      if (!this.pulled) { this.neighbours(host, T, 0, this.settling ? this.offNow(T) : undefined); this.settling = true }
      this.phoneFrame(host, T)
    }
    for (const g of gone) { g.done(); g.resolve() }
  }

  /** Every withdrawn card at its end now (a page change or a stop): each is told it has gone. */
  private endAllLeaves(host: RowHost | null): void {
    const gone: Leave[] = []
    for (const L of this.leavers.values()) {
      if (L.t0 == null && host) this.begin(host, L, now())
      if (L.last) withdrawLastFrame(L.p, L.W0, WITHDRAW_LAST_SINK_PX, 1, 1)
      else if (host) withdrawFrame(L.p, L.W0, host.gap, 1)
      gone.push(L)
    }
    this.leavers.clear()
    for (const k of [...this.peeks.values()]) if (k.gone) { k.p.card.style.opacity = '0'; this.peeks.delete(k.id); gone.push(k.gone) }
    for (const g of gone) { g.done(); g.resolve() }
  }

  /** Every closed card back in its row, the open one at rest, the scroll in place of the transform. */
  private finish(host: RowHost, T: number): void {
    this.commit(host)
    const came = new Set<string>()
    for (const m of [...this.movers.values()]) {
      if (m.p.large) clearStretch(m.p.large)
      // One withdrawn as it came open beside a phone's open card leaves from its place in the row.
      if (!m.opening || (host.narrow && m.id !== this.open && this.leavers.has(m.id))) {
        rest(m.p)
        faces(m.p, host.w0, m.W, 1, 0, 0)
        delete m.p.slot.dataset.scroll
        if (host.narrow && this.open) shown(m.p.card, false)
      } else {
        came.add(m.id)
        m.p.slot.style.width = host.narrow ? `${host.w0}px` : `${m.W}px`
        m.p.card.style.clipPath = ''
        if (m.p.large) for (const k of ['top', 'bottom', 'transformOrigin'] as const) m.p.large.style[k] = ''
        if (m.p.small) for (const k of ['height', 'bottom'] as const) m.p.small.style[k] = ''
        faces(m.p, m.W, m.W, 0, 1, 1)
        titleOnHeading(m.p, m.ends)
      }
      this.movers.delete(m.id)
    }
    if (!host.narrow) {
      this.unshiftRow(host)
      host.strip.scrollLeft = this.scrollEnd
    }
    if (this.pin) { host.tray.style.transform = ''; host.tray.dataset.pin = '0'; this.pin = null }
    // A phone's row once still: the open card and those beside it; any other drawn card goes back.
    const near = new Set(this.besideOpen(host).map(o => o.id))
    for (const k of [...this.peeks.values()]) if (!k.gone && !near.has(k.id)) { this.restPeek(host, k); this.peeks.delete(k.id) }
    this.anchor = null
    if (!this.open) {
      for (const a of this.rowFades) a.cancel()
      this.rowFades = []
      this.slide = this.nudge = this.closing = this.trayLeft = this.trayPath = null
    // The frame that called this keeps the clock going while it settles.
    } else if (host.narrow && !this.peeks.has(this.open)) { this.enterPhoneRow(host, T, came); this.settling = true }
    const s = this.settled
    this.settled = []
    for (const d of s) d()
  }

  private restPeek(host: RowHost, k: Peek): void {
    rest(k.p)
    shown(k.p.card, !(this.open && host.narrow))
    faces(k.p, host.w0, this.phoneW || host.w0, 1, 0, 0)
  }

  /** Stop every motion where it is drawn; a withdrawn card is at its end at once. */
  stopAll(): void {
    if (this.raf) cancelAnimationFrame(this.raf)
    this.raf = 0
    this.epoch++
    this.settling = false
    this.leaveStretch()
    // Every card stays where it is drawn, laid out there.
    if (this.host) this.commit(this.host)
    this.endAllLeaves(this.host)
    this.movers.clear()
    this.anchor = this.nudge = this.closing = null
    if (this.slide) this.slide.off = pathTo(0, 0, 0, 0)
    if (this.host) this.unshiftRow(this.host)
    const s = this.settled
    this.settled = []
    for (const d of s) d()
    this.laidOut()
  }

  /**
   * The row is no longer on the page (the tray folded to its pill, which unmounts its cards): every
   * motion ends and the open card and the cards drawn beside it are forgotten, so the row drawn
   * again starts at rest and its first open is an open, not a switch from a card that left with it.
   */
  rowGone(): void {
    this.stopAll()
    this.pulled = null
    for (const a of this.rowFades) a.cancel()
    this.rowFades = []
    this.peeks.clear()
    this.open = this.slide = null
  }

  /** Forget one card (it leaves the row another way); it stays where it is drawn. */
  drop(id: string): void {
    if (this.stretching?.id === id) this.leaveStretch()
    // A card a motion moves stays where it is drawn, laid out there, its slot as wide as it is drawn.
    const m = this.movers.get(id)
    if (m) {
      if (this.held && m.drawn) m.p.slot.style.width = `${m.drawn.w.toFixed(2)}px`
      this.settle(m)
    }
    const L = this.leavers.get(id) ?? this.peeks.get(id)?.gone
    const had = this.movers.delete(id) || this.leavers.delete(id) || this.peeks.delete(id)
    this.leavers.delete(id)
    this.peeks.delete(id)
    L?.resolve()
    if (this.open === id) this.open = null
    if (this.flown === id) this.flown = null
    if (this.anchor?.id === id) this.anchor = null
    if (this.slide?.id === id) this.slide = null
    if (had && !this.movers.size && !this.peeks.size && !this.leavers.size && this.raf) this.stopAll()
    else if (!this.movers.size && this.held && this.host) this.commit(this.host)
    this.laidOut()
  }

  /** The open card at rest, laid out for the page now: on its slot on a wide page, centred with the cards beside it on a phone. */
  still(host: RowHost, id: string, W: number, H: number): void {
    // Every way out, an early one included: taking the host can already have laid the row out again.
    try { this.place(host, id, W, H) } finally { this.laidOut() }
  }

  private place(host: RowHost, id: string, W: number, H: number): void {
    this.useHost(host)
    this.owed = null
    if (this.pulled) return
    if (this.busy && !this.nearly && (this.settling || this.movers.size > 0 || this.stretching)) { this.owed = { id, W, H }; return }
    const o = host.order.find(x => x.id === id)
    if (!o) return
    this.open = id
    if (host.narrow) {
      this.phoneW = W
      if (!this.peeks.has(id)) {
        this.enterPhoneRow(host, now(), null)
        // The resting row (a wide page's, after a crossing) goes under the open card, as it does when one opens.
        this.fadeRow(host, true)
      }
      else {
        // Each card of its row laid out again for the page as it is now (its open width, its face's height).
        for (const k of this.peeks.values()) if (!k.gone) this.liftPeek(host, k)
        const T = now(), added = this.neighbours(host, T)
        this.follow(host, T)
        if (added || !ended(this.nudge, T)) { this.settling = true; this.start() }
        // A card that arrived while one stands open rests under it, hidden and out of reach.
        for (const r of host.order) {
          if (this.peeks.has(r.id) || this.movers.has(r.id) || r.parts.card.dataset.leaving || r.parts.card.inert) continue
          shown(r.parts.card, false)
        }
      }
      this.phoneFrame(host, now())
      return
    }
    const p = o.parts
    p.slot.style.width = `${W.toFixed(2)}px`
    const S = p.slot.getBoundingClientRect()
    const C = ((p.card.offsetParent as HTMLElement | null) ?? p.tray).getBoundingClientRect()
    // On its place, or at the row's end where the row was scrolled past it (`rowPan`).
    const l = stickLeft(host.strip.getBoundingClientRect(), S.left, S.width, this.past.get(id)?.p.to)
    Object.assign(p.card.style, {
      position: 'absolute', left: `${(l - C.left).toFixed(2)}px`, top: `${(S.bottom - C.top - H).toFixed(2)}px`,
      width: `${S.width.toFixed(2)}px`, height: `${H.toFixed(2)}px`, zIndex: '3', clipPath: '', transform: '',
    })
  }

  /**
   * A phone's resting row shows no sliver of a small card at its ends or under a card that moves
   * (the mock's `cut`). A card goes and comes with how much of it is in view, so it follows the
   * finger: as one fades out at an end the next fades in, and some card shows in every frame (`rowSight`).
   */
  phoneCut(host: RowHost): void {
    if (!host.narrow) {
      // A wide row hides no card: one a phone's row hid comes back.
      for (const o of host.order) if (o.parts.card.dataset.cut) { delete o.parts.card.dataset.cut; shown(o.parts.card, true) }
      return
    }
    if (this.busy || this.open) return
    this.cutRow(host)
  }

  /** `phoneCut` on a phone row with no card open, whatever moves it: a leave runs it every frame. */
  private cutRow(host: RowHost): void {
    const S = host.strip.getBoundingClientRect(), l = S.left + ROW_BLEED_PX, r = S.right - ROW_BLEED_PX
    const see = rowSight(r - l, host.w0, host.gap)
    const row = host.order.filter(o => o.parts.card.style.position !== 'absolute' && !o.parts.card.dataset.leaving)
    // Every slot read before a card is written: one layout for the row, whatever its length.
    const f = row.map(o => inView(o.parts.slot.getBoundingClientRect(), l, r))
    row.forEach((o, i) => cutTo(o.parts.card, see(f[i]), f[i] >= 0.5))
  }

  /** The row as the page lays it out now; a page that crossed the phone breakpoint ends the old layout's motions and leaves. */
  setHost(host: RowHost): void { if (this.useHost(host)) this.laidOut() }

  /** Whether a motion moves *id* now (it is not back in its row yet). */
  moves(id: string): boolean { return this.movers.has(id) }

  /** Whether *id* is withdrawn and has not gone yet. */
  leaving(id: string): boolean { return this.leavers.has(id) || !!this.peeks.get(id)?.gone }

  /**
   * Withdraw *id* from the row on the row's clock, over *ms*. *done* is told once it has gone (its
   * last frame drawn); the returned motion ends then too, or when it is let go (`drop`).
   * - A card a close still moves, or that is open and about to close, leaves once the close has
   *   landed it in its row.
   * - *last*: the row's last card leaves from where it is drawn, as the tray sinks and fades with it.
   * - A phone card drawn beside the open one keeps its place while its frame collapses, so no
   *   other card moves into it; the card next to it then fades in beside the open card.
   * - Any other card's slot and the gap after it go to 0 while its frame collapses about its
   *   middle; an open card on a wide page holds its place on screen meanwhile (`holdOpen`).
   */
  withdraw(host: RowHost, id: string, o: { ms: number; last: boolean; done: () => void }): Motion {
    this.useHost(host, false)
    let resolve = () => {}
    const finished = new Promise<void>(r => { resolve = r })
    const p = host.fresh(id)
    if (!p) { o.done(); resolve(); return { stop: () => {}, finished } }
    const T = now(), ms = host.reduced ? 0 : o.ms
    const leave: Leave = { t0: null, since: T, ms, done: o.done, resolve }
    const k = this.peeks.get(id)
    if (host.narrow && k && id !== this.open && !this.movers.has(id) && !o.last) {
      k.gone = { ...leave, t0: T }
      // Its fade in (or out) stops where it is: the leave fades it from there, never brighter.
      const v = at(k.o, T)
      k.o = pathTo(T, 0, v, v, 0)
      p.card.dataset.leaving = '1'
    } else {
      if (o.last) {
        // It does not close first: it leaves from where it is drawn, and only its leave draws it.
        const m = this.movers.get(id)
        if (m) this.settle(m)
        this.movers.delete(id)
        this.peeks.delete(id)
        if (this.open === id) this.open = null
        if (this.anchor?.id === id) this.anchor = null
        if (this.slide?.id === id) this.slide = null
      }
      const L: Leaver = { ...leave, id, p, last: o.last, W0: 0, o0: 1, pinFrom: null, hold: null }
      this.leavers.set(id, L)
      if (o.last || (!this.movers.has(id) && this.open !== id)) this.begin(host, L, T)
    }
    this.start()
    return { stop: () => this.drop(id), finished }
  }

  /** Whether *id* is drawn as one of a phone's row of open faces now. */
  drawsFace(id: string): boolean { return this.peeks.has(id) }
}
