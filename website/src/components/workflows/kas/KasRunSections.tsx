/**
 * A list of KAS runs grouped by status, one compact row per run, shaped like
 * the Kiro IDE's session overview card:
 *
 *   ◌ Implement feature   2m   [⏸] [Stop]
 *   ⚠ Review loop         5m   [▶] [Stop]
 *   ✔ Docs pass           1h
 *
 * Grouped by status: Needs you, In progress, Paused, Waiting and Completed,
 * each with its count and only when it holds a run. Completed shows its newest
 * five, then "Show more" with how many it holds besides; open, the button reads
 * "Show less" and stays pinned at the bottom of the scrolling view while the
 * list scrolls above it. A chat's side-panel Workflows tab (`KasChatRuns.tsx`)
 * and the Task Runner's Workflows section (`KasTaskRunnerSection.tsx`) draw it.
 */
import { useRef, useState, type Ref } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'

import type { KasRunRow } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import { i18nT } from '../../../i18n/t'
import { timeAgo } from '../../../utils/timeAgo'
import { fmtNumber } from '../../../i18n/format'
import { COMPLETED_PREVIEW_RUNS, groupRunsByStatus, isTerminalRun, needsAttention, runTitle, type KasRunSectionKey } from './kasModel'
import { KasRunStatusIcon } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import { KasStepsTree } from './KasStepsTree'

function ageOf(row: KasRunRow): string {
  const ms = Date.parse(row.createdAt ?? row.startedAt ?? '')
  return Number.isFinite(ms) ? timeAgo(ms / 1000) : ''
}

/** One run as a single line (status, title, age, controls) that unfolds to its step tree. */
export function KasRunRowCompact({
  row,
  onOpen,
  onOpenStep,
  defaultExpanded,
}: {
  row: KasRunRow
  /** Opens the run; without it the line is plain text, for a run with nowhere to open. */
  onOpen?: () => void
  /** Opens one step's own chat; the row's step tree is shown only when given. */
  onOpenStep?: (nodeId: string, path: string) => void
  /** Whether the step tree starts open. Defaults to "open while live" when
   *  omitted; the list passes `false` for all but a sole live run (gap 22). */
  defaultExpanded?: boolean
}) {
  const title = runTitle(row)
  // Like the IDE's Workflows rail: only the sole unfinished run starts open.
  const [expanded, setExpanded] = useState(() => defaultExpanded ?? !isTerminalRun(row))
  const canExpand = !!onOpenStep && row.nodes.length > 0
  const { controls, failure: controlFailure } = useKasRunControls(row)
  const line = (
    <>
      <KasRunStatusIcon display={row.controls.display} attention={needsAttention(row)} />
      <span className="truncate min-w-0">{title}</span>
      <span className="ml-auto text-[11px] text-muted tabular-nums shrink-0">{ageOf(row)}</span>
    </>
  )
  const lineClass = 'flex-1 min-w-0 flex items-center gap-2 pr-2 py-1.5 text-left text-[12.5px] text-text'
  return (
    <li className="text-text" data-testid="kas-panel-row" data-workflow-id={row.workflowId}>
      <div className="group flex items-center gap-1 rounded hover:bg-bg-hover">
        {canExpand ? (
          <button
            type="button"
            className="shrink-0 w-5 h-6 flex items-center justify-center bg-transparent border-none text-muted cursor-pointer rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            onClick={() => setExpanded(v => !v)}
            aria-expanded={expanded}
            aria-label={i18nT(expanded ? 'apps.workflows.kas.hide_steps' : 'apps.workflows.kas.show_steps', { name: title })}
            data-testid="kas-panel-row-toggle"
          >
            {expanded ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
          </button>
        ) : (
          <span className="shrink-0 w-5" aria-hidden="true" />
        )}
        {onOpen ? (
          <button
            type="button"
            className={`${lineClass} bg-transparent border-none cursor-pointer rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent`}
            onClick={onOpen}
            aria-label={i18nT('apps.workflows.kas.open_run', { name: title })}
          >
            {line}
          </button>
        ) : (
          <div className={lineClass}>{line}</div>
        )}
        <span className="pr-1 inline-flex items-center">{controls}</span>
      </div>
      {controlFailure ? (
        <div className="pl-5 pr-1 pb-1">
          <ErrorNotice message={controlFailure} variant="inline" askAgent testId="kas-control-error" />
        </div>
      ) : null}
      {canExpand && expanded ? (
        <div className="pl-5 pb-1">
          <KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={(nodeId, path) => onOpenStep?.(nodeId, path)} row={row} />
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
  openerFor,
  pinnedBottomClass,
}: {
  runs: readonly KasRunRow[]
  /** What opening a run, or one of its steps, does. A run it gives no opener
   *  for has nowhere to open: its line is plain text and its steps are not listed. */
  openerFor: (row: KasRunRow) => KasRunOpener | undefined
  /** The pinned Show less row's `bottom` class: the negative of the scrolling
   *  view's bottom padding, so the row rests on the view's bottom edge. */
  pinnedBottomClass: '-bottom-2' | 'bottom-0'
}) {
  const [showAll, setShowAll] = useState(false)
  const completedHeading = useRef<HTMLParagraphElement>(null)
  const soleLive = runs.filter(r => !isTerminalRun(r)).length === 1
  const renderRow = (row: KasRunRow) => {
    const open = openerFor(row)
    return (
      <KasRunRowCompact
        key={row.workflowId}
        row={row}
        // Like the IDE's Workflows rail: only the sole unfinished run starts open.
        defaultExpanded={soleLive && !isTerminalRun(row)}
        onOpen={open ? () => open() : undefined}
        onOpenStep={open ? (nodeId, path) => open({ nodeId, path }) : undefined}
      />
    )
  }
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
              <ul className="m-0 p-0 list-none flex flex-col" aria-label={label}>
                {shown.map(renderRow)}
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
      <button
        type="button"
        className="w-full flex items-center justify-center gap-1.5 rounded-md border border-border bg-bg text-[12px] text-muted py-1 cursor-pointer hover:text-text hover:border-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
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
      </button>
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
