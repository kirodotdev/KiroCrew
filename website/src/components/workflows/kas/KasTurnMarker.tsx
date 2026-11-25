/**
 * The three chat rows the gateway writes to drive a KAS workflow turn that sends
 * the model no prompt of its own (`kas_workflows/router.py`):
 *
 *   Start workflow `name` in `/path` (launch <token>)      — a dashboard launch
 *   Reconnect workflow runs (reconnect <token>)              — after a restart
 *   [Workflow `name` completed] Kiro Agent's reply follows (observe <token>)
 *
 * They are machinery, not something the person typed, so a launch and a
 * reconnect render as one quiet notice line instead of a user bubble with a
 * token in it. An observe row draws nothing: the router writes the run's end or
 * the step's note as its own row (`KasEventMarkerRow`) before every observe
 * turn, and that row is the line. The shapes are the router's own regexes, so
 * nothing a person types can pass for one unless it carries a 32-hex token too
 * (and even then it only changes how the row looks).
 */
import { useState } from 'react'
import { ChevronDown, PanelRightOpen, Workflow, XCircle } from 'lucide-react'

import type { ChatMessage } from '../../../types'
import MarkdownRenderer from '../../../components/MarkdownRenderer'
import { IconButton } from '../../../components/ui'
import { fmtElapsed } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { useSlotId } from '../../../providers/SlotContext'
import { useAppDispatch } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { noteFirstLine, noteStepStatus } from './kasModel'
import { KasStepGlyph, stepStatusLabel } from './KasRunBits'
import { setKasSelection } from './kasSelection'
import { useKasStepStatus } from './useKasWorkflows'

