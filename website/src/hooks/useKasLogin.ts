import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  api,
  type KasLoginDeviceSession,
  type KasLoginLoopbackSession,
  type KasLoginStatus,
} from '../api/client'
import { ApiError, apiErrorCode, apiErrorField, isPermissionRefusal } from '../api/apiError'
import { parseKiroUsagePayload } from '../api/kiroUsage'
import { clearCachedModels } from '../providers/adapters/acp'
import { RELAY_VIEWER_CREWS_KEY, closeRelayCrews } from './useRelayViewerCrews'
import type { KasLoginProvider } from '../components/kasProviderLabel'
import { i18nT } from '../i18n/t'
import { setHiddenProfiles } from '../lib/hiddenProfilesNotice'
import { isUntaggedPodLinkHost } from '../lib/loopbackHost'
import { BrowserNotLocalError, browserReaches } from '../utils/browserReach'
import { forgetCompanySignIn, rememberCompanySignIn, sameCompanyPortal } from '../utils/companySignIn'

/**
 * The one cache entry every Kiro sign-in surface reads the stored sign-in
 * under: the flow, the Settings card, the app-level notice and the chat's
 * sign-in prompt. A sign-in, sign-out or switch landing in one re-reads it for
 * all of them.
 */
export const KAS_LOGIN_STATUS_KEY = ['kas-login'] as const

// Device-flow poll cadence. The auth service does not return a per-provider
// interval, so we poll at the flow's default (kiro-cli uses 5s).
const DEVICE_POLL_INTERVAL_MS = 5_000
// Loopback poll cadence: the listener is in-process on this machine, so a tight
// poll is free and the app opens within a couple of seconds of the redirect.
const LOOPBACK_POLL_INTERVAL_MS = 2_000
// How often the flow re-reads the stored sign-in while it is mounted.
const STATUS_POLL_INTERVAL_MS = 30_000

// Extra begin fields: the `idc` provider needs the company's IAM Identity Center
// access-portal URL (plus an optional region); `external_idp` (the organization
// sign-in) takes an optional work e-mail domain OR Kiro start URL the portal uses
// to find the organization, plus the optional region its Kiro profile lives in.
// Other providers send none.
export type KasLoginExtra = {
  start_url?: string
  region?: string
  external_idp_domain?: string
  external_idp_start_url?: string
}

// Why a loopback attempt degraded to the device code. `unreached` is a timeout,
// a busy port or the user's own switch; the rest are the code of a failed poll,
// which means the browser did come back.
export type KasLoginFellBack =
  | 'unreached'
  | 'loopback_wrong_address'
  | 'loopback_exchange_failed'
  | 'loopback_failed'
  | 'account_refused'

// `extra` keeps Company SSO's start URL and region, so Start over can begin the
// same sign-in again without the form.
export type ActiveSession = { provider: KasLoginProvider; extra?: KasLoginExtra } & (
  | ({ kind: 'device' } & KasLoginDeviceSession)
  | ({ kind: 'loopback' } & KasLoginLoopbackSession)
)

/** The `reason` a begin refusal's JSON body names (the start-URL rule it broke), or ''. */
export function refusalReason(err: unknown): string {
  if (!(err instanceof ApiError)) return ''
  try {
    const reason = (JSON.parse(err.body || '{}') as { reason?: unknown }).reason
    return typeof reason === 'string' ? reason : ''
  } catch {
    return ''
  }
}

/** A failed sign-in request's text: for a proxy Kiro Crew cannot use, what to set
 *  and, when the gateway could read its address, which proxy it is, in the user's
 *  language. Anything else keeps the gateway's own words. */
export function signInErrorText(err: Error): string {
  if (apiErrorCode(err) !== 'proxy_unsupported') return err.message
  const step = i18nT('components.kasLogin.proxy_unsupported_body')
  const proxy = apiErrorField(err, 'proxy')
  return proxy ? `${step} ${i18nT('components.kasLogin.proxy_unsupported_address', { proxy })}` : step
}

/** A company sign-in whose own poll answered authorized confirms its pair:
 *  remembered for the next form, and marked so it fills ahead of the gateway's
 *  default. A cancel that finds some credential stored does not count: that
 *  credential may be another sign-in's. */
function rememberLandedCompanySignIn(landed: ActiveSession | null): void {
  if (landed?.provider !== 'idc' || !landed.extra?.start_url) return
  rememberCompanySignIn(landed.extra.start_url, landed.extra.region ?? '', { confirmed: true })
}

