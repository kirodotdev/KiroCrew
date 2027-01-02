/**
 * The chat's workflow dock: when one chat has several live KAS runs at once,
 * they gather above the composer, collapsed by default, in one of two shapes
 * (a device-local display preference, Settings > Developer > Feature Previews):
 *
 *   stack     the run that needs you most in front, the others peeking out
 *             above it as card edges ("+2 more"); a click spreads them out.
 *   combined  one card for all of them: "3 workflows · 1 needs you",
 *             summed steps, a shared progress bar; a click expands to rows.
 *
 * Opening and closing is one animated element: the dock is anchored to the
 * composer, so the card that holds the toggle (the front card, or the combined
 * card's summary line) stays where it is and the hidden runs unfold above it,
 * the most urgent nearest to it. The toggle therefore stays under the pointer
 * that clicked it, and no row's Stop takes its place. Under
 * `prefers-reduced-motion` the dock lands on the same end state with no motion.
 *
 * A single live run draws here only when the transcript holds no card for it:
 * a run the chat's model started has its own compact card there, while one
 * `/workflow-run` or a launch form started has only its Started row, so the
 * dock shows it as one card with its line and controls. Each row opens that
 * run in the side panel, where its approvals, questions and step chats are
 * answered. A row holds two controls, that open target and "...", which holds
 * the run's own; the stack's toggle has its own line under the front card's row.
 *
 * With Kiro Workflows turned off while a run goes on, the dock keeps the run
 * with Stop alone until it ends (`useKasLiveRuns`); its row opens nothing, as
 * the Workflows tab shows no run then.
 */
import { useMemo, useState, type ReactNode } from 'react'
import { AnimatePresence, motion, type Transition } from 'framer-motion'
import { ChevronDown, ChevronUp } from 'lucide-react'

import { isPermissionRefusal } from '../../../api/apiError'
import type { KasRunRow } from '../../../api/client'
import { useAnsweredReadError } from '../../../app-sdk/useEmbedStatus'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { COMPOSER_ROW_SPRING } from '../../../components/chat-input/ComposerSizer'
import { useReducedMotion } from '../../../hooks/useReducedMotion'
import { useAppDispatch, useAppSelector } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { fmtElapsed } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { dockRuns, dockSummary, liveStatusLine, liveStepProgress, needsAttention, runBadge, runElapsedMs, runStartedAt, runTitle, twinMarks } from './kasModel'
import { runsOfChat } from './KasChatRuns'
import { extractKasWorkflowId } from './kasChatParts'
import { KasRunStatusIcon, useNow } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import { setKasSelection } from './kasSelection'
import { mergeRuns, useKasChatRuns, useKasDockMode, useKasLiveRuns, useKasState, KAS_STATE_KEY, type KasDockMode } from './useKasWorkflows'

/** How many card edges peek out above the front card of a collapsed stack. */
const STACK_PEEK = 2
/** How much of each card edge shows above the one in front of it, in px. */
const PEEK_STEP = 5
/** The hidden runs' rows, folded away behind the card that holds the toggle. */
const FOLDED = { height: 0, opacity: 0 }
/** The same rows unfolded at their natural height. */
const UNFOLDED = { height: 'auto', opacity: 1 }

/**
 * The open and close: the composer's own row spring, so the dock above it moves
 * like the composer does; with reduced motion, no motion at all.
 */
function dockTransition(reduced: boolean): Transition {
  return reduced ? { duration: 0 } : COMPOSER_ROW_SPRING
}

/**
 * The runs the toggle hides, unfolding above the card that holds it. The clip
 * is bottom-aligned, so the row nearest that card shows first as it opens and
 * last as it closes, and it is `overflow: clip` rather than `hidden`: a hidden
 * box keeps a scroll position that a focused button could move.
 */
