/** Shared approvals and questions: the per-click response id, and reading the
 *  server's "someone else answered first" reply.
 *
 *  Every collaborator sees the same pending card and any one may answer. The
 *  server settles it once; a different click then gets 409 `already_resolved`
 *  with the winning decision, which the card adopts instead of reporting a
 *  failure. A retry of the same click carries the same response id and replays
 *  its own success. */
import type { PublicPrincipal, SharedDecision } from '../../api/sharedCrew'
import { displayName } from '../../api/sharedCrewMode'
import { i18nT } from '../../i18n/t'

/** One id per user click on a decision card; never derived from content. */
export function mintResponseId(): string {
  const c = globalThis.crypto as Crypto | undefined
  if (c && typeof c.randomUUID === 'function') return 'r_' + c.randomUUID()
  return 'r_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10)
}

/** The resolved decision a 409 `already_resolved` reply carries, else `null`. */
export function alreadyResolvedDecision(err: unknown): SharedDecision | null {
  if (!err || typeof err !== 'object') return null
  const e = err as { status?: unknown; body?: unknown }
  if (e.status !== 409 || typeof e.body !== 'string') return null
  try {
    const body = JSON.parse(e.body) as { code?: unknown; decision?: SharedDecision }
    if (body.code !== 'already_resolved' || !body.decision?.decision_id) return null
    return body.decision
  } catch {
    return null
  }
}

/** The card outcome a resolved decision maps to. */
/** Outcomes a decision record carries that let the call run: a plain approval,
 *  a trust-reads approval, and the owner's two security-rule override scopes. */
const APPROVING_OUTCOMES = new Set(['approved', 'approved_trust_reads', 'deny_override_once', 'deny_override_session'])

export function decisionVerdict(decision: SharedDecision): 'approved' | 'rejected' {
  return APPROVING_OUTCOMES.has(decision.outcome) ? 'approved' : 'rejected'
}

type Who = { self: true } | { self: false; name: string }

/** Whom a decision line names: the viewer, under any id that names them
 *  (*viewerIds*), reads as "you", the Crew owner by
 *  this machine's name, anyone else by name or Unattributed. */
function who(p: PublicPrincipal | null | undefined, viewerIds: readonly string[]): Who {
  if (p && viewerIds.includes(p.id)) return { self: true }
  return { self: false, name: displayName(p) || i18nT('sharedCrew.unattributed') }
}

/** "Alice approved" / "You approved": who settled the decision. */
export function resolvedByLine(decision: SharedDecision, viewerIds: readonly string[] = []): string {
  const w = who(decision.responder, viewerIds)
  if (w.self) {
    if (decision.kind === 'question') return i18nT('sharedCrew.answered_by_you')
    return decisionVerdict(decision) === 'approved' ? i18nT('sharedCrew.approved_by_you') : i18nT('sharedCrew.rejected_by_you')
  }
  const { name } = w
  if (decision.kind === 'question') return i18nT('sharedCrew.answered_by_person', { name })
  return decisionVerdict(decision) === 'approved'
    ? i18nT('sharedCrew.approved_by_person', { name })
    : i18nT('sharedCrew.rejected_by_person', { name })
}

/** The notice kind for a decision someone else settled: `settled` (a check) for an
 *  approval or an answered question, `status` (neutral) for a rejection, so a
 *  denied action never wears a success icon. */
export function settledNoticeKind(decision: SharedDecision): 'settled' | 'status' {
  return decision.kind === 'question' || decisionVerdict(decision) === 'approved' ? 'settled' : 'status'
}

/** "Already approved elsewhere": a lost race told without naming anyone. */
export function settledElsewhereLine(decision: SharedDecision): string {
  return decisionVerdict(decision) === 'approved' ? i18nT('sharedCrew.already_approved') : i18nT('sharedCrew.already_rejected')
}