/** True when this page is itself served from a loopback address: without that, no
 *  portal redirect to `http://localhost:<port>` reaches the gateway. An SSH forward
 *  passes this too, so each sign-in also asks its listener (`browserReaches`). */
function browserOnLoopback(): boolean {
  const h = window.location.hostname
  return (
    h === 'localhost' || h === '127.0.0.1' || h === '[::1]' || h === '::1'
    || isUntaggedPodLinkHost(h, window.location.port)
  )
}

/** A Work account begin that names no organization: a code cannot start from it. */
function needsLookup(provider: KasLoginProvider | undefined, extra?: KasLoginExtra): boolean {
  return provider === 'external_idp' && !extra?.external_idp_domain && !extra?.external_idp_start_url
}

/** The begin-loopback `loopback_unavailable`: "take the device flow", not an error to
 *  display. Any other refusal is one, a sign-out during the begin (also a 409) included.
 *  The message text is only a fallback for a transport that lost the body. */
export function isLoopbackUnavailable(err: unknown): boolean {
  const code = apiErrorCode(err)
  if (code) return code === 'loopback_unavailable'
  return /loopback_unavailable/.test(String((err as { message?: string })?.message ?? err))
}

/** The poll codes of a browser sign-in that a code would not finish either: the token
 *  cannot be saved, the organization's own rule blocks Kiro, Kiro gives this company
 *  sign-in no profile, or the time to pick one ran out. A failed profile lookup is none:
 *  Kiro may take the token a code gives. */
export function isDeadEnd(code: string | undefined): boolean {
  return ['token_store_failed', 'organization_blocked', 'no_kiro_profile', 'profile_choice_expired'].includes(code ?? '')
}

/** Open the portal in a new tab. Popup blockers may refuse; the wait screen
 *  keeps an explicit "open again" button for exactly that case. */
export function openAuthTab(url: string): void {
  try {
    window.open(url, '_blank', 'noopener,noreferrer')
  } catch {
    /* blocked or headless: the wait screen's button is the fallback */
  }
}

/**
 * The stored Kiro sign-in, read under the shared key. `poll` re-reads it on
 * that interval; leave it off to observe what another surface reads.
 */
export function useKasLoginStatus({ enabled = true, poll }: { enabled?: boolean; poll?: number } = {}) {
  return useQuery<KasLoginStatus, Error>({
    queryKey: KAS_LOGIN_STATUS_KEY,
    queryFn: api.kasLoginStatus,
    enabled,
    // React Query re-reads a failed read with no data on EVERY mount, and the
    // card swaps its spinner for the flow (a new reader) on each failure, so a
    // failed read would loop mount -> read -> spinner -> failure -> mount.
    retryOnMount: false,
    // A refusal (not the owner) gives the same answer every time, and each ask
    // writes another denial row to the security event log: it is not polled again.
    ...(poll ? { refetchInterval: (query: { state: { error: unknown } }) => (isPermissionRefusal(query.state.error) ? false : poll) } : {}),
  })
}

/**
 * Drops what the dashboard cached for the account that was signed in, once a
 * sign-in or a profile change has landed.
 */
