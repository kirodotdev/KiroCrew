/**
 * A card the row's open, close or switch grows or shrinks, drawn with transforms and opacity
 * only: the page is read when the motion starts (or a request takes it over) and the card is laid
 * out then and when the motion lets it go, never on a frame between.
 *
 * `readCard` reads what the card's frames need and `liftCard` gives the card one box for the whole
 * motion, as wide and as tall as the largest box it is drawn at, standing on the row's bottom. Each
 * frame `drawCard` draws that frame's box inside it, the two sharing their bottom-left corner:
 * - the card is moved sideways by a translate, never laid out again;
 * - its cover (background, ring, shadow) is scaled to the box, its corner radii and shadows drawn
 *   back at their own size by the inverse scale (the scale correction Framer Motion's layout
 *   animations make), so a corner stays round and a shadow keeps its blur;
 * - its content is cut to the box by a rounded clip on the layer that holds it, so the box's own
 *   frame cuts it and nothing in it is stretched;
 * - the small face keeps a small card's size at the box's top-left corner, the open face is scaled
 *   to cover the box (`coverScale`), and the title and the rider are moved and scaled, each laid out
 *   once at the size it is drawn from (scaled uniformly, so its text never stretches). On a wide page
 *   a closing title is laid out once more, at its small width, so a long one gets its dots on the way.
 * `settleCard` writes the last frame's box as the card's own layout.
 */
import { RIDER, SMALL_H } from './constants'
import { sm } from './motionFrame'
import { laterLines, movingTitleWidth, TITLE_SEAM, TITLE_WRAP, type CardParts, type TitleBox } from './trayMotion'

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const lerp = (a: number, b: number, p: number) => a + (b - a) * p
const win = (p: number, a: number, b: number) => (p <= a ? 0 : p >= b ? 1 : (p - a) / (b - a))
const px = (v: number) => `${v.toFixed(2)}px`

/** One shadow of a box, as `getComputedStyle` gives it. */
export interface Shadow { color: string; x: number; y: number; blur: number; spread: number; inset: boolean }

/** What a card's frames need of the page, read once when its motion starts or is taken over. */
export interface CardFrame {
  /** Its offset parent's left and top on the page when read; the tray's drift since moves it. */
  pl: number
  pt: number
  /** The row's bottom edge, in the offset parent. */
  bottom: number
  /** The card's box for the whole motion: its left edge in the offset parent, its size. */
  left: number
  W: number
  H: number
  /** The cover's corner radius and shadows at their own size. */
  radius: number
  shadows: readonly Shadow[] | null
  /** How the title is laid out for the motion: as the open heading (an open) or at the small title's size on one line (a close). */
  title: 'heading' | 'small' | null
  /** A close of a heading that wraps: its later lines are the open face's own heading's (`laterLines`). */
  later: boolean
  /** A closing title too long for its small card is cut with dots as soon as only the small title shows, as it is at rest (a wide page's). */
  dots?: boolean
  color: string
  dpr: number
  /** The scale its open face is drawn at once open (1 unless given): less than 1 beside a phone's open card. *ends* and the open size carry it already. */
  k?: number
}

/** One frame of a card. */
export interface CardDraw {
  /** Its box: the left edge on the page, the width and the height, standing on the row's bottom. */
  l: number
  w: number
  h: number
  /** The offset parent's left edge on the page this frame. */
  pl: number
  /** What the row's ends cut off its left and its right. */
  cutL: number
  cutR: number
  /** How open the box is (0 small, 1 open) and the open face's scale. */
  v: number
  s: number
  /** The open face's and the small face's opacity. */
  content: number
  face: number
  opening: boolean
  /** A small card's width and the open card's. */
  w0: number
  W: number
}

/** Shadows split at their top-level commas (a colour's own commas stay in it). */
function splitShadows(v: string): string[] {
  const out: string[] = []
  let depth = 0, from = 0
  for (let i = 0; i < v.length; i++) {
    const c = v[i]
    if (c === '(') depth++
    else if (c === ')') depth--
    else if (c === ',' && depth === 0) { out.push(v.slice(from, i)); from = i + 1 }
  }
  out.push(v.slice(from))
  return out.map(s => s.trim()).filter(Boolean)
}

