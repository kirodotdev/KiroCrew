/**
 * The typed API error, its message extraction, and a Response -> error factory.
 *
 * Split out of `api/client.ts` so an APP can import it. `client.ts` owns the
 * transport, and its module graph pulls in `queryClient`, `installApiTransport`,
 * artifact-write bookkeeping and the error journal — side effects a standalone
 * app has no business importing just to name an error type. Apps that already
 * import `client.ts` for other reasons are unaffected; the one that does not
 * (mochi) stays independent of it.
 *
 * `client.ts` re-exports `ApiError` and `friendlyErrText`, so every existing
 * import path — and every test that mocks `../api/client` — keeps working.
 */
import { fmtList } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { looksLikeHtmlDocument, edgeChallengeMessage, noteEdgeAuthChallenge } from './edgeAuthChallenge'

/**
 * A failed API call, carrying the HTTP status so callers can branch on specific
 * codes (e.g. 404 = not found, 409 = conflict) without regex-matching the error
 * message text.
 *
 * Extends Error so existing `e instanceof Error ? e.message : String(e)`
 * fallbacks keep working.
 */
export class ApiError extends Error {
  readonly status: number
  /** The raw response body, kept so a caller can read structured fields that
   * `friendlyErrText` collapses away when it unwraps the human message. */
  readonly body: string
  /** The gateway rejected this call because the dashboard session no longer
   * authenticates (403 + `X-Auth-Required`). Call sites branch on this to drop
   * retry affordances that cannot succeed until the user re-authenticates. */
  readonly authRequired: boolean
  /** An interposed proxy answered with its own sign-in page, so no amount of
   * retrying reaches the gateway at all. Distinct from `authRequired`, which the
   * gateway's own 403 also sets and whose silent refresh recovers on retry. */
  readonly edgeChallenge: boolean
  /** The code an owner gate repeats in its `X-Crew-Refusal` header, or `''`. It
   * survives a body the deadline cut, and no proxy page carries it. */
  readonly refusal: string
  constructor(
    status: number,
    message: string,
    body = '',
    authRequired = false,
    edgeChallenge = false,
    refusal = '',
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
    this.authRequired = authRequired
    this.edgeChallenge = edgeChallenge
    this.refusal = refusal
  }
}

/** The code an owner gate's refusal names in its header (`handlers/_shared_access.py`), or `''`. */
export const refusalHeader = (r: Response): string => r.headers?.get?.('x-crew-refusal') ?? ''

/**
 * True for a rejection that means "the resource is absent" (HTTP 404), as
 * opposed to a request that FAILED. Duck-typed on `status` rather than
 * `instanceof ApiError` so a page that reads it keeps working under a mocked
 * `api/client` (the suites reject with `Object.assign(new Error(), { status })`),
 * and so any future ApiError-shaped rejection from a different transport counts.
 */
export const isNotFoundError = (e: unknown): boolean =>
  typeof e === 'object' && e !== null && (e as { status?: unknown }).status === 404

/**
 * The machine-readable `code` a refusal body carries, or `''` when the failure
 * is not an {@link ApiError} with a JSON object body naming one. Callers branch
 * on this instead of matching the human `error` text, which is prose and may be
 * localized or reworded.
 */
export const apiErrorCode = (e: unknown): string =>
  e instanceof ApiError ? errorBodyCode(e.body) : ''

/** A string field besides `code` that a refusal body carries, or `''` (see {@link apiErrorCode}). */
export const apiErrorField = (e: unknown, field: string): string =>
  e instanceof ApiError ? errorBodyField(e.body, field) : ''

/**
 * True for the gateway's refusal of a call to an app that is switched off: the
 * `app_not_enabled` code the app reverse proxy answers with. Keyed on the code,
 * not the 403, because the same routes answer 403 to other refusals too.
 */
export const isAppNotEnabledError = (e: unknown): boolean => apiErrorCode(e) === 'app_not_enabled'

/** The remote crew proxy's codes for a request that never reached the crew:
 *  the tunnel is down, has no credential, the crew did not answer, or it
 *  refused the tunnel's credential. */
const CREW_UNREACHABLE_CODES: ReadonlySet<string> = new Set(['proxy_peer_not_connected', 'proxy_no_credential', 'proxy_peer_unreachable', 'proxy_unauthorized', 'instances_manager_unavailable'])

/** Whether a call through the remote crew proxy failed because the crew could
 *  not be reached, not because the crew said no. */
