/**
 * One workflow step's own chat session, as the Kiro IDE shows it in the run
 * view: the step's prompt, the assistant's replies, and — folded PER REPLY —
 * the reasoning and tool rows that led to each. Every plain reply is preceded
 * by a right-aligned "Thought (N) + Tools (M)" chip holding that work, carries
 * a timestamp beneath it, and a `send_message` note to the parent chat draws
 * its own card. Once the step's turn is over, the main chat's meta line
 * (`TurnStatsLine`: model · credits · elapsed) closes its latest work. The main
 * chat's composer (`KasStepComposer`) sits at the bottom of the pane, taking a
 * reply while the step waits for one and otherwise locked with the reason.
 *
 * Read from `GET /api/workflows/kas/runs/{id}/steps/{node}/transcript`, again
 * each time the gateway reports the step's transcript changed
 * (`useKasStepTranscript`).
 */
import { useMemo, useState, type ReactNode } from 'react'
import {
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Circle,
  FilePen,
  FileText,
  Globe,
  Loader2,
  Search,
  ShieldQuestion,
  Terminal,
  Trash2,
  Wrench,
  XCircle,
} from 'lucide-react'

import type { KasStepEntry, KasStepTranscript } from '../../../api/client'
import { apiErrorCode } from '../../../api/apiError'
import MarkdownRenderer from '../../../components/MarkdownRenderer'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { ComposerMoreMenuShell } from '../../../components/chat-input/ComposerMoreMenu'
import { loadChatConfig } from '../../../pages/chat/ChatSettings'
import { TurnStatsLine, type TurnStats } from '../../../pages/chat/TurnStatsLine'
import { useChatSetting } from '../../../hooks/useChatSetting'
import { useMenuOpensDialog } from '../../../hooks/useMenuOpensDialog'
import { fmtTimeNumeric } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { foldReplies, parseParentMessage, stepReplies, type StepChip } from './kasModel'
import { SessionMessageCard } from '../../../pages/chat/SessionMessageCard'
import { KasStepComposer } from './KasStepComposer'
import { useKasStepTranscript } from './useKasWorkflows'

/** A prompt longer than this many lines (or characters) starts collapsed. */
const PROMPT_LINES = 6
const PROMPT_CHARS = 600

function ToolKindIcon({ kind }: { kind: string | null }) {
  const props = { size: 12, className: 'text-muted shrink-0', 'aria-hidden': true as const }
  switch (kind) {
    case 'read':
      return <FileText {...props} />
    case 'edit':
    case 'move':
      return <FilePen {...props} />
    case 'delete':
      return <Trash2 {...props} />
    case 'search':
      return <Search {...props} />
    case 'execute':
      return <Terminal {...props} />
    case 'fetch':
      return <Globe {...props} />
    case 'think':
      return <Brain {...props} />
    default:
      return <Wrench {...props} />
  }
}

function ToolStatusIcon({ status }: { status: string }) {
  switch (status) {
    case 'completed':
      return <CheckCircle2 size={12} className="text-ok shrink-0" aria-label={i18nT('apps.workflows.kas.state_completed')} />
    case 'failed':
      return <XCircle size={12} className="text-danger shrink-0" aria-label={i18nT('apps.workflows.kas.state_failed')} />
    case 'waiting_approval':
      return (
        <ShieldQuestion size={12} className="text-warn shrink-0" aria-label={i18nT('apps.workflows.kas.tool_waiting_approval')} />
      )
    // A live call: the gateway reports `running`, KAS itself `in_progress`.
    case 'running':
    case 'in_progress':
      return (
        <Loader2 size={12} className="text-accent shrink-0 motion-safe:animate-spin" aria-label={i18nT('apps.workflows.kas.state_running')} />
      )
    default:
      return <Circle size={12} className="text-muted shrink-0" aria-label={i18nT('apps.workflows.kas.step_pending')} />
  }
}

