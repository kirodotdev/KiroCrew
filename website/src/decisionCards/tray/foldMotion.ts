/**
 * The tray folding to its pill and back (the approved mock's `minimize` and `expand`, `T3.min`).
 *
 * The tray's box takes its new size at once; what is drawn moves instead: its plate (the tray's
 * background) goes from the old box to the new one, standing on the box's bottom edge, from where
 * the old one stood to where the new one stands (both centred, unless the dock rests at a side), and the face it now shows (the row of cards, or the pill's faces and count) fades in
 * inside that plate: unfolding, the row is drawn at the plate's width over the tray's and centred
 * in its height, so it grows out of the pill; folding, the pill's face is drawn at its own size,
 * centred in the shrinking plate. The face it showed before goes the same way, drawn the other way
 * round (the row shrinking with the plate, the pill at its own size), and fades out over the first
 * part of the fold while the new one already fades in, so no frame shows an empty plate and no face
 * goes in one frame. Nothing is drawn outside the plate.
 *
 * The plate follows the room the tray takes under the page (`dockReserve`'s fold, the same
 * duration and curve), frame by frame: its top is the room's top, so the tray never covers the
 * composer above it and no empty room shows under a plate that already shrank.
 */
export interface Size { w: number; h: number }

/**
 * Where the new face starts to fade in, as a share of the fold's time: unfolding, then folding.
 * Before the old face has gone (`FOLD_FACE_OUT`), so the two overlap and the plate is never empty.
 */
export const FOLD_FACE_IN: Readonly<Record<'expand' | 'minimize', number>> = { expand: 0.15, minimize: 0.2 }
/** The old face has faded out by this share of the fold's time. */
export const FOLD_FACE_OUT = 0.4

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const lerp = (a: number, b: number, p: number) => a + (b - a) * p

export interface FoldDraw {
  /** The plate's box in the tray's box. */
  plate: { left: number; top: number; width: number; height: number }
  /** The new face's transform (origin at its top-left corner) and opacity. */
  face: FaceDraw
  /** The old face's (the box it folds from is its size), going. */
  out: FaceDraw
}

export interface FaceDraw { x: number; y: number; scale: number; opacity: number }
export type Plate = FoldDraw['plate']

/**
 * Where a face of *size* stands in *plate*: the row (*big*) drawn at the plate's size, the pill at
 * its own; centred, never larger than the plate.
 */
export function faceIn(plate: Plate, size: Size, big: boolean): Omit<FaceDraw, 'opacity'> {
  const { left, top, width, height } = plate
  const fit = Math.min(width / Math.max(size.w, 1), height / Math.max(size.h, 1))
  const scale = big ? fit : Math.min(1, fit)
  return { x: left + (width - size.w * scale) / 2, y: top + (height - size.h * scale) / 2, scale }
}

/** The old face's opacity at time share *u*: from 1 to none by `FOLD_FACE_OUT`. */
export const foldOutOpacity = (u: number): number => 1 - clamp(u / FOLD_FACE_OUT, 0, 1)

/**
 * The background of an open card the row folds away with (`foldGhosts`): it stays whole while its
 * words go, so the words are never read over the page under the card, then goes over the rest of the fold.
 */
export const foldCoverOpacity = (u: number): number => 1 - clamp((u - FOLD_FACE_OUT) / (1 - FOLD_FACE_OUT), 0, 1)

/**
 * The fold at progress *p* (the room's, 0 to 1) and time share *u*, from the box *from* to the
 * tray's box *to* (its size now); *expand* when it unfolds out of the pill. *dx* is where the old
 * box's left edge stood from the new one's: centred on it when not given.
 */
export function foldAt(from: Size, to: Size, p: number, u: number, expand: boolean, dx: number = (to.w - from.w) / 2): FoldDraw {
  const q = clamp(p, 0, 1)
  const width = lerp(from.w, to.w, q), height = lerp(from.h, to.h, q)
  const plate = { left: lerp(dx, 0, q), top: to.h - height, width, height }
  // Unfolding, the row is drawn at the plate's width and the pill it leaves at its own size;
  // folding, the other way round. Either way centred in the plate and never larger than it.
  const start = expand ? FOLD_FACE_IN.expand : FOLD_FACE_IN.minimize
  const opacity = clamp((u - start) / (1 - start), 0, 1)
  return {
    plate,
    face: { ...faceIn(plate, to, expand), opacity },
    out: { ...faceIn(plate, from, !expand), opacity: foldOutOpacity(u) },
  }
}

/** Draw a face at *d* (its transform about its top-left corner, and its opacity). */
export function drawFace(face: HTMLElement, d: FaceDraw): void {
  Object.assign(face.style, {
    transformOrigin: '0 0', opacity: d.opacity.toFixed(3),
    transform: `translate(${d.x.toFixed(2)}px, ${d.y.toFixed(2)}px) scale(${d.scale.toFixed(4)})`,
  })
}

/** Draw the fold on the tray's *plate* and new *face* (the old one is drawn by its owner, `foldGhosts`). */
export function drawFold(plate: HTMLElement, face: HTMLElement | null, d: FoldDraw): void {
  Object.assign(plate.style, {
    inset: 'auto', left: `${d.plate.left.toFixed(2)}px`, top: `${d.plate.top.toFixed(2)}px`,
    width: `${d.plate.width.toFixed(2)}px`, height: `${d.plate.height.toFixed(2)}px`,
  })
  if (face) drawFace(face, d.face)
}

/** The fold has ended: the plate and the face are the tray's own again. */
export function clearFold(plate: HTMLElement | null, face: HTMLElement | null): void {
  if (plate) for (const k of ['inset', 'left', 'top', 'width', 'height'] as const) plate.style[k] = ''
  if (face) for (const k of ['transformOrigin', 'opacity', 'transform'] as const) face.style[k] = ''
}
