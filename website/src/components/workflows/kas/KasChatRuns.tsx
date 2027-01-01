/**
 * The KAS runs a chat parents, for that chat's side-panel Workflows tab,
 * shaped like the Kiro IDE's session overview card:
 *
 *   ◌ Implement feature   2m   [...]
 *   ⚠ Review loop         5m   [...]
 *   ✔ Docs pass           1h   [...]
 *
 * Every live run, then the 10 most recent finished ones. A row holds two
 * controls: its open target, and "..." with Show or Hide steps and the run's
 * own controls. Clicking a row opens the run's detail (STEPS tree + the selected
 * step's own chat) in the panel; the in-chat run card opens the same detail
 * through `kasSelection`.
 *
 * With no KAS runs it renders only the Crew content it wraps, so a chat
 * without them reads exactly as before.
 */
import { useState, type ReactNode } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'

import type { KasRunRow } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { timeAgo } from '../../../utils/timeAgo'
import { approvalsFor, isTerminalRun, needsAttention, RECENT_FINISHED_RUNS, runTitle, splitRuns, twinMarks } from './kasModel'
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
  mark,
  onOpen,
  onOpenStep,
  defaultExpanded,
}: {
  row: KasRunRow
  /** What tells it from another run of the same title in the list (`twinMarks`). */
  mark?: string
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
          <span className="ml-auto text-[11px] text-muted tabular-nums shrink-0">{ageOf(row)}</span>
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
          <KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={(nodeId, path) => onOpenStep?.(nodeId, path)} row={row} />
        </div>
      ) : null}
    </li>
  )
}

function KasChatRunsInner({ slotKey, coversChat, children }: KasChatRunsProps) {
  const state = useKasState(true)
  const listed = useKasChatRuns(slotKey, true)
  const [selection, setSelection] = useKasSelection(slotKey)
  const runs = runsOfChat(mergeRuns(state.data?.runs ?? [], listed.data?.runs), slotKey)
  const approvals = state.data?.approvals ?? []
  const selected = selection ? runs.find(r => r.workflowId === selection.workflowId) : undefined

  if (selected && selection) {
    return (
      <KasRunDetail
        key={selected.workflowId}
        row={selected}
        approvals={approvalsFor(approvals, selected.workflowId)}
        questions={state.data?.questions ?? []}
        slotKey={slotKey}
        coversChat={coversChat}
        selectedNodeId={selection.nodeId}
        selectedPath={selection.path}
        onSelectStep={(nodeId, path) => setSelection({ workflowId: selected.workflowId, nodeId, path })}
        onBack={() => setSelection(null)}
      />
    )
  }

  // The live state, or the chat's run history that holds its earlier runs: a
  // failed read of either leaves the list short, so it is named, not shown as none.
  const readError = state.isError ? state.error : listed.isError ? listed.error : null
  const readFailure = readError ? (
    <ErrorNotice
      title={i18nT('apps.workflows.kas.runs_read_failed')}
      message={readError instanceof Error ? readError.message : String(readError)}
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

/** In progress / Completed sections, each with a count, an empty sentence, and
 *  a "Load more" for finished runs past the window (gap 22). */
function KasRunSections({
  runs,
  onOpen,
  onOpenStep,
}: {
  runs: readonly KasRunRow[]
  onOpen: (workflowId: string) => void
  onOpenStep: (workflowId: string, nodeId: string, path: string) => void
}) {
  const { live, done } = splitRuns(runs)
  const marks = twinMarks(runs)
  const [limit, setLimit] = useState(RECENT_FINISHED_RUNS)
  const doneShown = done.slice(0, limit)
  const remaining = done.length - doneShown.length
  const renderRow = (row: KasRunRow, soleLive: boolean) => (
    <KasRunRowCompact
      key={row.workflowId}
      row={row}
      mark={marks.get(row.workflowId)}
      defaultExpanded={soleLive}
      onOpen={() => onOpen(row.workflowId)}
      onOpenStep={(nodeId, path) => onOpenStep(row.workflowId, nodeId, path)}
    />
  )
  return (
    <section className="flex flex-col gap-2" data-testid="kas-chat-runs">
      <div data-testid="kas-section-live">
        <SectionHeading label={i18nT('apps.workflows.kas.section_in_progress')} count={live.length} />
        {live.length === 0 ? (
          <p className="m-0 px-1.5 py-1 text-[11.5px] text-muted">{i18nT('apps.workflows.kas.nothing_running')}</p>
        ) : (
          <ul className="m-0 p-0 list-none flex flex-col" aria-label={i18nT('apps.workflows.kas.section_in_progress')}>
            {live.map(row => renderRow(row, live.length === 1))}
          </ul>
        )}
      </div>
      <div data-testid="kas-section-done">
        <SectionHeading label={i18nT('apps.workflows.kas.section_completed')} count={done.length} />
        {done.length === 0 ? (
          <p className="m-0 px-1.5 py-1 text-[11.5px] text-muted">{i18nT('apps.workflows.kas.nothing_finished')}</p>
        ) : (
          <>
            <ul className="m-0 p-0 list-none flex flex-col" aria-label={i18nT('apps.workflows.kas.section_completed')}>
              {doneShown.map(row => renderRow(row, false))}
            </ul>
            {remaining > 0 ? (
              <Btn
                type="button"
                className="inline-block mt-1 ml-1.5 p-0 border-0 rounded-none text-[11.5px] text-accent hover:underline hover:bg-transparent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
                onClick={() => setLimit(l => l + RECENT_FINISHED_RUNS)}
                data-testid="kas-load-more"
              >
                {i18nT('apps.workflows.kas.load_more', { count: remaining })}
              </Btn>
            ) : null}
          </>
        )}
      </div>
    </section>
  )
}

function SectionHeading({ label, count }: { label: string; count: number }) {
  return (
    <p className="m-0 px-1.5 py-1 text-[10.5px] font-semibold uppercase tracking-wide text-muted" data-testid="kas-section-heading">
      {label} ({count})
    </p>
  )
}

interface KasChatRunsProps {
  slotKey: string
  /** The panel covers the chat's composer (`KasRunDetail`). */
  coversChat?: boolean
  /** The Crew runs below, told whether KAS runs were shown (so an empty state can stand down). */
  children: (hasKasRuns: boolean) => ReactNode
}

export function KasChatRuns({ slotKey, coversChat, children }: KasChatRunsProps) {
  return (
    <KasEngineGate fallback={children(false)}>
      <KasChatRunsInner slotKey={slotKey} coversChat={coversChat}>{children}</KasChatRunsInner>
    </KasEngineGate>
  )
}
