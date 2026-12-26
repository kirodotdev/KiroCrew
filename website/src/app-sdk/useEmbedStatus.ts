import { useMemo, useRef } from 'react'
import type { ChatMessage } from '../types'
import type { ChatPanelStatus } from './ChatPanel'
import { midKeyOf, useReportStatus } from './reportStatus'

const warnStatusThrew = (err: unknown) => {
  // eslint-disable-next-line no-console -- the app's own callback failed; the chat stays up
  console.warn('ChatEmbed: onStatus threw', err)
}

interface EmbedStatusInput {
  onStatus: ((status: ChatPanelStatus) => void) | undefined
  hostActive: boolean
  /** The rows handed to the transcript, or null while no page for this slot has loaded. */
  drawn: readonly ChatMessage[] | null
  /** The load error the embed draws when the read failed with no page, else null. */
  failed: string | null
  /** The session no longer exists. */
  gone: boolean
}

/** The error of `key`'s last ANSWERED read, or null after a success. A retry of
 *  a key with no data runs as `pending` with no error, so it keeps the last one. */
export function useAnsweredReadError(key: string, state: { status: string; error: unknown } | undefined): unknown {
  const lastRef = useRef<{ key: string; error: unknown } | null>(null)
  if (state?.status === 'error') lastRef.current = { key, error: state.error }
  else if (state?.status === 'success' || lastRef.current?.key !== key) lastRef.current = null
  return lastRef.current?.error ?? null
}

/** Calls `onStatus` from an effect, so `shown` names rows that have committed. */
export function useEmbedStatus({ onStatus, hostActive, drawn, failed, gone }: EmbedStatusInput): void {
  const reports = onStatus !== undefined
  const mids = useMemo(() => (reports && drawn ? midKeyOf(drawn) : null), [reports, drawn])
  const status = useMemo<ChatPanelStatus>(() => {
    if (gone) return { state: 'gone' }
    if (failed !== null) return { state: 'failed', error: failed }
    if (mids !== null) return { state: 'shown', mids: mids ? mids.split('\n') : [] }
    return { state: 'opening' }
  }, [gone, failed, mids])
  useReportStatus(onStatus, hostActive, status, warnStatusThrew)
}
