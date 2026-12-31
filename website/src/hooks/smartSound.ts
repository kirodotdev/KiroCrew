/**
 * Smart sound: while the Smart notification setting is on, a sound plays
 * only for something that waits on the person. An approval, a native permission
 * prompt and a question card always wait, so their sites play as before. The two
 * that may not wait ask here, and with Smart notification off each plays exactly
 * what the site played before:
 * - a delivered note rings only when it waits (`ringNote`);
 * - a turn-done chime plays only when the turn ended waiting on the person
 *   (`ringTurnDone`).
 *
 * Nothing else about a sound changes: the person's own sound settings (mute, timed
 * mute, sound hours, volume, per-kind sounds, theme packs) still apply after this, in
 * the listeners of the `mc-notification` event (`useNotificationSound`,
 * `ThemeExperienceLayer`), and the sites keep their own gates (`no_sound`, a silenced
 * or passive note, a muted session, Do Not Disturb, reconnect replay) ahead of the call.
 */
import { store } from '../store'
import { wireTurnIdentity } from '../store/chatSlice'
import { noteWaits } from '../store/notificationsSlice'
import type { ChatSlot, Notification, TurnIdentityFields } from '../types'
import { smartNotificationOn } from '../utils/smartNotification'
import { offeredReplyOptions } from '../pages/chat/command-center/model'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { dispatchMcNotification, TURN_DONE_KIND } from './notificationEvent'
import { loadSoundSettings, presetForKind } from './useNotificationSound'

/** How long a finished turn waits for its slot row to say whether the reply
 *  ended in `[OPTIONS:]`: the row (`has_options`) arrives with the slots push,
 *  which can land just after `chat_done`. Past it the turn counts as finished. */
export const SMART_SOUND_TURN_SETTLE_MS = 5000

export const smartSoundOn = (): boolean => smartNotificationOn()

/** Each chat's choice (its reply's stamp) that last rang here. A Bot's choice arrives
 *  twice, as its note and as the end of its turn, in either order: it rings once. */
const rungChoice = new Map<string, string>()
registerModuleStateReset(() => rungChoice.clear())
/** Both arrivals come within seconds, so only the newest chats are remembered. */
const RUNG_CHATS_MAX = 100

function ringChoice(kind: string, slot: string | undefined, replyTs: string | undefined): void {
  if (slot && replyTs) {
    if (rungChoice.get(slot) === replyTs) return
    // A kind the person silenced played nothing, so the choice's other arrival still rings.
    const sound = loadSoundSettings()
    if (!sound.enabled || presetForKind(kind, sound) !== 'none') {
      rungChoice.delete(slot)
      rungChoice.set(slot, replyTs)
      if (rungChoice.size > RUNG_CHATS_MAX) rungChoice.delete(rungChoice.keys().next().value!)
    }
  }
  dispatchMcNotification(kind)
}

/** Play a delivered note's sound: with Smart notification on, only one that waits. */
export function ringNote(n: Notification): void {
  if (!smartSoundOn()) dispatchMcNotification(n.kind)
  else if (noteWaits(n)) ringChoice(n.kind, n.slot, n.reply_ts)
}

/** Whether a finished turn waits on a choice, input or something only the chat can answer. */
const rowWaits = (row: ChatSlot): boolean => offeredReplyOptions(row).length > 0 || !!row.needs_input || !!row.needs_full_chat

/** A finished turn: its `chat_done` frame's slot and identity, and whether the frame
 *  or this window already knows that it waits. */
export interface FinishedTurn { slot: string; waiting: boolean; done: TurnIdentityFields }

/** Whether *row* says how *turn* ended: it is idle and, when both name their turn, names
 *  this one. A row still describing the turn before it is not read. One without identity
 *  (an older gateway) is read as it stands. */
function rowEnded(row: ChatSlot | undefined, turn: FinishedTurn): row is ChatSlot {
  if (!row || row.running) return false
  const [ended, shown] = [wireTurnIdentity(turn.done), wireTurnIdentity(row)]
  return !ended || !shown || (ended.gen === shown.gen && ended.turn === shown.turn)
}

/**
 * The turn-done chime for a turn the site's own gate would chime for. With Smart
 * notification off it plays `kind` as before. With it on, the turn rings only when
 * it ended waiting on the person:
 * - `waiting` (the frame said it needs input, or a question card is open for
 *   it, or it ended in an error that stops the chat) rings now;
 * - otherwise the slot row decides: a reply that ended in `[OPTIONS:]`, or a
 *   slot that needs input or something only the chat can answer. The row may
 *   still describe the running turn, or the one before it, when `chat_done` arrives,
 *   so the decision waits for the row of this turn (at most `SMART_SOUND_TURN_SETTLE_MS`).
 *   A turn that simply finished is silent.
 */
export function ringTurnDone(kind: string, turn: FinishedTurn): void {
  if (!smartSoundOn()) { dispatchMcNotification(kind); return }
  whenTurnWaits(turn, (byRow, replyTs) => ringChoice(byRow ? TURN_DONE_KIND : kind, turn.slot, replyTs))
}

/**
 * Run *then* once a finished turn is known to have ended waiting on the person,
 * and never for one that simply finished: at once for a `waiting` turn, else when
 * its slot row says so, by `ringTurnDone`'s rule. `byRow` says the row decided it
 * (a reply that ended in `[OPTIONS:]`, input or something only the chat can answer),
 * and `replyTs` is that reply's stamp when it offers a choice.
 * The chime and the chat-complete OS toast both wait on it, so neither announces
 * a turn that needs nothing from the person.
 */
export function whenTurnWaits(turn: FinishedTurn, then: (byRow: boolean, replyTs?: string) => void): void {
  if (turn.waiting) { then(false); return }
  let stop = () => {}
  const settle = (): boolean => {
    const row = store.getState().dashboard.slots.find(s => s.key === turn.slot)
    if (!rowEnded(row, turn)) return false
    stop()
    if (rowWaits(row)) then(true, offeredReplyOptions(row).length ? row.options_ts : undefined)
    return true
  }
  if (settle()) return
  const unsubscribe = store.subscribe(settle)
  const timer = window.setTimeout(() => stop(), SMART_SOUND_TURN_SETTLE_MS)
  stop = () => { unsubscribe(); window.clearTimeout(timer) }
}
