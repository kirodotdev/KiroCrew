/** A small "Queued" line on the user message the host is holding for capacity,
 *  with its own Cancel. It is the only place a waiting send is shown: nothing
 *  about accepted work renders above the composer. Running, done and ended work
 *  show nothing here, because the transcript and the stop button already say so.
 *
 *  Server truth only: the item is the session's `/work` read plus
 *  `shared_crew.work` frames. Cancel targets exactly that item at the revision
 *  shown; a stale click adopts the item's current state. */
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Clock } from 'lucide-react'
import type { AcceptedWork } from '../../../api/sharedCrew'
import { capabilityUsable, mergeWork, type WorkListResponse } from '../../../api/sharedCrewUi'
import { api } from '../../../api/client'
import { Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { sharedCrewKeys } from '../../../hooks/sharedCrew/sharedCrewSocket'
import { useSessionWork, useSharedCrewCapabilities, useSharedCrewCapacity, useViewerIsNotOwner } from '../../../hooks/sharedCrew/useSharedCrew'
import { i18nT } from '../../../i18n/t'
import { reportForError, type ErrorReport } from '../../../utils/errorReport'
import { queuedReason } from './overloadCopy'
import { useOwnMessage } from './MessageByline'
import { StartNowButton, useStartNowAllowed } from './StartNowButton'

const STARTED: ReadonlySet<string> = new Set(['admitted', 'running', 'cancelling', 'reconciling'])
const ENDED: ReadonlySet<string> = new Set(['completed', 'failed', 'expired', 'rejected', 'unknown_outcome'])

/** The newest chat turn of the session that is waiting for capacity, if any. */
export function queuedChatTurn(items: readonly AcceptedWork[]): AcceptedWork | null {
  for (let i = items.length - 1; i >= 0; i--) {
    const w = items[i]
    if (w.state === 'queued' && w.operation === 'chat_turn') return w
  }
  return null
}

export function QueuedSendLabel({
  slotKey,
  meta,
  admissionQueued = false,
  admissionWorkId,
}: {
  slotKey: string
  meta?: Record<string, unknown>
  admissionQueued?: boolean
  admissionWorkId?: string
}) {
  const own = useOwnMessage(meta)
  // SessionCollabStrip owns capability failures. This label is mounted only on
  // the newest queued-send bubble and owns the work and capacity read failures.
  const { capabilities } = useSharedCrewCapabilities()
  const queueOn = capabilityUsable(capabilities.queueing)
  const work = useSessionWork(slotKey, queueOn)
  const capacity = useSharedCrewCapacity(queueOn)
  const { notOwner } = useViewerIsNotOwner()
  const startNowShown = useStartNowAllowed() && admissionQueued && !!admissionWorkId
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState(false)
  // Kept untranslated, so the line follows a language change while it is shown.
  const [failed, setFailed] = useState<{ report?: ErrorReport } | null>(null)
  const [notice, setNotice] = useState('')
  const [startNowSlot, setStartNowSlot] = useState<HTMLDivElement | null>(null)
  const workItems = work.data?.items ?? []
  const item = queueOn
    ? admissionWorkId
      ? workItems.find(w => w.work_id === admissionWorkId && w.state === 'queued' && w.operation === 'chat_turn') ?? null
      : queuedChatTurn(workItems)
    : null
  const readErrors = (
    <>
      {queueOn && work.isError && <ErrorNotice message={work.error instanceof Error ? work.error.message : i18nT('sharedCrew.session_state_failed')} variant="inline" askAgent testId="queued-send-read-error" />}
      {queueOn && capacity.isError && <ErrorNotice message={capacity.error instanceof Error ? capacity.error.message : i18nT('sharedCrew.session_state_failed')} variant="inline" askAgent testId="queued-send-capacity-error" />}
    </>
  )
  if (!item) {
    return <>{readErrors}{notice && <p className="text-[12px] text-muted mb-1 pr-1" role="status">{i18nT(notice)}</p>}</>
  }
  const cancel = async () => {
    if (busy) return
    setBusy(true)
    setFailed(null)
    setNotice('')
    try {
      const result = await api.sharedCrewCancelWork(item.work_id, item.revision)
      const next = result.ok ? result.work : result.current
      if (next) {
        queryClient.setQueryData<WorkListResponse | null>(sharedCrewKeys.work(slotKey), prev => ({ ...(prev ?? {}), items: mergeWork(prev?.items ?? [], next) }))
      } else {
        void queryClient.invalidateQueries({ queryKey: sharedCrewKeys.work(slotKey) })
      }
      // The notice names what the other side did: started, or ended without running. Work someone else cancelled just leaves the queue.
      if (!result.ok && next) {
        if (STARTED.has(next.state)) setNotice('sharedCrew.cancel_conflict')
        else if (ENDED.has(next.state)) setNotice('sharedCrew.cancel_conflict_ended')
      }
    } catch (e) {
      setFailed({ report: reportForError(e) })
    } finally {
      setBusy(false)
    }
  }
  const why = queuedReason(item.reason, capacity.data, own)
  const startedAhead = notOwner && !!capacity.data?.crew_concurrency_set && (capacity.data.start_now?.in_use ?? 0) > 0
  return (
    <div className="flex flex-col items-end gap-0.5 mb-1 pr-1 min-w-0" data-testid="queued-send" data-work-id={item.work_id}>
      <div className="inline-flex items-start gap-1.5 text-[12px] leading-5 font-medium text-muted">
        <span role="status" className="inline-flex items-center gap-1 h-6">
          <Clock size={12} className="shrink-0" aria-hidden="true" /> {i18nT('sharedCrew.queued_send')}
        </span>
        <Btn
          className="h-6 px-2 text-[12px]"
          disabled={busy}
          onClick={() => { void cancel() }}
        >
          {i18nT('sharedCrew.cancel_work')}
        </Btn>
        {startNowShown && <StartNowButton slotKey={slotKey} workId={admissionWorkId} feedbackSlot={startNowSlot} costShown />}
      </div>
      <div ref={setStartNowSlot} className="empty:hidden min-w-0" />
      {/* What the send waits behind, with the live running count: it waits as long as the chat stays open. */}
      {why && <p className="text-[12px] leading-4 text-muted text-right break-words" data-testid="queued-send-why">{why}</p>}
      {startNowShown && <p className="text-[12px] leading-4 text-muted text-right text-balance break-words" data-testid="queued-send-start-now-cost">{i18nT('sharedCrew.start_now_line')}</p>}
      {startedAhead && <p className="text-[12px] leading-4 text-muted text-right break-words" data-testid="queued-send-started-ahead">{i18nT('sharedCrew.started_ahead')}</p>}
      {readErrors}
      {failed && <ErrorNotice message={i18nT('sharedCrew.cancel_failed')} report={failed.report} variant="inline" askAgent testId="queued-send-cancel-error" />}
    </div>
  )
}
