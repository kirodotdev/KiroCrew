/**
 * What each face of the desktop agent's panel says and which buttons its rows
 * hold, from the panel's state alone. One ruling for every face, so no face
 * has an order of its own and nothing on screen is lost as the panel changes
 * from one to the next. Pure, so the faces and their tests read the same one.
 *
 * What a run's row says, the first that applies: a Stop on its way, a pause,
 * the person's words on their way, the newest step as it lands, the step a
 * hover reveals, the state word, or how the run ended. Kept words are not in
 * that order: they have a row of their own under all the others, on every
 * face but the orb at rest, so they are read in full for the 8 s they are
 * kept and take nothing's place.
 *
 * What always holds, whatever the face:
 * - A live run has its Stop, which says its word in every row, above all
 *   beside the voice's stop, which leaves the run going (`StopButton`).
 * - A microphone that is on, or a reply being read aloud, has a stop of its
 *   own (`voice-stop`: Stop reading while a reply is read, then Stop
 *   listening), never the run's.
 * - Kept words have their row, with Not sent and their Send (`KeptRow`).
 * - A row holds two buttons at most. The orb counts where it is one. Three
 *   stay only where the panel had three before: a paused run's row and the
 *   opened run's head row while it is live.
 * - A face that stays until the person acts, with nothing live on it, has the
 *   button that hides the panel (`hide`), at the end of its first row in a
 *   group of its own. With it no row holds more than three: New leaves the
 *   request's row while the field holds words, whose Send is there then, and
 *   is back with the empty field. The faces: the orb at rest, the request's row,
 *   and a run that did not get done. A live run's place for it is Stop's,
 *   words that go by themselves once written down keep the panel as a run does, and
 *   a card waits for its answer.
 *
 * The voice's stop joins the run's own row while there is room for it, and
 * the ghost is then no button: a press on the face opens the run. With a
 * pause or an ending it takes a row under it.
 */
import type { DesktopAgentPanel } from './useDesktopAgentPanel'

/** The faces, as they are drawn: the orb at rest, the request's row, a run's
 *  one row, the opened run, and a card the run waits on. */
export type FaceName = 'orb' | 'pill' | 'mark' | 'opened' | 'card'

/** A button a face has or has not by its state. What always comes with a line
 *  (a failed voice's two actions, the input switch where no stop of the voice
 *  has its place) is the row's own. */
export type FaceButton = 'orb' | 'stop' | 'resume' | 'pause' | 'voice-stop' | 'send' | 'new'

/** What a row says in its words' place. */
export type FaceLine =
  | 'none' | 'stopping' | 'paused' | 'sending' | 'caption' | 'step' | 'status' | 'ending'
  | 'speaking' | 'heard' | 'failed' | 'field'

export interface FaceRow {
  line: FaceLine
  /** In the order they stand. */
  buttons: readonly FaceButton[]
  /** The microphone's level bars. */
  bars: boolean
}

/** The rows of a face: the run's, the voice's under it and the request's, and
 *  whether the words kept have theirs. *hide*: the button that hides the
 *  panel. */
export interface FaceRuling { run: FaceRow | null; voice: FaceRow | null; field: FaceRow | null; kept: boolean; hide: boolean }

export interface FaceState {
  face: FaceName
  live: boolean
  /** The live run runs: past a send still on its way, and not paused. */
  running: boolean
  /** The live run is paused. */
  paused: boolean
  /** A Stop is on its way to the live run. */
  stopping: boolean
  /** The person's words are on their way. */
  sending: boolean
  /** The current run's newest step has just landed (`IslandViewState.caption`). */
  caption: boolean
  /** A hover or a Tab reveals the working face. */
  revealed: boolean
  /** Reduced motion: the ring holds still, so the state shows as a word. */
  still: boolean
  /** A run that is over left steps or a reply: New leaves them. */
  over: boolean
  /** The run on this face is over and waits for the person (`endingStays`). */
  notDone: boolean
  /** Words a capture heard go by themselves once they are written down. */
  sendsHeard: boolean
  /** The microphone is on: a hands-free session or one capture. */
  listening: boolean
  /** A reply is being read aloud. */
  speaking: boolean
  /** Words the session heard and did not send are kept. */
  kept: boolean
  /** The voice failed with nothing typed. */
  failed: boolean
  /** The field holds words. */
  words: boolean
}

