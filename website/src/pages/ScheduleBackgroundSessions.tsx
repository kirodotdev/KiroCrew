/**
 * The owner's list of the sessions script jobs opened in the background.
 *
 * A background session shows in no chat list, no Sessions page and no count, and it
 * may run with Trust. This list under the Schedule page's jobs table is where the
 * owner finds one (`GET /api/background-sessions`). The gateway builds the rows from
 * its own birth records, newest first and bounded, so no transcript can add a row or
 * hide one. Each row names the session, the job that opened it, when, whether a turn
 * runs now and its approval mode. Open goes to the chat; Stop is the chat's own Stop.
 * A caller other than the owner is refused, and then this draws nothing.
 */
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { api, type BackgroundSessionRow } from '../api/client'
import { ApiError, apiErrorCode } from '../api/apiError'
import ErrorNotice from '../components/ErrorNotice'
import { Badge, Btn, Card } from '../components/ui'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../components/ui/table'
import { i18nT } from '../i18n/t'
import { reportForError } from '../utils/errorReport'
import { timeAgo } from '../utils/timeAgo'

/** How often the list is read while it is shown. */
export const BACKGROUND_SESSIONS_POLL_MS = 10_000

function ownerOnly(e: unknown): boolean {
  return e instanceof ApiError && e.status === 403 && (apiErrorCode(e) === 'owner_only' || e.refusal === 'owner_only')
}

function ModeBadge({ mode }: { mode: BackgroundSessionRow['mode'] }) {
  if (mode === null) return <span className="text-muted">-</span>
  if (mode === 'yolo') return <Badge variant="err" data-testid="bg-session-mode">{i18nT('pages.schedulePage.bg_mode_yolo')}</Badge>
  if (mode === 'trust') return <Badge variant="warn" data-testid="bg-session-mode">{i18nT('pages.schedulePage.bg_mode_trust')}</Badge>
  if (mode === 'trust_reads') return <Badge variant="warn" data-testid="bg-session-mode">{i18nT('pages.schedulePage.bg_mode_trust_reads')}</Badge>
  return <Badge variant="muted" data-testid="bg-session-mode">{i18nT('pages.schedulePage.bg_mode_normal')}</Badge>
}

function StateBadge({ row }: { row: BackgroundSessionRow }) {
  if (!row.open) return <Badge variant="muted">{i18nT('pages.schedulePage.bg_closed')}</Badge>
  if (row.running) return <Badge variant="ok">{i18nT('pages.schedulePage.running')}</Badge>
  return <Badge variant="muted">{i18nT('pages.schedulePage.bg_idle')}</Badge>
}

export default function ScheduleBackgroundSessions() {
  const navigate = useNavigate()
  const [stopping, setStopping] = useState<string | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const query = useQuery({
    queryKey: ['backgroundSessions'],
    queryFn: () => api.backgroundSessions(),
    refetchInterval: q => (ownerOnly(q.state.error) ? false : BACKGROUND_SESSIONS_POLL_MS),
    refetchOnWindowFocus: q => !ownerOnly(q.state.error),
    refetchIntervalInBackground: false,
    retry: false,
  })
  if (ownerOnly(query.error)) return null
  const rows = query.data?.sessions ?? []
  const stop = async (key: string) => {
    setStopping(key)
    setFailed(null)
    try {
      await api.stopChatSlot(key)
      await query.refetch()
    } catch (e: unknown) {
      setFailed(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed'))
    } finally {
      setStopping(null)
    }
  }
  return (
    <Card className="p-3 mt-3 mb-0 overflow-x-auto" data-testid="schedule-background-sessions">
      <h2 className="text-[14px] font-semibold mb-1">{i18nT('pages.schedulePage.bg_sessions_title')}</h2>
      <p className="text-[12px] text-muted mb-2">{i18nT('pages.schedulePage.bg_sessions_hint')}</p>
      <ErrorNotice message={query.isError ? (query.error instanceof Error ? query.error.message : i18nT('pages.schedulePage.failed')) : null} report={query.isError ? reportForError(query.error) : undefined} askAgent testId="schedule-background-sessions-read-error" />
      <ErrorNotice message={failed} askAgent testId="schedule-background-sessions-stop-error" />
      <Table aria-label={i18nT('pages.schedulePage.bg_sessions_title')}>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead>{i18nT('pages.schedulePage.bg_col_session')}</TableHead>
            <TableHead>{i18nT('pages.schedulePage.bg_col_job')}</TableHead>
            <TableHead>{i18nT('pages.schedulePage.bg_col_opened')}</TableHead>
            <TableHead>{i18nT('pages.schedulePage.bg_col_state')}</TableHead>
            <TableHead>{i18nT('pages.schedulePage.bg_col_mode')}</TableHead>
            <TableHead className="text-right">{i18nT('pages.schedulePage.actions')}</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.length === 0 ? (
            <TableRow className="hover:bg-transparent">
              <TableCell colSpan={6} className="text-muted text-[13px]">{query.isPending ? '...' : i18nT('pages.schedulePage.bg_sessions_empty')}</TableCell>
            </TableRow>
          ) : rows.map(row => (
            <TableRow key={`${row.key}@${row.created_at}`} data-testid="bg-session-row">
              <TableCell className="max-w-[240px]">
                <div className="truncate" title={row.title || row.key}>{row.title || row.key}</div>
                {row.title && <div className="truncate text-[11px] text-muted font-mono" title={row.key}>{row.key}</div>}
                {!row.transcript && <div className="text-[11px] text-muted">{i18nT('pages.schedulePage.bg_no_transcript')}</div>}
              </TableCell>
              <TableCell className="max-w-[200px]">
                <div className="truncate" title={row.job_name || row.job_id}>{row.job_name || row.job_id || '-'}</div>
                {!row.job_name && row.job_id && <div className="text-[11px] text-muted">{i18nT('pages.schedulePage.bg_job_gone')}</div>}
              </TableCell>
              <TableCell title={row.created_at}>{timeAgo(Date.parse(row.created_at) / 1000)}</TableCell>
              <TableCell><StateBadge row={row} /></TableCell>
              <TableCell><ModeBadge mode={row.mode} /></TableCell>
              <TableCell className="text-right whitespace-nowrap">
                <span className="inline-flex gap-1.5">
                  {row.transcript && (
                    <Btn onClick={() => navigate(`/chat?sid=${encodeURIComponent(row.key)}`)} data-testid="bg-session-open">{i18nT('pages.schedulePage.bg_open')}</Btn>
                  )}
                  {row.open && (
                    <Btn
                      onClick={() => { if (stopping === null) void stop(row.key) }}
                      aria-disabled={stopping !== null || undefined}
                      aria-busy={stopping === row.key || undefined}
                      data-testid="bg-session-stop"
                    >
                      {i18nT('pages.schedulePage.bg_stop')}
                    </Btn>
                  )}
                </span>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {query.data?.more && <p className="text-[12px] text-muted mt-2">{i18nT('pages.schedulePage.bg_sessions_more', { limit: query.data.limit })}</p>}
    </Card>
  )
}
