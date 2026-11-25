/**
 * The KAS runs a chat parents, for that chat's side-panel Workflows tab,
 * shaped like the Kiro IDE's session overview card:
 *
 *   ◌ Implement feature   2m   [⏸] [Stop]
 *   ⚠ Review loop         5m   [▶] [Stop]
 *   ✔ Docs pass           1h
 *
 * Grouped by status: Needs you, In progress, Paused, Waiting and Completed,
 * each with its count and only when it holds a run. Completed shows its newest
 * five, then "Show more" with how many it holds besides; open, the button reads
 * "Show less" and stays pinned at the bottom of the panel while the list
 * scrolls above it. Clicking a row opens the run's detail (STEPS tree + the
 * selected step's own chat) in the panel; the in-chat run card opens the same
 * detail through `kasSelection`.
 *
 * With no KAS runs it renders only the Crew content it wraps, so a chat
 * without them reads exactly as before.
 */
import { useRef, useState, type ReactNode, type Ref } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'

import type { KasRunRow } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import { i18nT } from '../../../i18n/t'
import { timeAgo } from '../../../utils/timeAgo'
import { fmtNumber } from '../../../i18n/format'
import { approvalsFor, COMPLETED_PREVIEW_RUNS, groupRunsByStatus, isTerminalRun, needsAttention, runTitle, type KasRunSectionKey } from './kasModel'
import { KasEngineGate } from './KasEngineGate'
import { KasRunStatusIcon } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import { KasRunDetail, KasStepsTree } from './KasRunDetail'
import { useKasSelection } from './kasSelection'
import { mergeRuns, useKasChatRuns, useKasState } from './useKasWorkflows'

export function runsOfChat(runs: readonly KasRunRow[], slotKey: string): KasRunRow[] {
  return runs.filter(r => !!slotKey && r.slotKey === slotKey)
}

function ageOf(row: KasRunRow): string {
  const ms = Date.parse(row.createdAt ?? row.startedAt ?? '')
  return Number.isFinite(ms) ? timeAgo(ms / 1000) : ''
}

export function KasRunRowCompact({
  row,
  onOpen,
  onOpenStep,
  defaultExpanded,
}: {
  row: KasRunRow
  onOpen: () => void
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
        <button
          type="button"
          className="flex-1 min-w-0 flex items-center gap-2 pr-2 py-1.5 bg-transparent border-none text-left text-[12.5px] text-text cursor-pointer rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
          onClick={onOpen}
          aria-label={i18nT('apps.workflows.kas.open_run', { name: title })}
        >
          <KasRunStatusIcon display={row.controls.display} attention={needsAttention(row)} />
          <span className="truncate min-w-0">{title}</span>
          <span className="ml-auto text-[11px] text-muted tabular-nums shrink-0">{ageOf(row)}</span>
        </button>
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

function KasChatRunsInner({ slotKey, children }: KasChatRunsProps) {
  const state = useKasState(true)
  const listed = useKasChatRuns(slotKey, true)
  const [selection, setSelection] = useKasSelection(slotKey)
  const runs = runsOfChat(mergeRuns(state.data?.runs ?? [], listed.data?.runs), slotKey)
  const approvals = state.data?.approvals ?? []
  const selected = selection ? runs.find(r => r.workflowId === selection.workflowId) : undefined

  if (selected && selection) {
    return (
      <KasRunDetail
        row={selected}
        approvals={approvalsFor(approvals, selected.workflowId)}
        questions={state.data?.questions ?? []}
        slotKey={slotKey}
        selectedNodeId={selection.nodeId}
        selectedPath={selection.path}
        onSelectStep={(nodeId, path) => setSelection({ workflowId: selected.workflowId, nodeId, path })}
        onBack={() => setSelection(null)}
      />
    )
  }

  const readFailure = state.isError ? (
    <ErrorNotice
      title={i18nT('apps.workflows.kas.runs_read_failed')}
      message={state.error instanceof Error ? state.error.message : String(state.error)}
      variant="inline"
      impact="partial"
      askAgent
      className="mb-2"
    />
  ) : null
  if (runs.length === 0) return <>{readFailure}{children(false)}</>
  return (
    <>
      {readFailure}
      <KasRunSections
        runs={runs}
        onOpen={workflowId => setSelection({ workflowId })}
        onOpenStep={(workflowId, nodeId, path) => setSelection({ workflowId, nodeId, path })}
      />
      {children(true)}
    </>
  )
}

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

/** The chat's runs in their status sections (`groupRunsByStatus`), each drawn
 *  only when it holds a run; Completed shows its newest few before Show more. */
function KasRunSections({
  runs,
  onOpen,
  onOpenStep,
}: {
  runs: readonly KasRunRow[]
  onOpen: (workflowId: string) => void
  onOpenStep: (workflowId: string, nodeId: string, path: string) => void
}) {
  const [showAll, setShowAll] = useState(false)
  const completedHeading = useRef<HTMLParagraphElement>(null)
  const soleLive = runs.filter(r => !isTerminalRun(r)).length === 1
  const renderRow = (row: KasRunRow) => (
    <KasRunRowCompact
      key={row.workflowId}
      row={row}
      // Like the IDE's Workflows rail: only the sole unfinished run starts open.
      defaultExpanded={soleLive && !isTerminalRun(row)}
      onOpen={() => onOpen(row.workflowId)}
      onOpenStep={(nodeId, path) => onOpenStep(row.workflowId, nodeId, path)}
    />
  )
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
 * less", pinned at the bottom of the panel's scroll while the list scrolls
 * above it, so folding back never needs a scroll through the whole history.
 */
function ShowMoreRow({ expanded, count, onToggle }: { expanded: boolean; count: number; onToggle: () => void }) {
  return (
    <div className={expanded ? 'sticky -bottom-2 z-[1] bg-bg pt-2 pb-2' : 'pt-1'} data-testid="kas-show-more-row" data-pinned={expanded ? 'true' : undefined}>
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

interface KasChatRunsProps {
  slotKey: string
  /** The Crew runs below, told whether KAS runs were shown (so an empty state can stand down). */
  children: (hasKasRuns: boolean) => ReactNode
}

export function KasChatRuns({ slotKey, children }: KasChatRunsProps) {
  return (
    <KasEngineGate fallback={children(false)}>
      <KasChatRunsInner slotKey={slotKey}>{children}</KasChatRunsInner>
    </KasEngineGate>
  )
}
