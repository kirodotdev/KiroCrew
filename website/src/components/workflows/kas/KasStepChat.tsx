/**
 * One workflow step's own chat session, as the Kiro IDE shows it in the run
 * view: the step's prompt, the assistant's replies, and — folded PER REPLY —
 * the reasoning and tool rows that led to each. Every plain reply is preceded
 * by a right-aligned "Thought (N) + Tools (M)" chip holding that work, carries
 * a timestamp beneath it, and a `send_message` note to the parent chat draws
 * its own card. A composer styled like the main chat sits pinned at the bottom,
 * enabled while the step waits for a reply and otherwise disabled with a reason.
 *
 * Read from `GET /api/workflows/kas/runs/{id}/steps/{node}/transcript`, again
 * each time the gateway reports the step's transcript changed
 * (`useKasStepTranscript`).
 */
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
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
  Send,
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
import { Btn, SendBtn } from '../../../components/ui'
import { loadChatConfig } from '../../../pages/chat/ChatSettings'
import { fmtCredits, fmtElapsed, fmtTimeNumeric } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { activeElementIsEditable } from '../../../utils/editableTarget'
import { isTouchDevice } from '../../../utils/isTouchDevice'
import { clearSentKasDraft, useKasDraft } from './kasDrafts'
import { foldReplies, parseParentMessage, spanMs, type StepChip } from './kasModel'
import { SessionMessageCard } from '../../../pages/chat/SessionMessageCard'
import { stepStatusLabel, useNow } from './KasRunBits'
import { useKasReplyToStep, useKasStepTranscript } from './useKasWorkflows'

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
      <SessionMessageCard sender={{ key: nodeId, title: stepLabel || agent || nodeId }} recipient={{ key: '', title: parent }} body={text} />
      {meta.length ? (
        <p className="m-0 text-[11px] text-muted truncate" data-testid="kas-step-parent-meta">
          {meta.join(' · ')}
        </p>
      ) : null}
    </div>
  )
}

/** A reply, with its preceding chip and a timestamp beneath it. */
function Reply({ reply, chip, ts, startOpen }: { reply: Extract<KasStepEntry, { kind: 'assistant' }>; chip: StepChip | null; ts: string | null; startOpen: boolean }) {
  return (
    <>
      {chip ? <WorkChip chip={chip} startOpen={startOpen} /> : null}
      <div className="text-[13px] text-text min-w-0" data-testid="kas-step-assistant">
        <MarkdownRenderer content={reply.text} />
      </div>
      {ts ? (
        <p className="m-0 text-[10.5px] text-muted tabular-nums" data-testid="kas-step-ts">
          {fmtTimeNumeric(ts)}
        </p>
      ) : null}
    </>
  )
}

/** The step ends the last line names as the steps tree does; any other reads "Done". */
const UNSUCCESSFUL_ENDS: ReadonlySet<string> = new Set(['failed', 'aborted', 'skipped'])

function Footer({
  transcript,
  running,
  waiting,
  needsYou,
  needsApproval,
  endedAs,
}: {
  transcript: KasStepTranscript
  running: boolean
  waiting: boolean
  needsYou: boolean
  needsApproval: boolean
  /** The step's end when it is not a success, in the steps tree's own word. */
  endedAs: string | null
}) {
  const now = useNow(running)
  const parts: string[] = []
  if (transcript.credits != null) parts.push(i18nT('apps.workflows.kas.credits', { credits: fmtCredits(transcript.credits) }))
  const elapsed = spanMs(transcript.startedAt, running ? null : transcript.updatedAt, now)
  if (elapsed != null) parts.push(fmtElapsed(elapsed, { wholeSeconds: true }))
  // A step parked for the person's reply is neither in progress nor done: it
  // needs them, or it is only paused. One whose request waits says so, as its row does.
  parts.push(
    needsApproval
      ? i18nT('apps.workflows.kas.needs_approval')
      : needsYou
        ? i18nT('apps.workflows.kas.state_needs_you')
        : waiting
          ? i18nT('apps.workflows.kas.state_paused')
          : running
            ? i18nT('apps.workflows.kas.in_progress')
            : endedAs ?? i18nT('apps.workflows.kas.done'),
  )
  return (
    <p className="m-0 pt-2 border-t border-border text-[11px] text-muted tabular-nums" data-testid="kas-step-footer">
      {parts.join(' · ')}
    </p>
  )
}

