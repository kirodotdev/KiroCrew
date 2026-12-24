/**
 * Whether the dashboard can reach its own gateway right now, as ONE state.
 *
 * Some failures are not about the request that hit them: the Kiro relay's
 * per-Crew stream cap, the tunnel edge's burst throttle, a proxy's own 502/503
 * page, or a dropped network. Every panel that read during one used to show
 * its own red card with the same sentence, an "Ask the agent" that cannot reach
 * the agent behind the same path, and its own retry ladder. This module turns
 * those failures into one outage: the banner (`components/ConnectionBanner`)
 * says it once, each notice steps aside (`hooks/useOutageStand`), and every
 * read waits for one shared retry time instead of retrying on its own.
 *
 * The rules:
 *
 * - An outage starts at the first such failure and ends when a request sent
 *   AFTER the last one is answered by the gateway. A request that was already
 *   out when the path broke cannot end it.
 * - The retry time honours `Retry-After` and backs off: a round that fails
 *   again doubles the wait (2 s, 4 s, 8 s ... capped at 60 s), never less than
 *   what the server asked for.
 * - Until that time a GET read is answered with the last refusal without being
 *   sent (a network failure has no refusal to repeat, so reads still go out
 *   during one). After it, one read goes out as the probe and the rest keep waiting
 *   for its answer. Writes always go out: each is a person's action and reports
 *   its own result.
 * - Only the gateway's own paths count. A remote crew's route through the
 *   hub's peer proxy (`/api/instances/<id>/proxy/...`) fails for that crew's
 *   reasons, and must not hold the hub's reads.
 */
import { friendlyErrText, isSlotCapError, markOutageRead, statusErrText } from './apiError'
import { flattenCrewApiError } from './crewApiError'
import { looksLikeHtmlDocument } from './edgeAuthChallenge'
import { parseErrorField, QUERY_READ_MARK } from '../utils/errorReport'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { i18nT } from '../i18n/t'

/**
 * Why the gateway cannot be reached, as far as the response tells.
 *
 * - `relay_rate_limited`: the Kiro relay's 429, `{"reason": "rate_limited"}`.
 * - `edge_rate_limited`: the tunnel edge's (API Gateway) 429, `{"message": "Rate exceeded"}`.
 * - `rate_limited`: any other 429 that names no gateway reason; the sender is unknown.
 * - `relay_offline`: the relay's 503 `{"reason": "crew_not_connected"}`.
 * - `proxy_unavailable`: a 502 whose body is not JSON, or a 503 whose body is a proxy's page or empty.
 * - `network`: the request never got a response.
 */
export type TransportCause =
  | 'relay_rate_limited'
  | 'edge_rate_limited'
  | 'rate_limited'
  | 'relay_offline'
  | 'proxy_unavailable'
  | 'network'

export interface TransportOutage {
  cause: TransportCause
  /** The HTTP status of the latest failure; 0 for `network`. */
  status: number
  /** Epoch ms of the next shared retry. */
  retryAt: number
  /** Every message a failure of this outage was shown with, so a notice that
   *  shows one of them knows it is this outage and not its own failure. */
  messages: readonly string[]
}

/** The 429 the gateway sends itself names its reason in `error` or `detail`. */
const namesGatewayReason = (body: string): boolean =>
  Boolean(parseErrorField(body, 'error') ?? parseErrorField(body, 'detail'))

/** A proxy's own error page, or nothing. The gateway's own 503 carries text or
 *  JSON (`could not persist UI preferences`), never an HTML document. */
const isProxyPage = (body: string): boolean => body.trim() === '' || looksLikeHtmlDocument(body.trim())

/** The gateway answers its own 502s in JSON. The one route that answers plain
 *  text (`apps/app_web_origin.py`) is an app's own origin, not a gateway path
 *  (`isGatewayRequest`). A tunnel client answers `Failed to reach <target>`. */
const isJson = (body: string): boolean => {
  try { JSON.parse(body); return true } catch { return false }
}

/**
 * The transport cause a failed response stands for, or null when the gateway
 * answered it (its own 429 or 503 names a reason, and is that panel's failure).
 * A 504 is left out on purpose: a proxy answers it for one slow request, which
 * may still have run, so it says nothing about the other requests.
 */
