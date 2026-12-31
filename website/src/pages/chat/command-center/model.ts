import type { ChatSlot, SubagentActivity } from '../../../types'
import { isAwaitingSpawnApproval } from '../../../store/chatSlice'
import { slotRowByKey } from '../../../store/slotIndex'
import { slotApprovalMode } from '../../../utils/slotApprovalMode'
import type { ApprovalModeKey } from '../../../components/ApprovalModePicker'
import { i18nT } from '../../../i18n/t'
import { dispatchIsCommandShaped } from '../../../app-sdk/protocol/dispatchShape'
import { fmtNumber } from '../../../i18n/format'
import { slotChannelNamespace } from '../../../utils/channelOrigin'
import { deriveToolCallTitle, parseToolArgs } from '../../../utils/toolCallTitle'
import { spawnPromptLabel } from '../../../utils/spawnApprovalText'
import { showInvisible } from '../../../utils/invisibleText'
import { isPrivateMemoryMode } from '../../../utils/sessionRefs'
import { crewApprovalDecidableHere, crewModeView, crewRootOf, liveMateThreads, mateRootOf } from '../../../lib/crewMode'
import { hasRunningWork, readyQueueDepth, turnRunning } from '../sessionLane'
import { isUntitledSession } from '../../../utils/sessionDisplayTitle'
import { creatorParent } from '../../../lib/creatorParent'
import type { QuestionCardBrief, QuestionOptionBrief, QuestionRecommendation } from '../../../types/questionBrief'

export type RunState = 'running' | 'idle' | 'done' | 'blocked' | 'waiting' | 'needs_input' | 'stopped'
export const APPROVAL_MODE_KEYS: Record<ApprovalModeKey, string> = {
  normal: 'components.approvalModePicker.normal_label', trust_reads: 'components.approvalModePicker.reads_label',
  trust: 'components.approvalModePicker.trust_label', yolo: 'components.approvalModePicker.yolo_label',
  approve_for_me: 'components.approvalModePicker.approve_for_me_label',
}
/** The chat header's own mode rule, so the two never disagree: a live
 * app-armed scoped grant auto-approves too, and reads as trust. */
export function effectiveApprovalMode(globalMode: string, slot?: ChatSlot): ApprovalModeKey {
  return slotApprovalMode(globalMode, slot)
}
export interface RunNode {
  id: string
  kind: 'session' | 'subagent' | 'workflow'
  ref: string
  slot: string
  title: string
  ordinal: number
  state: RunState
  detail?: string
  error?: string
}
const RUN_LABEL_KEYS = { session: 'commandCenter.session_label', subagent: 'commandCenter.worker_label', workflow: 'commandCenter.workflow_label' } as const
/** Opaque routing identity is not a user-facing name. Translate at render time. */
export function runTitle(node: RunNode): string {
  return node.title || i18nT(RUN_LABEL_KEYS[node.kind], { number: fmtNumber(node.ordinal) })
}
export interface PendingQuestion {
  slot: string
  ask_id?: string
  card_id?: string
  native?: boolean
  /** Built from the session's newest reply ending in `[OPTIONS: ...]`, not from a
   * question card. Answering sends the picked labels as an ordinary message,
   * exactly like the composer's follow-up chips; there is no card to dismiss.
   * Its question text is empty here and translated at render (`questionText`). */
  followUp?: boolean
  /** A follow-up's reply: the stamp of the `[OPTIONS:]` reply it offers
   *  (`options_ts`), so a later choice in the same chat is another question. */
  reply_ts?: string
  /** A question the chat's work ledger holds for the person (`standingAsks`): its inbox id,
   *  and the item an answer names. The answer is a message to that chat. */
  ledger_ask?: { id: string; item_id: string; title: string }
  /** When it was asked, in seconds. */
  ts?: number
  questions: ({ question: string; header?: string; options: ({ label: string; description?: string } & QuestionOptionBrief)[]; multiSelect?: boolean; choicesOnly?: boolean } & QuestionRecommendation)[]
  /** The asker's decision brief (`ask_question`'s `background` / `why_you`). */
  brief?: QuestionCardBrief
}
/** The questions *slots*' work ledgers hold for the person now. Without one whose worker runs
 *  again (it moved on) or has a tool approval open (that approval is the item), and none for
 *  a Crew Mode worker whose conductor is open: those are the conductor's to pass on. The
 *  gateway's `_standing_asks`; both read `test/fixtures/inbox_person_ask_cases.json`. */