const row = (line: FaceLine, buttons: readonly (FaceButton | false)[], bars = false): FaceRow => ({ line, buttons: buttons.filter(b => b !== false), bars })

/** What the run's row says. */
function runLine(s: FaceState): FaceLine {
  if (!s.live) return 'ending'
  if (s.stopping) return 'stopping'
  if (s.paused) return 'paused'
  if (s.sending) return 'sending'
  if (s.caption) return 'caption'
  if (s.revealed) return 'step'
  return s.still ? 'status' : 'none'
}

/** The voice's own row: its stop, then the level bars. A paused run's shows
 *  no bars, which would stand by Resume's triangle. */
function voiceRow(s: FaceState): FaceRow | null {
  if (!s.listening && !s.speaking) return null
  return row(s.speaking ? 'speaking' : 'none', ['voice-stop'], s.listening && !s.speaking && !s.paused)
}

/** The request's row: on the typing, listening and failed faces, and at the
 *  foot of the opened run (*foot*). */
function fieldRow(s: FaceState, foot: boolean): FaceRow {
  const on = s.listening || s.speaking
  if (!foot) {
    if (s.listening) return row(s.speaking ? 'speaking' : 'heard', ['voice-stop', 'orb'], !s.speaking && !s.words)
    // A reply read aloud keeps its stop: the failure is the line under the row.
    if (s.failed && !s.speaking) return row('failed', [])
  }
  return row('field', [s.words ? 'send' : !foot && s.over && 'new', on && 'voice-stop'])
}

export function faceRuling(s: FaceState): FaceRuling {
  const { kept } = s
  switch (s.face) {
    case 'orb':
      return { run: row('none', ['orb']), voice: null, field: null, kept: false, hide: true }
    case 'pill':
      return { run: null, voice: null, field: fieldRow(s, false), kept, hide: !s.live && !s.sendsHeard }
    case 'mark': {
      const paused = s.live && s.paused && !s.stopping
      const voice = voiceRow(s)
      if (s.live && voice && !paused) {
        // The voice's stop stands in the run's row, and the words on their
        // way take the bars' room. A hover reveals nothing there.
        return { run: row(runLine({ ...s, revealed: false }), ['stop', 'voice-stop'], voice.bars && !s.sending), voice: null, field: null, kept, hide: false }
      }
      return { run: row(runLine(s), [s.live && 'stop', paused && 'resume', 'orb']), voice, field: null, kept, hide: !s.live && !s.sendsHeard && s.notDone }
    }
    case 'opened': {
      const holds = s.live && !s.stopping && (s.running || s.paused) && (s.paused ? 'resume' : 'pause')
      return {
        run: row('status', [s.live && 'stop', holds, !s.live && s.over && 'new', 'orb']),
        // The request's row under it holds the voice's stop.
        voice: null,
        field: fieldRow(s, true),
        kept,
        hide: false,
      }
    }
    case 'card':
      return { run: row(s.stopping ? 'stopping' : 'none', [s.live && 'stop']), voice: voiceRow(s), field: null, kept, hide: false }
  }
}

/** Whether *from* holds *button*. */
export const buttonIn = (from: FaceRow | null, button: FaceButton): boolean => from?.buttons.includes(button) === true

/** The state *panel* and what its face knows (*known*) give the ruling. */
export function faceState(face: FaceName, panel: DesktopAgentPanel, known: Partial<Pick<FaceState, 'stopping' | 'caption' | 'revealed' | 'still' | 'failed' | 'notDone'>> = {}): FaceState {
  const { live, feed, handsFree } = panel
  return {
    face,
    live,
    running: panel.run === 'running',
    paused: panel.run === 'paused',
    stopping: false,
    sending: panel.sending,
    caption: false,
    revealed: false,
    still: false,
    over: !live && (feed.steps.length > 0 || !!feed.reply),
    notDone: false,
    sendsHeard: panel.sendsHeard,
    listening: panel.listening,
    speaking: panel.speaking,
    kept: handsFree.holding,
    failed: false,
    words: panel.text !== '',
    ...known,
  }
}
