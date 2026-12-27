import { useCallback, useSyncExternalStore } from 'react'
import { useQuery, useQueryClient, type QueryState } from '@tanstack/react-query'
import { api } from '../api/client'
import {
  isUsagePauseState,
  parseKiroUsagePayload,
  kiroUsageRefetchInterval,
  unwrapUsagePauseState,
  type KiroUsageState,
} from '../api/kiroUsage'
import { isKiroHarness, kasInUse, type AcpBackendConfig } from '../api/acpBackend'
import type { KiroAccountNoReading, KiroAccountUsage, KiroAccountUsageWithoutPause } from '../components/KiroAccountModal'
import { failedWithNoData, failedWithNoReading } from '../api/queryState'
import { noteKiroAccount } from '../providers/adapters/acp'

const KIRO_USAGE_KEY = ['kiro-usage']

/** The reading the last settled usage read left: `failed` when it holds none
 *  and an error settled after it, else the reading (`null` while warming). */
export function settledKiroUsage(state: QueryState<KiroUsageState> | undefined): KiroUsageState | 'failed' {
  if (!state) return null
  if (failedWithNoReading(state)) return 'failed'
  return state.data ?? null
}

/**
 * The Kiro credit reading one derivation serves: the capsule's credits segment,
 * the account modal it opens, and the Credits section of Settings -> Kiro
 * account. Reads only; the modal's open state and the sign-in prompt are
 * {@link useKiroUsageReadout}'s.
 */
