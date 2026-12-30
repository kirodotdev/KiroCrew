/**
 * React Query reads for Shared Crew. Each except the mode answers `null` when
 * the gateway does not serve the route, so a consumer renders "not available"
 * rather than an error. Live updates arrive as socket frames (./sharedCrewSocket) into these
 * same cache entries.
 */
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useEffect, useMemo } from 'react'
import { api } from '../../api/client'
import { failedWithNoData } from '../../api/queryState'
import { readQueryAfterRenewal } from '../../api/readAfterRenewal'
import { asFrontRead, frontUntilRead } from '../../api/readGate'
import { noteSendRevision } from '../../api/sendRace'
import { editRuleViewer, type EditRuleViewer } from '../../api/editRule'
import type { SendState } from '../../api/sharedCrew'
import { effectiveMode, relayTeamCrew, showsTeamAttribution, viewerIdsFor } from '../../api/sharedCrewMode'
import { ALL_UNAVAILABLE, capabilityUsable, sharedAccessConfigured, sharedCrewPreviewOn, someoneJoined } from '../../api/sharedCrewUi'
import { timedPoll } from '../../lib/pollRule'
import { latestSendState, PEOPLE_POLL_ID, sharedCrewKeys } from './sharedCrewSocket'

/** The Crew's capabilities; all unavailable until the gateway says otherwise. This read and
 *  the mode go ahead of the other reads: a page that remembers no chat opens its first one,
 *  and so its composer, only when both have answered (pages/chat/sharedCrewLanding). */
export function useSharedCrewCapabilities({ fetchOnMount = true }: { fetchOnMount?: boolean } = {}) {
  const query = useQuery({
    queryKey: sharedCrewKeys.capabilities,
    queryFn: () => asFrontRead(() => api.sharedCrewCapabilities()),
    staleTime: 60_000,
    retry: false,
    refetchOnMount: fetchOnMount,
    retryOnMount: fetchOnMount,
  })
  return { ...query, capabilities: query.data ?? ALL_UNAVAILABLE }
}

/** Who this tab is, as the server derived it; `null` when it reports no one. */
export function useSharedCrewViewer(enabled = true) {
  return useQuery({ queryKey: sharedCrewKeys.viewer, queryFn: () => api.sharedCrewViewer(), enabled, staleTime: 60_000, retry: false })
}

/** Every principal id that names the verified viewer (`viewerIdsFor`), for a
 *  "this is you" check. The mode is read from the cache the attribution gate
 *  fills, never fetched here. Empty while the viewer is unknown. */
export function useViewerIds(enabled = true): readonly string[] {
  const viewer = useSharedCrewViewer(enabled).data
  const mode = useSharedCrewMode(false).data
  return useMemo(() => viewerIdsFor(viewer, mode), [viewer, mode])
}

/** This Crew's People/setup mode. A missing or failing route is a query error,
 *  which every consumer renders as an error, never as a personal Crew. */
export function useSharedCrewMode(enabled = true, { fetchOnMount = true }: { fetchOnMount?: boolean } = {}) {
  return useQuery({
    queryKey: sharedCrewKeys.mode,
    queryFn: () => asFrontRead(() => api.sharedCrewMode()),
    enabled,
    staleTime: 60_000,
    retry: false,
    refetchOnMount: fetchOnMount,
    retryOnMount: fetchOnMount,
  })
}

/** The viewer's side of the edit rule (`api/editRule`). Reads the mode whatever
 *  the preview is, because a relay teammate is judged with it off too; `null`
 *  until it answers, which leaves every row editable for the gateway to judge. */
export function useEditRuleViewer(): EditRuleViewer | null {
  const data = useSharedCrewMode(true, { fetchOnMount: false }).data
  // Stable while the mode answer is unchanged: the transcript renderers memo on it.
  return useMemo(() => editRuleViewer(data), [data])
}

export function useSharedCrewPeople(enabled = true, { fetchOnMount = true }: { fetchOnMount?: boolean } = {}) {
  return useQuery({ queryKey: sharedCrewKeys.people, queryFn: () => timedPoll(PEOPLE_POLL_ID, () => api.sharedCrewPeople()), enabled, retry: false, refetchOnMount: fetchOnMount, retryOnMount: fetchOnMount })
}

