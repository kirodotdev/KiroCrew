/**
 * The background jobs of a running cron run or sub-agent run, with a Stop per job.
 *
 * Shown on the Schedule page's job panel and on a sub-agent's card in the Subagents
 * panel while the run goes (`/api/crons/{id}/background-jobs`,
 * `/api/spawn/{id}/background-jobs`). The list is read every few seconds while it is
 * mounted; it renders nothing until the run has a job.
 * A row is drawn with the chat panel's own task parts (`BackgroundTaskParts`), so a
 * job reads the same here as in a chat. A Stop asks the engine to stop that one job;
 * the next read shows how it ended. The server admits exactly who may stop the run
 * itself.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import type { RunJobsSource } from '../api/client/runBackgroundJobs'
import ErrorNotice from './ErrorNotice'
import { i18nT } from '../i18n/t'
import { reportForError, type ErrorReport } from '../utils/errorReport'
import { ApiError, apiErrorCode } from '../api/apiError'
import { isRelayedPane } from '../lib/basePath'
import { CALLER_CHANGED_EVENT } from '../api/callerChannel'
import { StopTaskBtn, TaskKindIcon, TaskStatusBadge, taskLabel, taskStopCause } from '../pages/chat/backgroundTasks/BackgroundTaskParts'
import { useBgQueryClient } from '../pages/chat/backgroundTasks/backgroundTasksData'

/** How often the list is read while it is shown. */
export const RUN_JOBS_POLL_MS = 4000

type Props = {
  source: RunJobsSource
  id: string
  /** The host's hand-off decision for this list's failure notices
   *  (`errors-use-error-notice`): on where nothing beside it is unsaved. */
  askAgent: boolean
  /** The host's spacing around the list (nothing is drawn while it is empty). */
  className?: string
}

export default function RunBackgroundJobs(props: Props) {
  return <RunJobsList {...props} />
}

/** The run's owner alone may read this list: a teammate is refused, finally. */
function ownerOnly(e: unknown): boolean {
  return e instanceof ApiError && e.status === 403 && apiErrorCode(e) === 'owner_only'
}

/** *set* with *id* added or taken out, as a new set. */
function toggled(set: ReadonlySet<string>, id: string, on: boolean): Set<string> {
  const next = new Set(set)
  if (on) next.add(id)
  else next.delete(id)
  return next
}