export const isCrewUnreachable = (e: unknown): boolean => CREW_UNREACHABLE_CODES.has(apiErrorCode(e))

/**
 * Refusal codes that mean "this caller is not permitted", not "the call failed":
 * the relay's refusal of the app surface to a teammate (`relay_apps_teammate`,
 * `kiro_relay/limits.py`) and an owner-only route's 403 (`owner_only`,
 * `handlers/_shared_access.py`). Asking again cannot change either answer.
 */
const PERMISSION_REFUSAL_CODES: ReadonlySet<string> = new Set(['owner_only', 'relay_apps_teammate'])

/**
 * True for a 403 whose `code` is one of {@link PERMISSION_REFUSAL_CODES}: a
 * deliberate "not for you" that a reader shows neutrally or answers by hiding
 * its control, never as a red failure with a retry.
 *
 * Narrow on purpose. A session-expiry 403 (`authRequired`) is excluded, since a
 * refreshed cookie does recover it; so is any 403 with another code, a 5xx and a
 * network rejection, all of which stay errors. Duck-typed on `status`, `body`
 * and `authRequired` like {@link isNotFoundError}, so a suite that rejects with
 * `Object.assign(new Error(), { status, body })` is read the same way.
 */
export const isPermissionRefusal = (e: unknown): boolean => {
  if (typeof e !== 'object' || e === null) return false
  const { status, body, authRequired } = e as { status?: unknown; body?: unknown; authRequired?: unknown }
  if (status !== 403 || authRequired === true || typeof body !== 'string') return false
  return PERMISSION_REFUSAL_CODES.has(errorBodyCode(body))
}

/** Only the owner gate's two refusals end a mint-state poll. */
export function ownerGateRefusal(error: unknown): 'owner_only' | 'stale' | null {
  if (!(error instanceof ApiError)) return null
  const code = apiErrorCode(error)
  if (error.status === 403 && !error.authRequired && code === 'owner_only') return 'owner_only'
  if (error.status === 401 && code === 'stale_session_reauth') return 'stale'
  return null
}

/**
 * The `code` a raw refusal body names, or `''`. The body-level half of
 * {@link apiErrorCode}, for readers that run before an ApiError exists --
 * `friendlyErrText` builds the ApiError's message from the raw body.
 */
const errorBodyCode = (body: string): string => errorBodyField(body, 'code')

const errorBodyField = (body: string, field: string): string => {
  try {
    const parsed = JSON.parse(body) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return ''
    const value = (parsed as Record<string, unknown>)[field]
    return typeof value === 'string' ? value : ''
  } catch {
    return ''
  }
}

type AttachedRow = { id: string; state: string }

/**
 * What a `slot_subagents_running` refusal body says keeps the slot attached, as
 * lines to show under the refusal: each unfinished run and queued spawn as
 * `id (state)`, then a could-not-check line when the run probe could not answer
 * (`runs: null`) or the queued listing is incomplete (`queued_partial`). `''` for
 * any other body.
 */
export const slotAttachedDetail = (body: string): string => {
  if (errorBodyCode(body) !== 'slot_subagents_running') return ''
  const { runs, queued, queued_partial } = JSON.parse(body) as {
    runs?: AttachedRow[] | null, queued?: AttachedRow[], queued_partial?: boolean
  }
  const rows = [...(runs ?? []), ...(queued ?? [])].map(row => `${row.id} (${row.state})`)
  const lines = rows.length ? [i18nT('api.client.subagents_still_running_or_queued', { list: fmtList(rows) })] : []
  if (runs === null || queued_partial) lines.push(i18nT('api.client.subagents_could_not_be_checked'))
  return lines.join('\n')
}

/**
 * Is a rejected subagent retry a BENIGN, self-caused no-op rather than a failure
 * to report? The one such case is the backend's `409 retry_superseded`: the run
 * was already picked up by another retry or a `spawn_continue` (a double-click,
 * two tabs), so retrying it again would double-run its task; the refusal is
 * correct and there is nothing left to retry. Everything else (404 not found,
 * 429 capacity, 503, an older gateway's codeless 409, a proxy's HTML) is a
 * genuine failure worth a count. Shared by every "Retry failed" control so they
 * count the same rejections.
 */
export const isBenignSupersededRetry = (reason: unknown): boolean =>
  reason instanceof ApiError && reason.status === 409 && apiErrorCode(reason) === 'retry_superseded'

