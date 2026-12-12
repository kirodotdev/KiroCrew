/** The slot read's `thinking` as one reasoning row, placed where the chat's store
 *  puts the turn's open burst (`sseThinkingChunk`). */
import { opensDisplayTurn } from '../pages/chat/groupDisplayItems'
import type { ChatMessage } from '../types'

/** *messages* with the running turn's *thinking* as one `thinking` row. */
export function withLiveThinking(messages: ChatMessage[], thinking: string | undefined): ChatMessage[] {
  if (!thinking) return messages
  let at = messages.length
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === 'streaming') { at = i; break }
  }
  for (let i = at; i < messages.length; i++) {
    if (messages[i].role === 'tool') { at = messages.length; break }
  }
  // Keyed by the turn's prompt, so the row keeps its open or closed state across
  // polls and regrouping, and the next turn's row starts from the setting.
  let prompt = ''
  for (let i = at - 1; i >= 0; i--) {
    const m = messages[i]
    if (opensDisplayTurn(m)) { prompt = String(m.meta?.mid ?? m.ts ?? i); break }
  }
  const id = `live-thinking:${prompt}`
  const row: ChatMessage = {
    role: 'thinking',
    content: thinking,
    cls: '',
    meta: { liveThinking: id, clientTs: id },
  }
  return [...messages.slice(0, at), row, ...messages.slice(at)]
}