function Unfold({ open, reduced, children }: { open: boolean; reduced: boolean; children: ReactNode }) {
  return (
    <AnimatePresence initial={false}>
      {open ? (
        <motion.div
          key="unfold"
          className="flex flex-col justify-end"
          style={{ overflow: 'clip' }}
          initial={reduced ? false : FOLDED}
          animate={UNFOLDED}
          exit={reduced ? undefined : FOLDED}
          transition={dockTransition(reduced)}
          data-testid="kas-dock-unfold"
        >
          <div className="shrink-0">{children}</div>
        </motion.div>
      ) : null}
    </AnimatePresence>
  )
}

const ROW_LINE = 'flex-1 min-w-0 flex items-center gap-2 p-0 border-0 rounded text-left text-[length:inherit] text-text'

/**
 * One run's line in the dock. Its open target takes one of the row's two
 * places, so all the run's controls sit under its "..." menu. With `stopOnly`
 * (the switch is off) that menu holds Stop, and the line opens nothing: a second
 * line says why. `mark` tells the row from another run of the same title.
 */
function DockRow({ row, mark, slotKey, now, stopOnly }: { row: KasRunRow; mark: string | undefined; slotKey: string; now: number; stopOnly: boolean }) {
  const dispatch = useAppDispatch()
  const title = runTitle(row)
  const badge = runBadge(row)
  const live = liveStatusLine(row)
  const progress = liveStepProgress(row)
  const elapsed = runElapsedMs(row, now)
  const { controls, failure: controlFailure } = useKasRunControls(row, { buttons: 0, stopOnly, mark })
  const open = () => {
    setKasSelection(slotKey, { workflowId: row.workflowId })
    dispatch(openActivityToTab('workflows'))
  }
  const line = (
    <>
      <KasRunStatusIcon display={row.controls.display} attention={needsAttention(row)} size={13} />
      <span className="font-medium text-[12.5px] text-text-strong truncate min-w-0 max-w-[40%]">{title}</span>
      {mark ? <span className="shrink-0 text-[11px] text-muted tabular-nums" data-testid="kas-run-mark">{mark}</span> : null}
      <span className="sr-only">{badge.label}</span>
      {live ? (
        <span className={`text-[12px] truncate min-w-0 ${live.kind === 'blocking' ? 'text-warn-text' : 'text-muted'}`}>{live.text}</span>
      ) : null}
      <span className="ml-auto shrink-0 text-[11px] text-muted tabular-nums">
        {[
          progress ? i18nT('apps.workflows.kas.step_progress', { done: progress.done, total: progress.total }) : null,
          elapsed != null ? fmtElapsed(elapsed, { wholeSeconds: true }) : null,
        ]
          .filter(Boolean)
          .join(' · ')}
      </span>
    </>
  )
  return (
    <div className="flex flex-wrap items-center gap-2 px-3 py-1.5 min-w-0" data-testid="kas-dock-row" data-workflow-id={row.workflowId}>
      {stopOnly ? (
        <div className={ROW_LINE}>{line}</div>
      ) : (
        <Btn
          type="button"
          className={`${ROW_LINE} hover:bg-transparent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent`}
          onClick={open}
          aria-label={i18nT('apps.workflows.kas.open_run_in_panel', { name: mark ? `${title} · ${mark}` : title })}
        >
          {line}
        </Btn>
      )}
      {controls}
      {stopOnly ? (
        <p className="m-0 basis-full text-[11.5px] text-muted" data-testid="kas-dock-off-note">{i18nT('apps.workflows.kas.workflows_off_note')}</p>
      ) : null}
      {/* Hand-off on: the composer beneath persists its draft per chat, and
          the dock holds none. */}
      <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={controlFailure} variant="inline" askAgent className="basis-full" testId="kas-control-error" />
    </div>
  )
}

/** The combined card's summary line: "3 workflows · 1 needs you". */
export function dockHeadline(count: number, needsYou: number): string {
  const head = i18nT('apps.workflows.kas.dock_workflows', { count })
  return needsYou > 0 ? `${head} · ${i18nT('apps.workflows.kas.dock_needs_you', { count: needsYou })}` : head
}

