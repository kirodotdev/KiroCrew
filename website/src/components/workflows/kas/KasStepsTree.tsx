/**
 * The steps tree of a KAS run (or of a proposed plan), drawn in aligned
 * columns: each row's status glyph in the first column, so every glyph sits on
 * one vertical line, then the step's name after its tree lines (`kasTreeRows`),
 * then what the row is (a step's `model · effort` in grey, after its agent in
 * the accent colour on a plan preview's row only, a watch, a loop's passes, a
 * parallel, a branch, an included workflow) in a column of its own, and the row's duration at the right. A
 * loop or a parallel has no fold of its own; an included workflow is one row
 * that opens to its steps. A watch that runs, and a group that only watches
 * keep busy, draw a still hourglass (`nodeDisplayStatus`). The selected step
 * carries an accent bar and a looped step an iteration pager `‹ n/m ›` that
 * switches which instance the chat below shows.
 *
 * Given the live run (`row`) a failed step's row offers Retry when KAS allows
 * it, and rows say which step needs the person and which is only paused. No row
 * offers Stop: the run's one Stop sits at the top right of its card or view.
 */
import { createContext, useContext, useState, type ReactNode } from 'react'
import { ChevronLeft, ChevronRight, Eye, GitBranch, RotateCw, Split, Workflow } from 'lucide-react'

import type { KasNodeDescriptor, KasRunNode, KasRunRow } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { fmtElapsed } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import {
  includeMemberLabel,
  includeStepCount,
  isTerminalRun,
  loopIterationCount,
  nodeDisplayStatus,
  nodeWaitLabel,
  stepDurationMs,
  stepIterationInstances,
  stepNeedsYou,
  watchOutcomeLabel,
} from './kasModel'
import { KasStepGlyph, stepStatusLabel } from './KasRunBits'
import { KasTreeStepControls, type KasTreeStepRetryParts } from './KasParityControls'
import { planTreeRows, type KasTreeLane, type KasTreeRow } from './kasTreeRows'

/** A step row's secondary line: a status, or a failure drawn as the error notice. */
type StepSecondary =
  | { failure?: false; text: string; warn: boolean; testid: string }
  | { failure: true; title?: string; text: string; testid: string }

/** A finished node's duration, e.g. `2m 10s`, or null while it runs or when KAS
 *  carries no timing for it. */
function nodeDuration(node: KasRunNode): string | null {
  if (!node.endedAt) return null
  const ms = stepDurationMs(node, 0)
  return ms != null ? fmtElapsed(ms, { wholeSeconds: true }) : null
}

/** The run a tree belongs to, so its rows can offer Retry and say which step
 *  needs the person. Null for a plan preview. */
const TreeRunContext = createContext<KasRunRow | null>(null)

/**
 * The columns every row shares (each row is a subgrid of them): status glyph,
 * name, what the row is, duration, and the row's own controls. The name takes
 * the width it needs and the info column what is left, so the info is cut first;
 * a failed step's reason takes a line of its own under them, wrapped.
 */
const TREE_COLUMNS = 'grid grid-cols-[20px_minmax(0,max-content)_1fr_auto_auto]'

/** A `Btn` drawn as a row of the tree: the row's own columns, no box, a wash
 *  under the pointer. */
const ROW_BUTTON = 'items-stretch gap-0 border-0 p-0 hover:bg-bg-hover transition-none active:scale-100'

