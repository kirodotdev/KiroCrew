import { api } from '../../api/client'
import { askInTurn, saysSessionLoading } from '../../api/sessionLoading'
import type { LaunchOrigin, SendRaceFields } from '../../api/client/chat'
import { noteUserChat } from '../../api/membersQuery'
import { queryClient } from '../../api/queryClient'
import { clearCrewSteerNotice, noteCrewSteerReceipt } from '../../lib/crewSteerNotice'
import { confirmedDelivered, readSendReceipt, SendReceiptBody, SendResponseLike } from '../../utils/sendDelivery'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/** The one send-id minter lives in `utils/sendDelivery`; re-exported here so a
 *  transport caller imports the minter and the send from one module. */
export { mintSendId } from '../../utils/sendDelivery'

/** Stop waiting on a send's response. Reaching this bound says only that no
 *  receipt arrived in time: usually the request was received and the reply is
 *  late (the turn is running and its output arrives over the WebSocket, not
 *  through this promise), but a POST that never reached the gateway looks the
 *  same from here. Delivery is INDETERMINATE -- not a failure signal and not a
 *  delivery receipt -- which is why the receipt below gives it its own status
 *  (`response-late`) instead of folding it into either the accepted or the
 *  error shapes. */
export const SEND_ABORT_MS = 10_000

/** The deadline for a send that carries the `steer` flag. The gateway answers a
 *  person's steer only once the running turn can take it: while the turn is still
 *  starting it holds the POST for up to `STEER_HOLD_SECS` (20 s,
 *  `chat_delivery_turn_probes.py`), and then for up to `CLEAR_GATE_WAIT_SECS`
 *  (6 s, `steer_retract.py`) while a take-back's clear is answered. A steer that
 *  gave up at the plain deadline inside that window would settle as
 *  `response-late`: its bubble drops and its text comes back to the composer,
 *  while the gateway still delivers it into the turn. This deadline leaves a
 *  whole plain deadline after both waits, which `test_steer_hold_until_prompt.py`
 *  pins against the gateway's values. */
export const STEER_SEND_ABORT_MS = 40_000

/**
 * Every outcome a send can have, normalized. This is the receipt contract that
 * used to be re-derived (differently) at each hand-rolled call site. Parsing
 * (`refused` vs `unknown` vs accepted) is `readSendReceipt`'s ruling; this
 * layer adds the outcomes a parse cannot see -- the abort deadline and the
 * transport reject -- and splits acceptance by what it means for
 * an optimistic bubble:
 *
 * - `dispatched`      -- the server took custody of the message as an IMMEDIATE
 *                        turn. This is the delivery receipt for an optimistic
 *                        bubble. A correlated user echo can also confirm it;
 *                        the receipt must not append a second user row.
 * - `queued`          -- the slot was busy and the server queued the message.
 *                        The `queue_push` broadcast owns its on-screen card, so
 *                        this is NOT a receipt for an optimistic bubble, and a
 *                        queued message is still cancellable.
 * - `refused`         -- the send was refused: the server said no (a non-2xx
 *                        status, or a readable body with neither `ok` nor
 *                        `queued`), or the caller refused before sending.
 *                        Nothing was sent, so the payload is safe to hand back.
 *                        `reason` is the explanation when there is one.
 * - `unknown`         -- a 2xx whose body could not be read. The request WAS
 *                        accepted and only the answer is mangled, so the send
 *                        may well have started a turn; reporting it as a
 *                        failure would hand the payload back and invite a
 *                        retry that duplicates a delivered turn. Callers must
 *                        do NOTHING on this status.
 * - `response-late`   -- the abort deadline fired before a receipt arrived.
 *                        Delivery is indeterminate: a composer can keep its
 *                        optimistic row pending to avoid a duplicate, while a
 *                        caller that has already destroyed the only visible
 *                        copy may choose to recover it.
 * - `transport-error` -- the fetch itself rejected without a response. Usually
 *                        the request never left (offline, DNS, CORS), but a
 *                        connection reset AFTER the server took the POST rejects
 *                        the same way, so delivery is INDETERMINATE -- the
 *                        request may have started a turn. What to do is
 *                        call-site policy: a composer restores the text and
 *                        reports (a visible duplicate beats a silent loss); a
 *                        caller whose retry would destroy or duplicate work
 *                        (a seeder deleting its slot) must not treat this as
 *                        proof that nothing ran.
 */