export function useSignInCacheReset() {
  const queryClient = useQueryClient()
  // The model list belongs to the account: on the KAS bundle route the gateway
  // forgets the previous account's catalog the moment a sign-in lands, and
  // `['available-models']` is refetched only on a session spawn (global
  // `staleTime: Infinity`), so without this the picker keeps showing the
  // previous account's models and prices. Drop localStorage first, then reset,
  // the same pair the Agent Harness switch uses.
  return useCallback(() => {
    clearCachedModels()
    void queryClient.resetQueries({ queryKey: ['available-models'] })
    // The usage reading names the previous account too (the Kiro sign-in card
    // shows its e-mail): drop it rather than show that name, then ask the gateway
    // for a fresh one. A plain re-read is not enough: the GET serves its cached
    // "sign in" marker while it refreshes in the background, and the top bar's
    // next poll is 30 s away, so the bar kept saying "no active Kiro sign-in".
    // A refresh already running (409) or refused falls back to the re-read.
    // The top bar polls this key: a GET in flight when the sign-in lands read
    // the previous account, and one sent during the refresh read the gateway
    // before it settled. Cancel any such GET before each write, or its answer
    // arrives after ours and puts the old reading back until the next poll.
    void (async () => {
      await queryClient.cancelQueries({ queryKey: ['kiro-usage'] })
      queryClient.setQueryData(['kiro-usage'], null)
      let res: Awaited<ReturnType<typeof api.sessionsUsageRefresh>>
      try {
        res = await api.sessionsUsageRefresh()
      } catch {
        void queryClient.invalidateQueries({ queryKey: ['kiro-usage'] })
        return
      }
      await queryClient.cancelQueries({ queryKey: ['kiro-usage'] })
      queryClient.setQueryData(['kiro-usage'], parseKiroUsagePayload(res))
    })()
    // A switch can keep every status field unchanged while replacing the account.
    void queryClient.invalidateQueries({ queryKey: ['kas-login-sources'] })
    // The gateway's "would a new chat need a sign-in" answer and whether the key
    // or the stored sign-in is used ride on the engine status. Beside a Bot off a
    // Kiro Agent main nothing polls it, so a sign-in that landed under a cancel
    // would leave the key header standing.
    void queryClient.invalidateQueries({ queryKey: ['kas-bundle'] })
    // A hosted voice provider reports "needs a sign-in" through this query.
    void queryClient.invalidateQueries({ queryKey: ['sttConfig'] })
    // Team Crews are listed for the account: the new one's list, not the old one's.
    void queryClient.resetQueries({ queryKey: RELAY_VIEWER_CREWS_KEY })
    // The Remote Crew launch form picks a new Crew's sign-in from this account.
    void queryClient.resetQueries({ queryKey: ['cloud-identity'] })
  }, [queryClient])
}

/**
 * The Kiro sign-in flow's state and actions, with no rendering: read the
 * stored sign-in, start a browser (loopback) or device-code sign-in, poll it,
 * fall back from loopback to the device code, cancel it, and land the result.
 * Every sign-in surface renders from this one hook, so the flow's state
 * machine has exactly one copy.
 */
