/**
 * The chat rows of a KAS workflow: the reconnect turn row (read by
 * `kasTurnMarkers.ts`) as one quiet notice line instead of a user bubble with a
 * token in it, and the run-end and step-note rows (`meta.kas_event`). An observe
 * turn's own row draws nothing: the router writes the run's end or the step's
 * note as its own row (`KasEventMarkerRow`) before every observe turn, and that
 * row is the line.
 *
 * A run-end or step-note row opens the run in the side panel only where that
 * tab shows it (`useOpensRunTab`); elsewhere it is plain text.
 */
import { useState } from 'react'
import { ChevronDown, PanelRightOpen, Workflow } from 'lucide-react'

import ErrorNotice from '../../../components/ErrorNotice'
import MarkdownRenderer from '../../../components/MarkdownRenderer'
import { Btn, IconButton } from '../../../components/ui'
import { fmtElapsed } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { useIsPaneScoped, useSlotId } from '../../../providers/SlotContext'
import { useAppDispatch } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { noteFirstLine, noteStepStatus } from './kasModel'
import { KasStepGlyph, stepStatusLabel } from './KasRunBits'
import { setKasSelection } from './kasSelection'
import { useKasStepStatus, useKasWorkflowsEnabled } from './useKasWorkflows'
import type { KasEventMarker, KasEventNote, KasEventOutcome } from './kasChatParts'

/** The reconnect turn's line, the one marker that draws one. */
export function KasTurnMarkerRow() {
  return (
    <div className="flex items-center gap-2 my-1 text-[12px] text-muted" data-testid="kas-turn-marker" data-kind="reconnect">
      <Workflow size={13} className="shrink-0" aria-hidden="true" />
      <span className="truncate min-w-0">{i18nT('apps.workflows.kas.marker_reconnect')}</span>
    </div>
  )
}

/** Whether a row here can open a run in the side panel: not in a pane, where the
 *  side panel shows the main chat's workflows, nor with Kiro Workflows off, when
 *  the panel's Workflows tab shows no such run. */
function useOpensRunTab(): boolean {
  const paneScoped = useIsPaneScoped()
  const { enabled } = useKasWorkflowsEnabled()
  return enabled && !paneScoped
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

/** A `Btn` drawn as a line of the transcript: no box at rest, a wash under the pointer. */
const LINE_BUTTON =
  'px-0 py-0.5 border-0 rounded hover:text-text hover:bg-bg-hover transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent'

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
 * opens the step in the side panel's run view, where it can (`useOpensRunTab`).
 */
function KasStepNoteRow({ marker }: { marker: KasEventNote }) {
  const dispatch = useAppDispatch()
  const slotId = useSlotId()
  const opensRunTab = useOpensRunTab()
  const [expanded, setExpanded] = useState(false)
  const step = marker.step || marker.name
  const { workflowId, nodeId } = marker
  const status = noteStepStatus(useKasStepStatus(slotId, workflowId, nodeId), marker.severity)
  const openStep = workflowId && nodeId && opensRunTab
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
        <Btn
          type="button"
          className={`flex-1 min-w-0 flex items-center gap-1.5 text-[12px] text-left text-muted ${LINE_BUTTON}`}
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
        </Btn>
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
 * in the side panel, on its last step, where it can (`useOpensRunTab`).
 */
function KasOutcomeRow({ marker }: { marker: KasEventOutcome }) {
  const dispatch = useAppDispatch()
  const slotId = useSlotId()
  const opensRunTab = useOpensRunTab()
  const { workflowId } = marker
  const status = marker.status === 'completed' || marker.status === 'failed' ? marker.status : 'aborted'
  const parts = (
    <>
      <KasStepGlyph status={status} />
      <span className="min-w-0 truncate">{outcomeText(marker)}</span>
    </>
  )
  const rowClass = `my-1 w-full flex items-center gap-1.5 min-w-0 text-[12px] text-left ${marker.status === 'failed' ? 'text-warn-text' : 'text-muted'}`
  if (!workflowId || !opensRunTab) {
    return (
      <div className={rowClass} title={outcomeText(marker)} data-testid="kas-event-marker" data-kind="outcome" data-status={marker.status}>
        {parts}
      </div>
    )
  }
  const open = () => {
    setKasSelection(slotId, { workflowId })
    dispatch(openActivityToTab('workflows'))
  }
  return (
    <Btn
      type="button"
      className={`${rowClass} ${LINE_BUTTON}`}
      onClick={open}
      title={i18nT('apps.workflows.kas.open_run_in_panel', { name: marker.name })}
      data-testid="kas-event-marker"
      data-kind="outcome"
      data-status={marker.status}
    >
      {parts}
    </Btn>
  )
}

export function KasEventMarkerRow({ marker }: { marker: KasEventMarker }) {
  if (marker.type === 'outcome') return <KasOutcomeRow marker={marker} />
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
