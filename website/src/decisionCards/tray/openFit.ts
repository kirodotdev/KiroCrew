/**
 * The open card's geometry, derived in one place from the tray's area
 * (`[data-testid=decision-tray-area]`): how wide the tray may be, the open card's width and
 * height, the room above the row, the bounds the tray may be pinned within, whether the tray
 * is already as wide as it may be, and the scroll a closing card goes back to. `readPage` is
 * the only reader of the area, the tray, the page and the window for these; `openGeometry`
 * turns what it read into every size. The tray (`DecisionTray`) and the motions
 * (`trayMotion`) read their sizes from these two, never from the page themselves. The slot
 * takes the open width, and the visible title is set on the heading as it wraps at that
 * width (`settleTitle`).
 */
import { FRONT_W, GAP, OPEN_ANSWERS_H, OPEN_LOW_H, OPEN_LOW_VH, OPEN_MAX_H, OPEN_TALL_H, OPEN_TALL_VH, OPEN_TOP_ROOM, OPEN_W, PEEK_SCALE, PHONE_GAP_SHARE, PHONE_OPEN_SHARE, RIDER, SMALL_W, TRAY_CAP, TRAY_PAD, TRAY_SIDE } from './constants'
import { overlayBottom } from '../../pages/chat/browserLiveClearance'

/** What the page shows now, as `readPage` reads it. */
export interface PageRead {
  /** The area's box (its padding included) and its inner width. */
  areaLeft: number
  areaRight: number
  areaInner: number
  /** The tray's box as drawn (its pin included) and the pin it carries. */
  trayLeft: number
  trayWidth: number
  trayBottom: number
  pin: number
  /** The top of the page's main content and the window's height. */
  mainTop: number
  viewH: number
  /** The open face's own height, when there is one. */
  faceH: number
  /** Where the chat's title row and pinned prompt end over the page. */
  titleBottom?: number | null
  /** Where the tray's line about another card's refused answer ends, while it shows. */
  noticeBottom?: number
  /** Whether the open cards take the page's whole width (`OPEN_ROW_MAX`), and the window's width. */
  narrow: boolean
  viewW: number
}

/** What an open card took when it opened. */
export interface Opened {
  W: number
  narrow: boolean
}

export interface OpenGeometry {
  /** The widest the tray may be, and the widest card it holds. */
  trayMax: number
  most: number
  /** The open card's width and height, and the most height it may take. */
  W: number
  H: number
  room: number
  /** The pinned tray's offset bounds, from the place it rests at, inside the area. */
  pinLo: number
  pinHi: number
  /** How far past the row's end, at most, the open card reaches where the page leaves the tray little room. */
  past: number
  /** Whether the tray is already as wide as it may be. */
  full: boolean
  /** On a phone, the open card's left edge with it in the middle of the screen; `phoneCentre` says where it rests. */
  phoneLeft: number
}

/** The area round *tray*: the element every size here is derived from. */
export function trayArea(tray: HTMLElement): HTMLElement | null {
  return tray.closest<HTMLElement>('[data-testid=decision-tray-area]')
}

/** The page as the geometry needs it, read once. *notice* is the tray's own box of lines under the top bar. */
export function readPage(tray: HTMLElement, narrow: boolean, face?: HTMLElement | null, notice?: HTMLElement | null): PageRead {
  const area = trayArea(tray)?.getBoundingClientRect(), T = tray.getBoundingClientRect()
  const main = document.getElementById('main-content')
  return {
    areaLeft: area?.left ?? T.left,
    areaRight: area?.right ?? T.right,
    areaInner: (area?.width ?? T.width + 2 * TRAY_SIDE) - 2 * TRAY_SIDE,
    trayLeft: T.left,
    trayWidth: T.width,
    trayBottom: T.bottom,
    pin: Number(tray.dataset.pin || 0),
    mainTop: main?.getBoundingClientRect().top ?? 0,
    viewH: window.innerHeight,
    faceH: face?.offsetHeight ?? 0,
    titleBottom: overlayBottom(),
    noticeBottom: notice?.getBoundingClientRect().bottom,
    narrow,
    viewW: window.innerWidth,
  }
}

/** How much of a window *viewH* high an open card may take. */
export function openShare(viewH: number): number {
  const tall = Math.min(1, Math.max(0, (viewH - OPEN_LOW_H) / (OPEN_TALL_H - OPEN_LOW_H)))
  return OPEN_LOW_VH + (OPEN_TALL_VH - OPEN_LOW_VH) * tall
}

/**
 * Every size of the open card for the page now. *opened* is what the card took when it
 * opened (null when it opens now). A card that opens now gets `PHONE_OPEN_SHARE` of the
 * screen on a phone, centred, so the cards beside it show at the sides (`phoneRow`), and
 * `OPEN_W` within the tray otherwise. An open card keeps its width, no wider than the
 * tray can hold; across the phone breakpoint it takes the width a card that opens now gets. It is
 * as tall as its content up to the room above the row.
 */
