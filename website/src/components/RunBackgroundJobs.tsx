/**
 * The background jobs of a running cron run or sub-agent run, with a Stop per job.
 *
 * Shown on the Schedule page's job panel and on a sub-agent's card in the Subagents
 * panel while the run goes (`/api/crons/{id}/background-jobs`,
 * `/api/spawn/{id}/background-jobs`). The list is read every few seconds while it is
 * mounted; it renders nothing until the run has a job. While this browser reads the
 * `kas_background_jobs` Feature Preview as off it reads nothing and renders nothing.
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
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { PREVIEW_KAS_BACKGROUND_JOBS } from '../utils/previewFlags'
import { reportForError, type ErrorReport } from '../utils/errorReport'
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
  return usePreviewFlag(PREVIEW_KAS_BACKGROUND_JOBS) ? <RunJobsList {...props} /> : null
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
  // A confirmed Stop holds that job's button off until a read started after the
  // answer shows the job's end, so a second press never asks again: job id -> read number.
  const [confirmedAt, setConfirmedAt] = useState<ReadonlyMap<string, number>>(() => new Map())
  const readSeq = useRef(0)
  // Per job too: a Stop of one job neither clears nor replaces another job's failure.
  const [stopFailed, setStopFailed] = useState<ReadonlyMap<string, { name: string; report?: ErrorReport }>>(() => new Map())

  // One read at a time, every few seconds while mounted; React Query drops the interval
  // with the observer. Each read carries its number, for the confirmed-Stop hold above.
  const query = useQuery({
    queryKey: ['runBackgroundJobs', source, id],
    queryFn: async ({ signal }) => {
      const seq = ++readSeq.current
      const list = await api.runBackgroundJobs(source, id, signal)
      return { jobs: list?.enabled && Array.isArray(list.jobs) ? list.jobs : [], seq }
    },
    refetchInterval: RUN_JOBS_POLL_MS,
    refetchIntervalInBackground: false,
    retry: false,
    gcTime: 0,
  }, client)
  const jobs = useMemo(() => query.data?.jobs ?? [], [query.data])
  const readFailed = query.isError ? { report: reportForError(query.error) } : null

  // What each new read settles: a not-confirmed Stop of a job that no longer runs, and
  // the confirmed-Stop hold once a read started after the answer.
  useEffect(() => {
    const read = query.data
    if (!read) return
    const running = new Set(read.jobs.filter(j => j.status === 'running').map(j => j.id))
    setUnconfirmed(prev => {
      const kept = [...prev].filter(j => running.has(j))
      return kept.length === prev.size ? prev : new Set(kept)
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
      setUnconfirmed(prev => toggled(prev, taskId, !confirmed))
      if (confirmed) setConfirmedAt(prev => new Map(prev).set(taskId, readSeq.current))
    } catch (e: unknown) {
      setStopFailed(prev => new Map(prev).set(taskId, { name, report: reportForError(e) }))
    } finally {
      setStopping(prev => toggled(prev, taskId, false))
    }
  }, [source, id, forgetFailure])

  if (jobs.length === 0 && !readFailed) return null
  return (
    // An event boundary only: a sub-agent's card is itself clickable (it selects the
    // card), so a press inside this list stays here. The buttons keep their own roles.
    <div role="presentation" className={className} onClick={e => e.stopPropagation()}>
      <section className="rounded-md border border-border/40 px-2 py-1.5" data-testid="run-background-jobs" aria-label={i18nT('pages.chat.backgroundTasks.title')}>
        <div className="text-[11px] text-muted font-medium">{i18nT('pages.chat.backgroundTasks.title')}</div>
        {/* What a row's Stop reaches, beside the run's own Pause and Cancel Run. */}
        <div className="text-[11px] text-muted mb-1" data-testid="run-background-jobs-scope">{i18nT('components.runBackgroundJobs.scope_note')}</div>
        <ul className="flex flex-col gap-0.5 m-0 p-0 list-none">
          {jobs.map(job => {
            const cause = taskStopCause(job)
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
                {unconfirmed.has(job.id) && job.status === 'running' && (
                  <span className="text-[11px] text-muted" role="status" data-testid="run-background-jobs-stop-unconfirmed">{i18nT('components.runBackgroundJobs.stop_unconfirmed')}</span>
                )}
                {!confirmedAt.has(job.id) && <StopTaskBtn task={job} onStop={taskId => { void stop(taskId, taskLabel(job)) }} pending={stopping.has(job.id)} />}
              </li>
            )
          })}
        </ul>
        {readFailed && (
          <ErrorNotice variant="inline" message={i18nT('components.runBackgroundJobs.list_failed')} report={readFailed.report} askAgent={askAgent} testId="run-background-jobs-read-error" />
        )}
        {[...stopFailed].map(([taskId, failure]) => (
          <ErrorNotice key={taskId} variant="inline" message={i18nT('components.runBackgroundJobs.stop_failed_named', { name: failure.name })} report={failure.report} askAgent={askAgent} onDismiss={() => forgetFailure(taskId)} testId="run-background-jobs-stop-error" />
        ))}
      </section>
    </div>
  )
}
