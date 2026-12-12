import { Fragment } from 'react'
import { BarChart3, ChartArea } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { Btn, Card, CardTitle, Badge } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { useProvider } from '../../providers'
import { providerUsageQuery } from '../../api/providerUsageQuery'
import { WrappedUsageCard } from '../wrapped/WrappedHost'
import { api } from '../../api/client'
import { configuredAcpBackend, reportsCredits, reportsDollars } from '../../api/acpBackend'
import { failedWithNoData } from '../../api/queryState'
import { reportForError } from '../../utils/errorReport'
import type { AcpBackendConfig } from '../../api/acpBackend'
import { PlanLimitsCard } from './PlanLimitsCard'
import { TokenDailyChart } from './TokenDailyChart'
import { TokenStackedAreaChart } from './TokenStackedAreaChart'
import { formatCost } from '../../utils/formatCost'
import { parseLocalDay } from '../telemetryRange'

import { fmtCompact, fmtDate, fmtElapsed, fmtNumber, fmtPercent, fmtPercentFloor } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
const EM_DASH = '\u2014'

/** A day's credits, localized, in the Billing card's two decimals; a dash when the day has no figure. */
function fmtCredits(credits: number | undefined): string {
  return credits == null ? EM_DASH : fmtNumber(credits, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

/** A Billing card amount in its own unit, localized like the rest of the page. */
function fmtBillingAmount(unit: 'credits' | 'usd' | 'tokens', value: number): string {
  return unit === 'usd' ? formatCost(value) : unit === 'tokens' ? fmtNumber(value) : fmtCredits(value)
}

/**
 * A day's credits as a share of the CURRENT billing period's plan allowance --
 * the same `limit` the Billing card divides by, so the two reconcile. Not
 * clamped: a day can legitimately exceed 100% of the period allowance. A dash
 * when there is no allowance to divide by (no plan, or a zero/absent limit) or
 * no figure for the day, rather than a misleading 0%. The percent sign and its
 * spacing are the locale's (`fmtPercent`), not a hardcoded suffix.
 */
function fmtCreditsPct(credits: number | undefined, limit: number | undefined): string {
  if (credits == null || limit == null || !(limit > 0)) return EM_DASH
  return fmtPercent(credits / limit, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
}

/** A `YYYY-MM-DD` history day in the app's date format. Parsed as a local
 *  calendar date: `new Date('2026-11-13')` is UTC midnight, which shows the
 *  previous day west of UTC. Anything else is shown as-is. */
function historyDate(value: string): string {
  const day = parseLocalDay(value)
  return day ? fmtDate(day) : value
}

export default function UsageTab() {
  const provider = useProvider()
  const { data, error: queryErr } = useQuery(providerUsageQuery(provider))
  const err = queryErr ? (queryErr instanceof Error ? queryErr.message : String(queryErr)) : ''
  // The spend chart stacks credits, so it shows only once a LOADED config names
  // a default harness that bills in them (kiro-cli, KAS); on a harness that
  // bills in tokens or dollars its rows carry no credits, and the chart would
  // call turns that did run "no spend". Read positively, never as "not claude";
  // crew members on another harness (member_acp_backend) write to the same
  // store and count whatever credits they recorded.
  const cfgQuery = useQuery<AcpBackendConfig>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const creditsHarness = reportsCredits(cfgQuery.data)
  // A loaded config whose harness bills in dollars (Claude Code) records each
  // turn's tokens and cost instead of credits, so the token card, the daily
  // token chart and a spend chart in dollars stand in for the credit figures.
  const dollarHarness = reportsDollars(cfgQuery.data)
  // A config read that failed with nothing cached is said where the card would
  // stand: on a kiro-cli install a silent absence would read as "this harness
  // has no credits". `failedWithNoData`, not `isError`, so the notice holds
  // through the retry instead of blinking out; the failed request's report
  // rides along for the agent hand-off, since the message is a translated
  // sentence no journal entry matches.
  const harnessUnread = failedWithNoData(cfgQuery)

  if (!provider.capabilities.usageBilling) return (
    <Card>
      <div className="text-[13px] text-muted">
        {i18nT('pages.overview.usageTab.usage_tracking_is_not_available_for', { provider: provider.displayName })}
      </div>
    </Card>
  )

  if (err && !data) return (
    <Card><ErrorNotice message={err} askAgent /></Card>
  )

  if (!data) return <Card><div className="skeleton h-40 rounded" /></Card>

  const s = data.sessions
  const b = data.billing
  const pct = b?.percentUsed ?? null
  // The Cost column appears only when a day in the window carries dollars, so a
  // credit-billed install keeps its table exactly as it was.
  const showCost = s.dailyHistory.some(d => d.costUsd != null)

  return (
    <div className="space-y-4">
      <WrappedUsageCard />
      {err && <ErrorNotice title={i18nT('pages.sessionsTab.could_not_refresh')} message={err} askAgent />}
      {/* The account plan windows Codex reports, apart from the token and
          cost totals below, which count only this install's turns. */}
      <PlanLimitsCard
        limits={data.planLimits}
        defaultBackend={cfgQuery.data ? configuredAcpBackend(cfgQuery.data) : undefined}
      />
      {b && b.plan && (
        <Card>
          <CardTitle><BarChart3 className="lucide-inline" /> {i18nT('pages.overview.usageTab.billing')}</CardTitle>
          <div className="grid grid-cols-2 gap-x-6 gap-y-2 max-[600px]:grid-cols-1">
            <Row label={i18nT('pages.overview.usageTab.plan')} value={b.plan} />
            <Row label={b.unit === 'tokens' ? i18nT('pages.overview.usageTab.tokens') : b.unit === 'usd' ? i18nT('pages.overview.usageTab.spend') : i18nT('pages.overview.usageTab.credits')}
              value={b.limit
                ? `${fmtBillingAmount(b.unit, b.used ?? 0)} / ${fmtBillingAmount(b.unit, b.limit)}`
                : fmtBillingAmount(b.unit, b.used ?? 0)}
              badge={pct != null ? (pct >= 90 ? 'err' : pct >= 70 ? 'warn' : 'ok') : undefined}
              // Floored, not rounded: the colour compares the exact share, so
              // the text never shows a line (90%, 100%) the share has not reached.
              badgeText={pct != null ? fmtPercentFloor(pct / 100) : undefined} />
            {b.resets && <Row label={i18nT('pages.overview.usageTab.resets')} value={b.resets} />}
          </div>
        </Card>
      )}

      {dollarHarness && data.tokens && (
        <Card>
          <CardTitle><BarChart3 className="lucide-inline" /> {i18nT('pages.overview.usageTab.token_usage')}</CardTitle>
          <div className="grid grid-cols-2 gap-x-6 gap-y-2 max-[600px]:grid-cols-1">
            <Row label={i18nT('pages.overview.usageTab.input_tokens')} value={fmtCompact(data.tokens.input)} />
            <Row label={i18nT('pages.overview.usageTab.output_tokens')} value={fmtCompact(data.tokens.output)} />
            {data.tokens.cacheCreation > 0 && <Row label={i18nT('pages.overview.usageTab.cache_creation')} value={fmtCompact(data.tokens.cacheCreation)} />}
            {data.tokens.cacheRead > 0 && <Row label={i18nT('pages.overview.usageTab.cache_read')} value={fmtCompact(data.tokens.cacheRead)} />}
            <Row label={i18nT('pages.overview.usageTab.total_tokens')} value={fmtCompact(data.tokens.total)} />
            {data.costUsd != null && <Row label={i18nT('pages.overview.usageTab.total_cost')} value={formatCost(data.costUsd)} />}
            {data.totalTurns != null && data.totalTurns > 0 && <Row label={i18nT('pages.overview.usageTab.total_turns')} value={fmtNumber(data.totalTurns)} />}
            {data.totalDurationMs != null && data.totalDurationMs > 0 && <Row label={i18nT('pages.overview.usageTab.total_api_time')} value={fmtElapsed(data.totalDurationMs)} />}
          </div>
        </Card>
      )}

      {dollarHarness && data.tokenDailyHistory && data.tokenDailyHistory.length > 0 && (
        <Card>
          <CardTitle><BarChart3 className="lucide-inline" /> {i18nT('pages.overview.usageTab.daily_token_usage')}</CardTitle>
          <TokenDailyChart
            history={data.tokenDailyHistory}
            providers={data.tokenProviders}
            models={data.tokenModels}
            providerModels={data.tokenProviderModels}
            endDate={data.localDay}
          />
        </Card>
      )}

      {/* Whole-install spend by channel / agent / model / session start week,
          from the per-turn shards -- the Daily History credits below, decomposed.
          It fetches its own series, so it renders beside the usage report
          regardless of what the provider's report carries. */}
      {creditsHarness ? (
        <Card>
          <CardTitle><ChartArea className="lucide-inline" /> {i18nT('pages.overview.usageTab.spend_over_time')}</CardTitle>
          <TokenStackedAreaChart key="credits" />
        </Card>
      ) : dollarHarness ? (
        <Card>
          <CardTitle><ChartArea className="lucide-inline" /> {i18nT('pages.overview.usageTab.spend_over_time_usd')}</CardTitle>
          {/* Keyed by unit: a harness switch remounts the chart, so the
              credits series it held is never drawn under dollar ticks. */}
          <TokenStackedAreaChart key="cost" metric="cost" />
        </Card>
      ) : harnessUnread ? (
        <Card>
          <ErrorNotice message={i18nT('pages.overview.usageTab.harness_unread')} report={reportForError(cfgQuery.error)} askAgent testId="usage-series-harness-unread" />
          {/* aria-disabled, not disabled: a disabled button leaves the tab
              order and drops the keyboard focus of the user who pressed it. */}
          <Btn className="mt-3 min-h-11 aria-disabled:opacity-60 aria-disabled:cursor-default aria-disabled:hover:bg-transparent aria-disabled:hover:border-border aria-disabled:active:scale-100" aria-disabled={cfgQuery.isFetching || undefined} onClick={() => { if (!cfgQuery.isFetching) void cfgQuery.refetch() }}>
            {cfgQuery.isFetching ? i18nT('pages.sessionsTab.retrying') : i18nT('pages.overview.usageSeriesChart.retry')}
          </Btn>
        </Card>
      ) : null}

      <Card>
        <CardTitle><BarChart3 className="lucide-inline" /> {i18nT('pages.overview.usageTab.session_activity_30_days')}</CardTitle>
        {data.refreshing ? (
          <div data-testid="usage-session-refreshing" className="skeleton h-32 rounded" />
        ) : (
          <>
            {/* A session directory that did not load hides an unknown number of
                chats, so that warning states no count and takes precedence. */}
            {s.unreadableSessionDirs > 0 ? (
              <ErrorNotice
                variant="inline"
                askAgent
                className="mb-4"
                testId="usage-unreadable-session-dirs"
                message={i18nT('pages.overview.usageTab.unreadable_session_dirs_warning')}
              />
            ) : s.refusedTranscripts > 0 && (
              <ErrorNotice
                variant="inline"
                askAgent
                className="mb-4"
                message={i18nT('pages.overview.usageTab.refused_transcripts_warning', { count: s.refusedTranscripts })}
              />
            )}
            <div className="grid grid-cols-3 gap-4 max-[600px]:grid-cols-1 mb-4">
              <PeriodCard label={i18nT('pages.overview.usageTab.today')} p={s.today} />
              <PeriodCard label={i18nT('pages.overview.usageTab.this_week')} p={s.thisWeek} />
              <PeriodCard label={i18nT('pages.overview.usageTab.this_month')} p={s.thisMonth} />
            </div>
            <div className="grid grid-cols-2 gap-x-6 gap-y-2 max-[600px]:grid-cols-1">
              <Row label={i18nT('pages.overview.usageTab.total_sessions_30d')} value={fmtNumber(s.total)} />
              <Row label={i18nT('pages.overview.usageTab.avg_messages_session')} value={fmtNumber(s.avgMsgsPerSession)} />
            </div>
          </>
        )}
      </Card>

      {s.dailyHistory.length > 0 && (
        <Card>
          <CardTitle>{i18nT('pages.overview.usageTab.daily_history')}</CardTitle>
          <div className="max-h-64 overflow-y-auto">
            <table className="w-full text-sm tabular-nums">
              <thead className="sticky top-0 bg-bg-elevated">
                <tr className="text-muted text-left">
                  <th className="pb-2 font-medium">{i18nT('pages.overview.usageTab.date')}</th>
                  <th className="pb-2 font-medium text-right">{i18nT('pages.overview.usageTab.sessions')}</th>
                  <th className="pb-2 font-medium text-right">{i18nT('pages.overview.usageTab.messages')}</th>
                  <th className="pb-2 font-medium text-right">{i18nT('pages.overview.usageTab.tool_calls')}</th>
                  <th className="pb-2 font-medium text-right max-[600px]:hidden">{i18nT('pages.overview.usageTab.credits_used')}</th>
                  <th className="pb-2 font-medium text-right max-[600px]:hidden" title={i18nT('pages.overview.usageTab.credits_used_pct_title')}>
                    {i18nT('pages.overview.usageTab.credits_used_pct')}
                  </th>
                  {showCost && <th className="pb-2 pl-4 font-medium text-right whitespace-nowrap max-[600px]:hidden">{i18nT('pages.overview.usageTab.cost_usd')}</th>}
                </tr>
              </thead>
              <tbody>
                {[...s.dailyHistory].reverse().map(d => {
                  const credits = fmtCredits(d.credits)
                  const pct = fmtCreditsPct(d.credits, b?.limit)
                  const cost = d.costUsd == null ? EM_DASH : formatCost(d.costUsd)
                  return (
                    <Fragment key={d.date}>
                      <tr className="border-t border-border">
                        <td className="py-1.5 font-mono text-[13px]">{historyDate(d.date)}</td>
                        <td className="py-1.5 text-right">{fmtNumber(d.sessions)}</td>
                        <td className="py-1.5 text-right">{fmtNumber(d.messages)}</td>
                        <td className="py-1.5 text-right">{fmtNumber(d.toolCalls)}</td>
                        <td className="py-1.5 text-right max-[600px]:hidden">{credits}</td>
                        <td className="py-1.5 text-right max-[600px]:hidden">{pct}</td>
                        {showCost && <td className="py-1.5 pl-4 text-right whitespace-nowrap max-[600px]:hidden">{cost}</td>}
                      </tr>
                      {/* Phone: six columns would wrap every cell, and the repo forbids a
                          sideways-scrolling table, so the two credit figures fold onto a
                          second line under the day instead of squeezing beside it. */}
                      <tr className="hidden max-[600px]:table-row text-muted text-[12px]" data-phone-line="">
                        <td colSpan={4} className="pb-1.5 text-right">
                          {i18nT('pages.overview.usageTab.credits_used_compact', { credits, pct })}
                          {showCost && <div>{i18nT('pages.overview.usageTab.cost_usd_compact', { cost })}</div>}
                        </td>
                      </tr>
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  )
}

function Row({ label, value, badge, badgeText }: {
  label: string; value: string | number
  badge?: 'ok' | 'err' | 'warn'; badgeText?: string
}) {
  return (
    <div className="flex justify-between items-center gap-3 py-2 border-b border-border text-sm">
      <span className="text-muted">{label}</span>
      <span className="text-text font-mono text-[13px] flex items-center gap-2">
        {value}
        {badge && badgeText && <Badge variant={badge}>{badgeText}</Badge>}
      </span>
    </div>
  )
}

function PeriodCard({ label, p }: { label: string; p: { sessions: number; messages: number; toolCalls: number } }) {
  return (
    <div className="bg-bg-elevated rounded-lg p-3 text-center">
      <div className="text-muted text-[13px] mb-1">{label}</div>
      <div className="text-2xl font-bold text-text">{fmtNumber(p.sessions)}</div>
      <div className="text-muted text-[12px] mt-1">
        {i18nT('pages.overview.usageTab.period_activity', {
          messages: i18nT('pages.overview.usageTab.period_messages', { count: p.messages, n: fmtNumber(p.messages) }),
          tools: i18nT('pages.overview.usageTab.period_tool_calls', { count: p.toolCalls, n: fmtNumber(p.toolCalls) }),
        })}
      </div>
    </div>
  )
}
