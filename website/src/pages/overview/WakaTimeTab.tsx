import { Clock, Code2, FolderGit2, PlugZap } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Btn, Card, CardTitle } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import TruncatedText from '../../components/TruncatedText'
import { findReport, parseErrorCode, parseErrorField } from '../../utils/errorReport'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import type { WakaTimeStats, WakaTimeStatsEntry, WakaTimeOauthStatus } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { fmtDuration } from '../../i18n/format'
import { RadioChipGroup, radioChip } from '../../components/RadioChipGroup'
import { isElectron, openWakaTimeInBrowser, type WakaTimeBrowserHandoff } from '../../lib/electron'

// Ranges the stats endpoint accepts, in the order shown in the toolbar. The
// value is the API's named range; labelKey is the full literal i18n key so the
// key never gets assembled from parts (unused-key + extractor tooling can see
// each one statically).
const RANGES = [
  { value: 'today', labelKey: 'pages.overview.wakatimeTab.range_today' },
  { value: 'last_7_days', labelKey: 'pages.overview.wakatimeTab.range_last7' },
  { value: 'last_30_days', labelKey: 'pages.overview.wakatimeTab.range_last30' },
  { value: 'last_6_months', labelKey: 'pages.overview.wakatimeTab.range_last6mo' },
] as const
const DEFAULT_RANGE = 'last_7_days'

// Locale-aware h/m formatting via the i18n duration helper: the unit labels
// and digit shaping follow the active locale, and dropZero hides a zero hour.
function fmtHm(totalSeconds: number): string {
  // Round to whole minutes FIRST, then split: rounding the remainder minutes
  // independently overflows to 60 (7199s -> 1h + round(59.98)=60m = "1h 60m").
  const totalMin = Math.round(Math.max(0, totalSeconds) / 60)
  const h = Math.floor(totalMin / 60)
  const m = totalMin % 60
  return fmtDuration([[h, 'hour'], [m, 'minute']], { dropZero: true })
}

