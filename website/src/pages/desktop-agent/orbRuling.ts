/**
 * What the desktop agent's orb shows, apart from how it is drawn: the ring
 * around the ghost, the slot beside it, and the face the menu bar item takes.
 * One ruling for all three, so the panel, its slot and the menu bar never
 * disagree. Pure, so the page and its tests read the same rulings.
 *
 * - The ring has its own shape for each state (`OrbRing`), so no state rests
 *   on color alone; the words or a control on the face say the same.
 * - The slot is column B of every face: the outcome glyph (`OrbSlot`), where
 *   no stop stands. The stops are `faceRuling`'s.
 * - The menu bar face (`TrayFace`) shows an ending the person has not seen
 *   yet, a done one as a check and a not done one as a triangle. One that left
 *   a step to the person has no art of its own there, and its face stays. A live run,
 *   a card, a voice failure, listening and reading aloud have none: the panel
 *   stays on screen for each, and macOS's own microphone indicator shows the
 *   listening.
 */
import type { IslandEnding } from './useIslandView'

/** The ring around the ghost. `none` is the face's edge alone. */
export type OrbRing =
  | 'none'
  | 'listening'
  | 'hearing'
  | 'speaking'
  | 'sending'
  | 'working'
  | 'paused'
  | 'stopping'
  | 'stopped'
  | 'done'
  | 'notdone'
  | 'error'
  | 'attention'

/** The glyph column B shows, or none. */
export type OrbSlot =
  | 'none'
  | 'done'
  | 'needs-you'
  | 'notdone'
  | 'stopped'
  | 'voice-failed'
  | 'listening-stopped'

/** The menu bar item's face: the app's closed list, which the panel reports
 *  with its state (`useDesktopAgentPanel`). */
export type TrayFace = DesktopAgentTrayFace

/** The panel's state as the orb reads it. */
export interface OrbState {
  /** A run is live: a send on its way, or a run that runs or is paused. */
  live: boolean
  /** The live span is a send still on its way. */
  sending: boolean
  /** The live run is paused. */
  paused: boolean
  /** A Stop is on its way to the live run. */
  stopping: boolean
  /** An approval or question card waits on the person. */
  card: boolean
  /** The panel listens: a hands-free session or a capture. */
  listening: boolean
  /** Speech is coming in now. */
  hearing: boolean
  /** A reply is read aloud. */
  speaking: boolean
  /** How the run on screen ended, or null. */
  ending: IslandEnding | null
  /** An ending the person has not seen yet (`useIslandView`'s `unread`), on
   *  screen or gone, or null. */
  unread: IslandEnding | null
  /** The voice failed: the capture's error shows. Only the next capture ends
   *  it (`useVoiceInput`: its own error at `start`, a failed recording the
   *  inbox kept once that capture runs); the panel offers no dismissal. */
  voiceFailed: boolean
  /** The hands-free session closed by itself. */
  listeningStopped: boolean
}

const ENDING_RING: Readonly<Record<IslandEnding, OrbRing>> = { done: 'done', stopped: 'stopped', 'needs-you': 'attention', 'not-done': 'notdone' }
const ENDING_SLOT: Readonly<Record<IslandEnding, OrbSlot>> = { done: 'done', stopped: 'stopped', 'needs-you': 'needs-you', 'not-done': 'notdone' }

/** The ring for *s*: a waiting card first, then a live run, an ending, a
 *  voice failure, and the listening. */
export function orbRing(s: OrbState): OrbRing {
  if (s.card) return 'attention'
  if (s.live) {
    if (s.stopping) return 'stopping'
    if (s.paused) return 'paused'
    return s.sending ? 'sending' : 'working'
  }
  if (s.ending) return ENDING_RING[s.ending]
  if (s.voiceFailed) return 'error'
  if (s.listening) {
    if (s.speaking) return 'speaking'
    return s.hearing ? 'hearing' : 'listening'
  }
  return 'none'
}

/** Column B's glyph for *s*: an ending's, the voice's state, or none: a live
 *  run and a listening face hold a stop there (`faceRuling`). Voice off and a blocked microphone hold nothing: the notes line under the
 *  face says each, with its own icon. */
export function orbSlot(s: OrbState): OrbSlot {
  if (s.live) return 'none'
  if (s.ending) return ENDING_SLOT[s.ending]
  if (s.voiceFailed) return 'voice-failed'
  if (s.listening) return 'none'
  if (s.listeningStopped) return 'listening-stopped'
  return 'none'
}

/** The menu bar item's face for *s*. A done or not done ending shows only
 *  while it is unread: the triangle means only an unread ending that did not
 *  finish. A live run, a card, a stopped ending, a voice failure, listening
 *  and reading aloud show none: the panel is on screen for each. A card
 *  counts after the run too: its own face shows the card alone, so an ending
 *  that came before it or with it is still unread. */
export function trayFace(s: OrbState): TrayFace {
  if (s.live || s.card) return 'rest'
  if (s.unread === 'done') return 'done'
  if (s.unread === 'not-done') return 'notdone'
  return 'rest'
}
