/**
 * Which windows load as a frame without the dashboard's chrome: the pop-out
 * windows (`/popout/...`), the desktop agent's panel window and its permission
 * guide. An embedded pane (`/embed/...`) is framed too, by the page that hosts
 * it. Every check of "is this window a frame" reads these, so a new frame is
 * named once.
 */

/** The path of the desktop agent's panel window (the desktop app's panel owner loads it). */
export const DESKTOP_AGENT_PANEL_PATH = '/desktop-agent'

/** The path of the permission guide's window (`electron/runtime/permission-guide/`). */
export const PERMISSION_GUIDE_PATH = '/desktop-agent/guide'

/** Whether *path* is one of the desktop agent's own windows, its panel or its
 *  permission guide: no dashboard chrome or chords, and the theme the main
 *  window picks. */
export function isDesktopAgentWindowPath(path: string): boolean {
  return path === DESKTOP_AGENT_PANEL_PATH || path === PERMISSION_GUIDE_PATH
}

/** Whether a window that loaded *path* is a pop-out style frame. */
export function isFramedWindowPath(path: string): boolean {
  return path.startsWith('/popout/') || isDesktopAgentWindowPath(path)
}

/** Whether *path* is a frame or an embedded pane: a window with its own session
 *  model, whose router sends any route outside it back into it. */
export function isFramedOrEmbeddedPath(path: string): boolean {
  return isFramedWindowPath(path) || path.startsWith('/embed/')
}
