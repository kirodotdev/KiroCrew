/**
 * Kiro Workflows as the chat page imports it: the tests the transcript runs on
 * every row, and the parts it draws, each loaded the first time it draws so the
 * dashboard's first load carries none of them. The composer's approvals, the
 * runs tab and a workflow tool line draw only while the gateway reports Kiro
 * Workflows on, the dock also while it holds an unfinished run with the switch
 * off, and a run card also on a Kiro Agent backend with the switch off, so their
 * code is fetched only then; a marker row loads when the transcript holds one.
 * While its code loads a part shows what it shows while its reads are in flight,
 * or the panel's skeleton in the runs tab of a chat with runs; a part whose code
 * fails to load shows the lazy part notice, with Try Again, under what the host
 * still draws there.
 */
import type { ComponentProps, ReactNode } from 'react'

import type { ChatMessage } from '../../../types'
import { isToolCallRow, stripToolCallLead } from '../../../lib/toolRowContract'
import { i18nT } from '../../../i18n/t'
import { lazyRetry } from '../../lazyRetry'
import { ContentSkeleton } from '../../ui'
import { KasEngineGate } from './KasEngineGate'
import { servedByMcp } from './kasModel'
import { useKasSelection } from './kasSelection'
import { useKasChatHasRuns, useKasChatRuns, useKasLiveRuns, useKasWorkflowsEnabled, useKasWorkflowsSetting } from './useKasWorkflows'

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

