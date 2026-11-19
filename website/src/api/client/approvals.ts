/**
 * Human-in-the-loop requests: pending tool approvals and their resolution,
 * and agent question cards (rehydrate, answer, dismiss).
 */

import type { ClientTransport } from './transport'
import { asFrontRead } from '../readGate'
import type { ApprovalTarget } from '../../types'
import { mintResponseId } from '../../components/chat-input/sharedDecision'
import type { QuestionCardBrief, QuestionOptionBrief, QuestionRecommendation } from '../../types/questionBrief'

type PendingQuestion = {
  ask_id?: string
  card_id?: string
  native?: boolean
  slot: string
  /** The asker's decision brief (`ask_question`'s `background` / `why_you`). */
  brief?: QuestionCardBrief
  questions: ({
    question: string
    header?: string
    multiSelect?: boolean
    choicesOnly?: boolean
    options: ({ label: string; description?: string } & QuestionOptionBrief)[]
  } & QuestionRecommendation)[]
  ts?: number
}

export type PendingQuestions = PendingQuestion[] & {
  resolved?: Record<string, string>
}

/** The route that decides the one request *target* names, without its query: a
 *  coordinator request's decide route (its slot and instance ride the query), or
 *  a native request's slot approve route. The path a permission check reads
 *  before the decide is sent (`app-sdk/hostSessions.ts`). */
/** A decide action: a one-shot answer, or a deny-rule override card's allow
 *  (only a coordinator card's decide route takes one, from the owner alone). */
export type DecideAction = 'approve' | 'reject' | 'reject_once' | 'deny_override_once' | 'deny_override_session'

const DENY_OVERRIDE_FIELDS = ['deny_override_rule', 'deny_override_reason', 'deny_override_family', 'deny_override_detail', 'deny_override_command', 'deny_override_irreversible', 'deny_override_session_only', 'deny_override_once_only'] as const

/** A coordinator record's deny-rule override fields, for its permission row's
 *  meta: the same fields a chat's own override card carries, or none. */
export function coordinatorDenyOverrideMeta(record: Partial<Record<(typeof DENY_OVERRIDE_FIELDS)[number], unknown>>): Record<string, string> {
  if (typeof record.deny_override_rule !== 'string' || !record.deny_override_rule) return {}
  const meta: Record<string, string> = {}
  for (const field of DENY_OVERRIDE_FIELDS) {
    const value = record[field]
    if (typeof value === 'string') meta[field] = value
  }
  return meta
}

export function decideApprovalPath(target: ApprovalTarget, action: DecideAction): string {
  return target.origin === 'coordinator'
    ? '/api/approvals/' + encodeURIComponent(target.id) + '/' + action
    : '/api/chat/slots/' + encodeURIComponent(target.slot) + '/approve'
}

const scopeOf = ({ scope }: ApprovalTarget, action: DecideAction) => (scope && action === 'approve' ? { scope } : {})

const waitingOnYouDismissPath = (slot: string, key: string) =>
  `/api/chat/slots/${encodeURIComponent(slot)}/waiting-on-you/${encodeURIComponent(key)}/dismiss`

export function createApprovalsEndpoints({ post, j, jfetch: fetch }: ClientTransport) {
  const requests = {
    approvals: (): Promise<{ id: string; instance?: string; source?: string; tool?: string; tool_input?: string; tool_purpose?: string; tool_call_id?: string; aws_first_use?: string; soft_confirm?: string; soft_confirm_why?: string; deny_override_rule?: string; deny_override_reason?: string; deny_override_family?: string; deny_override_detail?: string; deny_override_command?: string; deny_override_irreversible?: string; deny_override_session_only?: string; deny_override_once_only?: string; session_allow?: string; slot?: string; ts?: number; run_task_id?: string; task_index?: number; job_id?: string }[]> => asFrontRead(() => fetch('/api/approvals')).then(j),
    /** Decide the one request *target* names (see types/approvalTarget). This
     *  is the dashboard client's only decide: there is no bare-id one, because
     *  an approval id recurs and names no request by itself
     *  (`approvalBareIdGuard.test.ts` fails if one comes back). A
     *  coordinator target goes to the decide route bound to its slot and
     *  instance (minted per record, so it already names what the record
     *  gates); a native one to its slot's approve route bound to the row's
     *  mid. Either is refused once another request holds the id. `responseId`
     *  (minted here when the caller passes none) names one click, so the server replays a retry of it and answers a
     *  different collaborator's later click with the winner (409). An approve sends the
     *  target's `scope` (`asNamed`). */
    decideApproval: (target: ApprovalTarget, action: DecideAction, responseId: string = mintResponseId()) => target.origin === 'coordinator'
      ? post(decideApprovalPath(target, action) + '?'
        + new URLSearchParams({ origin: 'coordinator', slot: target.slot, instance: target.instance }), { response_id: responseId, ...scopeOf(target, action) }).then(j)
      : post(decideApprovalPath(target, action), {
        action: action === 'approve' ? 'approved' : action === 'reject_once' ? 'rejected_once' : 'rejected',
        origin: 'native', request_id: target.id, request_mid: target.mid,
        response_id: responseId, ...scopeOf(target, action),
      }).then(j),
    /** Question cards still awaiting an answer, for rehydration after a reload or
     *  websocket reconnect (`question_card` is a one-shot broadcast). A blocking
     *  ask carries `ask_id`; a stateless card carries `card_id` instead, and
     *  `native` when it is kiro-cli's mid-turn `AskUserQuestion` card (whose
     *  answer steers into the live turn). */
    pendingQuestions: async (): Promise<PendingQuestions> => {
      const response = await fetch('/api/ask-question/pending').then(j) as
        | PendingQuestion[]
        | { pending?: PendingQuestion[]; resolved?: Record<string, string> }
      if (Array.isArray(response)) return response
      return Object.assign(response.pending ?? [], {
        resolved: response.resolved ?? {},
      })
    },
    /** Resolve a pending agent question that carries an `ask_id` — a server-side
     *  wait opened by the MCP `ask_question` tool (whose tool call is blocked on
     *  it, so the answers become its tool result) or by `POST /api/ask-question`.
     *  Pass no answers to dismiss; `reason: 'composer'` says the user answered in
     *  the chat composer instead, so the agent reads their next message rather
     *  than treating the question as declined. */
    answerQuestion: (askId: string, answers?: Record<string, string>, reason?: 'composer' | 'queued') =>
      post('/api/ask-question/' + encodeURIComponent(askId) + '/answer',
        answers ? { answers } : reason ? { dismissed: true, reason } : { dismissed: true }).then(j),
    /** Retire the slot's needs-input status for a STATELESS card (no `ask_id`),
     *  which blocks nothing and is otherwise removed client-side only — leaving
     *  the sidebar and sessions board claiming the agent is still waiting.
     *  `cardId` is the server-minted identity from the `question_card` payload:
     *  the dismissal is a round-trip, so a newer card can replace this one before
     *  it lands, and the server refuses rather than retiring the wrong ask. */
    dismissQuestionCard: (slot: string, cardId: string) =>
      post('/api/ask-question/dismiss', { slot, card_id: cardId }).then(j),
    /** The owner's ✕ on a pinned waiting-on-you ask. An answer has no route of its
     *  own: it is an ordinary `sendChat` naming its ask (`useWaitingOnYouActions`). */
    dismissWaitingOnYou: (slot: string, key: string, askId: string) =>
      post(waitingOnYouDismissPath(slot, key), { ask_id: askId }).then(j) as Promise<{ ok: true }>,
  }

  return { requests }
}
