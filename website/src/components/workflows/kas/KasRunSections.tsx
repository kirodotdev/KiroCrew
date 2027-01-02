/**
 * A list of KAS runs grouped by status: Needs you, In progress, Paused, Waiting
 * and Finished, each with its count and only when it holds a run. Finished
 * shows its newest five, then "Show more" with how many it holds besides; open,
 * the button reads "Show less" and stays pinned at the bottom of the scrolling
 * view while the list scrolls above it.
 *
 * Each surface draws its own row. A chat's side-panel Workflows tab
 * (`KasChatRuns.tsx`) draws the compact row below, shaped like the Kiro IDE's
 * session overview card:
 *
 *   ◌ Implement feature   2m   [...]
 *   ⚠ Review loop         5m   [...]
 *   ✔ Docs pass           1h   [...]
 *
 * The Task Runner's Workflows tab (`KasTaskRunnerSection.tsx`) draws a one-line
 * card per run (`KasTaskRunnerRuns.tsx`).
 */
import { Fragment, useRef, useState, type ReactNode, type Ref } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'

import type { KasRunRow } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { timeAgo } from '../../../utils/timeAgo'
import { fmtNumber } from '../../../i18n/format'
import { COMPLETED_PREVIEW_RUNS, groupRunsByStatus, isTerminalRun, needsAttention, runRecency, runTitle, twinMarks, type KasRunSectionKey } from './kasModel'
import { KasRunStatusIcon } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import { KasStepsTree } from './KasStepsTree'

/** How long ago the run last changed (`runRecency`), or empty when it carries no time. */
export function runChangedAgo(row: Pick<KasRunRow, 'endedAt' | 'updatedAt' | 'createdAt'>): string {
  const ms = Date.parse(runRecency(row))
  return Number.isFinite(ms) ? timeAgo(ms / 1000) : ''
}

/** One run as a single line: its open target and "...", which holds Show or
 *  Hide steps and the run's own controls. Its steps tree unfolds under it. */
export function KasRunRowCompact({
  row,
  mark,
  onOpen,
  onOpenStep,
  defaultExpanded,
}: {
  row: KasRunRow
  /** What tells it from another run of the same title in the list (`twinMarks`). */
  mark?: string
  /** Opens the run. */
  onOpen: () => void
  /** Opens one step's own chat. */
  onOpenStep: (nodeId: string, path: string) => void
  /** Whether the step tree starts open. Defaults to "open while live" when
   *  omitted; the list passes `false` for all but a sole live run. */
  defaultExpanded?: boolean
}) {
  const title = runTitle(row)
  // Like the IDE's Workflows rail: only the sole unfinished run starts open.
  const [expanded, setExpanded] = useState(() => defaultExpanded ?? !isTerminalRun(row))
  const canExpand = row.nodes.length > 0
  // The open target takes one of the row's two places, so the step tree's
  // toggle and the run's controls sit under "...".
  const { controls, failure: controlFailure } = useKasRunControls(row, {
    buttons: 0,
    mark,
    menuItem: canExpand
      ? {
          label: i18nT(expanded ? 'apps.workflows.kas.hide_steps' : 'apps.workflows.kas.show_steps', { name: title }),
          Icon: expanded ? ChevronDown : ChevronRight,
          run: () => setExpanded(v => !v),
          testId: 'kas-panel-row-toggle',
        }
      : null,
  })
  return (
    <li className="text-text" data-testid="kas-panel-row" data-workflow-id={row.workflowId}>
      <div className="group flex items-center gap-1 rounded hover:bg-bg-hover">
        <Btn
          type="button"
          className="flex-1 min-w-0 flex items-center gap-2 p-0 pl-1.5 pr-2 py-1.5 border-0 rounded text-left text-[12.5px] text-text hover:bg-transparent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
          onClick={onOpen}
          aria-label={i18nT('apps.workflows.kas.open_run', { name: mark ? `${title} · ${mark}` : title })}
        >
          <KasRunStatusIcon display={row.controls.display} attention={needsAttention(row)} />
          <span className="truncate min-w-0">{title}</span>
          {mark ? <span className="shrink-0 text-[11px] text-muted tabular-nums" data-testid="kas-run-mark">{mark}</span> : null}
          <span className="ml-auto text-[11px] text-muted tabular-nums shrink-0">{runChangedAgo(row)}</span>
        </Btn>
        <span className="pr-1 inline-flex items-center">{controls}</span>
      </div>
      {controlFailure ? (
        <div className="pl-5 pr-1 pb-1">
          <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={controlFailure} variant="inline" askAgent testId="kas-control-error" />
        </div>
      ) : null}
      {canExpand && expanded ? (
        <div className="pl-5 pb-1">
          <KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={onOpenStep} row={row} />
        </div>
      ) : null}
    </li>
  )
}

/** Opens a run, or the given step of it. */
export type KasRunOpener = (step?: { nodeId: string; path: string }) => void