function UserPrompt({ text }: { text: string }) {
  const long = text.split('\n').length > PROMPT_LINES || text.length > PROMPT_CHARS
  const [open, setOpen] = useState(false)
  return (
    <div className="self-end max-w-[92%] rounded-lg bg-bg-hover text-text px-3 py-2 text-[12.5px]" data-testid="kas-step-user">
      {/* The step prompt is the recipe's Markdown (headings, lists, code), so it
          renders like any chat message; collapsed it keeps ~6 lines' height. */}
      <div className={`break-words ${long && !open ? 'max-h-[9.5em] overflow-hidden' : ''}`}>
        <MarkdownRenderer content={text} />
      </div>
      {long ? (
        <Btn
          type="button"
          className="inline-block mt-1 p-0 border-0 rounded-none text-[11.5px] text-accent hover:underline hover:bg-transparent transition-none active:scale-100"
          onClick={() => setOpen(v => !v)}
          aria-expanded={open}
        >
          {open ? i18nT('apps.workflows.kas.show_less') : i18nT('apps.workflows.kas.show_more')}
        </Btn>
      ) : null}
    </div>
  )
}

/** Short thinking reads as the step's narration; only a long block folds away. */
const REASONING_INLINE_CHARS = 400

function Reasoning({ text }: { text: string }) {
  if (text.length <= REASONING_INLINE_CHARS) {
    return (
      <div className="text-[12px] text-muted italic break-words" data-testid="kas-step-reasoning">
        <MarkdownRenderer content={text} />
      </div>
    )
  }
  return (
    <details className="text-[12px] text-muted" data-testid="kas-step-reasoning">
      <summary className="cursor-pointer select-none">{i18nT('apps.workflows.kas.thinking')}</summary>
      <div className="mt-1 pl-3 border-l border-border break-words">
        <MarkdownRenderer content={text} />
      </div>
    </details>
  )
}

function ToolRow({ entry }: { entry: Extract<KasStepEntry, { kind: 'tool' }> }) {
  const [open, setOpen] = useState(false)
  // What the call DID (the command, the path), like the chat's own tool rows;
  // the generic title ("Run Command") only when the call carried no input.
  const label = entry.input || entry.title || entry.name
  const detail = entry.output
  return (
    <div className="rounded border border-border bg-bg text-text" data-testid="kas-step-tool" data-status={entry.status}>
      <Btn
        type="button"
        className="w-full flex items-center gap-1.5 px-2 py-1 border-0 rounded-none text-left text-[12px] text-text hover:bg-transparent transition-none active:scale-100 disabled:cursor-default disabled:opacity-100"
        onClick={() => setOpen(v => !v)}
        aria-expanded={detail ? open : undefined}
        disabled={!detail}
        title={entry.title || undefined}
      >
        {detail ? (
          open ? (
            <ChevronDown size={11} className="text-muted shrink-0" aria-hidden="true" />
          ) : (
            <ChevronRight size={11} className="text-muted shrink-0" aria-hidden="true" />
          )
        ) : (
          <span className="w-[11px] shrink-0" aria-hidden="true" />
        )}
        <ToolKindIcon kind={entry.toolKind} />
        <span className="truncate min-w-0 font-mono text-[11.5px]">{label}</span>
        <span className="ml-auto">
          <ToolStatusIcon status={entry.status} />
        </span>
      </Btn>
      {open && detail ? (
        <pre className="m-0 border-t border-border px-2 py-1.5 text-[11.5px] font-mono whitespace-pre-wrap break-all max-h-60 overflow-auto bg-bg text-text">
          {entry.input && entry.input.length > 120 ? <code className="block mb-1 text-muted">{entry.input}</code> : null}
          <code>{detail}</code>
        </pre>
      ) : null}
    </div>
  )
}

/** One reasoning or tool entry, inside an expanded chip. */
function WorkEntry({ entry }: { entry: KasStepEntry }) {
  if (entry.kind === 'tool') return <ToolRow entry={entry} />
  if (entry.kind === 'assistant' && entry.reasoning) return <Reasoning text={entry.text} />
  // A user prompt never reaches a chip; an unexpected plain reply renders plainly.
  if (entry.kind === 'assistant') return <div className="text-[13px] text-text min-w-0"><MarkdownRenderer content={entry.text} /></div>
  return null
}

