/**
 * Test harness: the inbox list and its detail card as the sheet composes them,
 * without the sheet's overlay: the list owns no open state, the host does, and
 * the card is drawn beside it (or alone with Back when `narrow`).
 */
import { useRef, useState, type ReactNode } from 'react'
import NotificationInbox, { NotificationInboxCard } from './NotificationInbox'
import type { NotificationInboxData } from './useNotificationInbox'
import type { Notification } from '../../types'

export function InboxWithCard({ inbox: given, narrow = false, onOpenChat = () => {}, onOpenUrl = () => {}, onOpenCrewChat, onHandoff, openInbox }: {
  inbox: NotificationInboxData
  narrow?: boolean
  onOpenChat?: (slot: string, note?: Notification) => void
  onOpenUrl?: (url: string) => void
  onOpenCrewChat?: (crewId: string, slot: string) => void
  onHandoff?: () => void
  openInbox?: ReactNode
}) {
  const [openId, setOpenId] = useState<string | null>(null)
  // The hook's own memory of what was answered here, unless the test passes one.
  const answered = useRef<string | null>(null)
  const [memory] = useState(() => ({
    markAnswered: (id: string) => { answered.current = id },
    answerFailed: (id: string) => { if (answered.current === id) answered.current = null },
    wasAnswered: (id: string) => answered.current === id,
    questionSending: () => false,
  }))
  const [kindMuted, setKindMuted] = useState<NotificationInboxData['kindMuted']>(null)
  const inbox = { ...memory, ...given, kindMuted: given.kindMuted ?? kindMuted, setKindMuted: given.setKindMuted ?? setKindMuted }
  const item = openId ? inbox.items.find(i => i.id === openId) ?? null : null
  return <div>
    <NotificationInbox inbox={inbox} openId={openId} onOpen={setOpenId} autoOpen={!narrow} openInbox={openInbox} onOpenChat={onOpenChat} onOpenUrl={onOpenUrl} />
    {item && <div data-testid="harness-card-slot">
      <NotificationInboxCard item={item} inbox={inbox} onBack={narrow ? () => setOpenId(null) : undefined} onOpenChat={onOpenChat} onOpenUrl={onOpenUrl} onOpenCrewChat={onOpenCrewChat} onHandoff={onHandoff} />
    </div>}
  </div>
}
