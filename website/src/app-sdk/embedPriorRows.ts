/**
 * The rows above the tail an embed passes to `useTranscriptAnnouncement`.
 *
 * The embed polls, so one page can add several rows at once (another sender's
 * message, a reply, the next message). Every row above the tail is passed,
 * each with the speaker its heading resolves (`useUserRowSpeakers`), so a
 * row of any batch, and one still waiting to be judged, is never out of reach.
 */
import { useMemo } from 'react'

import type { ChatMessage } from '../types'
import type { PriorRow } from '../hooks/useTranscriptAnnouncement'
import { resolveGatewayNotice } from '../pages/chat/gatewayNotice'
import { useUserRowSpeakers } from '../pages/chat/shared-crew/MessageByline'

export function useEmbedPriorRows(messages: readonly ChatMessage[], slotKey: string | undefined): PriorRow[] {
  const rows = useMemo(() => messages.slice(0, -1).map((row, index) => {
    // A gateway status row is read as its card's localized copy, as the tail is.
    const notice = resolveGatewayNotice(row, messages, index)
    return notice ? { ...row, content: notice.text } : row
  }), [messages])
  const speakers = useUserRowSpeakers(rows, slotKey)
  return useMemo(() => rows.map((row, i) => ({ row, speaker: speakers[i] })), [rows, speakers])
}
