/**
 * What the Connections page knows about every provider: the server list, the
 * sign-in status feed, the sign-ins under way, and the fences that keep an older
 * answer from speaking for a newer attempt. `useConnectionsPageActions.ts` runs
 * what the user presses; `connectionsPageView.ts` decides what a card shows.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { replaceEqualDeep, useQuery, useQueryClient } from '@tanstack/react-query'
import { ownerGateRefusal } from '../../api/apiError'
import { api, type ConnectionMintState } from '../../api/client'
import { CALLER_CHANGED_EVENT, MINT_STATE_CALLER_CHANGED_EVENT } from '../../api/callerChannel'
import { frontUntilRead } from '../../api/readGate'
import { useMcpProbeRound } from '../../hooks/useMcpProbeRound'
import { i18nT } from '../../i18n/t'
import { useAppSelector } from '../../store'
import type { McpServer } from '../../types'
import type { ConnectionServerRow, ConnectionStatusRow } from './connectionsPageApi'
import {
  confirmedGrantPresent, connectionStateFor, declinedNewConnect, effectiveOAuth, latestOAuthByServer, mintOutcome,
  mintRowIsOurs, undismissedOAuth, withMintedUrl, type ConnectionAction, type Feedback, type OAuthState,
  type PendingConnect,
} from './connectionsPageCardState'
import { declinedFeedback, mintFailureFeedback } from './connectionsPageOutcomes'
import { connectionView, type ConnectionView } from './connectionsPageView'
import { CONNECTION_PROVIDERS, isPreregisteredProvider, serverForConnection, type ConnectionProvider } from './registry'

/** Mint poll cadence. A cold mint takes seconds, so this is tuned to surface the
 *  URL promptly without spinning on a request that mostly answers `minting`. */
const MINT_POLL_MS = 2_000

/** Authorization-status poll cadence. A grant changes rarely and the read is a
 *  local stat, so this is slow relative to the mint poll — it only has to notice
 *  a grant completed outside the dashboard and keep connected-since fresh. */
const CONNECTION_STATUS_POLL_MS = 30_000

/** The status map before the feed's first answer: one object, so the effects that
 *  read it do not re-run on every render while no data has arrived. */
const NO_STATUS: Record<string, ConnectionStatusRow> = Object.freeze({})

/** Status reads started in this page load, and which read each answer came from.
 *  A failed check's fence records the count when it is set; only an answer whose
 *  read started later can end it, since a cached or older answer may carry a
 *  `mintGranted` from before that failure. An answer the page rewrote itself has
 *  no read number, so it proves nothing. */
let statusReadsStarted = 0
const statusReadOf = new WeakMap<Record<string, ConnectionStatusRow>, number>()

/** Structural sharing for the status query that keeps the read number: the query
 *  hands back the shared object, never the one `queryFn` returned. An unchanged
 *  answer that carries a `mintGranted` comes back as a new object, so the fence
 *  effect sees the newer read. */
function shareStatusRead(prev: unknown, next: unknown): unknown {
  const shared = replaceEqualDeep(prev, next) as Record<string, ConnectionStatusRow>
  const read = statusReadOf.get(next as Record<string, ConnectionStatusRow>)
  if (read === undefined || shared === next) return shared
  const tagged = shared === prev && Object.values(shared).some(entry => entry.mintGranted === true)
    ? { ...shared }
    : shared
  statusReadOf.set(tagged, read)
  return tagged
}

/** Whether a chat banner records a consent completed after a failed check: a
 *  newer banner, or the very banner the attempt saw open (same timestamp) that
 *  has completed since. An older banner is never one. */
function completedAfterFailedCheck(
  banner: OAuthState | undefined,
  fence: { sinceTs: number; completedBefore: boolean },
): boolean {
  if (!banner?.completed) return false
  return banner.timestamp > fence.sinceTs || (banner.timestamp === fence.sinceTs && !fence.completedBefore)
}

