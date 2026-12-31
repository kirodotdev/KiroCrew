// Desktop tab rail width for SidePanelLayout (Settings, Capabilities, ...).
// Pure and React-free, so tests can import it without the layout.
import { loadColumnWidth } from '../lib/columnWidth'

export const NAV_WIDTH_KEY = 'kc:side-panel:nav-width'

/** The rail's former fixed width, so first load has no layout jump. */
export const DEFAULT_NAV_WIDTH = 200
/** Not below the old fixed width: the tab labels (German "Benachrichtigungen"
 *  among them) were laid out for it and do not wrap mid-word. */
export const MIN_NAV_WIDTH = 200
export const MAX_NAV_WIDTH = 280
/** Room for pane columns such as Prompts' 240px list beside its editor. */
export const NAV_PANE_MIN_WIDTH = 500

export function loadNavWidth(): number {
  return loadColumnWidth(NAV_WIDTH_KEY, MIN_NAV_WIDTH, MAX_NAV_WIDTH, DEFAULT_NAV_WIDTH)
}
