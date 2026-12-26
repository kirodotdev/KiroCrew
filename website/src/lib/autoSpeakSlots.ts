/** Chats whose replies a view speaks as they stream, whatever Settings > Voice's
 *  auto-speak says.
 *
 *  The desktop agent panel has its own "Speak replies" switch, so its chat is
 *  spoken through the same sentence-by-sentence path auto-speak uses
 *  (`hooks/websocket/voicePlayback.ts`) while that switch is on and the panel
 *  shows the chat, and silent while it is off (`silent`), auto-speak or not. Counted, so a view that registers the same chat twice (a
 *  remount) keeps it spoken until both registrations end. */

/** How a view asks for a chat's replies to be spoken. `clientFallback`: when
 *  the gateway cannot synthesize at all (`voice_unavailable`), the webview's
 *  own speech engine reads each sentence, as it does for the reply menu's Read
 *  aloud. `bySentence`: each sentence is its own synthesis request, never
 *  joined with the next, so what plays (`lib/spokenLines.ts` `noteAudible`) is
 *  the sentence that plays, for a view that compares it with what its
 *  microphone hears. */
export interface SpokenReplies {
  /** The view's own switch is off: its chat's replies are not spoken as they stream. */
  silent?: boolean
  clientFallback?: boolean
  bySentence?: boolean
}

const registered = new Map<string, readonly SpokenReplies[]>()

/** Speak *slot*'s replies as they stream; returns the call that ends it. */
export function speakRepliesOf(slot: string, opts: SpokenReplies = {}): () => void {
  const entry: SpokenReplies = { ...opts }
  registered.set(slot, [...(registered.get(slot) ?? []), entry])
  // Ends this registration only: a second call finds it gone.
  return () => {
    const left = (registered.get(slot) ?? []).filter(e => e !== entry)
    if (left.length > 0) registered.set(slot, left)
    else registered.delete(slot)
  }
}

/** Whether a view asked for *slot*'s replies to be spoken. */
export function speaksRepliesOf(slot: string): boolean {
  return (registered.get(slot) ?? []).some(entry => !entry.silent)
}

/** Whether every view that shows *slot* has its replies switched off. */
export function silencesRepliesOf(slot: string): boolean {
  return registered.has(slot) && !speaksRepliesOf(slot)
}

/** Whether a view that speaks *slot*'s replies has the webview speak them when
 *  the gateway cannot. */
export function speaksRepliesWithFallback(slot: string): boolean {
  return (registered.get(slot) ?? []).some(entry => entry.clientFallback === true)
}

/** Whether a view that speaks *slot*'s replies needs each sentence in its own
 *  synthesis request. */
export function speaksRepliesBySentence(slot: string): boolean {
  return (registered.get(slot) ?? []).some(entry => entry.bySentence === true)
}
