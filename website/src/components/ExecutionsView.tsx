import { useState, useEffect, useRef, Fragment } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, X } from 'lucide-react'
import { api } from '../api/client'
import { Badge, Btn, Skeleton } from './ui'
import ErrorNotice from './ErrorNotice'
import { reportForError } from '../utils/errorReport'
import { buildCronRunReport, isFailedRunStatus } from '../utils/cronRunReport.prompt'
import { errMessage } from '../utils/thunkError'
import { isRunPartlyBlocked } from '../utils/cronPartlyBlocked'
import { usePagerFocus } from '../hooks/usePagerFocus'

import { i18nT } from '../i18n/t'
import { fmtDateTimeNumeric, fmtDuration as fmtDurationParts, fmtNumber, fmtUnit } from '../i18n/format'
interface HistoryEntry {
  job_id: string
  job_name: string
  job_exists?: boolean
  run_id: string
  started_at: number
  duration_ms: number
  status: 'success' | 'failure' | 'timeout' | 'cancelled' | 'held' | 'skipped' | 'stopped'
  trigger: string
  summary?: string
  error?: string
}

const PAGE_SIZE = 20

const fmtDuration = (ms: number | null) => {
  if (ms === null) return '\u2014'
  if (ms < 1000) return fmtUnit(ms, 'millisecond', { maximumFractionDigits: 0 })
  // Round to the tenth shown before the minute test, so 59.96s reads `1m 0s`, not `60.0s`.
  const s = Math.round(ms / 100) / 10
  if (s < 60) return fmtUnit(s, 'second', { maximumFractionDigits: 1, minimumFractionDigits: 1 })
  return fmtDurationParts([[Math.floor(s / 60), 'minute'], [Math.floor(s % 60), 'second']])
}

const fmtTime = (ts: number) => fmtDateTimeNumeric(ts)

/**
 * The runs of every job, or of `job` alone. The filter button names that job
 * and stands above every state of the list: loading, failed, empty or filled.
 */
export default function ExecutionsView({ job, onClearJob }: { job?: { id: string; name: string }; onClearJob?: () => void }) {
  // The button leaves the page when pressed, so keyboard focus goes to the view.
  const viewRef = useRef<HTMLDivElement>(null)
  return (
    <div ref={viewRef} tabIndex={-1} className="outline-none">
      {job && (
        <Btn className="mb-3 max-w-full text-left" onClick={() => { viewRef.current?.focus(); onClearJob?.() }}>
          <X size={12} aria-hidden="true" className="shrink-0" />
          {/* Wraps, never truncates: an empty list names the job nowhere else, and touch has no hover. */}
          <span className="min-w-0 [overflow-wrap:anywhere]">{i18nT('pages.artifactsPage.scope_clear', { name: job.name })}</span>
        </Btn>
      )}
      <ExecutionsList selectedJobId={job?.id} />
    </div>
  )
}