/**
 * The dock for `runs`. `carded` names the runs whose card the transcript
 * already draws (`run_workflow` rows); a single live run among them draws
 * nothing here.
 */
export function KasChatDockView({
  runs,
  slotKey,
  mode,
  carded = new Set<string>(),
  stopOnly = false,
  defaultExpanded = false,
}: {
  runs: readonly KasRunRow[]
  slotKey: string
  mode: KasDockMode
  carded?: ReadonlySet<string>
  /** Workflows off, runs still going: Stop alone, and no row opens its run. */
  stopOnly?: boolean
  defaultExpanded?: boolean
}) {
  const [expanded, setExpanded] = useState(defaultExpanded)
  const reduced = useReducedMotion()
  const live = dockRuns(runs)
  const single = live.length === 1 && !carded.has(live[0].workflowId)
  // The clock ticks only while the dock is drawn.
  const now = useNow(live.length >= 2 || single)
  if (single) {
    return (
      <section className="flex flex-col" aria-label={i18nT('apps.workflows.kas.dock_label')} data-testid="kas-dock" data-mode="single">
        <div className="rounded-lg border border-border bg-bg-elevated shadow-sm min-w-0" data-testid="kas-dock-holder">
          <DockRow key={live[0].workflowId} row={live[0]} mark={undefined} slotKey={slotKey} now={now} stopOnly={stopOnly} />
        </div>
      </section>
    )
  }
  if (live.length < 2) return null
  const marks = twinMarks(live)
  const summary = dockSummary(live)
  const headline = dockHeadline(summary.count, summary.needsYou)
  const start = live.reduce<number | null>((min, r) => {
    const ms = Date.parse(runStartedAt(r) ?? '')
    return Number.isFinite(ms) && (min == null || ms < min) ? ms : min
  }, null)
  const toggleLabel = expanded ? i18nT('apps.workflows.kas.dock_collapse') : i18nT('apps.workflows.kas.dock_expand')
  const toggleExpanded = () => setExpanded(v => !v)

  if (mode === 'combined') {
    // The summary line and its progress bar stay put at the bottom of the card;
    // the rows unfold above them.
    return (
      <section
        className="rounded-lg border border-border bg-bg-elevated text-text overflow-hidden"
        aria-label={i18nT('apps.workflows.kas.dock_label')}
        data-testid="kas-dock"
        data-mode="combined"
        data-expanded={expanded ? 'true' : 'false'}
      >
        <Unfold open={expanded} reduced={reduced}>
          <div className="flex flex-col divide-y divide-border border-b border-border" data-testid="kas-dock-rows">
            {[...live].reverse().map(row => (
              <DockRow key={row.workflowId} row={row} mark={marks.get(row.workflowId)} slotKey={slotKey} now={now} stopOnly={stopOnly} />
            ))}
          </div>
        </Unfold>
        <div className="flex items-center gap-2 px-3 py-1.5 min-w-0" data-testid="kas-dock-holder">
          <Btn
            type="button"
            className="flex-1 min-w-0 flex items-center gap-2 p-0 border-0 rounded text-left text-[length:inherit] text-text hover:bg-transparent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            onClick={toggleExpanded}
            aria-expanded={expanded}
            data-testid="kas-dock-combined-head"
          >
            <KasRunStatusIcon display="running" attention={summary.needsYou > 0} size={13} />
            <span className={`font-semibold text-[12.5px] truncate min-w-0 ${summary.needsYou > 0 ? 'text-warn-text' : 'text-text-strong'}`}>{headline}</span>
            <span className="ml-auto shrink-0 text-[11px] text-muted tabular-nums">
              {[
                summary.stepsTotal > 0 ? i18nT('apps.workflows.kas.dock_steps', { done: summary.stepsDone, total: summary.stepsTotal }) : null,
                start != null ? fmtElapsed(Math.max(0, now - start), { wholeSeconds: true }) : null,
              ]
                .filter(Boolean)
                .join(' · ')}
            </span>
          </Btn>
          <Btn
            type="button"
            className="shrink-0 gap-1 px-1.5 py-1 border-0 rounded text-[11.5px] text-muted hover:text-text-strong hover:bg-transparent transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            onClick={toggleExpanded}
            aria-expanded={expanded}
            aria-label={toggleLabel}
            title={toggleLabel}
            data-testid="kas-dock-toggle"
          >
            {expanded ? <ChevronUp size={13} aria-hidden="true" /> : <ChevronDown size={13} aria-hidden="true" />}
          </Btn>
        </div>
        {summary.stepsTotal > 0 ? (
          <div
            className="h-[3px] bg-bg-hover"
            role="progressbar"
            aria-label={i18nT('apps.workflows.kas.dock_progress')}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={summary.progressPct}
          >
            <div className="h-full bg-accent" style={{ width: `${summary.progressPct}%` }} />
          </div>
        ) : null}
      </section>
    )
  }

  // Stack: the front card stays at the bottom in both states. Collapsed, the
  // next cards peek out above it as edges; expanded, those edges fold away and
  // the cards they stood for unfold in their place, the next most urgent one
  // nearest the front card.
  const [top, ...rest] = live
  const peeks = Math.min(STACK_PEEK, rest.length)
  const transition = dockTransition(reduced)
  return (
    <section className="flex flex-col" aria-label={i18nT('apps.workflows.kas.dock_label')} data-testid="kas-dock" data-mode="stack" data-expanded={expanded ? 'true' : 'false'}>
      <Unfold open={expanded} reduced={reduced}>
        <div className="flex flex-col gap-1 pb-1">
          {/* Opaque like the cards: the dock floats over the transcript, which would show through. */}
          <div className="flex items-center gap-2 px-2 py-1 min-w-0 rounded-lg border border-border bg-bg-elevated" data-testid="kas-dock-stack-head">
            <span className="text-[11.5px] font-medium text-muted truncate min-w-0">{headline}</span>
          </div>
          {[...rest].reverse().map(row => (
            <div key={row.workflowId} className="rounded-lg border border-border bg-bg-elevated">
              <DockRow row={row} mark={marks.get(row.workflowId)} slotKey={slotKey} now={now} stopOnly={stopOnly} />
            </div>
          ))}
        </div>
      </Unfold>
      <AnimatePresence initial={false}>
        {!expanded && peeks > 0 ? (
          // The card edges behind the front card, one per hidden run (up to two),
          // each tucked under the one in front of it.
          <motion.div
            key="peeks"
            aria-hidden="true"
            className="relative shrink-0"
            initial={reduced ? false : FOLDED}
            animate={{ height: peeks * PEEK_STEP, opacity: 1 }}
            exit={reduced ? undefined : FOLDED}
            transition={transition}
          >
            {Array.from({ length: peeks }, (_, i) => (
              <div
                key={i}
                className="absolute rounded-lg border border-border bg-bg-elevated"
                style={{ left: 8 * (i + 1), right: 8 * (i + 1), top: PEEK_STEP * (peeks - 1 - i), bottom: -12, zIndex: peeks - i, opacity: 1 - 0.25 * (i + 1) }}
                data-testid="kas-dock-peek"
              />
            ))}
          </motion.div>
        ) : null}
      </AnimatePresence>
      <div className="relative rounded-lg border border-border bg-bg-elevated shadow-sm min-w-0" style={{ zIndex: STACK_PEEK + 1 }} data-testid="kas-dock-holder">
        <DockRow key={top.workflowId} row={top} mark={marks.get(top.workflowId)} slotKey={slotKey} now={now} stopOnly={stopOnly} />
        {/* On its own line: the row above already holds its two controls. */}
        <Btn
          type="button"
          className="w-full grid justify-items-center items-stretch gap-0 rounded-t-none rounded-b-lg border-0 border-t border-border hover:border-border hover:bg-bg-hover px-2 py-0.5 text-[11px] text-muted hover:text-text-strong transition-none active:scale-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
          onClick={toggleExpanded}
          aria-expanded={expanded}
          aria-label={toggleLabel}
          title={toggleLabel}
          data-testid="kas-dock-toggle"
        >
          {/* Both faces share one grid cell, so the line keeps its height when it
              flips and the toggle stays under the pointer. */}
          <span
            className={`col-start-1 row-start-1 inline-flex items-center gap-1 transition-opacity motion-reduce:transition-none ${expanded ? 'opacity-0' : 'opacity-100'}`}
            aria-hidden="true"
            data-testid="kas-dock-toggle-more"
          >
            {i18nT('apps.workflows.kas.dock_more', { count: rest.length })}
            <ChevronDown size={12} aria-hidden="true" />
          </span>
          <span
            className={`col-start-1 row-start-1 inline-flex items-center justify-center transition-opacity motion-reduce:transition-none ${expanded ? 'opacity-100' : 'opacity-0'}`}
            aria-hidden="true"
          >
            <ChevronUp size={12} aria-hidden="true" />
          </span>
        </Btn>
      </div>
    </section>
  )
}