export type SendReceiptStatus =
  | 'dispatched'
  | 'queued'
  | 'refused'
  | 'unknown'
  | 'response-late'
  | 'transport-error'

/**
 * `Error.name` a caller that must REJECT on a receipt stamps on the error it
 * throws for a `refused` receipt, so the surface that catches it can tell a
 * definite refusal (the message is the server's own reason, fit to show
 * verbatim) from an unconfirmed dispatch. One spelling here rather than one
 * per app.
 */
export const SEND_REFUSED = 'send-refused'

export interface SendReceipt {
  status: SendReceiptStatus
  /** The parsed acceptance body -- `{}` when no readable body exists. Passed
   *  through so card/ask logic that reads the raw acceptance
   *  (`resolveAskAfterSend`) keeps working unchanged. */
  body: SendReceiptBody
  /** Why a `refused` send was refused: the server's explanation when its body
   *  is readable, or the caller's own when it refuses before sending (Side Chat
   *  holding a question until its restore read lands). */
  reason?: string
  /** Set on a `response-late` that Stop caused while no POST was out: before the
   *  first one, or between two that the gateway refused because the chat was still
   *  loading. Nothing was delivered, so a caller that persists on delivery (a
   *  comment batch marking itself sent) must treat the send as undelivered. */
  unsent?: true
}

/** What a send puts on the wire. Surface-neutral: the endpoint, the auth
 *  header and any surface-specific body fields (an app embed's `agent`) are
 *  the wire's business, not the caller's. */
export interface SendWirePayload {
  message: string
  slot?: string
  meta?: Record<string, unknown>
  /** See `SendTurnOptions.steer`. The dashboard wire and the app-sdk wire both
   *  forward it. The gateway steers only a person's send: an app-token caller
   *  that asks to steer is queued instead, and its receipt says `queued`. */
  steer?: boolean | 'auto'
  /** Human crewmate DM priority, validated by the gateway. Dashboard only. */
  responsive?: boolean
  /** See `SendTurnOptions.colorTheme`. Dashboard wire only. */
  colorTheme?: string
  /** See `SendTurnOptions.race`. Dashboard wire only. */
  race?: SendRaceFields
  /** See `SendTurnOptions.launchOrigin`. The dashboard wire and the app-sdk wire both
   *  forward it. */
  launchOrigin?: LaunchOrigin
  /** See `SendTurnOptions.typed`. Dashboard wire only. */
  typed?: string
}

/** How every local address begins that the gateway can read out of `typed`. A text with none of
 *  these goes out once, not twice; what is an address, and what opens, the gateway decides. */
const LOCAL_ADDRESS_STARTS = ['localhost', '127.0.0.1', '[::1]', '10.', '172.', '192.168.']
/** A longer text names none (`named_addresses.MOST_CHARS`): it is a paste, not a request. */
const MOST_TYPED_CHARS = 10_000

function mayNameAnAddress(typed: string | undefined): boolean {
  if (!typed || typed.length > MOST_TYPED_CHARS) return false
  const text = typed.toLowerCase()
  return LOCAL_ADDRESS_STARTS.some(start => text.includes(start))
}