/** The refusal a decide control raises when it names no request: nothing live
 *  stands behind it, so it is answered like the server's own 404 for an
 *  approval that is gone (`isTerminalApprovalRefusal`), in the one sentence
 *  every approval surface shows for that. */
export const noPendingApprovalError = (): ApiError =>
  new ApiError(404, i18nT('components.approvalCard.approval_no_longer_pending'))

/** True when an approval refusal is terminal — the approval itself is gone (404,
 *  the endpoint's `no pending approval` 400, or a 409 `already_resolved`: another
 *  click settled it first, so every retry of this press gets the same answer).
 *  Duck-typed like {@link isNotFoundError}. */
export const isTerminalApprovalRefusal = (e: unknown): boolean => {
  if (typeof e !== 'object' || e === null) return false
  const r = e as { status?: unknown; message?: unknown; authRequired?: unknown }
  // 403 + re-auth leaves the approval live once the user signs back in.
  if (r.authRequired) return false
  if (r.status === 409) return apiErrorCode(e) === 'already_resolved'
  return r.status === 404 || (r.status === 400 && r.message === 'no pending approval')
}

/**
 * Does this failure come from an interposed proxy's own sign-in page?
 *
 * Lives here rather than in `api/client` so `api/queryClient` can read it: client
 * imports queryClient to invalidate caches, so the reverse import would be a cycle.
 *
 * Narrower than the gateway's own `authRequired`, deliberately. That 403 also needs a
 * person, but there `attemptSilentRefresh` plus the one retry recovers a slept-laptop
 * cookie invisibly -- a successful refresh invalidates only `['auth-me']` and
 * `staleTime` is `Infinity`, so a query whose retry was cancelled holds an error card
 * until something else invalidates its key. A proxy challenge has no such recovery:
 * the request never reached the gateway.
 */
export const isEdgeChallengeError = (e: unknown): boolean =>
  e instanceof ApiError && e.edgeChallenge

/**
 * Is this a live-slot cap refusal? The gateway answers 409 with
 * `{"code":"slot_cap_reached"}` (global) or `creator_slot_cap_reached`
 * (per-caller) when a new session cannot open because too many are live.
 * An older gateway, or a remote crew on one, answers the same codes with 429,
 * so both statuses are accepted.
 * Matches the parsed `code` EXACTLY, not a substring of the body, so an
 * unrelated 409 or 429 whose message happens to mention it is not misread.
 */
export const isSlotCapError = (status: number, body: string): boolean => {
  if (status !== 409 && status !== 429) return false
  const code = errorBodyCode(body)
  return code === 'slot_cap_reached' || code === 'creator_slot_cap_reached'
}

/**
 * The `code` a save answers when the settings file it writes was changed outside
 * the app and that change still waits for review: the save would replace the
 * change, so the gateway refuses it until the owner applies or discards it.
 */
export const FILE_PENDING_REVIEW_CODE = 'file_pending_review'

/** Where that change is reviewed: the pending card on Settings > Security. */
export const FILE_PENDING_REVIEW_URL = '/settings/security?highlight=security.config-pending'

/** The message every such refusal shows, whichever save hit it. */
export const filePendingReviewMessage = (): string => i18nT('api.client.file_pending_review')

/**
 * The `code` a save answers when `config.json` does not parse: the gateway runs on
 * defaults and refuses every write, leaving the file as it is.
 */
export const CONFIG_UNREADABLE_CODE = 'config_unreadable'

/**
 * Where the line to fix is named: the bell note the gateway posts for a config
 * file that does not parse (`notifications/config_syntax_note.py`, key
 * `config-syntax-error`), opened on the Notifications page.
 */
export const CONFIG_UNREADABLE_URL = '/notifications?note_key=config-syntax-error'

/** The message every such refusal shows, whichever save hit it. */
export const configUnreadableMessage = (): string => i18nT('api.client.config_unreadable')

/**
 * The same refusal on Customize step 2, which keeps the answers in memory and
 * names its own way forward: Next retries, a second Skip leaves without saving.
 */
export const configUnreadableAnswersMessage = (): string => i18nT('api.client.config_unreadable_answers')

/**
 * The same refusal at Import setup's done mark. Only the mark failed: an import
 * that ran before it was written and stays (the "Close setup for now" hint
 * beside it says so), so the line must not say "nothing was saved", which
 * would send the person to import again.
 */
