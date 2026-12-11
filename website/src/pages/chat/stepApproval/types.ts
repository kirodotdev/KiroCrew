/**
 * A browser step waiting for the person's yes, on the browser's own live view.
 *
 * The gateway's `browser_live` event carries `approval` (the oldest waiting step,
 * with its place and how many wait) and `approval_lapsed` (the op of a step whose
 * window ran out unanswered). The person answers only by pressing Allow once,
 * Trust the site, or Deny: there is no answer box, so no typed words ever answer
 * a step. The answer goes to `POST /api/browser/ask/answer` (owner only).
 */
export type StepOp = 'js' | 'cdp' | 'http_get' | 'upload'
export type StepAction = 'allow' | 'trust' | 'deny'
/** Why Trust is not offered: a DevTools method that can reach other sites, a file
 *  the sandbox hides, an operator rule, a Dashboard card's turn. */
export type StepNoTrust = 'cdp' | 'hidden' | 'operator' | 'card_turn'

export interface StepApproval {
  id: string
  op: StepOp
  /** The whole call, as it will run. Shown as text, never as markup. */
  shown: string
  /** An upload with a file in a folder the sandbox hides. */
  hidden: boolean
  /** The site the Trust button names (the browser's own spelling); absent: no Trust. */
  trustHost?: string
  noTrust?: StepNoTrust
  position: number
  count: number
  /** The newest waiting step's place in the gateway's open order: a chat send
   *  pressed now ends only the steps up to it. */
  upto: number
}

const OPS: ReadonlySet<string> = new Set(['js', 'cdp', 'http_get', 'upload'])
const NO_TRUST: ReadonlySet<string> = new Set(['cdp', 'hidden', 'operator', 'card_turn'])
/** The gateway refuses a call longer than this before it asks (`SHOWN_MAX` plus an upload's summary). */
const SHOWN_MAX = 4000
/**
 * A host the gateway's `browser_host_trust.page_host` can name: printable ASCII in
 * lower case (punycode for a Unicode name), with no slash, backslash or percent sign, its port when
 * given, and an IPv6 address in brackets.
 */
const HOST_RE = /^[!-$&-.0-[\]-~]{1,262}$/
const isPageHost = (v: unknown): v is string => typeof v === 'string' && HOST_RE.test(v) && v === v.toLowerCase()

const count = (v: unknown): number => (typeof v === 'number' && Number.isInteger(v) && v > 0 ? v : 1)

/** The event's `approval`, field by field; null for anything the view must not act on. */
export function readStepApproval(raw: unknown): StepApproval | null {
  if (!raw || typeof raw !== 'object') return null
  const d = raw as Record<string, unknown>
  if (typeof d.id !== 'string' || !d.id) return null
  if (typeof d.op !== 'string' || !OPS.has(d.op)) return null
  if (typeof d.shown !== 'string' || d.shown.length > SHOWN_MAX) return null
  const trustHost = isPageHost(d.trust_host) ? d.trust_host : undefined
  return {
    id: d.id,
    op: d.op as StepOp,
    shown: d.shown,
    hidden: d.hidden === true,
    ...(trustHost ? { trustHost } : {}),
    ...(!trustHost && typeof d.no_trust === 'string' && NO_TRUST.has(d.no_trust) ? { noTrust: d.no_trust as StepNoTrust } : {}),
    position: count(d.position),
    count: count(d.count),
    upto: typeof d.upto === 'number' && Number.isInteger(d.upto) && d.upto > 0 ? d.upto : 0,
  }
}

/** The event's `approval_lapsed`: the op of a step that ran out unanswered, else null. */
export function readLapsed(raw: unknown): StepOp | null {
  return typeof raw === 'string' && OPS.has(raw) ? raw as StepOp : null
}
