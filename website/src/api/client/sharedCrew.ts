/**
 * Shared Crew reads, the cancel write, and the owner's Tailscale invite calls.
 *
 * Every read except the mode degrades: a gateway that does not serve a route
 * answers 404 and the method resolves `null`, which the UI renders as "not
 * available on this Crew" rather than as an error. Any other failure, and any
 * failure of the mode read, throws through `j` as usual.
 * Filtering, paging and counting happen on the server; the client sends the
 * query and renders the page it gets back.
 */
import type { AcceptedWork, CapacityResponse, CreatorFilter, PublicPrincipal, SendState, SharedCrewCapabilities, SharedCrewPreviewSetting, TypingLease } from '../sharedCrew'
import { isAcceptedWork } from '../sharedCrewUi'
import type {
  DecisionsResponse,
  Maybe,
  PeopleResponse,
  PersonDisplay,
  PersonDisplayBody,
  PresenceResponse,
  SharedCrewSessionPage,
  WorkListResponse,
} from '../sharedCrewUi'
import type { CrewModeResponse } from '../sharedCrewMode'
import type { SsmCreated, SsmStatus } from '../sharedCrewSsm'
import { CONFIRM_IRREVERSIBLE_HEADER, type CreateInvitesBody, type FirstShareView, type TailscaleInvite, type TailscaleInvitesStatus } from '../sharedCrewInvites'
import type { ClientTransport } from './transport'

export interface SharedCrewSessionQuery {
  creator: CreatorFilter
  q?: string
  cursor?: string
  limit?: number
}

/** A cancel answer: the next state, or the server's current state on a stale revision. */
export type CancelWorkResult =
  | { ok: true; work: AcceptedWork | null }
  | { ok: false; conflict: true; current: AcceptedWork | null; code: string }

/** A Start now answer. A refusal the button explains keeps its code; any other failure throws. */
export type StartNowResult =
  | { ok: true }
  | { ok: false; code: 'start_now_limit' | 'memory_floor' | 'not_queued' }

const START_NOW_REFUSALS: Record<string, number> = { not_queued: 409, start_now_limit: 429, memory_floor: 503 }

