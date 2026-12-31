import { useEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate } from 'react-router-dom'
import { useGuardedLeave } from '../../components/NavigationLeaveGuard'
import { Btn } from '../../components/ui'
import ErrorNotice, { HiddenWhileWaiting } from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { MEMBER_DASHBOARD_QUERY_PREFIX } from '../../hooks/useWebSocket'
import { api } from '../../api/client'
import type { DashboardRefreshSource, DashboardRefreshState } from '../../api/client/agents'
import { ApiError, apiErrorCode } from '../../api/apiError'
import { timeAgo } from '../../utils/timeAgo'
import { reportForError } from '../../utils/errorReport'
import { buildErrorPrompt } from '../../utils/errorReport.prompt'
import { useHeldReadError } from '../../utils/queryReadFailed'
import { fmtList, fmtNumber } from '../../i18n/format'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'

/** How often the bar re-reads when each source last landed, so its ages move. */
const POLL_MS = 60_000
/** How often it re-reads while the gateway has not built the page's records yet (no
 *  age known): the page's own first read builds them, often within seconds, and a
 *  read of records not yet built costs nothing. */
const UNBUILT_POLL_MS = 5_000
/** How long the fast re-read lasts: records too large to keep never get an age, so
 *  past this the bar falls back to its normal poll. */
const UNBUILT_POLL_FOR_MS = 60_000

/** Whether a press's 503 says its scripts started (`started` in the body), so the press
 *  was spent; a store that could not be read starts none and spends nothing. */
function pressStarted(err: unknown): boolean {
  if (!(err instanceof ApiError)) return false
  try {
    const started = (JSON.parse(err.body) as { started?: unknown }).started
    return typeof started === 'number' && started > 0
  } catch {
    return false
  }
}

/** Whether a notice below covers *source*: a changed script, a job gone from Schedule,
 *  or a failing one. That notice is the source's one repair line, so its row names no
 *  other step. */
function hasNotice(source: DashboardRefreshSource): boolean {
  return Boolean(source.changed || source.missing || source.failed_at)
}

/** The seconds a refused press says to wait (`wait_s`), 0 when it names none. */
function pressWait(err: unknown): number {
  if (!(err instanceof ApiError)) return 0
  try {
    const wait = (JSON.parse(err.body) as { wait_s?: unknown }).wait_s
    return typeof wait === 'number' && wait > 0 ? wait : 0
  } catch {
    return 0
  }
}

/** The refusals a press that started nothing names (`refresh_refused`), each once, in
 *  the gates' own words. */
function pressReasons(err: unknown): string[] {
  if (!(err instanceof ApiError)) return []
  try {
    const reasons = (JSON.parse(err.body) as { reasons?: unknown }).reasons
    return Array.isArray(reasons) ? reasons.filter((r): r is string => typeof r === 'string') : []
  } catch {
    return []
  }
}

/** Whether *source* is stopped until the page is applied again: its file changed, or
 *  its job was deleted in Schedule. */
function stopped(source: DashboardRefreshSource): boolean {
  return Boolean(source.changed || source.missing)
}

function sourceLine(source: DashboardRefreshSource, owner: boolean, t: (key: string, values?: Record<string, unknown>) => string): string {
  const name = source.label || source.type
  const at = source.at ? Date.parse(source.at) : NaN
  if (source.off && source.failed_at) {
    // Off after a failure (the cron service's auto-pause, or the owner pausing it):
    // the row says so, and keeps the data's age like any off row. Its failure notice
    // below is its repair line, for the owner and a teammate alike.
    if (Number.isFinite(at)) return t('pages.membersPage.dashboardRefresh.off_failed_updated', { source: name, ago: timeAgo(at / 1000) })
    return t('pages.membersPage.dashboardRefresh.off_failed', { source: name })
  }
  if (source.off) {
    // Off is when the data stops moving, so its age stays on the row.
    if (Number.isFinite(at)) return t(owner ? 'pages.membersPage.dashboardRefresh.off_updated' : 'pages.membersPage.dashboardRefresh.off_teammate_updated', { source: name, ago: timeAgo(at / 1000) })
    return t(owner ? 'pages.membersPage.dashboardRefresh.off' : 'pages.membersPage.dashboardRefresh.off_teammate', { source: name })
  }
  // The records are not built yet (the page's own read builds them): no age is known,
  // so the row names the source alone, never "no data yet".
  if (source.aged === false) return name
  if (!Number.isFinite(at)) return t('pages.membersPage.dashboardRefresh.never', { source: name })
  return t('pages.membersPage.dashboardRefresh.updated', { source: name, ago: timeAgo(at / 1000) })
}

