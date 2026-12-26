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
import { FRONT_W, GAP, OPEN_MAX_H, OPEN_MAX_VH, OPEN_TOP_ROOM, OPEN_W, PHONE_GAP_SHARE, PHONE_OPEN_SHARE, RIDER, SMALL_W, TRAY_CAP, TRAY_PAD, TRAY_SIDE } from './constants'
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
  /** Which side of its area the tray rests at (`trayPlace`): 0 left, 0.5 centre (when not given), 1 right. */
  align?: number
  /** The top of the page's main content and the window's height. */
  mainTop: number
  viewH: number
  /** The open face's own height, when there is one. */
  faceH: number
  /** Whether that face shows all its evidence, and where the chat's title row and pinned prompt end over the page. */
  all?: boolean
  titleBottom?: number | null
  /** Whether the page is a phone's (`NARROW_MAX`), and the window's width. */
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
  /** The open card's width and height, the most a card that opens may take, and the most one
   *  showing all its evidence may: up to the chat's title. */
  W: number
  H: number
  room: number
  roomAll: number
  /** The pinned tray's offset bounds, from the place it rests at, inside the area. */
  pinLo: number
  pinHi: number
  /** How far past the row's end, at most, the open card reaches where the page leaves the tray little room. */
  past: number
  /** Whether the tray is already as wide as it may be. */
  full: boolean
  /** On a phone, the open card's left edge: centred on the screen. */
  phoneLeft: number
}

/** The area round *tray*: the element every size here is derived from. */
export function trayArea(tray: HTMLElement): HTMLElement | null {
  return tray.closest<HTMLElement>('[data-testid=decision-tray-area]')
}

/** The page as the geometry needs it, read once. */
export function readPage(tray: HTMLElement, narrow: boolean, face?: HTMLElement | null): PageRead {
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
    align: Number(tray.dataset.align ?? 0.5),
    mainTop: main?.getBoundingClientRect().top ?? 0,
    viewH: window.innerHeight,
    faceH: face?.offsetHeight ?? 0,
    all: face?.dataset.all === '',
    titleBottom: overlayBottom(),
    narrow,
    viewW: window.innerWidth,
  }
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
  // Showing all its evidence it takes the air above too: only the avatar on its top edge stands under the title.
  // A pinned prompt opened out over the page leaves less, folded or not.
  const topAll = Math.max(page.mainTop, page.titleBottom ?? 0) + OPEN_TOP_ROOM - RIDER.openTop
  const clear = page.trayBottom - TRAY_PAD.bottom - topAll
  const room = Math.max(160, Math.min(OPEN_MAX_H, page.viewH * OPEN_MAX_VH, page.trayBottom - TRAY_PAD.bottom - top, clear))
  const roomAll = Math.max(room, clear)
  // The tray's place with no pin, and the offsets that keep it inside the area.
  const natural = page.trayLeft - page.pin
  return {
    trayMax,
    most,
    W,
    H: Math.min(page.faceH, page.all ? roomAll : room),
    room,
    roomAll,
    pinLo: page.areaLeft + TRAY_SIDE - natural,
    pinHi: page.areaRight - TRAY_SIDE - page.trayWidth - natural,
    // The row has what the count (`FRONT_W`) and the end controls (48 with their gaps) leave, less the part of a card it does not start.
    past: Math.max(0, Math.ceil(W - (most - FRONT_W - 48 - SMALL_W - GAP))),
    full: page.trayWidth >= trayMax - 1,
    phoneLeft: (page.viewW - W) / 2,
  }
}

/** A phone's row while a card is open, for a screen *viewW* wide. */
export interface PhoneRow {
  /** The open card's width, the gap between any two cards of the row, and how much of each
   *  neighbour shows at the screen's sides. */
  card: number
  gap: number
  peek: number
}

/**
 * The gap is taken to whole pixels and the edge is the rest of the side, so both edges stay
 * equal: the row scrolls in whole pixels, and a fractional gap moved the cards that show when a
 * card out of view was withdrawn. At 390: 335.4, 11, 16.3; at 360: 309.6, 11, 14.2.
 */
export function phoneRow(viewW: number): PhoneRow {
  const side = (viewW * (1 - PHONE_OPEN_SHARE)) / 2
  const gap = Math.round(side * PHONE_GAP_SHARE)
  return { card: viewW * PHONE_OPEN_SHARE, gap, peek: side - gap }
}

/** A pin offset kept inside the area's bounds; 0 when the area cannot hold the tray off centre. */
export function pinOffset(offset: number, g: Pick<OpenGeometry, 'pinLo' | 'pinHi'>): number {
  return g.pinHi >= g.pinLo ? Math.max(g.pinLo, Math.min(g.pinHi, offset)) : 0
}

/** The scroll a closing card goes back to, inside the row's scroll range now. */
export function restScroll(back: number, max: number): number {
  return Math.max(0, Math.min(Math.max(0, max), back))
}

/** How far open a card stands, 0 at rest and 1 open, from its slot's width now. */
export function openness(slotW: number, w0: number, W: number): number {
  return W - w0 > 0.5 ? Math.min(1, Math.max(0, (slotW - w0) / (W - w0))) : 1
}
