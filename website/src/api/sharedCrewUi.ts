/**
 * Shared Crew browser-side shapes that are not frozen wire contracts, plus the
 * pure helpers the UI reads them through. The frozen contracts live in
 * `./sharedCrew` and are only imported here, never redefined.
 *
 * Every principal shown is one the server issued. Nothing here decides access:
 * a filter, a byline or a presence chip is discovery and display only.
 */
import {
  UNKNOWN_PRINCIPAL_ID,
  type AcceptedWork,
  type CapabilityState,
  type CapacityResponse,
  type MembershipLink,
  type PresenceEntry,
  type PublicPrincipal,
  type ReasonCode,
  type SessionAttribution,
  type SessionPage,
  type SetupPath,
  type SetupPathCapability,
  type SharedCrewCapabilities,
  type SharedDecision,
} from './sharedCrew'
import type { InviteRecord } from './sharedCrewInvites'
import type { CrewModeResponse } from './sharedCrewMode'
import { queryClient } from './queryClient'
import { i18nT } from '../i18n/t'

/** One row of `GET /api/shared-crew/sessions`: a catalog row plus its attribution. */
export interface SharedCrewSessionItem {
  key: string
  title?: string
  agent?: string
  messages?: number
  modified?: string | number
  created?: string | number
  attribution?: SessionAttribution
}

/** `GET /api/shared-crew/sessions` answer: the frozen page plus the echoed viewer. */
export interface SharedCrewSessionPage extends SessionPage<SharedCrewSessionItem> {
  viewer?: PublicPrincipal
  creator?: string
}

/** Where a People row's evidence came from. Unknown values read as observed. */
export type PeopleSource = 'observed' | 'session_creator' | 'session_participant' | 'directory' | 'tailscale_share'

export interface PeopleRow {
  principal: PublicPrincipal
  sources: PeopleSource[]
  /** This machine's owner. */
  is_owner?: boolean
  provenance?: string
  first_seen_at?: number | null
  last_seen_at?: number | null
  devices?: number
  sessions_created?: number
  is_viewer?: boolean
  /** `null` when this Crew cannot report usage for the person. */
  usage?: { active: number; queued: number } | null
  /** The alias and avatar the owner gave an invited teammate, bound by the
   *  server to this row's verified tailnet login. Display only. */
  member?: { alias: string; avatar_id: string; profile_pic_url: string; invite_id?: string }
  /** The stable Tailscale user id, when this Crew knows it: the key the
   *  display route edits. Absent rows cannot be renamed here. */
  tailscale_user_id?: string
  /** Set while the person has a tab open, from live presence. */
  live?: { activity: 'viewing' | 'typing' | 'idle'; session_key: string; session_title: string }
}

/** `PUT /api/shared-crew/people/{user_id}/display`. */
export interface PersonDisplayBody {
  alias: string
  avatar_data_base64?: string
  clear_avatar?: boolean
}

export interface PersonDisplay {
  user_id: string
  alias: string
  avatar_id: string
  audited: boolean
}

/** `GET /api/shared-crew/people`. The directory is a separate, authoritative list. */
export interface PeopleResponse {
  schema_version: number
  viewer?: PublicPrincipal
  directory: { state: CapabilityState; people?: PeopleRow[] }
  observed_since?: number | null
  usage_available?: boolean
  /** True when work per person is not counted at all (fair admission off): a
   *  setting, so the page says nothing, unlike a reader that failed. */
  usage_off?: boolean
  people: PeopleRow[]
}

export interface PresenceResponse {
  type: 'shared_crew.presence'
  schema_version: number
  session_key: string
  entries: PresenceEntry[]
}

export interface DecisionsResponse {
  schema_version: number
  items: SharedDecision[]
}

export interface WorkListResponse {
  schema_version?: number
  items: AcceptedWork[]
}

/** A Shared Crew read that the gateway does not serve answers `null`, not an error. */
export type Maybe<T> = T | null

export const ALL_UNAVAILABLE: SharedCrewCapabilities = {
  schema_version: 1,
  attribution: 'unavailable',
  presence: 'unavailable',
  queueing: 'unavailable',
  containment: 'unavailable',
  containment_level: 'none',
  authoritative_directory: 'unavailable',
  membership_link: '',
  remote_actions: 'unavailable',
  protocols: [],
  reasons: {},
}

