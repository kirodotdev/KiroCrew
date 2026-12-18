/**
 * What a dashboard chat address `/chat/<segment>` names when the page MOUNTS on
 * it with no `?sid=` of its own.
 *
 * A segment shaped as a session key or short name is that `?sid=` link
 * (`sid`): the mount writes it into the address and every `?sid=` behaviour
 * applies. Any other segment (`segment`) is read by the page's own first pick
 * only ({@link addressedFirstPick}): a listed key, else an openable title slug,
 * else the usual pick with a notice saying why.
 */
import { matchPath } from 'react-router-dom'
import { normalizeRunSessionKey } from '../../components/workflows/runModel'
import { CREW_LINK_PARAMS } from '../../lib/crewDeepLink'
import type { ChatSlot } from '../../types'
import { isUntitledSession, sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { sessionKeyFrom, sessionShortNameFrom } from '../../utils/sessionKeys'
import { toSlug } from '../../utils/shareUrl'
import { firstChatFallback } from './sharedCrewLanding'

export interface ChatPathSegment {
  /** The `?sid=` value a key- or short-name-shaped segment stands for. */
  sid: string | null
  /** Any other non-empty segment, for the first pick. */
  segment: string | null
}

const NONE: ChatPathSegment = { sid: null, segment: null }

/** The path segment as typed (`Alpha%20Plan` -> `Alpha Plan`); a malformed
 *  escape is kept as it stands. */
function decodeSegment(segment: string): string {
  try { return decodeURIComponent(segment) } catch { return segment }
}

/** The segment of a `/chat/<segment>` mount address, unless the address
 *  already says what to open: `sid` / `slot`, `new=1`, or the hub crew address. */
export function chatPathSegment(pathname: string, params: URLSearchParams): ChatPathSegment {
  const raw = decodeSegment(matchPath('/chat/:slug', pathname)?.params.slug ?? '').trim()
  if (!raw) return NONE
  if (params.get('sid') || params.get('slot') || params.get('new') === '1') return NONE
  if (CREW_LINK_PARAMS.some(name => params.has(name))) return NONE
  const sid = sessionKeyFrom(raw) ?? sessionShortNameFrom(raw)
  return sid ? { sid, segment: null } : { sid: null, segment: raw }
}

/** The slug a session's address carries: the URL writer's own rule, and the
 *  one a title segment is compared with. Empty for an untitled session. */
export function sessionAddressSlug(slot: Pick<ChatSlot, 'key' | 'title'>): string {
  return slot.title && !isUntitledSession(slot) ? toSlug(slot.title) : ''
}

export type AddressedPick =
  | { kind: 'open'; key: string }
  /** Some row has the slug and the Shared Crew reads have not answered. */
  | { kind: 'wait' }
  | { kind: 'not_found' }
  /** Every row with the slug was started by another person. */
  | { kind: 'started_by_other'; title: string }

/**
 * The first pick's answer to *segment*: a listed row with that exact key (any
 * kind, whoever started it), else the rows whose address slug is the segment's,
 * the auto-open rows (*eligible*) first and the other rows only when the
 * creator rule keeps none of those.
 */
export function addressedFirstPick<T extends Pick<ChatSlot, 'key' | 'title' | 'attribution'>>(
  segment: string,
  rows: readonly T[],
  eligible: readonly T[],
  viewerIds: ReadonlySet<string> | null,
  waiting: boolean,
): AddressedPick {
  const key = normalizeRunSessionKey(segment.trim())
  if (rows.some(row => row.key === key)) return { kind: 'open', key }
  const slug = toSlug(segment)
  if (!slug) return { kind: 'not_found' }
  const eligibleKeys = new Set(eligible.map(row => row.key))
  const tier1 = eligible.filter(row => sessionAddressSlug(row) === slug)
  const tier2 = rows.filter(row => !eligibleKeys.has(row.key) && sessionAddressSlug(row) === slug)
  const dropped = tier1[0] ?? tier2[0]
  if (!dropped) return { kind: 'not_found' }
  if (waiting) return { kind: 'wait' }
  const target = firstChatFallback(tier1, viewerIds) ?? firstChatFallback(tier2, viewerIds)
  return target ? { kind: 'open', key: target.key } : { kind: 'started_by_other', title: sessionDisplayTitle(dropped) }
}
