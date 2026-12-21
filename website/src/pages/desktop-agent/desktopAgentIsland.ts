/**
 * What the desktop agent's island shows, apart from how it is drawn: the
 * ghost's mood and the words on the run's one row. Pure, so the page and its
 * tests read the same rulings.
 */
import { stepLabel, type DesktopAgentStep } from './desktopAgentSteps'
import type { IslandEnding } from './useIslandView'

/** The panel's state as the ghost shows it. */
export type GhostMood = 'idle' | 'listening' | 'working' | 'paused' | 'stopped' | 'done'

/** The `GHOST_POSE_URLS` index each mood shows: upright at rest, attentive
 *  while listening, leaning in at work, still while paused, arms out once
 *  stopped, arms wide when done. */
export const GHOST_POSE: Readonly<Record<GhostMood, number>> = {
  idle: 1,
  listening: 5,
  working: 4,
  paused: 3,
  stopped: 6,
  done: 2,
}

/** The ghost's mood for the status line's catalog key (`panelStatusKey`). A
 *  live panel with no status yet (a send waiting on `ask`) is at work. */
export function ghostMood(statusKey: string | null, live: boolean): GhostMood {
  switch (statusKey) {
    case 'desktopAgent.panel.status_listening':
    case 'desktopAgent.panel.status_speaking': return 'listening'
    case 'desktopAgent.panel.status_paused': return 'paused'
    case 'desktopAgent.panel.status_stopping':
    case 'desktopAgent.panel.status_stopped': return 'stopped'
    case 'desktopAgent.panel.status_working':
    case 'desktopAgent.panel.status_working_in': return 'working'
    case 'desktopAgent.panel.status_done': return 'done'
    default: return live ? 'working' : 'idle'
  }
}

/** What the run's row says: the step running now, or the status words while
 *  no step runs (before the first, between two, while a card waits), the run
 *  is paused, or a Stop is on its way. `step`: the words are a step's, which a
 *  screen reader hears as each one lands. */
export function runRowText(status: string, mood: GhostMood, steps: readonly DesktopAgentStep[]): { text: string; step: boolean } {
  const last = steps.at(-1)
  if (!last || last.done || mood === 'paused' || mood === 'stopped') return { text: status, step: false }
  return { text: stepLabel(last), step: true }
}

/** The ghost's mood once a run has ended: the done pose for a run that was
 *  done, the stopped pose for one stopped or not done; *mood* until then. */
export function markMood(mood: GhostMood, ending: IslandEnding | null): GhostMood {
  if (ending === 'done') return 'done'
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
  if (ending === 'not-done') return 'desktopAgent.panel.step_not_done'
  if (ending === 'stopped') return 'desktopAgent.panel.status_stopped'
  return 'desktopAgent.panel.status_done'
}
