import { useEffect, useMemo, memo, useState } from 'react'
import { Workflow, Loader2, CheckCircle2, AlertCircle, ChevronDown } from 'lucide-react'
import { useAppSelector, useAppDispatch } from '../../store'
import { clearWorkflowRun, isTerminalWorkflowStatus, reconcileWorkflowRuns } from '../../store/chatSlice'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import type { WorkflowRunProgress } from '../../store/chatSlice'
import WorkflowRunTree from '../../components/workflows/WorkflowRunTree'
import WorkflowSourcePanel from '../../components/workflows/WorkflowSourcePanel'
import { useRunSnapshot } from '../../components/workflows/useRunSnapshot'
import { runBelongsToSlot } from '../../components/workflows/runModel'
import { slotRowByKey } from '../../store/slotIndex'
import ErrorNotice from '../../components/ErrorNotice'
import { Glass } from '../../components/Glass'

import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
const EMPTY_RUNS: Record<string, WorkflowRunProgress> = {}
// How long a finished/failed/cancelled run lingers before being dropped.
const TERMINAL_LINGER_MS = 4000

/** Compact dynamic-workflow run indicator above the chat input. Mirrors
 *  SubagentProgressBar's style and placement: shows the run name, current
 *  phase, and the most recent narrator log line for any RUNNING workflow.
 *  Briefly shows ✓/✗ on terminal states, then drops the entry.
 *
 *  Each row is expandable: clicking toggles a hierarchical phase tree
 *  (powered by <WorkflowRunTree>) plus a "View source" / Edit / Rerun panel.
 *  The full run snapshot (with events + source) is fetched on expand and
 *  refreshed every ~2s while the run is still running. */
const WorkflowProgressBar = memo(function WorkflowProgressBar({ slot }: { slot: string | null }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const dispatch = useAppDispatch()
  const runs = useAppSelector(s => s.chat.workflowRuns ?? EMPTY_RUNS)
  const linkedSessionKey = useAppSelector(s => slotRowByKey(s.dashboard.slots, slot)?.linked_session_key || '')
  // Only show runs launched FROM this chat session — a run sticks to the chat
  // that triggered it, not every open chat. Runs without a session_key
  // (UI-launched) belong to no chat and only appear in the Workflows tab.
  const list = useMemo(
    () => Object.values(runs).filter(r => runBelongsToSlot(r.sessionKey, slot, linkedSessionKey)),
    [runs, slot, linkedSessionKey],
  )
  const visible = list.filter(r => r.status === 'running' || r.status === 'finished' || r.status === 'failed' || r.status === 'cancelled')

  // Drop terminal runs after a brief linger so users get a glance at ✓/✗.
  const [terminalSeenAt, setTerminalSeenAt] = useState<Record<string, number>>({})
  useEffect(() => {
    const now = Date.now()
    const next: Record<string, number> = {}
    let changed = false
    for (const r of list) {
      if (r.status !== 'running') {
        next[r.run_id] = terminalSeenAt[r.run_id] ?? now
        if (terminalSeenAt[r.run_id] == null) changed = true
      }
    }
    // Drop entries no longer present
    for (const k of Object.keys(terminalSeenAt)) if (!(k in next)) changed = true
    if (changed) setTerminalSeenAt(next)
  }, [list, terminalSeenAt])

  useEffect(() => {
    const ids = Object.keys(terminalSeenAt)
    if (ids.length === 0) return
    const t = setInterval(() => {
      const now = Date.now()
      ids.forEach(id => {
        if (now - (terminalSeenAt[id] ?? 0) >= TERMINAL_LINGER_MS) {
          dispatch(clearWorkflowRun(id))
        }
      })
    }, 500)
    return () => clearInterval(t)
  }, [terminalSeenAt, dispatch])

  // Track which runs the user has expanded. Keyed by run_id.
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const toggle = (run_id: string) =>
    setExpanded(s => ({ ...s, [run_id]: !s[run_id] }))

  if (visible.length === 0) return null

  // This band sits BETWEEN the virtualized transcript and the composer, and is
  // not a shrinkable flex item — so an unbounded expanded body (phase tree +
  // result + View source, easily taller than the viewport) grows the band until
  // the composer is clipped out of view entirely. Cap it and scroll internally,
  // the same way the sibling TaskProgressBar caps its expanded list.
  // Applied only while something is expanded so the collapsed one-liner keeps
  // its exact previous rendering and never shows a stray scrollbar.
  // overscroll-contain stops a scroll that bottoms out here from chaining into
  // the transcript behind it.
  const anyExpanded = visible.some(r => expanded[r.run_id])

  return (
    // `relative z-[2]` clears the transcript's bottom mask (`z-[1]`), which
    // overshoots below the scrollport edge for a composer status stack it assumes
    // is empty. Whenever this bar is the topmost thing in that stack, an auto
    // z-index let the mask's opaque tail shave its top border and corners.
    <div className="px-4 mx-auto w-full relative z-[2]" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      {/* The pane is the dock's glass (components/Glass.tsx, accent tint step)
          and the scroll box is a child of it, not the pane itself: the glass
          layers are absolutely positioned inside their host, so a host that
          scrolls would carry its own blur and light bands away with the rows.
          The clip lives on that child too: the pane's hairlines sit half a
          pixel OUTSIDE its top and bottom edges, and `overflow: hidden` on the
          pane itself would cut them (see QuestionCard). `thick`: the progress
          panes above the composer stay readable over the transcript (#16299). */}
      <Glass variant="chip" thickness="thick" radius={8} className="mb-1 glass-accent animate-slide-up">
        <div
          data-testid="workflow-progress-bar"
          className={`rounded-[inherit] ${
            anyExpanded ? 'max-h-[45vh] overflow-y-auto overflow-x-hidden overscroll-contain' : 'overflow-hidden'
          }`}
        >
          {visible.map(r => (
            <ExpandableRunRow
              key={r.run_id}
              run={r}
              expanded={!!expanded[r.run_id]}
              onToggle={() => toggle(r.run_id)}
            />
          ))}
        </div>
      </Glass>
    </div>
  )
})

