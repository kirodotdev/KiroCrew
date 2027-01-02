/**
 * What the desktop agent's icon shows, apart from how it is drawn: the ring
 * around the ghost, the glyph of an ending on the pill beside it, and the face the
 * menu bar item takes. One ruling for all three, so they never
 * disagree. Pure, so the page and its tests read the same rulings.
 *
 * - The ring has its own shape for each state (`OrbRing`), so no state rests
 *   on color alone; the words or a control on the face say the same.
 * - The slot is the start of the pill's first row: the outcome glyph (`OrbSlot`),
 *   where no stop stands.
 * - The icon's mark (`IconMark`) says what waits, how a run ended or what is
 *   wrong while nobody attends to the panel, each by a shape of its own. The
 *   one of a run that waits for the person stays on the open panel too.
 * - The menu bar face (`TrayFace`) shows a card that waits as a bell, a
 *   microphone that is on, and an ending the person has not seen yet, a done
 *   one as a check, a not done one as a triangle and one that left a step to
 *   the person as the bell.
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
  | 'waiting'
  | 'stopping'
  | 'stopped'
  | 'done'
  | 'notdone'
  | 'error'
  | 'attention'

/** The glyph the slot shows, or none. */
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

/** The small mark on the icon, or none: each a shape of its own. */
export type IconMark = 'none' | 'needs' | 'paused' | 'waiting' | 'done' | 'stopped' | 'notdone' | 'warning' | 'mic' | 'speaking' | 'draft'

/** What the icon's mark needs besides the orb's state. */
export interface IconNotes {
  /** Something went wrong, or a permission is missing: the words are on the face. */
  warning: boolean
  /** The field keeps words. */
  draft: boolean
}

/** The panel's state as the orb reads it. */
export interface OrbState {
  /** A run is live: a send on its way, or a run that runs or is paused. */
  live: boolean
  /** The live span is a send still on its way. */
  sending: boolean
  /** The live run is paused: only Resume ends that. */
  paused: boolean
  /** The live run waits while the person uses its app, and goes on by itself. */
  waiting: boolean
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
const ENDING_MARK: Readonly<Record<IslandEnding, IconMark>> = { done: 'done', stopped: 'stopped', 'needs-you': 'needs', 'not-done': 'notdone' }
const ENDING_TRAY: Readonly<Record<IslandEnding, TrayFace>> = { done: 'done', stopped: 'rest', 'needs-you': 'needs', 'not-done': 'notdone' }

/** The ring for *s*: a waiting card first, then a live run, an ending, a
 *  voice failure, and the listening. */
export function orbRing(s: OrbState): OrbRing {
  if (s.card) return 'attention'
  if (s.live) {
    if (s.stopping) return 'stopping'
    if (s.paused) return 'paused'
    if (s.waiting) return 'waiting'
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

/** The slot's glyph for *s*: an ending's, the voice's state, or none: a live
 *  run and a listening face hold a stop there. Voice off and a blocked microphone
 *  hold nothing: the notes line under the row says each, with its own icon. */
export function orbSlot(s: OrbState): OrbSlot {
  if (s.live) return 'none'
  if (s.ending) return ENDING_SLOT[s.ending]
  if (s.voiceFailed) return 'voice-failed'
  if (s.listening) return 'none'
  if (s.listeningStopped) return 'listening-stopped'
  return 'none'
}

/** The icon's mark for *s*, the first that applies: what waits on the person,
 *  a microphone that is on, a pause, a run that waits by itself, how the run ended,
 *  what is wrong, and a draft kept. */
export function iconMark(s: OrbState, { warning, draft }: IconNotes): IconMark {
  if (s.card) return 'needs'
  if (s.listening) return s.speaking ? 'speaking' : 'mic'
  if (s.live && !s.stopping && (s.paused || s.waiting)) return s.paused ? 'paused' : 'waiting'
  if (s.ending) return ENDING_MARK[s.ending]
  if (warning) return 'warning'
  if (s.speaking) return 'speaking'
  return draft && !s.live ? 'draft' : 'none'
}

/** The menu bar item's face for *s*: what waits on the person first, then the
 *  microphone, whose words the panel does not show by itself. A done or not
 *  done ending shows only while it is unread: the triangle means only an
 *  unread ending that did not finish. A live run, a stopped ending, a voice
 *  failure and reading aloud show none: the icon says each. A card counts
 *  after the run too: its own face shows the card alone, so an ending that
 *  came before it or with it is still unread. */
export function trayFace(s: OrbState): TrayFace {
  if (s.card) return 'needs'
  if (s.listening) return 'mic'
  if (s.live) return 'rest'
  return s.unread ? ENDING_TRAY[s.unread] : 'rest'
}
