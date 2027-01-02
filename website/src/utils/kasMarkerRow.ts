import type { ChatMessage } from '../types'

/** Whether the gateway wrote this `user` row to drive a Kiro Workflow, rather than a
 *  person, an app, a cron job or another session whose text has a marker's shape. The
 *  gateway marks the row of every marker it sends (`meta.kas_marker`,
 *  `KAS_MARKER_META_KEY` in `chat_utils_injected_rows.py`), and no client can:
 *  `/api/chat` drops the key. No other mark counts, since a client can send some of
 *  them and any row a person did not type carries others. A marker row saved before the
 *  gateway marked them shows its text. A row that says it holds a person's words
 *  (`human`) is not one. */
export function isKasMarkerRow(message: Pick<ChatMessage, 'role' | 'meta'>): boolean {
  return message.role === 'user' && message.meta?.kas_marker === true && message.meta.human !== true
}