/** A computed `box-shadow`, or null when it has none or cannot be read. */
export function parseShadows(v: string): Shadow[] | null {
  if (!v || v === 'none') return null
  const out: Shadow[] = []
  for (const part of splitShadows(v)) {
    const toks = part.match(/[a-z-]+\((?:[^()]|\([^()]*\))*\)|\S+/gi) ?? []
    const nums: number[] = [], color: string[] = []
    let inset = false
    for (const t of toks) {
      if (t === 'inset') inset = true
      else if (/^-?(?:\d+\.?\d*|\.\d+)(?:px)?$/.test(t)) nums.push(parseFloat(t))
      else color.push(t)
    }
    if (nums.length < 2) return null
    out.push({ color: color.join(' ') || 'transparent', x: nums[0], y: nums[1], blur: nums[2] ?? 0, spread: nums[3] ?? 0, inset })
  }
  return out.length ? out : null
}

/** *sh* written for a box scaled *sx* by *sy*, so it is drawn at its own size; its blurred (drop) shadows drawn at *k* of their size. */
export function correctShadows(sh: readonly Shadow[], sx: number, sy: number, k = 1): string {
  const m = Math.sqrt(sx * sy) || 1
  return sh.map(s => { const q = s.blur > 0 && !s.inset ? k : 1
    return `${s.inset ? 'inset ' : ''}${s.color} ${px((s.x * q) / sx)} ${px((s.y * q) / sy)} ${px((s.blur * q) / m)} ${px((s.spread * q) / m)}` }).join(', ')
}

/** How far a box's drop shadows reach above and below it, and the widest blur among them. */
export function shadowReach(sh: readonly Shadow[] | null): { up: number; down: number; blur: number } {
  let up = 0, down = 0, blur = 0
  for (const s of sh ?? []) {
    if (s.inset) continue
    up = Math.max(up, s.blur + s.spread - s.y)
    down = Math.max(down, s.blur + s.spread + s.y)
    if (s.blur > 0) blur = Math.max(blur, s.blur + s.spread)
  }
  return { up, down, blur }
}

/**
 * How much of a card's drop shadow is drawn while the row's end cuts *cut* px off it: none while
 * the cut is wider than the shadow's blur, all of it once the card is out of the cut, so the cut
 * never shows a shadow's hard edge.
 */
export function shadowShare(cut: number, blur: number): number {
  return cut > 0.5 ? clamp(1 - cut / Math.max(blur, 1), 0, 1) : 1
}

/** What the motion needs of the page for *p*, whose box is drawn at *l*, *w* by *h* now and opens *W* by *H*. */
export function readCard(p: CardParts, o: { opening: boolean; l: number; w: number; h: number; W: number; H: number; k?: number; dots?: boolean; ends: [TitleBox, TitleBox] | null }): CardFrame {
  const P = ((p.card.offsetParent as HTMLElement | null) ?? p.tray).getBoundingClientRect()
  const bottom = p.slot.getBoundingClientRect().bottom - P.top
  const cs = p.cover ? getComputedStyle(p.cover) : null
  const later = !o.opening && !!o.ends && o.ends[1].lines >= 2
  return {
    pl: P.left, pt: P.top, bottom, left: o.l - P.left, W: Math.max(o.W, o.w), H: Math.max(o.H, o.h),
    radius: parseFloat(cs?.borderTopLeftRadius ?? '') || 0,
    shadows: parseShadows(cs?.boxShadow ?? ''),
    title: o.ends ? (o.opening ? 'heading' : 'small') : null,
    later,
    color: later && p.title ? getComputedStyle(p.title).color : '',
    dpr: window.devicePixelRatio || 1,
    k: o.k,
    dots: o.dots,
  }
}

/** The card laid out once for its motion (`CardFrame`): its box, and each part at the size it is drawn from. */
export function liftCard(p: CardParts, f: CardFrame, opening: boolean, w0: number, ends: [TitleBox, TitleBox] | null): void {
  Object.assign(p.card.style, {
    position: 'absolute', left: px(f.left), top: px(f.bottom - f.H), width: px(f.W), height: px(f.H),
    zIndex: opening ? '3' : '2', transform: '', transformOrigin: '', opacity: '', clipPath: '',
    // Its box is larger than what it draws: only its faces take taps, so a card beside it stays in reach.
    pointerEvents: 'none',
  })
  if (p.cover) p.cover.style.transformOrigin = '0 0'
  if (p.small) {
    Object.assign(p.small.style, { width: `${w0}px`, right: 'auto', height: `${SMALL_H}px`, bottom: 'auto' })
    // A closing card's small face opens it again; an opening one's takes no taps (`TrayCard`).
    if (!opening) p.small.style.pointerEvents = 'auto'
  }
  if (p.large) Object.assign(p.large.style, { top: '0px', bottom: 'auto', transformOrigin: '0 0' })
  if (p.rider) Object.assign(p.rider.style, { left: '0px', top: '0px', width: `${RIDER.openSize}px`, height: `${RIDER.openSize}px`, transformOrigin: '0 0' })
  const k = f.k ?? 1
  laterLines(p, f.later && ends ? ends[1].lh / k : null, f.color)
  if (!p.title || !ends || !f.title) return
  const [a, b] = ends
  Object.assign(p.title.style, {
    left: '0px', top: '0px', opacity: '1', transformOrigin: '0 0', textOverflow: 'clip', clipPath: '', maskImage: '',
    ...(f.title === 'heading'
      ? { width: px(b.w / k), fontSize: `${b.fs / k}px`, lineHeight: `${b.lh / k}px`, whiteSpace: b.lines >= 2 ? 'normal' : 'nowrap' }
      : { width: 'max-content', fontSize: `${a.fs}px`, lineHeight: `${a.lh}px`, whiteSpace: 'nowrap' }),
  })
  p.title.style.setProperty('--title-lh', `${b.lh / k}px`)
}

