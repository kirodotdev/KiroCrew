import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertCircle, AlertTriangle, ArrowRight, Coins, Eye, EyeOff, Gift, Info, Loader2, RefreshCw, UserRound } from 'lucide-react'

import { api } from '../api/client'
import type { KiroAddOnPack, KiroAmounts } from '../api/kiroUsageTypes'
import type { KasLoginStatus, KiroBonusCreditGrant, KiroCreditUsage, KiroUsageRefreshResponse } from '../api/client'
import { emailInitials } from '../lib/emailInitials'
import { isAccountOnly, parseKiroUsagePayload, type KiroAccountOnly } from '../api/kiroUsage'
import { unlistedPacks } from '../api/kiroUsageLimit'
import { accountProviderLabel, providerLabelFromWire } from './kasProviderLabel'
import { forecastCreditRunOut } from '../api/creditForecast'
import { providerUsageQuery } from '../api/providerUsageQuery'
import { getAdapter } from '../providers/registry'
import { KIRO_SIGN_IN_BACKEND } from '../pages/developer/kiroSignInLink'
import { useOpenKiroSignIn } from '../pages/developer/useOpenKiroSignIn'
import { configuredAcpBackend, kasInUse, type AcpBackendConfig } from '../api/acpBackend'
import { useKiroSignInOffered } from '../pages/developer/useKiroSignInOffered'
import { failedWithNoData } from '../api/queryState'
import { isPermissionRefusal } from '../api/apiError'
import { fmtCurrency, fmtDateFields, fmtNumber, fmtPercent, fmtTime } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { usePersistedBool } from '../hooks/usePersistedBool'
import { useTeammatePrincipal, useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import AccountUserIdCopy from './AccountUserIdCopy'
import Clickable from './Clickable'
import ErrorNotice from './ErrorNotice'
import KiroAccountPageLink from './KiroAccountPageLink'
import { fmtAmount, UsageWindows } from './KiroUsageWindows'
import Modal from './Modal'
import { Btn } from './ui'

// The usage view model is owned by `api/client.ts` next to the wire payload it
// is normalized from, so this panel and the credits pill cannot drift apart.
export type { KiroBonusCreditGrant, KiroCreditUsage }

/**
 * What the modal can be handed: a reading, `null` while the gateway's usage
 * cache warms (or a `signin-required` reading's config read is in flight),
 * `'none'` when the gateway holds no reading (no plan from the API and none
 * from the scrape; the pill shows this state only on a Kiro harness or
 * beside a Bot on KAS, where the Refresh below can fill it), `'failed'` when
 * the fetch itself failed with nothing cached, `'signin-required'`
 * when no live Kiro credential could be read, `'signin-rejected'` when the
 * usage API refused the one that was, `'api-key'` when the sessions run on a
 * `KIRO_API_KEY` and so spend credits no login here owns, `'no-limit'`
 * when the usage service reports no credit limit for the account (so there is no
 * balance to show), or `'config-unreadable'` when the gateway holds no reading
 * or asks for a sign-in AND the config read that decides whether this is a Kiro
 * harness at all failed -- so nothing can be shown as a fact, not even which
 * sign-in to restore, and the read is retried from here. `null` is the ONLY
 * value that means "still loading" —
 * the others have nothing more to wait for, so spinning on them would repeat
 * the defect this distinction exists to remove.
 */
export type KiroAccountUsage =
  | KiroCreditUsage
  | KiroAccountOnly
  | null
  | 'none'
  | 'failed'
  | 'signin-required'
  | 'signin-rejected'
  | 'api-key'
  | 'api-key-no-credits'
  | 'no-limit'
  | 'config-unreadable'

/** True only for an actual reading, so the sentinels cannot reach a field access. */
const isUsageReading = (usage: KiroAccountUsage): usage is KiroCreditUsage =>
  typeof usage === 'object' && usage !== null && !isAccountOnly(usage)

/**
 * The no-reading states a refresh can fill. `'signin-required'` and
 * `'signin-rejected'` are excluded
 * because they take the sign-in error surface before this is consulted: the
 * `/usage` read needs the same sign-in. `null` is still loading, so there is
 * nothing to refresh yet.
 */
const canRefreshUsage = (usage: KiroAccountUsage): boolean =>
  usage === 'failed' || usage === 'none' || usage === 'config-unreadable'

/** True for both no-usable-sign-in states: none was read, or the one read was refused. */
const needsSignIn = (usage: KiroAccountUsage): boolean =>
  usage === 'signin-required' || usage === 'signin-rejected'

/**
 * Why a refresh did not produce a new reading, mapped to one plain sentence
 * each. Every one of them is surfaced to the user through the shared error
 * surface with its agent hand-off -- `in_flight` (the gateway refused the press
 * because its own refresh is running; the re-read below brings that result) and
 * `stale` (the refresh ran and returned the earlier reading) included.
 */
type UsageRefreshNotice =
  | { kind: 'in_flight' }
  | { kind: 'stale' }
  | { kind: 'parked'; minutes: number }
  | { kind: 'failed' }

/**
 * Classify a refused refresh from the status the gateway sends. Duck-typed on
 * `status` rather than `instanceof ApiError`, the same way `isNotFoundError`
 * is, so a suite that mocks `api/client` still reaches every branch.
 */
function classifyRefreshError(err: unknown): UsageRefreshNotice {
  const e = err as { status?: unknown } | null
  if (typeof e === 'object' && e !== null && e.status === 409) return { kind: 'in_flight' }
  return { kind: 'failed' }
}

function refreshNoticeMessage(notice: UsageRefreshNotice): string {
  switch (notice.kind) {
    case 'in_flight':
      return i18nT('components.kiroAccountModal.refresh_in_flight')
    case 'parked':
      return i18nT('components.kiroAccountModal.refresh_paused', { minutes: fmtNumber(notice.minutes) })
    case 'stale':
      return i18nT('components.kiroAccountModal.refresh_returned_stale')
    default:
      // The same sentence as the standing failure notice this replaces: a
      // refresh that failed leaves the user exactly where "could not read your
      // balance" already had them, so a second wording would carry nothing.
      return i18nT('components.kiroAccountModal.credit_usage_unavailable')
  }
}

/**
 * How long after a 409 to re-read the pill's query. The gateway's own refresh
 * is a whoami + `/usage` subprocess pair that usually settles within a few
 * seconds; one re-read then shows its result without waiting for the pill's
 * 30 s poll. If it is still running, that poll picks the result up later.
 */
const IN_FLIGHT_RECHECK_MS = 3000

interface KiroAccountModalProps {
  open: boolean
  onClose: () => void
  usage: KiroAccountUsage
}

/** The shared route from account details to Kiro's account and subscription page. */
export function ManageKiroAccountLink() {
  return <KiroAccountPageLink>{i18nT('app.manage_account')}</KiroAccountPageLink>
}

/** The e-mail hide toggle, read through `usePersistedBool(key, true)` here and on the Kiro sign-in card, which live-syncs both. */
export const KIRO_ACCOUNT_EMAIL_HIDDEN_KEY = 'kirocrew:account-email-hidden'

function formatResetDate(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return value
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
  if (Number.isNaN(date.getTime())) return value
  return fmtDateFields(date, {
    month: 'short',
    day: 'numeric',
    year: date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric',
  })
}

/**
 * One line under the meter: whether the plan lasts to the reset at the pace
 * this cycle has run, weighted by this gateway's weekday pattern
 * (`api/creditForecast.ts`). The per-day credits are the Usage tab's own Daily
 * History rows, read through the same shared query, so the two never disagree
 * about a day. Renders nothing while that report is loading or still
 * refreshing, and nothing when there is nothing honest to project. A failed
 * read goes through `ErrorNotice` like every other failure in this panel.
 */
function CreditForecastLine({
  usage,
  onClose,
  handoff,
}: {
  usage: KiroCreditUsage
  onClose: () => void
  handoff: boolean
}) {
  // The registry's one adapter, not useProvider(): the context only ever
  // holds that same adapter, and reading it directly keeps this line
  // independent of every test that stubs the context with a bare `{ id }`.
  const { data, error } = useQuery(providerUsageQuery(getAdapter()))
  // Any failed read is reported, including a failed refetch over a cached
  // report (the query keeps old data forever), so a stale shape is never
  // presented as current.
  if (error) {
    return (
      <div className="mt-2">
        <ErrorNotice
          impact="minor"
          message={i18nT('components.kiroAccountModal.forecast_unavailable')}
          askAgent={handoff}
          onHandoff={handoff ? onClose : undefined}
        />
      </div>
    )
  }
  if (!data || data.refreshing) return null
  const dailyCredits: Record<string, number> = {}
  for (const row of data.sessions.dailyHistory) {
    if (typeof row.credits === 'number') dailyCredits[row.date] = row.credits
  }
  const bonusRemaining = usage.bonusCredits.reduce((sum, g) => sum + Math.max(g.total - g.used, 0), 0)
  const forecast = forecastCreditRunOut({
    used: usage.used,
    limit: usage.limit,
    resets: usage.resets,
    bonusRemaining,
    dailyCredits,
    now: new Date(),
  })
  if (!forecast) return null
  if (forecast.kind === 'lasts') {
    return (
      <p className="mt-1 text-[12px] text-muted" data-testid="kiro-credit-forecast">
        {i18nT('components.kiroAccountModal.forecast_lasts')}
      </p>
    )
  }
  // The warning is the one case this line exists for, so it carries the warn
  // tone and an icon instead of the all-clear's muted grey.
  return (
    <p className="mt-1 flex items-center gap-1 text-[12px] text-warn" data-testid="kiro-credit-forecast">
      <AlertTriangle className="lucide-inline shrink-0" aria-hidden="true" />
      {i18nT('components.kiroAccountModal.forecast_runs_out', {
        date: fmtDateFields(forecast.date, { month: 'short', day: 'numeric' }),
      })}
    </p>
  )
}

function DetailRow({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex justify-between items-baseline gap-4 py-2 border-b border-border last:border-b-0">
      <span className="text-[12px] text-muted">{label}</span>
      <span className="min-w-0 break-words text-[13px] font-medium text-text text-right">{value}</span>
    </div>
  )
}

function formatCredits(value: number): string {
  return fmtNumber(value, { maximumFractionDigits: 2 })
}

/** *grant*'s money used and granted, formatted, when the service sends both; never converted from credits. */
function grantMoney(grant: KiroAmounts, currency?: string): { used: string; total: string } | undefined {
  return currency && grant.usedAmount !== undefined && grant.limitAmount !== undefined
    ? { used: fmtAmount(grant.usedAmount, currency), total: fmtAmount(grant.limitAmount, currency) }
    : undefined
}

/** The small line under a bonus grant or an add-on pack: what is used of it, and the days it has left or a *note*. */
function GrantLine({ grant, currency, showUsed = true, note }: {
  grant: KiroAmounts & { used: number; total: number; daysLeft?: number }
  currency?: string
  showUsed?: boolean
  note?: string
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 text-[11px] text-muted">
      <span>
        {showUsed && i18nT('components.kiroAccountModal.used_credits', grantMoney(grant, currency) ?? {
          used: formatCredits(grant.used),
          total: formatCredits(grant.total),
        })}
      </span>
      {grant.daysLeft != null && (
        <span>{i18nT('components.kiroAccountModal.days_until_expiration', { count: fmtNumber(grant.daysLeft) })}</span>
      )}
      {note && <span>{note}</span>}
    </div>
  )
}

function BonusCredits({ grants, currency }: { grants: KiroBonusCreditGrant[]; currency?: string }) {
  if (grants.length === 0) return null

  return (
    <section className="rounded-lg border border-border" aria-labelledby="kiro-bonus-credits-title">
      <div className="flex items-center gap-2 border-b border-border px-3 py-2.5 text-[12px] font-medium text-text">
        <Gift className="lucide-inline text-accent" />
        <span id="kiro-bonus-credits-title">{i18nT('app.bonus_credits')}</span>
      </div>
      <div className="divide-y divide-border px-3">
        {grants.map((grant, index) => {
          const remaining = Math.max(grant.total - grant.used, 0)
          return (
            <div key={`${grant.name}-${index}`} className="py-2.5">
              <div className="flex flex-wrap items-baseline justify-between gap-x-4">
                <span className="min-w-0 break-words text-[12px] font-medium text-text">
                  {grant.name}
                </span>
                {!grantMoney(grant, currency) && (
                  <span className="text-[12px] font-semibold text-text">
                    {i18nT('components.kiroAccountModal.remaining_credit_balance', {
                      count: formatCredits(remaining),
                    })}
                  </span>
                )}
              </div>
              <div className="mt-1"><GrantLine grant={grant} currency={currency} /></div>
            </div>
          )
        })}
      </div>
    </section>
  )
}

/** `CrewAccountNote`'s notice for a failed read of who this tab is, with Try again. */
function AccountReadFailed({ message, testId, retry, handoff, onClose }: {
  message: string
  testId: string
  retry: () => Promise<unknown>
  handoff: boolean
  onClose?: () => void
}) {
  return (
    <ErrorNotice
      className="mt-2 w-full text-left"
      impact="minor"
      message={message}
      askAgent={handoff}
      onHandoff={handoff ? onClose : undefined}
      testId={testId}
      actions={(
        <Btn type="button" onClick={() => { void retry() }}>
          {i18nT('components.agentImportFlow.try_again')}
        </Btn>
      )}
    />
  )
}

/** Under a named Kiro account, for a Shared Crew teammate: the account is the
 *  Crew's sign-in, the same for every viewer, not the teammate's own. A failed
 *  owner check says so with a retry, and so does a teammate's failed principal
 *  read, which leaves the nav's account circle empty; `handoff` is the host's
 *  draft decision. */
export function CrewAccountNote({ handoff = false, onClose }: { handoff?: boolean; onClose?: () => void }) {
  const { notOwner, failed, retry } = useViewerIsNotOwner()
  const teammate = useTeammatePrincipal(notOwner)
  if (failed) {
    return (
      <AccountReadFailed
        message={i18nT('components.kiroAccountModal.owner_check_failed')}
        testId="kiro-account-owner-check-error"
        retry={retry}
        handoff={handoff}
        onClose={onClose}
      />
    )
  }
  if (!notOwner) return null
  return (
    <>
      <p className="mt-2 text-[12px] text-muted" data-testid="kiro-account-crew-account">
        {i18nT('components.kiroAccountModal.crew_runs_on_account')}
      </p>
      {teammate.failed ? (
        <AccountReadFailed
          message={i18nT('components.kiroAccountModal.teammate_name_failed')}
          testId="kiro-account-teammate-name-error"
          retry={teammate.retry}
          handoff={handoff}
          onClose={onClose}
        />
      ) : null}
    </>
  )
}

/** The name a reading carries (its email, else its account), or `''` with no reading. */
export function accountIdentityName(usage: KiroAccountUsage): string {
  const reading = isUsageReading(usage) ? usage : undefined
  return reading?.email || reading?.account || ''
}

export function AccountIdentity({ usage, handoff, onClose }: { usage: KiroAccountUsage; handoff?: boolean; onClose?: () => void }) {
  const [emailHidden, setEmailHidden] = usePersistedBool(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY, true)
  const toggleEmailVisibility = () => setEmailHidden(!emailHidden)

  // A reading names the user and its provider; the account-only state names
  // only the provider (its account type).
  const reading = isUsageReading(usage) ? usage : undefined
  const named = reading ?? (isAccountOnly(usage) ? usage : undefined)
  const email = reading?.email
  const account = reading?.account
  const identity = email || account
  const provider = named ? accountProviderLabel(named.accountType, reading?.startUrl) : ''

  return (
    <div className="flex flex-col items-center px-4 py-3 text-center">
      <div className="relative flex h-14 w-14 shrink-0 items-center justify-center rounded-full border border-accent/30 bg-accent/10 text-accent shadow-sm">
        {identity ? (
          <span aria-hidden="true" className="text-[17px] font-semibold tracking-[0.04em]">
            {emailInitials(identity)}
          </span>
        ) : (
          <UserRound className="h-6 w-6" strokeWidth={1.7} />
        )}
      </div>
      <div className="mt-3 min-w-0 max-w-full">
        {usage === null ? (
          <div className="flex items-center justify-center gap-2 text-[13px] text-muted">
            <Loader2 className="lucide-inline animate-spin" /> {i18nT('components.kiroAccountModal.checking_account')}
          </div>
        ) : !named || (!identity && !provider) ? (
          <div className="flex items-center justify-center gap-2 text-[13px] text-muted">
            <AlertCircle className="lucide-inline" /> {i18nT('components.kiroAccountModal.account_details_unavailable')}
          </div>
        ) : (
          <>
            {/* The block renders on a name, a provider, or both: an account
                whose whoami reports only its type (an external identity
                provider sign-in) has a provider and no name to show. */}
            {identity && (
              <div className="flex min-w-0 items-center justify-center gap-2">
                <span
                  className={`min-w-0 truncate text-[16px] font-semibold leading-6 text-text-strong transition-[filter,opacity] duration-150 ${email && emailHidden ? 'select-none blur-[5px] opacity-60' : ''}`}
                  title={email && emailHidden ? undefined : identity}
                >
                  {identity}
                </span>
                {email && (
                  <Clickable
                    onClick={toggleEmailVisibility}
                    className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-border text-muted transition-colors hover:border-accent/35 hover:bg-accent/10 hover:text-accent focus-ring-accent"
                    aria-label={i18nT(emailHidden ? 'components.kiroAccountModal.show_email' : 'components.kiroAccountModal.hide_email')}
                    title={i18nT(emailHidden ? 'components.kiroAccountModal.show_email' : 'components.kiroAccountModal.hide_email')}
                  >
                    {emailHidden ? <Eye className="lucide-inline" /> : <EyeOff className="lucide-inline" />}
                  </Clickable>
                )}
              </div>
            )}
            {provider && (
              <div className="mt-2.5 inline-flex items-center rounded-full border border-border bg-bg px-2.5 py-1 text-[12px] text-muted">
                {i18nT('app.signed_in_with', { provider })}
              </div>
            )}
            {reading?.userId && (
              <div>
                <AccountUserIdCopy userId={reading.userId} handoff={handoff} onClose={onClose} />
              </div>
            )}
            <CrewAccountNote handoff={handoff} onClose={onClose} />
          </>
        )}
      </div>
    </div>
  )
}

function UsageSkeleton() {
  return (
    <div className="flex flex-col gap-3" aria-label={i18nT('components.kiroAccountModal.checking_credit_usage')}>
      <div className="skeleton h-7 w-48 rounded-md" />
      <div className="skeleton h-2 w-full rounded-full" />
      <div className="skeleton h-20 w-full rounded-lg" />
    </div>
  )
}

/**
 * Refresh the credit reading on demand. One press asks the gateway for one
 * refresh (`POST /api/sessions/usage/refresh`: the free API, then the `/usage`
 * scrape) and the reading lands in the same `['kiro-usage']` query the top-bar
 * pill polls, so the pill updates with the modal.
 */
function useUsageRefresh() {
  const queryClient = useQueryClient()
  const [notice, setNotice] = useState<UsageRefreshNotice | null>(null)
  const [checkedAt, setCheckedAt] = useState<Date | null>(null)
  const mutation = useMutation({
    mutationFn: () => api.sessionsUsageRefresh(),
    // Never retried: the 409 the gateway sends while a refresh is already
    // running is an answer to show, not a throttle to wait out, and a retry
    // would queue a second whoami + /usage subprocess pair behind the first.
    retry: false,
    onMutate: () => setNotice(null),
    onSuccess: (res: KiroUsageRefreshResponse) => {
      const parsed = parseKiroUsagePayload(res)
      // The refreshed state replaces the pill's query whatever it is, and BEFORE
      // any outcome is classified. A terminal state (no reading, API-key auth,
      // sign-in required) and the parked scrape's payload must land too: the
      // gateway just told us what it now holds for this account, and after an
      // account switch the reading on screen is the PREVIOUS account's email
      // and balance -- leaving it there until the pill's next poll would show
      // one account's numbers under another's session.
      queryClient.setQueryData(['kiro-usage'], parsed)
      void queryClient.invalidateQueries({ queryKey: ['kiro-usage'] })
      if (res.skipped === 'scrape_parked') {
        const secs = typeof res.retry_after === 'number' ? res.retry_after : 0
        setNotice({ kind: 'parked', minutes: Math.max(1, Math.ceil(secs / 60)) })
        return
      }
      if (isAccountOnly(parsed) || parsed === 'no-limit') {
        // The sign-in (or its plan) has no balance to show. That state carries
        // its own notice and offers no Refresh, so the outcome adds nothing to it.
        return
      }
      if (!isUsageReading(parsed)) {
        // The refresh ran and still produced no plan.
        setNotice({ kind: 'failed' })
        return
      }
      if (parsed.stale) {
        // The gateway answered with its EARLIER reading, dimmed: this refresh
        // fetched nothing new. Stamping it as checked now would claim a
        // freshness the numbers do not have, so the time stays unset and the
        // outcome is reported instead, on the error surface: the refresh the
        // user asked for produced nothing new.
        setNotice({ kind: 'stale' })
        return
      }
      setCheckedAt(new Date())
    },
    onError: err => setNotice(classifyRefreshError(err)),
  })
  // A 409 means the gateway is refreshing already. Re-read the pill's query
  // once after that refresh has had time to settle, so its result shows here
  // without the user pressing again; the pill's 30 s poll covers a slower one.
  // Once that re-read has landed the "already running" notice has done its job
  // -- whatever the other refresh produced is on screen -- so it clears and
  // Refresh is offered again.
  const inFlight = notice?.kind === 'in_flight'
  useEffect(() => {
    if (!inFlight) return
    let cancelled = false
    const timer = window.setTimeout(() => {
      void queryClient.invalidateQueries({ queryKey: ['kiro-usage'] }).then(() => {
        if (!cancelled) setNotice(current => (current?.kind === 'in_flight' ? null : current))
      })
    }, IN_FLIGHT_RECHECK_MS)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [inFlight, queryClient])
  // Refresh is held while pressing it could not help: the gateway is already
  // refreshing (the notice says so; the re-read brings that result), or
  // refreshes are parked (the notice says when to try again). Pressing into
  // either would only produce the same notice again.
  const held = notice?.kind === 'in_flight' || notice?.kind === 'parked'
  return { mutation, notice, checkedAt, held }
}

function RefreshButton({
  pending,
  held,
  onClick,
  compact,
}: {
  pending: boolean
  /** Disabled without the pending look: the notice beside it says why. */
  held: boolean
  onClick: () => void
  compact: boolean
}) {
  // One verb for the one action, wherever the button sits.
  const idleLabel = i18nT('components.kiroAccountModal.refresh_balance')
  const pendingLabel = i18nT('components.kiroAccountModal.refreshing_balance')
  const shape = compact
    ? 'rounded-md border border-border bg-transparent px-2.5 py-1 text-[12px] font-medium text-muted hover:border-border-strong hover:text-text'
    : 'rounded-md bg-accent px-3 py-1.5 text-[13px] font-medium text-accent-fg hover:brightness-110'
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={pending || held}
      aria-busy={pending || undefined}
      className={`inline-flex items-center gap-1.5 self-start transition-colors disabled:cursor-default disabled:opacity-60 focus-ring-accent ${shape}`}
    >
      {pending
        ? <Loader2 className="lucide-inline animate-spin" aria-hidden="true" />
        : <RefreshCw className="lucide-inline" aria-hidden="true" />}
      {/* One label, swapped with the state, so the button is the width of the
          word it currently shows and the idle button reserves no room for the
          longer pending one. It therefore CHANGES width on press, which is the
          accepted trade. What must not come back is `transition-all` in the
          class list above: animating that resize is what left a stale copy of
          the button painted over it on mobile WebKit, and only colors
          transition now. Holding both labels in one grid cell is the other way
          to keep that residue away, and it costs the idle button the pending
          label's width in every locale. The accessible name is this same label,
          so it needs no `aria-label` to say which state the button is in. */}
      {pending ? pendingLabel : idleLabel}
    </button>
  )
}

/** The query the top bar reads the selected harness from (`agent.acp_backend`). */
const KIROCREW_CONFIG_QUERY = ['kirocrewConfig'] as const

/**
 * The harness, from the read the credits pill already holds: opening the popup
 * reuses its answer rather than refetching it under the pill. `onKas` is true
 * only for a LOADED config where something runs on KAS (`kasInUse`), Bots
 * included, so the usage read is Crew's own Kiro sign-in (the card in Settings >
 * Kiro account), never a kiro-cli login; `mainOnKas` only when the main harness
 * is that KAS, so its agents run as that sign-in too. `offered`:
 * the build offers that sign-in, which other features use whichever harness
 * runs. `signInQuery` reads that sign-in under the key the card's flow polls
 * (`KasLoginGate`); `crewSignInStored` is true when it says one is stored,
 * usable or not.
 */
function useKasHarness() {
  const cfgQuery = useQuery<AcpBackendConfig>({
    queryKey: KIROCREW_CONFIG_QUERY,
    queryFn: () => api.kirocrewConfig(),
    refetchOnMount: false,
  })
  const cfg = cfgQuery.data
  const onKas = cfg !== undefined && kasInUse(cfg)
  const mainOnKas = cfg !== undefined && onKas && configuredAcpBackend(cfg) === KIRO_SIGN_IN_BACKEND
  const offered = useKiroSignInOffered() === true
  const signInQuery = useQuery<KasLoginStatus>({
    queryKey: ['kas-login'],
    queryFn: api.kasLoginStatus,
    enabled: onKas || offered,
    refetchOnMount: false,
  })
  return { cfgQuery, onKas, mainOnKas, offered, signInQuery, crewSignInStored: signInQuery.data?.authenticated === true }
}

export function CreditUsage({
  usage,
  onClose,
  handoff = true,
  quiet = false,
}: {
  usage: KiroAccountUsage
  onClose: () => void
  handoff?: boolean
  /** No reading yet is one gray line with a small Refresh beside it, not the
   *  notice box (Settings > Kiro account, where nothing is a filled button). */
  quiet?: boolean
}) {
  const queryClient = useQueryClient()
  const refresh = useUsageRefresh()
  const { onKas, mainOnKas, signInQuery } = useKasHarness()
  // The config read failed and nothing else retries it: the shared client
  // never lets a query go stale on its own, so without this the pill would
  // say "could not read the backend setting" until a reload. Opening the
  // modal on that state is the user asking again, so ask again.
  const configUnreadable = usage === 'config-unreadable'
  useEffect(() => {
    if (configUnreadable) void queryClient.invalidateQueries({ queryKey: KIROCREW_CONFIG_QUERY })
  }, [configUnreadable, queryClient])
  const refreshButton = (compact: boolean) => (
    <RefreshButton
      pending={refresh.mutation.isPending}
      held={refresh.held}
      onClick={() => {
        // Pressing Refresh on the unreadable-config state retries BOTH reads:
        // the config that decides the surface and the balance it would show.
        if (configUnreadable) void queryClient.invalidateQueries({ queryKey: KIROCREW_CONFIG_QUERY })
        // The forecast line reads the shared Usage report; retry it too, so a
        // failed forecast read is not left behind a Refresh that cannot clear it.
        void queryClient.invalidateQueries({ queryKey: ['provider-usage'] })
        refresh.mutation.mutate()
      }}
      compact={compact}
    />
  )
  // Every refresh outcome that produced nothing new -- including the 409 the
  // gateway sends while its own refresh is running -- takes the shared error
  // surface with its agent hand-off, the same shape as the sign-in notice
  // below. The hand-off opens the chat this overlay sits over, so the modal
  // closes with it. The 409 notice additionally clears by itself once the
  // query re-read above has landed.
  const refreshNotice = refresh.notice === null
    ? null
    : (
      <ErrorNotice
        message={refreshNoticeMessage(refresh.notice)}
        askAgent={handoff}
        onHandoff={handoff ? onClose : undefined}
      />
    )
  // Only a cache that has not warmed yet (or a config read still in flight
  // behind a sign-in reading, which the hook hands over as `null`) is still
  // loading. A failed fetch and an account with no plan both have nothing
  // pending, so they get the static notice rather than a skeleton that never
  // resolves.
  if (usage === null) return <UsageSkeleton />
  if (needsSignIn(usage) && (usage === 'signin-required' ? onKas : mainOnKas)) {
    // With anything on KAS, Bots included, the read and its remedy are Crew's
    // own Kiro sign-in, not `kiro-cli login`; the link row below leads to its
    // card. Only the kiro-cli read refuses a credential (`signin-rejected`), so
    // beside a Bot that reading keeps kiro-cli's remedy below.
    // Which notice comes from that sign-in's own read: in flight is still
    // loading, and a failed read is a failure. A stored sign-in the usage read
    // could not use is a failure too. With none stored nothing failed, so that
    // is the passive notice.
    if (signInQuery.data === undefined) {
      // Not the owner: the sign-in read is refused, and the sign-in is not theirs to fix.
      if (isPermissionRefusal(signInQuery.error)) {
        return (
          <div className="flex items-center gap-2 rounded-lg border border-border bg-bg-elevated/40 p-3.5 text-[13px] text-muted" data-testid="kiro-account-owner-only">
            <Info className="lucide-inline shrink-0" aria-hidden="true" />{' '}
            {i18nT('components.kasLogin.owner_only')}
          </div>
        )
      }
      return failedWithNoData(signInQuery)
        ? (
          <ErrorNotice
            impact="partial"
            message={i18nT('components.kasLogin.sign_in_status_unavailable')}
            askAgent={handoff}
            onHandoff={handoff ? onClose : undefined}
          />
        )
        : <UsageSkeleton />
    }
    if (signInQuery.data.authenticated) {
      // Beside a Bot on KAS the main agent runs on another credential, so the
      // chat the hand-off opens can still run.
      return mainOnKas
        ? (
          <ErrorNotice
            message={i18nT('components.kiroAccountModal.credit_usage_sign_in_lapsed')}
            noHandoffReason="on KAS every agent runs as this stored Kiro sign-in, which is what the usage read could not use, so the chat the hand-off would open fails on the same credential"
          />
        )
        : (
          <ErrorNotice
            message={i18nT('components.kiroAccountModal.credit_usage_sign_in_lapsed')}
            askAgent={handoff}
            onHandoff={handoff ? onClose : undefined}
          />
        )
    }
    // None stored. A credential the usage API refused is still a failed read,
    // so it takes the error notice below.
    if (usage === 'signin-required') {
      return (
        <div className="flex items-center gap-2 rounded-lg border border-border bg-bg-elevated/40 p-3.5 text-[13px] text-muted">
          <Info className="lucide-inline shrink-0" aria-hidden="true" />{' '}
          {i18nT('components.kiroAccountModal.credit_usage_sign_in_to_see')}
        </div>
      )
    }
  }
  // The two FAILURE states take the shared error surface and its agent
  // hand-off: an expired sign-in (the one unreadable state the user can act
  // on) and a fetch that failed with nothing cached. That hand-off opens the
  // chat this overlay sits over, so the modal closes with it — a hand-off the
  // user cannot see reads as a dead button. The remaining states report a
  // configuration the account is in rather than a failure to recover from, so
  // they stay on the passive notice.
  if (needsSignIn(usage)) {
    return (
      <ErrorNotice
        // On KAS a refused credential was read and the usage API was asked, so
        // it takes the sentence that says the sign-in is no longer valid; the
        // link below leads to the sign-in. Elsewhere the remedy stays kiro-cli.
        message={i18nT(usage === 'signin-rejected' && mainOnKas
          ? 'components.kiroAccountModal.credit_usage_sign_in_lapsed'
          : 'components.kiroAccountModal.credit_usage_signin_required')}
        askAgent={handoff}
        onHandoff={handoff ? onClose : undefined}
      />
    )
  }
  // The account-only state is a sign-in whose balance cannot be tied to the
  // user (an external identity provider sign-in names its provider and no
  // user). That holds until the sign-in changes, so it is a configuration the
  // account is in, not a failure: the passive notice, and no Refresh, since
  // another read of the same sign-in answers the same.
  if (usage === 'api-key' || usage === 'api-key-no-credits') {
    // Same passive shape as the account-only notice, and for the same reason:
    // the key stays in place until the user removes it, so another read answers
    // the same and there is no failure to recover from. It must be said, though:
    // these chats bill the key's account, not any login named here.
    return (
      <div className="flex items-center gap-2 rounded-lg border border-border bg-bg-elevated/40 p-3.5 text-[13px] text-muted">
        <Info className="lucide-inline shrink-0" aria-hidden="true" />{' '}
        {i18nT(usage === 'api-key'
          ? 'components.kiroAccountModal.credit_usage_api_key'
          : 'components.kiroAccountModal.credit_usage_api_key_no_credits')}
      </div>
    )
  }
  if (isAccountOnly(usage)) {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-border bg-bg-elevated/40 p-3.5 text-[13px] text-muted">
        {/* An info mark, not an alert: this is how the sign-in is set up. */}
        <Info className="lucide-inline shrink-0" aria-hidden="true" />{' '}
        {/* Names the provider the badge above shows (the same mapping), so
            the notice reads as how this sign-in works rather than a fault in
            it. The gateway always sends the type for this state; the
            fallback only keeps the sentence whole if one ever arrives
            without it. */}
        {i18nT('components.kiroAccountModal.credit_usage_sign_in_type', {
          provider: accountProviderLabel(usage.accountType) || providerLabelFromWire('externalidp'),
        })}
      </div>
    )
  }
  // A plan that reports no credit limit has no balance, and re-reading it
  // answers the same: a configuration the account is in, like the state above,
  // so the same passive notice and no Refresh.
  if (usage === 'no-limit') {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-border bg-bg-elevated/40 p-3.5 text-[13px] text-muted">
        <Info className="lucide-inline shrink-0" aria-hidden="true" />{' '}
        {i18nT('components.kiroAccountModal.credit_usage_no_limit')}
      </div>
    )
  }
  if (usage === 'failed' || usage === 'config-unreadable') {
    // One notice at a time: a refresh outcome REPLACES the standing notice
    // instead of stacking under it, so the box never carries two alerts. The
    // standing notice returns once the outcome clears. `config-unreadable`
    // shares the shape: a read that failed, with the retry under it.
    const outcomeReplacesNotice = refresh.notice !== null
    return (
      <div className="flex flex-col gap-3">
        {outcomeReplacesNotice
          ? refreshNotice
          : (
            <ErrorNotice
              impact="partial"
              message={i18nT(usage === 'config-unreadable'
                ? 'components.kiroAccountModal.credit_usage_config_unreadable'
                : 'components.kiroAccountModal.credit_usage_unavailable')}
              askAgent={handoff}
              onHandoff={handoff ? onClose : undefined}
            />
          )}
        {/* Refresh sits directly under the failure it can retry. */}
        {refreshButton(false)}
        {!outcomeReplacesNotice && refreshNotice}
      </div>
    )
  }
  if (!isUsageReading(usage)) {
    // Same shape as `failed`: one notice, above the Refresh button. A refresh
    // outcome REPLACES the standing box while it shows, so the notice is in the
    // same place whichever no-reading state the modal opened in.
    const outcomeReplacesNotice = refresh.notice !== null
    if (quiet && !outcomeReplacesNotice) {
      return (
        <div className="flex items-center gap-3 text-[13px] text-muted" data-testid="kiro-credits-no-reading">
          <span>{i18nT('components.kiroAccountModal.credit_usage_not_ready')}</span>
          {canRefreshUsage(usage) && refreshButton(true)}
        </div>
      )
    }
    return (
      <div className="flex flex-col gap-3">
        {outcomeReplacesNotice
          ? refreshNotice
          : (
            <div className="flex items-center gap-2 rounded-lg border border-border bg-bg-elevated/40 p-3.5 text-[13px] text-muted">
              <AlertCircle className="lucide-inline shrink-0" />{' '}
              {/* `none` reports that no reading exists yet, not that a read failed
                  (`failed`, above, says that), so its copy names the absence and
                  the Refresh under it is the way to fill it. */}
              {i18nT('components.kiroAccountModal.credit_usage_no_reading')}
            </div>
          )}
        {/* Refresh sits directly under the notice that says there is no reading. */}
        {canRefreshUsage(usage) && refreshButton(false)}
      </div>
    )
  }

  const pct = usage.limit > 0 ? (usage.used / usage.limit) * 100 : 0
  const remaining = Math.max(usage.limit - usage.used, 0)
  const progressNow = Math.min(Math.max(usage.used, 0), Math.max(usage.limit, 0))
  // A reading of usage windows alone (no credit plan) draws only its bars, and a
  // shared pool's user with no personal limit has no balance to draw a bar for.
  const creditsShown = !usage.noLimit && (!usage.windows || usage.limit > 0)
  const addOn = usage.addOnCredits
  const addOnMoney = addOn && grantMoney(addOn, usage.currency)
  // A pack that is the whole sum, in the unit the sum is shown in, adds only its days left.
  const repeatsSum = (pack: KiroAddOnPack) =>
    pack.total === addOn?.total && (grantMoney(pack, usage.currency) === undefined) === (addOnMoney === undefined)
  const packs = (addOn?.packs ?? []).filter(pack => pack.daysLeft != null || !repeatsSum(pack))
  const otherPacks = addOn && unlistedPacks(addOn)

  return (
    <div className="flex flex-col gap-3">
      {usage.plan && <DetailRow label={i18nT('app.plan')} value={usage.plan} />}
      {usage.windows && <UsageWindows usage={usage} windows={usage.windows} />}
      {usage.windows && !creditsShown && <BonusCredits grants={usage.bonusCredits} currency={usage.currency} />}
      {usage.noLimit && (<>
        <div data-testid="kiro-credits-shared-pool">
          <div className="mb-2 flex items-baseline gap-2">
            <span className="text-2xl font-bold text-text">{fmtNumber(usage.used)}</span>
            <span className="text-sm text-muted">{i18nT('components.kiroAccountModal.credits_used_label')}</span>
          </div>
          <div className="flex items-center justify-between gap-4 text-[12px] text-muted">
            <span>{i18nT('components.kiroAccountModal.shared_pool_note')}</span>
            {usage.resets && <span>{i18nT('app.resets')} {formatResetDate(usage.resets)}</span>}
          </div>
        </div>
        {usage.bonusCredits.length > 0 && <BonusCredits grants={usage.bonusCredits} currency={usage.currency} />}
      </>)}
      {creditsShown && (<>
        <div>
          <div className="mb-2 flex items-baseline gap-2">
            <span className="text-2xl font-bold text-text">{fmtNumber(usage.used)}</span>
            <span className="text-sm text-muted">/ {fmtNumber(usage.limit)} {i18nT('app.credits')}</span>
            <span className="ml-auto rounded-md bg-accent px-2 py-0.5 text-[12px] font-medium text-accent-fg">
              {fmtPercent(pct / 100)}
            </span>
          </div>
          <div
            role="progressbar"
            aria-label={i18nT('components.kiroAccountModal.kiro_credit_usage')}
            aria-valuemin={0}
            aria-valuemax={Math.max(usage.limit, 0)}
            aria-valuenow={progressNow}
            className="h-2 w-full overflow-hidden rounded-full bg-border"
          >
            <div
              className="h-full rounded-full bg-accent transition-all"
              style={{ width: `${Math.min(Math.max(pct, 0), 100)}%` }}
            />
          </div>
          <div className="mt-2 flex items-center justify-between gap-4 text-[12px] text-muted">
            <span>
              {i18nT('components.kiroAccountModal.remaining_credit_balance', {
                count: fmtNumber(remaining),
              })}
            </span>
            {usage.resets && <span>{i18nT('app.resets')} {formatResetDate(usage.resets)}</span>}
          </div>
          <CreditForecastLine usage={usage} onClose={onClose} handoff={handoff} />
        </div>
        <div className="rounded-lg border border-border px-3">
          <DetailRow label={i18nT('app.overage_used')} value={`${fmtNumber(usage.overage)} ${i18nT('app.credits')}`} />
          {usage.overageRate != null && (
            <DetailRow
              label={i18nT('app.overage_rate')}
              value={i18nT('components.kiroAccountModal.overage_rate_value', {
                rate: fmtCurrency(usage.overageRate),
              })}
            />
          )}
          {usage.costUsd != null && (
            <DetailRow
              label={i18nT('components.kiroAccountModal.estimated_overage_cost')}
              value={fmtCurrency(usage.costUsd)}
            />
          )}
        </div>
        {usage.bonusCredits && <BonusCredits grants={usage.bonusCredits} currency={usage.currency} />}
      </>)}
      {addOn && (
        <div className="rounded-lg border border-border px-3" data-testid="kiro-credits-add-on">
          <DetailRow
            label={i18nT('components.kiroAccountModal.additional_credits')}
            value={addOnMoney
              ? i18nT('components.kiroAccountModal.used_credits', addOnMoney)
              : i18nT('components.kiroAccountModal.additional_credits_value', {
                  left: fmtNumber(addOn.left),
                  total: fmtNumber(addOn.total),
                })}
          />
          {packs.length > 0 && (
            <div className="flex flex-col gap-1.5 py-2.5" data-testid="kiro-credits-add-on-packs">
              {packs.map((pack, i) => <GrantLine key={i} grant={pack} currency={usage.currency} showUsed={!repeatsSum(pack)} />)}
              {otherPacks && <GrantLine grant={otherPacks} currency={usage.currency} note={i18nT('components.kiroAccountModal.other_add_on_credits')} />}
            </div>
          )}
        </div>
      )}
      {usage.creditPool && (
        <div className="rounded-lg border border-border px-3 pb-2" data-testid="kiro-credits-organization-pool">
          <DetailRow
            label={i18nT('components.kiroAccountModal.organization_pool')}
            value={usage.creditPool.total != null
              ? i18nT('components.kiroAccountModal.organization_pool_value', {
                used: fmtNumber(usage.creditPool.used),
                total: fmtNumber(usage.creditPool.total),
              })
              : i18nT('components.kiroAccountModal.organization_pool_used', {
                used: fmtNumber(usage.creditPool.used),
              })}
          />
          {usage.creditPool.total != null && (
            <div
              role="progressbar"
              aria-label={i18nT('components.kiroAccountModal.organization_pool')}
              aria-valuemin={0}
              aria-valuemax={usage.creditPool.total}
              aria-valuenow={Math.min(usage.creditPool.used, usage.creditPool.total)}
              className="h-1.5 w-full overflow-hidden rounded-full bg-border"
            >
              <div
                className="h-full rounded-full bg-accent"
                style={{ width: `${Math.min((usage.creditPool.used / usage.creditPool.total) * 100, 100)}%` }}
              />
            </div>
          )}
        </div>
      )}
      {/* A compact Refresh beside every reading, with when this session last
          refreshed it. A dimmed (stale) reading says so plainly: the gateway is
          showing an earlier value because its latest refresh returned none.
          While the stale-refresh notice below states that same fact, this line
          yields to it -- one statement, not two. */}
      <div className="flex items-center justify-between gap-3 text-[12px] text-muted">
        <span>
          {refresh.checkedAt
            ? i18nT('components.kiroAccountModal.balance_checked_at', { time: fmtTime(refresh.checkedAt) })
            : usage.stale && refresh.notice?.kind !== 'stale'
              ? i18nT('components.kiroAccountModal.balance_may_be_stale')
              : null}
        </span>
        {refreshButton(true)}
      </div>
      {refreshNotice}
      {creditsShown && (
        <p className="text-[11px] leading-relaxed text-muted">
          {i18nT('components.kiroAccountModal.usage_scope')}
        </p>
      )}
    </div>
  )
}

