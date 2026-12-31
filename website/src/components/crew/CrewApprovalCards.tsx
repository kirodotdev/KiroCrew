import { useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ChevronRight, ShieldCheck } from 'lucide-react'
import { api } from '../../api/client'
import { ApiError, isTerminalApprovalRefusal } from '../../api/apiError'
import { useAppDispatch, useAppSelector } from '../../store'
import { switchSlot } from '../../store/chatSlice'
import { Btn } from '../ui'
import ErrorNotice from '../ErrorNotice'
import StatusNotice from '../StatusNotice'
import ModeSetAsideNote, { modeSetAsideText } from '../ModeSetAsideNote'
import { i18nT } from '../../i18n/t'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { useCrewWorkerSummary, crewWorkersQueryKey } from '../../pages/chat/command-center/CrewWorkerList'
import type { ChatSlot, PendingApproval } from '../../types'
import { approvalTitle } from '../../pages/chat/command-center/model'
import { ApprovalInputText } from '../ApprovalInputText'
import { parseToolArgs } from '../../utils/toolCallTitle'
import { showInvisible } from '../../utils/invisibleText'
import { approvalBtnClass } from '../chat-input/approval'
import { SoftConfirmWarning } from '../chat-input/SoftConfirmCard'
import { SafetyFlagLine } from '../SafetyFlagLine'
import { approveLabel, isIrreversible, sessionAllowLabel } from '../chat-input/sessionAllow'
import DenyOverrideDropdown, { DenyOverrideWarning, type DenyOverrideAction, type DenyOverrideOnly } from '../DenyOverrideDropdown'
import { mateRootOf } from '../../lib/crewMode'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { usePaneOnline } from '../../lib/offlineReading'
import { OfflineInert } from '../OfflineInert'
import { CONFIRM_DANGER_CLASS, ConfirmLabel } from '../approval-reading/ConfirmLabel'
import { ReadingView } from '../approval-reading/ReadingView'

/** A chat's name as the way to that chat: a button that reads as the text around it. */
const NAME_LINK = 'p-0 border-0 rounded-none text-left hover:bg-transparent hover:underline underline-offset-2 active:scale-100'

/** One request's identity: its worker, origin, request id and delivery
 *  (`request_mid` for a native request, `request_instance` for a coordinator
 *  record). A request id can recur, so a replacement under the same id is a new
 *  request: it gets its own card (fresh state) and its own place in the stack. */
const requestKey = (worker: string, approval: PendingApproval): string =>
  [worker, approval.origin || '', approval.request_id, approval.request_mid || '', approval.request_instance || ''].join('\u0000')

type CardAction = 'approve' | 'reject' | 'trust' | DenyOverrideAction

/** The one answer the server takes for an override card, or undefined for both. */
const overrideOnly = (approval: PendingApproval): DenyOverrideOnly | undefined =>
  approval.deny_override_session_only ? 'session' : approval.deny_override_once_only === '1' ? 'once' : undefined

/** Which tree a root's workers are read from: a Crew Mode conductor's
 *  (`crew_root`), or a crewmate thread's (`mate_root`). */
export type ApprovalTree = 'crew' | 'mate'

/** The root *slot* belongs to in *tree*, '' when it belongs to none. */
const rootIn = (slot: ChatSlot, tree: ApprovalTree): string =>
  (tree === 'mate' ? mateRootOf(slot) : slot.crew_root) || ''

/** When this tab first saw each pending request, so the stack is oldest first. */
const firstSeen = new Map<string, number>()
/** Test seam: no request seen yet, as at load. */
function __resetFirstSeenForTests(): void {
  firstSeen.clear()
}
registerModuleStateReset(__resetFirstSeenForTests)

/** Whether *input*, the whole input the card prints, is just the command *tool* already
 *  spells out: the card then prints it once. */
export function inputIsTheTool(tool: string | undefined, input: string): boolean {
  if (!tool || !input) return false
  if (input.trim() === tool.trim()) return true
  const args = parseToolArgs(input)
  return !!args && Object.keys(args).length === 1 && typeof args.command === 'string' && args.command.trim() === tool.trim()
}

export interface CrewApprovalRequest {
  worker: string
  title: string
  task: string
  approval: PendingApproval & { trust_grantable?: string }
}

/** The pending tool approvals of *root*'s workers, oldest first.
 *
 *  Read from the live slot rows, so a request decided anywhere else (the worker's
 *  own chat, another window) leaves the stack on the next slot frame. The task
 *  line is the worker list's (its ledger item's title, redacted on the server,
 *  never its report, which can be about another step). Exported for tests. */
