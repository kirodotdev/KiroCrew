import { LocateFixed, Minus, Plus, SquareDashed } from 'lucide-react'
import { IconButton, IconButtonGroup } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { ZOOM_STEP } from './graphTabConfig'

/** A thumb's target: 44 px a button, filling its group; the glyph keeps its size. */
export const THUMB = 'inline-flex h-11 w-11 items-center justify-center rounded-md p-0'
/** A touch screen's graph control: 40 px square, touching its neighbour in its group. */
export const ROW_BUTTON = 'inline-flex h-10 w-10 items-center justify-center rounded-md p-0'
/** A disabled button's look (IconButton's own `disabled:` classes), kept focusable. */
const OFF = 'opacity-30 cursor-not-allowed hover:bg-transparent hover:text-muted active:scale-100'

/**
 * The graph's controls at its bottom right: the select switch, fit (a crosshair: the
 * four corners and arrows are full screen's, in the title row), zoom in and out. The switch makes a drag (a mouse, or one finger) draw a selection box where
 * it would pan; it is drawn pressed while it is on, and the tab turns it off when a
 * box has selected something, on Escape, or on a second press. Its colours change
 * with no transition (and so does the canvas's border, in the tab), so the switch
 * reads off in the frame the drag ends.
 * With a mouse: the switch and fit in one group above a vertical +/− group, at
 * their usual size. On a touch screen the same two groups sit side by side in one row,
 * 8 px in from the lower right and 8 px apart: [switch, fit] and [zoom out, zoom in],
 * each a 40 px target touching its neighbour, so no point between two buttons of a
 * group is not a button.
 * `CONTROLS_BOX` is the room each takes.
 * At the fit view zoom out is drawn disabled and does nothing: the graph zooms out no
 * further. It stays focusable (aria-disabled, not disabled), so a keyboard press that
 * reaches the end keeps its place.
 */
export function GraphViewControls({ select, touch = false, onFit, onZoom, outOff = false }: {
  /** The select switch; a graph with nothing to select by box (the Knowledge graph) has none. */
  select?: { on: boolean; toggle: () => void; describedBy?: string }
  /** A touch screen: 40 px targets, the two groups in one row. */
  touch?: boolean
  onFit: () => void
  /** Zoom by this factor (above 1 zooms out). */
  onZoom: (factor: number) => void
  /** At the fit view: zoom out is disabled. */
  outOff?: boolean
}) {
  const thumb = touch ? ROW_BUTTON : undefined
  const glyph = touch ? 18 : 16
  const on = 'bg-accent text-accent-fg hover:bg-accent-hover hover:text-accent-fg'
  const toggle = select && <IconButton aria-label={i18nT('pages.overview.memoryGraphTab.select_area')} aria-pressed={select.on} aria-describedby={select.describedBy} onClick={select.toggle}
    className={[thumb, 'transition-none', select.on ? on : ''].filter(Boolean).join(' ')}><SquareDashed size={glyph} aria-hidden="true" /></IconButton>
  const fit = <IconButton aria-label={i18nT('pages.overview.memoryGraphTab.fit_view')} aria-keyshortcuts="0" onClick={onFit} className={thumb}><LocateFixed size={glyph} aria-hidden="true" /></IconButton>
  const zoomIn = <IconButton aria-label={i18nT('components.canvas.zoom_in')} aria-keyshortcuts="+" onClick={() => onZoom(1 / ZOOM_STEP)} className={thumb}><Plus size={glyph} aria-hidden="true" /></IconButton>
  const zoomOut = <IconButton aria-label={i18nT('components.canvas.zoom_out')} aria-keyshortcuts="-" aria-disabled={outOff || undefined} onClick={() => { if (!outOff) onZoom(ZOOM_STEP) }}
    className={[thumb, outOff ? OFF : ''].filter(Boolean).join(' ')}><Minus size={glyph} aria-hidden="true" /></IconButton>
  if (touch) return <div className="absolute bottom-2 right-2 flex flex-row gap-2">
    <IconButtonGroup className="flex-row gap-0 p-0">{toggle}{fit}</IconButtonGroup>
    <IconButtonGroup className="flex-row gap-0 p-0">{zoomOut}{zoomIn}</IconButtonGroup>
  </div>
  return <div className="absolute bottom-3 right-3 flex flex-col items-center gap-2">
    <IconButtonGroup className="flex-col">{toggle}{fit}</IconButtonGroup>
    <IconButtonGroup className="flex-col">{zoomIn}{zoomOut}</IconButtonGroup>
  </div>
}
