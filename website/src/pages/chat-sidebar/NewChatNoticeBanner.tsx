/** The notice above the session list for a New menu chat that opened as a
 *  conductor mode chat though its row asked for a plain one (the default folder's
 *  agent pin names a conductor, and a pin wins over a create that names no agent).
 *  Nothing failed, so it is a status, not an error. It points at the composer's
 *  Conductor mode chip, the one control that turns conductor mode off, which the
 *  gateway allows until the chat's first message (`409 crew_mode_locked` after). */
import StatusNotice from '../../components/StatusNotice'
import { useAppSelector } from '../../store'
import { runsConductor } from '../../lib/crewMode'
import type { NewChatNotice } from './create'

export function NewChatNoticeBanner({ notice, onDismiss }: {
  notice: NewChatNotice | null
  onDismiss: () => void
}) {
  // The notice speaks of "this one" and of the composer beside it, so it shows only
  // while its chat is the one open and its step still applies there.
  const hidden = useAppSelector(s => {
    if (!notice || notice.slot !== s.chat.activeSlot) return true
    const row = s.dashboard.slots.find(slot => slot.key === notice.slot)
    // The chip already turned conductor mode off: pressing it again, as the
    // notice says, would turn it back on.
    if (row && !runsConductor(row.agent, row.agent_kind)) return true
    // The lock the chip reads (`crewModeCancellable`): once the open chat has a
    // user message or a running turn, the chip can no longer turn it off. The
    // transcript scanned is this chat's, since it is the open one.
    return s.chat.slotLoading || s.chat.messages.some(m => m.role === 'user') || !!row?.running
  })
  if (!notice || hidden) return null
  return (
    <StatusNotice
      tone="info"
      message={notice.text}
      onDismiss={onDismiss}
      className="mx-2 mt-2 shrink-0"
      testId="new-chat-notice"
    />
  )
}