export function useKiroAccountReading() {
  // Kiro CLI monthly credit usage. /api/sessions/usage TRIGGERS the background
  // `kiro-cli /usage` fetch AND returns the cached result, so the pill is
  // self-sufficient on any page. Month-to-date total = credits_used, which the
  // backend already sets to the TRUE total (covered + overage). Do NOT add
  // credits_covered on top — that double-counts the in-plan portion and is the
  // bug that rendered a capped 10K plan as "20.0K". Returns null until the
  // background cache warms.
  //
  // The failure is read alongside `data` because `data` alone cannot tell "the
  // backend cache has not warmed yet" (null) apart from "the request failed"
  // (undefined) — both are falsy. Without it a failing endpoint renders as a
  // spinner that never resolves, since the refetch keeps retrying forever.
  const queryClient = useQueryClient()
  useQuery<KiroUsageState>({
    queryKey: KIRO_USAGE_KEY,
    // This observer only drives the poll. The shell and Settings call this hook,
    // so a notification here re-renders the whole dashboard. What they render
    // is read below from the settled state, which changes only when the
    // reading does.
    notifyOnChangeProps: [],
    // The parser is shared with the account modal's Refresh button, which
    // writes its POST result into this same query: one normalization for both.
    // This poll is also how the browser learns of a `kiro-cli login` to another
    // account: the model list cached for the previous one is dropped and re-read.
    queryFn: () =>
      api.sessionsUsage().then(d => {
        if (noteKiroAccount(d?.account)) void queryClient.resetQueries({ queryKey: ['available-models'] })
        return parseKiroUsagePayload(d)
      }),
    // The GET warms the gateway's cache in the background, so a reopen hits an
    // empty cache (`null`) and, before kiro-cli readiness is verified, a 503 the
    // query surfaces as an error. Poll fast while the state is unsettled so the
    // pill fills in a couple of seconds instead of waiting a full interval for
    // each of those reads; drop to the steady cadence once a reading (or a
    // terminal state) lands.
    refetchInterval: (query) =>
      kiroUsageRefetchInterval(
        query.state.data ?? null,
        query.state.status === 'error',
        query.state.dataUpdateCount + query.state.errorUpdateCount,
        query.state.errorUpdateCount,
      ),
  })
  // The last SETTLED outcome, never `isError`: each poll of a data-less failed
  // read clears its error and goes back to `pending` until it fails again, so
  // `isError` flipped twice per poll and re-rendered every consumer with a
  // spinner in between. The snapshot is the parsed reading (kept by reference
  // while unchanged) or a string, so an unchanged poll re-renders nothing.
  const kiroUsageSettled = useSyncExternalStore(
    useCallback(onChange => queryClient.getQueryCache().subscribe(onChange), [queryClient]),
    () => settledKiroUsage(queryClient.getQueryState<KiroUsageState>(KIRO_USAGE_KEY)),
  )
  // ONE derivation feeds both the capsule segment and the account modal, so the
  // drill-in can never report a different state from the pill that opened it —
  // the modal spinning on "checking account" behind a pill that already says
  // "unavailable" is the same falsy-collapse defect one level down.
  // The `none` dash is a Kiro-account surface: kiro-cli, its KAS relay and a
  // Bot on KAS all run on the Kiro account, so "no reading yet; open to
  // refresh" has a balance behind it. Where none of them runs, the same
  // `available: false` means no Kiro account runs agents here, so there is no
  // balance to read and the segment stays hidden. Read POSITIVELY off the
  // config, never as "not claude": an unloaded config renders no dash.
  const kirocrewCfgQuery = useQuery<AcpBackendConfig>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const { data: kirocrewCfg, isSuccess: kirocrewCfgLoaded } = kirocrewCfgQuery
  const kiroCreditSurface = isKiroHarness(kirocrewCfg)
  // A Bot on KAS beside another main spends the account the usage read answers
  // for, so its no-balance readings have a balance behind them too.
  const kiroAccountSpent = kiroCreditSurface || (kirocrewCfg !== undefined && kasInUse(kirocrewCfg))
  // "The config read failed" must survive its own retry: a data-less errored
  // query goes back to `pending` (error cleared) for the whole refetch, and
  // reading `isError` alone would drop the segment to the hidden non-Kiro shape
  // for that second, then bring it back. The last SETTLED outcome is what
  // counts: no data ever arrived and an error has -- so until data lands, the
  // read is failed, in flight or not.
  const kirocrewCfgFailed = failedWithNoData(kirocrewCfgQuery)
  // `config-unreadable`: the gateway holds no reading (`none`) or asks for a
  // sign-in (`signin-required`) AND the config read that decides whether this
  // is a Kiro harness FAILED. Neither "no plan" nor "not a Kiro harness" is
  // established, so the segment must not collapse into the hidden non-Kiro case
  // (that is a verdict; this is a failed read): it renders its own dash, and the
  // modal behind it retries the config read. A `signin-required` reading joins
  // it because without the config which sign-in it came from (kiro-cli's or
  // Crew's) is unknown, so no remedy can be named. For the same reason, while
  // that read has not landed yet a `signin-required` reading is still loading
  // (`null`). `signin-rejected` comes only from the kiro-cli read, so its remedy
  // is known and it keeps its own state.
  const settledPause = isUsagePauseState(kiroUsageSettled) ? kiroUsageSettled.usagePause : undefined
  const settledUsage = unwrapUsagePauseState<KiroAccountUsageWithoutPause>(kiroUsageSettled)
  const derivedUsageState: KiroAccountUsageWithoutPause = (settledUsage === 'none' || settledUsage === 'signin-required') && kirocrewCfgFailed
    ? 'config-unreadable'
    : settledUsage === 'signin-required' && kirocrewCfg === undefined
      ? null
      : settledUsage
  const kiroUsageState: KiroAccountUsage = settledPause && derivedUsageState !== null
    ? { usagePauseState: true, state: derivedUsageState as KiroAccountNoReading, usagePause: settledPause }
    : derivedUsageState
  // The states with NOTHING TRUE TO SHOW: a usage read that produced no
  // reading, where nothing here spends the Kiro account (`kiroAccountSpent`).
  // Whether this surface EXISTS is the HARNESS's verdict; the reading only
  // decides what it shows -- so a read that produced nothing must not resurrect
  // a segment the harness has already ruled out.
  //
  // `failed` belongs here with `none`. Where nothing runs on the Kiro account
  // the read fails BY CONSTRUCTION: `GET /api/sessions/usage` is refused with 503
  // `kiro_prerequisite_required` whenever the kiro-cli readiness latch is not
  // verified-ready, which is the STANDING state of an install that runs another
  // harness and never signs kiro-cli in. The gate refuses before the handler can
  // answer `available: false`, so the state is always `failed`, never `none`.
  //
  // `signin-required` is NOT one of these: it keeps its dash everywhere. Beside
  // a Bot on KAS off a Kiro main (`signInRequiredBesideBot`) the readout alone
  // may offer "Sign in to Kiro" in its place, which the header draws first
  // (kiroUsageReadout.tsx).
  //
  // `config-unreadable` (a `none` or `signin-required` reading whose config read
  // failed) is deliberately NOT one of these: the config read itself failed, so
  // "not a Kiro harness" was never established.
  //
  // The two no-reading states need DIFFERENT evidence, which is why this is not
  // one `||`. `none` is a payload the gateway sent, so an unloaded config
  // already hides it (`kiroAccountSpent` is false without one). `failed` is the
  // absence of an answer, so hiding it demands a SETTLED verdict: while the
  // config is unread, a dash the user can open beats silently dropping the only
  // surface that reports the failure.
  const usageSegmentHidden = derivedUsageState === 'none' || derivedUsageState === 'api-key' || derivedUsageState === 'api-key-no-credits'
    ? !kiroAccountSpent
    : derivedUsageState === 'failed'
      ? kirocrewCfgLoaded && !kiroAccountSpent
      : false
  // Off a Kiro main only a Bot on KAS spends the account, so only there is this
  // reading a read of Crew's own sign-in.
  const signInRequiredBesideBot = derivedUsageState === 'signin-required' && kirocrewCfgLoaded && !kiroCreditSurface && kiroAccountSpent
  // The modal only CLOSES on a settled verdict. A modal opened while the cache
  // was warming would otherwise be left over a pill that has just disappeared,
  // with nothing under it to refresh -- but an unloaded config is a pending
  // state, not a verdict, so it hides the dash without closing the modal.
  const pillHidden = kirocrewCfgLoaded && usageSegmentHidden
  // The Credits section of Settings -> Kiro account: the phone's only view of
  // the account and its balance -- the readout capsule that carries the desktop
  // credits segment is not rendered on the phone (docs/narrow-viewport.md). On
  // a Kiro harness it is always there (its Refresh is how an empty reading gets
  // filled). On any other harness it appears only for a reading the desktop
  // segment would show (`pillHidden` is the segment's own derivation) and never
  // for the warming `null` -- the desktop paints a spinner there and takes it
  // back if the cache settles on `none`, which for a section would blink in and out.
  const kiroAccountEntry = kiroCreditSurface || (derivedUsageState !== null && !pillHidden)
  return { kiroUsageState, usageSegmentHidden, pillHidden, kiroAccountEntry, signInRequiredBesideBot }
}