/**
 * The composer under the transcript, styled like the main chat composer and
 * pinned to the bottom of the scrolling pane. It is enabled only while the step
 * waits for the person's next message: Kiro Agent has no way to steer a step
 * that is not parked (a `session/prompt` on a running step would land as an
 * unrelated chat turn), so otherwise it is disabled with a one-line reason.
 * Mark done / Mark failed sit in their own row under it, so the composer's row
 * holds one button, Send.
 */
function StepComposer({
  workflowId,
  nodeId,
  path,
  canReply,
  stepRunning,
  needsYou,
  needsApproval,
  onDraft,
  opened,
  stepLabel,
  agent,
  model,
  effort,
  actions,
}: {
  workflowId: string
  nodeId: string
  path: string | null
  canReply: boolean
  stepRunning: boolean
  needsYou: boolean
  needsApproval: boolean
  onDraft?: () => void
  opened: boolean
  stepLabel: string | null
  agent: string | null
  model: string | null
  effort: string | null
  actions?: ReactNode
}) {
  const draftKey = `reply:${workflowId}:${path ?? nodeId}`
  const [kept, keep] = useKasDraft<string>(draftKey)
  const draft = kept ?? ''
  // Its own id per mounted composer, so a second copy's label never names this box.
  const inputId = useId()
  const reply = useKasReplyToStep(workflowId, nodeId, path)
  const trimmed = draft.trim()
  const disabled = !canReply || reply.isPending || trimmed.length === 0
  const box = useRef<HTMLTextAreaElement>(null)
  // A reader who opened a waiting step ("Reply", or its row) lands in the box. The view
  // that moved here by itself, a caret already in another field and a phone keep theirs.
  useEffect(() => {
    if (opened && canReply && !isTouchDevice() && !activeElementIsEditable()) box.current?.focus()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, as the box opens
  }, [])
  const modelLine = [model, effort].filter(Boolean).join(' · ')
  const to = stepLabel ?? agent

  const send = () => {
    if (disabled) return
    // The promise, not the call's own callback: that one is dropped once the box is gone,
    // and a reply that was sent would be there again. A box opened again meanwhile takes
    // edits, so only the text held at the press is cleared.
    reply.mutateAsync(trimmed).then(() => clearSentKasDraft(draftKey, draft), () => {})
  }
  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
      e.preventDefault()
      send()
    }
  }
  const error = reply.isError ? (reply.error instanceof Error ? reply.error.message : String(reply.error)) : null

  return (
    <form
      className="sticky bottom-0 z-[1] bg-bg pt-2"
      data-testid="kas-step-reply"
      data-can-reply={canReply ? 'true' : 'false'}
      onSubmit={e => {
        e.preventDefault()
        send()
      }}
    >
      <div className="rounded-lg border border-border bg-bg focus-within:border-accent">
        <label htmlFor={inputId} className="sr-only">
          {i18nT('apps.workflows.kas.reply_label')}
        </label>
        <textarea
          ref={box}
          id={inputId}
          className="w-full min-h-[2.75rem] resize-y rounded-t-lg bg-transparent text-text text-[12.5px] px-2.5 py-2 border-none focus-visible:outline-none disabled:opacity-60"
          value={draft}
          onChange={e => {
            if (!draft && e.target.value) onDraft?.()
            keep(e.target.value || null)
          }}
          onKeyDown={onKeyDown}
          disabled={!canReply || reply.isPending}
          placeholder={to ? i18nT('apps.workflows.kas.composer_placeholder_agent', { agent: to }) : i18nT('apps.workflows.kas.composer_placeholder')}
          aria-label={i18nT('apps.workflows.kas.reply_label')}
        />
        <div className="flex items-center gap-2 px-2 py-1.5 border-t border-border" data-testid="kas-step-reply-actions">
          {/* The chips take what Send leaves: on a narrow pane they wrap onto
              a second line and truncate, and Send keeps its width. */}
          <span className="min-w-0 flex-1 flex flex-wrap items-center gap-1" data-testid="kas-composer-chips">
            {/* Parallel steps can share an agent: the step's own name tells which one this box answers. */}
            {stepLabel ? (
              <span className="min-w-0 max-w-full truncate text-[11.5px] font-medium text-text" data-testid="kas-composer-step">
                {stepLabel}
              </span>
            ) : null}
            {agent ? (
              <span className="min-w-0 max-w-full truncate rounded px-1.5 py-px text-[10.5px] font-mono bg-bg-hover text-muted border border-border" data-testid="kas-composer-agent">
                {agent}
              </span>
            ) : null}
            {modelLine ? (
              <span className="min-w-0 max-w-full truncate rounded px-1.5 py-px text-[10.5px] text-muted tabular-nums bg-bg-hover border border-border" data-testid="kas-composer-model">
                {modelLine}
              </span>
            ) : null}
          </span>
          <span className="ml-auto flex items-center gap-2 shrink-0">
            <SendBtn
              type="submit"
              className="inline-flex items-center gap-1.5 rounded min-h-0 px-2.5 py-1 text-[12px] font-normal hover:shadow-none after:hidden transition-none disabled:bg-accent disabled:text-accent-fg disabled:opacity-50 disabled:cursor-default"
              disabled={disabled}
              aria-busy={reply.isPending || undefined}
            >
              <Send size={12} aria-hidden="true" />
              {i18nT('apps.workflows.kas.reply_send')}
            </SendBtn>
          </span>
        </div>
      </div>
      {actions ? (
        <div className="mt-1.5 flex justify-end" data-testid="kas-step-decision-row">
          {actions}
        </div>
      ) : null}
      {error ? (
        // No hand-off: the reply draft in the box above is kept for another try.
        <ErrorNotice
          title={i18nT('pages.chatSidebar.needsMeCard.send_failed')}
          message={error}
          variant="inline"
          className="mt-1"
          testId="kas-step-reply-error"
        />
      ) : !canReply ? (
        <p className="m-0 mt-1 text-[11px] text-muted" data-testid="kas-step-reply-hint">
          {needsApproval
            ? i18nT('apps.workflows.kas.composer_request_hint')
            : needsYou
              ? i18nT('apps.workflows.kas.composer_question_hint')
              : stepRunning
                ? i18nT('apps.workflows.kas.composer_running_hint')
                : i18nT('apps.workflows.kas.composer_idle_hint')}
        </p>
      ) : null}
    </form>
  )
}