/** One frame of *p* inside the box it was given for the motion. */
export function drawCard(p: CardParts, f: CardFrame, d: CardDraw, ends: [TitleBox, TitleBox] | null): void {
  drawIn(p, f, d, ends, f.W, f.H, d.l - d.pl - f.left)
}

/** The last frame of *p* as its own layout: its box the drawn one, nothing scaled to it. */
export function settleCard(p: CardParts, f: CardFrame, d: CardDraw, ends: [TitleBox, TitleBox] | null): void {
  Object.assign(p.card.style, { left: px(d.l - d.pl), top: px(f.bottom - d.h), width: px(d.w), height: px(d.h), pointerEvents: '' })
  drawIn(p, f, d, ends, d.w, d.h, 0)
}

/** The frame *d* in a box *BW* by *BH* moved *ax* sideways; the drawn box shares its bottom-left corner. */
function drawIn(p: CardParts, f: CardFrame, d: CardDraw, ends: [TitleBox, TitleBox] | null, BW: number, BH: number, ax: number): void {
  const { w, h, v, s } = d
  const oy = BH - h, sx = w / BW, sy = h / BH, ko = f.k ?? 1, radius = f.radius * lerp(1, ko, v)
  const own = Math.abs(sx - 1) < 1e-5 && Math.abs(sy - 1) < 1e-5
  p.card.style.transform = Math.abs(ax) > 0.005 ? `translateX(${ax.toFixed(2)}px)` : ''
  // The row's ends trim what passes them, as they trim any small card. Above and below, the trim
  // reaches as far as the shadow does, so it cuts the shadow only at the row's end, where the
  // shadow is drawn smaller the more the card is cut (`shadowShare`).
  const reach = shadowReach(f.shadows), k = shadowShare(Math.max(d.cutL, d.cutR), reach.blur)
  p.card.style.clipPath = d.cutL > 0.5 || d.cutR > 0.5 ? `inset(${px(oy - Math.max(20, reach.up))} ${px(BW - w + d.cutR)} ${px(-Math.max(20, reach.down))} ${px(d.cutL)})` : ''
  if (p.cover) {
    if (own) Object.assign(p.cover.style, { transform: '', borderRadius: '', boxShadow: f.shadows && k < 1 ? correctShadows(f.shadows, 1, 1, k) : '' })
    else {
      p.cover.style.transform = `translate(0px, ${px(oy)}) scale(${sx.toFixed(5)}, ${sy.toFixed(5)})`
      if (radius > 0) p.cover.style.borderRadius = `${px(radius / sx)} / ${px(radius / sy)}`
      if (f.shadows) p.cover.style.boxShadow = correctShadows(f.shadows, sx, sy, k)
    }
  }
  if (p.layer) p.layer.style.clipPath = own ? '' : `inset(${px(oy)} ${px(BW - w)} 0px 0px round ${ko === 1 ? f.radius : radius.toFixed(2)}px)`
  if (p.asked?.dataset.lit) Object.assign(p.asked.style, own ? { top: '', right: '', borderRadius: '' } : { top: px(oy), right: px(BW - w), borderRadius: px(radius) })
  if (p.small) {
    p.small.style.opacity = d.face.toFixed(3)
    p.small.style.transform = oy > 0.005 ? `translate(0px, ${px(oy)})` : ''
  }
  if (p.large) {
    // The content hangs from the box's top-left corner, so its heading stays in view; the heading
    // moves inside the box from the small title's place to its open place on the box's own progress.
    const [tx, ty] = ends ? [ends[0].l + (ends[1].l - ends[0].l) * v - ends[1].l * s, ends[0].t + (ends[1].t - ends[0].t) * v - ends[1].t * s] : [0, 0]
    p.large.style.opacity = d.content.toFixed(3)
    p.large.style.transform = `translate(${px(tx)}, ${px(ty + oy)}) scale(${(s * ko).toFixed(4)})`
  }
  if (p.rider) {
    const size = lerp(RIDER.size, RIDER.openSize * ko, v)
    p.rider.style.transform = `translate(${px(lerp(RIDER.left, RIDER.openLeft * ko, v))}, ${px(lerp(RIDER.top, RIDER.openTop * ko, v) + oy)}) scale(${(size / RIDER.openSize).toFixed(4)})`
  }
  if (p.title && ends && f.title) drawTitle(p.title, f, d, ends, oy)
}