/**
 * The fetch seam under `sendTurn`. A wire performs ONE `POST` and hands back
 * something the shared `readSendReceipt` classifier can read: it resolves
 * with the response on every HTTP status (a 4xx/5xx is a readable refusal,
 * never a rejection) and rejects only when the request itself failed to go
 * out, or with an `AbortError` once `signal` fires.
 *
 * An `AbortError` rejection is therefore how a wire says "INDETERMINATE": the
 * transport classifies it as `response-late` (the one outcome a caller may
 * recover by handing the text back, never by retrying). A wire whose
 * underlying request cannot tell "never left" from "accepted, then the
 * connection dropped before headers" -- a client helper's raw rejection, a
 * multi-call sequence that already dispatched -- MUST reject with
 * `indeterminate()` rather than pass the raw error through: the raw error
 * classifies as `transport-error`, which invites a retry-safe resend that runs
 * the turn twice if the POST did land. Only a wire that can PROVE the request
 * never went out may reject with anything else -- with one named exemption:
 * `dashboardSendWire` passes a raw fetch rejection through (→ `transport-error`)
 * because its surfaces (ChatPane, ChatPage) keep an optimistic bubble the user
 * can see and a resend path that checks the transcript first, so a retry
 * there is a visible, user-driven act, not a silent duplicate. An embed has
 * neither, which is why its wire must say indeterminate.
 *
 * The transport is one implementation; the wire is per surface. The
 * dashboard's own client is the default. An app-sdk embed reaches the same
 * endpoint through its permission-scoped `AppApi`, whose JSON helper throws
 * on non-2xx -- its wire adapter re-expresses that as a resolved refusal so
 * the classification above is the same for every caller.
 */
export type SendWire = (payload: SendWirePayload, signal: AbortSignal) => Promise<SendResponseLike>

/**
 * The one spelling of a wire's "indeterminate" rejection (see `SendWire`): the
 * `AbortError` the transport reads as `response-late`. Every wire that cannot
 * separate never-left from accepted-then-dropped rejects with this, so the
 * idiom is named once instead of each adapter minting its own `DOMException`.
 */
export function indeterminate(): DOMException {
  return new DOMException('aborted', 'AbortError')
}

/**
 * Run a wire's underlying request under the transport's deadline signal when
 * the request itself cannot take a signal (a client helper, a two-call
 * sequence). Resolves/rejects with `start()`'s outcome unless `signal` fires
 * first, in which case it rejects with `onAbort()` and ignores the late
 * settlement. One spelling of the abort race for every wire that needs it --
 * the race is easy to get subtly wrong (a late settlement flipping an already
 * delivered receipt), so it lives here rather than in each adapter.
 */
export function settleUnderSignal<T>(
  signal: AbortSignal,
  start: () => Promise<T>,
  onAbort: () => unknown = indeterminate,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    if (signal.aborted) { reject(onAbort()); return }
    let settled = false
    const abort = () => { if (!settled) { settled = true; reject(onAbort()) } }
    signal.addEventListener('abort', abort, { once: true })
    const done = <V,>(fn: (v: V) => void) => (v: V) => {
      if (settled) return
      settled = true
      signal.removeEventListener('abort', abort)
      fn(v)
    }
    start().then(done(resolve), done(reject))
  })
}

/** Wires that carry a question into a slot's SIDE conversation (Side Chat's
 *  `/side/open` + `/side/turn`), not into the slot's own chat. A send on one
 *  is not a message in that chat, so `sendTurn` leaves the slot's chat
 *  bookkeeping alone for it: the Crewmates row's "just written to" stamp and
 *  the Crew Mode steer note, which only a send into the chat may set or clear. */
const sideConversationWires = new WeakSet<SendWire>()

/** Mark `wire` as a side-conversation wire (see `sideConversationWires`). */
export function sideConversationWire(wire: SendWire): SendWire {
  sideConversationWires.add(wire)
  return wire
}

