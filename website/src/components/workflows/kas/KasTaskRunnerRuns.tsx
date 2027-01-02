/**
 * A project's KAS runs as the Task Runner draws them. Its Workflows tab
 * (`KasTaskRunnerSection.tsx`) draws one card per run, one line long, that
 * unfolds its steps tree when selected and ends in at most two controls: the
 * run's own, then Open run, all buttons when they are two, else the first
 * beside a More menu with the rest, Stop always among them:
 *
 *   > ▶ build      Step 1/3 · Review               1m ago  [⏸] [⋯]
 *   > ✔ docs-pass  Step 4/4 · 3m 40s               3h ago  [↻] [Open run]
 *
 * Its run rail lists the runs among its own, two lines each, and a click on
 * one opens the tab on that run's card:
 *
 *   ⚠ review-pr                  2m ago
 *     ⚯ 1/2 · Needs you
 */
import { useEffect, useId, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, Workflow } from 'lucide-react'

import type { KasRunRow } from '../../../api/client'
import Clickable from '../../../components/Clickable'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { useAppSelector } from '../../../store'
import { fmtDateTime, fmtElapsed } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import {
  displayBadge,
  isTerminalRun,
  leafSteps,
  liveStatusLine,
  needsAttention,
  runElapsedMs,
  runSection,
  runStartedAt,
  runStepTally,
  runTitle,
  stepDisplayLabel,
  stepName,
  type KasRunControlId,
} from './kasModel'
import { KasRunStatusIcon } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import { runChangedAgo, type KasRunOpener } from './KasRunSections'
import { useOpenChat } from '../../../hooks/useOpenChat'
import { KasStepsTree } from './KasStepsTree'

/**
 * A card's one line of detail: for a run that waits on the person, what it
 * asks; for one in progress, the step count and the step it is on; for one
 * waiting on a watch or paused, the watch or the reason; for a finished one,
 * the step count, or the step it failed at, and how long it ran. A finished
 * run counts its steps from its tree (`runStepTally`), since Kiro Agent sends
 * no counts for one, so a run whose tree is not read yet has no count; and it
 * has a duration only when it has an end, which Kiro Agent records for a
 * completed run and not for a failed or stopped one. Null when the run says
 * none of these.
 */
export function runCardDetail(row: KasRunRow): string | null {
  const tally = runStepTally(row)
  const steps = tally ? i18nT('apps.workflows.kas.step_progress', tally) : null
  if (isTerminalRun(row)) {
    const failed = row.status === 'failed' ? leafSteps(row.nodes).find(n => n.status === 'failed') : undefined
    const head = failed
      ? i18nT('apps.workflows.kas.failed_at_step', { step: stepDisplayLabel(row.nodes, failed.id, failed.label) })
      : steps
    const ended = Date.parse(row.endedAt ?? '')
    const elapsed = Number.isFinite(ended) ? runElapsedMs(row, ended) : null
    return [head, elapsed != null ? fmtElapsed(elapsed, { wholeSeconds: true }) : null].filter(Boolean).join(' · ') || null
  }
  if (row.blocking) {
    const step = stepName(row.nodes, row.blocking.nodeId)
    return row.blocking.kind === 'question'
      ? i18nT('apps.workflows.kas.waiting_question', { step })
      : i18nT('apps.workflows.kas.waiting_permission', { step })
  }
  const live = liveStatusLine(row)
  if (live?.kind === 'active' && runSection(row) === 'in-progress') return [steps, live.text].filter(Boolean).join(' · ')
  return live?.text ?? steps
}

/** The title of the chat that launched `row`, when the dashboard knows one. */
function useLaunchingChatTitle(slotKey: string | null | undefined): string | null {
  return useAppSelector(s => {
    const slot = slotKey ? s.dashboard.slots.find(x => x.key === slotKey) : undefined
    return slot?.title && slot.title !== slot.key ? slot.title : null
  })
}

/** The run controls a card offers only under its More menu. */
const CARD_MENU_ONLY: readonly KasRunControlId[] = ['stop']

/**
 * One run of the Workflows tab as a card. Folded, it is one line: status icon,
 * title, the detail line (`runCardDetail`), when it last changed, and the
 * run's controls with Open run last, or first on a run that waits on the
 * person, at most two places, the rest, Stop always among them, under a More
 * menu. A click on the line selects the card:
 * the accent outline, the chat that launched it and when it started, then its
 * steps tree once the run's tree is read (each step with its model and
 * duration; a row opens the run's chat on that step); a second click folds it.
 */