export function transportFailureCause(status: number, rawBody: string): TransportCause | null {
  const body = flattenCrewApiError(rawBody)
  const reason = parseErrorField(body, 'reason')
  if (status === 429) {
    if (isSlotCapError(status, body) || namesGatewayReason(body)) return null
    if (reason === 'rate_limited') return 'relay_rate_limited'
    if (parseErrorField(body, 'message') === 'Rate exceeded') return 'edge_rate_limited'
    return 'rate_limited'
  }
  if (status === 503 && reason === 'crew_not_connected') return 'relay_offline'
  if (status === 502 ? !isJson(rawBody) : status === 503 && isProxyPage(body)) return 'proxy_unavailable'
  return null
}

const BASE_WAIT_MS = 2_000
const MAX_WAIT_MS = 60_000

/** `Retry-After` in ms (seconds or an HTTP date), clamped to the backoff cap; null when absent or unreadable. */
export function retryAfterMs(header: string | null | undefined, now = Date.now()): number | null {
  if (!header) return null
  const trimmed = header.trim()
  const seconds = /^\d+$/.test(trimmed) ? Number(trimmed) * 1_000 : Date.parse(trimmed) - now
  if (!Number.isFinite(seconds)) return null
  return Math.min(Math.max(seconds, 0), MAX_WAIT_MS)
}

/** The wait before retry round `round` (0-based): doubling from 2 s, never under `Retry-After`, at most 60 s. */
export function sharedWaitMs(round: number, retryAfter: number | null): number {
  return Math.min(Math.max(retryAfter ?? 0, BASE_WAIT_MS * 2 ** round), MAX_WAIT_MS)
}

/**
 * What a held read is answered with: the last refusal, as it came. Only a
 * server in front of the gateway that answered (429, 502, 503) is kept. A
 * network failure keeps nothing, so reads still go out during one: nothing
 * asked for less traffic, and the first that gets through ends it.
 */
type KeptAnswer = { status: number; body: string; contentType: string | null }

let outage: TransportOutage | null = null
let kept: KeptAnswer | null = null
let round = 0
/** When the latest failure was received; a success only counts if it was sent later. */
let lastFailureAt = 0
let probeOut = false
/** Bumped by each probe claim, so an older probe's settle cannot free a newer one's. */
let probeGen = 0
/** How many ConnectionBanners this document has mounted (pop-outs have none). */
let banners = 0
/** Which outage this is, from 1. A drop within the settle time continues the last one. */
let outageNo = 0
/** Set while an ended outage's notices stay out of the way (OUTAGE_SETTLE_MS). */
let settling: ReturnType<typeof setTimeout> | null = null
const listeners = new Set<() => void>()
/** Bumped by the test reset, so a request sent before it cannot write after it. */
let epoch = 0

/** Read when a request leaves; pass it back with what came of it. */
export const transportEpoch = (): number => epoch

function publish(next: TransportOutage | null): void {
  outage = next
  for (const fn of listeners) {
    try { fn() } catch { /* a bad subscriber must not break the others */ }
  }
}

/** Snapshot for `useSyncExternalStore`: the same object until the state changes. */
export const getTransportOutage = (): TransportOutage | null => outage

/**
 * The outage, only while a ConnectionBanner in this document says it. A notice
 * steps aside for the banner, so where there is none (a pop-out, an embed) it
 * keeps its own card.
 */
export const getAnnouncedOutage = (): TransportOutage | null => (banners > 0 ? outage : null)

/** How long after the return a hidden notice stays hidden, while its read loads again. */
export const OUTAGE_SETTLE_MS = 10_000

/** The number of the outage that is on right now, or 0. A notice notes it when it appears. */
export const outageInProgress = (): number => (outage ? outageNo : 0)

/** The number of the outage whose read notices draw nothing now, or 0: while a
 *  banner says it, and for OUTAGE_SETTLE_MS after it ends. */
export const getQuietOutage = (): number => (banners > 0 && (outage || settling) ? outageNo : 0)

/** An on-screen ConnectionBanner claims the announcement; the returned function releases it. */
export function claimOutageBanner(): () => void {
  banners += 1
  publish(outage)
  let released = false
  const claimedIn = epoch
  return () => {
    if (released || claimedIn !== epoch) return
    released = true
    banners -= 1
    publish(outage)
  }
}

