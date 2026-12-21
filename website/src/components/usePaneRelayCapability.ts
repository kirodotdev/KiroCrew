/**
 * Mint and renew a pane-relay capability for each warm crew (RFC
 * rfc-remote-crew-pane-relay), extracted from InstancesViewport so the viewport
 * stays under the file-size cap. The capability goes into `warm[id]` so the
 * viewport's `srcFor` switches the pane onto the relay URL and the iframe mounts.
 *
 * Three things this gets right, each a review finding:
 *
 *  1. Per-attempt independence. A single shared cancel flag used to abort an
 *     in-flight mint for an UNRELATED pane on every `warm` change, stranding it.
 *     Each mint now guards itself with a per-id in-flight set and commits only if
 *     the warm entry it was minted for is still the same generation (same port).
 *  2. Generation binding. A capability is bound to one forward generation; the
 *     gateway rebuilds the forward on a NEW port, invalidating the old
 *     capability. The port it was minted against is recorded, and a re-mint fires
 *     when the warm port no longer matches, so a rebuilt forward never leaves a
 *     dead capability (which the relay 404s and the pane never recovers from).
 *  3. Renewal. The capability is short-lived; a long-lived visible pane would
 *     outlive it and 404 on its next request or a remount. It is renewed IN
 *     PLACE a minute before the recorded deadline (a tick drives the re-check).
 *  4. No silent reload. A loaded pane is never given a new capability on its
 *     own, because a new secret is a new URL and loading it throws away unsent
 *     text. A capability that can no longer serve the pane (its forward was
 *     rebuilt, it lapsed, or it hit the one-hour hard deadline) raises the
 *     reconnect card instead, and `reconnectRelayPane` starts it over.
 *
 * A refusal (relay off, forward down) leaves no capability, so the pane stays
 * unmounted and the viewport's card explains; the attempt is not retried in a
 * tight loop because an in-flight id is skipped and a committed one is only
 * re-minted on staleness or near-expiry, never every render.
 */
import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react'
import { useQuery } from '@tanstack/react-query'

import { api } from '../api/client'
import { signInFrontQuery, type SignInFront } from '../api/signInFront'
import { apiErrorCode } from '../api/apiError'
import { i18nT } from '../i18n/t'
import type { InstanceView } from '../api/client/instances'
import { readPaneSlot } from '../lib/paneLastSlot'
import { setWarm, type WarmConn } from '../store/instancesSlice'
import type { AppDispatch } from '../store'
import { errMessage } from '../utils/thunkError'
import { DRAFTS_MESSAGE, DRAFTS_REQUEST, forgetClosedPaneDrafts, handlePaneDraftMessage } from '../lib/paneDraftMirror'
import { isEmbeddableLoopbackOrigin } from '../lib/tunnelOrigin'

/** What a refused mint says on the pane. The remote-version refusal is the one a
 *  person can act on, so it is shown in their language with the next step; any
 *  other refusal keeps the server's own words. */
function mintErrorText(err: unknown): string {
  if (apiErrorCode(err) === 'pane_relay_remote_unsupported') {
    return i18nT('components.instancesViewport.relay_pane_remote_version')
  }
  return errMessage(err) || String(err)
}

// A pane-relay capability is short-lived (minted with `expires_in_secs`). Renew it
// this many ms BEFORE its deadline so a long-lived, visible pane never issues a
// request on a dead capability (which the relay 404s). Also the cadence at which
// the mint effect re-checks every warm pane's capability freshness.
const RELAY_CAP_RENEW_LEAD_MS = 60_000
const RELAY_CAP_RENEW_TICK_MS = 30_000

/**
 * Drive the mint/renewal effect. Takes the viewport's own warm map, a ref to it
 * (so a mid-flight commit reads the latest generation), the relay-available gate,
 * and the store dispatch. Owns its in-flight set and renewal tick internally.
 */