const LAUNCH_RE = /^Start workflow `([^`\n]*)` in `[^`\n]*` \(launch [0-9a-f]{32}\)\s*$/
const RECONNECT_RE = /^Reconnect workflow runs \(reconnect [0-9a-f]{32}\)\s*$/
const OBSERVE_RE = /^\[Workflow `([^`\n]*)` ([a-z]+)\] .* \(observe [0-9a-f]{32}\)\s*$/

export type KasTurnMarker =
  | { kind: 'launch'; name: string }
  | { kind: 'reconnect' }
  | { kind: 'observe'; name: string; status: string }

/** Whether the gateway wrote this `user` row, rather than a person who typed or
 *  pasted the same text. The gateway marks the row of every marker it sends
 *  (`meta.kas_marker`, `KAS_MARKER_META_KEY` in `chat_utils_injected_rows.py`),
 *  and no client can: `/api/chat` drops the key. A stored marker row with no such
 *  key is told by the marks its turn left on it instead: `drains_alone` when it
 *  waited in the queue, else `personAuthorityWithheld`, which a person's own send
 *  in the dashboard never gets. A row that says it holds a person's words
 *  (`human`), came through a channel, or is a queued message a restart handed back
 *  is not one. */
function writtenByGateway(meta: ChatMessage['meta']): boolean {
  if (!meta || meta.human === true) return false
  if (meta.kas_marker === true || meta.drains_alone === true) return true
  return meta.personAuthorityWithheld === true && meta.channelOrigin !== true && meta.turnProvenanceRestored !== true
}

export function parseKasTurnMarker(message: Pick<ChatMessage, 'role' | 'content' | 'meta'>): KasTurnMarker | null {
  if (message.role !== 'user' || typeof message.content !== 'string' || !writtenByGateway(message.meta)) return null
  const text = message.content
  let m = OBSERVE_RE.exec(text)
  if (m) return { kind: 'observe', name: m[1] || 'workflow', status: m[2] }
  m = LAUNCH_RE.exec(text)
  if (m) return { kind: 'launch', name: m[1] || 'workflow' }
  if (RECONNECT_RE.test(text)) return { kind: 'reconnect' }
  return null
}

// ── Event marker rows (gap 10): the gateway appends ONE transcript row for a
//    run end or a step note, as role 'notice' carrying meta.kas_event, and
//    this renders it localized from the structured fields. ──

type KasEventSeverity = 'info' | 'success' | 'warning' | 'error'

export interface KasEventOutcome {
  type: 'outcome'
  name: string
  status: 'completed' | 'failed' | 'aborted' | string
  durationSecs: number | null
}

export interface KasEventNote {
  type: 'note'
  name: string
  severity: KasEventSeverity
  message: string
  step: string | null
  agent: string | null
  /** The run and step the note came from, so its title can open that step. */
  workflowId?: string | null
  nodeId?: string | null
}

export type KasEventMarker = KasEventOutcome | KasEventNote

function readStr(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null
}

/** Parse a `meta.kas_event` run-end / step-note marker, or null (gap 10). */
export function parseKasEventMarker(message: Pick<ChatMessage, 'meta'>): KasEventMarker | null {
  const event = message.meta?.kas_event
  if (!event || typeof event !== 'object') return null
  const e = event as Record<string, unknown>
  const name = readStr(e.name) ?? readStr(e.workflowId) ?? 'workflow'
  if (e.type === 'outcome') {
    return {
      type: 'outcome',
      name,
      status: readStr(e.status) ?? 'completed',
      durationSecs: typeof e.durationSecs === 'number' && Number.isFinite(e.durationSecs) ? e.durationSecs : null,
    }
  }
  if (e.type === 'note') {
    const sev = e.severity
    return {
      type: 'note',
      name,
      severity: sev === 'success' || sev === 'warning' || sev === 'error' ? sev : 'info',
      message: readStr(e.message) ?? '',
      step: readStr(e.step),
      agent: readStr(e.agent),
      workflowId: readStr(e.workflowId),
      nodeId: readStr(e.nodeId),
    }
  }
  return null
}

export type KasWorkflowToolKind = 'validate' | 'inspect' | 'update' | 'save' | 'report'

/** Title/name tokens KAS uses for each workflow tool, matched case-insensitively
 *  with either spaces or underscores. Ordered: the first hit wins. */
const KIND_TOKENS: { kind: KasWorkflowToolKind; tokens: RegExp }[] = [
  { kind: 'validate', tokens: /validate[ _]workflow/i },
  { kind: 'save', tokens: /save[ _]workflow(_definition| definition)?/i },
  { kind: 'update', tokens: /(update|revise)[ _]workflow( plan)?/i },
  { kind: 'inspect', tokens: /(inspect|check)[ _]workflow/i },
  { kind: 'report', tokens: /report[ _]to[ _]workflow|workflow[ _]send[ _-]?message/i },
]

/** Which KAS workflow tool this tool row is, or null (not one, or run_workflow).
 *
 *  A row the gateway stamped with a trusted `meta.mcp_server` was served by an
 *  MCP server (e.g. a GitHub connection's `run_workflow` / "Check workflow
 *  status"), never by Kiro Agent's own workflow engine, so its title is not
 *  read at all: that is what keeps a lookalike name from drawing this line. */
export function kasWorkflowToolKind(message: ChatMessage): KasWorkflowToolKind | null {
  if (message.role !== 'tool') return null
  if (servedByMcp(message)) return null
  const title = typeof message.content === 'string' ? message.content : ''
  for (const { kind, tokens } of KIND_TOKENS) {
    if (tokens.test(title)) return kind
  }
  return null
}

const title = () => i18nT('apps.workflows.kas.runs_read_failed')
// In the transcript and the side panel: one block in the part's place, with
// the hand-off, as the transcript's answers card shows it.
const inPlace = { layout: 'block', title } as const
// No hand-off: the chat composer's unsent draft is right beside these.
const nearComposer = { layout: 'inline', title, askAgent: false } as const

const Dock = lazyRetry(async () => ({ default: (await import('./KasChatDock')).KasChatDock }), { ...nearComposer, scope: 'kas-chat-dock' })
const Approvals = lazyRetry(async () => ({ default: (await import('../../chat-input/KasComposerApprovals')).KasComposerApprovals }), {
  ...nearComposer,
  scope: 'kas-composer-approvals',
})
const Runs = lazyRetry(async () => ({ default: (await import('./KasChatRuns')).KasChatRuns }), { ...inPlace, scope: 'kas-chat-runs' })
const RunCard = lazyRetry(async () => ({ default: (await import('./KasInlineRunCard')).KasInlineRunCard }), { ...inPlace, scope: 'kas-run-card' })
const ToolLine = lazyRetry(async () => ({ default: (await import('./KasWorkflowToolLine')).KasWorkflowToolLine }), {
  ...inPlace,
  scope: 'kas-workflow-tool-line',
})

/** A workflow turn's marker row (`KasTurnMarker.tsx`). */
export const KasTurnMarkerRow = lazyRetry(async () => ({ default: (await import('./KasTurnMarker')).KasTurnMarkerRow }), {
  ...inPlace,
  scope: 'kas-turn-marker',
})
/** A run end or step note row (`KasTurnMarker.tsx`). */
export const KasEventMarkerRow = lazyRetry(async () => ({ default: (await import('./KasTurnMarker')).KasEventMarkerRow }), {
  ...inPlace,
  scope: 'kas-event-marker',
})

/** The dock above `slotKey`'s composer (`KasChatDock.tsx`), also with the switch
 *  off while a run started before that goes on, so its Stop stays in reach. */
export function KasChatDock({ slotKey }: { slotKey: string | null | undefined }) {
  const { shown } = useKasLiveRuns()
  return slotKey && shown ? <Dock slotKey={slotKey} /> : null
}

/** The chat's held approvals in its composer (`KasComposerApprovals.tsx`). */
export function KasComposerApprovals({ slotId }: { slotId: string | null }) {
  return slotId ? <KasEngineGate><Approvals slotId={slotId} /></KasEngineGate> : null
}

/** The side panel's Kiro Workflows runs above the Crew runs `children` draws (`KasChatRuns.tsx`). */
export function KasChatRuns({ slotKey, children }: { slotKey: string; children: (hasKasRuns: boolean) => ReactNode }) {
  const hasRuns = useKasChatHasRuns(slotKey)
  const { enabled } = useKasWorkflowsEnabled()
  // The page's cached run listing, the only source of earlier gateway lives' runs.
  const listed = useKasChatRuns(slotKey, enabled)
  const [selection] = useKasSelection(slotKey)
  // A chat with runs to show loads under the panel's skeleton, never under an
  // empty state or a list that the loaded runs would replace.
  const loading = hasRuns || selection || (listed.data?.runs ?? []).length > 0 ? <ContentSkeleton rows={6} /> : children(false)
  return (
    <KasEngineGate fallback={children(false)}>
      <Runs slotKey={slotKey} loading={loading} keepOnFailure={children(true)}>{children}</Runs>
    </KasEngineGate>
  )
}

/** A `run_workflow` row's card, or `fallback`, its generic tool line (`KasInlineRunCard.tsx`). */
export function KasInlineRunCard({ workflowId, fallback }: { workflowId: string; fallback: ReactNode }) {
  const { enabled, loading } = useKasWorkflowsEnabled()
  const { kasBackend } = useKasWorkflowsSetting()
  if (loading || !(enabled || kasBackend)) return <>{fallback}</>
  return <RunCard workflowId={workflowId} fallback={fallback} loading={fallback} keepOnFailure={fallback} />
}

/** A workflow tool's line, the generic `fallback` line until it loads
 *  (`KasWorkflowToolLine.tsx`) and while Kiro Workflows is off, when its Open run
 *  would lead to a tab that shows no run. */
export function KasWorkflowToolLine(props: ComponentProps<typeof ToolLine>) {
  const { enabled } = useKasWorkflowsEnabled()
  if (!enabled) return <>{props.fallback}</>
  return <ToolLine {...props} loading={props.fallback} keepOnFailure={props.fallback} />
}