/** The dashboard client's wire: `POST /api/chat?ws=1` with the session key. */
const dashboardSendWire: SendWire = (payload, signal) =>
  payload.launchOrigin || payload.typed
    ? api.sendChat(payload.message, payload.slot, payload.colorTheme, signal, payload.meta, payload.steer, payload.responsive ? true : undefined, payload.race, undefined, payload.launchOrigin, payload.typed)
    : payload.race
      ? api.sendChat(payload.message, payload.slot, payload.colorTheme, signal, payload.meta, payload.steer, payload.responsive ? true : undefined, payload.race)
      : api.sendChat(payload.message, payload.slot, payload.colorTheme, signal, payload.meta, payload.steer, ...(payload.responsive ? [true] : []))

export interface SendTurnOptions {
  /** Wire text, already serialized (dir tokens, file markers). The server
   *  refuses an empty wire text above every dispatch branch, so an empty
   *  message comes back as `refused`. */
  message: string
  slot?: string
  meta?: Record<string, unknown>
  /** "Act on this now": inject into the running turn instead of queueing
   *  behind it (or, on an idle slot, skip the hold that parks a message behind
   *  still-running sub-agents). A flag of THIS endpoint -- `/api/chat` reads
   *  it -- not a new receipt shape: a steer comes back `dispatched`, `queued`
   *  (demoted) or refused like any send, with `body.steered` saying which.
   *
   *  `'auto'` carries the same intent with the steer-or-queue choice handed to
   *  the gateway for this message (`decisions/points/message_steer.py`). Still not
   *  a new receipt shape: the answer comes back as the `dispatched` of a steer or
   *  the `queued` of a queue, which the two existing statuses already describe. */
  steer?: boolean | 'auto'
  /** Ask the gateway to prioritize a human crewmate DM without a client stop. */
  responsive?: boolean
  /** The active colour theme, so a widget the turn renders inherits it. Sent
   *  only by surfaces that own a theme (ChatPage); embeds and panes omit it. */
  colorTheme?: string
  /** Shared Crew first submit wins: the session revision this send is based on,
   *  a deliberate Send now after a lost race, and the retry key. A lost race
   *  comes back `refused` with a `send_race` body naming who sent first. */
  race?: SendRaceFields
  /** `'software'` when the text was written by software and sent without the
   *  person typing it: the gateway sends it as context, so a picture it names
   *  stays a path. A send the person typed leaves it unset. Every call site is
   *  classified in `launchOriginCallsites.test.ts`. */
  launchOrigin?: LaunchOrigin
  /** The person's own text of this message: a composer's draft while every part of it is theirs
   *  (`ownDraft`), or words they said. A local address in it is one the agent's browser may open
   *  in this chat. Never an option, a card's answer or any other text of the page's. Sent with a
   *  steer too: the gateway keeps what it names only when the message gets a turn of its own. */
  typed?: string
  /** Which fetch seam carries the POST. Defaults to the dashboard client. */
  wire?: SendWire
  /** The `holdForStop` controller of a send that would start a turn on an
   *  idle slot. A Stop on that slot aborts it until the POST is answered,
   *  including a press that lands before this send is called. A send on a
   *  running slot leaves it unset, so Stop keeps the follow-up the gateway
   *  queues. */
  stopHold?: AbortController
  /** Asked before each POST: once false, nothing (more) leaves and the receipt is `unsent`. */
  wanted?: () => boolean
  /** Told true as a POST leaves, and false once a refusal says that nothing of it was taken
   *  and the same send waits to be made again. */
  onOut?: (out: boolean) => void
}

/** Each slot's sends that would start a turn (`holdForStop`) and whose POST
 *  has not been answered yet, so Stop can cancel them. A follow-up sent while
 *  a turn runs is not listed: the gateway queues it and Stop keeps the queue.
 *  A send on another wire (Side Chat, an app embed) belongs to a different
 *  conversation with its own stop, so it is not listed either. A send leaves
 *  the set once its response headers arrive: from then on the gateway holds
 *  it, and aborting the body read would only turn a real receipt into
 *  `response-late`. */