/** The action under way. `adding` marks a Connect that is adding its entry, and
 *  the Cancel that takes it away again: that entry is not yet the user's. */
export interface BusyAction { slug: string; action: ConnectionAction; adding?: boolean }

type BySlug<T> = Record<string, T>

/** A map without the given slugs, or the same object when it holds none of them. */
export function without<T>(current: BySlug<T>, slugs: readonly string[]): BySlug<T> {
  if (!slugs.some(slug => slug in current)) return current
  const next = { ...current }
  for (const slug of slugs) delete next[slug]
  return next
}

export function useConnectionsPageState(servicesEnabled: boolean) {
  const queryClient = useQueryClient()
  /** Pending connect attempts. `kind` decides Cancel semantics (only a
   *  cancelled *new* connect uninstalls the entry it just created); `sinceTs`
   *  fences off stale `mcp_oauth` banners left over from an earlier grant of
   *  the same server name (they must not mark a fresh attempt connected). */
  const [locallyWaiting, setLocallyWaiting] = useState<BySlug<PendingConnect>>({})
  /** Newest chat banner timestamp seen when Cancel was pressed, per slug. A
   *  later Connect supersedes it (its own `sinceTs` fence takes over). */
  const [dismissedOAuth, setDismissedOAuth] = useState<BySlug<number>>({})
  /** Slugs whose Connect mint failed with `mint_grant_unproven` or
   *  `mint_sign_in_rejected`: any stored grant files are still there, but they
   *  did not pass the check, so the card does not count them as a grant until a
   *  later mint reports a saved `granted`. The
   *  attempt's banner fence stays too: a chat banner from before it (`sinceTs`)
   *  is no proof, unless it completes only AFTER the failure
   *  (`completedBefore` false), which is a new consent. A status answer from a
   *  read started after the failure (`readsBefore`) that reports `mintGranted`
   *  ends it in every tab, and the failure line it wrote (`line`) goes with it. */
  const [unprovenGrants, setUnprovenGrants] = useState<BySlug<{
    sinceTs: number; completedBefore: boolean; readsBefore: number; line: string
  }>>({})
  /** Declined sign-ins whose new entry is being taken away again. */
  const [undoing, setUndoing] = useState<BySlug<true>>({})
  const [busy, setBusy] = useState<BusyAction | null>(null)
  const [feedback, setFeedback] = useState<BySlug<Feedback>>({})
  const activeMessages = useAppSelector(state => state.chat.messages)
  const slotMessages = useAppSelector(state => state.chat.slotMessages)
  const oauthByServer = useMemo(
    () => latestOAuthByServer(activeMessages, slotMessages),
    [activeMessages, slotMessages],
  )
  const { data: servers = [], isLoading, isError } = useQuery<ConnectionServerRow[]>({
    queryKey: ['mcp-servers'],
    queryFn: ctx => frontUntilRead(ctx, () => api.mcpServers()),
    refetchInterval: Object.values(locallyWaiting).some(Boolean) ? 5_000 : false,
  })

  /** Check every server. A check of one server started meanwhile keeps its own
   *  answer, and only the newest round paints the list. */
  const probeRound = useMcpProbeRound(queryClient)
  const probeAll = useCallback(() => {
    probeRound.start()
    const round = probeRound.current()
    void api.mcpProbe().then(rows => {
      if (probeRound.current() === round) probeRound.writeRound(rows as McpServer[])
    }).catch(() => undefined)
  }, [probeRound])

  // Authorization verdict + first-connect time per visible provider. Polled while
  // the gallery is mounted so a grant completed outside the dashboard, and the
  // connected-since clock, surface without a manual refresh. Additive to the mint
  // feed below; this never mints and never owns reachability (that stays with
  // /api/mcp). Declared before the mint feed because `waitingSlugs` reads the
  // awaiting_consent verdicts.
  const {
    data: statusBySlug = NO_STATUS, isError: statusIsError, isLoading: statusLoading, isFetchedAfterMount: statusFetched,
    isSuccess: statusSucceeded, dataUpdatedAt: statusUpdatedAt,
  } = useQuery<BySlug<ConnectionStatusRow>>({
    queryKey: ['connections-status'],
    queryFn: async ctx => {
      const read = ++statusReadsStarted
      const { connections } = await frontUntilRead(ctx, () => api.connectionsStatus())
      const next: BySlug<ConnectionStatusRow> = {}
      for (const entry of connections) next[entry.slug] = entry
      statusReadOf.set(next, read)
      return next
    },
    structuralSharing: shareStatusRead,
    enabled: servicesEnabled,
    // Only while this page is mounted, which is while the gallery is on screen.
    refetchInterval: CONNECTION_STATUS_POLL_MS,
    // A cached verdict from before a Connect would show Connect again on
    // navigating back, and a click would replace the live sign-in.
    refetchOnMount: 'always',
  })

  // A client save or delete cancels that product's sign-in on the backend, and
  // the poll then reads `idle`, which never settles a wait: drop it here so the
  // card offers Connect again instead of waiting on a sign-in that is gone.
  // The cached `awaiting_consent` verdict would put the card straight back into
  // waiting, so it goes too, with the same fence Cancel uses: cancel the poll
  // in flight, drop the verdict, then re-fetch. This runs per committed write,
  // so a partial fan-out that ends in an error still clears what it wrote.
  const clientWritten = useCallback((slugs: string[]) => {
    setLocallyWaiting(current => without(current, slugs))
    void queryClient.cancelQueries({ queryKey: ['connections-status'] }).then(() => {
      queryClient.setQueryData<BySlug<ConnectionStatusRow>>(['connections-status'], current =>
        current ? without(current, slugs) : current)
      void queryClient.invalidateQueries({ queryKey: ['connections-status'] })
    })
  }, [queryClient])

  /** Slugs the first status read after mount found with a mint in flight
   *  (`awaiting_consent`, or `mintInFlight` beside grant files on disk): mostly a
   *  Connect this page did not start (a reload or a remount lost the tab's own
   *  wait). Until the feed stops reporting that mint, their verdict reaches the card only
   *  through the feed's `mintFailure` and `mintNotSaved`, which the wait effect below
   *  turns into the failure or not-saved line. A Connect clicked here before that
   *  first read lands here too; its local wait owns the verdict, so the slug is just
   *  dropped. `null` until that first read succeeds: a failed read also counts as
   *  fetched, and its empty data must not stand in for the feed's answer. A local
   *  wait handed to the feed after a refused read keeps its attempt here, so Cancel
   *  still disposes that mint and takes away only the entry its Connect added. */
  const [reloadWaits, setReloadWaits] = useState<BySlug<true | PendingConnect> | null>(null)
  /** The terminal mint rows (`slug:token:state`) a feed re-read was already asked for. */
  const rereadMintsRef = useRef(new Set<string>())
  useEffect(() => {
    if (reloadWaits || !statusFetched || !statusSucceeded) return
    const next: BySlug<true> = {}
    for (const [slug, entry] of Object.entries(statusBySlug)) {
      if (entry.status === 'awaiting_consent' || entry.mintInFlight === true) next[slug] = true
    }
    // A later read can render before this set does and run this again: the first read's set stays.
    setReloadWaits(current => current ?? next)
  }, [reloadWaits, statusFetched, statusSucceeded, statusBySlug])

  // Minted approval URLs, keyed by slug. Fetched only while a connect is pending:
  // outside that window nothing is minting and the endpoint would answer `idle`.
  // "Pending" has two sources of truth, and both must feed the poll: this tab's
  // own clicks (locallyWaiting) AND the backend's verdict (`awaiting_consent`, or
  // `mintInFlight` on a Reconnect over grant files on disk) -- per-tab state dies
  // on a reload, so without the status-fed half a card reloaded mid sign-in would
  // render with no approval URL, and a reloaded Reconnect's end would wait out the
  // 30s status poll.
  const waitingSlugs = useMemo(() => {
    const slugs = new Set(Object.keys(locallyWaiting))
    for (const [slug, entry] of Object.entries(statusBySlug)) {
      if (entry.status === 'awaiting_consent' || entry.mintInFlight === true) slugs.add(slug)
    }
    return [...slugs].sort()
  }, [locallyWaiting, statusBySlug])
  /** The providers whose state read the owner gate refused with a 403, and
   *  whether it refused this session as stale (401). The gate's answer is about
   *  who this tab's caller is, so asking again every two seconds would only be
   *  refused (and audited) again: the feed stops asking those reads. A 403 stops
   *  that provider's read alone, since the api client keeps each refused read by
   *  URL; a stale session stops them all, as it is the session that is refused.
   *  The feed asks again on a sign-in that may have changed the caller (either
   *  caller-change event), for the provider whose own Connect passed the gate
   *  (the POST passed the same gate), and, for a 403, once when that provider's
   *  sign-in waits again. Never on a timer. */
  const [refusedMintReads, setRefusedMintReads] = useState<BySlug<number>>({})
  const [staleAfterRead, setStaleAfterRead] = useState<number | null>(null)
  const askingSlugs = useMemo(
    () => (staleAfterRead !== null ? [] : waitingSlugs.filter(slug => refusedMintReads[slug] === undefined)),
    [staleAfterRead, waitingSlugs, refusedMintReads],
  )
  /** Caller changes heard while mounted: a refusal answered to a read that a
   *  caller change overtook was meant for the old caller, so it stops nothing. */
  const callerChangesRef = useRef(0)
  const [callerGeneration, setCallerGeneration] = useState(0)
  useEffect(() => {
    const callerChanged = () => {
      setCallerGeneration(++callerChangesRef.current)
      setRefusedMintReads(current => (Object.keys(current).length ? {} : current))
      setStaleAfterRead(null)
    }
    window.addEventListener(CALLER_CHANGED_EVENT, callerChanged)
    window.addEventListener(MINT_STATE_CALLER_CHANGED_EVENT, callerChanged)
    return () => {
      window.removeEventListener(CALLER_CHANGED_EVENT, callerChanged)
      window.removeEventListener(MINT_STATE_CALLER_CHANGED_EVENT, callerChanged)
    }
  }, [])
  /** This tab's own Connect for *slug* was let through the owner gate, so its
   *  caller passes now: that provider's read asks again (the api client dropped
   *  its kept refusal), and a stale-session stop ends. */
  const ownMintStarted = useCallback((slug: string) => {
    setRefusedMintReads(current => without(current, [slug]))
    setStaleAfterRead(null)
  }, [])
  // A provider that stops waiting forgets its 403, so its next sign-in asks once.
  useEffect(() => {
    const gone = Object.keys(refusedMintReads).filter(slug => !waitingSlugs.includes(slug))
    if (gone.length) setRefusedMintReads(current => without(current, gone))
  }, [refusedMintReads, waitingSlugs])
  const { data: mintByServer = {} } = useQuery<BySlug<ConnectionMintState>>({
    queryKey: ['connections-mint', askingSlugs, callerGeneration],
    queryFn: async () => {
      const callerChanges = callerChangesRef.current
      const states = await Promise.all(
        askingSlugs.map(slug => api.connectionsMintState(slug).catch((error: unknown) => {
          const by = ownerGateRefusal(error)
          if (by && callerChanges === callerChangesRef.current) {
            const readsBefore = statusReadsStarted
            if (by === 'stale') setStaleAfterRead(readsBefore)
            else setRefusedMintReads(current => ({ ...current, [slug]: readsBefore }))
          }
          return undefined
        })),
      )
      const next: BySlug<ConnectionMintState> = {}
      for (const state of states) if (state) next[state.slug] = state
      return next
    },
    enabled: askingSlugs.length > 0,
    refetchInterval: MINT_POLL_MS,
    // A mint row is only valid for the attempt that produced it. Cached across an
    // inactive window it would be replayed on the next Connect for the same
    // provider, flashing a previous attempt's URL that no listener can redeem.
    gcTime: 0,
  })

  // A refused local wait now belongs to the status feed. Keep the wait until a
  // read started after refusal returns: cached status can predate the Connect.
  const statusRead = statusUpdatedAt ? statusReadOf.get(statusBySlug) ?? 0 : 0
  useEffect(() => {
    const handedOff = Object.keys(locallyWaiting).filter(slug => {
      const before = staleAfterRead ?? refusedMintReads[slug]
      return before !== undefined && statusRead > before
    })
    if (!handedOff.length) return
    setReloadWaits(current => ({ ...current, ...Object.fromEntries(handedOff.map(slug => [slug, locallyWaiting[slug]])) }))
    setLocallyWaiting(current => without(current, handedOff))
  }, [locallyWaiting, refusedMintReads, staleAfterRead, statusRead])

  /** Latched by the premint effect below, so one page visit warms once. */
  const premintFiredRef = useRef(false)
  // Warm every mintable provider's approval URL once, ahead of any click, so a
  // Connect serves a URL the warm table already holds instead of paying a cold
  // spawn. This is the documented caller for POST /api/connections/premint.
  //
  // Keyed on `servicesEnabled` rather than mount, because the flag arrives with
  // the config query: the page's FIRST render is always gated-off, so a `[]`
  // effect would warm on every install that never opted in. Gated for the same
  // reason as the status feed above — behind a closed flag the gallery offers no
  // card to connect, and warming would spawn a process for a surface that has no
  // Connect button.
  //
  // The ref guards StrictMode's development double-invoke (an in-flight request
  // is not cancellable, so a teardown flag cannot un-spawn the first activation).
  // It is per-mount by design: a later remount from navigation may warm again,
  // which the engine's warm reuse makes cheap, and suppressing it across visits
  // would pin the first visit's grant state for the whole session.
  useEffect(() => {
    if (!servicesEnabled || premintFiredRef.current) return
    premintFiredRef.current = true
    // Strictly fire-and-forget: nothing here reaches render, and the response is
    // never a verdict (a card's state stays its own mint feed). Every failure is
    // swallowed on purpose — a non-owner dashboard session is denied by design,
    // and a cold mint on Connect is the intended fallback either way.
    void api.connectionsPremint().catch(() => undefined)
  }, [servicesEnabled])

  // A declined Connect takes away the entry it had added, and only then says so.
  // The refetched list is the witness: an apply can answer without removing, and
  // then the entry is still there to show and the line claims nothing.
  const undoNewEntry = useCallback(async (provider: ConnectionProvider, reason: string | undefined) => {
    try {
      await api.mcpApply([{ name: provider.slug, uninstall: true }])
      const rows = await queryClient.fetchQuery<ConnectionServerRow[]>({
        queryKey: ['mcp-servers'], queryFn: () => api.mcpServers(), staleTime: 0,
      })
      if (!serverForConnection(provider, rows)) {
        setFeedback(current => current[provider.slug]?.declined
          ? { ...current, [provider.slug]: declinedFeedback(provider, reason, true) }
          : current)
      }
    } catch {
      // The entry stays and its card says what it needs; Disconnect removes it.
    } finally {
      setUndoing(current => without(current, [provider.slug]))
    }
  }, [queryClient])

  useEffect(() => {
    // Decided BEFORE any setState: a state updater runs on a later render, so
    // collecting side-effect targets inside one leaves them empty at read time.
    // Reads started so far, counted before this run starts one: only a status
    // answer from a later read can end a fence set here.
    const readsBefore = statusReadsStarted
    const cleared: string[] = []
    const mintFailures: Array<{
      provider: ConnectionProvider; reason?: string; endpoint?: string; port?: number; file?: string
      pending?: PendingConnect
      fence: { sinceTs: number; completedBefore: boolean }
    }> = []
    const grantedMints: string[] = []
    // Granted, but the engine keeps the sign-in in memory only: the card stays on
    // Connect, so it says why instead of going back with no word.
    const notSavedLines: BySlug<Feedback> = {}
    const notSavedLine = (): Feedback => ({
      kind: 'warning',
      text: i18nT('pages.connectionsPage.mint_granted_not_saved'),
    })
    for (const provider of CONNECTION_PROVIDERS) {
      const pending = locallyWaiting[provider.slug]
      if (!pending) continue
      const server = serverForConnection(provider, servers)
      const banner = oauthByServer[provider.slug]
      const fresh = effectiveOAuth(banner, pending)
      const mint = mintByServer[provider.slug]
      const outcome = mintOutcome(mint, pending)
      // A pre-registered provider's server can answer without credentials (it asks
      // only at the first tool call), so reachability is no verdict there: a mint
      // this tab started ends the wait by its own result.
      const reachable = server?.status === 'ok'
        && !(isPreregisteredProvider(provider) && pending.token)
      if (!(reachable || fresh?.completed || fresh?.failed || outcome.clearWait)) {
        continue
      }
      cleared.push(provider.slug)
      if (
        outcome.error
        || (
          mintRowIsOurs(mint, pending)
          && mint?.state === 'expired'
        )
      ) {
        mintFailures.push({
          provider,
          // A reasonless expiry is the sign-in window running out.
          reason: mint.reason ?? (mint.state === 'expired' ? 'expired' : undefined),
          endpoint: mint.rejected_endpoint,
          port: mint.port,
          file: mint.config_file,
          pending,
          // Only the banner the attempt was fenced on (`sinceTs`) can say it was
          // still open; any other newest banner leaves the fence shut.
          fence: {
            sinceTs: pending.sinceTs,
            completedBefore: banner?.timestamp === pending.sinceTs ? !!banner.completed : true,
          },
        })
      }
      if (outcome.probe) grantedMints.push(provider.slug)
      if (outcome.probe && mint?.not_saved === true) {
        notSavedLines[provider.slug] = notSavedLine()
      }
    }
    // A Connect this page did not start (`reloadWaits`) ends when the feed stops
    // reporting it in flight, and its line comes from the feed's `mintFailure` or
    // `mintNotSaved`. A Connect this tab started since then owns the slug instead.
    const reloadSettled: string[] = []
    let reloadReread = false
    for (const provider of CONNECTION_PROVIDERS) {
      if (!reloadWaits?.[provider.slug]) continue
      const pending = locallyWaiting[provider.slug]
      const status = statusBySlug[provider.slug]
      if (!pending && (status?.status === 'awaiting_consent' || status?.mintInFlight === true)) {
        // The mint poll sees the end first; re-read the feed rather than wait 30s.
        const mint = mintByServer[provider.slug]
        const ended = `${provider.slug}:${mint?.token ?? ''}:${mint?.state}`
        if (
          (mint?.state === 'granted' || mint?.state === 'failed' || mint?.state === 'expired')
          && !rereadMintsRef.current.has(ended)
        ) {
          rereadMintsRef.current.add(ended)
          reloadReread = true
        }
        continue
      }
      reloadSettled.push(provider.slug)
      if (pending) continue
      if (status?.mintNotSaved === true) {
        notSavedLines[provider.slug] = notSavedLine()
      }
      if (!status?.mintFailure) continue
      const banner = oauthByServer[provider.slug]
      mintFailures.push({
        provider,
        reason: status.mintFailure,
        port: status.mintFailurePort,
        file: status.mintFailureFile,
        fence: { sinceTs: banner?.timestamp ?? 0, completedBefore: banner ? !!banner.completed : true },
      })
    }
    if (reloadReread) void queryClient.invalidateQueries({ queryKey: ['connections-status'] })
    if (reloadSettled.length) setReloadWaits(current => current && without(current, reloadSettled))
    if (!cleared.length && !reloadSettled.length) return

    if (cleared.length) setLocallyWaiting(current => without(current, cleared))
    if (grantedMints.length) {
      // The cached status predates consent, so without a fresh read the card
      // keeps showing its pre-consent error after authorization succeeded.
      probeAll()
    }
    if (grantedMints.length || mintFailures.length) {
      // Same staleness on the authorization axis: the status feed polls every
      // 30s, so its cached pre-consent verdict (grantPresent=false /
      // awaiting_consent) would outrank the grant that just landed and downgrade
      // the card, or hold a failed attempt's card on waiting, for up to a full
      // poll interval. Invalidate rather than setQueryData: the fresh verdict is
      // the backend's to compute.
      void queryClient.invalidateQueries({ queryKey: ['connections-status'] })
    }
    // Each failure's line, decided here so its fence can name the line it wrote.
    const lines: BySlug<Feedback> = {}
    for (const failure of mintFailures) lines[failure.provider.slug] = mintFailureFeedback(failure)
    // A refused sign-in fails only while no grant is observed or proven, so grant
    // files still on disk then are the ones its check disproved: fence them too.
    const unproven = mintFailures.filter(
      failure => failure.reason === 'mint_grant_unproven' || failure.reason === 'mint_sign_in_rejected',
    )
    if (unproven.length || grantedMints.length) {
      setUnprovenGrants(current => {
        const next = { ...current }
        // A sign-in nothing saved proves no stored grant, so the failed check stands.
        for (const slug of grantedMints) if (!notSavedLines[slug]) delete next[slug]
        for (const { provider, fence } of unproven) {
          next[provider.slug] = { ...fence, readsBefore, line: lines[provider.slug].text }
        }
        return next
      })
    }
    if (mintFailures.length || Object.keys(notSavedLines).length) {
      setFeedback(current => ({ ...current, ...lines, ...notSavedLines }))
    }
    const undo = mintFailures.filter(({ pending, reason }) => declinedNewConnect(pending, reason))
    if (undo.length) {
      setUndoing(current => ({ ...current, ...Object.fromEntries(undo.map(({ provider }) => [provider.slug, true as const])) }))
      for (const { provider, reason } of undo) void undoNewEntry(provider, reason)
    }
  }, [servers, oauthByServer, mintByServer, locallyWaiting, statusBySlug, reloadWaits, queryClient, probeAll, undoNewEntry])

  // A chat consent that completes after a failed check proves the grant, so the
  // failed-check record goes: the card must not depend on that banner staying
  // in the transcript window to keep its Connected verdict. So does a status
  // answer fetched after the failure whose mint ended `granted`, whichever tab or
  // chat ran that Connect; the failure line goes too while the card still shows it.
  useEffect(() => {
    const read = statusReadOf.get(statusBySlug) ?? 0
    const fedProof: Array<[string, string]> = []
    const proven = Object.entries(unprovenGrants)
      .filter(([slug, fence]) => {
        if (read > fence.readsBefore && statusBySlug[slug]?.mintGranted === true) {
          fedProof.push([slug, fence.line])
          return true
        }
        return completedAfterFailedCheck(oauthByServer[slug], fence)
      })
      .map(([slug]) => slug)
    if (!proven.length) return
    setUnprovenGrants(current => without(current, proven))
    if (fedProof.length) {
      setFeedback(current => without(current, fedProof.filter(([slug, line]) => current[slug]?.text === line).map(([slug]) => slug)))
    }
  }, [oauthByServer, unprovenGrants, statusBySlug])

  const viewOf = (provider: ConnectionProvider): ConnectionView => {
    const { slug } = provider
    const server = serverForConnection(provider, servers)
    const pending = locallyWaiting[slug]
    // A new Connect supersedes an earlier Cancel. Only the chat
    // banner is fenced: Cancel disposes its own mint, and a mint a
    // sibling tab starts later is live and must keep its URL.
    const dismissedTs = pending ? undefined : dismissedOAuth[slug]
    // After a failed check its attempt's banner fence stays, so a chat
    // banner from before it cannot say Connected or Waiting -- unless
    // it completed only after the failure: that is a new consent.
    const unproven = unprovenGrants[slug]
    const banner = oauthByServer[slug]
    const fenced = !pending && unproven && banner && banner.timestamp <= unproven.sinceTs
      && !completedAfterFailedCheck(banner, unproven)
    const oauth = withMintedUrl(
      undismissedOAuth(effectiveOAuth(fenced ? undefined : banner, pending), dismissedTs),
      mintByServer[slug],
    )
    const status = statusBySlug[slug]
    // A connection signed in with an access token has no OAuth grant to look for:
    // the server's own answer is the verdict, and a 401 there is the token refused.
    const token = status?.authKind === 'token'
    // Only a CONFIRMED verdict may steer the card: an indeterminate
    // lookup reports grantPresent=false without knowing anything, and
    // grant files this page's Connect just failed to prove are no
    // confirmed grant either.
    const confirmedGrant = token
      ? (server?.status === 'needs_auth' ? false : undefined)
      : confirmedGrantPresent(status)
    const grantPresent = confirmedGrant === true && unproven !== undefined ? undefined : confirmedGrant
    const state = connectionStateFor(
      server,
      oauth,
      !!pending,
      grantPresent,
      // The backend's mint table outlives this tab's local state, so
      // a refresh mid-consent still renders the waiting card.
      status?.status === 'awaiting_consent',
      // Each holds Connect back; the card picks the wording from
      // `needsCrewSignIn` and `crewSignInNotOwned`.
      !token && (status?.needsClientConfig === true
        || status?.needsCrewSignIn === true
        || status?.crewSignInNotOwned === true),
      dismissedTs !== undefined,
    )
    // Until the status feed's first answer the grant is not yet known.
    // A pre-registered server, or one Kiro Crew's own sign-in may hold
    // (`connectionCrewSignIn` on its /api/mcp row), can answer the probe
    // without a grant, so its `ok` is no grant: such a card reads Checking,
    // never Connected. Once the first read settles, success or failure, every
    // card folds as on a plain install, so a later poll of a failing feed does
    // not flip it back.
    const checking = statusLoading && !statusFetched && state === 'connected' && !oauth?.completed
      && (isPreregisteredProvider(provider) || server?.connectionCrewSignIn === true)
    // While a failed check's fence stands, a probe `ok` is no proof: the
    // hedged grant above lets `probeIndicatesConnected` read it as
    // Connected. Only a consent completed after that check proves it.
    const failedCheckStands = unproven !== undefined && !oauth?.completed
      && !completedAfterFailedCheck(banner, unproven)
    const acting = busy?.slug === slug ? busy : undefined
    return connectionView({
      provider,
      server,
      oauth,
      status,
      grantPresent,
      unproven: unproven !== undefined,
      state: checking || (state === 'connected' && failedCheckStands) ? 'not-verified' : state,
      checking,
      unread: statusLoading && !statusFetched && isPreregisteredProvider(provider),
      pending,
      busy: acting?.action,
      adding: pending?.kind === 'new' || undoing[slug] === true || acting?.adding === true,
    })
  }

  return {
    servers,
    isLoading,
    /** Either read behind the cards failed, so what they say may be out of date. */
    loadFailed: isError || statusIsError,
    viewOf,
    feedback,
    busy,
    clientWritten,
    // What the actions read and write.
    probeRound,
    probeAll,
    locallyWaiting,
    /** The attempt of a local wait handed to the status feed, until the feed ends it. */
    handedOffAttempt: (slug: string) => {
      const kept = reloadWaits?.[slug]
      return typeof kept === 'object' ? kept : undefined
    },
    oauthByServer,
    mintByServer,
    setLocallyWaiting,
    setDismissedOAuth,
    setFeedback,
    setBusy,
    ownMintStarted,
  }
}

export type ConnectionsPageState = ReturnType<typeof useConnectionsPageState>