export function standingAsks(slots: readonly ChatSlot[]): PendingQuestion[] {
  if (!slots.some(s => s.person_asks?.length)) return []
  const byKey = new Map(slots.map(s => [s.key, s]))
  return slots.flatMap(s => byKey.has(crewRootOf(s)) ? [] : (s.person_asks ?? []).flatMap(ask => {
    const worker = byKey.get(ask.worker)
    if (!ask.what || worker?.running || worker?.pending_approval) return []
    return [{
      slot: s.key,
      ts: Date.parse(ask.written_at) / 1000,
      ledger_ask: { id: `ledger-ask:${s.key}:${ask.item_id}:${ask.written_at}`, item_id: ask.item_id, title: ask.title },
      questions: [{
        question: ask.what,
        options: ask.options.map(o => ({ label: o.label, ...(o.outcome ? { consequence: o.outcome } : {}) })),
        ...(ask.pick ? { recommended: ask.pick } : {}), ...(ask.pick && ask.pick_why ? { recommended_reason: ask.pick_why } : {}),
      }],
      ...(ask.why ? { brief: { why_you: ask.why } } : {}),
    }]
  }))
}

/** Whether a reply's *offered* choices are *q*'s own: a conductor ends the reply that passes
 *  a question on with the same labels, and one wait is one item. */
export function sameAsk(q: PendingQuestion, offered: readonly string[]): boolean {
  const labels = q.questions[0]?.options.map(o => o.label) ?? []
  return labels.length > 0 && offered.length > 0 && (labels.every(l => offered.includes(l)) || offered.every(o => labels.includes(o)))
}

/** The ids that take recorded question *q* off the inbox: its own, then the reply of its chat
 *  *s* that passes it on now, so that reply does not come back as an item of its own. */
export function askWaitIds(q: PendingQuestion & { ledger_ask: { id: string } }, s: ChatSlot | undefined): string[] {
  const passedOn = s && sameAsk(q, offeredReplyOptions({ ...s, queue_depth: 0 }))
  return [q.ledger_ask.id, ...(passedOn ? [`options:${s.key}:${s.options_ts ?? ''}`] : [])]
}

/** A follow-up ask carries no agent wording; its heading is ours, translated at
 * render so a language switch reaches it without a data refresh. */
export function questionText(question: PendingQuestion, index = 0): string {
  return question.followUp ? i18nT('commandCenter.options_question') : question.questions[index]?.question || ''
}
export interface PendingApproval {
  id: string
  /** Minted per request by the coordinator; echoed so a stale card cannot resolve a reused id. */
  instance?: string
  request_mid?: string
  slot?: string
  source?: string
  tool?: string
  tool_input?: unknown
  tool_purpose?: string
  /** Set on a sub-agent's deny-rule override card, which only the session's own
   *  override choices answer (a plain approve is refused). */
  deny_override_rule?: string
  /** What a yes covers for the rest of the session (`sessionAllowLabel`). */
  session_allow?: string
  /** A first-use AWS card's mark and a soft-confirm (irreversible cloud) command's
   *  catalog row: each card's warning lives on the chat's own card. */
  aws_first_use?: string
  soft_confirm?: string
  /** "1" when Kiro's own safety check flagged the call (`SafetyFlagLine`). */
  safety_flagged?: string
}

/** Whether the bell's inbox leaves an approval to its chat's own card: a deny-rule
 *  override (its override choices), a soft-confirm command or a first-use AWS card
 *  (their warning and account text). The last two only when the request has a chat
 *  (`slot`): with none there is no such card, so it is answered in place, as before.
 *  The bell lists it with Open chat and no buttons
 *  (`buildInboxItems`); the Command Center keeps its own rule, whatever the setting.
 *  The gateway's inbox route withholds an answer by the same rule
 *  (`notification_inbox._decided_in_its_chat`); both read
 *  `test/fixtures/inbox_answerable_cases.json`. */