/** Each status section's heading. */
function sectionLabel(key: KasRunSectionKey): string {
  switch (key) {
    case 'needs-you':
      return i18nT('apps.workflows.kas.section_needs_you')
    case 'in-progress':
      return i18nT('apps.workflows.kas.section_in_progress')
    case 'paused':
      return i18nT('apps.workflows.kas.section_paused')
    case 'waiting':
      return i18nT('apps.workflows.kas.section_waiting')
    case 'completed':
      return i18nT('apps.workflows.kas.section_completed')
  }
}

/** The runs in their status sections (`groupRunsByStatus`), each drawn only
 *  when it holds a run; Completed shows its newest few before Show more. */
export function KasRunSections({
  runs,
  renderRow,
  pinnedBottomClass,
  listClassName = 'flex flex-col',
  openAll = false,
}: {
  runs: readonly KasRunRow[]
  /** One run's row, an `<li>`; the list keys it by the run's id. `mark` tells
   *  it from another run of the same title in the list (`twinMarks`). */
  renderRow: (row: KasRunRow, mark: string | undefined) => ReactNode
  /** The pinned Show less row's `bottom` class: the negative of the scrolling
   *  view's bottom padding, so the row rests on the view's bottom edge. */
  pinnedBottomClass: '-bottom-2' | 'bottom-0'
  /** Each section's list layout, with the gap its rows keep between them. */
  listClassName?: string
  /** Open Completed past its Show more, as a press of Show more does. */
  openAll?: boolean
}) {
  const [showAll, setShowAll] = useState(false)
  if (openAll && !showAll) setShowAll(true)
  const marks = twinMarks(runs)
  const completedHeading = useRef<HTMLParagraphElement>(null)
  return (
    <section className="flex flex-col gap-2" data-testid="kas-chat-runs">
      {groupRunsByStatus(runs)
        .filter(section => section.runs.length > 0)
        .map(({ key, runs: list }) => {
          const label = sectionLabel(key)
          const completed = key === 'completed'
          const shown = completed && !showAll ? list.slice(0, COMPLETED_PREVIEW_RUNS) : list
          const more = completed ? list.length - COMPLETED_PREVIEW_RUNS : 0
          return (
            <div key={key} data-testid="kas-run-section" data-section={key}>
              <SectionHeading label={label} count={list.length} headingRef={completed ? completedHeading : undefined} />
              <ul className={`m-0 p-0 list-none ${listClassName}`} aria-label={label}>
                {shown.map(row => (
                  <Fragment key={row.workflowId}>{renderRow(row, marks.get(row.workflowId))}</Fragment>
                ))}
              </ul>
              {more > 0 ? (
                <ShowMoreRow
                  expanded={showAll}
                  count={more}
                  pinnedBottomClass={pinnedBottomClass}
                  onToggle={() => {
                    // Folding back lands the reader on the section, not far below it.
                    if (showAll) completedHeading.current?.scrollIntoView?.({ block: 'nearest' })
                    setShowAll(v => !v)
                  }}
                />
              ) : null}
            </div>
          )
        })}
    </section>
  )
}

/**
 * The Completed section's "Show more <count>" button, or, once open, its "Show
 * less", pinned at the bottom of the scrolling view while the list scrolls
 * above it, so folding back never needs a scroll through the whole history.
 */
function ShowMoreRow({
  expanded,
  count,
  pinnedBottomClass,
  onToggle,
}: {
  expanded: boolean
  count: number
  pinnedBottomClass: string
  onToggle: () => void
}) {
  return (
    <div
      className={expanded ? `sticky ${pinnedBottomClass} z-[1] bg-bg pt-2 pb-2` : 'pt-1'}
      data-testid="kas-show-more-row"
      data-pinned={expanded ? 'true' : undefined}
    >
      <Btn
        type="button"
        className="w-full justify-center bg-bg text-[12px] text-muted hover:text-text hover:border-accent hover:bg-bg transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
        aria-expanded={expanded}
        onClick={onToggle}
        data-testid="kas-show-more"
      >
        <ChevronDown size={12} className={`shrink-0 transition-transform ${expanded ? 'rotate-180' : ''}`} aria-hidden="true" />
        <span>{i18nT(expanded ? 'apps.workflows.kas.show_less' : 'apps.workflows.kas.show_more')}</span>
        {expanded ? null : (
          <span className="rounded-full bg-bg-hover px-1.5 text-[11px] tabular-nums" data-testid="kas-show-more-count">
            {fmtNumber(count)}
          </span>
        )}
      </Btn>
    </div>
  )
}

function SectionHeading({ label, count, headingRef }: { label: string; count: number; headingRef?: Ref<HTMLParagraphElement> }) {
  return (
    <p ref={headingRef} className="m-0 px-1.5 py-1 text-[10.5px] font-semibold uppercase tracking-wide text-muted" data-testid="kas-section-heading">
      {label} ({count})
    </p>
  )
}
