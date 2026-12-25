/** The Graph tab's tuning: sizes, timings and budgets (MemoryGraphTab). */
import { PAGE_ROWS } from './nodeCache'
import type { Size } from './graphView'

/** Smallest canvas height; otherwise it fills the window below its toolbar. */
export const MIN_CANVAS = 420
/** Smallest canvas height on a screen too short to show MIN_CANVAS at once. */
export const SHORT_CANVAS = 240
/** The least the canvas is tall where `inView` px of the page show at once: on a short
 *  screen the whole canvas fits in view, so the count at its top and the controls at its
 *  bottom show together. An unknown height (0) is MIN_CANVAS. */
export const canvasFloor = (inView: number) => inView > 0 ? Math.min(MIN_CANVAS, Math.max(SHORT_CANVAS, inView - 32)) : MIN_CANVAS
export const SEARCH_DEBOUNCE_MS = 300
/** Past this many nodes on screen, labels name topics rather than memories. */
export const DENSE_LABELS = 300
/** A topic name stays through a settle while its topic is at least this wide on screen (CSS px). */
export const KEEP_TOPIC_PX = 24
/** Rank added to a name already shown, so a settle keeps it before it adds others. */
export const KEEP_RANK = 1e6
/** Place replacement labels this long after the view stops moving. */
export const SETTLE_MS = 120
/** Tiles that arrive within this long of each other join the drawing together. */
export const SWAP_MS = 250
/** A re-read store moves its marks to their new places over this long. */
export const MORPH_MS = 900
/** A motion whose end cosmos.gl has not reported this long after its own length is ended by the tab. */
export const MOTION_GRACE_MS = 250
/** Which change of the shown set wins while one waits for a motion. */
export const REFRESH_RANK = { camera: 0, tiles: 1, reset: 2 } as const
/** Longest the last picture is kept while a re-read's tiles come in. */
export const HOLD_MAX_MS = 15_000
/** Tile reads from the picture in flight at once. */
export const FETCH_LANES = 4
/** A view of at most this many memories reads their titles, links and records:
 *  one full page, and about where single memories get names (DENSE_LABELS). */
export const DETAIL_ROWS = PAGE_ROWS
/** The share of the view's size around it whose titles are read with it. */
export const DETAIL_MARGIN = 0.5
/** The controls' corner (bottom-3 right-3, the select switch and Fit above a vertical
 *  +/− group; on a touch screen the same two groups side by side, 8 px in and 8 px
 *  apart, each two 40 px buttons and a border: 172 x 42 px), kept clear of labels so none
 *  is drawn under a button. */
export const CONTROLS_BOX = (size: Size, touch = false) => { const width = touch ? 186 : 60, height = touch ? 56 : 160; return { x: size.width - width, y: size.height - height, width, height } }
/** The "Drag to select an area" line's corner, kept clear of labels while the select switch is on: bottom-3 left-3,
 *  or on a touch screen right above the controls' row (8 px over it, right-aligned with it, the canvas's width less 16 px). */
export const SELECT_HINT_BOX = (size: Size, touch = false) => touch
  ? { x: Math.max(0, size.width - 300), y: size.height - 100, width: Math.min(size.width, 300), height: 100 - CONTROLS_BOX(size, true).height }
  : { x: 0, y: size.height - 44, width: 200, height: 44 }
/** Zoom step of the + and − buttons and keys. */
export const ZOOM_STEP = 1.6
/** The wide screen's panel width, as the Memories tab's (MemoryDetailSlide). Kept here, not in
 *  MemoryGraphDetail, so the Knowledge graph reads it without importing the memory detail's modules. */
export const PANEL_PX = 360
/** On-screen link length (CSS px) where a link starts to fade, and where it is a trace. */
export const LINK_NEAR_PX = 60
export const LINK_FAR_PX = 220
/** What cosmos.gl keeps of a link longer on screen than LINK_FAR_PX. */
export const LINK_TRACE = 0.6
/** cosmos.gl's default `spaceSize`; its transform is centred on half of it. */
export const COSMOS_SPACE = 4096
/** Longest the tab shows a box as being counted. The server waits at most
 *  `SELECT_WAIT_SECS` (10 s) for the due catch-up pass and then counts; past this
 *  the tab stops waiting and shows the count it has (none for a new box). An answer
 *  that still lands afterwards is taken. */
export const SELECT_GIVE_UP_MS = 20_000