export const configUnreadableSetupMessage = (): string => i18nT('api.client.config_unreadable_setup')

/**
 * Where config.json stops parsing, as a `config_unreadable` refusal of
 * `PATCH /api/config/kirocrew` names it: always the file's path, plus the line,
 * column and the parser's own (English) reason when the file does not parse.
 * Null for any other failure, or a refusal that names no path (an older gateway).
 */
export const configUnreadableWhere = (e: unknown): {
  path: string
  at: { line: number; column: number; reason: string } | null
} | null => {
  if (!(e instanceof ApiError) || errorBodyCode(e.body) !== CONFIG_UNREADABLE_CODE) return null
  let parsed: Record<string, unknown>
  try {
    parsed = JSON.parse(e.body) as Record<string, unknown>
  } catch {
    return null
  }
  const { path, line, column, reason } = parsed
  if (typeof path !== 'string' || !path) return null
  const at = Number.isInteger(line) && Number.isInteger(column) && typeof reason === 'string'
    ? { line: line as number, column: column as number, reason }
    : null
  return { path, at }
}

/**
 * The reason a save failed, on a screen drawn before the app (the Kiro
 * prerequisite gate, Harness setup). A config.json refusal there can't link the
 * bell note that names the line, so the sentence names the file and, when it
 * does not parse, the line and column. Every other failure reads as
 * {@link saveFailureText} does.
 */
export const outsideAppSaveFailureText = (err: unknown, fallback: string): string => {
  const where = configUnreadableWhere(err)
  if (!where) return saveFailureText(err, fallback)
  return where.at
    ? i18nT('api.client.config_unreadable_outside_app', { path: where.path, ...where.at })
    : i18nT('api.client.config_unreadable_outside_app_path', { path: where.path })
}

/**
 * A pending-review refusal on a screen drawn before the app. Settings -> Security
 * is reachable only through a control on that screen that leaves it (*exit*, its
 * real label); with none, the line says only what happened.
 */
export const filePendingReviewOutsideAppMessage = (exit: string | null): string => exit
  ? i18nT('api.client.file_pending_review_outside_app_exit', { control: exit })
  : i18nT('api.client.file_pending_review_outside_app')

/**
 * The reason a save failed, when the gateway named one by a code this page has
 * its own message for, else *fallback* (the save's own failure line). Every
 * settings save reads its error through this, so a refusal that has a way
 * forward says so wherever it was hit.
 */
export const saveFailureText = (err: unknown, fallback: string): string => {
  const code = apiErrorCode(err)
  if (code === CONFIG_UNREADABLE_CODE) return configUnreadableMessage()
  if (code === FILE_PENDING_REVIEW_CODE) return filePendingReviewMessage()
  return fallback
}

/** The first of `keys` a JSON object body sets, when it is a non-blank string, else `''`. */
const jsonMessage = (trimmed: string, keys: readonly string[]): string => {
  if (!trimmed.startsWith('{')) return ''
  try {
    const parsed = JSON.parse(trimmed)
    const msg = keys.map((key) => parsed?.[key]).find((value) => typeof value === 'string' && value.trim())
    if (msg) return msg
  } catch { /* not JSON — the caller falls back */ }
  return ''
}

/**
 * True when a 429 came from in front of the gateway (the tunnel edge, the Kiro
 * relay, another proxy) rather than from the gateway: exactly the 429s
 * `friendlyErrText` reads as a wait-and-retry.
 *
 * The edge rejects a burst before the request reaches the gateway, so nothing
 * was applied and re-sending is safe. A 429 the gateway sends is a decision (a
 * live-slot cap, a full queue) that names its reason, and re-sending it would
 * only repeat a refusal the user needs to read.
 */
export const isEdgeThrottleBody = (body: string): boolean =>
  !isSlotCapError(429, body) && jsonMessage(body.trim(), ['error', 'detail']) === ''

/**
 * Map raw edge/proxy error bodies to a human-readable message. A dashboard
 * served through Builder Tunnels sits behind API Gateway, whose throttle
 * response is the opaque `{"message":"Rate exceeded","throttlingReasons":null}`
 * — rendering that verbatim in an error card is a terrible UX. The mapped
 * message only ever shows after the 429 retry ladders are exhausted: the
 * QueryClient's (api/queryClient.ts) for reads, `retryEdgeThrottle`
 * (api/edgeThrottleRetry.ts) for writes. A 429 the gateway sends itself names its
 * reason in `error` (a channel limit, a full queue), which the user is shown
 * instead; the edge throttle carries only `message`, so it never matches.
 *
 * Returns `''` for a body carrying no human message: a caller with a sentence of
 * its own supplies it, and the transport falls back to {@link statusErrText}.
 * The raw body remains on `ApiError.body` for diagnostics.
 */