export function openGeometry(page: PageRead, opened: Opened | null): OpenGeometry {
  const trayMax = Math.min(TRAY_CAP, page.areaInner)
  const most = trayMax - TRAY_PAD.left - TRAY_PAD.right
  // The width a card that opens now gets; across the phone breakpoint an open card takes it too.
  const inner = page.trayWidth - TRAY_PAD.left - TRAY_PAD.right
  const now = page.narrow ? phoneRow(page.viewW).card : Math.min(OPEN_W, inner)
  const W = page.narrow ? now : !opened || opened.narrow !== page.narrow ? Math.min(now, most) : Math.min(opened.W, most)
  const top = page.mainTop + OPEN_TOP_ROOM + RIDER.openSize
  // A pinned prompt opened out over the page leaves less: the avatar on the card's top edge stands under it.
  const clear = page.trayBottom - TRAY_PAD.bottom - (Math.max(page.mainTop, page.titleBottom ?? 0) + OPEN_TOP_ROOM - RIDER.openTop)
  const share = page.viewH * openShare(page.viewH)
  // A window so short that this share of it hides the answers: the card takes what they need, up to the window's top.
  const short = share < OPEN_ANSWERS_H ? Math.min(OPEN_ANSWERS_H, page.trayBottom - TRAY_PAD.bottom - OPEN_TOP_ROOM + RIDER.openTop) : 0
  const room = Math.max(160, short, Math.min(OPEN_MAX_H, share, page.trayBottom - TRAY_PAD.bottom - top, clear))
  // The line about a refused answer stands over the card, so the card stays under it in a short window too.
  const fits = page.noticeBottom === undefined ? room : Math.max(160, Math.min(room, page.trayBottom - TRAY_PAD.bottom - (page.noticeBottom + OPEN_TOP_ROOM - RIDER.openTop)))
  // The tray's place with no pin, and the offsets that keep it inside the area.
  const natural = page.trayLeft - page.pin
  return {
    trayMax,
    most,
    W,
    H: Math.min(page.faceH, fits),
    room: fits,
    pinLo: page.areaLeft + TRAY_SIDE - natural,
    pinHi: page.areaRight - TRAY_SIDE - page.trayWidth - natural,
    // The row has what the count (`FRONT_W`) and the end controls (48 with their gaps) leave, less the part of a card it does not start.
    past: Math.max(0, Math.ceil(W - (most - FRONT_W - 48 - SMALL_W - GAP))),
    full: page.trayWidth >= trayMax - 1,
    phoneLeft: (page.viewW - W) / 2,
  }
}

/**
 * The box of the line about a refused answer in a window *viewH* high. What it has no room for scrolls, so an open
 * card keeps some 260 px, which a long question and its answers need. A phone on its side has too little under the
 * top bar: there it stands over the bar, and wide.
 */
export function refusedBox(viewH: number): { top: number; width: number; maxHeight: number } {
  return viewH < 480 ? { top: 8, width: 560, maxHeight: Math.max(48, viewH - 326) } : { top: 52, width: 320, maxHeight: viewH - 390 }
}

/** A phone's row while a card is open, for a screen *viewW* wide. */
export interface PhoneRow {
  /** The open card's width, the gap between any two cards of the row, and how much of each
   *  neighbour shows at the screen's sides. */
  card: number
  gap: number
  peek: number
  /** How many cards on each side of the open one are drawn. */
  reach: number
}

/**
 * The gap is taken to whole pixels and the edge is the rest of the side, so both edges stay
 * equal: the row scrolls in whole pixels, and a fractional gap moved the cards that show when a
 * card out of view was withdrawn. At 390: 335.4, 11, 16.3; at 360: 309.6, 11, 14.2.
 */
export function phoneRow(viewW: number): PhoneRow {
  const share = viewW * PHONE_OPEN_SHARE, card = Math.min(share, OPEN_W), side = (viewW - card) / 2
  // From the share itself, not from what the card leaves: at 360 that is a hair under the half pixel this rounds up.
  const gap = share > OPEN_W ? GAP : Math.round((viewW * (1 - PHONE_OPEN_SHARE)) / 2 * PHONE_GAP_SHARE)
  // How many of the cards on one side show: the second one too where the open card and its neighbour leave room at the row's end.
  const reach = 2 * gap + card + card * PEEK_SCALE + GAP < viewW ? 2 : 1
  return { card, gap, peek: side - gap, reach }
}

/** From the screen's side to an open card *W* wide that rests at it: its own margin where it is a share of the screen. */
export function phoneSide(viewW: number, W = phoneRow(viewW).card): number {
  return W < OPEN_W ? (viewW - W) / 2 : Math.min(GAP, (viewW - W) / 2)
}

/**
 * Where the open card's centre rests: card *i* of *n*, the open one *W* wide. In the middle of the
 * screen, or, where two cards fit whole, with the next one beside it. A card at an end of the row
 * stands at that side, so no part of the screen is empty while a card is cut at the other. A row
 * that fits whole stands in the middle.
 */
export function phoneCentre(viewW: number, W: number, i: number, n: number): number {
  const { gap } = phoneRow(viewW), side = phoneSide(viewW, W)
  const step = W * PEEK_SCALE + gap, left = i * step + W / 2, right = (n - 1 - i) * step + W / 2
  // The parts of a pixel two cards may be over: half a pixel at each side is not seen.
  const room = viewW - 2 * side + 1
  if (left + right <= room) return (viewW + left - right) / 2
  return Math.min(side + left, Math.max(viewW - side - right, (viewW - (W + step <= room ? step : 0)) / 2))
}

/** A pin offset kept inside the area's bounds; 0 when the area cannot hold the tray off centre. */
export function pinOffset(offset: number, g: Pick<OpenGeometry, 'pinLo' | 'pinHi'>): number {
  return g.pinHi >= g.pinLo ? Math.max(g.pinLo, Math.min(g.pinHi, offset)) : 0
}