/** *v* from *base* on the page moved onto whole device pixels, as an offset from *base*. */
const snap = (base: number, v: number, dpr: number) => Math.round((base + v) * dpr) / dpr - base

/**
 * The card's one title this frame: on the open face's heading as that heading is drawn, at the
 * size `titleSize` gives. Opening, it is laid out as the heading is and shows its whole first line
 * from its first frame, cut where the box leaves it no room; closing, it is laid out at the small
 * title's size on one line and shows the heading's first line while the content shows, then only
 * what the small title holds, so its last frame draws its letters where the small title does.
 */
function drawTitle(el: HTMLElement, f: CardFrame, d: CardDraw, ends: [TitleBox, TitleBox], oy: number): void {
  const [a, b] = ends
  const show = sm(d.content / 0.3)
  const F = titleSize(d.opening, a.fs, b.fs * d.s, show)
  const kf = clamp((F - a.fs) / Math.max(b.fs - a.fs, 0.01), 0, 1)
  // While it moves it stands on whole device pixels, so nothing is drawn again when the motion ends.
  const gx = snap(d.l, lerp(a.l, b.l, d.v), f.dpr)
  const gy = snap(f.pt + f.bottom - d.h, lerp(a.t, b.t, d.v), f.dpr)
  const heading = f.title === 'heading', k = f.k ?? 1
  const sc = F / (heading ? b.fs / k : a.fs)
  el.style.transform = `translate(${px(gx)}, ${px(gy + oy)}) scale(${sc.toFixed(4)})`
  if (heading) {
    // The room the box leaves it past its left edge: up to the small card's right padding at
    // rest, the heading's (drawn at the box's scale) open. It is never drawn smaller to fit.
    const restPad = Math.max(0, d.w0 - a.l - a.w)
    const padR = restPad + (Math.max(0, d.W - b.l - b.w) * d.s - restPad) * d.v
    const room = Math.max(0, d.w - padR - gx), full = (b.w / k) * sc
    el.style.clipPath = room < full - 0.01 ? `inset(-4px ${px((full - room) / sc)} -4px 0px)` : ''
    if (b.lines < 2) return
    // A heading that wraps brings its later lines in, whole, over the last part of the open.
    const o = win(kf, TITLE_WRAP, 1), lines = o * o * (3 - 2 * o)
    el.style.setProperty('--title-rest', `${(lines * 100).toFixed(1)}%`)
    el.style.maskImage = lines >= 0.999 ? '' : 'var(--decision-title-fade)'
    return
  }
  if (f.dots && show === 0 && kf < TITLE_SEAM) {
    // Only what the small title holds shows from here on: it is laid out as that once, and its dots come in while it moves.
    if (el.style.textOverflow !== 'ellipsis') Object.assign(el.style, { width: px(a.w), textOverflow: 'ellipsis', clipPath: '' })
    return
  }
  const base = kf < TITLE_SEAM ? (a.w * F) / a.fs : movingTitleWidth(a, b, F, kf)
  const line = (b.first * F) / b.fs + 4
  const shown = base + Math.max(0, line - base) * show
  el.style.clipPath = `inset(-4px calc(100% - ${px(shown / sc)}) -4px 0px)`
}

/**
 * The title's drawn size this frame, from the heading's size at the box's scale (*drawn*) and how
 * much of the content shows (*show*). An opening card's title starts at the small title's size
 * (*small*) and only grows: until the heading is drawn larger it stays at that size. A closing
 * card's is the heading's while the content shows and never smaller than a small title's once
 * the content has gone.
 */
export function titleSize(opening: boolean, small: number, drawn: number, show: number): number {
  if (opening) return Math.max(small, drawn)
  return drawn + (Math.max(small, drawn) - drawn) * (1 - show)
}