const LAUNCH_RE = /^Start workflow `([^`\n]*)` in `[^`\n]*` \(launch [0-9a-f]{32}\)\s*$/
const RECONNECT_RE = /^Reconnect workflow runs \(reconnect [0-9a-f]{32}\)\s*$/
const OBSERVE_RE = /^\[Workflow `([^`\n]*)` ([a-z]+)\] .* \(observe [0-9a-f]{32}\)\s*$/

export type KasTurnMarker =
  | { kind: 'launch'; name: string }
  | { kind: 'reconnect' }
  | { kind: 'observe'; name: string; status: string }

export function parseKasTurnMarker(message: Pick<ChatMessage, 'role' | 'content'>): KasTurnMarker | null {
  if (message.role !== 'user' || typeof message.content !== 'string') return null
  const text = message.content
  let m = OBSERVE_RE.exec(text)
  if (m) return { kind: 'observe', name: m[1] || 'workflow', status: m[2] }
  m = LAUNCH_RE.exec(text)
  if (m) return { kind: 'launch', name: m[1] || 'workflow' }
  if (RECONNECT_RE.test(text)) return { kind: 'reconnect' }
  return null
}

/** A marker that draws a line: every kind but an observe turn's. */
export type KasDrawnTurnMarker = Exclude<KasTurnMarker, { kind: 'observe' }>

function markerText(marker: KasDrawnTurnMarker): string {
  return marker.kind === 'launch'
    ? i18nT('apps.workflows.kas.marker_launch', { name: marker.name })
    : i18nT('apps.workflows.kas.marker_reconnect')
}

export function KasTurnMarkerRow({ marker }: { marker: KasDrawnTurnMarker }) {
  return (
    <div
      className="flex items-center gap-2 my-1 text-[12px] text-muted"
      data-testid="kas-turn-marker"
      data-kind={marker.kind}
    >
      <Workflow size={13} className="shrink-0" aria-hidden="true" />
      <span className="truncate min-w-0">{markerText(marker)}</span>
    </div>
  )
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
  /** The run that ended, so the row can open it. */
  workflowId: string | null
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
      workflowId: readStr(e.workflowId),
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

function outcomeText(marker: KasEventOutcome): string {
  const duration = marker.durationSecs != null ? fmtElapsed(marker.durationSecs * 1000, { wholeSeconds: true }) : null
  switch (marker.status) {
    case 'failed':
      return duration
        ? i18nT('apps.workflows.kas.event_failed', { name: marker.name, duration })
        : i18nT('apps.workflows.kas.event_failed_plain', { name: marker.name })
    case 'aborted':
      return duration
        ? i18nT('apps.workflows.kas.event_stopped', { name: marker.name, duration })
        : i18nT('apps.workflows.kas.event_stopped_plain', { name: marker.name })
    case 'completed':
    default:
      return duration
        ? i18nT('apps.workflows.kas.event_completed', { name: marker.name, duration })
        : i18nT('apps.workflows.kas.event_completed_plain', { name: marker.name })
  }
}

function noteText(marker: KasEventNote): string {
  const body =
    marker.step && marker.agent
      ? i18nT('apps.workflows.kas.event_note', { step: marker.step, agent: marker.agent, name: marker.name, message: marker.message })
      : marker.step
        ? i18nT('apps.workflows.kas.event_note_no_agent', { step: marker.step, name: marker.name, message: marker.message })
        : i18nT('apps.workflows.kas.event_note_no_step', { name: marker.name, message: marker.message })
  if (marker.severity === 'warning')
    return i18nT('apps.workflows.kas.event_note_waiting_prefix', { note: body })
  if (marker.severity === 'error')
    return i18nT('apps.workflows.kas.event_note_error_prefix', { note: body })
  return body
}

/** The "Needs you" pill on a step note parked on the person. */
export function KasNeedsYouPill() {
  return (
    <span
      className="shrink-0 rounded-full px-1.5 py-px text-[10.5px] font-semibold normal-case tracking-normal bg-warn/15 text-warn-text"
      data-testid="kas-note-needs-you"
    >
      {i18nT('apps.workflows.kas.state_needs_you')}
    </span>
  )
}

/**
 * A step's non-error note to this chat, on one line: the step's status as the
 * steps tree draws it (a green check once the step completed), the step's
 * name, its agent, the note's first line cut to the row's width, "Needs you"
 * while a waiting note's step is still parked on the person, and a chevron. A
 * click on the line unfolds the whole note under it; the button after the line
 * opens the step in the side panel's run view.
 */
function KasStepNoteRow({ marker }: { marker: KasEventNote }) {
  const dispatch = useAppDispatch()
  const slotId = useSlotId()
  const [expanded, setExpanded] = useState(false)
  const step = marker.step || marker.name
  const { workflowId, nodeId } = marker
  const status = noteStepStatus(useKasStepStatus(slotId, workflowId, nodeId), marker.severity)
  const openStep = workflowId && nodeId
    ? () => {
        setKasSelection(slotId, { workflowId, nodeId })
        dispatch(openActivityToTab('workflows'))
      }
    : null
  const agent = marker.agent && marker.agent !== step ? marker.agent : null
  const line = noteFirstLine(marker.message)
  return (
    <div
      className="my-1 min-w-0 text-[12px] text-muted"
      data-testid="kas-event-marker"
      data-kind="note"
      data-severity={marker.severity}
      data-status={status ?? undefined}
    >
      <div className="flex items-center gap-1 min-w-0">
        <button
          type="button"
          className="flex-1 min-w-0 flex items-center gap-1.5 bg-transparent border-none px-0 py-0.5 rounded text-left text-muted cursor-pointer hover:text-text hover:bg-bg-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
          onClick={() => setExpanded(v => !v)}
          // The row's own text is its name, so a screen reader hears what a
          // sighted reader sees; aria-expanded says whether the note is open.
          aria-expanded={expanded}
          data-testid="kas-note-toggle"
        >
          {status ? (
            <>
              <KasStepGlyph status={status} />
              <span className="sr-only">{stepStatusLabel(status)}</span>
            </>
          ) : (
            <Workflow size={13} className="shrink-0" aria-hidden="true" />
          )}
          <span className="shrink-0 max-w-[45%] truncate font-medium text-text" data-testid="kas-note-step">{step}</span>
          {agent ? (
            <span className="shrink-0 max-w-[30%] truncate" data-testid="kas-note-meta">
              <span aria-hidden="true">· </span>
              {agent}
            </span>
          ) : null}
          {line ? (
            <span className="flex-1 min-w-0 truncate" data-testid="kas-note-body">
              <span aria-hidden="true">· </span>
              {line}
            </span>
          ) : (
            <span className="flex-1" aria-hidden="true" />
          )}
          {/* Only while the step is still parked: a note whose step moved on reads done, not waiting. */}
          {marker.severity === 'warning' && status === 'paused' ? <KasNeedsYouPill /> : null}
          <ChevronDown
            size={13}
            className={`shrink-0 transition-transform ${expanded ? 'rotate-180' : ''}`}
            aria-hidden="true"
          />
        </button>
        {openStep ? (
          <IconButton
            aria-label={i18nT('apps.workflows.kas.open_step_in_panel', { step })}
            className="shrink-0 text-muted hover:text-text"
            onClick={openStep}
            data-testid="kas-note-open"
          >
            <PanelRightOpen size={13} aria-hidden="true" />
          </IconButton>
        ) : null}
      </div>
      {expanded ? (
        <div className="ml-5 mt-0.5 mb-1 text-[12.5px] text-text min-w-0 break-words" data-testid="kas-note-full">
          <MarkdownRenderer content={marker.message} />
        </div>
      ) : null}
    </div>
  )
}

/**
 * A run's end in its chat, on one line: the run's end status as the steps tree
 * draws it (a green check once it completed, a red cross once it failed, the
 * stopped glyph once stopped), then the outcome sentence. The row opens the run
 * in the side panel, on its last step.
 */
function KasOutcomeRow({ marker }: { marker: KasEventOutcome }) {
  const dispatch = useAppDispatch()
  const slotId = useSlotId()
  const { workflowId } = marker
  const status = marker.status === 'completed' || marker.status === 'failed' ? marker.status : 'aborted'
  const parts = (
    <>
      <KasStepGlyph status={status} />
      <span className="min-w-0 truncate">{outcomeText(marker)}</span>
    </>
  )
  const rowClass = `my-1 w-full flex items-center gap-1.5 min-w-0 text-[12px] text-left ${marker.status === 'failed' ? 'text-warn' : 'text-muted'}`
  if (!workflowId) {
    return (
      <div className={rowClass} data-testid="kas-event-marker" data-kind="outcome" data-status={marker.status}>
        {parts}
      </div>
    )
  }
  const open = () => {
    setKasSelection(slotId, { workflowId })
    dispatch(openActivityToTab('workflows'))
  }
  return (
    <button
      type="button"
      className={`${rowClass} bg-transparent border-none px-0 py-0.5 rounded cursor-pointer hover:text-text hover:bg-bg-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent`}
      onClick={open}
      title={i18nT('apps.workflows.kas.open_run_in_panel', { name: marker.name })}
      data-testid="kas-event-marker"
      data-kind="outcome"
      data-status={marker.status}
    >
      {parts}
    </button>
  )
}

export function KasEventMarkerRow({ marker }: { marker: KasEventMarker }) {
  if (marker.type === 'outcome') return <KasOutcomeRow marker={marker} />
  // A step's note to the parent chat is one quiet line that opens the step, with
  // a "Needs you" pill when the step is parked on the person (severity
  // `warning`). An ERROR-severity note keeps its red line, so its failure cue is
  // not lost; the run-end outcome lines above are untouched.
  if (marker.severity !== 'error') return <KasStepNoteRow marker={marker} />
  return (
    <div
      className="flex items-start gap-2 my-1 text-[12px] text-danger"
      data-testid="kas-event-marker"
      data-kind="note"
      data-severity={marker.severity}
    >
      <XCircle size={13} className="shrink-0 mt-px" aria-hidden="true" />
      <span className="min-w-0 break-words">{noteText(marker)}</span>
    </div>
  )
}