export const friendlyErrText = (status: number, body: string): string => {
  const trimmed = body.trim()
  // The live-slot caps -- `slot_cap_reached` (global) and
  // `creator_slot_cap_reached` (per-caller) -- are hit by Duplicate/Fork (each
  // mints a new slot) once too many session tabs are open; a generic "wait a few
  // seconds and reload" is a dead end there, because a reload re-restores the
  // same open tabs straight back over the cap, so the guidance names the one
  // thing that clears it. The gateway answers them 409; an older one answered
  // 429, so the check runs before either status branch. Match the parsed `code`
  // EXACTLY, not a substring of the body, so an unrelated refusal whose message
  // happens to contain the text does not get the wrong copy.
  if (isSlotCapError(status, body)) {
    return i18nT('api.client.too_many_open_sessions_http_429_close_old')
  }
  // Shown in the reader's language, not the gateway's English sentence; the
  // code decides, never the prose.
  if (errorBodyCode(body) === FILE_PENDING_REVIEW_CODE) return filePendingReviewMessage()
  // `config_unreadable` is NOT mapped here: other routes send it for other files
  // (mcp.json, channel settings), so only `saveFailureText`, at config.json
  // saves, turns it into the config.json sentence.
  if (status === 429) {
    // Any other 429 the gateway sent names its reason in `error`; one with no
    // reason was sent by something in front of it and is a wait-and-retry. Name
    // the sender only when its body says who it is: the Kiro relay answers
    // `{"reason": "rate_limited"}`, the tunnel edge (API Gateway) answers
    // `{"message": "Rate exceeded"}`. Anything else stays neutral.
    const gatewayReason = jsonMessage(trimmed, ['error', 'detail'])
    if (gatewayReason) return gatewayReason
    const sender = jsonMessage(trimmed, ['reason'])
    if (sender === 'rate_limited') return i18nT('api.client.relay_rate_limited_http_429')
    if (jsonMessage(trimmed, ['message']) === 'Rate exceeded') {
      return i18nT('api.client.rate_limited_by_the_tunnel_edge_http_429_too_man')
    }
    return i18nT('api.client.rate_limited_http_429')
  }
  // Backends return errors as {"error": "…"} (or detail/message). Unwrap the
  // field so the UI shows the human message with its real newlines, not the
  // raw JSON envelope with escaped \n and \". A sub-agent refusal also names what
  // keeps the slot attached, so every surface showing it says what to stop.
  const msg = jsonMessage(trimmed, ['error', 'detail', 'message'])
  if (msg) return [msg, slotAttachedDetail(trimmed)].filter(Boolean).join('\n')
  // A proxy that gave up waiting (504, Cloudflare-style 524) answers with its own
  // text, which names its upstream socket rather than the failure. Say what
  // happened; the raw body stays on `ApiError.body` and in the error report.
  if (status === 504 || status === 524) return i18nT('api.client.gateway_took_too_long_http_status', { status })
  // An error PAGE has no message field to unwrap, so returning it verbatim put
  // `<!DOCTYPE html><html><head><meta charset="utf…` in the dashboard's topbar.
  if (looksLikeHtmlDocument(trimmed)) return ''
  return body
}

/**
 * The message for a failure whose body carried no human message
 * ({@link friendlyErrText} returned `''`). A proxy's own 502/503 page, sent
 * while the gateway restarts or is unreachable, says the outage is temporary;
 * anything else reads `HTTP <status>` (a proxy timeout never reaches here:
 * {@link friendlyErrText} names it).
 */
export const statusErrText = (status: number, body: string): string =>
  (status === 502 || status === 503) && looksLikeHtmlDocument(body)
    ? i18nT('api.client.server_temporarily_unavailable_http_status', { status })
    : `HTTP ${status}`

/** The reads `api/transportHealth` recorded as the outage, shared by both error factories. */
const outageReads = new WeakSet<Response>()

/** Mark a read refused in front of the gateway whose message the outage recorded. */
export const markOutageRead = (r: Response): void => { outageReads.add(r) }

