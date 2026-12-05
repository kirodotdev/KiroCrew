/**
 * The inline card a KAS `run_workflow` tool call draws in its chat's transcript
 * (agent.kas_workflows), shaped like the Kiro IDE's in-chat run card:
 *
 *   Revenue Analysis                         (● Running)  [⏸] [Stop]
 *   4-step workflow · Data → Analysis → Report → Export
 *   ◌ Analysis  wf-coder
 *   Step 2/5 · 1m 4s
 *
 * The card spans the chat column, as the chat's other cards do. It starts
 * folded to its header line, as the chat's tool cards do: a click on the line
 * unfolds the run's meta line, status lines and steps tree, and the button
 * after it opens the side panel's Workflows tab on this run. What waits on the
 * person (a step parked for a reply, a question, an approval, a loop out of
 * passes) stays visible under the card folded or not, since a chat-started run
 * has no other surface in the chat to answer them.
 *
 * Identified from the tool's persisted OUTPUT, not its title: Kiro Agent
 * answers `run_workflow` with text that opens "Workflow 'wf_…' started
 * successfully." (older engines with `{"workflowId": "wf_…", "status": …}`),
 * which also works for historical messages. Off a KAS backend, or with the KAS
 * workflows preview off, it draws `fallback` (the generic tool line) instead.
 */
import type { ReactNode } from 'react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ChevronDown, MessageSquareReply, Workflow } from 'lucide-react'

