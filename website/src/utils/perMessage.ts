import type { ChatMessage } from '../types'

/**
 * `scan`, run once per message object and kept for as long as the message is.
 * Store rows are replaced, never edited in place, so a changed message is a new
 * object and is scanned again. For a derivation over the whole transcript that
 * would otherwise read every message's text on each streamed frame.
 */
export function perMessage<T>(scan: (m: ChatMessage) => T): (m: ChatMessage) => T {
  const results = new WeakMap<ChatMessage, T>()
  return (m) => {
    if (results.has(m)) return results.get(m) as T
    const result = scan(m)
    results.set(m, result)
    return result
  }
}