export function crewApprovalRequests(
  slots: readonly ChatSlot[],
  root: string,
  tasks: ReadonlyMap<string, string>,
  now: number = Date.now(),
  tree: ApprovalTree = 'crew',
): CrewApprovalRequest[] {
  const out: CrewApprovalRequest[] = []
  for (const slot of slots) {
    const info = slot.pending_approval_info
    if (!root || rootIn(slot, tree) !== root || !slot.pending_approval || !info?.request_id) continue
    // A worker can wait on several requests: each is a card of its own, so a new
    // one never takes the place of the one being read.
    for (const approval of [info, ...(info.more ?? [])]) {
      const id = requestKey(slot.key, approval)
      if (!firstSeen.has(id)) firstSeen.set(id, now)
      out.push({ worker: slot.key, title: sessionDisplayTitle(slot), task: tasks.get(slot.key) ?? '', approval })
    }
  }
  out.sort((a, b) =>
    (firstSeen.get(requestKey(a.worker, a.approval)) ?? 0)
    - (firstSeen.get(requestKey(b.worker, b.approval)) ?? 0))
  return out
}

/**
 * The Crew Mode conductor's approval card stack, above its composer.
 *
 * A worker never asks the person anything: its questions go to its conductor. A
 * tool approval is the one exception, because only the person may grant it. Each
 * waiting request gets a small card naming the worker, what it is working on and
 * the exact tool call, with Approve, Reject and Trust this worker. The decision
 * runs the existing per-slot approve route on the WORKER's own slot, through the
 * root's owner-only crew route (`POST .../crew-workers/{worker}/approve`).
 */
/** `compact` (conductor mode Needs your input): each request is one short row --
 *  who and the call in plain words, Approve / Reject, a small Trust link -- with the
 *  full tool input behind a collapsed Details disclosure. Same data, same route. */
/** `tree="mate"` (a crewmate's chat on the Mates page): the same stack for the
 *  sessions the mate thread dispatched, read by their `mate_root` stamp, decided
 *  through the same owner-only route, which answers a mate thread as a root. */
export default function CrewApprovalCards({ root, compact = false, tree = 'crew' }: { root: string; compact?: boolean; tree?: ApprovalTree }) {
  const slots = useAppSelector(s => s.dashboard.slots)
  // The last list read, kept through a failed re-read: each card keeps its task
  // line, and the notice below says the newest read did not land.
  const { lastWorkers, failed } = useCrewWorkerSummary(root)
  const tasks = new Map((lastWorkers ?? []).map(w => [w.key, w.task ?? ''] as const))
  const requests = crewApprovalRequests(slots, root, tasks, Date.now(), tree)
  if (requests.length === 0) return null
  return (
    <section
      aria-label={tree === 'mate'
        ? i18nT('components.mateWorkers.approvals_label', { n: requests.length })
        : i18nT('components.crewMode.approvals_label', { n: requests.length })}
      // The mate tree's stack sits in its chat's shared prompt area, which owns
      // the height budget and the scroll (ChatPane).
      // A flex gap: each card sits in an OfflineInert wrapper that is
      // `display: contents` while online, and `space-y-*` margins skip it.
      className={compact ? 'flex flex-col gap-1.5' : tree === 'mate' ? 'mb-2 flex flex-col gap-2' : 'mx-2 mb-2 flex flex-col gap-2 max-h-[60vh] overflow-y-auto'}
      data-testid="crew-approval-cards"
      data-compact={compact ? 'true' : undefined}
    >
      {/* The task lines come from the worker list, the last one read; when the
          newest read failed this says so, and the cards still show the exact
          tool input, so the person can decide. Nothing to lose on hand-off: the
          requests are on the server and the draft is saved per chat. */}
      {failed && <ErrorNotice variant="inline" message={i18nT('commandCenter.workers_error')} read askAgent testId="crew-approval-workers-error" />}
      {/* Held offline like the chat's approval cards: Approve, Reject and
          Trust write to the gateway, so they are refused until it is back. */}
      {requests.map(r => <OfflineInert key={requestKey(r.worker, r.approval)}><CrewApprovalCard root={root} request={r} compact={compact} tree={tree} /></OfflineInert>)}
    </section>
  )
}

/** A crewmate thread's stack, mounted only while one of its sessions waits on an
 *  approval: the stack reads the mate's worker list for each card's task line,
 *  and a mate chat with nothing pending has no reason to poll it. */
