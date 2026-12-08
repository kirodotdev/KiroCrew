import { Maximize2, Minus, Plus, SquareDashed } from 'lucide-react'
import { IconButton, IconButtonGroup } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { ZOOM_STEP } from './graphTabConfig'

/** A thumb's target: 44 px a button, filling its group; the glyph keeps its size. */
export const THUMB = 'inline-flex h-11 w-11 items-center justify-center rounded-md p-0'

/**
 * The graph's controls at its bottom right: the select switch, fit, zoom in and
 * out. The switch makes a drag (a mouse, or one finger) draw a selection box where
 * it would pan; it is drawn pressed while it is on, and the tab turns it off when a
 * box has selected something, on Escape, or on a second press. Its colours change
 * with no transition (and so does the canvas's border, in the tab), so the switch
 * reads off in the frame the drag ends.
 * With a mouse: the switch and fit in one group above a vertical +/− group, at
 * their usual size. On a touch screen the four are one column of 44 px targets that
 * touch each other (switch, fit, zoom in, zoom out), so no point between two buttons
 * is not a button, and nothing outside the group's border takes a touch.
 * `CONTROLS_BOX` is the room each takes.
 */
export function GraphViewControls({ select, touch = false, onFit, onZoom }: {
  /** The select switch. */
  select: { on: boolean; toggle: () => void; describedBy?: string }
  /** A touch screen: thumb-sized targets in one column. */
  touch?: boolean
  onFit: () => void
  /** Zoom by this factor (above 1 zooms out). */
  onZoom: (factor: number) => void
}) {
  const thumb = touch ? THUMB : undefined
  const on = 'bg-accent text-accent-fg hover:bg-accent-hover hover:text-accent-fg'
  const toggle = <IconButton aria-label={i18nT('pages.overview.memoryGraphTab.select_area')} aria-pressed={select.on} aria-describedby={select.describedBy} onClick={select.toggle}
    className={[thumb, 'transition-none', select.on ? on : ''].filter(Boolean).join(' ')}><SquareDashed size={16} aria-hidden="true" /></IconButton>
  const fit = <IconButton aria-label={i18nT('pages.overview.memoryGraphTab.fit_view')} aria-keyshortcuts="0" onClick={onFit} className={thumb}><Maximize2 size={16} aria-hidden="true" /></IconButton>
  const zoomIn = <IconButton aria-label={i18nT('components.canvas.zoom_in')} aria-keyshortcuts="+" onClick={() => onZoom(1 / ZOOM_STEP)} className={thumb}><Plus size={16} aria-hidden="true" /></IconButton>
  const zoomOut = <IconButton aria-label={i18nT('components.canvas.zoom_out')} aria-keyshortcuts="-" onClick={() => onZoom(ZOOM_STEP)} className={thumb}><Minus size={16} aria-hidden="true" /></IconButton>
  if (touch) return <IconButtonGroup className="absolute bottom-3 right-3 flex flex-col gap-0 p-0">
    {toggle}{fit}{zoomIn}{zoomOut}
  </IconButtonGroup>
  return <div className="absolute bottom-3 right-3 flex flex-col items-center gap-2">
    <IconButtonGroup className="flex-col">{toggle}{fit}</IconButtonGroup>
    <IconButtonGroup className="flex-col">{zoomIn}{zoomOut}</IconButtonGroup>
  </div>
}