/**
 * A marked read's message: its own cause, then the waiting sentence. That is the
 * exact text the outage recorded for it, so only such a read's notice turns into
 * the wait line (`isOutageMessage` matches by suffix). Every other message, any
 * write's included, is unchanged and keeps its card.
 */
export const withOutageRead = (r: Response, message: string): string =>
  outageReads.has(r) ? `${message.trimEnd()} ${i18nT('components.errorNotice.waiting_for_crew')}` : message

/**
 * Read a failed `Response` and build the {@link ApiError} for it.
 *
 * For app API clients, which each used to do
 * `throw new Error(body || \`HTTP ${status}\`)` — that put the raw wire body in
 * the message, so a refusal rendered as JSON in the UI and no caller could
 * branch on the status at all.
 *
 * The body is read ONCE and tolerates a read failure (`.catch`), because a
 * refusal mid-stream must still produce the status rather than an unrelated
 * throw. The header read is equally defensive (`?.`): this function runs on the
 * failure path, so anything it throws REPLACES the real error with a misleading
 * one — a `Response`-like object without `headers` would surface "Cannot read
 * properties of undefined" where the backend had said "path is outside the
 * allowed roots". The `HTTP <status>` fallback is what the previous bare-Error
 * calls used for an empty body, so an empty-body refusal reads exactly as it did
 * before.
 *
 * Deliberately does NOT journal to `utils/errorReport` and does NOT raise the
 * stale-owner prompt, both of which `client.ts::apiFailure` does on top of this.
 * Those are dashboard-session concerns tied to the dashboard's own error banner,
 * and they are the side effects this module exists to keep out of app bundles.
 * An app that wants them can call the dashboard client instead.
 */
export async function toApiError(r: Response): Promise<ApiError> {
  const body = await r.text().catch(() => '')
  const gatewayAuth = r.status === 403 && r.headers?.get?.('X-Auth-Required') === 'true'
  // The same refusal reaches app bundles through here, and their `/apps/<app>/api/…`
  // calls traverse the same proxy, so without this they print a bare `HTTP 403`.
  // Not consulted when the gateway's own header is present: that header proves the
  // gateway answered, and its HTML denial page would otherwise match.
  const edge = gatewayAuth
    ? null
    : noteEdgeAuthChallenge(r.status, r.headers?.get?.('content-type') ?? null, body)
  const message = withOutageRead(r, edgeChallengeMessage(edge)
    || friendlyErrText(r.status, body)
    || statusErrText(r.status, body))
  // Every one of these needs a person: the gateway never saw the request, so a silent
  // retry a second later reproduces it whether a session lapsed or a firewall refused.
  const edgeChallenge = edge !== null
  return new ApiError(
    r.status,
    message,
    body,
    gatewayAuth || edgeChallenge,
    edgeChallenge,
    refusalHeader(r),
  )
}

/**
 * A 2xx whose body could not be read -- an interrupted stream (`TypeError`) or
 * an unparseable body (`SyntaxError`). The server ACCEPTED the request; only
 * the receipt is lost. A plain body read lets these surface as the raw error,
 * where a caller cannot tell them from a request that never left (`fetch`
 * rejects with a `TypeError` too), so an endpoint whose 2xx is an acceptance
 * receipt (a chat turn) wraps post-2xx failures in this class: a caller that
 * treated "accepted, unreadable" as "unsent" would offer a retry that runs the
 * turn twice. Lives here, not in `client.ts`, so the app-sdk (its own fetch
 * helper, same hazard) and the many tests that mock `client.ts` wholesale can
 * share one identity for the `instanceof` check.
 */
export class AcceptedBodyUnreadable extends Error {
  /** `response` is where the unreadable 2xx came from (`headers`, `redirected`,
   *  final `url`). A send path hands it to `readSendReceipt`, so a login page an
   *  auth proxy wrote in the endpoint's place still reads as `refused` (nothing
   *  was sent; hand the text back) instead of `unknown`. */
  constructor(
    readonly reason: unknown,
    readonly response?: Pick<Response, 'headers' | 'redirected' | 'url'>,
  ) {
    // A human sentence, not blank: every scoped-API method of every App Kit app
    // reads through the tagging helper, and app code that surfaces
    // `err.message` from a malformed 2xx must not render an empty string.
    super(i18nT('api.client.accepted_body_unreadable') as string)
    this.name = 'AcceptedBodyUnreadable'
  }
}