export function decidedInItsChat(
  a: { deny_override?: unknown; deny_override_rule?: unknown; soft_confirm?: unknown; aws_first_use?: unknown }, slot: string | undefined,
): boolean {
  return !!(a.deny_override || a.deny_override_rule || (slot && (a.soft_confirm || a.aws_first_use)))
}
export interface AttentionItem {
  id: string
  slot: string
  kind: 'question' | 'approval' | 'open_session'
  question?: PendingQuestion
  approval?: PendingApproval
  approvalMode?: ApprovalModeKey
  native?: boolean
  /** A Crew Mode worker's approval, decided only on this conductor's approval
   *  card (`crewApprovalDecidableHere`): the item is info with a link to that
   *  card, and draws no Approve or Reject. */
  crewCard?: string
  /** On a conductor's own rollup item (All Dashboards): how many of its workers
   *  wait on a tool decision. */
  crewCount?: number
  /** Follow-up options withheld from this card because sending them bare would run them. */
  sessionOnlyOptions?: number
  /** On a Bot thread's own item (All Dashboards): a session of this Bot, which the
   *  page leaves out, waits on the person and is reached from the Bot's chat. */
  mateChat?: boolean
  /** On an item without the request itself: Kiro's safety check flagged one of those it
   *  stands for. */
  safety_flagged?: string
}
/** Adds *item* once. A chat's one item can stand for several requests: it says that one was
 *  flagged, whichever came first. */
export function addOnce(items: AttentionItem[], item: AttentionItem): void {
  const at = items.findIndex(had => had.id === item.id)
  if (at < 0) items.push(item)
  else if (item.safety_flagged) items[at] = { ...items[at], safety_flagged: item.safety_flagged }
}
/** The command an approval asks about, as the transcript would title it, with
 * hidden characters drawn as their code (`showInvisible`): it heads the card
 * that asks for the decision. Empty when the inventory carried no tool input
 * to title. */
export function approvalTitle(approval: PendingApproval): string {
  const input = approval.tool_input
  // A spawn approval's reason is drawn on its own line; the title names the task.
  const tool = approval.tool === undefined ? undefined : spawnPromptLabel(approval.id, approval.tool)
  return showInvisible(deriveToolCallTitle({
    toolName: tool, title: tool || '',
    rawInput: parseToolArgs(input) ?? (typeof input === 'string' ? { command: input } : input),
  }).title)
}
export interface WorkItem {
  item_id: string
  title: string
  state: string
  status?: string
  summary?: string
  worker_session_key?: string
}
/** Every sub-agent field the model reads, `isAwaitingSpawnApproval` included.
 * `useCommandCenter` keeps its selected maps while none of these move, so the
 * source type below is a `Pick` over this list: a read of any other field is a
 * type error, not a card that stops updating. */
export const COMMAND_CENTER_AGENT_FIELDS = ['id', 'task', 'status', 'stalled', 'lastTool', 'error', 'approval_id', 'approvalGone'] as const
export type CommandCenterAgent = Pick<SubagentActivity, typeof COMMAND_CENTER_AGENT_FIELDS[number]>
export interface CommandCenterSources {
  approvalMode?: string
  root: string | null
  slots: ChatSlot[]
  subagents: Record<string, Record<string, CommandCenterAgent>>
  workflows: { run_id: string; name?: string; session_key?: string; status?: string; error?: string | null; last_log?: string; ended_at?: string | null }[]
  questions: PendingQuestion[]
  /** The waits taken off the bell without an answer, by inbox id. */
  dismissed?: readonly string[]
  approvals: PendingApproval[]
  work?: { items: WorkItem[]; omitted?: number }
  /** Fleet scope: `{conductor: n}` for each Crew Mode root with n workers waiting
   *  on a tool approval, counted over the FULL slot set before workers are left
   *  out (edge review R3 Z2). The conductor then reads as needing input. */
  crewWaiting?: Record<string, number>
  /** Fleet scope: the live Bot threads with a session waiting on the person
   *  (`mateWaitingThreads`). The Bot thread then reads as needing input. */
  mateWaiting?: Readonly<Record<string, boolean>>
  /** Fleet scope: the conductors and Bot threads of those that wait on a flagged call (`flaggedBehind`). */
  flaggedBehind?: Readonly<Record<string, boolean>>
}

