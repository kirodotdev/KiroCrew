/**
 * A project's KAS runs as the Task Runner's Workflows tab draws them
 * (`KasTaskRunnerSection.tsx`): one card per run, one line long, that unfolds
 * its steps tree when selected and offers Open run.
 *
 *   ⚠ review-pr   Waiting for an answer: summarize     2m ago   [⏸] [Stop]
 *   ✔ docs-pass   Step 4/4 · 3m 40s                    3h ago  [Open run] [↻]
 */
import { useState } from 'react'
import { ChevronDown, ChevronRight, PanelRightOpen } from 'lucide-react'

import type { KasRunRow } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { useAppSelector } from '../../../store'
import { fmtDateTime, fmtElapsed } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { timeAgo } from '../../../utils/timeAgo'
import {
  isTerminalRun,
  leafSteps,
  liveStatusLine,
  needsAttention,
  runElapsedMs,
  runRecency,
  runSection,
  runStartedAt,
  runTitle,
  stepDisplayLabel,
  stepProgress,
} from './kasModel'
import { KasRunStatusIcon, useNow } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import type { KasRunOpener } from './KasRunSections'
import { useOpenChat } from './KasRunView'
import { KasStepsTree } from './KasStepsTree'

/** How long ago the run last changed (`runRecency`), or empty when it carries no time. */
export function runChangedAgo(row: Pick<KasRunRow, 'endedAt' | 'updatedAt' | 'createdAt'>): string {
  const ms = Date.parse(runRecency(row))
  return Number.isFinite(ms) ? timeAgo(ms / 1000) : ''
}

/**
 * A card's one line of detail: for a run that waits on the person, what it
 * asks; for one in progress, the step count and the step it is on; for one
 * waiting on a watch or paused, the watch or the reason; for a finished one,
 * the step count, or the step it failed at, and how long it ran. Null when the
 * run says none of these.
 */