export function KasTaskRunnerRunCard({
  row,
  mark,
  selected,
  onSelect,
  reveal,
  onRevealed,
  openRun,
}: {
  row: KasRunRow
  /** What tells it from another run of the same title in the list (`twinMarks`). */
  mark?: string
  selected: boolean
  onSelect: () => void
  /** Scroll the card into view, then report it with `onRevealed`: a pick of
   *  this run in the run rail. */
  reveal: boolean
  onRevealed: () => void
  /** Opens the run in its chat (`useOpenRunInChat`); absent for a run no chat
   *  of this dashboard launched, whose card has no Open run and plain steps. */
  openRun: KasRunOpener | undefined
}) {
  const title = runTitle(row)
  const openChat = useOpenChat()
  const chatTitle = useLaunchingChatTitle(row.slotKey)
  const started = runStartedAt(row)
  const slotKey = row.slotKey
  const hasMeta = !!(chatTitle && slotKey) || !!started
  // A run read by project has no tree until its chat's read brings it
  // (`useKasTaskRunnerWorkflows`), so the card unfolds its meta line on its own
  // and its tree once there is one.
  const hasTree = row.nodes.length > 0
  const canExpand = hasMeta || hasTree
  // A selection from anywhere (a click here, a pick in the run rail) unfolds
  // the card, and another card's selection folds it back.
  const [unfolded, setUnfolded] = useState(selected)
  const [wasSelected, setWasSelected] = useState(selected)
  if (wasSelected !== selected) {
    setWasSelected(selected)
    setUnfolded(selected)
  }
  // A pick in the run rail unfolds the card too when it was already selected
  // and the person folded it.
  if (reveal && !unfolded) setUnfolded(true)
  const expanded = canExpand && unfolded
  const cardRef = useRef<HTMLLIElement>(null)
  useEffect(() => {
    if (!reveal) return
    const card = cardRef.current
    // A card taller than half the view lands with its line at the top, so the
    // line stays in sight; a shorter one lands in the middle.
    card?.scrollIntoView?.({ block: card.offsetHeight > window.innerHeight / 2 ? 'start' : 'center' })
    onRevealed()
  }, [reveal, onRevealed])
  // Open run is one of the run's controls, so the line's two places are the
  // group's; Stop is never a button here, only a More item, while the
  // run's chat card, its run view and the dock each keep one Stop in sight.
  const { controls, failure } = useKasRunControls(row, {
    menuOnly: CARD_MENU_ONLY,
    mark,
    onOpenRun: openRun ? () => openRun() : undefined,
  })
  const detail = runCardDetail(row)
  const lineId = useId()
  // A click on the line selects the card and unfolds it; on the selected card
  // it folds and unfolds it.
  const pressLine = () => {
    if (selected) {
      setUnfolded(v => !v)
      return
    }
    onSelect()
    setUnfolded(true)
  }

  return (
    <li
      ref={cardRef}
      className={`rounded-lg border min-w-0 scroll-my-4 ${selected ? 'border-accent/60 ring-1 ring-accent/40 bg-accent/5' : 'border-border bg-bg-elevated'}`}
      data-testid="kas-run-card"
      data-workflow-id={row.workflowId}
      data-selected={selected ? 'true' : undefined}
    >
      {/* Narrow layout: below `sm` the title has a line of its own over the
          detail and the time, and each wraps, so a phone shows both whole. The
          line keeps at least 12rem, and controls that do not fit beside that
          wrap under it, right-aligned. From `sm` up it is one line, where the
          detail gives way first, then the title. */}
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 min-h-[38px] py-0.5 pl-1.5 pr-2 min-w-0">
        {/* The line's button lies under its text, which names it. The line is
            the card's own fold toggle, so it has no second button for that. */}
        <div className="relative flex-1 basis-48 min-w-0 flex items-center gap-2 py-1.5 text-[13px] text-text">
          <Btn
            type="button"
            className="absolute inset-0 w-full h-full p-0 border-0 rounded hover:bg-transparent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            onClick={pressLine}
            aria-current={selected ? 'true' : undefined}
            aria-expanded={canExpand ? expanded : undefined}
            aria-labelledby={[`${lineId}-title`, mark ? `${lineId}-mark` : null, detail ? `${lineId}-detail` : null, `${lineId}-ago`].filter(Boolean).join(' ')}
            data-testid="kas-run-card-line"
          />
          <span className="shrink-0 w-3.5 flex justify-center text-muted" aria-hidden="true">
            {!canExpand ? null : expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </span>
          <KasRunStatusIcon display={row.controls.display} attention={needsAttention(row)} />
          <span className="flex-1 min-w-0 flex flex-wrap sm:flex-nowrap items-center gap-x-2">
            <span id={`${lineId}-title`} className="basis-full sm:basis-auto font-semibold text-text-strong min-w-0 break-words sm:truncate sm:max-w-[50%]" data-testid="kas-run-card-title">
              {title}
            </span>
            {mark ? (
              <span id={`${lineId}-mark`} className="shrink-0 text-[11.5px] text-muted tabular-nums" data-testid="kas-run-mark">
                {mark}
              </span>
            ) : null}
            {detail ? (
              <span id={`${lineId}-detail`} className="flex-1 sm:flex-initial text-[12px] text-muted min-w-0 break-words sm:truncate sm:shrink-[100]" data-testid="kas-run-card-detail">
                {detail}
              </span>
            ) : null}
            <span id={`${lineId}-ago`} className="ml-auto pl-3 text-[11.5px] text-muted tabular-nums whitespace-nowrap shrink-0">
              {runChangedAgo(row)}
            </span>
          </span>
        </div>
        <div className="ml-auto flex items-center gap-1.5 shrink-0" data-testid="kas-run-card-actions">
          {controls}
        </div>
      </div>
      {failure ? (
        <div className="pl-8 pr-2 pb-1.5">
          {/* No hand-off: the hand-off leaves the page, and the page holds a
              picked workflow's launch form inputs and the other tabs' unsaved
              drafts (the workspace override, a refined spec). */}
          <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={failure} variant="inline" testId="kas-control-error" />
        </div>
      ) : null}
      {expanded ? (
        <div className="pl-8 pr-3.5 pb-3 flex flex-col gap-2 min-w-0" data-testid="kas-run-card-body">
          {hasMeta ? (
            // The same words as the chat's run card's meta line ("Started" and
            // the date and time), so one run reads alike in both places.
            <p className="m-0 text-[12px] text-muted min-w-0 break-words" data-testid="kas-run-card-meta">
              {chatTitle && slotKey ? (
                <>
                  {i18nT('apps.workflows.kas.created_by_session_prefix')}{' '}
                  <Btn
                    type="button"
                    className="inline p-0 border-0 rounded-none text-left text-[12px] text-text-strong font-medium underline decoration-border-strong underline-offset-2 hover:bg-transparent hover:text-accent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
                    onClick={() => openChat(slotKey)}
                    data-testid="kas-created-by-link"
                  >
                    {chatTitle}
                  </Btn>
                </>
              ) : null}
              {chatTitle && slotKey && started ? ' · ' : null}
              {started ? i18nT('apps.workflows.kas.started_at', { when: fmtDateTime(started) }) : null}
            </p>
          ) : null}
          {hasTree ? (
            <KasStepsTree
              nodes={row.nodes}
              selectedPath={null}
              row={row}
              // Open the run's chat on that step; a run with no chat has plain rows.
              onSelect={openRun ? (nodeId, path) => openRun({ nodeId, path }) : null}
            />
          ) : null}
        </div>
      ) : null}
    </li>
  )
}

/** A rail row's status word: the card's status section where it says more
 *  than the run's own state (Needs you, Waiting), else that state. */
function railStatusWord(row: KasRunRow): string {
  switch (runSection(row)) {
    case 'needs-you':
      return i18nT('apps.workflows.kas.state_needs_you')
    case 'waiting':
      return i18nT('apps.workflows.kas.step_waiting')
    default:
      return displayBadge(row.controls.display).label
  }
}

/**
 * A workflow run in the Task Runner's run rail, beside the Task Runner's own
 * runs: the status icon, the title and when it last changed, then the
 * workflow mark, the step count and the status word.
 */
export function KasTaskRunnerRailRow({ row, active, onSelect }: { row: KasRunRow; active: boolean; onSelect: () => void }) {
  // Kiro Agent's counts, else the tree's leaves, which a finished run is
  // counted by; none until its tree is read.
  const progress = runStepTally(row)
  const needsYou = runSection(row) === 'needs-you'
  return (
    <Clickable
      onClick={onSelect}
      aria-current={active ? 'true' : undefined}
      className={`flex items-center gap-2 px-3 py-2 rounded-lg cursor-pointer transition-all ${active ? 'bg-accent/15 border border-accent/40' : 'hover:bg-bg-elevated border border-transparent'}`}
      data-testid="kas-rail-run"
      data-workflow-id={row.workflowId}
    >
      <span className="self-start mt-0.5 flex">
        <KasRunStatusIcon display={row.controls.display} attention={needsAttention(row)} />
      </span>
      <div className="flex-1 min-w-0">
        <div className="flex items-baseline gap-2 min-w-0">
          <span className="text-[13px] font-semibold text-text-strong truncate min-w-0">{runTitle(row)}</span>
          <span className="ml-auto text-[11px] text-muted tabular-nums shrink-0">{runChangedAgo(row)}</span>
        </div>
        <div className="flex items-center gap-1 min-w-0 text-[11px] text-muted">
          <Workflow className="lucide-inline shrink-0" aria-hidden="true" />
          <span className="truncate min-w-0">
            {progress ? <>{i18nT('apps.workflows.kas.rail_progress', progress)}{' ·\u00a0'}</> : null}
            <span className={needsYou ? 'text-warn-text' : undefined}>{railStatusWord(row)}</span>
          </span>
        </div>
      </div>
    </Clickable>
  )
}

/** The run rail's last row while Kiro Agent owns workflows: opens the Workflows
 *  tab on its whole list (`KasTaskRunnerWorkflows.listAll`). */
export function KasAllRunsRailRow({ onOpen }: { onOpen: () => void }) {
  return (
    <Clickable
      onClick={onOpen}
      className="mt-0.5 px-3 py-1.5 rounded-lg flex items-center gap-1.5 text-[12px] text-muted cursor-pointer hover:text-text hover:bg-bg-elevated"
      data-testid="kas-rail-all-runs"
    >
      <Workflow className="lucide-inline" aria-hidden="true" /> {i18nT('apps.workflows.kas.all_workflow_runs')}
    </Clickable>
  )
}
