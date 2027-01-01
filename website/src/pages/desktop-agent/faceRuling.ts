/**
 * What the rows of the desktop agent's panel say in their words' place, and which
 * buttons they hold, from the panel's state alone: the request's row, and the
 * voice's row under a card. One ruling for every face, so no face has an order of
 * its own. Pure, so the faces and their tests read the same one.
 *
 * What always holds, whatever the face:
 * - A microphone that is on, or a reply being read aloud, has a stop of its
 *   own (`voice-stop`: Stop reading while a reply is read, then Stop
 *   listening), never the run's.
 * - The request's row holds its Send or New, and one of the voice's stop and the
 *   switch to the other input. New leaves the row while the field holds words,
 *   whose Send is there then, and is back with the empty field.
 */
import type { DesktopAgentPanel } from './useDesktopAgentPanel'

/** Where a row stands: on the pill, at the foot of a run's card, or on a card the run waits on. */
export type FaceName = 'pill' | 'opened' | 'card'

/** A button a row has or has not by its state. What always comes with a line
 *  (a failed voice's two actions, the input switch where no stop of the voice
 *  has its place) is the row's own. */
export type FaceButton = 'voice-stop' | 'send' | 'new'

/** What a row says in its words' place. */
export type FaceLine =
  | 'none' | 'speaking' | 'heard' | 'failed' | 'field'

export interface FaceRow {
  line: FaceLine
  /** In the order they stand. */
  buttons: readonly FaceButton[]
  /** The microphone's level bars, where the icon's ring does not follow it. */
  bars: boolean
}

export interface FaceState {
  face: FaceName
  /** The live run is paused. */
  paused: boolean
  /** A run that is over left steps or a reply: New leaves them. */
  over: boolean
  /** Words a capture heard are known, and shown as a send on its way. */
  wordsWait: boolean
  /** The microphone is on: a hands-free session or one capture. */
  listening: boolean
  /** A reply is being read aloud. */
  speaking: boolean
  /** The voice talks by itself: the icon's ring follows the microphone on every face (`talkLook`). */
  talks: boolean
  /** The voice failed with nothing typed. */
  failed: boolean
  /** The field holds words. */
  words: boolean
}

const row = (line: FaceLine, buttons: readonly (FaceButton | false)[], bars = false): FaceRow => ({ line, buttons: buttons.filter(b => b !== false), bars })

/** The row of *s*'s face, or null for a card with no voice on. */
export function faceRow(s: FaceState): FaceRow | null {
  const on = s.listening || s.speaking
  // The ring says that the card waits, so bars say that the microphone hears. A paused run's
  // shows none, which would stand by Resume's triangle.
  if (s.face === 'card') return on ? row(s.speaking ? 'speaking' : 'none', ['voice-stop'], s.listening && !s.speaking && !s.paused && !s.talks) : null
  if (s.face === 'pill') {
    if (s.listening) return row(s.speaking ? 'speaking' : 'heard', ['voice-stop'])
    // A reply read aloud keeps its stop: the failure is the line under the row.
    if (s.failed && !s.speaking) return row('failed', [])
  }
  return row('field', [s.words ? !s.wordsWait && 'send' : s.over && 'new', on && 'voice-stop'])
}

/** Whether *from* holds *button*. */
export const buttonIn = (from: FaceRow | null, button: FaceButton): boolean => from?.buttons.includes(button) === true

/** The state *panel* gives the ruling of *face*. */
export function faceState(face: FaceName, panel: DesktopAgentPanel, failed = false): FaceState {
  const { live, feed } = panel
  return {
    face,
    paused: panel.run === 'paused',
    over: !live && (feed.steps.length > 0 || !!feed.reply),
    wordsWait: panel.wordsWait,
    listening: panel.listening,
    speaking: panel.speaking,
    talks: Boolean(panel.handsFree.talk),
    failed,
    words: panel.text !== '',
  }
}