export function KasStepsTree({
  nodes,
  selectedPath,
  onSelect,
  row = null,
  label,
}: {
  nodes: readonly KasRunNode[]
  selectedPath: string | null
  /** Opens a step's own chat; null on a surface with nowhere to open it, where
   *  no row is a button. */
  onSelect: ((nodeId: string, path: string) => void) | null
  /** The live run: enables its per-step controls. Omit for a plan preview. */
  row?: KasRunRow | null
  /** The list's accessible name; "Steps" by default. */
  label?: string
}) {
  // The included workflows the reader opened, by path; each starts closed.
  const [openIncludes, setOpenIncludes] = useState<ReadonlySet<string>>(() => new Set())
  if (nodes.length === 0) {
    return <p className="m-0 text-[12px] text-muted">{i18nT('apps.workflows.kas.no_steps')}</p>
  }
  const toggleInclude = (path: string) =>
    setOpenIncludes(prev => {
      const next = new Set(prev)
      if (next.has(path)) next.delete(path)
      else next.add(path)
      return next
    })
  const rows = planTreeRows(nodes).filter(r => r.includePath.every(path => openIncludes.has(path)))
  return (
    <TreeRunContext.Provider value={row}>
      <div className="min-w-0">
        <ul
          className={`${TREE_COLUMNS} m-0 p-0 list-none text-[12px] text-text`}
          aria-label={label ?? i18nT('apps.workflows.kas.steps')}
          data-testid="kas-steps-tree"
        >
          {rows.map(treeRow => (
            <TreeRow
              key={`${treeRow.kind}:${treeRow.node.path}`}
              treeRow={treeRow}
              selectedPath={selectedPath}
              onSelect={onSelect}
              includeOpen={openIncludes.has(treeRow.node.path)}
              onToggleInclude={toggleInclude}
            />
          ))}
        </ul>
        {row && row.queuedSteps.length > 0 ? <QueuedSteps queued={row.queuedSteps} /> : null}
      </div>
    </TreeRunContext.Provider>
  )
}

/** The pending replacement plan: KAS has a queued `update_workflow`
 *  this run will apply. Drawn as muted "queued" rows after the live tree. */