/**
 * The Dashboard tab's Refresh button and the age of each refresh script's data.
 *
 * Drawn by the HOST, above the sandboxed page, and only for a page that declares
 * refresh scripts. A press runs those scripts once, now, with no model turn; the
 * gateway holds presses to one per 30 s per page and the button waits that long.
 * A press and Schedule are the owner's, so a teammate (or a viewer not yet known
 * to be the owner) sees the ages with no button.
 */
export default function DashboardRefreshBar({ slug, member, onStage }: {
  slug: string
  member: string
  /** Put a repair request into this Bot's own chat box, the chat that can save and
   *  apply its page; without it the hand-off opens a fresh chat. */
  onStage?: (text: string) => void
}) {
  const { t } = useTranslation()
  const { owner } = useViewerIsNotOwner()
  // Turning a summary on is the gateway's owner-only row; turning one off is open.
  const summaryOnHeld = useOwnerOnlyAction('members.dashboard_summary_on')
  const navigate = useNavigate()
  // The Members page can hold unsaved drafts (the Profile card beside this tab): a
  // same-tab open of Schedule asks it first. A new-tab open leaves it as it is.
  const leave = useGuardedLeave()
  const openSchedule = (event: ReactMouseEvent<HTMLAnchorElement>, to: string) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    leave(() => navigate(to), to)
  }
  // Every notice's "Ask the agent": staged in the Bot's own chat box when the host
  // gives `onStage`, else a navigation run through the same guard, so a draft on the
  // Members page is asked about first, never lost.
  const handoffGate = (proceed: () => void) => leave(proceed)
  const queryClient = useQueryClient()
  // Under the page's own key, so a page change (`dashboard_instance_changed`) re-reads it.
  const key = [MEMBER_DASHBOARD_QUERY_PREFIX, slug, member, 'refresh-state']
  // Since when the answer had no age, for the fast re-read's limit.
  const unbuiltSince = useRef<number | null>(null)
  const state = useQuery({
    queryKey: key,
    queryFn: () => api.memberDashboardRefreshState(slug, member),
    // An older gateway has no refresh route (`null`): no bar, and no more reads.
    refetchInterval: (query) => {
      const data = query.state.data
      if (data === null) return false
      if (!data?.sources.some((source) => source.aged === false)) {
        unbuiltSince.current = null
        return POLL_MS
      }
      unbuiltSince.current ??= Date.now()
      return Date.now() - unbuiltSince.current < UNBUILT_POLL_FOR_MS ? UNBUILT_POLL_MS : POLL_MS
    },
    // Read again on return and remount (a job turned on in Schedule meanwhile), but
    // never again from a gateway with no refresh route.
    staleTime: (query) => (query.state.data === null ? Infinity : 0),
  })
  // A failed read stays said through its next poll, which clears `error` while it
  // runs: the notice and its hand-off do not blink out (or drop focus) until a read works.
  const read = useHeldReadError(state)
  const [waitUntil, setWaitUntil] = useState(0)
  const [now, setNow] = useState(() => Date.now())
  // From the time the answer arrived, and cleared by a fresh answer of 0: a cached
  // wait from before the tab was left must not hold the button past the server's.
  useEffect(() => {
    const wait = state.data?.wait_s ?? 0
    setWaitUntil(wait > 0 ? state.dataUpdatedAt + wait * 1000 : 0)
    setNow(Date.now())
  }, [state.data?.wait_s, state.dataUpdatedAt])
  useEffect(() => {
    if (waitUntil <= now) return
    const id = window.setTimeout(() => setNow(Date.now()), Math.min(1000, waitUntil - now))
    return () => window.clearTimeout(id)
  }, [waitUntil, now])
  const press = useMutation({
    mutationFn: () => api.memberDashboardRefresh(slug, member),
    onSuccess: (data) => {
      // The gateway's own remainder, 0 included; 30 s only when it sent none.
      setWaitUntil(Date.now() + (data.wait_s ?? 30) * 1000)
      setNow(Date.now())
      // Read again rather than take the answer's rows: a page applied while the press
      // ran is newer than the rows the press read.
      void queryClient.invalidateQueries({ queryKey: key })
      // The scripts land their records a moment later; read the ages again then.
      window.setTimeout(() => { void queryClient.invalidateQueries({ queryKey: key }) }, 5000)
    },
    onError: (err) => {
      const code = apiErrorCode(err)
      // Held at once, as the refusal says, while the state read below catches up.
      const wait = pressWait(err)
      if (code === 'refresh_too_soon' && wait > 0) {
        setWaitUntil(Date.now() + wait * 1000)
        setNow(Date.now())
      }
      if (code === 'refresh_bot_paused' || code === 'refresh_not_recording') {
        queryClient.setQueryData<DashboardRefreshState | null>(key, (old) => old && (code === 'refresh_bot_paused' ? { ...old, paused: true } : { ...old, recording: false }))
      }
      if (code === 'refresh_state_unreadable' && pressStarted(err)) {
        // The scripts started; only the read after them failed. The press is spent,
        // so the button waits out what is left of the gateway's hold (`wait_s`), and the state read's own
        // notice says when the ages cannot be read.
        setWaitUntil(Date.now() + pressWait(err) * 1000)
        setNow(Date.now())
      }
      if (code === 'refresh_too_soon' || code === 'refresh_state_unreadable' || code === 'refresh_not_recording' || code === 'refresh_bot_paused' || code === 'refresh_not_started' || code === 'refresh_refused') void queryClient.invalidateQueries({ queryKey: key })
    },
  })
  // The owner's yes to a summary: standing consent to send page data to a model.
  // Each summary's last failed toggle, kept beside its own row until that summary's
  // next toggle settles: another summary's toggle never hides it.
  const [toggleErrors, setToggleErrors] = useState<Record<string, unknown>>({})
  const summaryOn = useMutation({
    mutationFn: ({ digest, on }: { digest: string; on: boolean }) => api.memberDashboardSummaryOn(slug, member, digest, on),
    onSuccess: (_data, { digest }) => { setToggleErrors(({ [digest]: _gone, ...rest }) => rest) },
    onError: (error, { digest }) => { setToggleErrors((errors) => ({ ...errors, [digest]: error })) },
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: key }) },
  })
  const pressCode = press.isError ? apiErrorCode(press.error) : ''
  // A press that started nothing on a store that cannot be read: its own failure,
  // said beside the read's, so the person knows the press ran nothing.
  const pressUnspent = press.isError && pressCode === 'refresh_state_unreadable' && !pressStarted(press.error)
  if (read.failed) {
    return (
      <div className="flex flex-col gap-1 px-3 py-1.5 border-b border-[var(--border)]">
        <ErrorNotice variant="inline" impact="partial" message={t('pages.membersPage.dashboardRefresh.read_failed')} report={reportForError(read.error)} askAgent onStage={onStage} gate={handoffGate} testId="dashboard-refresh-read-failed" />
        {pressUnspent && (
          <ErrorNotice variant="inline" message={t('pages.membersPage.dashboardRefresh.press_failed')} report={reportForError(press.error)} askAgent onStage={onStage} gate={handoffGate} testId="dashboard-refresh-press-failed" />
        )}
      </div>
    )
  }
  const sources = state.data?.sources ?? []
  if (sources.length === 0) return null
  // One repair line per source: a changed script's notice already says to apply the
  // page again, which also fixes the failure its changed bytes caused.
  const failed = sources.filter((source) => source.failed_at && !stopped(source))
  const waitS = Math.max(0, Math.ceil((waitUntil - now) / 1000))
  // Every script waits to be turned on or to be restored: a press could start none, and
  // each row or notice says why.
  const allOff = sources.every((source) => source.off || stopped(source))
  // Turning one on helps only when an intact script is off; a changed one needs the
  // page applied again, which its own notice says.
  const canTurnOn = sources.some((source) => source.off && !stopped(source))
  // Nothing can record (the Crew Dashboard or the crew log is off): every run is
  // skipped, not failed, so the button waits with that reason beside it.
  const notRecording = state.data?.recording === false
  // The Bot is paused: its own schedule skips every run, so a press starts none.
  const botPaused = !notRecording && state.data?.paused === true
  const held = notRecording || botPaused
  return (
    <div className="flex flex-col gap-1 px-3 py-1.5 text-xs text-[var(--muted)] border-b border-[var(--border)]" data-testid="dashboard-refresh-bar">
      {/* The ages and the one Refresh button share a row; each notice below has its
          own row, so no row holds more than one hand-off beside the button. */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      {/* Every source keeps its row, a failed one too: it says when its data last
          landed and, when its job is off (an auto-pause after failures, say), that it
          waits to be turned on, beside the failure notice below. */}
      {sources.map((source) => (
        <span key={source.type} className="min-w-0 max-w-full [overflow-wrap:anywhere]" data-testid="dashboard-refresh-source">
          {/* A source with a notice below gets its row's status only: the notice is
              its one repair line (no "owner turns it on" tail, no turn-on link). */}
          {sourceLine(source, owner || hasNotice(source), t)}
          {/* The owner turns an off script on right from its row. */}
          {owner && source.off && source.job && !hasNotice(source) && (
            <>{' · '}<Link to={`/schedule?job=${encodeURIComponent(source.job)}`} onClick={(event) => openSchedule(event, `/schedule?job=${encodeURIComponent(source.job ?? '')}`)} className="underline" data-testid="dashboard-refresh-turn-on">{t('pages.membersPage.dashboardRefresh.turn_on')}</Link></>
          )}
        </span>
      ))}
      {/* The button and its hint are one group at the row's end, so the button keeps
          its place when the ages wrap or a hint comes and goes. */}
      {owner && (
        <span className="ml-auto flex items-center gap-x-3" data-testid="dashboard-refresh-actions">
          {notRecording && <span data-testid="dashboard-refresh-not-recording">{t('pages.membersPage.dashboardRefresh.not_recording')}</span>}
          {botPaused && <span data-testid="dashboard-refresh-bot-paused">{t('pages.membersPage.dashboardRefresh.bot_paused')}</span>}
          {!held && !allOff && waitS > 0 && <span aria-live="polite">{t('pages.membersPage.dashboardRefresh.too_soon', { seconds: waitS })}</span>}
          {/* A greyed button says why: every refresh waits to be turned on or restored. */}
          {/* All off wins over the countdown: when it ends the button still waits. */}
          {!held && allOff && canTurnOn && <span data-testid="dashboard-refresh-all-off">{t('pages.membersPage.dashboardRefresh.all_off')}</span>}
          <Btn type="button" disabled={held || allOff || waitS > 0} busy={press.isPending} onClick={() => press.mutate()} data-testid="dashboard-refresh-button">
            {t('pages.membersPage.dashboardRefresh.button')}
          </Btn>
        </span>
      )}
      </div>
      {/* A summary is off until the owner turns it on, as a refresh script is: one row
          each, below the ages, so no row holds more than the one button, with the sources
          and prompt the yes is to. The owner's row says what it costs while it is off or
          on, and what Turn on does is its tip; a teammate may only turn one off. One
          today's policy refuses says so, and keeps only the turn-off of a saved yes. */}
      {(state.data?.summaries ?? []).map((summary) => {
        const name = summary.label || summary.name
        const status = summary.refused
          ? t('pages.membersPage.dashboardRefresh.summary_refused', { source: name })
          : summary.on
          ? t('pages.membersPage.dashboardRefresh.summary_on', { source: name })
          : t(summaryOnHeld ? 'pages.membersPage.dashboardRefresh.summary_off_teammate' : 'pages.membersPage.dashboardRefresh.summary_off', { source: name })
        // A blocked one runs nothing: its button only takes the earlier yes back.
        const action = summary.on && summary.refused
          ? t('pages.membersPage.dashboardRefresh.summary_remove_approval')
          : summary.on
          ? t('pages.membersPage.dashboardRefresh.summary_turn_off')
          : t('pages.membersPage.dashboardRefresh.summary_turn_on')
        const offerable = state.data?.summary_calls_an_hour !== undefined && (summary.on || (!summaryOnHeld && !summary.refused))
        return (
          <div key={'summary-' + summary.name} className="flex flex-col gap-0.5" data-testid="dashboard-refresh-summary">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="min-w-0 max-w-full [overflow-wrap:anywhere]" data-testid="dashboard-refresh-summary-status">{status}</span>
              {offerable && !summary.on && (
                <InfoTip text={t('pages.membersPage.dashboardRefresh.summary_turn_on_tip')} />
              )}
              {offerable && (
                // One toggle at a time: they share one request, so a second never lands
                // over the first's answer.
                <Btn type="button" busy={summaryOn.isPending} onClick={() => summaryOn.mutate({ digest: summary.digest, on: !summary.on })} aria-label={`${status}: ${action}`} data-testid={summary.on ? 'dashboard-refresh-summary-turn-off' : 'dashboard-refresh-summary-turn-on'}>
                  {action}
                </Btn>
              )}
            </div>
            {offerable && !summaryOnHeld && !summary.refused && (
              <span className="min-w-0 max-w-full [overflow-wrap:anywhere]" data-testid="dashboard-refresh-summary-cost">
                {t('pages.membersPage.dashboardRefresh.summary_cost', { sources: fmtList(summary.from), calls: fmtNumber(state.data?.summary_calls_an_hour ?? 0) })}
              </span>
            )}
            <span className="min-w-0 max-w-full [overflow-wrap:anywhere]" data-testid="dashboard-refresh-summary-definition">
              {t('pages.membersPage.dashboardRefresh.summary_definition', { sources: fmtList(summary.from), prompt: summary.prompt })}
            </span>
            {summary.digest in toggleErrors && (
              <ErrorNotice
                variant="inline"
                message={toggleErrors[summary.digest] instanceof Error ? (toggleErrors[summary.digest] as Error).message : String(toggleErrors[summary.digest])}
                report={reportForError(toggleErrors[summary.digest])}
                askAgent
                onStage={onStage}
                gate={handoffGate}
                testId="dashboard-refresh-summary-on-failed"
              />
            )}
          </div>
        )
      })}
      {/* A refused toggle whose summary the read after it replaced (an apply changed its
          definition): said here, since no row is left to say it under. */}
      {Object.keys(toggleErrors).filter((digest) => !(state.data?.summaries ?? []).some((s) => s.digest === digest)).map((digest) => (
        <ErrorNotice key={'gone-' + digest} variant="inline" message={toggleErrors[digest] instanceof Error ? (toggleErrors[digest] as Error).message : String(toggleErrors[digest])} report={reportForError(toggleErrors[digest])} askAgent onStage={onStage} gate={handoffGate} onDismiss={() => { setToggleErrors(({ [digest]: _gone, ...rest }) => rest) }} testId="dashboard-refresh-summary-on-failed" />
      ))}
      {state.data?.summaries_unreadable && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <ErrorNotice variant="inline" impact="partial" message={t('pages.membersPage.dashboardRefresh.read_failed')} read askAgent onStage={onStage} gate={handoffGate} testId="dashboard-refresh-summaries-read-failed" />
          {/* Reads the list again; the bar's Refresh runs scripts, which this needs none of.
              Hidden while the notice waits for the connection banner, whose Retry is the one shown. */}
          <HiddenWhileWaiting message={t('pages.membersPage.dashboardRefresh.read_failed')} read>
            <Btn type="button" onClick={() => { void state.refetch() }} disabled={state.isFetching} data-testid="dashboard-refresh-summaries-retry">{t('pages.settings.crewmatesSection.retry')}</Btn>
          </HiddenWhileWaiting>
        </div>
      )}
      {sources.filter(stopped).map((source) => (
        <ErrorNotice
          key={'changed-' + source.type}
          variant="inline"
          impact="partial"
          title={t('pages.membersPage.dashboardRefresh.changed_title', { source: source.label || source.type })}
          message={source.changed ? t('pages.membersPage.dashboardRefresh.changed') : t('pages.membersPage.dashboardRefresh.missing')}
          askAgent
          // The Bot wrote the source's label: it rides fenced as data, never in the
          // request's own words.
          askAgentPrompt={buildErrorPrompt(
            { message: `${source.label || source.type}: ${source.changed ? t('pages.membersPage.dashboardRefresh.changed') : t('pages.membersPage.dashboardRefresh.missing')}` },
            source.changed ? t('pages.membersPage.dashboardRefresh.ask_restore') : t('pages.membersPage.dashboardRefresh.ask_recreate'),
          )}
          onStage={onStage}
          gate={handoffGate}
          testId="dashboard-refresh-script-changed"
        />
      ))}
      {failed.map((source) => (
        <ErrorNotice
          key={'failed-' + source.type}
          variant="inline"
          impact="partial"
          // The raw error goes to the agent in the prompt, not onto the screen.
          message={t('pages.membersPage.dashboardRefresh.script_failed_title', { source: source.label || source.type })}
          askAgent
          askAgentPrompt={buildErrorPrompt({ message: `${source.label || source.type}: ${source.last_error || ''}` }, t('pages.membersPage.dashboardRefresh.ask_fix'))}
          onStage={onStage}
          gate={handoffGate}
          testId="dashboard-refresh-script-failed"
        />
      ))}
      {press.isError && pressCode === 'refresh_not_started' && (
        <ErrorNotice
          variant="inline"
          message={t('pages.membersPage.dashboardRefresh.not_started')}
          report={reportForError(press.error)}
          askAgent
          onStage={onStage}
          gate={handoffGate}
          testId="dashboard-refresh-press-failed"
        />
      )}
      {/* A 503 after the scripts started is the read's notice above; one that started
          nothing is the press's own failure. */}
      {press.isError && pressCode === 'refresh_refused' && pressReasons(press.error).length > 0 && (
        // The gates' own reasons, each once: "off or running" would name a step that
        // changes nothing for a script that is on and idle but refused.
        <ErrorNotice
          variant="inline"
          message={pressReasons(press.error).join(' ')}
          report={reportForError(press.error)}
          askAgent
          onStage={onStage}
          gate={handoffGate}
          testId="dashboard-refresh-press-refused"
        />
      )}
      {press.isError && !['refresh_too_soon', 'refresh_not_started', 'refresh_not_recording', 'refresh_bot_paused', 'refresh_refused'].includes(pressCode) && !(pressCode === 'refresh_state_unreadable' && pressStarted(press.error)) && (
        <ErrorNotice
          variant="inline"
          message={t('pages.membersPage.dashboardRefresh.press_failed')}
          report={reportForError(press.error)}
          askAgent
          onStage={onStage}
          gate={handoffGate}
          testId="dashboard-refresh-press-failed"
        />
      )}
    </div>
  )
}