export interface PaneRelayHandles {
  /** Whether the pane with this id loads through the relay (hub origin, opaque
   *  sandbox) rather than its loopback forward port. Reads the refs, so the
   *  long-lived message listener is never pinned to a stale snapshot. */
  isRelayPaneId: (id: string) => boolean
  /** The targetOrigin a DOWNWARD post (parent -> pane) must use. A DIRECT pane is
   *  posted to at its exact loopback port -- never a wildcard, so a message cannot
   *  leak to an unintended same-origin frame. A RELAY pane is an OPAQUE-origin
   *  sandbox (CSP `sandbox` with no `allow-same-origin`), which has no tuple origin
   *  to target: the only valid targetOrigin is '*'. That is safe because every
   *  downward post is sent to ONE specific iframe's contentWindow (resolved by
   *  source identity), so '*' reaches only that frame, not a broadcast -- exactly
   *  the case the postMessage spec means '*' for. */
  paneTargetOrigin: (id: string, port: number) => string
  /** Where a REPLY to a message from pane `id` goes. A direct pane is answered at
   *  the exact origin its message came from (`eventOrigin`, already validated as
   *  that pane's loopback origin), so a pane reached as `127.0.0.1` under a
   *  `localhost` page still hears back. A relay pane is an opaque origin whose
   *  events say "null", which is no valid targetOrigin (a reply to it throws and is
   *  lost), so it is answered with '*' -- sent to that one frame only. */
  replyOrigin: (id: string, eventOrigin: string) => string
  /** Start a pane over after its capability hit the one-hour hard deadline. The
   *  replacement capability is a new URL, so loading it replaces the document;
   *  the pane waits for this (the reconnect card) instead of navigating on its
   *  own, so unsent text is never thrown away unasked. */
  reconnectRelayPane: (id: string) => void
  /** Ask again after a refused mint (the pane's Retry). */
  retryRelayMint: (id: string) => void
}

/** The forward generation (`connected_at`) the instance list reports for each
 *  crew. A same-port rebuild keeps `local_port` and changes this, and every
 *  capability minted against the old generation stops validating. */
function generationsOf(instances: InstanceView[] | undefined): Map<string, number> {
  const out = new Map<string, number>()
  for (const inst of instances ?? []) {
    const gen = inst.status?.connected_at
    if (typeof gen === 'number') out.set(inst.id, gen)
  }
  return out
}

