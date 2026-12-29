import { useMemo, useRef } from 'react'
import type { ChatMessage } from '../../../types'
import { namesOtherRow, queuedLabelRow, type QueuedLabelAnchor } from './queuedAdmissionRow'

/** The slot row's admission fields as primitives, so an equal slot-list push keeps the memo.
 *  `queueKey` is `admission_queue_ids` joined by newlines; undefined when no list is sent. */
export interface AdmissionFields { queued: boolean; workId: string; queueKey: string | undefined; rowMid: string }

export function admissionFields(row: {
  admission_queued?: boolean; admission_work_id?: string; admission_queue_ids?: readonly string[]; admission_row_mid?: string
} | undefined): AdmissionFields {
  return {
    queued: !!row?.admission_queued,
    workId: row?.admission_work_id ?? '',
    queueKey: row?.admission_queue_ids?.join('\n'),
    rowMid: row?.admission_row_mid ?? '',
  }
}

/** The row that carries the queued line, in the Sessions chat and a Bot's chat alike. `allRows`
 *  holds rows `messages` hides (a Bot's notifications): a turn waiting on one gets no line. */
export function useQueuedLabel(
  messages: readonly ChatMessage[],
  slot: string,
  { queued, workId, queueKey, rowMid }: AdmissionFields,
  allRows?: readonly ChatMessage[],
): { row: number; workId?: string } {
  const anchorRef = useRef<QueuedLabelAnchor | null>(null)
  return useMemo(() => {
    if (queued && allRows && namesOtherRow(allRows, rowMid)) {
      anchorRef.current = null
      return { row: -1 }
    }
    const queueIds = queueKey === undefined ? undefined : queueKey ? queueKey.split('\n') : []
    const next = queuedLabelRow(messages, slot, queued, workId, anchorRef.current, queueIds, rowMid)
    anchorRef.current = next.anchor
    return { row: next.row, workId: next.anchor?.workId || undefined }
  }, [messages, allRows, slot, queued, workId, queueKey, rowMid])
}