/** Whether the gateway runs the Shared Crew preview (`KIROCREW_SHARED_CREW_PREVIEW=1`).
 *  Only a literal `true` turns it on: a missing field, an older gateway or a
 *  failed read all keep the sharing surfaces hidden. */
export function sharedCrewPreviewOn(capabilities: SharedCrewCapabilities): boolean {
  return capabilities.shared_crew_preview === true
}

/** Whether anyone besides the Crew owner has joined: a non-owner row this Crew
 *  saw on an authorized request (`observed`) since it started. A row known only
 *  as a session's creator (a Slack sender, say), an invite not yet used or a
 *  directory entry has not joined. A teammate viewing counts, since they joined
 *  to be here. The observed list is in memory, so after a restart the team
 *  surfaces come back once a teammate connects again. */
export function someoneJoined(rows: readonly PeopleRow[] | null | undefined): boolean {
  return (rows ?? []).some(row => !row.is_owner && !isUnknownPrincipal(row.principal) && (row.sources ?? []).includes('observed'))
}

export type PersonSource = 'tailscale' | 'ssm' | 'organization' | 'kiro_login'

/** The connection source a People row came in through, for its chip: read from
 *  the provenance the server derived, then from the row's own sources. A person
 *  at this machine came in through none (`null`). A session creator read back
 *  from a transcript carries no provenance; it takes *fallback*, the one source
 *  that can have let it in (`soleSource`), and otherwise has no chip.
 *  The same id strings as `sharedCrewMode.SourceId`, kept apart to avoid a cycle. */
export function personSource(row: PeopleRow, fallback: PersonSource | null = null): PersonSource | null {
  const p = row.provenance ?? ''
  if (p === 'kiro_relay') return 'kiro_login'
  if (p === 'ssm_invite') return 'ssm'
  if (p.startsWith('tailscale_') || (row.sources ?? []).includes('tailscale_share')) return 'tailscale'
  if ((row.sources ?? []).includes('directory')) return 'organization'
  if (p === 'local_operator') return null
  return fallback
}

/** The source a row with no provenance came in through: the only one that is on.
 *  shortcut: with two or more sources on, such a row has no chip; persisting the
 *  provenance on the creator stamp would name it. */
export function soleSource(on: readonly PersonSource[]): PersonSource | null {
  return on.length === 1 ? on[0] : null
}

/** One key per person: the login, else an e-mail label (the Kiro relay and
 *  `owner_name` label people by e-mail), case-insensitive, else the id. The same
 *  person listed once per source (the owner at this machine and over the relay,
 *  say) shares one key; two people who only share a display name do not. */
export function personKey(row: PeopleRow): string {
  const login = row.principal.display.login.trim().toLowerCase()
  // An e-mail is one key whether it came as the login or as the label.
  if (login) return login.includes('@') ? `email:${login}` : `login:${login}`
  const name = (row.principal.display.name ?? '').trim().toLowerCase()
  return name.includes('@') ? `email:${name}` : `id:${row.principal.id}`
}

/** How many people the rows name, one per `personKey`. */
export function distinctPeopleCount(rows: readonly PeopleRow[]): number {
  return new Set(rows.map(personKey)).size
}

/** The invites listed under "Invites": every pending email invite the server
 *  returns, and an accepted one until its accepting login is a current member
 *  (a row carrying `member.invite_id`), so a share that outlives its person's
 *  removal stays removable. The server alone decides what a pending invite
 *  supersedes: `sync` deletes it, and one whose delete failed is still live at
 *  Tailscale, so it is listed and removable. A link names nobody and belongs to
 *  the invite dialog. Logins compare case-insensitively. */
export function waitingInvites<T extends InviteRecord>(people: readonly PeopleRow[], invites: readonly T[]): T[] {
  const norm = (v: string) => v.trim().toLowerCase()
  const members = new Set(people.filter(row => row.member?.invite_id).map(row => norm(row.principal.display.login)).filter(Boolean))
  return invites.filter(i => {
    if (i.kind !== 'email') return false
    if (i.status === 'pending') return true
    const accepted = norm(i.accepted_login ?? '')
    return !!accepted && !members.has(accepted)
  })
}

