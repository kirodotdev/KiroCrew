/** A chat link (`/chat?sid=<slot>&msg=<ts>`, what Copy link writes) that names
 *  a Bot's own chat. The chat page lists no Bot's chat, so it would land on
 *  nothing; the link opens that chat on the Bots page instead, at the message.
 *  The jump rides `pendingMessageJump`, which the Bot's chat takes
 *  (`useCrewmateMessageJump`). */
import { useEffect, useState } from 'react'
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

/** Sends a chat page address on to the Bots page when its `sid` names a Bot's
 *  chat: the address the page mounted on, and each link followed inside the
 *  app later. Each address counts once, and it is dropped once the reader
 *  opens another chat here (`activeSlot` moves off its value when the address
 *  came), as the chat page drops its own link: a later switch is the reader's own. */
export function useBotChatLinkRedirect(search: URLSearchParams, off: boolean, activeSlot: string | null) {
  const navigate = useNavigate()
  const sid = off ? null : search.get('sid')
  const msg = search.get('msg')
  const mid = search.get('mid')
  const key = `${sid}|${msg}|${mid}`
  const [link, setLink] = useState(() => ({ key, sid, msg, mid, fromSlot: activeSlot, live: !!sid }))
  if (link.key !== key) setLink({ key, sid, msg, mid, fromSlot: activeSlot, live: !!sid })
  const to = useAppSelector(s => (link.live && link.sid ? botChatPath(s.dashboard.slots, link.sid) : null))
  useEffect(() => {
    if (!link.live || !link.sid) return
    if (activeSlot !== link.fromSlot && activeSlot !== link.sid) {
      setLink(l => ({ ...l, live: false }))
      return
    }
    if (!to) return
    setLink(l => ({ ...l, live: false }))
    // shortcut: the Bots page opens the Bot's current chat, so a link to an
    // older chat of the same Bot opens that Bot without the jump.
    if (link.msg) requestMessageJump({ slotKey: link.sid, ts: link.msg, mid: link.mid ?? undefined })
    navigate(to, { replace: true })
  }, [link, to, navigate, activeSlot])
}