function QueuedSteps({ queued }: { queued: readonly KasNodeDescriptor[] }) {
  return (
    <div className="mt-1 pt-1 border-t border-dashed border-border" data-testid="kas-queued-steps">
      <p className="m-0 px-1.5 text-[10.5px] font-semibold uppercase tracking-wide text-muted">
        {i18nT('apps.workflows.kas.queued_plan')}
      </p>
      <ul className="m-0 p-0 list-none flex flex-col gap-px">
        {queued.map((node, i) => (
          <li
            key={node.id || i}
            className="flex items-center gap-1.5 rounded px-1.5 py-1 text-[12px] text-muted italic"
            data-testid="kas-queued-step"
          >
            <KasStepGlyph status="pending" />
            {/* `pr-0.5`: room for the italic lean of the last letter, which `truncate` would clip. */}
            <span className="truncate min-w-0 pr-0.5">{node.label || node.id}</span>
            {/* A queued step has no step chat yet: its agent stays beside the name. */}
            {node.agent ? (
              <span className="truncate min-w-0 pr-0.5 text-[11px]" data-testid="kas-queued-step-agent">
                {node.agent}
              </span>
            ) : null}
            <span className="ml-auto shrink-0 rounded px-1.5 py-px text-[10px] bg-bg-hover border border-border not-italic">
              {i18nT('apps.workflows.kas.queued_badge')}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** One indent column's tree line: a vertical line (whole, or ending at the row's
 *  middle) and a stub into the row, as `KasTreeLane` names them. */
function Lane({ lane }: { lane: KasTreeLane }) {
  const spine = lane.startsWith('b-')
  const ends = lane.endsWith('elbow')
  const stub = ends || lane.endsWith('tee')
  return (
    <span className="relative w-[18px] shrink-0 self-stretch" aria-hidden="true" data-lane={lane}>
      {lane === 'empty' ? null : (
        <span className={`absolute top-0 ${ends ? 'h-1/2' : 'bottom-0'} ${spine ? 'left-[4px] w-[2px]' : 'left-[5px] w-px'} bg-border`} />
      )}
      {stub ? <span className="absolute top-1/2 left-[5px] right-[3px] h-px bg-border" /> : null}
    </span>
  )
}

/** The iteration pager on the selected looped step: `‹ n/m ›`, switching which
 *  instance the chat below shows. Shown only when the step ran more than once.
 *  It sits beside the row, whose own button cannot hold buttons. */
function IterationPager({
  instances,
  index,
  onSelect,
}: {
  instances: readonly KasRunNode[]
  index: number
  onSelect: (nodeId: string, path: string) => void
}) {
  const go = (to: number) => {
    const target = instances[to]
    if (target) onSelect(target.id, target.path)
  }
  return (
    <span className="flex items-center gap-0.5 shrink-0 text-[11px] text-muted tabular-nums" data-testid="kas-iteration-pager">
      <Btn
        type="button"
        className="items-stretch p-0 border-0 rounded-none bg-transparent hover:bg-transparent text-muted hover:text-text transition-none active:scale-100 disabled:opacity-40 disabled:cursor-default"
        onClick={() => go(index - 1)}
        disabled={index <= 0}
        aria-label={i18nT('apps.workflows.kas.iteration_prev')}
      >
        <ChevronLeft size={12} aria-hidden="true" />
      </Btn>
      <span aria-label={i18nT('apps.workflows.kas.iteration_position', { n: index + 1, max: instances.length })}>
        {index + 1}/{instances.length}
      </span>
      <Btn
        type="button"
        className="items-stretch p-0 border-0 rounded-none bg-transparent hover:bg-transparent text-muted hover:text-text transition-none active:scale-100 disabled:opacity-40 disabled:cursor-default"
        onClick={() => go(index + 1)}
        disabled={index >= instances.length - 1}
        aria-label={i18nT('apps.workflows.kas.iteration_next')}
      >
        <ChevronRight size={12} aria-hidden="true" />
      </Btn>
    </span>
  )
}

/** The first column: the status glyph and the status a screen reader hears. A
 *  selected row's accent bar sits on its left edge. */
function StatusCell({ status, spoken, selected = false }: { status: string; spoken: string; selected?: boolean }) {
  return (
    <span className={`flex items-center justify-center min-h-[22px] border-l-2 ${selected ? 'border-l-accent' : 'border-l-transparent'}`}>
      <KasStepGlyph status={status} />
      <span className="sr-only">{spoken}</span>
    </span>
  )
}

/** The second column: the row's tree lines, then its name. */
function NameCell({ lanes, children }: { lanes: readonly KasTreeLane[]; children: ReactNode }) {
  return (
    <span className="flex items-stretch min-w-0 min-h-[22px] pr-4 font-mono text-[11.5px]">
      {lanes.map((lane, i) => (
        <Lane key={i} lane={lane} />
      ))}
      <span className="flex items-center gap-1 min-w-0">{children}</span>
    </span>
  )
}

/** The third column: what the row is, in grey unless it names an agent. */
function InfoCell({ children }: { children?: ReactNode }) {
  return <span className="flex items-center gap-1.5 min-w-0 pr-3 text-[11.5px] text-muted">{children}</span>
}

/** The tree line that goes on beside a row's second line, for a lane that ends
 *  or turns at its first. */
const LANE_BELOW: Partial<Record<KasTreeLane, KasTreeLane>> = {
  tee: 'through',
  'b-tee': 'b-through',
  'fork-tee': 'p-through',
  elbow: 'empty',
  'b-elbow': 'empty',
  'fork-elbow': 'empty',
}

/** The fourth column: the row's duration, at the right. */
function DurationCell({ node }: { node: KasRunNode }) {
  const duration = nodeDuration(node)
  return (
    <span className="flex items-center justify-end pl-2 pr-1 tabular-nums text-[11px] text-muted">
      {duration ? <span data-testid="kas-step-duration">{duration}</span> : null}
    </span>
  )
}

/** A step's `model · effort` (grey), after its agent (accent) on a plan
 *  preview's row only. A run's row leaves the agent out: a reader takes it for
 *  the step's name, and the step's chat names it. A plan preview has no step
 *  chat, and the person approving the plan needs to see which agent each step
 *  runs. An `auto` model names no model, so it is left out as the step chat
 *  leaves it. */
function StepMeta({ node }: { node: KasRunNode }) {
  const run = useContext(TreeRunContext)
  const agent = run ? null : node.agent
  const model = [node.model && node.model !== 'auto' ? node.model : null, node.effort].filter(Boolean).join(' · ')
  if (!agent && !model) return null
  return (
    <span className="flex items-center gap-1.5 min-w-0" data-testid="kas-step-meta">
      {agent ? (
        // `pr-0.5` with `truncate`: an italic glyph leans past its own advance
        // width, and `overflow: hidden` clips that lean off the last letter.
        <span className="min-w-0 truncate pr-0.5 italic font-medium text-accent" data-testid="kas-step-agent">
          {agent}
        </span>
      ) : null}
      {model ? (
        <span className="min-w-0 truncate tabular-nums" data-testid="kas-step-model">
          {model}
        </span>
      ) : null}
    </span>
  )
}

/** What a group row is, in its info column: a loop's passes, a parallel, a
 *  branch, or an included workflow's step count. */
function GroupInfo({ treeRow }: { treeRow: KasTreeRow }) {
  const { node, kind } = treeRow
  if (kind === 'repeat') {
    const passes = loopIterationCount(node)
    const maxPasses = node.loop?.max ?? node.maxIterations ?? null
    if (passes != null) {
      return (
        <span className="flex items-center gap-0.5 tabular-nums shrink-0" data-testid="kas-loop-passes">
          <RotateCw size={11} className="shrink-0" aria-hidden="true" />
          {maxPasses != null ? `${passes}/${maxPasses}` : passes}
        </span>
      )
    }
    // A plan preview has run no passes yet: name the budget instead.
    return maxPasses != null ? (
      <span className="tabular-nums shrink-0" data-testid="kas-loop-max">
        {i18nT('apps.workflows.kas.max_iterations', { max: maxPasses })}
      </span>
    ) : null
  }
  if (kind === 'parallel' || kind === 'branch') {
    const Icon = kind === 'parallel' ? Split : GitBranch
    return (
      <span className="flex items-center gap-1 shrink-0" data-testid="kas-tree-kind" data-kind={kind}>
        <Icon size={11} className="shrink-0" aria-hidden="true" />
        {i18nT(kind === 'parallel' ? 'apps.workflows.kas.tree_parallel' : 'apps.workflows.kas.tree_branch')}
      </span>
    )
  }
  if (kind === 'include') {
    return (
      <span className="flex items-center gap-1 min-w-0" data-testid="kas-include-summary">
        <Workflow size={11} className="shrink-0" aria-hidden="true" />
        <span className="truncate">{i18nT('apps.workflows.kas.included_workflow_steps', { n: includeStepCount(node) })}</span>
      </span>
    )
  }
  return null
}

function TreeRow({
  treeRow,
  selectedPath,
  onSelect,
  includeOpen,
  onToggleInclude,
}: {
  treeRow: KasTreeRow
  selectedPath: string | null
  onSelect: ((nodeId: string, path: string) => void) | null
  includeOpen: boolean
  onToggleInclude: (path: string) => void
}) {
  const run = useContext(TreeRunContext)
  const { kind, node, lanes, loop, includeId } = treeRow
  const label = includeMemberLabel(node.label, includeId)

  if (kind !== 'step' && kind !== 'watch') {
    const status = nodeDisplayStatus(node)
    const cells = (
      <>
        <StatusCell status={status} spoken={stepStatusLabel(status)} />
        <NameCell lanes={lanes}>
          {kind === 'include' ? (
            <>
              <ChevronRight size={12} className={`shrink-0 text-muted transition-transform ${includeOpen ? 'rotate-90' : ''}`} aria-hidden="true" />
              <span className="sr-only">{i18nT('apps.workflows.kas.included_workflow')}</span>
            </>
          ) : null}
          <span className={`truncate min-w-0 ${kind === 'include' ? 'font-semibold' : 'font-medium'}`}>{label}</span>
        </NameCell>
        <InfoCell>
          <GroupInfo treeRow={treeRow} />
        </InfoCell>
        <DurationCell node={node} />
      </>
    )
    return (
      <li className="col-span-full grid grid-cols-subgrid">
        {kind === 'include' ? (
          <Btn
            type="button"
            className={`col-span-4 grid grid-cols-subgrid rounded text-left text-[12px] text-text ${ROW_BUTTON}`}
            onClick={() => onToggleInclude(node.path)}
            aria-expanded={includeOpen}
            title={node.include?.path || node.include?.recipe || undefined}
            data-testid="kas-include-group"
            data-status={status}
          >
            {cells}
          </Btn>
        ) : (
          <div className="col-span-4 grid grid-cols-subgrid" data-testid="kas-step-group" data-kind={kind} data-status={status}>
            {cells}
          </div>
        )}
      </li>
    )
  }

  // A loop-body step's realised instances, so the selected row shows a pager
  // and the row reflects whichever instance is selected (else the latest).
  const isWatch = kind === 'watch'
  const instances = loop ? stepIterationInstances(loop, node.id) : []
  const selectedIdx = instances.findIndex(inst => inst.path === selectedPath)
  const selected = selectedPath === node.path || selectedIdx >= 0
  const shown = selectedIdx >= 0 ? instances[selectedIdx] : node
  const pagerIndex = selectedIdx >= 0 ? selectedIdx : instances.length - 1

  const needsYou = run ? stepNeedsYou(run, shown) : false
  // A step row's second fact, in priority order. A step that
  // waits on the person reads "Needs you", the run's own word for it; one that
  // is only paused reads "Paused", though it still takes a reply. A retry
  // wait's reason and a failed step's reason are failures: the error notice,
  // titled by what happened, with Kiro Agent's reason as its message.
  const retryReason = shown.retryWait?.reason?.trim() || null
  const waitTag = nodeWaitLabel(shown)
  const watchLine = isWatch ? watchOutcomeLabel(shown) : null
  const secondary: StepSecondary | null = shown.retryWait
    ? retryReason
      ? { failure: true, title: i18nT('apps.workflows.kas.retry_wait_plain'), text: retryReason, testid: 'kas-step-retry-wait' }
      : { failure: true, text: i18nT('apps.workflows.kas.retry_wait_plain'), testid: 'kas-step-retry-wait' }
    : waitTag
      ? { text: waitTag, warn: true, testid: 'kas-step-wait' }
      : needsYou
        ? { text: i18nT('apps.workflows.kas.state_needs_you'), warn: true, testid: 'kas-step-waiting' }
        : run && !isTerminalRun(run) && shown.status === 'paused'
          ? { text: stepStatusLabel(shown.status), warn: false, testid: 'kas-step-paused' }
          : watchLine
            ? { text: watchLine, warn: false, testid: 'kas-watch-outcome' }
            : shown.reason && shown.status === 'failed'
              ? { failure: true, title: i18nT('apps.workflows.kas.state_failed'), text: shown.reason, testid: 'kas-step-reason' }
              : shown.reason
                ? { text: shown.reason, warn: false, testid: 'kas-step-reason' }
                : null
  // A failure with Kiro Agent's reason takes a line of its own under the name.
  // A retry wait's title is a sentence, so its reason goes below that: beside
  // it, a narrow card has no room left for the reason.
  const reason = secondary?.failure && secondary.title ? secondary : null
  const cells = (
    <>
      <StatusCell status={nodeDisplayStatus(shown)} spoken={needsYou ? i18nT('apps.workflows.kas.state_needs_you') : stepStatusLabel(nodeDisplayStatus(shown))} selected={selected} />
      <NameCell lanes={lanes}>
        <span className={`truncate min-w-0 ${shown.status === 'aborted' || shown.status === 'skipped' ? 'text-muted' : ''}`}>{label}</span>
      </NameCell>
      <InfoCell>
        {isWatch ? (
          <span
            className="flex items-center gap-1 shrink-0"
            data-testid="kas-watch-marker"
            title={i18nT('apps.workflows.kas.watch_marker')}
          >
            <Eye size={11} className="shrink-0" aria-hidden="true" />
            {i18nT('apps.workflows.kas.tree_watch')}
          </span>
        ) : (
          <StepMeta node={shown} />
        )}
        {shown.replacementPending ? (
          <span className="shrink-0 rounded px-1.5 py-px text-[10px] bg-bg-hover border border-border" data-testid="kas-will-replace">
            {i18nT('apps.workflows.kas.will_be_replaced')}
          </span>
        ) : null}
        {secondary?.failure && !reason ? (
          <span className="shrink-0" data-testid={secondary.testid}>
            <ErrorNotice message={secondary.text} variant="inline" impact="minor" />
          </span>
        ) : secondary && !secondary.failure ? (
          <span className={`truncate min-w-0 ${secondary.warn ? 'text-warn-text' : ''}`} data-testid={secondary.testid}>
            {secondary.text}
          </span>
        ) : null}
      </InfoCell>
      <DurationCell node={shown} />
      {reason ? (
        <span className="col-start-2 col-span-3 flex items-stretch min-w-0 pr-2">
          {lanes.map((lane, i) => (
            <Lane key={i} lane={LANE_BELOW[lane] ?? lane} />
          ))}
          <span className="min-w-0 pb-1" data-testid={reason.testid}>
            {/* No hand-off: every surface that draws this tree holds a draft
                beside it (see KasTreeStepControls). */}
            <ErrorNotice
              title={reason.title}
              message={reason.text}
              variant="inline"
              impact="minor"
              messagePlacement={shown.retryWait ? 'below' : 'beside'}
              className={`max-w-full [&>*]:self-start ${shown.retryWait ? '' : '[&>strong]:shrink-0'}`}
              messageClassName="line-clamp-6"
              messageTooltip={reason.text}
            />
          </span>
        </span>
      ) : null}
    </>
  )
  const rowClass = `col-span-4 grid grid-cols-subgrid rounded text-left text-[12px] ${selected ? 'bg-accent-subtle text-text-strong' : 'text-text'}`
  // The row's last cell (the iteration pager, the Retry button), then a
  // refused retry's message on a line of its own across the whole tree, so the
  // message never squeezes the row's cells.
  const lastCell = ({ control, failure }: KasTreeStepRetryParts) => (
    <>
      <span className="flex items-center gap-1 min-w-0">
        {selected && onSelect && instances.length > 1 ? <IterationPager instances={instances} index={pagerIndex} onSelect={onSelect} /> : null}
        {control}
      </span>
      {failure ? <div className="col-span-full pl-5 pb-1">{failure}</div> : null}
    </>
  )
  return (
    <li className="col-span-full grid grid-cols-subgrid">
      {shown.sessionId && onSelect ? (
        <Btn
          type="button"
          className={`${rowClass} ${ROW_BUTTON}`}
          onClick={() => onSelect(shown.id, shown.path)}
          aria-current={selected ? 'true' : undefined}
          data-testid="kas-tree-step"
          data-status={shown.status}
        >
          {cells}
        </Btn>
      ) : (
        <div className={rowClass} aria-current={selected ? 'true' : undefined} data-testid="kas-tree-step" data-status={shown.status}>
          {cells}
        </div>
      )}
      {run ? (
        <KasTreeStepControls row={run} node={shown} label={label}>
          {lastCell}
        </KasTreeStepControls>
      ) : (
        lastCell({ control: null, failure: null })
      )}
    </li>
  )
}