/** The links to list in the invite dialog, from any sharing path: a reusable
 *  link while it stands, a single-use link nobody has used, and an accepted
 *  single-use link until its person is a current member, so an admitted share
 *  stays removable even when no People row exists yet. */
export function heldLinks<T extends InviteRecord>(people: readonly PeopleRow[], invites: readonly T[]): T[] {
  const norm = (v: string) => v.trim().toLowerCase()
  const members = new Set(people.filter(row => row.member?.invite_id).map(row => norm(row.principal.display.login)).filter(Boolean))
  return invites.filter(i => {
    if (i.kind !== 'link') return false
    if (i.multi_use || i.status === 'pending') return true
    const accepted = norm(i.accepted_login ?? '')
    return !!accepted && !members.has(accepted)
  })
}

/** Whether an enterprise policy closes Tailscale invites on this gateway. */
export function invitesPinnedOff(capabilities: SharedCrewCapabilities): boolean {
  return capabilities.invites?.reason === 'governance_pinned_off'
}

/** A capability the UI may lean on: `available` or `degraded`. */
export function capabilityUsable(state: CapabilityState | undefined): boolean {
  return state === 'available' || state === 'degraded'
}

export function isUnknownPrincipal(p: PublicPrincipal | null | undefined): boolean {
  return !p || p.kind === 'unknown' || p.id === UNKNOWN_PRINCIPAL_ID
}

/** The mode route's cache key (`useSharedCrewMode`, `sharedCrewKeys.mode`). */
export const SHARED_CREW_MODE_KEY = ['shared-crew', 'mode'] as const

/** Whether *p* is the Crew owner while this machine's name is all that names them:
 *  the mode route says so (`owner_label_is_machine`) and lists the owner's
 *  principal ids (`owner_ids`). Matched by id, never by name, since a teammate
 *  chooses their own display name. Read from the cache the mode read fills,
 *  never fetched, as `cachedViewerIds` reads it. */
export function isOwnerNamedByMachine(p: PublicPrincipal | null | undefined): boolean {
  if (isUnknownPrincipal(p) || !p || p.display.login) return false
  const mode = queryClient.getQueryData<CrewModeResponse>(SHARED_CREW_MODE_KEY)
  return !!mode?.owner_label_is_machine && !!mode.owner_ids?.includes(p.id)
}

/** The label to show for a principal, or `''` when the caller must say Unknown.
 *  The owner known only by this machine's name (a host name such as an EC2
 *  private DNS name, stamped on their messages and sessions) reads "Crew
 *  owner", as People names them. */
export function principalName(p: PublicPrincipal | null | undefined): string {
  if (isUnknownPrincipal(p) || !p) return ''
  if (isOwnerNamedByMachine(p)) return i18nT('sharedCrew.crew_owner')
  return (p.display.name || p.display.login || '').trim()
}

/** One or two letters for a principal's chip; never fetched, never an avatar URL. */
export function principalInitials(p: PublicPrincipal | null | undefined): string {
  const name = principalName(p)
  if (!name) return '?'
  // A name with spaces keeps its words; an email shows only the part before
  // the @, so the domain's first letter never stands in for a surname.
  const label = /\s/.test(name) ? name : name.split('@')[0] || name
  const parts = label.split(/[\s@._-]+/).filter(Boolean)
  const first = Array.from(parts[0] ?? '')
  // One piece (a bare handle) gives its first two letters, not one.
  const letters = parts.length > 1 ? [first[0], Array.from(parts[1])[0]] : first.slice(0, 2)
  return letters.join('').toUpperCase() || '?'
}

/** Read a message row's server-stamped author, or `null` when it carries none. */
export function messageAuthor(meta: Record<string, unknown> | undefined): PublicPrincipal | null {
  const raw = meta?.author
  if (!raw || typeof raw !== 'object') return null
  const a = raw as Partial<PublicPrincipal> & { display?: Partial<PublicPrincipal['display']> }
  if (typeof a.id !== 'string' || !a.id) return null
  const kind = a.kind === 'human' || a.kind === 'machine' || a.kind === 'system' ? a.kind : 'unknown'
  return {
    id: a.id,
    kind,
    display: {
      name: typeof a.display?.name === 'string' ? a.display.name : '',
      login: typeof a.display?.login === 'string' ? a.display.login : '',
      captured_at: typeof a.display?.captured_at === 'number' ? a.display.captured_at : null,
    },
    ...(typeof a.provider === 'string' && a.provider ? { provider: a.provider } : {}),
  }
}

