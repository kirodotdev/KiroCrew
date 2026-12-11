/**
 * How a Work board (a board in the `diagram` mode) draws its pieces, where it differs
 * from the other boards: squarer corners, text badges, eyebrows in spaced capitals,
 * and heavier or dotted lines. Every other board keeps its own look. Pure.
 */

import { createContext, useContext, type CSSProperties } from 'react'
import { FRAME_HEAD, SWATCH_STYLE, type Connector, type Shape } from './canvasModel'
import type { LineLook } from './connectorGeometry'

/** Corner radii, in canvas units. */
export interface Corners { rect: number; section: number; sticky: number }
/** The other boards' corners. */
export const ROUND: Corners = { rect: 8, section: 14, sticky: 4 }
/** A Work board's corners: nearly square. */
export const SQUARER: Corners = { rect: 4, section: 6, sticky: 2 }

export const isWorkBoard = (mode?: string) => mode === 'diagram'
export const cornersFor = (mode?: string): Corners => (isWorkBoard(mode) ? SQUARER : ROUND)

/** Where a frame draws its title and subtitle inside its top, and the band they take. */
export type FrameHead = { x: number; title: number; titleSize: number; subtitle: number; subtitleSize: number; band: number; bandWithSubtitle: number }
/** A Work board's frame heads: 32 on the board itself, 24 inside another frame.
 *  canvas_work.py fits frames to the same bands. */
export const WORK_HEAD: FrameHead = { x: 24, title: 16, titleSize: 32, subtitle: 60, subtitleSize: 15, band: 72, bandWithSubtitle: 96 }
export const WORK_HEAD_NESTED: FrameHead = { x: 24, title: 16, titleSize: 24, subtitle: 50, subtitleSize: 13, band: 56, bandWithSubtitle: 80 }

/** A frame's head on its board. A part a figure drew inside itself keeps the small one. */
export function frameHeadFor(work: boolean, s: Pick<Shape, 'smallTitle'>, nested: boolean): FrameHead {
  if (!work || s.smallTitle) return FRAME_HEAD
  return nested ? WORK_HEAD_NESTED : WORK_HEAD
}

/** What the shapes inside a board need to know of it: its corners, and whether it is a Work board. */
export interface BoardLook { corners: Corners; work: boolean }
export const boardLookFor = (mode?: string): BoardLook => ({ corners: cornersFor(mode), work: isWorkBoard(mode) })
export const BoardLookContext = createContext<BoardLook>({ corners: ROUND, work: false })
export const useBoardLook = () => useContext(BoardLookContext)

/** How much heavier than the board's stroke a weighted line is drawn. */
const WEIGHT: Record<NonNullable<Connector['weight']>, number> = { medium: 2, thick: 10 / 3 }

/** A line's stroke width on its board. */
export const strokeOf = (c: Pick<Connector, 'weight'>, look: LineLook) => look.stroke * (c.weight ? WEIGHT[c.weight] : 1)

/** A line's dash pattern: dots for a dotted line, dashes for a dashed one, else none. */
export function dashOf(c: Pick<Connector, 'dashed' | 'dotted' | 'weight'>, look: LineLook): string | undefined {
  const w = strokeOf(c, look)
  if (c.dotted) return `0 ${w * 2.5}`
  return c.dashed ? `${w * 3} ${w * 2.5}` : undefined
}

/** Whether a badge is a step marker: a short number on a round plate. */
const isMarker = (s: Pick<Shape, 'text'>) => /^\d{1,2}$/.test(s.text.trim())

/** A badge's plate on its text box: the colour's deep tone, white text, hugging the text. */
export function badgeBox(s: Pick<Shape, 'badge' | 'text'>, corners: Corners): CSSProperties {
  if (!s.badge) return {}
  return {
    background: SWATCH_STYLE[s.badge].stroke,
    borderRadius: isMarker(s) ? '50%' : corners.rect,
    alignItems: 'center',
    justifyContent: 'center',
  }
}

/** A text's own type on a Work board: a badge's white centred text, an eyebrow's capitals. */
export function workText(s: Pick<Shape, 'badge' | 'caps'>): CSSProperties {
  return {
    ...(s.badge ? { color: '#FFFFFF', textAlign: 'center' as const } : {}),
    ...(s.caps ? { textTransform: 'uppercase' as const, letterSpacing: '0.08em' } : {}),
  }
}

/** Whether frame *f* sits wholly inside another frame of *shapes*. */
const insideAnother = (f: Shape, shapes: Shape[]) =>
  shapes.some(o => o !== f && o.kind === 'section' && f.x >= o.x && f.y >= o.y && f.x + f.w <= o.x + o.w && f.y + f.h <= o.y + o.h)

/** A Work frame's title band, as a box: as wide as its title, the whole width with a subtitle. */
export function titleBand(f: Shape, shapes: Shape[]): { x0: number; y0: number; x1: number; y1: number } | null {
  if (!f.titleInside || (!f.text && !f.subtitle)) return null
  const head = frameHeadFor(true, f, insideAnother(f, shapes))
  const band = f.subtitle ? head.bandWithSubtitle : head.band
  const w = f.subtitle ? f.w : Math.min(f.w, head.x * 2 + f.text.length * head.titleSize * 0.62)
  return { x0: f.x, y0: f.y, x1: f.x + w, y1: f.y + band }
}