export function subscribeTransportOutage(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

/** Routes the gateway forwards to something else, whose 502/503 is that thing's:
 *  a remote crew through the peer proxy, and an app's own backend. */
const FORWARDED = /\/api\/instances\/[^/]+\/proxy\/|^\/apps\//

/** Same-origin gateway paths only; a forwarded route fails for its own reasons. */
export function isGatewayRequest(url: string): boolean {
  if (!url.startsWith('/') || url.startsWith('//')) return false
  return !FORWARDED.test(url.split(/[?#]/, 1)[0])
}

/**
 * `message` is null unless a read's error will carry it (see `outageReadMessage`):
 * a write's notice says the action failed, which it did, so it must not turn into
 * a wait line.
 */
function noteFailure(cause: TransportCause, status: number, message: string | null, answer: KeptAnswer | null, wait: number | null, sentAt: number): void {
  const now = Date.now()
  lastFailureAt = now
  kept = answer
  if (!outage) {
    if (settling) clearTimeout(settling)
    else outageNo += 1
    settling = null
    round = 0
    publish({ cause, status, retryAt: now + sharedWaitMs(0, wait), messages: message === null ? [] : [message] })
    return
  }
  // A request sent at or after the retry time is that round's attempt; its
  // failure starts the next, longer wait. One sent earlier only adds what it said.
  if (sentAt >= outage.retryAt) round += 1
  const retryAt = sentAt >= outage.retryAt
    ? now + sharedWaitMs(round, wait)
    : Math.max(outage.retryAt, wait === null ? 0 : now + wait)
  const messages = message === null || outage.messages.includes(message) ? outage.messages : [...outage.messages, message]
  publish({ cause, status, retryAt, messages })
}

function noteAnswered(sentAt: number): void {
  if (!outage || sentAt <= lastFailureAt) return
  kept = null
  round = 0
  settling = setTimeout(() => {
    settling = null
    publish(null)
  }, OUTAGE_SETTLE_MS)
  publish(null)
}

/**
 * The message a read refused this way is shown with: exactly what `apiFailure`
 * builds for a response marked by `markOutageRead` (its cause, then the waiting
 * sentence). Null when the cause is a bare `HTTP <status>` (an empty body): the
 * banner's own cause line names that status, and so does any notice of an
 * unrelated failure.
 */
function outageReadMessage(status: number, body: string): string | null {
  const flat = flattenCrewApiError(body)
  const fallback = statusErrText(status, flat)
  const cause = friendlyErrText(status, flat).trim() || (fallback === statusErrText(status, '') ? '' : fallback)
  return cause ? `${cause} ${i18nT('components.errorNotice.waiting_for_crew')}` : null
}

/**
 * Record what one gateway request came back with. `sentAt` is when it left;
 * `read` is false for a write. Reads the body of a 429, 502 or 503 through a
 * clone, so the caller still can. Only a read gets an outage message, and its
 * Response is marked so its error ends with it; a write, sent through this
 * client or any other fetch, never carries it and keeps its card.
 */
export async function noteTransportResponse(url: string, r: Response, sentAt: number, sentIn = epoch, read = true): Promise<void> {
  if (sentIn !== epoch || !isGatewayRequest(url)) return
  if (r.status !== 429 && r.status !== 502 && r.status !== 503) {
    // A 5xx without a body this module reads proves nothing either way.
    if (r.status < 500) noteAnswered(sentAt)
    return
  }
  // Duck-typed like keepIfRefused in client.ts: some callers' fakes carry no `clone`.
  if (typeof r.clone !== 'function') return
  const body = await r.clone().text().catch(() => '')
  if (sentIn !== epoch) return
  const cause = transportFailureCause(r.status, body)
  if (!cause) {
    noteAnswered(sentAt)
    return
  }
  const message = read ? outageReadMessage(r.status, body) : null
  if (message !== null) markOutageRead(r)
  const contentType = r.headers?.get?.('content-type') ?? null
  const wait = retryAfterMs(r.headers?.get?.('retry-after'))
  noteFailure(cause, r.status, message, { status: r.status, body, contentType }, wait, sentAt)
}

/**
 * Record a request that got no response at all (`fetch` rejected with a `TypeError`).
 * It records no message: a write rejected this way carries the browser's same
 * `Failed to fetch`, unchanged, so a notice cannot tell the two apart, and a
 * failed write must keep its card. Reads keep theirs too, without the hand-off.
 */
export function noteTransportRejection(url: string, error: unknown, sentAt: number, sentIn = epoch): void {
  if (!isGatewayRequest(url) || sentIn !== epoch || !(error instanceof TypeError)) return
  noteFailure('network', 0, null, null, null, sentAt)
}

/**
 * For a GET read about to go out: the held answer while the outage waits, or
 * null to send it. When the wait is over, the first read through is the probe
 * (`done` must be called when it settles) and the others are held until then.
 */
export function holdRead(url: string): { held: Promise<Response> } | { done: () => void } | null {
  if (!outage || !kept || !isGatewayRequest(url)) return null
  if (Date.now() < outage.retryAt || probeOut) {
    const answer = kept
    const replay = new Response(answer.body, {
      status: answer.status,
      headers: answer.contentType ? { 'content-type': answer.contentType } : undefined,
    })
    // The replay is a read even when the kept refusal came from a write.
    const message = outageReadMessage(answer.status, answer.body)
    if (message !== null) {
      markOutageRead(replay)
      if (!outage.messages.includes(message)) publish({ ...outage, messages: [...outage.messages, message] })
    }
    return { held: Promise.resolve(replay) }
  }
  probeOut = true
  const claimedIn = epoch
  const mine = ++probeGen
  const retryAt = outage.retryAt
  return { done: () => {
    if (claimedIn !== epoch || mine !== probeGen) return
    probeOut = false
    // An unclassified answer or abort must not leave the retry round stuck.
    if (outage?.retryAt === retryAt) {
      round += 1
      publish({ ...outage, retryAt: Date.now() + sharedWaitMs(round, null) })
    }
  } }
}

/** The Retry button: end the wait now, so the next read is the probe. */
export function retryTransportNow(): void {
  if (!outage) return
  // A probe that never got an answer must not keep every read held.
  probeOut = false
  publish({ ...outage, retryAt: Date.now() })
}

/** Whether an error is of the kind that makes an outage: no response, or a refusal in front of the gateway. */
function isOutageFailure(error: unknown): boolean {
  if (typeof error !== 'object' || error === null) return false
  const { status, body } = error as { status?: unknown; body?: unknown }
  return error instanceof TypeError
    || (typeof status === 'number' && typeof body === 'string' && transportFailureCause(status, body) !== null)
}

/**
 * The delay a query's retry should wait while an outage holds and its error is
 * one of the outage's failures: until the shared retry time, plus up to 0.5 s
 * of jitter so the reads do not all land in the same instant. Null otherwise.
 */
export function sharedRetryDelayMs(error: unknown): number | null {
  if (!outage || !isOutageFailure(error)) return null
  // While the probe is out a read is held at once, so wait at least a second
  // for its answer rather than spend every retry inside one round trip.
  return Math.max(outage.retryAt - Date.now(), probeOut ? 1_000 : 0) + Math.random() * 500
}

/**
 * Mark a query's failure that is this outage's, so a notice showing its message
 * knows it is a page's own read. Only the query cache calls this: a pressed
 * action is a mutation or a plain await, and its message stays unmarked.
 */
export function markQueryRead(error: unknown): void {
  if (getAnnouncedOutage() && error instanceof Error && isOutageFailure(error) && !isQueryReadMessage(error.message)) {
    error.message += QUERY_READ_MARK
  }
}

/**
 * True for an outage's refusal that lands just after the gateway answered again:
 * a held read (`holdRead`) repeats the old refusal, and one that was really
 * refused now would have started a new outage. It says nothing about the present.
 */
export const isLateOutageFailure = (error: unknown): boolean => !outage && settling !== null && isOutageFailure(error)

export const isQueryReadMessage = (message: string): boolean => message.includes(QUERY_READ_MARK)

/**
 * True when `message` ends with one of the outage's failure messages. A read
 * notice composes `<prefix> <message>`, so the suffix still matches it, while a
 * line that only names the same status (the banner's cause line) does not.
 */
export function isOutageMessage(current: TransportOutage | null, message: string | null | undefined): boolean {
  if (!current || !message) return false
  const text = message.trimEnd()
  return current.messages.some(m => m.trim() !== '' && text.endsWith(m.trimEnd()))
}

/**
 * Whether this outage hides "Ask the agent". A network outage does not: a socket
 * that dropped too already hides it (`gatewayConnected`), and one that stayed up
 * still reaches the agent.
 */
export const hidesHandoff = (current: TransportOutage | null): boolean =>
  current !== null && current.cause !== 'network'

function __resetTransportHealthForTests(): void {
  outage = null
  kept = null
  round = 0
  lastFailureAt = 0
  probeOut = false
  probeGen = 0
  banners = 0
  outageNo = 0
  if (settling) clearTimeout(settling)
  settling = null
  listeners.clear()
  epoch += 1
}
registerModuleStateReset(__resetTransportHealthForTests)
