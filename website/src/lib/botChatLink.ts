/** A chat link (`/chat?sid=<slot>&msg=<ts>`, what Copy link writes) that names
 *  a Bot's own chat. The chat page lists no Bot's chat, so it would land on
 *  nothing; the link opens that chat on the Bots page instead, at the message.
 *  The jump rides `pendingMessageJump`, which the Bot's chat takes
 *  (`useCrewmateMessageJump`). */
import { useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAppSelector } from '../store'
import { requestMessageJump } from './pendingMessageJump'

/** The Bots page address for a Bot's chat slot among `rows`, or null when the
 *  slot is not a Bot's chat (or not listed yet). */
export function botChatPath(rows: readonly { key?: string; mode?: string; agent?: string }[], sid: string): string | null {
  const row = rows.find(r => r.key === sid)
  if (!row || row.mode !== 'member' || !row.agent) return null
  // The address the Command Center's Open chat link uses (AttentionCard).
  return `/members?member=${encodeURIComponent(row.agent)}`
}

/** Sends the chat page's first address on to the Bots page when its `sid`
 *  names a Bot's chat. Reads the address of the mount only, and drops it once
 *  the reader opens another chat here (`activeSlot` moves off its mount value),
 *  as the chat page drops its own link: a later switch is the reader's own. */
export function useBotChatLinkRedirect(search: URLSearchParams, off: boolean, activeSlot: string | null) {
  const navigate = useNavigate()
  const first = useRef(off ? null : { sid: search.get('sid'), msg: search.get('msg'), mid: search.get('mid') })
  const mountSlot = useRef(activeSlot)
  const rows = useAppSelector(s => s.dashboard.slots)
  useEffect(() => {
    const link = first.current
    if (!link?.sid) return
    if (activeSlot !== mountSlot.current && activeSlot !== link.sid) {
      first.current = null
      return
    }
    const to = botChatPath(rows, link.sid)
    if (!to) return
    first.current = null
    // shortcut: the Bots page opens the Bot's current chat, so a link to an
    // older chat of the same Bot opens that Bot without the jump.
    if (link.msg) requestMessageJump({ slotKey: link.sid, ts: link.msg, mid: link.mid ?? undefined })
    navigate(to, { replace: true })
  }, [rows, navigate, activeSlot])
}