/** The chip's label: "Thought (N) + Tools (M)", omitting a zero half. */
function chipLabel(chip: StepChip): string {
  if (chip.thoughts > 0 && chip.tools > 0) {
    return i18nT('apps.workflows.kas.chip_thought_tools', { thoughts: chip.thoughts, tools: chip.tools })
  }
  if (chip.tools > 0) return i18nT('apps.workflows.kas.chip_tools', { n: chip.tools })
  return i18nT('apps.workflows.kas.chip_thought', { n: chip.thoughts })
}

/** The right-aligned "Thought (N) + Tools (M)" chip of the work since the last
 *  reply. Starts open only when the chat setting "Collapse all steps" is off; a
 *  running tool shows a spinner on the chip without expanding anything. */
function WorkChip({ chip, startOpen }: { chip: StepChip; startOpen: boolean }) {
  const [open, setOpen] = useState(startOpen)
  return (
    <div className="flex flex-col gap-1 items-end" data-testid="kas-step-chip" data-open={open ? 'true' : 'false'}>
      <Btn
        type="button"
        className="self-end gap-1 p-0 border-0 rounded-none text-[11.5px] text-muted hover:text-text hover:bg-transparent transition-none active:scale-100"
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
      >
        {chipLabel(chip)}
        {chip.running ? (
          <Loader2 size={11} className="text-accent motion-safe:animate-spin" aria-hidden="true" data-testid="kas-step-chip-spinner" />
        ) : open ? (
          <ChevronDown size={12} aria-hidden="true" />
        ) : (
          <ChevronRight size={12} aria-hidden="true" />
        )}
      </Btn>
      {open ? (
        <div className="w-full flex flex-col gap-2 pl-3 border-l border-border">
          {chip.entries.map(e => (
            <WorkEntry key={e.id} entry={e} />
          ))}
        </div>
      ) : null}
    </div>
  )
}

/** A step's `send_message` note to the run's parent chat, drawn as the OUTGOING
 *  session-message card as #25470 ships it ("This session · Sent to @parent",
 *  this session being the step). The step's agent and run name, which that card
 *  has no field for, go in KAS's own meta line beside it. */
function ParentMessageCard({
  entry,
  nodeId,
  stepLabel,
  agent,
  runName,
  chatTitle,
}: {
  entry: Extract<KasStepEntry, { kind: 'tool' }>
  nodeId: string
  stepLabel: string | null
  agent: string | null
  runName: string | null
  chatTitle: string | null
}) {
  const { text } = parseParentMessage(entry)
  const parent = chatTitle || i18nT('apps.workflows.kas.this_chat')
  const meta = [agent, runName].filter((part): part is string => !!part)
  return (
    <div className="flex flex-col gap-1" data-testid="kas-step-parent">
      <SessionMessageCard sender={{ key: nodeId, title: stepLabel || nodeId }} recipient={{ key: '', title: parent }} body={text} />
      {meta.length ? (
        <p className="m-0 text-[11px] text-muted truncate" data-testid="kas-step-parent-meta">
          {meta.join(' · ')}
        </p>
      ) : null}
    </div>
  )
}

/** A reply, with its preceding chip and a timestamp beneath it; `stats`, the
 *  step's meta line, goes between the two, where a chat reply draws it. */
function Reply({
  reply,
  chip,
  ts,
  startOpen,
  stats,
}: {
  reply: Extract<KasStepEntry, { kind: 'assistant' }>
  chip: StepChip | null
  ts: string | null
  startOpen: boolean
  stats: TurnStats | null
}) {
  return (
    <>
      {chip ? <WorkChip chip={chip} startOpen={startOpen} /> : null}
      <div className="text-[13px] text-text min-w-0" data-testid="kas-step-assistant">
        <MarkdownRenderer content={reply.text} />
      </div>
      {stats ? <TurnStatsLine turnStats={stats} /> : null}
      {ts ? (
        <p className="m-0 text-[10.5px] text-muted tabular-nums" data-testid="kas-step-ts">
          {fmtTimeNumeric(ts)}
        </p>
      ) : null}
    </>
  )
}