function ExecutionsList({ selectedJobId }: { selectedJobId?: string }) {
  const [page, setPage] = useState(0)
  const [expanded, setExpanded] = useState<string | null>(null)
  const pager = usePagerFocus()
  const { data: jobsData, isError: jobsFailed } = useQuery({
    queryKey: ['cron-jobs'],
    queryFn: () => api.crons().then(r => r.jobs || []),
  })
  const jobIds = new Set((jobsData || []).map((j: { id: string }) => j.id))

  const { data, isLoading, error } = useQuery({
    queryKey: ['cron-history-all', page, selectedJobId],
    queryFn: async () => {
      const res = await api.cronHistoryAll({ offset: page * PAGE_SIZE, limit: PAGE_SIZE + 1, jobId: selectedJobId })
      const items: HistoryEntry[] = res.runs || []
      return { entries: items.slice(0, PAGE_SIZE), hasMore: items.length > PAGE_SIZE }
    },
  })

  useEffect(() => { setPage(0) }, [selectedJobId])

  const entries = data?.entries ?? []
  const hasMore = data?.hasMore ?? false

  const toggleExpand = (entry: HistoryEntry) => {
    setExpanded(prev => prev === entry.run_id ? null : entry.run_id)
  }

  if (isLoading) return <div className="flex justify-center py-12"><Skeleton className="h-6 w-32 rounded" /></div>
  if (error) return <div className="py-8 flex justify-center"><ErrorNotice message={error instanceof Error ? error.message : i18nT('components.executionsView.failed_to_load')} report={reportForError(error)} askAgent /></div>
  // The job list only annotates deleted jobs, but a failed read must still
  // say so — otherwise a broken /crons quietly un-marks every deleted row.
  // Hoisted above the empty-history return so the notice is not bypassed
  // when there is nothing to annotate yet. Read-only view, nothing to lose,
  // so the hand-off is on.
  const jobsNotice = (
    <ErrorNotice
      variant="inline"
      askAgent
      testId="executions-jobs-error"
      className="mb-2"
      message={jobsFailed ? i18nT('components.executionsView.jobs_load_failed') : ''}
    />
  )
  if (entries.length === 0) {
    return (
      <div>
        {jobsNotice}
        <div className="text-muted text-sm text-center py-12">{i18nT('components.executionsView.no_execution_history_yet')}</div>
      </div>
    )
  }

  return (
    <div>
      {jobsNotice}
      <div className="overflow-x-auto">
        <table className="w-full border-collapse table-striped">
          <thead><tr>
            <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium w-[70px]">{i18nT('components.executionsView.status')}</th>
            <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">{i18nT('components.executionsView.job_name')}</th>
            <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium w-[160px]">{i18nT('components.executionsView.timestamp')}</th>
            <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium w-[90px]">{i18nT('components.executionsView.duration')}</th>
            <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium w-[80px]">{i18nT('components.executionsView.trigger')}</th>
            <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">{i18nT('components.executionsView.summary')}</th>
          </tr></thead>
          <tbody>
            {entries.map(e => {
              const isExpanded = expanded === e.run_id
              // The page's own list decides first, and an empty one marks nothing: a failed
              // read of the jobs looks the same, and then `job_exists` proves nothing either.
              const isDeleted = jobIds.size > 0 && !jobIds.has(e.job_id) && !e.job_exists
              return (<Fragment key={e.run_id}>
                <tr className={`hover:bg-bg-hover transition-colors cursor-pointer ${isDeleted ? 'opacity-50' : ''}`} onClick={() => toggleExpand(e)}>
                  <td className="px-2.5 py-2 border-b border-border text-sm">
                    {e.status === 'success' ? <Badge variant="ok">{i18nT('components.executionsView.ok')}</Badge> : isRunPartlyBlocked(e) ? <Badge variant="warn" title={`${i18nT('pages.schedulePage.partial_hint')}\n${e.error}`}>{i18nT('pages.schedulePage.partial')}</Badge> : e.status === 'failure' ? <Badge variant="err">{i18nT('components.executionsView.error')}</Badge> : e.status === 'cancelled' ? <Badge variant="warn">{i18nT('components.executionsView.cancelled')}</Badge> : e.status === 'held' ? <Badge variant="muted" data-testid="execution-usage-limit-held">{i18nT('components.executionsView.held')}</Badge> : e.status === 'skipped' ? <Badge variant="muted">{i18nT('components.executionsView.not_run')}</Badge> : e.status === 'stopped' ? <Badge variant="muted">{i18nT('components.executionsView.stopped')}</Badge> : <Badge variant="warn">{i18nT('components.executionsView.timeout')}</Badge>}
                  </td>
                  <td className="px-2.5 py-2 border-b border-border text-sm">
                    {/* The row stays clickable for the mouse; this button is the
                        keyboard and screen-reader way to open the run's trace. */}
                    <button
                      type="button"
                      aria-expanded={isExpanded}
                      aria-controls={traceRowId(e.run_id)}
                      onClick={ev => { ev.stopPropagation(); toggleExpand(e) }}
                      className="text-left rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
                    >
                      {e.job_name}
                    </button>
                    {isDeleted && <span className="ml-1.5 text-muted text-[11px]">{i18nT('components.executionsView.deleted')}</span>}
                  </td>
                  <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{fmtTime(e.started_at)}</td>
                  <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{fmtDuration(e.status === 'skipped' ? null : e.duration_ms)}</td>
                  <td className="px-2.5 py-2 border-b border-border text-sm"><span className="px-1.5 py-[1px] rounded text-[11px] bg-bg-elevated border border-border">{e.trigger}</span></td>
                  <td className="px-2.5 py-2 border-b border-border text-sm text-muted truncate max-w-[300px]">
                    <span className="flex items-center gap-1">
                      <ChevronRight size={12} aria-hidden="true" className={`shrink-0 transition-transform ${isExpanded ? 'rotate-90' : ''}`} />
                      {e.summary || '—'}
                    </span>
                  </td>
                </tr>
                {isExpanded && <TraceRow entry={e} />}
              </Fragment>)
            })}
          </tbody>
        </table>
      </div>
      <div className="flex items-center justify-between mt-3 px-1">
        <span className="text-[12px] text-muted">{i18nT('components.executionsView.page_n', { page: fmtNumber(page + 1) })}</span>
        <div className="flex gap-2">
          <Btn ref={pager.prevRef} onClick={() => { setPage(p => p - 1); pager.pressedPrev() }} disabled={page === 0}>{i18nT('components.executionsView.prev')}</Btn>
          <Btn ref={pager.nextRef} onClick={() => { setPage(p => p + 1); pager.pressedNext() }} disabled={!hasMore}>{i18nT('components.executionsView.next')}</Btn>
        </div>
      </div>
    </div>
  )
}

/** The id of a run's trace sub-row, so the row's toggle can point at it. */
function traceRowId(runId: string): string {
  return `executions-trace-${runId}`
}

function TraceRow({ entry }: { entry: HistoryEntry }) {
  // isPending, not isLoading: a read paused while offline has no answer yet.
  const { data: run, isPending, isError, error } = useQuery({
    queryKey: ['cron-trace', entry.job_id, entry.run_id],
    queryFn: () => api.cronRunDetail(entry.job_id, entry.run_id),
  })
  const output = run?.trace || run?.output

  return (
    <tr id={traceRowId(entry.run_id)}>
      <td colSpan={6} className="px-4 py-3 border-b border-border bg-bg-elevated">
        {isPending ? <Skeleton className="h-4 w-48 rounded" /> : isError ? (
          // Read failure of a historical run; the row holds no draft, so the hand-off is on.
          <ErrorNotice
            askAgent
            testId="executions-trace-error"
            message={errMessage(error) || i18nT('components.executionsView.failed_to_load')}
            report={reportForError(error)}
          />
        ) : !output && run?.error && isFailedRunStatus(entry.status) ? (
          // Only a failed run's text is an error; a held or cancelled run's is status text, shown below.
          <ErrorNotice
            message={run.error}
            report={buildCronRunReport({ jobId: entry.job_id, jobName: entry.job_name, runId: entry.run_id, status: entry.status, startedAt: entry.started_at, trigger: entry.trigger, summary: entry.summary, trace: run.error })}
            askAgent scrollMessage className="max-h-[300px]" messageClassName="font-mono"
          />
        ) : (
          <pre className="text-[12px] font-mono whitespace-pre-wrap break-words max-h-[300px] overflow-y-auto leading-relaxed">{output || run?.error || JSON.stringify(run, null, 2)}</pre>
        )}
      </td>
    </tr>
  )
}