/** Whether a session that `key` opened is working right now: a Crew Mode
 *  worker (`crew_root`) or any session it created (`created_by`), read with the
 *  rule that shows that session itself as working (`hasRunningWork`), so a
 *  worker whose sub-agent batch runs between its turns keeps its opener busy. A loop whose
 *  dispatched workers are running is still moving, so its own idle reply's
 *  `[OPTIONS:]` line is not a pause that waits on the person. */
export function openedSessionRunning(slots: readonly ChatSlot[], key: string): boolean {
  return slots.some(s => s.key !== key && hasRunningWork(s) && (s.created_by === key || crewRootOf(s) === key))
}

/** `{root: n}` for each Crew Mode root with n workers whose tool approval waits. */
export function crewWaitingApprovals(slots: readonly ChatSlot[]): Record<string, number> {
  const out: Record<string, number> = {}
  for (const s of slots) {
    const root = crewRootOf(s)
    if (root && s.pending_approval) out[root] = (out[root] ?? 0) + 1
  }
  return out
}

/** `{bot thread: true}` for each live Bot thread with a session waiting on a tool
 *  approval or a question. The person's lists leave that session out
 *  (`crewModeView`), so the Bot's row carries the wait; read over the FULL slot set. */
export function mateWaitingThreads(slots: readonly ChatSlot[]): Readonly<Record<string, boolean>> {
  const live = liveMateThreads(slots)
  // No prototype: a slot key such as `constructor` must not read as waiting.
  const out: Record<string, boolean> = Object.create(null)
  for (const s of slots) {
    const mate = mateRootOf(s)
    if (live.has(mate) && (s.pending_approval || s.needs_input)) out[mate] = true
  }
  return out
}

/** `{conductor or Bot thread: true}` for each with a session that waits on a call Kiro's
 *  safety check flagged: the row that stands for the session says so. */
export function flaggedBehind(slots: readonly ChatSlot[]): Readonly<Record<string, boolean>> {
  const out: Record<string, boolean> = Object.create(null)
  for (const s of slots) {
    const asked = s.pending_approval && s.pending_approval_info
    if (!asked || ![asked, ...(asked.more ?? [])].some(a => a.safety_flagged)) continue
    for (const row of [crewRootOf(s), mateRootOf(s)]) if (row) out[row] = true
  }
  return out
}

const NO_MATE_THREADS: ReadonlySet<string> = new Set()

/** What the fleet scope reads from the FULL slot set: the person's sessions
 *  (`crewModeView`), the conductors whose workers wait, and the Bot threads whose
 *  sessions wait. With `botSessions` a Bot's sessions stay in the list as
 *  sessions of their own, each with its own approval or question, so there is no
 *  Bot-thread roll-up to add: the bell's inbox answers each one where it is
 *  listed. Crew Mode workers are left to their conductor either way. The bell also
 *  keeps a Slack chat the session list leaves out while it offers a choice or its
 *  work ledger holds a question for the person:
 *  the gateway's route lists it and the sound rings for it. */
export function fleetSources(slots: ChatSlot[], botSessions = false): Pick<CommandCenterSources, 'slots' | 'crewWaiting' | 'mateWaiting' | 'flaggedBehind'> {
  const rows = botSessions ? slots.map(s => s.slack_list_hidden && (s.has_options || s.person_asks?.length) ? { ...s, slack_list_hidden: false } : s) : slots
  return {
    slots: crewModeView(rows, false, botSessions ? NO_MATE_THREADS : undefined),
    crewWaiting: crewWaitingApprovals(slots),
    mateWaiting: botSessions ? undefined : mateWaitingThreads(slots),
    flaggedBehind: flaggedBehind(slots),
  }
}

/** Session keys from the workflow/ledger APIs are scope-qualified; slot keys aren't. */
export function slotKey(key: string): string {
  if (key.startsWith('dashboard:')) return key.slice('dashboard:'.length)
  // Match artifacts._strip_session_scope + history._safe_key. Keep
  // known channel namespaces and Python's Unicode letters/numbers; never fold
  // an arbitrary colon-qualified identity into another session's slot.
  return slotChannelNamespace(key) ? key.replace(/[^\p{L}\p{N}_.-]/gu, '_') : key
}

