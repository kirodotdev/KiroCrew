/**
 * The row's open, close and switch motions, on one clock for the whole row (the approved
 * mock's `twFrame`): each frame every moving value comes from its own path, then the row's one
 * layout function (`motionFrame.rowPack`, `phonePack` on a phone) places every card from the
 * widths and one anchor, then each card is drawn where the layout puts it.
 *
 * - A frame writes transforms and opacity only (and the clips that cut a box): the page is read,
 *   and the row laid out, when a motion starts or is taken over and when it ends (`commit`), never
 *   on a frame between. Each moving card is drawn by `cardFrame` inside one box it is given for
 *   the motion.
 * - Wide page: the slots keep the widths they had when the motion began, and each resting slot is
 *   moved by its own translate to where the layout puts it, so the cards at rest move with the
 *   moving ones and every gap is the row's gap; the tray is held as wide as the widest it is drawn
 *   at and draws its width with transforms (`trayHold`). The scroll is held, the translates take
 *   its place while the motion runs, and the slots take their widths and the scroll its place
 *   when it ends. A lifted card stands exactly on its slot; one larger than a small card is
 *   narrowed at the row's ends, never cut.
 * - Phone: an open card is `phoneRow(...).card` wide and centred. While one is open the cards
 *   beside it are their own open faces drawn at `PEEK_SCALE`, one gap from it, and a switch moves
 *   the whole row sideways: every drawn card stands one gap from the next in every frame.
 * - A request takes over every value from where it is drawn and how fast it moves
 *   (`motionFrame.path`): nothing jumps, stops, turns round or passes its end.
 */
import { cubicBezier } from 'framer-motion'
import { CLOSE_MS, EASE_GROW, OPEN_MS, WITHDRAW_LAST_SINK_PX, PEEK_IN_MS, PEEK_OUT_MS, PEEK_SCALE, ROW_BLEED_PX, ROW_FADE_MS, SMALL_H, STRETCH_MS, SWITCH_MS, TRAY_SIDE } from './constants'
import {
  at, boxHeight, coverScale, look as lookAt, opennessOf, path, phonePack, progress, revealScroll, rowPack, sm, speed, type Path, type RowItem,
} from './motionFrame'
import { phoneRow } from './openFit'
import { LAST_WITHDRAW } from './dockReserve'
import { drawCard, liftCard, readCard, settleCard, type CardDraw, type CardFrame } from './cardFrame'
import { besideEvidence, clearStretch, drawStretch } from './stretchFace'
import { drawTray, holdTray, readTray, releaseTray, restLeft, rowRoom, trayLeftAt, trayWidth, type TrayHold } from './trayHold'
import { inView, rowSight } from './rowSight'
import { faces, holdOpen, laterLines, rest, titleEnds, titleOnHeading, withdrawFrame, withdrawLastFrame, type CardParts, type Motion, type TitleBox } from './trayMotion'

export { titleSize } from './cardFrame'

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const easeGrow = cubicBezier(...EASE_GROW)
const linear = (u: number) => u
const now = () => performance.now()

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
  W: number
  H: number
  /** Its width; on a phone also its left edge (it moves alone, not on its slot). */
  w: Path
  x: Path | null
  t0: number
  ms: number
  content0: number
  face0: number
  /** What was drawn last: rule M across a take-over, and where a take-over starts. */
  drawn: { T: number; content: number; face: number; l: number; w: number; d: CardDraw } | null
  /** What its frames read of the page, and the box it is drawn in; null until the motion lays it out (`lift`). */
  f: CardFrame | null
  hist: { T: number; l: number }[]
  ends: [TitleBox, TitleBox] | null
  /** The scroll the row goes back to when it closes. */
  scroll: number
  done: (() => void)[]
}

/** A card drawn in a phone's row while a card is open: its centre from the layout, its scale and opacity from paths. */
interface Peek {
  id: string
  p: CardParts
  s: Path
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
  /** Wide page: the open card it holds on screen while the row changes under it, while that card stays open and still. */
  hold: { id: string; p: CardParts; x0: number; W: number; H: number } | null
}

/** The open card on its way to another height (its evidence unfolds or folds): its bottom edge stands, its top edge moves. */
interface Stretch { id: string; p: CardParts; face: HTMLElement; h: Path; beside: number; scroll: number; resolve: () => void }

/** A card withdrawn while open, whose close has not begun, waits this long at most before it leaves from where it stands. */
const LEAVE_WAIT_MS = CLOSE_MS + 400