export function usePaneRelayCapability(
  warm: Record<string, WarmConn>,
  warmRef: MutableRefObject<Record<string, WarmConn>>,
  paneRelayAvailable: boolean,
  dispatch: AppDispatch,
  instances?: InstanceView[],
): PaneRelayHandles {
  const mintInFlightRef = useRef<Set<string>>(new Set())
  // Each relayed pane window, by the crew it was attributed to while its frame
  // was present: a final draft save can arrive after the frame is gone.
  const draftSendersRef = useRef(new WeakMap<MessageEventSource, string>())
  const generations = generationsOf(instances)
  const generationsRef = useRef(generations)
  generationsRef.current = generations
  // A string key so the effect re-runs when a generation changes, not on every poll.
  const generationKey = [...generations].map(([id, gen]) => id + '=' + gen).join(',')
  const [relayRenewTick, setRelayRenewTick] = useState(0)
  // `paneRelayAvailable` mirrored into a ref so the returned handles (read by the
  // viewport's long-lived message listener) see the current value without the
  // listener being torn down and re-added on each change.
  const availableRef = useRef(paneRelayAvailable)
  availableRef.current = paneRelayAvailable
  const isRelayPaneId = useCallback(
    (id: string): boolean => availableRef.current && !!warmRef.current[id]?.relayCapability,
    [warmRef],
  )
  const paneTargetOrigin = useCallback(
    (id: string, port: number): string =>
      isRelayPaneId(id) ? '*' : `${window.location.protocol}//${window.location.hostname}:${port}`,
    [isRelayPaneId],
  )
  const replyOrigin = useCallback(
    (id: string, eventOrigin: string): string => (isRelayPaneId(id) ? '*' : eventOrigin),
    [isRelayPaneId],
  )

  // A relayed pane's unsent drafts, mirrored here so a new document of the same
  // pane (after an eviction, a Reconnect or a reload) gets them back. Attributed
  // by the SENDING window: the relayed iframe whose src holds that crew's
  // capability, so one pane can never read or overwrite another's.
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (!e.data || typeof e.data !== 'object' || !e.source) return
      // A loopback pane (its own port) mirrors too, so a reconnect that moves its
      // forward to a new port, a new origin with empty storage, gets its drafts
      // back. Attributed by the sending frame and the port its origin names.
      let loopbackPort = 0
      if (e.origin !== 'null') {
        let u: URL
        try { u = new URL(e.origin) } catch { return }
        if (!isEmbeddableLoopbackOrigin(u.protocol, u.hostname)) return
        if (e.data.type !== DRAFTS_MESSAGE && e.data.type !== DRAFTS_REQUEST) return
        loopbackPort = Number(u.port)
      }
      const frame = [...document.querySelectorAll('iframe')].find(f => f.contentWindow === e.source)
      const path = frame ? new URL(frame.src, window.location.href).pathname : ''
      let id = frame ? Object.keys(warmRef.current).find(k => {
        const w = warmRef.current[k]
        if (loopbackPort) return !w?.relayCapability && w?.port === loopbackPort
        const cap = w?.relayCapability
        return !!cap && path.includes(`/instance-pane/${encodeURIComponent(cap)}/`)
      }) : undefined
      if (id) {
        draftSendersRef.current.set(e.source, id)
      } else if (e.data.type === DRAFTS_MESSAGE) {
        // A pane's last save, posted from its pagehide, arrives after the host
        // removed its frame (an eviction) or cleared its capability (a
        // Reconnect). It still counts for the crew that window was attributed to
        // while its frame was present; it only writes that crew's own copy.
        id = draftSendersRef.current.get(e.source)
      }
      if (!id) return
      const origin = replyOrigin(id, e.origin) // the relayed document's origin is opaque
      handlePaneDraftMessage(id, e.data, message => (e.source as Window).postMessage(message, origin))
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [warmRef, replyOrigin])
  // A closed pane's drafts go with it: the crew is neither warm here nor
  // connected (a disconnect or a removal). An evicted pane of a connected crew
  // keeps its copy, which is what brings its drafts back.
  useEffect(() => {
    if (!instances) return
    // A crew coming back (connecting) keeps its copy too, so a tunnel blip does
    // not cost the drafts of a pane it evicted.
    const live = new Set(['connected', 'connecting'])
    const connected = new Set(instances.filter(i => live.has(i.status?.state ?? '')).map(i => i.id))
    forgetClosedPaneDrafts(id => !!warm[id] || connected.has(id))
  }, [warm, instances])

  // A periodic tick re-runs the mint effect so a capability nearing expiry is
  // renewed even when nothing else about `warm` changes.
  useEffect(() => {
    if (!paneRelayAvailable) return
    const t = window.setInterval(() => setRelayRenewTick(n => n + 1), RELAY_CAP_RENEW_TICK_MS)
    return () => window.clearInterval(t)
  }, [paneRelayAvailable])

  useEffect(() => {
    if (!paneRelayAvailable) {
      mintInFlightRef.current.clear()
      return
    }
    const now = Date.now()
    for (const id of Object.keys(warm)) {
      const w = warm[id]
      if (!w) continue
      if (mintInFlightRef.current.has(id)) continue
      const liveGen = generationsRef.current.get(id)
      // A capability is for THIS forward only when the port AND the generation
      // still match: a same-port rebuild keeps the port and changes the
      // generation. An unknown generation (not reported yet) defers to the port.
      const genMatches = liveGen === undefined || w.relayCapabilityGeneration === undefined
        || w.relayCapabilityGeneration === liveGen
      const sameGeneration = !!w.relayCapability && w.relayCapabilityPort === w.port && genMatches
      const softAt = w.relayCapabilityExpiresAt ?? 0
      const hardAt = w.relayCapabilityHardExpiresAt ?? softAt
      if (w.relayCapability) {
        // A LOADED pane is never given a new capability on its own: a new secret is
        // a new URL, and loading it replaces the document and any unsent text in
        // it. A capability that can no longer serve the pane (its forward was
        // rebuilt, it lapsed, or it reached the one-hour hard deadline) instead
        // waits for the person, on the reconnect card.
        if (!sameGeneration || softAt - now <= 0 || hardAt - now <= 0) {
          if (!w.relayReconnectNeeded) dispatch(setWarm({ id, conn: { ...w, relayReconnectNeeded: true }, keepRecency: true }))
          continue
        }
        // Fresh: the soft deadline is comfortably ahead. Pinned at the hard
        // deadline: renewal clamps the soft window to it, so inside the last lead
        // of the hour a renewal only returns the same few seconds again; waiting
        // for the deadline keeps it from re-firing on every state change.
        const softFresh = softAt - now > RELAY_CAP_RENEW_LEAD_MS
        const pinnedAtHard = hardAt - softAt < RELAY_CAP_RENEW_LEAD_MS
        if (softFresh || pinnedAtHard) continue
        // RENEW in place: the server extends the soft expiry and returns the SAME
        // secret, so the loaded pane's URL stays valid and the iframe is not
        // navigated. A failed renewal (a network blip) changes nothing; the next
        // tick tries again while the capability is still live.
        const renewing = w.relayCapability
        mintInFlightRef.current.add(id)
        void api.renewPaneRelayCapability(id, renewing).then(
          res => {
            mintInFlightRef.current.delete(id)
            const cur = warmRef.current[id]
            if (!res?.capability || !cur || cur.relayCapability !== renewing || res.capability !== renewing) return
            dispatch(setWarm({
              id,
              conn: {
                ...cur,
                relayCapabilityExpiresAt: Date.now() + res.expires_in_secs * 1000,
                relayCapabilityHardExpiresAt: Date.now() + res.hard_expires_in_secs * 1000,
              },
              keepRecency: true,
            }))
          },
          () => { mintInFlightRef.current.delete(id) },
        )
        continue
      }
      // No capability yet (first open, or after Reconnect): MINT one, unless the
      // last mint was refused. A refusal (the remote on another version, the
      // forward down) is shown on the pane and retried only from its Retry, so a
      // standing refusal is not re-asked every tick.
      if (w.relayMintError) continue
      mintInFlightRef.current.add(id)
      const mintedForPort = w.port
      const slot = readPaneSlot(id) || undefined
      void api.mintPaneRelayCapability(id, slot).then(
        res => {
          mintInFlightRef.current.delete(id)
          if (!res?.capability) return
          const cur = warmRef.current[id]
          // Commit only if the pane is still the SAME forward this mint targeted:
          // a rebuild mid-flight (a new port, or a same-port rebuild that changed
          // the generation) makes the capability dead before it lands, and the
          // next pass mints against the new forward instead.
          if (!cur || cur.port !== mintedForPort || cur.relayCapability) return
          const nowGen = generationsRef.current.get(id)
          if (nowGen !== undefined && res.forward_generation !== undefined && res.forward_generation !== nowGen) return
          dispatch(
            setWarm({
              id,
              conn: {
                ...cur,
                relayCapability: res.capability,
                relayCapabilityPort: mintedForPort,
                relayCapabilityGeneration: res.forward_generation,
                relayReconnectNeeded: false,
                relayCapabilityExpiresAt: Date.now() + res.expires_in_secs * 1000,
                relayCapabilityHardExpiresAt: Date.now() + res.hard_expires_in_secs * 1000,
              },
              keepRecency: true,
            }),
          )
        },
        err => {
          // Relay off, forward down or remote unsupported: no capability, and the
          // pane shows the refusal (with Retry) instead of the localhost card.
          mintInFlightRef.current.delete(id)
          const cur = warmRef.current[id]
          if (!cur || cur.port !== mintedForPort || cur.relayCapability) return
          dispatch(setWarm({ id, conn: { ...cur, relayMintError: mintErrorText(err) }, keepRecency: true }))
        },
      )
    }
  }, [paneRelayAvailable, warm, relayRenewTick, warmRef, dispatch, generationKey])

  const reconnectRelayPane = useCallback((id: string) => {
    const cur = warmRef.current[id]
    if (!cur) return
    // Clearing the capability lets the next pass mint a fresh one for the pane.
    dispatch(setWarm({
      id,
      conn: {
        ...cur,
        relayCapability: undefined,
        relayCapabilityPort: undefined,
        relayCapabilityGeneration: undefined,
        relayCapabilityExpiresAt: undefined,
        relayCapabilityHardExpiresAt: undefined,
        relayReconnectNeeded: false,
      },
      keepRecency: true,
    }))
  }, [warmRef, dispatch])

  const retryRelayMint = useCallback((id: string) => {
    const cur = warmRef.current[id]
    if (cur?.relayMintError) dispatch(setWarm({ id, conn: { ...cur, relayMintError: undefined }, keepRecency: true }))
  }, [warmRef, dispatch])

  return { isRelayPaneId, paneTargetOrigin, replyOrigin, reconnectRelayPane, retryRelayMint }
}

/** The {@link signInFrontQuery} probe, sent only once `enabled`; `null` until it answers. */
export function useSignInFront(enabled: boolean): SignInFront | null {
  return useQuery({ ...signInFrontQuery, enabled }).data ?? null
}

/** What the load watchdog says about a pane that never loaded. A relayed pane
 *  behind a front that signs in every request gets the localhost route. Any other
 *  relayed pane keeps the generic text and adds a conditional hint: the hub
 *  cannot tell a front that refused the pane from a remote that is restarting. */
export function paneTimeoutMessage(relayed: boolean, front: SignInFront | null): string {
  const generic = i18nT('components.instancesViewport.the_tunnel_looks_connected_but_the_remote_dashbo')
  if (!relayed) return generic
  if (front === 'signin') return i18nT('components.instancesViewport.pane_relay_signin_front_how')
  return `${generic} ${i18nT('components.instancesViewport.relay_pane_signin_hint')}`
}
