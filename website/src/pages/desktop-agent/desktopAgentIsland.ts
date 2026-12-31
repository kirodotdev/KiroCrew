/**
 * What the desktop agent's island shows, apart from how it is drawn: the
 * ghost's mood and the run's state word. Pure, so the page and its tests read
 * the same rulings.
 */
import type { IslandEnding } from './useIslandView'

/** The panel's state as the ghost shows it. */
export type GhostMood = 'idle' | 'listening' | 'speaking' | 'working' | 'paused' | 'stopped' | 'done' | 'waiting'

/** The `GHOST_POSE_URLS` index (0-based: index 0 is pose-1) each mood shows:
 *  upright at rest (pose-2), attentive while listening (pose-6), holding a
 *  small ring while it reads a reply aloud (pose-1), leaning in at work
 *  (pose-5), still while paused (pose-4), arms out once stopped (pose-7), arms
 *  wide when done (pose-3), and one arm curled, waving, while a card waits on
 *  the person (pose-8). */
export const GHOST_POSE: Readonly<Record<GhostMood, number>> = {
  idle: 1,
  listening: 5,
  speaking: 0,
  working: 4,
  paused: 3,
  stopped: 6,
  done: 2,
  waiting: 7,
}

/** The ghost's mood for the status line's catalog key (`panelStatusKey`). A
 *  live panel with no status yet (a send waiting on `ask`) is at work. */
export function ghostMood(statusKey: string | null, live: boolean): GhostMood {
  switch (statusKey) {
    case 'desktopAgent.panel.status_listening': return 'listening'
    case 'desktopAgent.panel.status_speaking': return 'speaking'
    case 'desktopAgent.panel.status_paused': return 'paused'
    case 'desktopAgent.panel.status_stopping':
    case 'desktopAgent.panel.status_stopped': return 'stopped'
    case 'pages.chat.elicitationCard.sending':
    case 'desktopAgent.panel.status_working':
    case 'desktopAgent.panel.status_working_in': return 'working'
    case 'desktopAgent.panel.status_done': return 'done'
    default: return live ? 'working' : 'idle'
  }
}

/** The ghost's mood once a run has ended: the done pose for a run that was
 *  done, the waving one for a step left to the person, the stopped pose for one stopped or not done; *mood* until then. */
export function markMood(mood: GhostMood, ending: IslandEnding | null): GhostMood {
  if (ending === 'done') return 'done'
  if (ending === 'needs-you') return 'waiting'
  if (ending) return 'stopped'
  return mood
}

/** The catalog key of the mark chip's state word: what a live run is doing
 *  ("Working", "Paused", "Stopping"), or how it ended. */
export function markWordKey(mood: GhostMood, live: boolean, ending: IslandEnding | null): string {
  if (live) {
    if (mood === 'paused') return 'desktopAgent.panel.status_paused'
    if (mood === 'stopped') return 'desktopAgent.panel.status_stopping'
    return 'desktopAgent.panel.status_working'
  }
  if (ending === 'needs-you') return 'pages.chatSidebar.needsMeCard.needs_you'
  if (ending === 'not-done') return 'desktopAgent.panel.step_not_done'
  if (ending === 'stopped') return 'desktopAgent.panel.status_stopped'
  return 'desktopAgent.panel.status_done'
}