/** Who refused the read for sign-in, or null for any other failure: a proxy's
 *  own sign-in page (`ApiError.edgeChallenge`), else the gateway, whose
 *  session does not authenticate (`ApiError.authRequired`). Duck-typed, so a
 *  suite that mocks `api/client` and rejects with a plain object is read the
 *  same way. */
const authRefusalOf = (error: unknown): 'sign-in' | 'proxy' | null => {
  const e = error as { authRequired?: unknown; edgeChallenge?: unknown } | null
  if (e?.authRequired !== true) return null
  return e.edgeChallenge === true ? 'proxy' : 'sign-in'
}

/** Whether this tab is NOT the Crew owner, from `/api/auth/me`'s `owner_ok`, read
 *  whatever the Shared Crew preview is (a relay teammate is admitted with it off
 *  too). `notOwner` is `false` until the gateway says so, so the owner's view
 *  never waits on it; a failed read is returned as `error`, not discarded.
 *  `owner` is the fail-closed reading for a surface that writes owner-only
 *  state: true only once the gateway said this tab clears the owner gate.
 *  `unsaid` is a read that finished on a gateway that does not say who owns it.
 *  `failed` is a read that failed with no answer yet: a refetch that fails after
 *  one answered keeps that answer (react-query holds `data`), so it is not.
 *  `refusal` names who refused a `failed` read for sign-in: the gateway
 *  (`sign-in`) or a proxy in front of it (`proxy`). A gateway refusal is read
 *  once more only when a renewal rotated the session after the read went out
 *  (`readQueryAfterRenewal`): never on a timer that can beat the renewal, and
 *  not while the banner is up, when the client starts none. A renewal that
 *  answers after the read stopped waiting reads it once more too.
 *  `fetching` is a read in flight.
 *  `client` names the cache for a caller that may render outside the provider. */
export function useViewerIsNotOwner(client?: QueryClient, enabled = true) {
  const query = useQuery({
    queryKey: [...sharedCrewKeys.viewer, 'owner-ok'],
    queryFn: context => readQueryAfterRenewal(context, () => api.viewerOwnerOk()),
    // `false` reads only the cached answer and sends no request.
    enabled,
    staleTime: 60_000,
    retry: false,
  }, client)
  const failed = query.data === undefined && !!query.error
  return {
    notOwner: query.data === false,
    owner: query.data === true,
    unsaid: query.data === null,
    failed,
    refusal: failed ? authRefusalOf(query.error) : null,
    fetching: query.isFetching,
    error: query.error,
    retry: query.refetch,
  }
}

/** Whether the gateway admits this tab's viewer as a Shared Crew teammate now
 *  (`/api/auth/me`'s `teammate_admitted`). False until the gateway says so, and on a
 *  failed read; `failed` is a read that failed with no answer yet. */
export function useViewerIsAdmittedTeammate(client?: QueryClient, enabled = true) {
  const query = useQuery({
    queryKey: [...sharedCrewKeys.viewer, 'teammate-admitted'],
    queryFn: context => readQueryAfterRenewal(context, () => api.viewerTeammateAdmitted()),
    staleTime: 60_000,
    retry: false,
    // `false` reads only the cached answer and sends no request.
    enabled,
  }, client)
  return {
    admitted: query.data === true,
    // Held through a re-read that is still running, so a notice does not flicker off.
    failed: query.data === undefined && (!!query.error || query.errorUpdateCount > 0),
    retry: query.refetch,
  }
}

/** A teammate's own principal for the account surfaces, read only once
 *  `useViewerIsNotOwner` says this tab is not the owner's, so the owner's view
 *  never reads it. `failed` is a read that failed with no answer yet, held
 *  through a retry (`failedWithNoData`); `retry` refetches it. */
export function useTeammatePrincipal(notOwner: boolean) {
  const query = useSharedCrewViewer(notOwner)
  const failed = notOwner && failedWithNoData(query)
  return { principal: query.data, failed, retry: query.refetch }
}

/** Whether this Crew shows who did what (bylines, decision attribution,
 *  presence), decided the way the session list decides it: only with the
 *  Shared Crew preview on or on a relay team Crew, and someone besides the
 *  owner joined (`showsTeamAttribution`). `null` while that is not known: a read it rests
 *  on (capabilities, then mode and people) has no answer yet, or failed with
 *  none. The read failures are SessionCollabStrip's to show, once per chat. */
