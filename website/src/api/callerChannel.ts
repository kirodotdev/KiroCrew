/**
 * The cross-tab "the caller may have changed" channel, opened tolerantly.
 *
 * The channel is opened while `api/client.ts` evaluates, so an unguarded throw
 * (a relayed remote pane's opaque origin refuses `BroadcastChannel`, see
 * `openBroadcastChannel`) would abort module evaluation before React mounts and
 * the pane would render blank. A relayed pane has no sibling tabs to sync a
 * caller change with, so losing the channel costs nothing there.
 */
import { openBroadcastChannel } from '../utils/safeBroadcastChannel'

/** The window event this document fires each time its caller may have changed
 *  (a sign-in here or in another tab): a read refused for the old caller asks again. */
export const CALLER_CHANGED_EVENT = 'mc-caller-changed'

/** The window event a document fires when only the Connections mint-state reads
 *  may answer another caller now (a banner token that was accepted yet left the
 *  stale-owner prompt up). Every other read keeps what it was refused. */
export const MINT_STATE_CALLER_CHANGED_EVENT = 'mc-mint-state-caller-changed'

/** The message that tells the other tabs the same, on the channel below. A
 *  message with any other value is the plain caller change. */
export const MINT_STATE_CALLER_CHANGE = 'mint-state'

/** The channel name every document of one origin shares. */
const CALLER_CHANNEL_NAME = 'kirocrew-caller-changed'

/** Open the channel, or `null` where the platform has none or refuses it. */
export function openCallerChannel(): BroadcastChannel | null {
  return openBroadcastChannel(CALLER_CHANNEL_NAME)
}

/** Post an announcement, tolerating a channel the opaque origin cannot use. */
export function announceCallerChange(channel: BroadcastChannel | null, message: string | null = null): void {
  try {
    channel?.postMessage(message)
  } catch {
    /* channel unavailable: nothing to announce */
  }
}