/** Only durable creator edges establish ownership. Missing roots never mean "all". */
/** The slot *key* and every slot it was created under, nearest first: the roots
 * whose `scopedSlots` team contains it. A cycle in `created_by` stops the walk. */
export function teamRoots(slots: ChatSlot[], key: string): string[] {
  const roots: string[] = []
  // `slotRowByKey` is the shared index over this same array. A repeated key
  // resolves to its first row, as every other slot lookup in the dashboard
  // does (a local Map took the last one); it is built once per `slots` identity
  // rather than once per call, and the walk is almost always one or two links.
  for (let current = slotKey(key); current && !roots.includes(current); ) {
    roots.push(current)
    const creator = slotRowByKey(slots, current)?.created_by
    current = creator ? slotKey(creator) : ''
  }
  return roots
}

/** Whether *slot* can carry a dashboard CARD -- what `GET .../dashboard-card` serves
 * and `SessionStatusFrame` renders. The frame and every surface that lists cards ask
 * through here, so they cannot disagree about who has a board.
 *
 * Not to be confused with the test for the dashboard PACKAGE, which is a ROOT
 * session's (no `created_by`, no session-tree `parent`) and which the side panel spells
 * out for its Overview. The two gate different objects on different routes: reusing
 * the package test on a card surface withholds every dispatched conductor's board,
 * which this route really does serve.
 *
 * The card route has NO root test. Its gate is the backend's `_derived_allowed`
 * (`card_lifecycle.py`): privacy and remoteness only, which is why a session another
 * session DISPATCHED still owns a derived board -- `publish_derived` says a conductor
 * dispatched by another session "is exactly the case that must still get its board",
 * and the read serves it before the cost gate. The session-tree `parent` edge is the
 * one exclusion on top: an ADOPTED worker is a member of someone else's team and
 * carries no board of its own.
 *
 * An unknown slot answers true, as the frame has always done: the row may not have
 * reached this tab yet, and the route is the authority on what it holds. */
export function canCarryCard(slot: ChatSlot | undefined | null): boolean {
  return !isPrivateMemoryMode(slot?.memory_mode) && slot?.executor !== 'remote' && !creatorParent(slot?.parent)
}

/** Whether `slot` owns a dashboard PACKAGE, the side panel's Overview: a ROOT
 *  session, one no other session dispatched (`created_by`) or adopted (the
 *  session-tree `parent`). The gateway's `is_root_session` (`card_lifecycle.py`)
 *  reads the same two fields and refuses the read with `not_root_session`
 *  otherwise, so this only keeps a caller from offering a page it would be
 *  refused. An unknown slot answers false: there is nothing to offer yet. */
export function isRootSession(slot: ChatSlot | undefined | null): boolean {
  return !!slot && !slot.created_by && !creatorParent(slot.parent)
}

export function scopedSlots(slots: ChatSlot[], root: string | null): ChatSlot[] {
  if (root === null) return slots
  if (!slots.some(s => s.key === root)) return []
  const keys = new Set([root])
  let changed = true
  while (changed) {
    changed = false
    for (const s of slots) {
      if (!keys.has(s.key) && s.created_by && keys.has(slotKey(s.created_by))) {
        keys.add(s.key)
        changed = true
      }
    }
  }
  return slots.filter(s => keys.has(s.key))
}

/** How long a failed workflow counts as blocked. Runs are kept on disk, so
 *  without a window a failure from weeks ago would hold the tile forever; past
 *  it the run rests as stopped, and the run history still lists it. */
export const FAILED_WORKFLOW_BLOCKED_MS = 24 * 60 * 60 * 1000

function failedWorkflowState(endedAt: string | null | undefined, now: number): RunState {
  const ended = endedAt ? Date.parse(endedAt) : NaN
  // An unknown end time (an older gateway) keeps today's behaviour: blocked.
  return Number.isFinite(ended) && now - ended > FAILED_WORKFLOW_BLOCKED_MS ? 'stopped' : 'blocked'
}

