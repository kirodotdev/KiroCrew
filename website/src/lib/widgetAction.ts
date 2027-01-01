/** A widget button's press (`mc-widget-action`), from any frame that draws one. */
import { sliceCodePoints } from '../utils/codePoints'
import { widgetActionPrompt } from './widgetAction.prompt'

// Upper bound on the text a single widget action may pre-fill into the
// composer. A malicious LLM-emitted <script> can postMessage
// directly, so cap the dispatched text to keep it reviewable and prevent a
// widget from stuffing the composer with an oversized payload.
const MAX_WIDGET_ACTION_TEXT = 4000

/**
 * Offer a frame's action to the chat on this page, which pre-fills its composer.
 * True when a chat took it; false when none did, which the frame says, so the
 * button is never silently dead; 'failed' when JSON cannot hold the payload (a
 * circular object) or it is far too large; null when the message is no action at all.
 *
 * SECURITY: a widget action can ONLY pre-fill the composer (the mc-widget-send
 * listener in launchIntake.ts); it can never submit a user-role turn on its own.
 * The shape is still validated here because LLM-emitted <script> can postMessage
 * directly (bypassing the in-iframe isTrusted click guard), so an action must not
 * be able to inject a malformed or oversized payload into the composer. The
 * caller checks that the message came from its own frame.
 */
export function offerWidgetAction(data: { action?: unknown; payload?: unknown }): boolean | 'failed' | null {
  const action = typeof data.action === 'string' ? sliceCodePoints(data.action, 0, 64) : ''
  if (!action) return null
  const payload = data.payload && typeof data.payload === 'object' && !Array.isArray(data.payload)
    ? (data.payload as Record<string, unknown>)
    : {}
  let text: string
  try { text = widgetActionPrompt(action, payload) } catch { return 'failed' }
  if (text.length > MAX_WIDGET_ACTION_TEXT) text = sliceCodePoints(text, 0, MAX_WIDGET_ACTION_TEXT) + '…'
  // The chat that takes the text cancels the event.
  return !window.dispatchEvent(new CustomEvent('mc-widget-send', { detail: { text, action }, cancelable: true }))
}