export function KasStepChat({
  workflowId,
  nodeId,
  path = null,
  stepRunning,
  stepStatus = null,
  canReply = false,
  needsYou = false,
  needsApproval = false,
  onDraft,
  opened = false,
  chatTitle,
  agent,
  stepLabel = null,
  runName = null,
  model = null,
  effort = null,
  stepActions = null,
}: {
  workflowId: string
  nodeId: string | null
  /** The step instance's runtime path; passed to the transcript fetch and reply. */
  path?: string | null
  /** The step is running per the run's tree: the composer says so. */
  stepRunning: boolean
  /** The step's status in the run's tree: the last line names an end that is not a success. */
  stepStatus?: string | null
  /** The step is parked for the person's next message: enable the composer. */
  canReply?: boolean
  /** The step waits on the person (`stepNeedsYou`), not only paused: the last
   *  line says "Needs you" instead of "Paused". */
  needsYou?: boolean
  /** A request of the step waits for an answer, given on its own card. */
  needsApproval?: boolean
  /** The person began a reply. */
  onDraft?: () => void
  /** The person chose this step; false when the run's view picked it. */
  opened?: boolean
  /** The parent chat's title, for the breadcrumb; null when unknown. */
  chatTitle: string | null
  /** The step's agent from the run tree, until the transcript names one. */
  agent: string | null
  /** The step's own label from the run tree; the outgoing parent-note card's
   *  sender title. Falls back to the agent, then the node id. */
  stepLabel?: string | null
  /** The run's display name, for the parent-note card's KAS meta line. */
  runName?: string | null
  /** The step's model / effort from the run tree, for the composer's read-only chip. */
  model?: string | null
  effort?: string | null
  /** Controls on this step (Mark done / Mark failed); drawn in their own row under the composer. */
  stepActions?: ReactNode
}) {
  const query = useKasStepTranscript(workflowId, nodeId, path)
  const transcript = query.data
  const running = stepRunning || transcript?.status === 'running'
  const agentName = transcript?.agent ?? agent
  // The parent chat's "Collapse all steps" preference: off = chips start open.
  const [collapseAll] = useState(() => loadChatConfig().collapseAllSteps)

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
    body = (
      <>
        {transcript.truncated ? (
          <p className="m-0 text-[11px] text-muted italic">{i18nT('apps.workflows.kas.transcript_truncated')}</p>
        ) : null}
        {transcript.entries.length === 0 ? (
          <p className="m-0 text-[12px] text-muted">{i18nT('apps.workflows.kas.no_messages')}</p>
        ) : (
          <div className="flex flex-col gap-2">
            {foldReplies(transcript.entries).map((block, i) => {
              if (block.kind === 'prompt') return <UserPrompt key={block.entry.id} text={block.entry.text} />
              if (block.kind === 'parent')
                return (
                  <ParentMessageCard
                    key={block.entry.id}
                    entry={block.entry}
                    nodeId={nodeId ?? ''}
                    stepLabel={stepLabel}
                    agent={agentName}
                    runName={runName}
                    chatTitle={chatTitle}
                  />
                )
              if (block.kind === 'reply')
                return <Reply key={block.reply.id} reply={block.reply} chip={block.chip} ts={block.ts} startOpen={!collapseAll} />
              return <WorkChip key={`work-${block.chip.entries[0]?.id ?? i}`} chip={block.chip} startOpen={!collapseAll} />
            })}
          </div>
        )}
      </>
    )
  }

  return (
    <section className="flex flex-col gap-2 min-w-0" aria-label={i18nT('apps.workflows.kas.step_chat')} data-testid="kas-step-chat">
      <p className="m-0 text-[11.5px] text-muted truncate" data-testid="kas-step-breadcrumb">
        {i18nT('apps.workflows.kas.from_chat', { chat: chatTitle || i18nT('apps.workflows.kas.this_chat') })}
        {stepLabel ?? agentName ? (
          <>
            {' › '}
            <span className="text-text font-medium">{stepLabel ?? agentName}</span>
          </>
        ) : null}
      </p>
      {body}
      {nodeId && transcript ? (
        <>
          <StepComposer
            workflowId={workflowId}
            nodeId={nodeId}
            path={path}
            canReply={canReply}
            stepRunning={!!running}
            needsYou={needsYou}
            needsApproval={needsApproval}
            onDraft={onDraft}
            opened={opened}
            stepLabel={stepLabel}
            agent={agentName}
            model={transcript.model ?? model}
            effort={transcript.model ? transcript.effort ?? null : effort}
            actions={stepActions}
          />
          {/* The existing credits · elapsed · state line sits UNDER the composer. */}
          <Footer transcript={transcript} running={running && !canReply} waiting={canReply} needsYou={needsYou} needsApproval={needsApproval} endedAs={stepStatus && UNSUCCESSFUL_ENDS.has(stepStatus) ? stepStatusLabel(stepStatus) : null} />
        </>
      ) : stepActions ? (
        <div className="sticky bottom-0 z-[1] bg-bg flex justify-end pt-2 pb-1 border-t border-border">{stepActions}</div>
      ) : null}
    </section>
  )
}