/** A queue entry's server-stamped author as row meta (`{ author }`), from its
 *  `queue_push` frame or slot-detail listing; `{}` when it carries none. A chat
 *  that draws a waiting send as a bubble reads it like a sent row's stamp. */
export function queueEntryAuthor(meta: unknown): { author?: PublicPrincipal } {
  const author = messageAuthor(meta && typeof meta === 'object' ? meta as Record<string, unknown> : undefined)
  return author ? { author } : {}
}

/** The app that sent a user row, or `null` when no app did. The gateway stamps
 *  `meta.turnActor: "app"` on every send an app token makes. The app's id comes
 *  from `meta.author`, the app's system principal labelled `app:<name>` (the
 *  immediate send path), else from `meta.appLabel`, the verified app name a
 *  steered answer carries. `name` is empty when the row carries neither. */
export function appSender(meta: Record<string, unknown> | undefined): { name: string } | null {
  if (meta?.turnActor !== 'app') return null
  const author = messageAuthor(meta)
  const label = author?.kind === 'system' ? author.display.name : ''
  if (label.startsWith('app:')) return { name: label.slice('app:'.length) }
  const appLabel = typeof meta.appLabel === 'string' ? meta.appLabel.split('/')[0] : ''
  return { name: appLabel }
}

/** The name of the person who sent a row copied in from a shared chat's
 *  transcript (`connected_servers/incoming.py`), or `null` for any other row. The
 *  row is never the reader's own, whatever the Crew's mode: it was written on
 *  someone else's side of a chat shared through a Kiro Crew server. `''` when the server gave no name. */
export function sharedChatSender(meta: Record<string, unknown> | undefined): string | null {
  if (typeof meta?.sharedEntry !== 'number') return null
  return typeof meta.sharedBy === 'string' ? meta.sharedBy : ''
}

/** The id whose messages carry no byline: the verified viewer, so a reader's
 *  own messages stay unlabelled and everyone else's, the session creator's
 *  included, are named. Empty until the viewer read answers with a known
 *  principal: nobody stands in for the viewer, because a teammate reading the
 *  creator's session would then see the creator's messages drawn as their own. */
export function bylineSelfId(viewer: PublicPrincipal | null | undefined): string {
  return viewer && !isUnknownPrincipal(viewer) ? viewer.id : ''
}

/** The sender a user message is labelled with, or `null` for no label. The
 *  reader's own message (`selfId`, from `bylineSelfId`) needs no label; any
 *  other participant, an Unknown author included, is named. While `selfId` is
 *  not known every stamped message is named: a message is drawn as the
 *  reader's own only once the server said who the reader is. */
export function bylineFor(author: PublicPrincipal | null, selfId: string): PublicPrincipal | null {
  if (!author) return null
  return selfId && author.id === selfId ? null : author
}

/** Rows that carry state rather than a message and draw on no surface: a run of
 *  one person's messages reads past them. A `system` row is not among them,
 *  because some draw (the stop card, a skill-load card) and the rest are rare
 *  enough between two user messages that repeating the name there is harmless. */
function isStateRow(m: { role: string }): boolean {
  return m.role === 'done' || m.role === 'queued'
}

/** True when the user message at `index` continues a run of messages from the
 *  same person, so its byline would repeat the one just above it. A run breaks
 *  on a different author, an unstamped message, and any drawn row between the
 *  two (an agent reply, a tool line, a notice). An Unknown author never
 *  continues a run: two unattributed messages need not share a sender. Nor does
 *  a steer row or an app's send: a confirmed or retracted steer draws no byline,
 *  and an app's send is labelled with the app, so the message after one must
 *  carry the person's name itself. */
export function continuesAuthorRun(
  messages: ReadonlyArray<{ role: string; meta?: Record<string, unknown> }>,
  index: number,
): boolean {
  const shared = sharedChatSender(messages[index]?.meta)
  const author = messageAuthor(messages[index]?.meta)
  if (shared === null ? !author || isUnknownPrincipal(author) : !shared) return false
  for (let i = index - 1; i >= 0; i--) {
    const m = messages[i]
    if (isStateRow(m)) continue
    if (shared !== null || !author) return m.role === 'user' && sharedChatSender(m.meta) === shared
    return m.role === 'user' && !m.meta?.steer && !appSender(m.meta) && messageAuthor(m.meta)?.id === author.id
  }
  return false
}