export function runCardDetail(row: KasRunRow, now: number): string | null {
  const progress = stepProgress(row)
  const steps = progress ? i18nT('apps.workflows.kas.step_progress', progress) : null
  if (isTerminalRun(row)) {
    const failed = row.status === 'failed' ? leafSteps(row.nodes).find(n => n.status === 'failed') : undefined
    const head = failed
      ? i18nT('apps.workflows.kas.failed_at_step', { step: stepDisplayLabel(row.nodes, failed.id, failed.label) })
      : steps
    const elapsed = runElapsedMs(row, now)
    return [head, elapsed != null ? fmtElapsed(elapsed, { wholeSeconds: true }) : null].filter(Boolean).join(' · ') || null
  }
  if (row.blocking) {
    const step = stepDisplayLabel(row.nodes, row.blocking.nodeId, row.blocking.label)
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

/**
 * One run of the Workflows tab as a card. Folded, it is one line: status icon,
 * title, the detail line (`runCardDetail`), when it last changed, and the
 * run's controls. Selected, it carries the accent outline, unfolds the chat
 * that launched it, when it started and its steps tree (each step with its
 * agent and duration; a row opens the run's chat on that step), and shows Open
 * run, which every card also shows under the pointer.
 */
export function KasTaskRunnerRunCard({
  row,
  selected,
  onSelect,
  openRun,
}: {
  row: KasRunRow
  selected: boolean
  onSelect: () => void
  /** Opens the run in its chat (`useOpenRunInChat`); absent for a run no chat
   *  of this dashboard launched, whose card has no Open run and inert steps. */
  openRun: KasRunOpener | undefined
}) {
  const title = runTitle(row)
  const canExpand = row.nodes.length > 0
  // A selection from anywhere (a click here, a pick in the run rail) unfolds
  // the card, and another card's selection folds it back.
  const [unfolded, setUnfolded] = useState(selected)
  const [wasSelected, setWasSelected] = useState(selected)
  if (wasSelected !== selected) {
    setWasSelected(selected)
    setUnfolded(selected)
  }
  const expanded = canExpand && unfolded
  const { controls, failure } = useKasRunControls(row)
  const openChat = useOpenChat()
  const chatTitle = useLaunchingChatTitle(row.slotKey)
  const started = runStartedAt(row)
  // A finished run's duration ends at its end; the clock stands in only for a
  // finished run that carries no end, and is not re-read for it.
  const now = useNow(false)
  const detail = runCardDetail(row, now)
  const slotKey = row.slotKey

  return (
    <li
      className={`group rounded-lg border min-w-0 ${selected ? 'border-accent/60 ring-1 ring-accent/40 bg-accent/5' : 'border-border bg-bg-elevated'}`}
      data-testid="kas-run-card"
      data-workflow-id={row.workflowId}
      data-selected={selected ? 'true' : undefined}
    >
      <div className="flex items-center gap-1.5 min-h-[38px] pl-1.5 pr-2 min-w-0">
        {canExpand ? (
          <button
            type="button"
            className="shrink-0 w-5 h-6 flex items-center justify-center bg-transparent border-none text-muted cursor-pointer rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            onClick={() => setUnfolded(v => !v)}
            aria-expanded={expanded}
            aria-label={i18nT(expanded ? 'apps.workflows.kas.hide_steps' : 'apps.workflows.kas.show_steps', { name: title })}
            data-testid="kas-run-card-toggle"
          >
            {expanded ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
        ) : (
          <span className="shrink-0 w-5" aria-hidden="true" />
        )}
        <button
          type="button"
          className="flex-1 min-w-0 flex items-center gap-2 py-1.5 text-left text-[13px] text-text bg-transparent border-none cursor-pointer rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
          onClick={() => {
            onSelect()
            setUnfolded(true)
          }}
          aria-pressed={selected}
          data-testid="kas-run-card-line"
        >
          <KasRunStatusIcon display={row.controls.display} attention={needsAttention(row)} />
          <span className="font-semibold text-text-strong truncate min-w-0 shrink-0 max-w-[50%]">{title}</span>
          {detail ? (
            <span className="text-[12px] text-muted truncate min-w-0" data-testid="kas-run-card-detail">
              {detail}
            </span>
          ) : null}
          <span className="ml-auto pl-3 text-[11.5px] text-muted tabular-nums whitespace-nowrap shrink-0">{runChangedAgo(row)}</span>
        </button>
        {openRun ? (
          // Its own group, apart from the run's controls after it: it opens
          // the run elsewhere, as a list row's own line does, while they act
          // on the run, so it takes none of their two button places.
          <Btn
            className={`shrink-0 px-2 py-0.5 text-[12.5px] font-semibold border-accent text-accent hover:border-accent hover:bg-accent/10 ${selected ? '' : 'hidden group-hover:inline-flex group-focus-within:inline-flex'}`}
            onClick={() => openRun()}
            data-testid="kas-open-run"
          >
            <PanelRightOpen className="lucide-inline" aria-hidden="true" /> {i18nT('apps.workflows.kas.tool_open_run')}
          </Btn>
        ) : null}
        {controls}
      </div>
      {failure ? (
        <div className="pl-8 pr-2 pb-1.5">
          <ErrorNotice message={failure} variant="inline" askAgent testId="kas-control-error" />
        </div>
      ) : null}
      {expanded ? (
        <div className="pl-8 pr-3.5 pb-3 flex flex-col gap-2 min-w-0" data-testid="kas-run-card-body">
          {chatTitle || started ? (
            <p className="m-0 text-[12px] text-muted min-w-0 break-words" data-testid="kas-run-card-meta">
              {chatTitle && slotKey ? (
                <>
                  {i18nT('apps.workflows.kas.created_by_session_prefix')}{' '}
                  <button
                    type="button"
                    className="bg-transparent border-none p-0 text-text-strong font-medium underline decoration-border-strong underline-offset-2 cursor-pointer hover:text-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
                    onClick={() => openChat(slotKey)}
                    data-testid="kas-created-by-link"
                  >
                    {chatTitle}
                  </button>
                </>
              ) : null}
              {chatTitle && slotKey && started ? ' · ' : null}
              {started ? i18nT('apps.workflows.kas.started_at', { when: fmtDateTime(started) }) : null}
            </p>
          ) : null}
          <KasStepsTree
            nodes={row.nodes}
            selectedPath={null}
            row={row}
            // Open the run's chat on that step; a run with no chat has inert rows.
            onSelect={(nodeId, path) => openRun?.({ nodeId, path })}
          />
        </div>
      ) : null}
    </li>
  )
}