export function useTeamAttributionState(): boolean | null {
  const { capabilities, data: answered } = useSharedCrewCapabilities()
  const previewOn = sharedCrewPreviewOn(capabilities)
  const usable = capabilityUsable(capabilities.attribution)
  // The mode is read whatever the preview is: it says whether this is a relay team Crew.
  const modeQuery = useSharedCrewMode(usable)
  const relayTeam = relayTeamCrew(modeQuery.data)
  const attributes = usable && (previewOn || relayTeam)
  const people = useSharedCrewPeople(attributes)
  const rows = people.data?.people
  const mode = modeQuery.data === undefined ? null : effectiveMode(modeQuery.data, {
    teamPath: sharedAccessConfigured(capabilities),
    othersSeen: (rows ?? []).some(row => !row.is_viewer),
  })
  if (showsTeamAttribution({ previewOn, relayTeam, attributes, mode, joined: someoneJoined(rows) })) return true
  if (answered === undefined) return null
  // Whether this is a relay team Crew is not known until the mode answers, and a
  // failed read leaves it unknown: `false` would draw a teammate's message as the reader's own.
  if (usable && modeQuery.data === undefined) return null
  if (attributes && (modeQuery.data === undefined || people.data === undefined)) return null
  return false
}

/** `useTeamAttributionState` for a surface that stays hidden until the Crew is
 *  known to attribute. */
export function useTeamAttribution(): boolean {
  return useTeamAttributionState() === true
}

export function useSharedCrewCapacity(enabled = true) {
  return useQuery({ queryKey: sharedCrewKeys.capacity, queryFn: () => api.sharedCrewCapacity(), enabled, retry: false })
}

export function useSessionWork(sessionKey: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: sharedCrewKeys.work(sessionKey ?? ''),
    queryFn: () => api.sharedCrewWork(sessionKey ?? ''),
    enabled: enabled && !!sessionKey,
    retry: false,
  })
}

export function useSessionPresence(sessionKey: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: sharedCrewKeys.presence(sessionKey ?? ''),
    queryFn: () => api.sharedCrewPresence(sessionKey ?? ''),
    enabled: enabled && !!sessionKey,
    retry: false,
  })
}

/** `enabled = false` reads the cache without fetching, for a card's label and settled line: the chat's `SessionCollabStrip` owns the read and its failure notice. */
export function useSessionDecisions(sessionKey: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: sharedCrewKeys.decisions(sessionKey ?? ''),
    queryFn: () => api.sharedCrewDecisions(sessionKey ?? ''),
    enabled: enabled && !!sessionKey,
    retry: false,
  })
}

/** The session's send revision, read on open and after every reconnect (the
 *  socket's open invalidates `shared-crew`), then kept current by frames. The
 *  revision it reads is what this tab's next send is based on, and a send pressed
 *  before the first answer waits for it (`sendRevisionSeed`), so that first read goes
 *  ahead of the thirty or so a page load has in line. */
export function useSessionSendState(sessionKey: string | null | undefined, enabled = true) {
  const client = useQueryClient()
  const query = useQuery({
    queryKey: sharedCrewKeys.sendState(sessionKey ?? ''),
    queryFn: ctx => frontUntilRead(ctx, () => api.sharedCrewSendState(sessionKey ?? '')),
    structuralSharing: latestSendState,
    enabled: enabled && !!sessionKey,
    retry: false,
  })
  useEffect(() => {
    if (sessionKey) noteSendRevision(sessionKey, client.getQueryData<SendState | null>(sharedCrewKeys.sendState(sessionKey))?.revision)
  }, [client, sessionKey, query.data])
  return query
}

/** Who holds the session's composer typing lease, read on open and after every
 *  reconnect, then kept current by `shared_crew.typing_lease` frames. */
export function useSessionTypingLease(sessionKey: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: sharedCrewKeys.typingLease(sessionKey ?? ''),
    queryFn: () => api.sharedCrewTypingLease(sessionKey ?? ''),
    enabled: enabled && !!sessionKey,
    retry: false,
  })
}