/** The setup paths, in the order the People surface offers them. */
export const SETUP_PATH_ORDER: readonly SetupPath[] = ['tailscale', 'ssm', 'kiro_login']

/** Each setup path's availability; an older gateway that omits them reads as none. */
export function setupPathStates(capabilities: SharedCrewCapabilities): Record<SetupPath, SetupPathCapability> {
  const raw = capabilities.setup_paths
  return {
    tailscale: raw?.tailscale ?? { state: 'unavailable', reason: 'not_configured' },
    ssm: raw?.ssm ?? { state: 'unavailable', reason: 'not_configured' },
    kiro_login: raw?.kiro_login ?? { state: 'unavailable', reason: 'not_in_this_build' },
  }
}

/** True once any setup path is available, so the Crew has a shared-access path. */
export function sharedAccessConfigured(capabilities: SharedCrewCapabilities): boolean {
  const states = setupPathStates(capabilities)
  return SETUP_PATH_ORDER.some(path => states[path].state === 'available')
}

/**
 * Fold one work item into a list by `work_id`, keeping whichever copy has the
 * higher revision. A frame replayed after a reconnect, or an HTTP read that
 * lands after a newer frame, can never move an item backwards or duplicate it.
 */
export function mergeWork(list: readonly AcceptedWork[], next: AcceptedWork): AcceptedWork[] {
  const i = list.findIndex(w => w.work_id === next.work_id)
  if (i < 0) return [...list, next]
  if (list[i].revision >= next.revision) return list as AcceptedWork[]
  const copy = list.slice()
  copy[i] = next
  return copy
}

/** Same rule as {@link mergeWork} for shared decisions. */
export function mergeDecision(list: readonly SharedDecision[], next: SharedDecision): SharedDecision[] {
  const i = list.findIndex(d => d.decision_id === next.decision_id)
  if (i < 0) return [...list, next]
  if (list[i].revision >= next.revision) return list as SharedDecision[]
  const copy = list.slice()
  copy[i] = next
  return copy
}

/** Which scope a refusal or a queue is held by. */
export type LimitScope = 'principal' | 'crew' | null

const PERSONAL_REASONS: ReadonlySet<ReasonCode> = new Set<ReasonCode>(['principal_active_limit', 'principal_queue_full', 'session_create_rate'])
const CREW_REASONS: ReadonlySet<ReasonCode> = new Set<ReasonCode>(['crew_active_limit', 'crew_queue_full', 'storage_limit', 'containment_unavailable'])

export function limitScope(reason: ReasonCode | null | undefined, capacity?: CapacityResponse | null): LimitScope {
  if (capacity?.limiting_scope) return capacity.limiting_scope
  if (reason && PERSONAL_REASONS.has(reason)) return 'principal'
  if (reason && CREW_REASONS.has(reason)) return 'crew'
  return null
}

const KNOWN_REASONS: ReadonlySet<string> = new Set<ReasonCode>([
  'principal_active_limit', 'principal_queue_full', 'crew_active_limit', 'crew_queue_full',
  'session_create_rate', 'request_too_large', 'storage_limit', 'containment_unavailable',
  'queue_expired', 'run_deadline', 'runtime_error', 'grant_revoked', 'policy_changed', 'cancelled_by_user', 'access_removed',
  'stale_revision', 'already_resolved', 'idempotency_conflict', 'invalid_transition', 'not_found',
])

export function asReasonCode(code: unknown): ReasonCode | null {
  return typeof code === 'string' && KNOWN_REASONS.has(code) ? code as ReasonCode : null
}

/** A body is an `AcceptedWork` when it carries the fields the UI keys on. */
export function isAcceptedWork(value: unknown): value is AcceptedWork {
  if (!value || typeof value !== 'object') return false
  const w = value as Partial<AcceptedWork>
  return typeof w.work_id === 'string' && typeof w.state === 'string' && typeof w.revision === 'number'
}

/** Which access-management pointer the People surface may show. Never a URL. */
export function membershipPointer(link: MembershipLink | undefined): 'tailscale_admin' | 'console' | null {
  return link === 'tailscale_admin' || link === 'console' ? link : null
}