const ended = (q: Path | null, T: number) => !q || T >= q.t0 + q.ms
/** A card the row hides is out of the tab order and takes no taps (`inert`); one it shows is back in both. */
const shown = (card: HTMLElement, on: boolean) => { card.style.opacity = on ? '' : '0'; card.style.pointerEvents = ''; card.inert = !on }
/**
 * A small card the phone's resting row cuts at an end, drawn at *o*: less than half in view it takes no
 * taps, but it stays focusable (focusing it scrolls the row to it).
 */
const cutTo = (card: HTMLElement, o: number, half: boolean) => {
  if (o >= 1) { if (card.dataset.cut) { delete card.dataset.cut; shown(card, true) } return }
  card.dataset.cut = '1'; card.inert = false
  const op = o <= 0 ? '0' : o.toFixed(3), taps = half ? '' : 'none'
  if (card.style.opacity !== op) card.style.opacity = op
  if (card.style.pointerEvents !== taps) card.style.pointerEvents = taps
}
/** A card the motion draws is no longer cut: it takes taps again (focusing a cut card may open it). */
const uncut = (card: HTMLElement) => { if (!card.dataset.cut) return; delete card.dataset.cut; card.style.pointerEvents = '' }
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
  /** The card every other one is placed from; its left edge (wide) or centre (phone) follows this path. */
  private anchor: { id: string; x: Path } | null = null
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
  /** Whether an open, close or switch has frames left to settle (`finish`); a leave alone does not. */
  private settling = false
  /** Wide page: the tray held for the motion, the row's content total where it ends, and the row as the last frame drew it. */
  private held: TrayHold | null = null
  private endTotal = 0
  private lastRow: { x: Map<string, number>; left: number; w: number; Sl: number } | null = null
  private stretching: Stretch | null = null
  /** The window's width, read when the row is given. */
  private vw = 0
  /** A finger holds the phone's row (`grab`): where the open card's centre was when it took it. */
  private pulled: { id: string; c0: number } | null = null

  /** Whether a motion runs now. */
  get busy(): boolean { return this.raf !== 0 }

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
    // A motion taken over is laid out as it is drawn now, so the page is read where its cards stand.
    this.commit(host)
    const prev = this.open
    this.open = target?.id ?? null
    // A motion that takes over another goes on from that one's scroll; a leave alone is not one.
    this.takeover = this.settling
    if (!this.settling) this.scroll0 = host.strip.scrollLeft
    this.settling = true
    const ms = host.reduced ? 0 : target ? (prev && prev !== target.id ? SWITCH_MS : OPEN_MS) : CLOSE_MS
    const finished = new Promise<void>(res => { this.settled.push(() => { done?.(); res() }) })
    if (host.narrow) this.phoneGo(host, target, prev, T, ms)
    else this.wideGo(host, target, prev, T, ms)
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
  private retarget(host: RowHost, p: CardParts, id: string, opening: boolean, W: number, H: number, T: number, ms: number, x: Path | null = null): void {
    const m = this.movers.get(id)
    const end = opening ? W : host.w0
    // From the width it is drawn at: a card the row's end narrows starts its new path there, so
    // a close never widens it back first.
    const wNow = m ? (m.drawn?.w ?? at(m.w, T)) : p.slot.getBoundingClientRect().width
    if (m && m.opening === opening && Math.abs(m.w.to - end) < 0.5 && !x) return
    const look = m?.drawn ?? { content: opening ? 0 : 1, face: opening ? 1 : 0 }
    if (!m && opening) p.slot.dataset.scroll = String(host.strip.scrollLeft)
    if (p.large) p.large.style.width = `${W}px`
    this.movers.set(id, {
      id, p, opening, W, H, x,
      w: path(T, ms, wNow, end, m ? speed(m.w, T) : 0, opening || ms === SWITCH_MS ? undefined : easeGrow),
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
      const w = m.drawn?.w ?? at(m.w, T)
      const h = m.drawn?.d.h ?? boxHeight(opennessOf(w, host.w0, m.W), m.H)
      return { w, h, l: m.drawn?.l ?? (m.x ? at(m.x, T) : m.p.slot.getBoundingClientRect().left) }
    })
    // A moving card's slot is never moved (`placeRest`): a slot moved while it rested stands where
    // the row lays it out before its card is read, so it is not the card's containing block.
    for (const m of todo) if (m.p.slot.style.translate) m.p.slot.style.translate = ''
    todo.forEach((m, i) => { m.f = readCard(m.p, { opening: m.opening, ...box[i], W: m.W, H: m.H, ends: m.ends }) })
    const hold = !host.narrow && this.movers.size > 0 ? readTray(host) : null
    for (const m of todo) {
      this.unfade(m.p.card)
      uncut(m.p.card)
      liftCard(m.p, m.f as CardFrame, m.opening, host.w0, m.ends)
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
    this.held = null
    this.lastRow = null
    if (!hd) return
    for (const o of host.order) { const m = this.movers.get(o.id); if (m?.drawn) o.parts.slot.style.width = `${m.drawn.w.toFixed(2)}px` }
    releaseTray(hd, row?.left ?? hd.L0, row?.w ?? hd.W0)
    if (row) this.placeRest(host, row.x, row.Sl)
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
    const max = Math.max(0, total - view)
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
      this.trayPath = path(T, ms, end.left0, end.left, this.trayPath ? speed(this.trayPath, T) : 0)
    } else { this.pin = path(T, ms, pinNow, 0, 0, easeGrow); this.trayLeft = null; this.trayPath = null }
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
      const l = to > 0 ? this.rest.get(id)?.l : this.movers.get(id)?.drawn?.l ?? order[idx(id)]?.parts.card.getBoundingClientRect().left
      if ((v > 0 || to > 0) && l != null) this.past.set(id, { p: path(T, ms, v, to, 0, target || ms === SWITCH_MS ? undefined : easeGrow), l, most: Math.max(v, to), now: v })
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
    this.anchor = { id: an, x: path(T, ms, l0, SL + cx(ai) - this.scrollEnd, v0) }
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
      return { w: at(m.w, T), wT: w0, trim: !m.opening, nb: m.opening && o.id !== this.anchor?.id, lim: r?.r, limL: r?.l }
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
      const qa = items[ai]
      if (qa.w > w0 && (qa.trim || this.movers.get(order[ai].id)?.opening)) {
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
    order.forEach((o, i) => {
      const m = this.movers.get(o.id)
      if (!m) return
      // An opening card the row's end still holds at a small card's width has not begun to grow: its
      // open starts from there once it comes into view, so it grows on its own curve, never at the
      // speed the row slides it in (the width it held back would otherwise follow the slide). The
      // slide that brings it into view ends with the request's time, and so does the wait. One that
      // reaches past a short row (`past`) grows with the slide: its end moves out as it comes in.
      const held = w[i] <= w0 + 0.01 && at(m.w, T) > w0 + 0.5 && !this.past.get(o.id)?.p.to
      if (m.opening && m.w.ms > 0 && held && T < m.t0 + m.ms) m.w = path(T, m.w.ms, w0, m.w.to, 0, m.w.ease)
      this.draw(m, T, x[i], w[i], { l: A.l, r: endOf(o.id, x[i]) }, w0, (m.f?.pl ?? 0) + dT)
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
    const { content, face } = lookAt(m.opening, m.ms, m.content0, m.face0, progress(m.w, T), m.drawn, m.drawn ? T - m.drawn.T : 0)
    const v = opennessOf(w, w0, m.W)
    const h = boxHeight(v, m.H), s = coverScale(w, h, m.W, m.H)
    // The row's ends trim what passes them, as they trim any small card; the layout narrows a card
    // larger than a small one before it would reach an end, so that trim is the small card's own.
    const cutL = A ? Math.max(0, A.l - l) : 0, cutR = A ? Math.max(0, l + w - A.r) : 0
    const d: CardDraw = { l, w, h, pl, cutL, cutR, v, s, content, face, opening: m.opening, w0, W: m.W }
    drawCard(m.p, m.f, d, m.ends)
    m.drawn = { T, content, face, l, w, d }
    if (m.hist.length && m.hist[m.hist.length - 1].T >= T) m.hist.pop()
    m.hist.push({ T, l })
    if (m.hist.length > 2) m.hist.shift()
  }

  // ── Phone ──

  private phoneGo(host: RowHost, target: Target | null, prev: string | null, T: number, ms: number): void {
    const parts = (id: string) => host.order.find(o => o.id === id)?.parts
    const geo = phoneRow(this.vw)
    if (target) this.phoneW = target.W
    const W = this.phoneW || geo.card
    const centreLeft = (this.vw - W) / 2
    const rowShown = this.peeks.size > 0
    if (target && prev && rowShown && this.peeks.has(prev)) {
      // A switch while the row is drawn: the whole row moves sideways.
      this.phoneSwitch(host, target, prev, T, ms)
      return
    }
    // A card the row draws becomes a mover again from where it is drawn.
    const fromPeek = (id: string, opening: boolean, to: number, xTo: number) => {
      const k = this.peeks.get(id), p = parts(id)
      if (!k || !p) return false
      const s = at(k.s, T), c = k.hist.length ? k.hist[k.hist.length - 1].c : this.vw / 2
      this.peeks.delete(id)
      this.movers.set(id, {
        id, p, opening, W, H: this.faceH(p), w: path(T, ms, W * s, to, W * speed(k.s, T), opening ? undefined : easeGrow),
        x: path(T, ms, c - (W * s) / 2, xTo, histSpeedC(k.hist, T) - (W * speed(k.s, T)) / 2, opening ? undefined : easeGrow),
        t0: T, ms, content0: 1, face0: 0, drawn: null, hist: [], ends: titleEnds(p, host.w0),
        scroll: Number(p.slot.dataset.scroll ?? host.strip.scrollLeft), done: [], f: null,
      })
      return true
    }
    if (prev && prev !== target?.id) {
      const p = parts(prev)
      if (p) {
        // It goes back to its slot; the row is scrolled to where the slot shows first.
        const back = this.movers.get(prev)?.scroll ?? Number(p.slot.dataset.scroll ?? host.strip.scrollLeft)
        host.strip.scrollLeft = back
        // One reached by a switch may lie past the row's end there: the row is brought to it, unseen under the open card.
        const S = host.strip.getBoundingClientRect(), b = p.slot.getBoundingClientRect(), from = host.strip.scrollLeft
        const to = revealScroll(from, b.left - S.left + from - ROW_BLEED_PX, b.width, S.width - 2 * ROW_BLEED_PX, host.strip.scrollWidth - S.width)
        if (Math.abs(to - from) > 1) host.strip.scrollLeft = to
        this.scroll0 = host.strip.scrollLeft
        const slotL = p.slot.getBoundingClientRect().left
        if (!fromPeek(prev, false, host.w0, slotL)) {
          const m = this.movers.get(prev)
          this.retarget(host, p, prev, false, W, m?.H ?? (p.card.getBoundingClientRect().height || SMALL_H), T, ms, path(T, ms, m?.drawn?.l ?? slotL, slotL, m ? histSpeed(m.hist, T) : 0, easeGrow))
        }
      }
      // The cards beside it fade out in four frames, staying one gap from it; a withdrawn
      // one keeps the fade its leave gives it.
      for (const k of this.peeks.values()) if (!k.gone) k.o = path(T, host.reduced ? 0 : PEEK_OUT_MS, at(k.o, T), 0, 0, linear)
    }
    if (target) {
      const p = parts(target.id)
      if (p) {
        const m = this.movers.get(target.id)
        const l0 = m?.drawn?.l ?? p.slot.getBoundingClientRect().left
        this.retarget(host, p, target.id, true, W, target.H, T, ms, path(T, ms, l0, centreLeft, m ? histSpeed(m.hist, T) : 0))
      }
    }
    this.fadeRow(host, !!target)
    this.anchor = null
  }

  /** The phone's resting row fades out under an open card, and back in as it closes. */
  private fadeRow(host: RowHost, out: boolean): void {
    for (const a of this.rowFades) a.cancel()
    this.rowFades = []
    const S = host.strip.getBoundingClientRect(), rl = S.left + ROW_BLEED_PX, rr = S.right - ROW_BLEED_PX
    const see = rowSight(rr - rl, host.w0, host.gap)
    for (const o of host.order) {
      // A card still drawn where it stood (an answered one holding its done face) is not one of
      // the resting row, whatever its slot shows: only its flight takes it away (`cutRow` too).
      if (this.movers.has(o.id) || this.peeks.has(o.id) || o.parts.card.dataset.leaving || o.parts.card.style.position === 'absolute') continue
      const c = o.parts.card, from = +getComputedStyle(c).opacity
      // Hidden under an open card it is out of reach at once; coming back it is in reach at once.
      delete c.dataset.cut
      shown(c, !out)
      let to = out ? 0 : 1
      if (!out) {
        // Coming back: as much of it as the row shows where it stands (`phoneCut`).
        const f = inView(o.parts.slot.getBoundingClientRect(), rl, rr)
        to = see(f)
        cutTo(c, to, f >= 0.5)
        if (to <= 0) continue
      }
      // Reduced motion: the same states, with no fade.
      if (host.reduced) continue
      this.rowFades.push(c.animate([{ opacity: from }, { opacity: to }], { duration: ROW_FADE_MS, easing: 'ease-out', fill: out ? 'forwards' : 'none' }))
    }
  }

  private phoneSwitch(host: RowHost, target: Target, prev: string, T: number, ms: number): void {
    // A card leaving from its slot is not one of the row the switch slides through.
    const order = host.order.filter(o => !this.leavers.has(o.id))
    const ti = order.findIndex(o => o.id === target.id), pi = order.findIndex(o => o.id === prev)
    const lo = Math.max(0, Math.min(ti, pi) - 1), hi = Math.min(order.length - 1, Math.max(ti, pi) + 1)
    const k0 = this.peeks.get(target.id)
    const v0 = this.anchor?.id === target.id ? speed(this.anchor.x, T) : histSpeedC(k0?.hist ?? [], T)
    // Where the new card stands in the row as it is drawn now: a card the row does not draw yet
    // (a switch further than the card beside) starts there, so the row slides the whole way.
    const kp = this.peeks.get(prev)
    const cPrev = this.anchor?.id === prev ? at(this.anchor.x, T) : kp?.hist.length ? kp.hist[kp.hist.length - 1].c : this.vw / 2
    const Wd = this.phoneW || target.W
    const span: { w: number; s: number; c?: number }[] = order.slice(lo, hi + 1).map(o => { const k = this.peeks.get(o.id); return { w: Wd, s: k ? at(k.s, T) : PEEK_SCALE } })
    span[pi - lo] = { ...span[pi - lo], c: cPrev }
    const cIn = phonePack(span, pi - lo, phoneRow(this.vw).gap)[ti - lo]
    const sv = (id: string) => { const k = this.peeks.get(id); return k ? speed(k.s, T) : 0 }
    // One progress: when anything of the row still moves, every path of the switch takes the
    // curve that turns from a speed, so the sizes and the slide end on the same frame.
    let moving = v0 !== 0
    for (let i = lo; i <= hi; i++) moving ||= sv(order[i].id) !== 0
    const ease = moving ? sm : undefined
    for (let i = lo; i <= hi; i++) {
      const o = order[i], k = this.peeks.get(o.id)
      if (o.parts.large) o.parts.large.style.width = `${target.W}px`
      this.peeks.set(o.id, {
        id: o.id, p: o.parts,
        s: path(T, ms, k ? at(k.s, T) : PEEK_SCALE, i === ti ? 1 : PEEK_SCALE, sv(o.id), ease),
        // A withdrawn one keeps the opacity its leave fades it from.
        o: k?.gone ? k.o : path(T, 0, 1, 1), hist: k?.hist ?? [], gone: k?.gone, box: null,
      })
    }
    // Every card the switch slides through is laid out once, at the open width it is drawn at.
    for (let i = lo; i <= hi; i++) { const k = this.peeks.get(order[i].id); if (k && !k.gone) this.liftPeek(host, k) }
    const k = this.peeks.get(target.id) as Peek
    const c0 = k.hist.length ? k.hist[k.hist.length - 1].c : cIn
    this.anchor = { id: target.id, x: path(T, ms, c0, this.vw / 2, v0, ease) }
  }

  /** The cards beside a phone's open card once it stands open, fading in at their places. */
  private enterPhoneRow(host: RowHost, T: number): void {
    const o = host.order.find(x => x.id === this.open)
    if (!o) return
    const k: Peek = { id: o.id, p: o.parts, s: path(T, 0, 1, 1), o: path(T, 0, 1, 1), hist: [{ T, c: this.vw / 2 }], box: null }
    this.peeks.set(o.id, k)
    this.liftPeek(host, k)
    this.neighbours(host, T)
    this.anchor = { id: o.id, x: path(T, 0, this.vw / 2, this.vw / 2) }
  }

  /**
   * The phone's open card has the cards beside it in the row (a card that leaves is not one of
   * them): one the row does not draw yet fades in at its place, and a drawn card no longer beside
   * it goes back to the row. True when a card was added.
   */
  private neighbours(host: RowHost, T = now()): boolean {
    // A withdrawn card the row still draws keeps its side until its own leave ends.
    const row = host.order.filter(o => !o.parts.card.dataset.leaving || this.peeks.has(o.id))
    const ai = row.findIndex(o => o.id === this.open)
    if (ai < 0) return false
    const near = new Set([row[ai - 1]?.id, row[ai]?.id, row[ai + 1]?.id])
    for (const k of [...this.peeks.values()]) if (!k.gone && !near.has(k.id)) { this.restPeek(host, k); this.peeks.delete(k.id) }
    let added = false
    for (const n of [row[ai - 1], row[ai + 1]]) {
      if (!n || this.peeks.has(n.id)) continue
      if (n.parts.large) n.parts.large.style.width = `${this.phoneW}px`
      const k: Peek = { id: n.id, p: n.parts, s: path(T, 0, PEEK_SCALE, PEEK_SCALE), o: path(T, host.reduced ? 0 : PEEK_IN_MS, 0, 1, 0, sm), hist: [], box: null }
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
    faces(p, W, W, 0, 1, 1)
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
    this.anchor = null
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

  /** The phone's row: every drawn card placed by `phonePack` from the anchor (a mover's drawn box, or the anchor's path). */
  private phoneFrame(host: RowHost, T: number): void {
    for (const m of this.movers.values()) {
      const w = at(m.w, T), l = at(m.x as Path, T)
      this.draw(m, T, l, w, null, host.w0, m.f?.pl ?? 0)
    }
    if (!this.peeks.size) return
    const W = this.phoneW || phoneRow(this.vw).card
    const gap = phoneRow(this.vw).gap
    const shown = host.order.filter(o => this.peeks.has(o.id) || this.movers.has(o.id))
    const items = shown.map(o => {
      const m = this.movers.get(o.id)
      if (m?.drawn) return { w: m.drawn.w, s: 1, c: m.drawn.l + m.drawn.w / 2 }
      return { w: W, s: at((this.peeks.get(o.id) as Peek).s, T) }
    })
    let ai = shown.findIndex(o => this.movers.has(o.id))
    if (ai < 0 && this.anchor) { ai = shown.findIndex(o => o.id === this.anchor?.id); if (ai >= 0) items[ai].c = at(this.anchor.x, T) }
    // At rest the open card stands centred.
    if (ai < 0 && this.open) { ai = shown.findIndex(o => o.id === this.open); if (ai >= 0) items[ai].c = this.vw / 2 }
    if (ai < 0) return
    const C = phonePack(items, ai, gap)
    shown.forEach((o, j) => {
      const k = this.peeks.get(o.id)
      if (!k || this.movers.has(o.id)) return
      // A card the switch passes through may have mounted its open face after the switch began:
      // it is laid out once, on the frame its face is first there.
      if (!k.p.large) { const q = host.fresh(o.id); if (q?.large) { k.p = q; k.box = null } }
      if (!k.box && !k.gone) this.liftPeek(host, k)
      const b = k.box
      if (!b) return
      const p = k.p, s = items[j].s
      const g = k.gone ? leaveAt(k.gone, T) : 0
      const op = at(k.o, T) * (1 - sm(g))
      const right = j > ai
      const z = o.id === this.open ? '3' : '2'
      if (p.card.style.zIndex !== z) p.card.style.zIndex = z
      const sc = Math.abs(s - 1) > 1e-4 ? `scale(${s.toFixed(4)})` : ''
      if (!k.gone) {
        // Moved from the box it is laid out on to its centre, scaled about its bottom centre.
        const dx = C[j] - b.w / 2 - b.pl
        p.card.style.transform = `translate(${dx.toFixed(2)}px, 0px)${sc ? ` ${sc}` : ''}`
      } else {
        // A withdrawn card keeps its place (W) in the row; its frame narrows towards the open card,
        // its edge beside it standing still, so that gap stays the row's gap in every frame and its
        // content keeps its place, cut by the narrowing frame. The leave lays its frame out each frame.
        const wd = b.w * (1 - g)
        const left = right ? C[j] - (b.w * s) / 2 : C[j] + (b.w * s) / 2 - wd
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
      if (p.large && p.large.style.opacity !== '1.000') p.large.style.opacity = '1.000'
      // A card drawn beside the open one is in reach (its small face opens it); one that
      // leaves is not, nor one faded out (a close fades it before it goes back to its slot).
      const inert = !!k.gone || op <= 0.001
      if (p.card.inert !== inert) p.card.inert = inert
      if (k.hist.length && k.hist[k.hist.length - 1].T >= T) k.hist.pop()
      k.hist.push({ T, c: C[j] })
      if (k.hist.length > 2) k.hist.shift()
    })
  }

  /**
   * The open card *id* to *H* tall, from the height and speed it is drawn at, its evidence from
   * *scroll* back to its top. One still opening lands first. Its face is laid out at *H* already.
   */
  stretch(host: RowHost, id: string, H: number, scroll: number): Motion {
    this.useHost(host, false)
    const T = now(), p = host.fresh(id), face = p?.large, was = this.stretching?.h
    if (!p || !face) return { stop: () => {}, finished: Promise.resolve() }
    const from = this.movers.get(id)?.H ?? parseFloat(p.card.style.height)
    this.leaveStretch()
    clearStretch(face)
    let resolve = () => {}
    const finished = new Promise<void>(done => { resolve = done })
    const own: Stretch = { id, p, face, h: path(T, host.reduced ? 0 : STRETCH_MS, from, H, was ? speed(was, T) : 0), beside: besideEvidence(face), scroll, resolve }
    this.stretching = own
    this.drawStretch(T)
    this.start()
    this.laidOut()
    return { stop: () => { if (this.stretching === own) this.leaveStretch() }, finished }
  }

  private drawStretch(T: number): void {
    const q = this.stretching
    if (!q) return
    const wait = this.movers.has(q.id)
    if (wait) q.h.t0 = T
    const h = at(q.h, T), s = q.p.card.style
    drawStretch(q.face, h, q.beside, q.scroll * (1 - progress(q.h, T)))
    if (wait) return
    s.top = `${(parseFloat(s.top) + parseFloat(s.height) - h).toFixed(2)}px`
    s.height = `${h.toFixed(2)}px`
    for (const L of this.leavers.values()) if (L.hold?.id === q.id) L.hold.H = h
    if (!ended(q.h, T)) return
    clearStretch(q.face)
    this.leaveStretch()
  }

  /** It ends here, or another motion takes the card: its face stays as drawn until that one ends (`finish`). */
  private leaveStretch(): void {
    this.stretching?.resolve()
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
    const T = now()
    const c = this.anchor?.id === id ? at(this.anchor.x, T) : this.vw / 2
    // A switch it takes over is told of its end with the motion that runs when the finger lets go.
    this.settling = false
    this.pulled = { id, c0: c }
    this.pull(host, 0)
    return true
  }

  /** The row under the finger, *dx* from where it was taken; the open card and the one it nears trade sizes as in a switch. */
  pull(host: RowHost, dx: number): void {
    const q = this.pulled
    if (!q || this.open !== q.id) return
    const T = now(), c = q.c0 + dx, off = c - this.vw / 2, pitch = this.pitch
    const p = clamp(Math.abs(off) / pitch, 0, 1)
    this.anchor = { id: q.id, x: path(T, 0, c, c) }
    const row = host.order.filter(o => this.peeks.has(o.id)), i = row.findIndex(o => o.id === q.id)
    row.forEach((o, j) => {
      const k = this.peeks.get(o.id) as Peek
      const s = j === i ? 1 - (1 - PEEK_SCALE) * p : j === i - Math.sign(off) ? PEEK_SCALE + (1 - PEEK_SCALE) * p : PEEK_SCALE
      k.s = path(T, 0, s, s)
    })
    this.start()
  }

  /** The finger lets go and the open card stays: the row goes back under it. */
  letGo(host: RowHost): Motion {
    const q = this.pulled
    this.pulled = null
    if (!q || this.open !== q.id) return { stop: () => {}, finished: Promise.resolve() }
    this.settling = true
    const finished = new Promise<void>(res => { this.settled.push(res) })
    this.phoneSwitch(host, { id: q.id, W: this.phoneW, H: 0 }, q.id, now(), host.reduced ? 0 : SWITCH_MS)
    this.start()
    return { stop: () => this.drop(q.id), finished }
  }

  /** From one card's centre to the next in a phone's row, one of them open. */
  get pitch(): number { return ((this.phoneW || phoneRow(this.vw).card) * (1 + PEEK_SCALE)) / 2 + phoneRow(this.vw).gap }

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
    const run = (T: number) => {
      const epoch = this.epoch
      this.inFrame = true
      let more = false
      try { more = this.frame(T) } finally { this.inFrame = false }
      this.host?.drawn?.()
      // A stop during the frame ends this clock; a motion asked for after that stop starts its own.
      const stopped = epoch !== this.epoch
      this.raf = more && !stopped ? requestAnimationFrame(() => run(now())) : 0
      if (stopped && (this.settling || this.leavers.size > 0)) this.start()
    }
    // The first frame is drawn now, so the next frame on screen already shows one frame of motion.
    // With reduced motion every path is 0 ms long, so it ends on this frame's own (finite) time.
    run(now())
  }

  /** Draw the row at *T*; false once every motion has ended. */
  private frame(T: number): boolean {
    const host = this.host
    if (!host) return false
    // A withdrawn card first: the row is laid out from its slot's width this frame.
    this.leaveFrame(host, T)
    // A leave that landed the last card a wide motion moved lets go of the tray it held.
    if (this.held && !this.movers.size) this.commit(host)
    // The cards a leave slides into a phone's row show as they come clear, not once it has ended.
    if (host.narrow && !this.open && !this.movers.size && this.leavers.size) this.cutRow(host)
    if (host.narrow) this.phoneFrame(host, T)
    else if (this.movers.size) this.wideFrame(host, T)
    else this.drawPin(host, T)
    const moving = [...this.movers.values()].some(m => !ended(m.w, T) || !ended(m.x, T)) || !ended(this.pin, T)
      || (this.anchor != null && !ended(this.anchor.x, T)) || [...this.peeks.values()].some(k => !k.gone && (!ended(k.s, T) || !ended(k.o, T)))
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
      if (L.hold) holdOpen(L.hold.p, L.hold.x0, L.hold.W, L.hold.H)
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
    L.hold = { id, p: q, x0: q.slot.getBoundingClientRect().left, W: parseFloat(q.card.style.width) || q.card.offsetWidth, H: parseFloat(q.card.style.height) || q.card.offsetHeight }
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
    // The card next to a phone's open card fades in beside it once the one it replaces has gone.
    if (peeked && host.narrow && this.open && this.neighbours(host, T)) this.settling = true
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
    for (const m of [...this.movers.values()]) {
      if (m.p.large) clearStretch(m.p.large)
      if (!m.opening) {
        rest(m.p)
        faces(m.p, host.w0, m.W, 1, 0, 0)
        delete m.p.slot.dataset.scroll
      } else {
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
    // A phone's row once still: the open card and the two beside it; any other drawn card goes back.
    const oi = host.order.findIndex(o => o.id === this.open)
    for (const k of [...this.peeks.values()]) {
      if (k.gone) continue
      const i = host.order.findIndex(o => o.id === k.id)
      if (!this.open || Math.abs(i - oi) > 1 || at(k.o, T) <= 0.001) { this.restPeek(host, k); this.peeks.delete(k.id) }
    }
    if (!this.open) { for (const a of this.rowFades) a.cancel(); this.rowFades = []; this.anchor = null; this.trayLeft = null; this.trayPath = null }
    // The frame that called this keeps the clock going while it settles.
    else if (host.narrow && !this.peeks.has(this.open)) { this.enterPhoneRow(host, T); this.settling = true }
    else this.anchor = null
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
    this.anchor = null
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
    this.open = null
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
    if (this.anchor?.id === id) this.anchor = null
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
    if (this.pulled || (this.busy && (this.settling || this.movers.size > 0 || this.stretching))) return
    const o = host.order.find(x => x.id === id)
    if (!o) return
    this.open = id
    if (host.narrow) {
      this.phoneW = W
      if (!this.peeks.has(id)) {
        this.enterPhoneRow(host, now())
        this.peeks.forEach(k => { if (!k.gone) k.o = path(0, 0, 1, 1) })
        // The resting row (a wide page's, after a crossing) goes under the open card, as it does when one opens.
        this.fadeRow(host, true)
      }
      else {
        // Each card of its row laid out again for the page as it is now (its open width, its face's height).
        for (const k of this.peeks.values()) if (!k.gone) this.liftPeek(host, k)
        if (this.neighbours(host)) { this.settling = true; this.start() }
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
    Object.assign(p.card.style, {
      position: 'absolute', left: `${(S.left - C.left).toFixed(2)}px`, top: `${(S.bottom - C.top - H).toFixed(2)}px`,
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
      k.o = path(T, 0, v, v, 0)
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

/**
 * The tray once a motion that opens a card has run, on a wide page: the row's view then (the row
 * *total* wide, as wide as the tray may let it be) and the tray's left edge, the one it keeps
 * (*keep*, else where it stands) kept inside its area. *left0* is where it stands now. *room* is
 * the part of that view the row's scroll is planned on (`rowRoom`'s reach).
 */
export function trayEnd(host: Pick<RowHost, 'tray' | 'strip'>, total: number, keep: number | null): { view: number; room: number; left: number; left0: number; keep: number } {
  const { T, page, view0, most, reach } = rowRoom(host)
  const view = Math.max(0, Math.min(total, most)), room = Math.max(0, Math.min(total, reach))
  const w = T.width + (view - view0)
  const want = keep ?? T.left
  const lo = page.areaLeft + TRAY_SIDE, hi = page.areaRight - TRAY_SIDE - w
  // A tray the area cannot hold anywhere else stands where it rests, as `pinOffset` puts it.
  const resting = T.left - page.pin + (page.align ?? 0.5) * (T.width - w)
  return { view, room, left: hi >= lo ? clamp(want, lo, hi) : resting, left0: T.left, keep: want }
}

/** A drawn left edge's speed over its last two frames, when they are recent. */
function histSpeed(h: readonly { T: number; l: number }[], T: number): number {
  if (h.length < 2 || T - h[1].T > 40 || h[1].T <= h[0].T) return 0
  return (h[1].l - h[0].l) / (h[1].T - h[0].T)
}

function histSpeedC(h: readonly { T: number; c: number }[], T: number): number {
  if (h.length < 2 || T - h[1].T > 40 || h[1].T <= h[0].T) return 0
  return (h[1].c - h[0].c) / (h[1].T - h[0].T)
}
