/**
 * Which windows load as a frame without the dashboard's chrome: the pop-out
 * windows (`/popout/...`) and the desktop agent's panel window. An embedded
 * pane (`/embed/...`) is framed too, by the page that hosts it. Every check of
 * "is this window a frame" reads these, so a new frame is named once.
 */

/** The path of the desktop agent's panel window (the desktop app's panel owner loads it). */
export const DESKTOP_AGENT_PANEL_PATH = '/desktop-agent'

/** Whether *path* is the desktop agent's panel: one chat, no dashboard chrome or chords. */
export function isDesktopAgentPanelPath(path: string): boolean {
  return path === DESKTOP_AGENT_PANEL_PATH
}

/** Whether a window that loaded *path* is a pop-out style frame. */
export function isFramedWindowPath(path: string): boolean {
  return path.startsWith('/popout/') || isDesktopAgentPanelPath(path)
}

/** Whether *path* is a frame or an embedded pane: a window with its own session
 *  model, whose router sends any route outside it back into it. */
export function isFramedOrEmbeddedPath(path: string): boolean {
  return isFramedWindowPath(path) || path.startsWith('/embed/')
}