/**
 * The step's figures for its meta line: the model its session runs on (else
 * the run tree's), its credits and the time from its first frame to its latest.
 * Kiro Agent reports credits for the step session as a whole, not per turn, so
 * a step the person replied to shows the sum of its turns. Null with no times.
 */
function stepTurnStats(transcript: KasStepTranscript, treeModel: string | null): TurnStats | null {
  const elapsed = Date.parse(transcript.updatedAt ?? '') - Date.parse(transcript.startedAt ?? '')
  if (!(elapsed > 0)) return null
  return { elapsed_ms: elapsed, credits: transcript.credits ?? undefined, model: transcript.model ?? treeModel ?? undefined }
}

export function KasStepChat({
  workflowId,
  nodeId,
  path = null,
  stepRunning,
  canReply = false,
  needsYou = false,
  needsApproval = false,
  opened = false,
  chatTitle,
  agent,
  stepLabel = null,
  runName = null,
  model = null,
  effort = null,
  stepActions = null,
  stepActionsError = null,
}: {
  workflowId: string
  nodeId: string | null
  /** The step instance's runtime path; passed to the transcript fetch and reply. */
  path?: string | null
  /** The step is running per the run's tree: the composer says so. */
  stepRunning: boolean
  /** The step is parked for the person's next message: enable the composer. */
  canReply?: boolean
  /** The step waits on the person (`stepNeedsYou`), not only paused. */
  needsYou?: boolean
  /** A request of the step waits for an answer, given on its own card. */
  needsApproval?: boolean
  /** The person chose this step; false when the run's view picked it. */
  opened?: boolean
  /** The parent chat's title, for the breadcrumb; null when unknown. */
  chatTitle: string | null
  /** The step's agent from the run tree, until the transcript names one. */
  agent: string | null
  /** The step's name as the run tree shows it: the breadcrumb's last part, the
   *  reply box's placeholder and the outgoing parent-note card's sender title.
   *  Falls back to the node id. */
  stepLabel?: string | null
  /** The run's display name, for the parent-note card's KAS meta line. */
  runName?: string | null
  /** The step's model / effort from the run tree, for a step whose session reported none yet. */
  model?: string | null
  effort?: string | null
  /** Controls on this step (Mark done / Mark failed): rows of the composer's ⋯
   *  menu, or of a ⋯ menu alone while no composer is drawn. */
  stepActions?: ReactNode
  /** A failed step control and the controls' confirm, under the composer's box. */
  stepActionsError?: ReactNode
}) {
  const query = useKasStepTranscript(workflowId, nodeId, path)
  const transcript = query.data
  const running = stepRunning || transcript?.status === 'running'
  const agentName = transcript?.agent ?? agent
  // The step's name for the breadcrumb and the reply box; the agent has its
  // place on the label under the box.
  const stepName = stepLabel || nodeId
  // The parent chat's "Collapse all steps" preference: off = chips start open.
  const [collapseAll] = useState(() => loadChatConfig().collapseAllSteps)
  const entries = transcript?.entries
  const replies = useMemo(() => stepReplies(entries ?? []), [entries])
  // Settings > Chat > turn stats, as under a chat reply. The line waits for the
  // step's turn to end, parked for the person's reply included, as a chat
  // reply's line waits for its turn.
  const showTurnStats = useChatSetting('showTurnStats')
  const stats = transcript && showTurnStats && (canReply || !running) ? stepTurnStats(transcript, model) : null
  // The focus helper of the ⋯ menu the marks keep while no composer is drawn.
  const menuLayer = useMenuOpensDialog()

  let body
  if (!nodeId) {
    body = <p className="m-0 text-[12px] text-muted">{i18nT('apps.workflows.kas.select_step')}</p>
  } else if (query.isError && query.error && (apiErrorCode(query.error) === 'step_unknown' || (query.error as { status?: number }).status === 404)) {
    body = (
      <p className="m-0 text-[12px] text-muted" data-testid="kas-step-not-started">
        {i18nT('apps.workflows.kas.step_not_started')}
      </p>
    )
  } else if (query.isError) {
    body = (
      // No hand-off: the run view above may hold a question card's picked answers.
      <ErrorNotice
        title={i18nT('apps.workflows.workflowRunTree.transcript_load_failed')}
        message={query.error instanceof Error ? query.error.message : String(query.error)}
        variant="inline"
      />
    )
  } else if (!transcript) {
    body = <p className="m-0 text-[12px] text-muted">{i18nT('apps.workflows.kas.loading_step')}</p>
  } else {
    const blocks = foldReplies(transcript.entries)
    // The meta line closes the step's latest work: inside a reply, above its
    // timestamp; after a trailing chip or note card; none under the prompt.
    const last = blocks[blocks.length - 1]
    const closing = stats && last && last.kind !== 'prompt' ? last : null
    body = (
      <>
        {transcript.truncated ? (
          <p className="m-0 text-[11px] text-muted italic">{i18nT('apps.workflows.kas.transcript_truncated')}</p>
        ) : null}
        {transcript.entries.length === 0 ? (
          <p className="m-0 text-[12px] text-muted">{i18nT('apps.workflows.kas.no_messages')}</p>
        ) : (
          <div className="flex flex-col gap-2">
            {blocks.map((block, i) => {
              if (block.kind === 'prompt') return <UserPrompt key={block.entry.id} text={block.entry.text} />
              if (block.kind === 'parent')
                return (
                  <ParentMessageCard
                    key={block.entry.id}
                    entry={block.entry}
                    nodeId={nodeId ?? ''}
                    stepLabel={stepName}
                    agent={agentName}
                    runName={runName}
                    chatTitle={chatTitle}
                  />
                )
              if (block.kind === 'reply')
                return (
                  <Reply
                    key={block.reply.id}
                    reply={block.reply}
                    chip={block.chip}
                    ts={block.ts}
                    startOpen={!collapseAll}
                    stats={block === closing ? stats : null}
                  />
                )
              return <WorkChip key={`work-${block.chip.entries[0]?.id ?? i}`} chip={block.chip} startOpen={!collapseAll} />
            })}
            {stats && closing && closing.kind !== 'reply' ? <TurnStatsLine turnStats={stats} /> : null}
          </div>
        )}
      </>
    )
  }

  return (
    // Fills what the run view leaves under the steps tree: the breadcrumb on
    // top, the chat scrolling under it, and the composer at the pane's bottom
    // even when the chat is short.
    <section className="flex-1 min-h-0 flex flex-col gap-2 min-w-0" aria-label={i18nT('apps.workflows.kas.step_chat')} data-testid="kas-step-chat">
      <p className="shrink-0 m-0 text-[11.5px] text-muted truncate" data-testid="kas-step-breadcrumb">
        {i18nT('apps.workflows.kas.from_chat', { chat: chatTitle || i18nT('apps.workflows.kas.this_chat') })}
        {stepName ? (
          <>
            {' › '}
            <span className="text-text font-medium">{stepName}</span>
          </>
        ) : null}
      </p>
      <div className="flex-1 min-h-0 overflow-y-auto flex flex-col gap-2 min-w-0" data-testid="kas-step-scroll">
        {body}
      </div>
      {nodeId && transcript ? (
        <KasStepComposer
          workflowId={workflowId}
          nodeId={nodeId}
          path={path}
          canReply={canReply}
          stepRunning={!!running}
          needsYou={needsYou}
          needsApproval={needsApproval}
          opened={opened}
          step={stepName ?? nodeId}
          run={runName ?? workflowId}
          agent={agentName}
          model={model}
          effort={effort}
          modelFields={transcript}
          replies={replies}
          actions={stepActions}
          actionsError={stepActionsError}
        />
      ) : stepActions ? (
        // The step's transcript is not read (yet), so no composer is drawn:
        // the marks keep a ⋯ menu of their own where the box will be.
        <div className="shrink-0 pt-2 pb-1 border-t border-border">
          <div className="flex justify-end">
            <ComposerMoreMenuShell layer={menuLayer}>{stepActions}</ComposerMoreMenuShell>
          </div>
          {stepActionsError}
        </div>
      ) : null}
    </section>
  )
}