/** A single expandable run row. Collapsed state is the original one-liner;
 *  expanded state fetches the full snapshot and renders the phase tree +
 *  view-source/edit/rerun panel. */
function ExpandableRunRow({
  run,
  expanded,
  onToggle,
}: {
  run: WorkflowRunProgress
  expanded: boolean
  onToggle: () => void
}) {
  const name = sanitizeLlmOutput((run.name || run.run_id).slice(0, 60))
  const phase = sanitizeLlmOutput((run.phase || '').slice(0, 40))
  const lastLog = sanitizeLlmOutput((run.lastLog || '').slice(0, 100))
  const errMsg = sanitizeLlmOutput((run.error || '').slice(0, 100))

  // Fetch full snapshot only while expanded; poll while still running.
  const { snapshot, error: snapshotError } = useRunSnapshot(run.run_id, {
    enabled: expanded,
  })

  // The snapshot IS the authority, so a row still stored as running while its own
  // snapshot reports a terminal status is a missed terminal frame — the header
  // would otherwise keep spinning next to a tree that already says "finished".
  // Routed through the same monotonic merge as the connect-time reconcile, so it
  // can only ever advance a running row, never rewind one.
  const dispatch = useAppDispatch()
  const snapStatus = snapshot?.status
  useEffect(() => {
    if (run.status !== 'running') return
    if (!isTerminalWorkflowStatus(snapStatus)) return
    dispatch(reconcileWorkflowRuns([{
      run_id: run.run_id,
      status: snapStatus,
      error: snapshot?.error ?? undefined,
    }]))
  }, [dispatch, run.run_id, run.status, snapStatus, snapshot?.error])

  return (
    <div className="border-b border-accent/10 last:border-b-0">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className="w-full px-3 py-1.5 text-[13px] font-mono flex items-start gap-2 hover:bg-accent/5 transition-colors text-left"
      >
        <span className="shrink-0 mt-0.5">
          {run.status === 'running' && <Loader2 size={14} className="text-accent animate-spin" />}
          {run.status === 'finished' && <CheckCircle2 size={14} className="text-ok" />}
          {(run.status === 'failed' || run.status === 'cancelled') && <AlertCircle size={14} className="text-danger" />}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <Workflow size={12} className="text-accent/70 shrink-0" />
            <span className="truncate text-text-strong font-medium">{name}</span>
            {phase && run.status === 'running' && (
              <span className="shrink-0 text-accent/80 italic">· {phase}…</span>
            )}
          </div>
          {run.status === 'running' && lastLog && (
            <div className="text-muted truncate italic text-[12px]">{lastLog}</div>
          )}
        </div>
        <ChevronDown
          size={14}
          className={`text-muted shrink-0 mt-0.5 transition-transform ${expanded ? 'rotate-180' : ''}`}
        />
      </button>
      {/* Outside the toggle button, not inside it as the plain red line was:
          the notice carries its own hand-off button, and a button inside a
          button is invalid markup that screen readers flatten. askAgent on —
          the bar is a status surface with nothing editable, and the composer
          draft beneath it is persisted per slot, so a hand-off loses nothing. */}
      {run.status === 'failed' && errMsg && (
        <div className="pl-9 pr-3 pb-1.5">
          <ErrorNotice variant="inline" message={errMsg} askAgent testId="workflow-run-error" />
        </div>
      )}

      {expanded && (
        <div className="px-3 pb-2 pt-1 flex flex-col gap-2">
          {/* The label is the `title` and the backend reason the `message`, so
              the reason stays the journal lookup key for the hand-off. */}
          <ErrorNotice
            title={i18nT('pages.chat.workflowProgressBar.could_not_load_run_snapshot')}
            message={snapshotError ? sanitizeLlmOutput(snapshotError).slice(0, 200) : null}
            askAgent
          />
          <WorkflowRunTree
            events={snapshot?.events ?? []}
            status={
              (snapshot?.status as 'running' | 'finished' | 'failed' | 'cancelled' | undefined) ??
                run.status
            }
            result={snapshot?.result}
            error={snapshot?.error ?? run.error ?? null}
            errorCode={snapshot?.error_code}
          />
          <WorkflowSourcePanel
            run_id={run.run_id}
            source={snapshot ? snapshot.source ?? '' : null}
            sourceError={snapshotError}
          />
        </div>
      )}
    </div>
  )
}

export default WorkflowProgressBar