/**
 * The way from this popup to Sign out and Switch account. This popup is where
 * people look for account actions, but the actions live on the Kiro sign-in
 * card in Settings > Kiro account, so this links there instead of carrying a
 * second copy of the sign-in flow. The link rings the card, the same deep link
 * the chat's "Sign in to Kiro" row uses. The label names
 * Settings and the icon is an arrow: pressing it moves, it signs nothing out.
 *
 * Shown on a LOADED config where something runs on KAS (`kasInUse`) or the
 * build offers Kiro sign-in. That card signs out Crew's own Kiro sign-in, the
 * account this popup names wherever anything runs on KAS, Bots included. Where
 * nothing does it names the kiro-cli login, which the card cannot touch, so the
 * label names only the Kiro account page. Where only Bots run on KAS the main
 * agents run on another credential the card does not switch, so the label names
 * the Bots' sign-in. On a KAS main with Crew's sign-in empty there is nothing to sign out,
 * so the label then offers only the switch, which that card's sign-in does
 * perform. With no usable sign-in at all (`signin-required`) the label offers
 * the sign-in itself. A failed config read says so here rather than dropping
 * the link silently.
 */
function SignInSettingsLink({ onClose, usage }: { onClose: () => void; usage: KiroAccountUsage }) {
  const openKiroSignIn = useOpenKiroSignIn()
  // Crew's sign-in stored: the card can sign that account out or switch it. Not
  // stored (or not yet known): no sign-out can be promised, but signing in there
  // DOES switch the account agents run as -- so the label promises only the
  // switch.
  const { cfgQuery, onKas, mainOnKas, offered, signInQuery, crewSignInStored } = useKasHarness()
  // A Shared Crew teammate: signing the Crew in or out is the Crew's owner's.
  const { notOwner } = useViewerIsNotOwner()
  if (cfgQuery.data === undefined) {
    // `config-unreadable` already carries this failure in the usage box above.
    if (!failedWithNoData(cfgQuery) || usage === 'config-unreadable') return null
    return (
      <ErrorNotice
        variant="inline"
        askAgent
        onHandoff={onClose}
        message={i18nT('components.kiroAccountModal.sign_out_link_config_unreadable')}
        testId="kiro-account-sign-in-settings-error"
      />
    )
  }
  if (!onKas && !offered) return null
  return (
    <button
      type="button"
      // Through the page's leave guard: a refused leave (an unsaved draft the
      // user keeps) leaves both the popup and the route as they are.
      onClick={() => openKiroSignIn(onClose)}
      className="inline-flex cursor-pointer items-center gap-1 text-[12px] text-accent hover:underline focus-ring-accent"
      data-testid="kiro-account-sign-in-settings"
    >
      {i18nT(!onKas || notOwner || isPermissionRefusal(signInQuery.error)
        // Not the owner: the page holds no sign-in action for them, so the link only names it.
        ? 'components.kiroAccountModal.kiro_account_in_settings'
        : !mainOnKas
        ? 'components.kiroAccountModal.bots_sign_in_in_settings'
        : needsSignIn(usage)
          ? 'components.kiroAccountModal.sign_in_in_settings'
          : crewSignInStored
            ? 'components.kiroAccountModal.sign_out_or_switch'
            : 'components.kiroAccountModal.switch_in_settings')} <ArrowRight className="lucide-inline" aria-hidden="true" />
    </button>
  )
}

export default function KiroAccountModal({ open, onClose, usage }: KiroAccountModalProps) {
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={<span className="flex items-center gap-2"><Coins className="lucide-inline" /> {i18nT('components.kiroAccountModal.kiro_account')}</span>}
      maxWidth={460}
    >
      <div className="flex flex-col gap-4">
        <AccountIdentity usage={usage} handoff onClose={onClose} />
        <CreditUsage usage={usage} onClose={onClose} />
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <SignInSettingsLink onClose={onClose} usage={usage} />
          <ManageKiroAccountLink />
        </div>
      </div>
    </Modal>
  )
}