const pendingSends = new Map<string, Set<AbortController>>()

/** Abort every unanswered send on `slot`. Called by Stop, so a message still
 *  waiting on the network cannot start the turn the user just stopped. An
 *  aborted send settles as `response-late`: a POST that already left the
 *  browser may still reach the gateway. Says whether a send on the slot was
 *  aborted, now or by an earlier Stop whose answer never settled it. */
export function abortPendingSends(slot: string): boolean {
  const sends = pendingSends.get(slot)
  if (sends) {
    pendingSends.delete(slot)
    for (const c of sends) c.abort()
    if (sends.size > 0) cancelledSends.add(slot)
  }
  return cancelledSends.has(slot)
}

/** Slots whose send a Stop cancelled and no `not running` answer has settled
 *  yet. A Stop request that fails keeps this, so the retry still knows the
 *  cancelled send owns the slot's pending mark. A new cancellable send on the
 *  slot supersedes it. */
const cancelledSends = new Set<string>()

/** Test seam: no send held for Stop and none cancelled, as at load. */
function __resetPendingSendsForTests(): void {
  pendingSends.clear()
  cancelledSends.clear()
}
registerModuleStateReset(__resetPendingSendsForTests)

/** A `not running` answer settled the cancelled send's pending mark. */
export function settleCancelledSends(slot: string): void {
  cancelledSends.delete(slot)
}

/** Register a send that would start a turn on `slot` the moment the surface
 *  shows its Stop, before any wait that comes ahead of the POST. Pass the
 *  result to `sendTurn` as `stopHold`; a Stop pressed in between aborts it and
 *  `sendTurn` then issues no POST. Only dashboard-wire sends hold: a Side Chat
 *  or app-embed send belongs to a conversation with its own stop. */
export function holdForStop(slot: string): AbortController {
  const controller = new AbortController()
  cancelledSends.delete(slot)
  const sends = pendingSends.get(slot) ?? new Set<AbortController>()
  sends.add(controller)
  pendingSends.set(slot, sends)
  return controller
}

/**
 * The one send implementation (chat-core transport layer).
 *
 * Owns the whole receipt contract so call sites stop re-learning it:
 * `POST /api/chat?ws=1` RESOLVES on HTTP failure (the fetch promise rejects
 * only on transport-level errors or abort), the body's verdict is read through
 * the shared `readSendReceipt` classifier, and a hung POST is bounded by
 * `SEND_ABORT_MS`, or `STEER_SEND_ABORT_MS` for a steer. Callers branch on
 * `receipt.status`; how to REACT (error rows, composer restore, optimistic
 * confirms, drafts) stays host policy at the surface.
 *
 * A chat the gateway still has to rebuild after a start refuses the send with
 * `session_loading`, having delivered nothing. The same payload, `sendId` included,
 * is then sent again until the chat takes it or `SESSION_LOADING_WAIT_MS` is used up
 * (`api/sessionLoading`), so the caller's bubble stays pending meanwhile and only the
 * last refusal hands the text back. A later send to the chat waits for this one until then,
 * so two messages arrive in the order they were sent.
 *
 * Never rejects: every outcome, including transport failure, is a receipt.
 */
