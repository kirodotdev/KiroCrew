/**
 * The three chat rows the gateway writes to drive a KAS workflow turn that sends
 * the model no prompt of its own (`kas_workflows/router.py`):
 *
 *   Start workflow `name` in `/path` (launch <token>)      — a dashboard launch
 *   Reconnect workflow runs (reconnect <token>)              — after a restart
 *   [Workflow `name` completed] Kiro Agent's reply follows (observe <token>)
 *
 * They are machinery, not something the person typed, so they render as one
 * quiet notice line instead of a user bubble with a token in it. The shapes are
 * the router's own regexes, and the row must also carry a mark the gateway wrote
 * (`parseKasTurnMarker`): a message in which a person pastes such a line stays
 * their bubble.
 */
import { Workflow, XCircle } from 'lucide-react'

import ErrorNotice from '../../../components/ErrorNotice'
import { fmtElapsed } from '../../../i18n/format'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { useIsPaneScoped, useSlotId } from '../../../providers/SlotContext'
import { useAppDispatch } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { noteFirstLine, noteStepStatus } from './kasModel'
import { KasStepGlyph, stepStatusLabel } from './KasRunBits'
import { setKasSelection } from './kasSelection'
import { useKasStepStatus, useKasWorkflowsEnabled } from './useKasWorkflows'
import type { KasEventMarker, KasEventNote, KasEventOutcome, KasTurnMarker } from './kasChatParts'

function markerText(marker: KasTurnMarker): string {
  switch (marker.kind) {
    case 'launch':
      return i18nT('apps.workflows.kas.marker_launch', { name: marker.name })
    case 'reconnect':
      return i18nT('apps.workflows.kas.marker_reconnect')
    case 'observe':
      if (marker.status === 'completed') return i18nT('apps.workflows.kas.marker_completed', { name: marker.name })
      if (marker.status === 'failed') return i18nT('apps.workflows.kas.marker_failed', { name: marker.name })
      if (marker.status === 'aborted') return i18nT('apps.workflows.kas.marker_stopped', { name: marker.name })
      // A step's note to this chat that woke it (the run goes on).
      if (marker.status === 'update') return i18nT('apps.workflows.kas.marker_update', { name: marker.name })
      if (marker.status === 'waiting') return i18nT('apps.workflows.kas.marker_waiting', { name: marker.name })
      if (marker.status === 'error') return i18nT('apps.workflows.kas.marker_step_error', { name: marker.name })
      return i18nT('apps.workflows.kas.marker_ended', { name: marker.name })
  }
}

export function KasTurnMarkerRow({ marker }: { marker: KasTurnMarker }) {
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

/** A note's step, agent, run and message as one line. */
function noteBody(marker: KasEventNote): string {
  return marker.step && marker.agent
    ? i18nT('apps.workflows.kas.event_note', { step: marker.step, agent: marker.agent, name: marker.name, message: marker.message })
    : marker.step
      ? i18nT('apps.workflows.kas.event_note_no_agent', { step: marker.step, name: marker.name, message: marker.message })
      : i18nT('apps.workflows.kas.event_note_no_step', { name: marker.name, message: marker.message })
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
 * name, which opens the step in the run view, its agent, the note's first line
 * cut to the row's width, and "Needs you" while a waiting note's step is still
 * parked on the person. The whole note is the row's tooltip. The row opens
 * nothing in a pane, where the side panel shows the main chat's workflows, nor
 * with Kiro Workflows off, when that tab shows no run.
 */
function KasStepNoteRow({ marker }: { marker: KasEventNote }) {
  const dispatch = useAppDispatch()
  const slotId = useSlotId()
  const paneScoped = useIsPaneScoped()
  const { enabled } = useKasWorkflowsEnabled()
  const step = marker.step || marker.name
  const { workflowId, nodeId } = marker
  const status = noteStepStatus(useKasStepStatus(slotId, workflowId, nodeId), marker.severity)
  const openStep = workflowId && nodeId && enabled && !paneScoped
    ? () => {
        setKasSelection(slotId, { workflowId, nodeId })
        dispatch(openActivityToTab('workflows'))
      }
    : null
  const agent = marker.agent && marker.agent !== step ? marker.agent : null
  const line = noteFirstLine(marker.message)
  const parts = (
    <>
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
      ) : null}
      {/* Only while the step is still parked: a note whose step moved on reads done, not waiting. */}
      {marker.severity === 'warning' && status === 'paused' ? <KasNeedsYouPill /> : null}
    </>
  )
  const rowClass = 'my-1 w-full flex items-center gap-1.5 min-w-0 text-[12px] text-muted text-left'
  return openStep ? (
    <Btn
      type="button"
      className={`${rowClass} px-0 py-0.5 border-0 rounded hover:text-text hover:bg-bg-hover transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent`}
      onClick={openStep}
      // The row's own text is its name, so a screen reader hears what a sighted
      // reader sees; the tooltip holds the whole note.
      title={marker.message}
      data-testid="kas-event-marker"
      data-kind="note"
      data-severity={marker.severity}
      data-status={status ?? undefined}
    >
      {parts}
    </Btn>
  ) : (
    <div
      className={rowClass}
      title={marker.message}
      data-testid="kas-event-marker"
      data-kind="note"
      data-severity={marker.severity}
      data-status={status ?? undefined}
    >
      {parts}
    </div>
  )
}

export function KasEventMarkerRow({ marker }: { marker: KasEventMarker }) {
  if (marker.type === 'outcome') {
    const failed = marker.status === 'failed'
    return (
      <div
        className={`flex items-start gap-2 my-1 text-[12px] ${failed ? 'text-warn' : 'text-muted'}`}
        data-testid="kas-event-marker"
        data-kind="outcome"
        data-status={marker.status}
      >
        {failed ? (
          <XCircle size={13} className="shrink-0 mt-px text-danger" aria-hidden="true" />
        ) : (
          <Workflow size={13} className="shrink-0 mt-px" aria-hidden="true" />
        )}
        <span className="min-w-0">{outcomeText(marker)}</span>
      </div>
    )
  }
  // A step's note to the parent chat is one quiet line that opens the step, with
  // a "Needs you" pill when the step is parked on the person (severity
  // `warning`). An ERROR-severity note is the error notice, titled with the
  // step's failure; the run-end outcome lines above are untouched.
  if (marker.severity !== 'error') return <KasStepNoteRow marker={marker} />
  return (
    <div className="my-1 min-w-0" data-testid="kas-event-marker" data-kind="note" data-severity={marker.severity}>
      {/* Hand-off on: the transcript holds no draft, and the composer beneath
          persists its own per chat. */}
      <ErrorNotice
        title={i18nT('apps.workflows.kas.marker_step_error', { name: marker.name })}
        message={noteBody(marker)}
        variant="inline"
        askAgent
      />
    </div>
  )
}
