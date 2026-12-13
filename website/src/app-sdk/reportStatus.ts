import { useEffect, useRef } from 'react'
import type { ChatMessage } from '../types'
import type { ChatPanelStatus } from './ChatPanel'

// The transcript's row ids, joined: one string, so a streamed chunk that adds no id
// sets the same state and re-renders nothing.
export const midKeyOf = (messages: readonly ChatMessage[]): string =>
  messages.flatMap(m => (typeof m.meta?.mid === 'string' && m.meta.mid ? [m.meta.mid] : [])).join('\n')

/** Calls `onStatus` from an effect, once per distinct status, while the host tab is
 *  active. A throwing callback is handed to `onThrow`, and the chat stays up. */
export function useReportStatus(
  onStatus: ((status: ChatPanelStatus) => void) | undefined,
  hostActive: boolean,
  status: ChatPanelStatus,
  onThrow: (err: unknown) => void,
): void {
  const reports = onStatus !== undefined
  const onStatusRef = useRef(onStatus)
  onStatusRef.current = onStatus
  const reportedRef = useRef('')
  useEffect(() => {
    if (!reports || !hostActive) return
    const key = JSON.stringify(status)
    if (key === reportedRef.current) return
    reportedRef.current = key
    try {
      onStatusRef.current?.(status)
    } catch (err) {
      onThrow(err)
    }
  }, [reports, hostActive, status, onThrow])
}