// The export endpoint takes a start/end date range; derive them from the named
// range so the download covers the same window the stats view shows.
function rangeDates(range: string): { start: string; end: string } {
  const end = new Date()
  const start = new Date(end)
  if (range === 'last_6_months') {
    // Six CALENDAR months back. Set day 1 BEFORE shifting the month so setMonth
    // cannot overflow (Aug 31 - 6 = "Feb 31" would roll to Mar 3 and omit days),
    // then clamp the original day to the target month's last day.
    const day = end.getDate()
    start.setDate(1)
    start.setMonth(end.getMonth() - 6)
    const lastDay = new Date(start.getFullYear(), start.getMonth() + 1, 0).getDate()
    start.setDate(Math.min(day, lastDay))
  } else {
    const days: Record<string, number> = {
      today: 0,
      last_7_days: 6,
      last_30_days: 29,
    }
    start.setDate(end.getDate() - (days[range] ?? 6))
  }
  // Format from LOCAL date parts, not toISOString (which is UTC): a user east
  // of UTC near midnight would otherwise export the previous calendar day and
  // omit today, so the billable window would not match the day they see.
  const iso = (d: Date) =>
    `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
  return { start: iso(start), end: iso(end) }
}

export default function WakaTimeTab() {
  const [range, setRange] = useState<string>(DEFAULT_RANGE)
  const [exportErr, setExportErr] = useState<string | null>(null)
  // Keep the callback's one-shot result in this mounted panel only. Stripping
  // its URL markers through the router preserves the panel, but a reload or
  // leaving the view drops the notice.
  const [searchParams, setSearchParams] = useSearchParams()
  const [oauthResult, setOauthResult] = useState<'connected' | 'error' | null>(() => {
    const value = searchParams.get('wakatime_oauth')
    return value === 'connected' || value === 'error' ? value : null
  })
  useEffect(() => {
    if (!searchParams.has('wakatime_oauth') || !oauthResult) return
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('wakatime_oauth')
      next.delete('reason')
      return next
    }, { replace: true })
  }, [searchParams, setSearchParams, oauthResult])
  const { data, error: queryErr, isLoading, isFetching } = useQuery<WakaTimeStats>({
    queryKey: ['wakatime-stats', range],
    queryFn: () => api.wakatimeStats(range),
  })
  const queryClient = useQueryClient()
  // The desktop's note under Connect: how the last hand-off to the system
  // browser ended. It lives here, not in WakaTimeConnect, because re-reading a
  // failed stats read shows the skeleton, which unmounts the control.
  const [desktopNotice, setDesktopNotice] = useState<WakaTimeBrowserHandoff | null>(null)

  // While the sign-in finishes in the browser, read the connection again each
  // time this window comes back to the front. The app's queries never go stale,
  // so the stock focus refetch would not fire. WakaTimeConnect ends the hand-off.
  useEffect(() => {
    if (desktopNotice !== 'opened') return
    const reread = () => {
      void queryClient.invalidateQueries({ queryKey: ['wakatime-oauth-status'] })
      void queryClient.invalidateQueries({ queryKey: ['wakatime-stats'] })
    }
    window.addEventListener('focus', reread)
    return () => window.removeEventListener('focus', reread)
  }, [desktopNotice, queryClient])

  // A 502 from the upstream-unavailable guard surfaces here as a query error;
  // show it through the shared ErrorNotice so the structured status, endpoint
  // and error-code context and the ask-agent affordance are preserved, rather
  // than a bare "0 hours" view.
  // WakaTime refusing the read (code reconnect_required) gets reconnect wording.
  // Either way the connect control stays on screen, since connecting is the fix.
  const oauthConnectedNotice = oauthResult === 'connected' && (
    <div className="rounded-md border border-border bg-accent-subtle text-accent px-3 py-2 text-[12.5px]">
      {i18nT('pages.overview.wakatimeTab.oauth_result_connected')}
    </div>
  )
  const oauthErrorNotice = oauthResult === 'error' && (
    <ErrorNotice message={i18nT('pages.overview.wakatimeTab.oauth_result_error')} askAgent />
  )
  if (queryErr) {
    const rejected = parseErrorCode((queryErr as { body?: string }).body) === 'reconnect_required'
    return (
      <Card>
        <div className="flex flex-col gap-3">
          {oauthErrorNotice}
          <ErrorNotice
            title={rejected
              ? i18nT('pages.overview.wakatimeTab.reconnect_title')
              : i18nT('pages.overview.wakatimeTab.unreachable_title')}
            message={rejected
              ? i18nT('pages.overview.wakatimeTab.reconnect_body')
              : i18nT('pages.overview.wakatimeTab.unreachable_body')}
            report={findReport(queryErr instanceof Error ? queryErr.message : undefined)}
            askAgent
          />
          <WakaTimeConnect rejected={rejected} statsFailed statsReading={isFetching} onDisconnect={() => setOauthResult(null)}
            desktopNotice={desktopNotice} setDesktopNotice={setDesktopNotice} />
        </div>
      </Card>
    )
  }

  if (isLoading || !data) return <Card><div className="skeleton h-40 rounded" /></Card>

  // Integration off / no key: an ordinary connect prompt, not an error.
  if (!data.configured) {
    return (
      <Card>
        <div className="flex flex-col items-center text-center gap-3 py-6">
          <PlugZap className="lucide-inline text-accent" />
          <div className="font-medium text-text-strong">{i18nT('pages.overview.wakatimeTab.connect_title')}</div>
          <div className="text-muted text-sm max-w-md">{i18nT('pages.overview.wakatimeTab.connect_body')}</div>
          <div className="text-muted text-sm max-w-md">{i18nT('pages.overview.wakatimeTab.oauth_connect_lead')}</div>
          {oauthErrorNotice}
          {/* Connected but no API key yet: say it worked; the hint below names the key still needed. */}
          {oauthConnectedNotice}
          <WakaTimeConnect statsReading={isFetching} onDisconnect={() => setOauthResult(null)}
            desktopNotice={desktopNotice} setDesktopNotice={setDesktopNotice} />
          <div className="text-muted text-[12.5px] max-w-md">{i18nT('pages.overview.wakatimeTab.connect_hint')}</div>
        </div>
      </Card>
    )
  }

  const stats = data.stats ?? {}
  const languages = stats.languages ?? []
  const projects = stats.projects ?? []
  // Prefer the include-other totals so the headline matches the Languages bars
  // and WakaTime.com (both count the "Other" bucket). Fall back to the
  // classified-only field when the include-other variant is null (free accounts).
  const total = stats.total_seconds_including_other_language ?? stats.total_seconds ?? 0
  const dailyAvg = stats.daily_average_including_other_language ?? stats.daily_average ?? 0
  const hasActivity = total > 0 || languages.length > 0 || projects.length > 0

  const download = async (format: 'csv' | 'json') => {
    setExportErr(null)
    try {
      // Compute the window at click time: a tab left open across local midnight
      // would otherwise reuse the render-time bounds and omit the current day.
      const { start, end } = rangeDates(range)
      // Fetch and save rather than navigating: a 502 here raises instead of
      // replacing the dashboard with the endpoint's raw error body.
      await api.wakatimeExportDownload(start, end, format)
    } catch (e) {
      setExportErr(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="space-y-4">
      {oauthErrorNotice}
      {oauthConnectedNotice}
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <p className="text-muted text-[12.5px] -mt-1">{i18nT('pages.overview.wakatimeTab.subtitle')}</p>
        <WakaTimeConnect statsReading={isFetching} onDisconnect={() => setOauthResult(null)}
          desktopNotice={desktopNotice} setDesktopNotice={setDesktopNotice} />
      </div>
      {/* Toolbar: range control + export */}
      <div className="flex flex-wrap items-center gap-2">
        <RadioChipGroup className="inline-flex rounded-md border border-border overflow-hidden"
          ariaLabel={i18nT('pages.overview.wakatimeTab.range_label')}>
          {RANGES.map(r => (
            <button
              key={r.value}
              type="button"
              onClick={() => setRange(r.value)}
              {...radioChip(range === r.value)}
              className={`px-3 py-1.5 text-[12.5px] border-r border-border last:border-r-0 transition-colors ${
                range === r.value ? 'bg-accent-subtle text-accent' : 'text-muted hover:text-text'
              }`}
            >
              {i18nT(r.labelKey)}
            </button>
          ))}
        </RadioChipGroup>
        <button
          type="button"
          onClick={() => download('csv')}
          className="ml-auto px-3.5 py-1.5 rounded-md bg-accent text-accent-fg text-[12.5px] font-semibold"
        >
          {i18nT('pages.overview.wakatimeTab.export_csv')}
        </button>
        <button
          type="button"
          onClick={() => download('json')}
          className="px-3.5 py-1.5 rounded-md border border-border text-text text-[12.5px]"
        >
          {i18nT('pages.overview.wakatimeTab.export_json')}
        </button>
      </div>

      {exportErr && (
        <ErrorNotice
          title={i18nT('pages.overview.wakatimeTab.export_failed_title')}
          message={exportErr}
          askAgent
          onDismiss={() => setExportErr(null)}
        />
      )}

      {!hasActivity ? (
        <Card>
          <div className="flex flex-col items-center text-center gap-2 py-6 text-muted">
            <div className="font-medium text-text-strong">{i18nT('pages.overview.wakatimeTab.no_activity_title')}</div>
            <div className="text-sm">{i18nT('pages.overview.wakatimeTab.no_activity_body')}</div>
          </div>
        </Card>
      ) : (
        <>
          <Card>
            <CardTitle><Clock className="lucide-inline" /> {i18nT('pages.overview.wakatimeTab.coding_time')}</CardTitle>
            <div className="grid grid-cols-3 gap-4 max-[600px]:grid-cols-1">
              <Stat label={i18nT('pages.overview.wakatimeTab.this_range')} value={fmtHm(total)} />
              <Stat label={i18nT('pages.overview.wakatimeTab.daily_average')} value={fmtHm(dailyAvg)} />
              <Stat label={i18nT('pages.overview.wakatimeTab.active_projects')} value={String(projects.length)} />
            </div>
          </Card>

          {languages.length > 0 && (
            <Card>
              <CardTitle><Code2 className="lucide-inline" /> {i18nT('pages.overview.wakatimeTab.languages')}</CardTitle>
              <BarList entries={languages} />
            </Card>
          )}

          {projects.length > 0 && (
            <Card>
              <CardTitle><FolderGit2 className="lucide-inline" /> {i18nT('pages.overview.wakatimeTab.projects')}</CardTitle>
              <BarList entries={projects} />
            </Card>
          )}
        </>
      )}
    </div>
  )
}

// Connect/disconnect control. Reads the OAuth status so a connected account
// shows Disconnect and an unconfigured app shows the setup hint instead of a
// dead Connect button. Starting the flow navigates the browser to WakaTime.
// `rejected`: WakaTime refused the last stats read, so a stored grant is dead
// (revoked or failed refresh) and Connect is offered beside Disconnect.
// The gateway refuses to start the flow (409 `wrong_host`) when the browser is
// not on the address WakaTime redirects back to, for example a forwarded port,
// and names the address to start from. Only an http(s) address becomes a link.
function wrongAddressUrl(e: unknown): string | null {
  if (!(e instanceof ApiError) || parseErrorCode(e.body) !== 'wrong_host') return null
  const url = parseErrorField(e.body, 'dashboard_url')
  if (!url || !URL.canParse(url)) return null
  return ['http:', 'https:'].includes(new URL(url).protocol) ? url : null
}

function WakaTimeConnect({ rejected = false, statsFailed = false, statsReading, onDisconnect, desktopNotice, setDesktopNotice }: {
  rejected?: boolean
  statsFailed?: boolean
  statsReading: boolean
  onDisconnect: () => void
  desktopNotice: WakaTimeBrowserHandoff | null
  setDesktopNotice: (notice: WakaTimeBrowserHandoff | null) => void
}) {
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState<'connect' | 'disconnect' | null>(null)
  const [actionErr, setActionErr] = useState<string | null>(null)
  const [startUrl, setStartUrl] = useState<string | null>(null)
  const { data: status, error: statusErr } = useQuery<WakaTimeOauthStatus>({
    queryKey: ['wakatime-oauth-status'],
    queryFn: () => api.wakatimeOauthStatus(),
    // The OAuth app is set up outside this panel (config.json and Secrets), so
    // read the status again each time the panel opens.
    refetchOnMount: 'always',
  })
  const handOffDone = !!status?.connected && !statsFailed && !statsReading
  const handedOff = desktopNotice === 'opened' && !handOffDone

  // The hand-off ends once connected AND the stats re-read finished without failing; a dead grant still reads connected.
  useEffect(() => {
    if (desktopNotice === 'opened' && handOffDone) setDesktopNotice(null)
  }, [desktopNotice, handOffDone, setDesktopNotice])

  const connect = async () => {
    setActionErr(null)
    setStartUrl(null)
    if (isElectron) {
      // The desktop blocks off-origin navigation. Finish in the system browser
      // so the authorize request and callback share the same state cookie.
      // With no bridge nothing failed, so that note is status text; a hand-off
      // the shell could not open or refused shows as an ErrorNotice.
      setDesktopNotice(await openWakaTimeInBrowser())
      return
    }
    setDesktopNotice(null)
    setBusy('connect')
    try {
      const { authorize_url } = await api.wakatimeOauthAuthorize()
      // Full navigation, not a fetch: WakaTime's authorize page must load in the
      // browser so the user signs in and approves, then it redirects back.
      window.location.assign(authorize_url)
    } catch (e) {
      const url = wrongAddressUrl(e)
      if (url) setStartUrl(url)
      else setActionErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }

  const disconnect = async () => {
    setActionErr(null)
    setStartUrl(null)
    setDesktopNotice(null)
    setBusy('disconnect')
    try {
      await api.wakatimeOauthDisconnect()
      onDisconnect()
      await queryClient.invalidateQueries({ queryKey: ['wakatime-oauth-status'] })
      await queryClient.invalidateQueries({ queryKey: ['wakatime-stats'] })
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }

  const notice = desktopNotice === 'failed' ? (
    <ErrorNotice
      message={i18nT('pages.overview.wakatimeTab.oauth_desktop_notice')}
      askAgent
      onDismiss={() => setDesktopNotice(null)}
    />
  ) : (desktopNotice === 'unavailable' || handedOff) && (
    <div role="status" className="text-muted text-[12.5px] max-w-md">
      {handedOff
        ? i18nT('pages.overview.wakatimeTab.oauth_desktop_handoff')
        : i18nT('pages.overview.wakatimeTab.oauth_desktop_notice')}
    </div>
  )

  const errNotice = startUrl ? (
    <ErrorNotice
      message={i18nT('pages.overview.wakatimeTab.oauth_wrong_address_body')}
      askAgent
      onDismiss={() => setStartUrl(null)}
      footer={
        <a href={startUrl} className="underline hover:text-accent transition-colors">
          {i18nT('pages.overview.wakatimeTab.oauth_wrong_address_link')}
        </a>
      }
    />
  ) : (actionErr || statusErr) && (
    <ErrorNotice
      message={actionErr ?? (statusErr instanceof Error ? statusErr.message : String(statusErr))}
      askAgent
      onDismiss={actionErr ? () => setActionErr(null) : undefined}
    />
  )

  if (status?.connected) {
    return (
      <div className="flex flex-col gap-2">
        {rejected && status.client_configured && (
          <Btn type="button" primary onClick={connect} disabled={busy !== null}>
            {busy === 'connect'
              ? i18nT('pages.overview.wakatimeTab.oauth_connecting')
              : i18nT('pages.overview.wakatimeTab.oauth_connect_button')}
          </Btn>
        )}
        <Btn type="button" onClick={disconnect} disabled={busy !== null}>
          {busy === 'disconnect'
            ? i18nT('pages.overview.wakatimeTab.oauth_disconnecting')
            : i18nT('pages.overview.wakatimeTab.oauth_disconnect_button')}
        </Btn>
        {notice}
        {errNotice}
      </div>
    )
  }

  if (status && !status.client_configured) {
    return (
      <div className="flex flex-col gap-2">
        <div className="text-muted text-[12.5px] max-w-md">
          {i18nT('pages.overview.wakatimeTab.oauth_setup_hint')}
        </div>
        {errNotice}
      </div>
    )
  }

  return (
    <div className="flex flex-col items-center gap-2">
      <Btn type="button" primary onClick={connect} disabled={busy !== null}>
        {busy === 'connect'
          ? i18nT('pages.overview.wakatimeTab.oauth_connecting')
          : i18nT('pages.overview.wakatimeTab.oauth_connect_button')}
      </Btn>
      {notice}
      {errNotice}
    </div>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-2xl font-bold text-text-strong font-mono">{value}</div>
      <div className="text-muted text-[12px] mt-0.5">{label}</div>
    </div>
  )
}

function BarList({ entries }: { entries: WakaTimeStatsEntry[] }) {
  const max = Math.max(...entries.map(e => e.total_seconds), 1)
  // Show the top rows; a very long tail adds noise without insight.
  const rows = [...entries].sort((a, b) => b.total_seconds - a.total_seconds).slice(0, 8)
  return (
    <div className="space-y-1.5">
      {rows.map(e => (
        <div key={e.name} className="flex items-center gap-3 text-[13px]">
          <TruncatedText full={e.name} className="w-28 shrink-0 text-text" />
          <span className="flex-1 h-2 rounded-full bg-bg-elevated overflow-hidden">
            <span className="block h-full rounded-full bg-accent" style={{ width: `${(e.total_seconds / max) * 100}%` }} />
          </span>
          <span className="w-16 shrink-0 text-right text-muted font-mono text-[12px]">{fmtHm(e.total_seconds)}</span>
        </div>
      ))}
    </div>
  )
}
