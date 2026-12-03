/**
 * The rows above the tail an embed passes to `useTranscriptAnnouncement`.
 *
 * The embed polls, so one page can add several rows at once (another sender's
 * message, a reply, the next message). Every row above the tail that the
 * transcript draws is passed, each with the speaker its heading resolves
 * (`useUserRowSpeakers`), so a row of any batch, and one still waiting to be
 * judged, is never out of reach. A superseded steer is not drawn, so it is not
 * passed either: its successor speaks for it, unless that steer was heard.
 * `tailSupersedes` names the steer the tail replaces, for the same check. Only
 * the page links the two, so a steer that has left it is not matched.
 */
import { useMemo } from 'react'

import type { ChatMessage } from '../types'
import { resolveGatewayNotice } from '../pages/chat/gatewayNotice'
import { rowIdentity, type PriorRow } from '../hooks/useTranscriptAnnouncement'
import { supersededSuccessorIdx } from '../pages/chat/groupDisplayItems'
import { useUserRowSpeakers } from '../pages/chat/shared-crew/MessageByline'

export function useEmbedPriorRows(messages: ChatMessage[], slotKey: string | undefined): { rows: PriorRow[]; tailSupersedes?: string } {
  const { rows, supersedes, tailSupersedes } = useMemo(() => {
    // Each successor, by index, with the steer it replaces.
    const replaced = new Map<number, string>()
    messages.forEach((row, index) => {
      const next = supersededSuccessorIdx(messages, index)
      if (next >= 0) replaced.set(next, rowIdentity(row))
    })
    const rows: ChatMessage[] = []
    const supersedes: Array<string | undefined> = []
    messages.slice(0, -1).forEach((row, index) => {
      if (supersededSuccessorIdx(messages, index) >= 0) return
      // A gateway status row is read as its card's localized copy, as the tail is.
      const notice = resolveGatewayNotice(row, messages, index)
      rows.push(notice ? { ...row, content: notice.text } : row)
      supersedes.push(replaced.get(index))
    })
    return { rows, supersedes, tailSupersedes: replaced.get(messages.length - 1) }
  }, [messages])
  const speakers = useUserRowSpeakers(rows, slotKey)
  const priorRows = useMemo(
    () => rows.map((row, i) => ({ row, speaker: speakers[i], supersedes: supersedes[i] })),
    [rows, supersedes, speakers],
  )
  return { rows: priorRows, tailSupersedes }
}