/** The choices an idle session's newest reply offers, or none when it is not
 *  waiting on them: the session is running, its newest turn was interrupted (a turn
 *  cut below finished wake-ups is only Resume's), or a queued prompt
 *  may already be the answer. A command-shaped label is dropped, since sent
 *  bare it would run rather than say (see dispatchShape.ts). The one definition
 *  of the rule; the Command Center and the sidebar's needs-me card both read it. */
export function replyOptions(s: ReplySlot): string[] {
  return offeredReplyOptions(s).filter(label => !dispatchIsCommandShaped(label))
}

type ReplySlot = Pick<ChatSlot, 'has_options' | 'options' | 'running' | 'interrupted' | 'interrupted_below_wakes' | 'queue_depth'>

/** Every option an idle slot's last reply offers, command-shaped labels included.
 *  Whether the slot waits on the person reads this; which labels may be sent bare
 *  reads `replyOptions`. */
export function offeredReplyOptions(s: ReplySlot): string[] {
  const offered = s.has_options ? (s.options || []).filter(Boolean) : []
  if (!offered.length || s.running || (s.interrupted && !s.interrupted_below_wakes) || (s.queue_depth ?? 0) > 0) return []
  return offered
}

export function buildCommandCenter(source: CommandCenterSources, now = Date.now()) {
  const slots = scopedSlots(source.slots, source.root)
  const keys = new Set(slots.map(s => s.key))
  const attention: AttentionItem[] = []
  const addAttention = (item: AttentionItem) => addOnce(attention, item)
  for (const q of source.questions) {
    // A recorded question the person took off the bell hides no later reply of its chat.
    if (q.ledger_ask && source.dismissed?.includes(q.ledger_ask.id)) continue
    const slot = slotKey(q.slot)
    if (keys.has(slot)) addAttention({ id: q.ledger_ask?.id ?? `question:${slot}:${q.ask_id || q.card_id || slot}`, slot, kind: 'question', question: q })
  }
  // An idle session whose newest reply ends in `[OPTIONS: ...]` is waiting on
  // the user's choice just as a question card is; the sessions board already
  // files it under "waiting" (`inferLane`). `has_options` is computed from the
  // NEWEST reply only, so an ask a later turn talked over never comes back.
  // A real question card for the same session wins: it is the richer ask. A
  // queued prompt may already be the answer: it writes no transcript row until
  // it runs, so `has_options` stays true and the ask must not be offered twice.
  for (const s of slots) {
    // The card stays even when every label is withheld, so the ask is never hidden;
    // it says the rest are answered in the session.
    const offered = offeredReplyOptions(s)
    const labels = replyOptions(s)
    if (!offered.length || attention.some(a => a.slot === s.key && a.kind === 'question'
      && (!a.question?.ledger_ask || sameAsk(a.question, offered)))) continue
    addAttention({ id: `options:${s.key}:${s.options_ts || ''}:${offered.join('\u0000')}`, slot: s.key, kind: 'question',
      sessionOnlyOptions: offered.length - labels.length,
      question: { slot: s.key, followUp: true, reply_ts: s.options_ts || '', questions: [{ question: '', options: labels.map(label => ({ label })) }] } })
  }
  for (const s of slots) {
    const first = s.pending_approval ? s.pending_approval_info : null
    // A session may wait on several requests: `more` holds those after the first.
    for (const approval of first ? [first, ...(first.more ?? [])] : []) {
      if (!approval.request_id) continue
      // An override card is answered only in its session, so it is listed as one with
      // no buttons, as the coordinator's is below.
      if (approval.origin === 'native' && approval.request_mid && approval.deny_override !== '1') {
        // Registry IDs can collide. Native provenance never comes from the
        // absence of a coordinator record, and each origin keeps its own card.
        addAttention({ id: `native-approval:${s.key}:${approval.request_id}:${approval.request_mid}`, slot: s.key, kind: 'approval', native: true,
          approvalMode: effectiveApprovalMode(source.approvalMode || 'normal', s),
          approval: { id: approval.request_id, request_mid: approval.request_mid, slot: s.key, tool: approval.tool, tool_input: approval.tool_input, tool_purpose: approval.tool_purpose, ...(approval.session_allow ? { session_allow: approval.session_allow } : {}),
            ...(approval.aws_first_use ? { aws_first_use: approval.aws_first_use } : {}), ...(approval.soft_confirm ? { soft_confirm: approval.soft_confirm } : {}), ...(approval.safety_flagged ? { safety_flagged: approval.safety_flagged } : {}) } })
      } else if (approval.origin !== 'coordinator' || !source.approvals.some(a => a.id === approval.request_id && slotKey(a.slot || '') === s.key)) {
        // Only a proven coordinator mirror is deduplicated by the inventory
        // loop below, which retains its exact raw routing slot. Otherwise the
        // host session is the only safe action, including legacy snapshots.
        addAttention({ id: `session-approval:${s.key}`, slot: s.key, kind: 'approval', safety_flagged: approval.safety_flagged,
          approvalMode: effectiveApprovalMode(source.approvalMode || 'normal', s) })
      }
    }
  }
  for (const approval of source.approvals) {
    const slot = slotKey(approval.slot || '')
    // The coordinator mints `instance` because a caller's approval id can
    // recur. Both render sites key the card by this id, so a replacement
    // request must not reconcile onto a card whose decision already landed.
    // An override card is answered only in its session (Allow once / for this
    // session / Reject), so it is listed as one with no buttons here.
    if (keys.has(slot) && approval.deny_override_rule) addAttention({ id: `session-approval:${slot}`, slot, kind: 'approval', safety_flagged: approval.safety_flagged,
      approvalMode: effectiveApprovalMode(source.approvalMode || 'normal', slots.find(s => s.key === slot)) })
    else if (keys.has(slot)) addAttention({ id: `approval:${slot}:${approval.id}:${approval.instance || ''}`, slot, kind: 'approval', native: false, approval,
      approvalMode: effectiveApprovalMode(source.approvalMode || 'normal', slots.find(s => s.key === slot)) })
  }
  for (const s of slots) {
    if (s.pending_approval && !attention.some(a => a.slot === s.key && a.kind === 'approval')) {
      addAttention({ id: `session-approval:${s.key}`, slot: s.key, kind: 'approval', safety_flagged: s.pending_approval_info?.safety_flagged,
        approvalMode: effectiveApprovalMode(source.approvalMode || 'normal', s) })
    }
    if (s.needs_input && !attention.some(a => a.slot === s.key && !a.question?.ledger_ask)) {
      addAttention({ id: `session-input:${s.key}`, slot: s.key, kind: 'open_session' })
    }
  }
  // The one rule: a Crew Mode worker's approval is decided on its conductor's
  // card, so here it is info that links there (edge review R3 G4).
  const surface = source.root === null ? 'session_dashboards' : 'conductor_side_panel'
  const rowByKey = new Map(slots.map(s => [s.key, s]))
  for (let i = 0; i < attention.length; i++) {
    const item = attention[i]
    const row = rowByKey.get(item.slot)
    if (item.kind === 'approval' && crewRootOf(row) && !crewApprovalDecidableHere(row, surface)) {
      attention[i] = { ...item, crewCard: crewRootOf(row), native: undefined }
    }
  }
  const crewWaiting = source.crewWaiting || {}
  const flagOf = (s: ChatSlot) => source.flaggedBehind?.[s.key] ? '1' : undefined
  for (const s of slots) {
    const count = crewWaiting[s.key] ?? 0
    if (count > 0) addAttention({ id: `crew-approval:${s.key}`, slot: s.key, kind: 'approval', crewCard: s.key, crewCount: count, safety_flagged: flagOf(s) })
  }
  const mateWaiting = source.mateWaiting || {}
  for (const s of slots) {
    if (mateWaiting[s.key]) addAttention({ id: `mate-waiting:${s.key}`, slot: s.key, kind: 'open_session', mateChat: true, safety_flagged: flagOf(s) })
  }
  // A turn can be idle while delegated work is active, or while a queued
  // message waits to run; those slot flags keep the session running.
  const nodes: RunNode[] = slots.map((s, index) => ({
    id: `session:${s.key}`, kind: 'session', ref: s.key, slot: s.key, title: s.title && !isUntitledSession(s) ? s.title : '', ordinal: index + 1,
    state: s.needs_input || s.pending_approval || (crewWaiting[s.key] ?? 0) > 0 || mateWaiting[s.key] ? 'needs_input' : s.running && !turnRunning(s) && !s.subagents_running ? 'waiting' : s.running || s.subagents_running || readyQueueDepth(s) > 0 ? 'running' : 'idle',
    detail: s.todo?.current || undefined,
  }))
  const agentIds = new Set<string>()
  for (const s of slots) {
    for (const a of Object.values(source.subagents[s.key] || {})) {
      if (agentIds.has(a.id)) continue
      agentIds.add(a.id)
      nodes.push({ id: `subagent:${a.id}`, kind: 'subagent', ref: a.id, slot: s.key, title: a.task !== a.id ? a.task : '', ordinal: nodes.length + 1,
        state: a.status === 'done' ? 'done' : a.status === 'stopped' ? 'stopped' : a.status === 'error' || a.stalled ? 'blocked' : isAwaitingSpawnApproval(a) ? 'needs_input' : a.status === 'pending' ? 'waiting' : 'running',
        detail: a.lastTool || undefined, error: a.error || undefined })
    }
  }
  for (const w of source.workflows) {
    const slot = slotKey(w.session_key || '')
    if (!keys.has(slot)) continue
    // A paused workflow is resumable, so its label is "waiting" rather than
    // stopped; planning is active work even before execution starts.
    nodes.push({ id: `workflow:${w.run_id}`, kind: 'workflow', ref: w.run_id, slot, title: w.name && w.name !== w.run_id ? w.name : '', ordinal: nodes.length + 1,
      state: w.status === 'finished' ? 'done' : w.status === 'failed' ? failedWorkflowState(w.ended_at, now) : w.status === 'cancelled' ? 'stopped'
        : w.status === 'paused' || w.status === 'pausing' ? 'waiting'
          : w.status === 'running' || w.status === 'planning' || w.status === 'planned' ? 'running' : 'idle',
      detail: w.last_log, error: w.error || undefined })
  }
  const workItems = (source.work?.items || []).map(w => ({ ...w,
    state: (w.state === 'accepted' ? 'done' : w.state === 'rejected' || w.state === 'abandoned' ? 'stopped' : w.status === 'blocked' ? 'blocked' : w.status === 'question' ? 'waiting' : 'running') as RunState,
  }))
  const todo = slots.find(s => s.key === source.root)?.todo
  // A worker's "done" report isn't the conductor's acceptance. Omitted ledger
  // entries make a denominator unknowable; show counts without a percentage.
  const progress = workItems.length && !source.work?.omitted
    ? { done: workItems.filter(w => w.state === 'done').length, total: workItems.length, source: 'work' as const }
    : !workItems.length && todo?.tasks.length
      ? { done: todo.tasks.filter(t => t.completed).length, total: todo.tasks.length, source: 'todo' as const }
      : null
  const RESTING: RunState[] = ['idle', 'done', 'stopped']
  // A paused workflow waits on nobody and no tile counts or lists it, so it
  // rests; a pending subagent or a work item's open question also reads
  // `waiting`, but those are still the task's own unfinished work.
  const atRest = (node: { kind?: RunNode['kind']; state: RunState }) => RESTING.includes(node.state) || (node.kind === 'workflow' && node.state === 'waiting')
  return { nodes, attention, workItems, progress,
    running: nodes.filter(n => n.state === 'running').length,
    blocked: nodes.filter(n => n.state === 'blocked').length + workItems.filter(w => w.state === 'blocked').length,
    // Nothing runs, waits or asks, and every counted item rests. An idle session
    // with an open plan is NOT settled: the plan is unfinished work in its own
    // right, so the plan is tested on its own whether or not a work board
    // supplies the progress number. A board that omitted entries is not settled
    // either: the items it did not return may be the open ones. The board needs
    // no done-over-total test: `done` counts acceptances, so a rejected or
    // abandoned item rests without ever counting, and `workItems.every` covers it.
    settled: attention.length === 0 && !source.work?.omitted && nodes.every(atRest)
      && workItems.every(atRest) && (!todo?.tasks.length || todo.tasks.every(t => t.completed)),
  }
}

export type CommandCenterModel = ReturnType<typeof buildCommandCenter>