export async function sendTurn(opts: SendTurnOptions): Promise<SendReceipt> {
  const { stopHold } = opts
  const controller = stopHold ?? new AbortController()
  // One POST's deadline. The pause before the next one is not on it.
  let timeout: ReturnType<typeof setTimeout> | undefined
  const wire = opts.wire ?? dashboardSendWire
  // The slot whose chat this send is a message in: none for a side question.
  const sideQuestion = sideConversationWires.has(wire)
  const chatSlot = sideQuestion ? undefined : opts.slot
  // The old note goes on submit, so this send's own failure frame stays.
  if (chatSlot) clearCrewSteerNotice(chatSlot)
  const answered = () => {
    if (!opts.slot || !stopHold) return
    const sends = pendingSends.get(opts.slot)
    if (!sends) return
    sends.delete(stopHold)
    if (sends.size === 0) pendingSends.delete(opts.slot)
  }
  // Whether a POST is out, or was answered with anything but that refusal.
  let left = false
  const post = async (): Promise<SendReceipt & { loading?: true }> => {
    if (opts.wanted?.() === false) throw new DOMException('No longer wanted', 'AbortError')
    left = true
    opts.onOut?.(true)
    timeout = setTimeout(() => controller.abort(), opts.steer ? STEER_SEND_ABORT_MS : SEND_ABORT_MS)
    const r = await wire(
      {
        message: opts.message,
        slot: opts.slot,
        meta: opts.meta,
        steer: opts.steer,
        ...(opts.responsive ? { responsive: true } : {}),
        colorTheme: opts.colorTheme,
        ...(opts.race ? { race: opts.race } : {}),
        ...(opts.launchOrigin ? { launchOrigin: opts.launchOrigin } : {}),
        ...(mayNameAnAddress(opts.typed) ? { typed: opts.typed } : {}),
      },
      controller.signal,
    )
    // A refusal keeps the send on Stop's list until its body says this was the last POST.
    if (r.ok) answered()
    const { body, outcome } = await readSendReceipt(r)
    clearTimeout(timeout)
    if (outcome === 'refused') {
      const reason = typeof body.error === 'string' ? body.error : undefined
      const loading = saysSessionLoading(body)
      if (loading) {
        left = false
        opts.onOut?.(false)
      }
      return { status: 'refused', body, reason, ...(loading ? { loading: true as const } : {}) }
    }
    // readSendReceipt deliberately converts an unreadable accepted body into
    // `unknown`, including an AbortError raised while response.json() is still
    // consuming a stalled body. Preserve the deadline signal here: callers
    // recover input for `response-late`, while they correctly do nothing for a
    // merely malformed 2xx receipt (which may already have delivered the turn).
    if (outcome === 'unknown') {
      return { status: controller.signal.aborted ? 'response-late' : 'unknown', body }
    }
    return { status: confirmedDelivered(body) ? 'dispatched' : 'queued', body }
  }
  try {
    // A Stop pressed before this call cancelled the send: nothing leaves the
    // browser, and the receipt is the one an in-flight cancel gets, marked
    // `unsent` so a caller can tell that nothing was delivered.
    if (controller.signal.aborted) return { status: 'response-late', body: {}, unsent: true }
    // A side question keeps its order among the side questions of its chat only.
    const line = opts.slot === undefined ? null : sideQuestion ? `side ${opts.slot}` : opts.slot
    const { loading, ...receipt } = await askInTurn(line, post, answer => !!answer.loading, controller.signal)
    // Stop ended the pause between two refused POSTs.
    if (loading && controller.signal.aborted) return { status: 'response-late', body: {}, unsent: true }
    // Only an IMMEDIATE dispatch is a delivery receipt for an optimistic
    // bubble: the busy branch sets BOTH flags, so `ok` alone proves nothing.
    // Accepted either way: the send is the DM's newest message, which the
    // Crewmates list orders by.
    if (receipt.status === 'dispatched' || receipt.status === 'queued') {
      if (!sideQuestion) noteUserChat(queryClient, opts.slot)
      // A person's steer into a Crew Mode worker says whether it reached the
      // worker's ledger; a delivered-but-unrecorded one is shown under its composer.
      if (chatSlot) noteCrewSteerReceipt(chatSlot, receipt.body)
    }
    return receipt
  } catch (e: unknown) {
    if (e instanceof DOMException && e.name === 'AbortError') {
      return { status: 'response-late', body: {}, ...(left ? {} : { unsent: true as const }) }
    }
    return { status: 'transport-error', body: {} }
  } finally {
    answered()
    clearTimeout(timeout)
  }
}