export function MateApprovalCards({ root }: { root: string }) {
  const waiting = useAppSelector(s => s.dashboard.slots.some(slot =>
    !!root && mateRootOf(slot) === root && !!slot.pending_approval && !!slot.pending_approval_info?.request_id))
  return waiting ? <CrewApprovalCards root={root} tree="mate" /> : null
}

function CrewApprovalCard({ root, request, compact = false, tree = 'crew' }: { root: string; request: CrewApprovalRequest; compact?: boolean; tree?: ApprovalTree }) {
  // What Trust grants, worded for who it trusts: a crew member, or a session a
  // crewmate opened.
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  // The card is another chat's: its name is the way there.
  const openWorker = () => { void dispatch(switchSlot({ key: request.worker, announceOnMissing: true, gesture: true })) }
  const [done, setDone] = useState(false)
  const locked = useRef(false)
  const { worker, title, task, approval } = request
  // On a call a job wake's hold kept from the mode, Trust does not promise no more asks.
  const trustHint = modeSetAsideText(approval.mode_set_aside) ? i18nT('components.modeSetAside.trust_hint')
    : tree === 'mate' ? i18nT('components.mateWorkers.trust_hint') : i18nT('components.crewMode.approval_trust_hint')
  // The whole input the server sent, never a cut: Approve authorizes all of it,
  // so the person must be able to read all of it (the region scrolls).
  const input = approval.tool_input || ''
  // The heading names the worker, so a task worded the same adds nothing.
  const taskLine = task && task !== title ? task : ''
  // A shell call is titled with its own command, which the input below prints whole.
  const toolLine = inputIsTheTool(approval.tool, input) ? '' : showInvisible(approval.tool || i18nT('components.crewMode.approval_tool_unknown'))
  const purpose = approval.tool_purpose ? showInvisible(approval.tool_purpose) : ''
  const headingId = `crew-approval-${worker}-${approval.request_id}`
  const trustHintId = `${headingId}-trust-hint`
  const paneOnline = usePaneOnline()
  const mutation = useMutation({
    retry: false,
    mutationFn: (action: CardAction) =>
      api.crewWorkerApprove(root, worker, action, approval.request_id, approval.request_mid || '', approval.request_instance || '',
        ...(action === 'approve' && sessionAllowLabel(approval.session_allow) ? ['session'] as const : [])),
    onSuccess: () => setDone(true),
    onSettled: () => {
      locked.current = false
      void queryClient.invalidateQueries({ queryKey: crewWorkersQueryKey(root) })
    },
  })
  // The request is no longer pending on the server (decided elsewhere, or expired):
  // nothing this card can send will land, so its buttons go.
  const gone = isTerminalApprovalRefusal(mutation.error)
  const decide = (action: CardAction) => {
    if (locked.current || done || gone || !paneOnline) return
    locked.current = true
    mutation.mutate(action)
  }
  if (done) return null
  // A gone request no longer asks for a decision, so the card drops its warn tone.
  const tone = gone ? { border: 'border-border', icon: 'text-muted' } : { border: 'border-warn', icon: 'text-warn' }
  // A deny-rule override: its own allows and warning, the chat card's, in place of Approve.
  const override = approval.deny_override === '1'
  // An override says it cannot be undone in its own warning.
  const irreversible = !override && isIrreversible(approval.soft_confirm, approval.session_allow)
  const allow = approveLabel(approval.soft_confirm, approval.session_allow, i18nT('components.crewMode.approval_approve'))
  // A first-use AWS card and an override take the full form: the compact one folds the
  // input away.
  if (compact && approval.aws_first_use !== '1' && !override) {
    const busy = mutation.isPending || gone
    // An MCP tool ("@server/tool_name") reads as its tool's own name: its raw
    // arguments can carry session keys, which belong behind Details.
    const mcpTool = (approval.tool || '').match(/^@[^/]+\/(.+)$/)
    const call = showInvisible(mcpTool ? mcpTool[1].replace(/_/g, ' ') : approvalTitle({ id: approval.request_id, tool: approval.tool, tool_input: approval.tool_input, tool_purpose: approval.tool_purpose }) || approval.tool || i18nT('components.crewMode.approval_tool_unknown'))
    const small = 'inline-flex items-center justify-center h-7 px-2.5 rounded-md text-[12px] font-medium border transition-colors disabled:opacity-40 shrink-0'
    return (
      <article aria-labelledby={headingId} className={`rounded-lg border ${tone.border} bg-card px-2.5 py-2 space-y-1 text-text`} data-testid="crew-approval-card" data-worker={worker}>
        <div className="flex items-center gap-2 min-w-0">
          <ShieldCheck size={14} aria-hidden="true" className={`shrink-0 ${tone.icon}`} />
          <h3 id={headingId} className="flex-1 min-w-0 text-[13px] truncate" title={`${title}: ${call}`}>
            <Btn className={`${NAME_LINK} inline font-semibold`} onClick={openWorker}>{title}</Btn><span className="text-muted">: </span><span>{call}</span>
          </h3>
          <button type="button" className={`${small} ${irreversible ? 'border-border-strong hover:bg-bg-hover' : 'bg-accent text-accent-fg border-accent'} ${CONFIRM_DANGER_CLASS}`} disabled={busy} onClick={() => decide('approve')}><ConfirmLabel clip id={approval.reading_id} scoped={irreversible || !!sessionAllowLabel(approval.session_allow)}>{allow}</ConfirmLabel></button>
          <button type="button" className={`${small} border-border hover:bg-bg-hover`} disabled={busy} onClick={() => decide('reject')}>{i18nT('components.crewMode.approval_reject')}</button>
        </div>
        <ModeSetAsideNote reason={approval.mode_set_aside} className="pl-[22px]" />
        {irreversible && !gone && <SoftConfirmWarning why={approval.soft_confirm_why} sessionAllow={approval.session_allow} className="pl-[22px] text-[11px]" />}
        {!gone && <SafetyFlagLine flagged={approval.safety_flagged} className="pl-[22px]" />}
        {approval.reading_id && <div className="pl-[22px]"><ReadingView id={approval.reading_id} foldSteps fallback={null} /></div>}
        <div className="flex items-start gap-3 pl-[22px] text-[11px] text-muted">
          <details className="group min-w-0 flex-1" data-testid="crew-approval-details">
            <summary className="inline-flex items-center gap-0.5 cursor-pointer list-none hover:text-text">
              <ChevronRight size={12} aria-hidden="true" className="transition-transform group-open:rotate-90" />{i18nT('components.crewMode.conductor_mode_details')}
            </summary>
            {taskLine && <p className="mt-1 text-text/80 break-words">{showInvisible(taskLine)}</p>}
            {(toolLine || purpose) && <p className="mt-1 text-text/80"><span className="font-semibold">{toolLine}</span>{toolLine && purpose ? ' · ' : ''}{purpose}</p>}
            {input && (
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users scroll the exact input.
              <pre tabIndex={0} role="region" aria-label={i18nT('components.crewMode.approval_input_label')} className="mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-all bg-bg-hover rounded px-2 py-1 font-mono text-[11px] text-text"><ApprovalInputText text={input} /></pre>
            )}
          </details>
          {approval.trust_grantable === '1' && (
            <button type="button" className="shrink-0 hover:underline underline-offset-2 hover:text-text disabled:opacity-40" disabled={busy}
              title={trustHint} onClick={() => decide('trust')}>{i18nT('components.crewMode.conductor_mode_trust')}</button>
          )}
        </div>
        {/* The same notices and wording as the full card below. */}
        <StatusNotice tone="info" testId="crew-approval-gone" message={gone ? i18nT('components.approvalCard.approval_no_longer_pending') : null} />
        <ErrorNotice
          variant="inline"
          message={!mutation.error || gone ? undefined
            : mutation.error instanceof ApiError && mutation.error.message
              ? i18nT('components.approvalCard.decision_not_recorded_error', { error: mutation.error.message })
              : i18nT('components.approvalCard.decision_failed')}
          askAgent
          testId="crew-approval-failure"
        />
      </article>
    )
  }
  return (
    <article
      aria-labelledby={headingId}
      className={`rounded-lg border ${tone.border} bg-card p-3 space-y-2 text-text`}
      data-testid="crew-approval-card"
      data-worker={worker}
    >
      <h3 id={headingId} className="flex items-center gap-1.5 text-[13px] font-semibold min-w-0">
        <ShieldCheck size={15} aria-hidden="true" className={`shrink-0 ${tone.icon}`} />
        <Btn className={`${NAME_LINK} min-w-0 font-semibold`} onClick={openWorker}><span className="truncate">{gone ? title : i18nT('components.crewMode.approval_title', { name: title })}</span></Btn>
      </h3>
      {taskLine && <p className="text-[12px] text-muted break-words line-clamp-2">{showInvisible(taskLine)}</p>}
      {(toolLine || purpose) && (
        <p className="text-[12px] break-words">
          <span className="font-semibold">{toolLine}</span>
          {purpose ? <span className="text-muted">{toolLine ? ' · ' : ''}{purpose}</span> : null}
        </p>
      )}
      {input && (
        // The steps scroll in a box of their own, so the answers below stay in view
        // and the switch above them does not scroll away.
        <ReadingView id={approval.reading_id} args={input} title={approval.tool_purpose} capSteps fallback={
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users scroll the exact command.
            <pre tabIndex={0} role="region" aria-label={i18nT('components.crewMode.approval_input_label')}
              className="max-w-full max-h-40 overflow-auto whitespace-pre-wrap break-all bg-bg-hover rounded-md px-2 py-1.5 text-[12px] font-mono"
            ><ApprovalInputText text={input} /></pre>
          } />
      )}
      <ModeSetAsideNote reason={approval.mode_set_aside} />
      {/* A failed decision with nothing to lose: the request is already on the
          server and the composer's draft is saved per chat (utils/chatDrafts),
          so the hand-off may navigate. The wording is the per-slot card's
          (ApprovalCard): a refusal that proves the request gone (404, "no pending
          approval") says so and takes the buttons away -- the next slot frame
          drops the card; a refusal with the server's own message quotes it (a
          sign-in that lapsed included; the client's silent refresh retries it);
          a transport failure with no answer says the decision may not have
          landed, and the buttons stay for one more try. The gone refusal is
          status, not an error: nothing the user did failed. */}
      <StatusNotice tone="info" testId="crew-approval-gone" message={gone ? i18nT('components.approvalCard.approval_no_longer_pending') : null} />
      <ErrorNotice
        message={!mutation.error || gone ? undefined
          : mutation.error instanceof ApiError && mutation.error.message
            ? i18nT('components.approvalCard.decision_not_recorded_error', { error: mutation.error.message })
            : i18nT('components.approvalCard.decision_failed')}
        askAgent
        testId="crew-approval-failure"
      />
      {irreversible && !gone && <SoftConfirmWarning why={approval.soft_confirm_why} sessionAllow={approval.session_allow} className="text-[12px]" />}
      {!gone && <SafetyFlagLine flagged={approval.safety_flagged} />}
      {/* The two answers to THIS request in one row (primary + secondary). */}
      <div className="flex flex-wrap gap-2">
        {override ? (
          // The menu opens over the input above, so it prints the call itself.
          <DenyOverrideDropdown modal disabled={mutation.isPending || gone} className={`${approvalBtnClass} min-h-11`}
            family={approval.deny_override_family} only={overrideOnly(approval)} covers={approval.deny_override_session_only || ''}
            pendingCall={{ command: input ? '' : approval.deny_override_command || '', input, tool: { kind: '', name: approval.tool || '' } }}
            onAction={decide} />
        ) : (
          <Btn primary={!irreversible} className={`min-h-11 ${CONFIRM_DANGER_CLASS}`} disabled={mutation.isPending || gone} onClick={() => decide('approve')}>
            <ConfirmLabel clip id={approval.reading_id} scoped={irreversible || !!sessionAllowLabel(approval.session_allow)}>{allow}</ConfirmLabel>
          </Btn>
        )}
        <Btn className="min-h-11" disabled={mutation.isPending || gone} onClick={() => decide('reject')}>
          {i18nT('components.crewMode.approval_reject')}
        </Btn>
      </div>
      {/* The input above already shows the refused command, so it is not drawn twice. */}
      {override && !gone && (
        <div className="-mx-3 pt-1">
          <DenyOverrideWarning rule={approval.deny_override_rule || ''} family={approval.deny_override_family} detail={approval.deny_override_detail}
            command={input ? '' : approval.deny_override_command} irreversible={approval.deny_override_irreversible || ''} />
        </div>
      )}
      {/* Trust reaches past this request, so it sits on its own row with what it
          grants written beside it, read by everyone and not only on hover. */}
      {approval.trust_grantable === '1' && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1" data-testid="crew-approval-trust-row">
          <Btn className="min-h-11" disabled={mutation.isPending || gone} onClick={() => decide('trust')} aria-describedby={trustHintId}>
            {tree === 'mate' ? i18nT('components.mateWorkers.trust') : i18nT('components.crewMode.approval_trust')}
          </Btn>
          <p id={trustHintId} className="text-[11px] text-muted min-w-0 flex-1 basis-40">{trustHint}</p>
        </div>
      )}
    </article>
  )
}