import type { KasApproval, KasQuestion, KasRunNode, KasRunRow } from '../../../api/client'
import type { ChatMessage } from '../../../types'
import { Badge, Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { useAppDispatch } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { useSlotId } from '../../../providers/SlotContext'
import { isToolCallRow, stripToolCallLead } from '../../../lib/toolRowContract'
import { fmtElapsed } from '../../../i18n/format'
import { fmtDateTime } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import {
  approvalsFor,
  findNode,
  inputWaitNode,
  isTerminalRun,
  lastStepNote,
  liveStatusLine,
  pauseLine,
  planSummary,
  questionsFor,
  ROW_BUTTONS,
  runBadge,
  runElapsedMs,
  runStartedAt,
  runStepTally,
  runTitle,
  servedByMcp,
  showNeedsYouPill,
} from './kasModel'
import { AgentTag, KasRunStatusIcon, useNow } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import { KasApprovalCard, approvalAnswerFailure } from './KasRunView'
import { KasLoopExhaustedControls, KasPauseReasonLine, KasPlanUpdateLine } from './KasParityControls'
import { KasQuestionCard } from './KasQuestionCard'
import { KasStepsTree } from './KasStepsTree'
import { setKasSelection } from './kasSelection'
import { useKasChatRuns, useKasRunActions, useKasState, useKasStepTranscript, useKasWorkflowsEnabled, useKasWorkflowsSetting } from './useKasWorkflows'

const KAS_WORKFLOW_ID_RE = /^wf_[0-9a-f]{8,64}$/
/** The opening of Kiro Agent's `run_workflow` result (`startedSummary` in kiro-agent
 *  `tools/run-workflow.ts`), which names the run it started. */
const KAS_STARTED_RE = /^Workflow '(wf_[0-9a-f]{8,64})' started successfully\./
/** The title Kiro Agent gives its `run_workflow` tool (`RunWorkflowTool.title` in
 *  kiro-agent `tools/run-workflow.ts`), which the row reads after its lead. Held as
 *  a regex: a wire value matched exactly, not copy, so it stays out of the i18n
 *  catalog (as `toolRowContract` keeps its leads). */
const KAS_RUN_WORKFLOW_TITLE_RE = /^Run Workflow$/

/** The run id a KAS `run_workflow` tool message started, or null for any other message. */
export function extractKasWorkflowId(message: ChatMessage): string | null {
  // Either tool row lead (`Tool:` or the old saved glyph; toolRowContract), then
  // Kiro Agent's own title: another tool printing the same text is not a launch.
  if (message.role !== 'tool' || !isToolCallRow(message.content)) return null
  if (!KAS_RUN_WORKFLOW_TITLE_RE.test(stripToolCallLead(message.content).trim())) return null
  // An MCP-served call (trusted `meta.mcp_server`) is never KAS's own launch,
  // whatever its output looks like.
  if (servedByMcp(message)) return null
  const output = message.meta?.output
  if (typeof output !== 'string') return null
  const text = output.trimStart()
  const started = KAS_STARTED_RE.exec(text)
  if (started) return started[1]
  if (!text.startsWith('{')) return null
  try {
    const body = JSON.parse(output) as { workflowId?: unknown; status?: unknown }
    if (typeof body.workflowId !== 'string' || typeof body.status !== 'string') return null
    return KAS_WORKFLOW_ID_RE.test(body.workflowId) ? body.workflowId : null
  } catch {
    return null
  }
}

/** True for a KAS run_workflow launch, which renders as its card and is never folded away. */
export function isKasRunWorkflowTool(message: ChatMessage): boolean {
  return extractKasWorkflowId(message) !== null
}

/** The `A → B → C` step chain, or null with no plan. The leaf-step COUNT lives
 *  in {@link runFooterLine} ("{done}/{total} steps") now, so the card no longer
 *  carries a separate "{n}-step workflow" label that disagreed with it. */
export function planMetaLine(row: Pick<KasRunRow, 'nodes'>): string | null {
  const plan = planSummary(row)
  if (!plan) return null
  return plan.labels.join(' → ') + (plan.more ? ' → …' : '')
}

/** The `{started} · {done}/{total} steps · {elapsed}` line (each part omitted
 *  when unknown). `{done}/{total}` is the run's single leaf-step tally, the SAME
 *  number the run detail's header shows. */
export function runFooterLine(row: KasRunRow, now: number): string | null {
  const parts: string[] = []
  // The IDE shows when the run started; Crew only ever showed elapsed (gap 24).
  const started = runStartedAt(row)
  if (started) parts.push(i18nT('apps.workflows.kas.started_at', { when: fmtDateTime(started) }))
  const tally = runStepTally(row)
  if (tally) parts.push(i18nT('apps.workflows.kas.dock_steps', tally))
  const elapsed = runElapsedMs(row, now)
  if (elapsed != null) parts.push(fmtElapsed(elapsed, { wholeSeconds: true }))
  return parts.length > 0 ? parts.join(' · ') : null
}

export function KasRunCardCompact({
  row,
  approvals,
  questions = [],
  readOnly = false,
}: {
  row: KasRunRow
  approvals: readonly KasApproval[]
  /** Open question-tool asks; this run's are answered under the card. */
  questions?: readonly KasQuestion[]
  /** Workflows off, run still held: view + Stop only, with a note and a settings link. */
  readOnly?: boolean
}) {
  const dispatch = useAppDispatch()
  const navigate = useNavigate()
  const slotId = useSlotId()
  const { answer } = useKasRunActions()
  const open = () => {
    setKasSelection(slotId ?? row.slotKey, { workflowId: row.workflowId })
    dispatch(openActivityToTab('workflows'))
  }
  // The header holds its line and two places: with one run control it is a
  // button there, else the primary is, and the More actions trigger takes the
  // other place, holding the rest and Open run.
  const { controls, failure: controlFailure } = useKasRunControls(row, { stopOnly: readOnly, buttons: ROW_BUTTONS - 1, onOpenRun: open })
  const now = useNow(!isTerminalRun(row))
  const title = runTitle(row)
  const badge = runBadge(row)
  const live = liveStatusLine(row)
  // One line: `A → B → C · Started … · {done}/{total} steps · {elapsed}`.
  const metaLine = [planMetaLine(row), runFooterLine(row, now)].filter(Boolean).join(' · ')
  const asks = questionsFor(questions, row.workflowId)
  // The structured pause line is drawn under the card (it may carry KAS's own
  // detail), so the header's live line does not repeat it.
  const parked = live?.kind === 'reason' && pauseLine(row) ? null : live
  // A step parked on the person's input: the card names the real question (from
  // the step's own note) and offers a Reply, in place of the generic pause line.
  const waitNode = readOnly ? null : inputWaitNode(row.nodes)
  // Folded to the header line until the reader unfolds it, like a tool card.
  const [expanded, setExpanded] = useState(false)
  const showTree = !readOnly && row.nodes.length > 0

  const openStep = (nodeId: string, path: string) => {
    setKasSelection(slotId ?? row.slotKey, { workflowId: row.workflowId, nodeId, path })
    dispatch(openActivityToTab('workflows'))
  }

  return (
    <article
      className="w-full rounded-lg border border-border bg-bg-elevated text-text transition-colors hover:border-accent/50"
      data-testid="kas-inline-card"
      data-workflow-id={row.workflowId}
      aria-label={title}
    >
      <div className="flex items-start gap-1 px-3 py-2">
        <button
          type="button"
          className="flex-1 min-w-0 text-left bg-transparent border-none p-0 cursor-pointer text-text flex flex-col gap-0.5 rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
          onClick={() => setExpanded(v => !v)}
          // The line's own text (the run's name and state) is its name;
          // aria-expanded says whether the card is unfolded.
          aria-expanded={expanded}
          data-testid="kas-inline-toggle"
        >
          <span className="flex items-center gap-2 min-w-0">
            <span className="font-semibold text-[13px] text-text-strong truncate min-w-0">{title}</span>
            {/* A run that needs a person reads only "Needs you"; the base
                "Paused" badge would otherwise sit redundantly beside it (gap F). */}
            {showNeedsYouPill(row) ? (
              <Badge variant="warn" className="text-[11px] px-1.5 py-0" data-testid="kas-needs-you">
                {i18nT('apps.workflows.kas.state_needs_you')}
              </Badge>
            ) : (
              <Badge variant={badge.variant} className="text-[11px] px-1.5 py-0" data-testid="kas-run-state">
                {badge.label}
              </Badge>
            )}
            <ChevronDown
              size={13}
              className={`ml-auto shrink-0 text-muted transition-transform ${expanded ? 'rotate-180' : ''}`}
              aria-hidden="true"
            />
          </span>
          {expanded && metaLine ? (
            <span className="text-[12px] text-muted" data-testid="kas-inline-meta">
              {metaLine}
            </span>
          ) : null}
          {expanded && parked ? (
            <span
              className={`flex items-center gap-1.5 text-[12px] min-w-0 ${parked.kind === 'blocking' ? 'text-warn' : 'text-text'}`}
              data-testid="kas-inline-status"
            >
              <KasRunStatusIcon display={row.controls.display} attention={parked.kind === 'blocking'} size={12} />
              <span className="truncate min-w-0">{parked.text}</span>
              {parked.kind === 'active' && parked.agent ? <AgentTag agent={parked.agent} /> : null}
            </span>
          ) : null}
        </button>
        {controls}
      </div>
      {controlFailure ? (
        <div className="px-3 pb-2">
          {/* No hand-off: the card's question forms below may hold picked answers. */}
          <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={controlFailure} variant="inline" testId="kas-control-error" />
        </div>
      ) : null}
      {readOnly ? (
        <div className="px-3 pb-2 text-[12px] text-muted" data-testid="kas-inline-off-note">
          {i18nT('apps.workflows.kas.workflows_off_note')}{' '}
          <button
            type="button"
            className="text-accent bg-transparent border-none p-0 cursor-pointer hover:underline"
            // The Feature Previews section carries data-setting-key
            // "feature-previews-section" (FEATURE_PREVIEWS_HIGHLIGHT_ANCHOR); ringing
            // it lands the reader on the whole card rather than one row.
            onClick={() => navigate('/settings/developer?highlight=key:feature-previews-section')}
            data-testid="kas-inline-off-settings"
          >
            {i18nT('apps.workflows.kas.workflows_off_settings')}
          </button>
        </div>
      ) : null}
      {waitNode ? (
        <div className="px-3 pb-2" data-testid="kas-inline-pause">
          <InputWaitLine row={row} node={waitNode} onReply={() => openStep(waitNode.id, waitNode.path)} />
        </div>
      ) : expanded && pauseLine(row) && live?.kind !== 'blocking' ? (
        <div className="px-3 pb-2" data-testid="kas-inline-pause">
          <KasPauseReasonLine row={row} />
        </div>
      ) : null}
      {expanded ? <KasPlanUpdateLine row={row} className="px-3 pb-2" testId="kas-inline-plan-update" /> : null}
      {expanded && showTree ? (
        <div className="px-3 pb-2" data-testid="kas-inline-tree">
          <KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={openStep} row={row} />
        </div>
      ) : null}
      {!readOnly ? (
        <div className="empty:hidden px-3 pb-3 flex flex-col gap-2">
          <KasLoopExhaustedControls row={row} />
          {asks.map(q => (
            <KasQuestionCard key={q.key} question={q} stepLabel={findNode(row.nodes, q.nodeId)?.label ?? null} />
          ))}
        </div>
      ) : null}
      {!readOnly && approvals.length > 0 ? (
        <div className="flex flex-col gap-2 px-3 pb-3">
          {approvals.map(approval => (
            <KasApprovalCard
              key={approval.key}
              approval={approval}
              pending={answer.isPending && answer.variables?.key === approval.key}
              error={approvalAnswerFailure(answer, approval.key)}
              onAnswer={optionId => answer.mutate({ key: approval.key, optionId })}
            />
          ))}
        </div>
      ) : null}
    </article>
  )
}

/**
 * The real question a step asked when it parked for input — its latest
 * `send_message` note, read from the step's own transcript — with a Reply that
 * opens the step's composer. Until the note loads (or when none is found) it
 * falls back to KAS's own pause line, so the card is never blank; a failed read
 * also says so under the quote.
 */
function InputWaitLine({ row, node, onReply }: { row: KasRunRow; node: KasRunNode; onReply: () => void }) {
  const query = useKasStepTranscript(row.workflowId, node.id, node.path ?? null)
  const note = query.data ? lastStepNote(query.data.entries) : null
  return (
    <div className="flex flex-col gap-1.5" data-testid="kas-inline-question">
      {/* The step's real question, in a warn-bordered quote labelled "<step> asks". */}
      <div className="rounded-md border border-warn/50 bg-warn-subtle px-2.5 py-1.5 flex flex-col gap-0.5">
        <p className="m-0 text-[11px] font-medium text-warn-text">{i18nT('apps.workflows.kas.step_asks', { step: node.label })}</p>
        {note ? (
          <p className="m-0 text-[12px] text-text break-words line-clamp-3">{note.text}</p>
        ) : (
          <KasPauseReasonLine row={row} />
        )}
      </div>
      {/* No hand-off: the card's question forms below may hold picked answers. */}
      <ErrorNotice
        title={i18nT('apps.workflows.workflowRunTree.transcript_load_failed')}
        message={query.isError ? (query.error instanceof Error ? query.error.message : String(query.error)) : null}
        variant="inline"
        impact="minor"
      />
      {/* The one filled button on the card: opens this step in the run view. */}
      <button
        type="button"
        className="self-start inline-flex items-center gap-1 rounded bg-accent text-accent-fg text-[11.5px] px-2 py-0.5 border-none cursor-pointer hover:bg-accent-hover"
        onClick={onReply}
        data-testid="kas-inline-reply"
      >
        <MessageSquareReply size={12} aria-hidden="true" />
        {i18nT('apps.workflows.kas.reply_open')}
      </button>
    </div>
  )
}

function Inner({ workflowId, readOnly, fallback }: { workflowId: string; readOnly: boolean; fallback: ReactNode }) {
  const state = useKasState(true)
  const dispatch = useAppDispatch()
  const slotId = useSlotId()
  const live = state.data?.runs.find(r => r.workflowId === workflowId)
  // Not in the live state (a run from before a gateway restart): read this
  // chat's runs as Kiro Agent lists them, once.
  const listed = useKasChatRuns(slotId, state.isSuccess && !live)
  const row = live ?? listed.data?.runs.find(r => r.workflowId === workflowId)
  if (row) {
    return (
      <KasRunCardCompact
        row={row}
        approvals={approvalsFor(state.data?.approvals ?? [], workflowId)}
        questions={state.data?.questions ?? []}
        readOnly={readOnly}
      />
    )
  }
  // Read-only mode (workflows off): the /state read is refused once the router
  // holds no run, so a run no longer in flight shows nothing — exactly
  // origin/main, the generic tool line.
  if (readOnly) return <>{fallback}</>
  // Either read failing leaves the run unknown: the live state, or the chat's
  // run history that a run from before a gateway restart is found in.
  const readError = state.isError ? state.error : listed.isError ? listed.error : null
  if (readError) {
    return (
      <div className="w-full" data-testid="kas-inline-run-error">
        {/* Hand-off on: this card holds no draft, and the composer beneath
            persists its own per chat. */}
        <ErrorNotice
          title={i18nT('apps.workflows.kas.runs_read_failed')}
          message={readError instanceof Error ? readError.message : String(readError)}
          variant="inline"
          askAgent
        />
      </div>
    )
  }
  // The chat's run history answered without the run (it was deleted): there is
  // no run to show or open, so the call reads as it does with Workflows off.
  if (listed.isSuccess) return <>{fallback}</>
  // Enabled but not found yet: the live state or the chat's run history is
  // still being read. The panel lists the chat's runs.
  return (
    <div
      className="w-full border border-border rounded-lg bg-bg-elevated text-text px-3 py-2 flex items-center gap-2 text-[13px]"
      data-testid="kas-inline-run-placeholder"
    >
      <Workflow size={14} className="text-muted shrink-0" aria-hidden="true" />
      <span className="truncate min-w-0">{i18nT('apps.workflows.kas.starting_workflow')}</span>
      <Btn className="ml-auto" onClick={() => dispatch(openActivityToTab('workflows'))}>
        {i18nT('apps.workflows.kas.open_workflows_panel')}
      </Btn>
    </div>
  )
}

export function KasInlineRunCard({ workflowId, fallback }: { workflowId: string; fallback: ReactNode }) {
  const { enabled, loading } = useKasWorkflowsEnabled()
  const { kasBackend } = useKasWorkflowsSetting()
  // While the engine probe is in flight show the fallback rather than a blank;
  // on a Crew backend that is the final answer, so it must not flash away.
  if (loading) return <>{fallback}</>
  // On a Kiro Agent backend with the switch off, a run the router still holds is
  // shown read-only (gap 5): view + Stop, no launch/resume/retry/grant/answers.
  // Anywhere else, OFF is origin/main — the generic tool line.
  const readOnly = !enabled && kasBackend
  if (!enabled && !readOnly) return <>{fallback}</>
  return (
    <div className="my-1">
      <Inner workflowId={workflowId} readOnly={readOnly} fallback={fallback} />
    </div>
  )
}