function RunJobsList({ source, id, askAgent, className }: Props) {
  const client = useBgQueryClient()
  // Per job: an overlapping Stop of another job neither frees nor holds this one.
  const [stopping, setStopping] = useState<ReadonlySet<string>>(() => new Set())
  const [unconfirmed, setUnconfirmed] = useState<ReadonlySet<string>>(() => new Set())
  const [stopLeft, setStopLeft] = useState<ReadonlyMap<string, Awaited<ReturnType<typeof api.runBackgroundJobStop>>>>(() => new Map())
  // A confirmed Stop holds that job's button off until a read started after the
  // answer shows the job's end, so a second press never asks again: job id -> read number.
  const [confirmedAt, setConfirmedAt] = useState<ReadonlyMap<string, number>>(() => new Map())
  const readSeq = useRef(0)
  // Per job too: a Stop of one job neither clears nor replaces another job's failure.
  // `unknown`: no answer in time, or a receipt that could not be read; the engine may
  // still stop it, so the row keeps its Stop.
  const [stopFailed, setStopFailed] = useState<ReadonlyMap<string, { name: string; unknown: boolean; report?: ErrorReport }>>(() => new Map())

  // One read at a time, every few seconds while mounted; React Query drops the interval
  // with the observer. Each read carries its number, for the confirmed-Stop hold above.
  const query = useQuery({
    queryKey: ['runBackgroundJobs', source, id],
    queryFn: async ({ signal }) => {
      const seq = ++readSeq.current
      // Bounded in the endpoint, body included: a stalled read fails and the next starts.
      const list = await api.runBackgroundJobs(source, id, signal)
      return { jobs: list?.enabled && Array.isArray(list.jobs) ? list.jobs : [], seq }
    },
    // Only the run's owner may read it (a teammate's view of the card): that refusal is
    // the final answer, so the list asks no more.
    refetchInterval: q => (ownerOnly(q.state.error) ? false : RUN_JOBS_POLL_MS),
    refetchOnWindowFocus: q => !ownerOnly(q.state.error),
    refetchOnReconnect: q => !ownerOnly(q.state.error),
    refetchIntervalInBackground: false,
    retry: false,
    gcTime: 0,
  }, client)
  const jobs = useMemo(() => query.data?.jobs ?? [], [query.data])
  const refused = ownerOnly(query.error)
  // The refusal is final only for this caller: after a sign-in (here or in another
  // tab) the list asks again, and polls again once it is let in.
  const { refetch } = query
  useEffect(() => {
    if (!refused) return
    const again = () => { void refetch() }
    window.addEventListener(CALLER_CHANGED_EVENT, again)
    return () => window.removeEventListener(CALLER_CHANGED_EVENT, again)
  }, [refused, refetch])
  const readFailed = query.isError && !refused ? { report: reportForError(query.error) } : null

  // What each new read settles: a not-confirmed Stop of a job that no longer runs, an
  // unknown Stop's notice once the job ended, and the confirmed-Stop hold once a read
  // started after the answer.
  useEffect(() => {
    const read = query.data
    if (!read) return
    const running = new Set(read.jobs.filter(j => j.status === 'running').map(j => j.id))
    setUnconfirmed(prev => {
      const kept = [...prev].filter(j => running.has(j))
      return kept.length === prev.size ? prev : new Set(kept)
    })
    setStopFailed(prev => {
      const kept = [...prev].filter(([job, f]) => !f.unknown || running.has(job))
      return kept.length === prev.size ? prev : new Map(kept)
    })
    setConfirmedAt(prev => {
      if (prev.size === 0) return prev
      const next = new Map([...prev].filter(([, after]) => after >= read.seq))
      return next.size === prev.size ? prev : next
    })
  }, [query.data])

  const forgetFailure = useCallback((taskId: string) => {
    setStopFailed(prev => {
      if (!prev.has(taskId)) return prev
      const next = new Map(prev)
      next.delete(taskId)
      return next
    })
  }, [])

  const stop = useCallback(async (taskId: string, name: string) => {
    forgetFailure(taskId)
    // A new attempt replaces this job's earlier one; other jobs' notices stay.
    setUnconfirmed(prev => (prev.has(taskId) ? toggled(prev, taskId, false) : prev))
    setStopping(prev => toggled(prev, taskId, true))
    try {
      const answer = await api.runBackgroundJobStop(source, id, taskId)
      // The engine may take longer than the route waits: the next read shows the end.
      const confirmed = answer?.confirmed === true
      const hasLeft = Boolean(answer?.left_running?.length || answer?.left_unchecked)
      if (hasLeft) setStopLeft(prev => new Map(prev).set(taskId, answer))
      setUnconfirmed(prev => toggled(prev, taskId, !confirmed && !hasLeft))
      if (confirmed || hasLeft) setConfirmedAt(prev => new Map(prev).set(taskId, readSeq.current))
    } catch (e: unknown) {
      const unknown = e instanceof Error && (e.name === 'TimeoutError' || e.name === 'AcceptedBodyUnreadable')
      setStopFailed(prev => new Map(prev).set(taskId, { name, unknown, report: reportForError(e) }))
    } finally {
      setStopping(prev => toggled(prev, taskId, false))
    }
  }, [source, id, forgetFailure])

  // A relayed pane may read the list but not send a Stop (the relay keeps only a
  // chat's own writes, `_RELAYED_WRITE_SCOPES`), so there the list is read-only.
  const canStop = !isRelayedPane()
  // A refusal hides the list even over jobs an earlier read (the owner's) still holds.
  if (refused || (jobs.length === 0 && !readFailed)) return null
  return (
    // An event boundary only: a sub-agent's card is itself clickable (it selects the
    // card), so a press inside this list stays here. The buttons keep their own roles.
    <div role="presentation" className={className} onClick={e => e.stopPropagation()}>
      <section className="rounded-md border border-border/40 px-2 py-1.5" data-testid="run-background-jobs" aria-label={i18nT('pages.chat.backgroundTasks.title')}>
        <div className="text-[11px] text-muted font-medium">{i18nT('pages.chat.backgroundTasks.title')}</div>
        {/* What a row's Stop reaches, beside the run's own Pause and Cancel Run. */}
        {canStop && jobs.some(j => j.can_cancel) && <div className="text-[11px] text-muted mb-1" data-testid="run-background-jobs-scope">{i18nT('components.runBackgroundJobs.scope_note')}</div>}
        <ul className="flex flex-col gap-0.5 m-0 p-0 list-none">
          {jobs.map(job => {
            const cause = taskStopCause(job)
            const left = stopLeft.get(job.id)
            const shown = left?.left_running ?? []
            const more = (left?.left_running_total ?? shown.length) - shown.length
            const processes = shown.map(p => `${p.pid}${p.cmd ? ` (${p.cmd})` : ''}`).join(', ') + (more > 0 ? `, +${more}` : '')
            return (
              // The row lights up as one unit on hover, so its Stop reads as this job's.
              // Wraps on a narrow panel: the stop cause drops below and the label keeps its width.
              <li key={job.id} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 rounded px-1 py-0.5 text-[12px] hover:bg-bg-hover" data-testid="run-background-job">
                <TaskKindIcon kind={job.kind} />
                <span className="flex-1 min-w-[8rem] truncate font-mono text-text" title={taskLabel(job)}>{taskLabel(job)}</span>
                <TaskStatusBadge task={job} />
                {cause && <span className="min-w-0 text-[11px] text-muted break-words" data-testid="run-background-job-cause">{cause}</span>}
                {/* Only while the latest read still shows it running: a late answer to a
                    Stop of a job that has ended since says nothing. */}
                {unconfirmed.has(job.id) && !left && job.status === 'running' && (
                  <span className="text-[11px] text-muted" role="status" data-testid="run-background-jobs-stop-unconfirmed">{i18nT('components.runBackgroundJobs.stop_unconfirmed')}</span>
                )}
                {left && (
                  <span className="w-full text-[11px] text-muted break-words" role="status" data-testid="run-background-jobs-stop-left">
                    {[
                      shown.length > 0 ? i18nT('components.runBackgroundJobs.stop_left_running', { processes }) : '',
                      left.left_unchecked ? i18nT('components.runBackgroundJobs.stop_left_unchecked') : '',
                    ].filter(Boolean).join(' ')}
                  </span>
                )}
                {canStop && !confirmedAt.has(job.id) && <StopTaskBtn task={job} onStop={taskId => { void stop(taskId, taskLabel(job)) }} pending={stopping.has(job.id)} />}
              </li>
            )
          })}
        </ul>
        {readFailed && (
          <ErrorNotice variant="inline" message={i18nT('components.runBackgroundJobs.list_failed')} report={readFailed.report} askAgent={askAgent} testId="run-background-jobs-read-error" />
        )}
        {/* An unknown outcome is told only beside a job the latest read still shows
            running: a late answer to a Stop of a job that ended since says nothing. */}
        {[...stopFailed].filter(([taskId, failure]) => !failure.unknown || jobs.some(j => j.id === taskId && j.status === 'running')).map(([taskId, failure]) => (
          <ErrorNotice key={taskId} variant="inline" message={i18nT(failure.unknown ? 'components.runBackgroundJobs.stop_unknown_named' : 'components.runBackgroundJobs.stop_failed_named', { name: failure.name })} report={failure.report} askAgent={askAgent} onDismiss={() => forgetFailure(taskId)} testId="run-background-jobs-stop-error" />
        ))}
      </section>
    </div>
  )
}
