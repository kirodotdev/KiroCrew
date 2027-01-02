import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight } from 'lucide-react'
import { Badge } from './ui'
import ErrorNotice from './ErrorNotice'
import AskAgentButton from './AskAgentButton'
import { reportForError } from '../utils/errorReport'
import { buildCronRunReport, isFailedRunStatus } from '../utils/cronRunReport.prompt'
import { api } from '../api/client'
import { errMessage } from '../utils/thunkError'
import { isRunPartlyBlocked } from '../utils/cronPartlyBlocked'

import { i18nT } from '../i18n/t'
import { fmtDateTimeNumeric, fmtDuration as fmtDurationParts, fmtUnit } from '../i18n/format'
export interface LogEntryData {
  run_id: string
  status: 'success' | 'failure' | 'timeout' | 'cancelled' | 'held' | 'skipped' | 'stopped'
  started_at: number
  duration_ms?: number | null
  trigger: 'scheduled' | 'manual'
  summary?: string
  error?: string
}

function fmtDuration(ms?: number | null) {
  if (ms == null) return '—'
  if (ms < 1000) return fmtUnit(ms, 'millisecond', { maximumFractionDigits: 0 })
  const s = Math.floor(ms / 1000)
  if (s < 60) return fmtUnit(s, 'second', { maximumFractionDigits: 0 })
  return fmtDurationParts([[Math.floor(s / 60), 'minute'], [s % 60, 'second']])
}

export default function LogEntry({ entry, jobId, jobName }: { entry: LogEntryData; jobId: string; jobName?: string }) {
  const [open, setOpen] = useState(false)

  // isPending, not isLoading: a read paused while offline has no answer yet, so it is no "(no output)".
  const { data: run, isPending, error: traceError } = useQuery({
    queryKey: ['cron-trace', jobId, entry.run_id],
    queryFn: () => api.cronRunDetail(jobId, entry.run_id),
    enabled: open,
  })
  const output = run?.trace || run?.output
  const trace = output || run?.error || '(no output)'
  const report = isFailedRunStatus(entry.status)
    ? buildCronRunReport({ jobId, jobName, runId: entry.run_id, status: entry.status, startedAt: entry.started_at, trigger: entry.trigger, summary: entry.summary, trace })
    : undefined

  const statusBadge = entry.status === 'success' ? <Badge variant="ok">{i18nT('components.logEntry.ok')}</Badge>
    : isRunPartlyBlocked(entry) ? <Badge variant="warn" title={`${i18nT('pages.schedulePage.partial_hint')}\n${entry.error}`}>{i18nT('pages.schedulePage.partial')}</Badge>
    : entry.status === 'failure' ? <Badge variant="err">{i18nT('components.logEntry.error')}</Badge>
    : entry.status === 'cancelled' ? <Badge variant="warn">{i18nT('components.logEntry.cancelled')}</Badge>
    // A run that met a spent usage limit and held its job: a wait, as Executions shows it.
    : entry.status === 'held' ? <Badge variant="muted" data-testid="log-entry-usage-limit-held">{i18nT('components.executionsView.held')}</Badge>
    // A run that did not start, and one the person stopped: neither went well or badly.
    : entry.status === 'skipped' ? <Badge variant="muted">{i18nT('components.executionsView.not_run')}</Badge>
    : entry.status === 'stopped' ? <Badge variant="muted">{i18nT('components.executionsView.stopped')}</Badge>
    : <Badge variant="warn">{i18nT('components.logEntry.timeout')}</Badge>

  const triggerPill = (
    <span className={`px-1.5 py-[1px] rounded-full text-[11px] font-medium ${
      entry.trigger === 'manual' ? 'bg-accent-subtle text-accent' : 'bg-bg-elevated text-muted border border-border'
    }`}>{entry.trigger}</span>
  )

  return (
    <div className="border-b border-border last:border-b-0">
      <button
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
        className="w-full flex items-center gap-3 px-3 py-2.5 text-left hover:bg-bg-hover transition-colors cursor-pointer bg-transparent border-none"
      >
        <ChevronRight size={14} aria-hidden="true" className={`shrink-0 text-muted transition-transform ${open ? 'rotate-90' : ''}`} />
        {statusBadge}
        <span className="text-[12px] text-muted shrink-0">{fmtDateTimeNumeric(entry.started_at)}</span>
        <span className="text-[12px] text-muted shrink-0">{fmtDuration(entry.status === 'skipped' ? null : entry.duration_ms)}</span>
        {triggerPill}
        <span className="text-sm text-text truncate min-w-0 flex-1">{entry.summary || '—'}</span>
      </button>
      {open && (
        <div className="px-3 pb-3 pl-9">
          {isPending ? (
            <div className="text-[12px] text-muted animate-pulse">{i18nT('components.logEntry.loading_trace')}</div>
          ) : traceError ? (
            // A failed cronRunDetail used to render an EMPTY <pre> — indistinguishable
            // from a run that produced no output. askAgent on: a history row holds
            // no draft, and a trace the gateway cannot read is agent-diagnosable.
            <ErrorNotice
              title={errMessage(traceError) ? i18nT('components.logEntry.trace_load_failed') : undefined}
              message={errMessage(traceError) || i18nT('components.logEntry.trace_load_failed')}
              report={reportForError(traceError)}
              askAgent
              testId="log-entry-trace-error"
            />
          ) : report && !output && run?.error ? (
            // Only a failed run's text is an error; a held or cancelled run's is status text, shown below.
            <ErrorNotice message={run.error} report={report} askAgent scrollMessage className="max-h-[300px]" messageClassName="font-mono" />
          ) : (
            <>
              <pre className="p-2.5 bg-bg-elevated border border-border rounded-md text-[12px] font-mono whitespace-pre-wrap break-words max-h-[300px] overflow-y-auto leading-relaxed">{trace}</pre>
              {/* #7403: a failed or timed-out run hands its own trace to the
                  agent, so debugging it is one click instead of copy-paste into
                  a new chat. The run's trace is in hand here (the row is open
                  and loaded), and a history row holds no draft to lose. */}
              {report && <div className="mt-2"><AskAgentButton report={report} /></div>}
            </>
          )}
        </div>
      )}
    </div>
  )
}