export function useKasLoginFlow({ startInReauth = false }: { startInReauth?: boolean } = {}) {
  const queryClient = useQueryClient()
  // The sign-in in flight, tagged by transport. `loopback` means the gateway is
  // listening on a local port for the portal's redirect; `device` means the user
  // confirms a code. Null whenever the chooser owns the screen.
  const [session, setSession] = useState<ActiveSession | null>(null)
  // Set when a loopback attempt degraded to the device flow, so the code screen
  // can say why it appeared instead of the promised no-typing sign-in.
  const [fellBack, setFellBack] = useState<KasLoginFellBack | false>(false)
  // True while the user is replacing a signed-in identity from the embedded
  // card: the chooser renders over a still-authenticated status, and the next
  // credential to land supersedes the stored one. Cleared when the poll answers
  // authorized (the status re-read then shows the new account) or on cancel.
  const [reauth, setReauth] = useState(startInReauth)
  // Read by the authorized effect below without re-running it on every toggle.
  const reauthRef = useRef(reauth)
  reauthRef.current = reauth
  // Set when a switch's new credential landed but the previous slot could not
  // be removed (`previous_identity_not_removed`): the old account still takes
  // precedence, and the signed-in view must say so until the user acts.
  const [replaceWarning, setReplaceWarning] = useState(false)
  // True from the moment the user abandons a login until the gateway has
  // acknowledged the cancel and the status has been re-read. The waiting screen
  // stays up with its transition buttons disabled, so no second login can be
  // started while the first is still being unwound.
  const [settling, setSettling] = useState(false)
  // A cancel (or the status read after it) that failed used to leave the
  // waiting screen up with no explanation — buttons re-enabled, nothing said.
  // Held here and rendered on that screen; cleared by the next attempt.
  const [settleError, setSettleError] = useState('')
  // The login a signed-in status dropped whose cancel did not settle: the
  // gateway keeps it open, so the signed-in view says so and offers a retry.
  const [unsettledLoginId, setUnsettledLoginId] = useState<string | null>(null)
  const statusQuery = useKasLoginStatus({ poll: STATUS_POLL_INTERVAL_MS })
  // A flow that goes away (its dialog closed) with a login still pending cancels
  // it, so no unwatched poll is left to land a credential later.
  const pendingLogin = useRef<string | null>(null)
  pendingLogin.current = session?.login_id ?? null
  // Set once the flow has gone away. A begin request still in flight then returns
  // a login nobody watches: it is cancelled on arrival, and no tab or fallback opens.
  const abandoned = useRef(false)
  useEffect(() => {
    abandoned.current = false
    return () => {
      abandoned.current = true
      const loginId = pendingLogin.current
      if (loginId) void api.kasLoginCancel(loginId).catch(() => {})
    }
  }, [])
  const cancelIfAbandoned = (loginId: string): boolean => {
    if (!abandoned.current) return false
    void api.kasLoginCancel(loginId).catch(() => {})
    return true
  }

  // While replacing a signed-in identity, every begin -- first attempt or the
  // loopback→device fallback -- names the slot being replaced. The gateway
  // removes that slot only after the NEW credential has landed, so the switch
  // is real (the store resolves by slot priority, not recency: a Google sign-in
  // stored beside a still-present Identity Center entry would leave the agents
  // on the old account) and a failed or abandoned attempt leaves it untouched.
  const replaces =
    reauth && statusQuery.data?.authenticated && statusQuery.data.identity
      ? statusQuery.data.identity
      : undefined

  // The profile picked on a company sign-in's `choose_profile` step. A ref, read by
  // the poll at call time: a refetch in the same click as a state update would run
  // the previous render's queryFn and send no pick.
  const pickedProfile = useRef<string | undefined>(undefined)
  const beginDevice = useMutation({
    mutationFn: ({ provider, extra }: { provider: KasLoginProvider; extra?: KasLoginExtra }) =>
      api.kasLoginBeginDevice(provider, replaces ? { ...(extra ?? {}), replaces } : extra),
    onSuccess: (s, { provider, extra }) => {
      if (cancelIfAbandoned(s.login_id)) return
      pickedProfile.current = undefined
      setSession({ kind: 'device', provider, extra, ...s })
    },
    // AWS refused this portal: a remembered copy of it would fill the next form
    // with the same refused URL, ahead of the gateway's default.
    onError: (err, { provider, extra }) => {
      if (provider !== 'idc' || !extra?.start_url) return
      const code = apiErrorCode(err)
      if (code === 'start_url_or_region_rejected') forgetCompanySignIn(extra.start_url, extra.region ?? '')
      else if (code === 'invalid_start_url' && refusalReason(err) === 'aws_rejected') forgetCompanySignIn(extra.start_url)
    },
  })

  const beginLoopback = useMutation({
    mutationFn: async ({ provider, extra }: { provider: KasLoginProvider; extra?: KasLoginExtra }) => {
      const s = await (replaces || extra
        ? api.kasLoginBeginLoopback(provider, { ...(extra ?? {}), ...(replaces ? { replaces } : {}) })
        : api.kasLoginBeginLoopback(provider))
      if (await browserReaches(s)) return s
      // Nothing was opened, so no redirect can land: release the port and go on.
      await api.kasLoginCancel(s.login_id).catch(() => {})
      throw new BrowserNotLocalError()
    },
    onSuccess: (s, { provider, extra }) => {
      if (cancelIfAbandoned(s.login_id)) return
      // An organization sign-in can ask for a profile too: never send an earlier pick.
      pickedProfile.current = undefined
      setSession({ kind: 'loopback', provider, extra, ...s })
      openAuthTab(s.auth_url)
    },
    // 409 loopback_unavailable (busy ports, or the gateway decided against it) is
    // not a failure the user can act on: silently take the device path instead.
    // Nor is a browser on another computer: the code is simply its way, so the code
    // screen explains no switch. The organization sign-in's code needs to know the
    // organization, so without it both ask for it in the form (`needsLookup`).
    onError: (err, { provider, extra }) => {
      const remote = err instanceof BrowserNotLocalError
      if (needsLookup(provider, extra)) return
      if ((remote || isLoopbackUnavailable(err)) && !abandoned.current) {
        setFellBack(remote || refusalReason(err) === 'code_only' ? false : 'unreached')
        beginDevice.mutate({ provider, extra })
      }
    },
  })

  const pollQuery = useQuery({
    queryKey: ['kas-login-poll', session?.login_id],
    // `session!` is safe: `enabled` gates this off until a session exists.
    queryFn: () => api.kasLoginPoll(session!.login_id, pickedProfile.current),
    // Off while a cancel is settling: the id is about to become unknown, and an
    // error answer here must not read as a loopback failure to degrade from.
    enabled: !!session && !settling,
    // A transport failure stops the poll below; once the link is back it is
    // fetched again, so a sign-in finished meanwhile still lands.
    meta: { refetchAfterOutage: true },
    // Poll at the server-requested cadence and STOP on any terminal answer —
    // an authorized/expired login has nothing left to poll, and a transport
    // failure should surface as the problem screen rather than retry forever.
    refetchInterval: (query) => {
      if (query.state.status === 'error') return false
      const s = query.state.data?.status
      if (s && s !== 'pending') return false
      // The device flow polls at the auth service's expected cadence (kiro-cli
      // uses 5s); the loopback listener is local, so a tighter poll costs nothing
      // and shortens the gap between the redirect landing and the app opening.
      return session?.kind === 'loopback' ? LOOPBACK_POLL_INTERVAL_MS : DEVICE_POLL_INTERVAL_MS
    },
    retry: false,
  })

  // Success is observed, not returned: the poll answering 'authorized' means
  // the gateway now holds a token, so re-read status (the single authority on
  // `authenticated`) and drop the session. The caches are dropped from BOTH
  // places a sign-in is confirmed: the poll answering 'authorized', and a cancel
  // whose fresh status read finds the credential already stored (the poll is
  // detached by then and never reports 'authorized' for it).
  const invalidateSignInCaches = useSignInCacheReset()

  // Read by the authorized effect: the session is dropped in that same effect.
  const sessionRef = useRef(session)
  sessionRef.current = session

  const authorized = pollQuery.data?.status === 'authorized'
  const authorizedCode = pollQuery.data?.code
  const authorizedHiddenProfiles = pollQuery.data?.hidden_profiles ?? 0
  useEffect(() => {
    if (!authorized) return
    rememberLandedCompanySignIn(sessionRef.current)
    // A Switch account landed: open relay Crew windows ran as the old account,
    // so close them now rather than at their next renewal.
    if (reauthRef.current) void closeRelayCrews()
    void queryClient.invalidateQueries({ queryKey: KAS_LOGIN_STATUS_KEY })
    invalidateSignInCaches()
    // A switch whose old slot could not be removed is a sign-in that landed AND
    // a failure the user has to act on: the previous account still wins by slot
    // priority, so the re-read status will keep showing it. Kept as a notice
    // over the signed-in view rather than dropped with the session, and cleared
    // only by the user or by the next sign-in attempt.
    setReplaceWarning(authorizedCode === 'previous_identity_not_removed')
    setHiddenProfiles(authorizedHiddenProfiles)
    setSession(null)
    setFellBack(false)
    setReauth(false)
  }, [authorized, authorizedCode, authorizedHiddenProfiles, invalidateSignInCaches, queryClient])

  // Loopback degradation: a listener nobody reached (timeout — the browser is
  // not on this machine) or that failed before persisting a token restarts the
  // SAME provider on the device flow, unless a code would fail too (isDeadEnd).
  const pollCode = pollQuery.data?.code
  const pollStatus = pollQuery.data?.status
  const pollAwsChoice = pollQuery.data?.aws_choice === true
  useEffect(() => {
    if (session?.kind !== 'loopback' || settling) return
    // The organization sign-in ends on a problem screen: its browser did come back
    // here, or had ten minutes to, so a code is not the next step.
    if (session.provider === 'external_idp') return
    if (pollStatus !== 'expired' && pollStatus !== 'error') return
    // Nor for an AWS account picked on the Kiro page: this provider's code would not finish it.
    if (pollAwsChoice) return
    if (isDeadEnd(pollCode)) return
    const { provider, extra } = session
    setFellBack(
      pollStatus === 'expired'
        ? 'unreached'
        : pollCode === 'loopback_wrong_address' || pollCode === 'loopback_exchange_failed' || pollCode === 'account_refused'
          ? pollCode
          : 'loopback_failed',
    )
    setSession(null)
    beginDevice.mutate({ provider, extra })
    // beginDevice is a stable mutation handle; listing it would re-fire on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, pollStatus, pollCode, pollAwsChoice, settling])

  const status = statusQuery.data

  // Abandon the in-flight login and learn whether a credential landed anyway.
  // The gateway serialises cancel against the poll's persist step, so once
  // cancel SUCCEEDS the outcome is settled: either nothing was written, or the
  // token is already stored. Deciding the next screen before that answer would
  // leave an abandoned credential active behind a second sign-in.
  //   'signed_in'  -- a token landed; the refreshed status renders the app.
  //   'signed_out' -- nothing landed; safe to start another login.
  //   'unknown'    -- cancel or the status read failed; the old login may still
  //                  complete, so the caller must NOT start another one.
  const settleCancel = async (loginId: string): Promise<'signed_in' | 'signed_out' | 'unknown'> => {
    // While replacing a signed-in identity the old credential is still stored
    // after the cancel, so only a CHANGED one means this login landed. Read
    // right before the cancel, not from the cache: a token refresh since the
    // cached read moves expires_at too.
    let before: KasLoginStatus | undefined
    try {
      if (reauth) before = await api.kasLoginStatus()
      await api.kasLoginCancel(loginId)
    } catch {
      return 'unknown'
    }
    // An independent request, not fetchQuery: fetchQuery joins a status refetch
    // already in flight, and one that left before the token landed answers
    // "signed out" for a login that just succeeded. The fresh answer is pushed
    // into the cache so the gate re-renders on it. That in-flight refetch is
    // cancelled before the write, or its stale answer lands after the fresh one.
    try {
      const fresh = await api.kasLoginStatus()
      await queryClient.cancelQueries({ queryKey: KAS_LOGIN_STATUS_KEY })
      queryClient.setQueryData(KAS_LOGIN_STATUS_KEY, fresh)
      const landed =
        fresh.authenticated &&
        !(before && fresh.identity === before.identity && fresh.expires_at === before.expires_at)
      // A sign-in that landed under the cancel is still a sign-in: the model
      // list is the new account's now, and the poll that would have dropped the
      // old one is already detached.
      if (landed) invalidateSignInCaches()
      if (landed && reauth) void closeRelayCrews()
      return landed ? 'signed_in' : 'signed_out'
    } catch {
      return 'unknown'
    }
  }

  const reset = async () => {
    const loginId = session?.login_id
    beginDevice.reset()
    beginLoopback.reset()
    if (!loginId) {
      setSession(null)
      setFellBack(false)
      return
    }
    // The waiting screen stays up, buttons disabled, until the gateway has
    // answered. A confirmed outcome clears the session; an unknown one (cancel
    // or the status read failed) keeps it and lets the poll resume, because the
    // old login may still complete and the chooser must not offer a second one.
    setSettling(true)
    setSettleError('')
    const outcome = await settleCancel(loginId)
    setSettling(false)
    if (outcome === 'unknown') { setSettleError(i18nT('components.kasLogin.cancel_unsettled')); return }
    setSession(null)
    setFellBack(false)
  }

  // Abandon the attempt on screen, then hand it to `next` to start another for
  // the same provider.
  const replaceAttempt = async (next: (prev: ActiveSession) => void) => {
    if (!session) return
    const prev = session
    setSettling(true)
    setSettleError('')
    const outcome = await settleCancel(prev.login_id)
    setSettling(false)
    // Unknown: the cancel never settled, so the old login is still live -- stay
    // on its screen (a waiting screen resumes polling) rather than racing it.
    if (outcome === 'unknown') { setSettleError(i18nT('components.kasLogin.cancel_unsettled')); return }
    setSession(null)
    // Signed in after all (the portal redirect landed while the user reached
    // for the button): the refreshed status renders the app, or the card's
    // signed-in view when this was a switch. Only nothing landing starts
    // another login.
    if (outcome === 'signed_in') setReauth(false)
    else next(prev)
  }

  // The organization sign-in offers no switch while its browser can come back.
  const switchToCode = () => {
    if (!session || session.provider === 'external_idp') return
    return replaceAttempt(({ provider, extra }) => {
      setFellBack('unreached')
      beginDevice.mutate({ provider, extra })
    })
  }

  // Start over: a fresh attempt with the same provider on the same transport,
  // one click. Switching method is the chooser's job (`reset`).
  const startOver = () =>
    replaceAttempt((prev) =>
      prev.kind === 'loopback'
        ? beginLoopback.mutate({ provider: prev.provider, extra: prev.extra })
        : beginDevice.mutate({ provider: prev.provider, extra: prev.extra }),
    )

  // Signed in another way (another tab, the CLI) while this login was pending:
  // the signed-in view hides it, and it would poll unseen until its code
  // expires. Drop it, then cancel it the way a user's cancel does. The session
  // is never restored, so an unsettled cancel does not resume the poll.
  const cancelDropped = async (loginId: string) => {
    setUnsettledLoginId(null)
    if ((await settleCancel(loginId)) === 'unknown') setUnsettledLoginId(loginId)
  }
  useEffect(() => {
    if (!status?.authenticated || reauth || !session || settling) return
    setSession(null)
    setFellBack(false)
    void cancelDropped(session.login_id)
    // cancelDropped is re-created every render; listing it would re-fire on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.authenticated, reauth, session, settling])

  // Loopback only when BOTH sides agree the browser shares this machine: the
  // gateway's install-shape verdict, and the page itself being served from a
  // loopback address. A dashboard reached over a tailnet or a public address fails
  // the second test, so the portal's redirect to localhost would land on the wrong
  // machine — the device flow is the right transport there regardless of shape. An
  // SSH forward passes both; the begin asks the listener itself.
  const loopbackOk = status?.transport === 'loopback' && browserOnLoopback()

  // A company sign-in re-reads the status before it begins (see `pick`).
  const [rereading, setRereading] = useState(false)
  const beginBusy = beginDevice.isPending || beginLoopback.isPending || rereading

  /** Start a sign-in with *provider*, on the transport this page and gateway allow. */
  const pick = (provider: KasLoginProvider, extra?: KasLoginExtra) => {
    beginDevice.reset()
    beginLoopback.reset()
    setFellBack(false)
    setReplaceWarning(false)
    // Every sign-in has a loopback flow with the device flow as fallback.
    const { mutate: begin } = loopbackOk ? beginLoopback : beginDevice
    const startUrl = extra?.start_url
    if (provider !== 'idc' || !startUrl) {
      begin({ provider, extra })
      return
    }
    // The portals the form warns for come from the cached status, which can
    // predate a `crew_client` change. Re-read it first; if the fresh list warns
    // for this portal and the form did not, stop so the form shows the warning
    // before any sign-in starts. A failed read begins as before.
    const warned = (status?.local_agent_off_start_urls ?? []).some(url => sameCompanyPortal(url, startUrl))
    setRereading(true)
    void queryClient
      .fetchQuery({ queryKey: KAS_LOGIN_STATUS_KEY, queryFn: api.kasLoginStatus, staleTime: 0 })
      .then(
        fresh => warned || !(fresh.local_agent_off_start_urls ?? []).some(url => sameCompanyPortal(url, startUrl)),
        () => true,
      )
      .then(goOn => {
        setRereading(false)
        if (goOn) begin({ provider, extra })
      })
  }

  /** Finish a `choose_profile` sign-in with *arn*; the poll's answer lands as usual. */
  const chooseProfile = (arn: string) => {
    pickedProfile.current = arn
    void pollQuery.refetch()
  }

  /** Back out of replacing a signed-in identity; the stored one was never touched. */
  const cancelReauth = () => {
    beginDevice.reset()
    beginLoopback.reset()
    setReauth(false)
  }

  return {
    statusQuery,
    status,
    session,
    fellBack,
    reauth,
    startReauth: () => setReauth(true),
    cancelReauth,
    replaceWarning,
    dismissReplaceWarning: () => setReplaceWarning(false),
    settling,
    settleError,
    unsettledLoginId,
    retryDroppedCancel: (loginId: string) => void cancelDropped(loginId),
    dismissUnsettled: () => setUnsettledLoginId(null),
    pollQuery,
    loopbackOk,
    beginBusy,
    beginError: beginDevice.error
      ? signInErrorText(beginDevice.error)
      : beginLoopback.error &&
          (needsLookup(beginLoopback.variables?.provider, beginLoopback.variables?.extra) ||
            !(beginLoopback.error instanceof BrowserNotLocalError || isLoopbackUnavailable(beginLoopback.error)))
        ? beginLoopback.error.message
        : '',
    beginErrorCode:
      needsLookup(beginLoopback.variables?.provider, beginLoopback.variables?.extra) &&
      (beginLoopback.error instanceof BrowserNotLocalError || isLoopbackUnavailable(beginLoopback.error))
        ? 'work_account_needs_lookup'
        : apiErrorCode(beginDevice.error ?? beginLoopback.error),
    /** The device begin's error, for the SSO form's refusal reason and report. */
    beginDeviceError: beginDevice.error,
    pick,
    chooseProfile,
    reset,
    switchToCode,
    startOver,
  }
}

export type KasLoginFlowState = ReturnType<typeof useKasLoginFlow>
