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
import { isPermissionRefusal } from '../../../api/apiError'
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
  handOff = true,
  ownsCapabilityRead = false,
}: {
  slotKey: string
  meta?: Record<string, unknown>
  admissionQueued?: boolean
  admissionWorkId?: string
  /** "Ask the agent" on this line's notices. Off where leaving the page loses a staged draft. */
  handOff?: boolean
  /** A host with no SessionCollabStrip (a Bot's chat): this line says a failed capabilities read. */
  ownsCapabilityRead?: boolean
}) {
  const own = useOwnMessage(meta)
  // SessionCollabStrip owns capability failures unless `ownsCapabilityRead`. This label
  // is mounted only on the newest queued-send bubble and owns the work and capacity reads.
  const caps = useSharedCrewCapabilities()
  const { capabilities } = caps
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
  const [startNowLimitRefused, setStartNowLimitRefused] = useState(false)
  const workItems = work.data?.items ?? []
  const item = queueOn
    ? admissionWorkId
      ? workItems.find(w => w.work_id === admissionWorkId && w.state === 'queued' && w.operation === 'chat_turn') ?? null
      : queuedChatTurn(workItems)
    : null
  const capsFailed = ownsCapabilityRead && caps.isError && !isPermissionRefusal(caps.error)
  const readErrors = (
    <>
      {capsFailed && <ErrorNotice message={caps.error instanceof Error ? caps.error.message : i18nT('sharedCrew.session_state_failed')} variant="inline" askAgent={handOff} testId="queued-send-capabilities-error" />}
      {queueOn && work.isError && <ErrorNotice message={work.error instanceof Error ? work.error.message : i18nT('sharedCrew.session_state_failed')} variant="inline" askAgent={handOff} testId="queued-send-read-error" />}
      {/* Beside Start now, the same plain line the sidebar shows; the read's own text goes to the report. */}
      {queueOn && capacity.isError && (startNowShown
        ? <ErrorNotice message={i18nT('sharedCrew.start_now_capacity_failed')} report={reportForError(capacity.error)} variant="inline" read askAgent={handOff} testId="queued-send-capacity-error" />
        :<ErrorNotice message={capacity.error instanceof Error ? capacity.error.message : i18nT('sharedCrew.session_state_failed')} variant="inline" askAgent={handOff} testId="queued-send-capacity-error" />)}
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
  const early = capacity.data?.start_now
  // With every early start in use, Start now is refused: the button stays and the line says why.
  // A failed refresh leaves an old count behind, so it no longer says the limit is reached.
  const usedUp = !capacity.isError && !!early && early.in_use >= early.max
  // Sized to the button row (w-0 min-w-full), so each line reads as part of this send's controls;
  // balanced, so a wrapped line never leaves one word alone.
  const line = 'w-0 min-w-full text-[12px] leading-4 text-muted text-right text-balance break-words'
  return (
    <div className="ml-auto grid w-fit max-w-full justify-items-end gap-0.5 mb-1 pr-1" data-testid="queued-send" data-work-id={item.work_id}>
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
        {startNowShown && <StartNowButton slotKey={slotKey} workId={admissionWorkId} feedbackSlot={startNowSlot} costShown usedUp={usedUp} countUnknown={capacity.isError} handOff={handOff} onLimitRefused={setStartNowLimitRefused} />}
      </div>
      <div ref={setStartNowSlot} className="empty:hidden w-0 min-w-full" />
      {/* A limit refusal shows the limit sentence itself; the line would repeat it word for word.
          After a failed refresh nothing says a start is free, so the line says the count is unknown instead. */}
      {startNowShown && !(startNowLimitRefused && (usedUp || capacity.isError)) && <p className={line} data-testid="queued-send-start-now-cost">{i18nT(capacity.isError ? 'sharedCrew.start_now_unknown' : usedUp ? 'sharedCrew.start_now_limit' : 'sharedCrew.start_now_cost')}</p>}
      {/* What the send waits behind, with the live running count: it waits as long as the chat stays open. */}
      {why && <p className={line} data-testid="queued-send-why">{why}</p>}
      {startedAhead && <p className={line} data-testid="queued-send-started-ahead">{i18nT('sharedCrew.started_ahead')}</p>}
      {readErrors}
      {failed && <ErrorNotice message={i18nT('sharedCrew.cancel_failed')} report={failed.report} variant="inline" askAgent={handOff} testId="queued-send-cancel-error" />}
    </div>
  )
}