export function createSharedCrewEndpoints({ get, post, put, del, j, jSharedCrewPreview }: ClientTransport) {
  const read = async <T,>(url: string): Promise<Maybe<T>> => {
    const r = await get(url)
    if (r.status === 404) return null
    return await j(r) as T
  }
  const requests = {
    sharedCrewCapabilities: () => read<SharedCrewCapabilities>('/api/shared-crew/capabilities'),
    sharedCrewSessions: (query: SharedCrewSessionQuery) => {
      const params = new URLSearchParams({ creator: query.creator })
      if (query.q) params.set('q', query.q)
      if (query.cursor) params.set('cursor', query.cursor)
      if (query.limit) params.set('limit', String(query.limit))
      return read<SharedCrewSessionPage>('/api/shared-crew/sessions?' + params)
    },
    sharedCrewPeople: () => read<PeopleResponse>('/api/shared-crew/people'),
    /** The mode route is the one read that never degrades: a 404 throws like any
     *  other failure, because an unreadable mode is an error, never a personal Crew. */
    sharedCrewMode: async (): Promise<CrewModeResponse> => await j(await get('/api/shared-crew/mode')) as CrewModeResponse,
    /** The viewer's server-derived principal from `/api/auth/me`, or `null` when
     *  this gateway does not report one. Never sent back as "who I am". */
    sharedCrewViewer: async (): Promise<Maybe<PublicPrincipal>> => {
      const r = await get('/api/auth/me')
      if (r.status === 404) return null
      const body = await j(r) as { principal?: PublicPrincipal } | null
      return body?.principal?.id ? body.principal : null
    },
    /** Whether this caller clears the owner gate (`/api/auth/me`'s `owner_ok`);
     *  `null` when the gateway does not report it (404, or no `owner_ok` field).
     *  Any other failure throws, so a reader can tell "unknown" from "not said".
     *  Read whatever the Shared Crew preview is. */
    viewerOwnerOk: async (): Promise<boolean | null> => {
      const r = await get('/api/auth/me')
      if (r.status === 404) return null
      const body = await j(r) as { owner_ok?: unknown } | null
      return typeof body?.owner_ok === 'boolean' ? body.owner_ok : null
    },
    /** Whether the gateway admits this caller as a Shared Crew teammate now
     *  (`/api/auth/me`'s `teammate_admitted`); `null` when not reported. */
    viewerTeammateAdmitted: async (): Promise<boolean | null> => {
      const r = await get('/api/auth/me')
      if (r.status === 404) return null
      const body = await j(r) as { teammate_admitted?: unknown } | null
      return typeof body?.teammate_admitted === 'boolean' ? body.teammate_admitted : null
    },
    /** The actions this Crew keeps for its owner, for a viewer who is not the
     *  owner (`/api/auth/me`'s `owner_only_actions`); `null` when not reported. */
    viewerOwnerOnlyActions: async (): Promise<string[] | null> => {
      const r = await get('/api/auth/me')
      if (r.status === 404) return null
      const body = await j(r) as { owner_only_actions?: unknown } | null
      return Array.isArray(body?.owner_only_actions) ? body.owner_only_actions.map(String) : null
    },
    sharedCrewCapacity: () => read<CapacityResponse>('/api/shared-crew/capacity'),
    sharedCrewWork: (sessionKey: string) =>
      read<WorkListResponse>('/api/shared-crew/work?' + new URLSearchParams({ session_key: sessionKey })),
    sharedCrewPresence: (sessionKey: string) =>
      read<PresenceResponse>('/api/shared-crew/presence?' + new URLSearchParams({ session_key: sessionKey })),
    sharedCrewDecisions: (sessionKey: string) =>
      read<DecisionsResponse>('/api/shared-crew/decisions?' + new URLSearchParams({ session_key: sessionKey })),
    sharedCrewSendState: (sessionKey: string) =>
      read<SendState>('/api/shared-crew/send-state?' + new URLSearchParams({ session_key: sessionKey })),
    sharedCrewTypingLease: (sessionKey: string) =>
      read<TypingLease>('/api/shared-crew/typing-lease?' + new URLSearchParams({ session_key: sessionKey })),
    /** Take the session's typing lease over (preview only); the answer is the new lease. */
    sharedCrewTakeOverTypingLease: async (sessionKey: string): Promise<TypingLease> =>
      await j(await post('/api/shared-crew/typing-lease/takeover', { session_key: sessionKey })) as TypingLease,
    /** In-Crew Tailscale invites. Owner-only on the server; a 404 means this
     *  gateway has no invite routes, read as "not available". */
    tailscaleInvites: () => read<TailscaleInvitesStatus>('/api/shared-crew/tailscale/invites'),
    tailscaleConnect: async (key: string): Promise<TailscaleInvitesStatus> =>
      await j(await post('/api/shared-crew/tailscale/credential', { key })) as TailscaleInvitesStatus,
    /** Removing the key cannot be undone: callers confirm first, and the header says so. */
    tailscaleDisconnect: async (): Promise<TailscaleInvitesStatus> =>
      await j(await del('/api/shared-crew/tailscale/credential', undefined, undefined, CONFIRM_IRREVERSIBLE_HEADER)) as TailscaleInvitesStatus,
    tailscaleCreateInvites: async (body: CreateInvitesBody): Promise<{ invites: TailscaleInvite[] }> =>
      await j(await post('/api/shared-crew/tailscale/invites', body)) as { invites: TailscaleInvite[] },
    tailscaleResendInvite: async (id: string): Promise<void> => {
      await j(await post('/api/shared-crew/tailscale/invites/' + encodeURIComponent(id) + '/resend'))
    },
    tailscaleRevokeInvite: async (id: string): Promise<{ revoked: string; member_removed: boolean }> =>
      await j(await del('/api/shared-crew/tailscale/invites/' + encodeURIComponent(id))) as { revoked: string; member_removed: boolean },
    tailscaleUploadAvatar: async (dataBase64: string): Promise<{ avatar_id: string }> =>
      await j(await post('/api/shared-crew/tailscale/avatars', { data_base64: dataBase64 })) as { avatar_id: string },
    /** Set the name and picture shown for a person, by stable Tailscale user id.
     *  Any admitted person may set them for anyone. Display only. */
    sharedCrewSetPersonDisplay: async (userId: string, body: PersonDisplayBody): Promise<PersonDisplay> =>
      await j(await put('/api/shared-crew/people/' + encodeURIComponent(userId) + '/display', body)) as PersonDisplay,
    /** Sharing over AWS SSM. Owner-only; a 404 (no such route) or 403 (not the owner) reads as "not available". */
    sharedCrewSsm: async (): Promise<Maybe<SsmStatus>> => {
      const r = await get('/api/shared-crew/ssm')
      if (r.status === 404 || r.status === 403) return null
      return await j(r) as SsmStatus
    },
    sharedCrewSsmCreateInvite: async (alias: string): Promise<SsmCreated> =>
      await j(await post('/api/shared-crew/ssm/invites', { alias })) as SsmCreated,
    sharedCrewSsmRevokeInvite: async (id: string): Promise<{ revoked: boolean }> =>
      await j(await del('/api/shared-crew/ssm/invites/' + encodeURIComponent(id))) as { revoked: boolean },
    /** The first-share warning's state and counts. Owner-only. */
    sharedCrewAccess: () => read<FirstShareView>('/api/shared-crew/access'),
    sharedCrewAckFirstShare: async (): Promise<void> => {
      await j(await post('/api/shared-crew/access/first-share/ack'))
    },
    /** The owner's Shared Crew preview switch. A 404 reads as "not available";
     *  a non-owner's 403 `owner_only` still throws but is not journaled. */
    sharedCrewPreview: async (): Promise<Maybe<SharedCrewPreviewSetting>> => {
      const r = await get('/api/shared-crew/preview')
      if (r.status === 404) return null
      return await jSharedCrewPreview(r) as SharedCrewPreviewSetting
    },
    sharedCrewSetPreview: async (enabled: boolean): Promise<SharedCrewPreviewSetting> =>
      await j(await put('/api/shared-crew/preview', { enabled })) as SharedCrewPreviewSetting,
    /** Cancel exactly one work item at the revision the UI showed. A 409 is not
     *  an error: it carries the item's current state, which the UI adopts. */
    sharedCrewCancelWork: async (workId: string, expectedRevision: number): Promise<CancelWorkResult> => {
      const r = await post('/api/shared-crew/work/' + encodeURIComponent(workId) + '/cancel', { expected_revision: expectedRevision })
      if (r.status === 409) {
        const body = await r.json().catch(() => ({})) as { current?: AcceptedWork; code?: string }
        return { ok: false, conflict: true, current: body.current ?? null, code: body.code ?? 'stale_revision' }
      }
      // Accepted with no item in the body: the caller re-reads the list.
      const body = await j(r) as Partial<AcceptedWork> & { work?: AcceptedWork }
      const work = isAcceptedWork(body) ? body : isAcceptedWork(body.work) ? body.work : null
      return { ok: true, work }
    },
    /** Start the turn the tab shows as queued ahead of fair admission. Owner only. */
    chatSlotStartNow: async (slotKey: string, workId: string): Promise<StartNowResult> => {
      const r = await post('/api/chat/slots/' + encodeURIComponent(slotKey) + '/start-now', { work_id: workId })
      if (Object.values(START_NOW_REFUSALS).includes(r.status)) {
        const code = (await r.clone().json().catch(() => ({})) as { code?: unknown }).code
        if (typeof code === 'string' && START_NOW_REFUSALS[code] === r.status) return { ok: false, code: code as 'start_now_limit' | 'memory_floor' | 'not_queued' }
      }
      await j(r)
      return { ok: true }
    },
  }
  return { requests }
}