/**
 * The ids of the runs whose card `slotKey`'s transcript draws (its
 * `run_workflow` rows, as `transcriptRenderers` reads them), from the
 * transcript the page holds for that chat; none for a chat it does not hold.
 */
export function useTranscriptRunCards(slotKey: string): ReadonlySet<string> {
  const messages = useAppSelector(s => (s.chat.activeSlot === slotKey ? s.chat.messages : null))
  return useMemo(
    () => new Set((messages ?? []).map(m => extractKasWorkflowId(m)).filter((id): id is string => id !== null)),
    [messages],
  )
}

function KasChatDockInner({ slotKey, stopOnly }: { slotKey: string; stopOnly: boolean }) {
  const state = useKasState(true)
  // With the switch off only the live state is read: the listing asks Kiro
  // Agent for the chat's earlier runs, and only a run still going shows here.
  const listed = useKasChatRuns(slotKey, !stopOnly)
  const [mode] = useKasDockMode()
  const runs = runsOfChat(mergeRuns(state.data?.runs ?? [], listed.data?.runs), slotKey)
  const carded = useTranscriptRunCards(slotKey)
  // A state read that failed after an answer keeps that answer's rows. One that
  // never answered leaves the chat's runs unknown, and Stop with them, so the
  // dock says so. A refusal of this viewer (not the owner) is no failure.
  const readError = useAnsweredReadError(KAS_STATE_KEY.join('/'), state)
  if (readError && state.data === undefined && !isPermissionRefusal(readError) && dockRuns(runs).length === 0) {
    return (
      <ErrorNotice
        title={i18nT('apps.workflows.kas.runs_read_failed')}
        message={readError instanceof Error ? readError.message : String(readError)}
        impact="partial"
        read
        // Hand-off on: the composer beneath persists its draft per chat.
        askAgent
        actions={<Btn type="button" onClick={() => void state.refetch()}>{i18nT('pages.overview.workflowLibrary.retry')}</Btn>}
        testId="kas-dock-read-error"
      />
    )
  }
  // Keyed by chat: switching chats starts collapsed again.
  return <KasChatDockView key={slotKey} runs={runs} slotKey={slotKey} mode={mode} carded={carded} stopOnly={stopOnly} />
}

/**
 * Above the composer of `slotKey`'s chat; draws nothing when no run is shown
 * (`useKasLiveRuns`), with no live run, or with one live run whose card the
 * transcript draws.
 */
export function KasChatDock({ slotKey }: { slotKey: string | null | undefined }) {
  const { shown, stopOnly } = useKasLiveRuns()
  if (!slotKey || !shown) return null
  return <KasChatDockInner slotKey={slotKey} stopOnly={stopOnly} />
}
