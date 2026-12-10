import { useEffect, useRef, useState, useCallback, useMemo, type ReactNode } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Bot, ChevronDown, ChevronRight, ScrollText, X, Lock, CheckCircle, AlertCircle, Loader as LoaderIcon, Ban, Wrench, MessageCircleQuestionMark, Workflow, BookmarkPlus, Component, GitPullRequest, CircleDot, CircleMinus, Square, RotateCcw, Clock, Search, Link as LinkIcon, ExternalLink } from 'lucide-react'
import { api } from '../../api/client'
import { isBenignSupersededRetry, isNotFoundError, isTerminalApprovalRefusal, noPendingApprovalError } from '../../api/apiError'
import { LogViewer } from '../LogsPage'
import Clickable from '../../components/Clickable'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import type { SubagentActivity, ToolActivity, Artifact } from '../../types'
import { countDiffStats } from '../../utils/diffLineCounts'
import { toApiDecision } from '../../utils/approvalDecision'
import { approvalGoneKey } from '../../types/approvalTarget'
import type { ExtractedLink } from '../../utils/extractChatLinks'
import { dedupResourceLinks, resourceKey } from '../../utils/extractChatLinks'
import type { PullRequestLink } from '../../utils/pullRequestLinks'
import PullRequestPanel from '../../components/PullRequestPanel'
import IssuePanel from '../../components/IssuePanel'
import { PinnedMessagesPanel } from './PinnedMessagesPanel'
import type { ChatPin } from '../../api/pins'
import { useAppSelector, useAppDispatch } from '../../store'
import { useSecondClock } from '../../hooks/useSecondClock'
import { markSubagentApproving, markSubagentApprovalGone, reconcileGoneSubagent, isSpawnApprovalGone, isSpawnApprovalRetired, openActivityToTab, selectSubagent, clearTerminalSubagents, sseSubagentDone } from '../../store/chatSlice'
import SegmentedControl from '../../components/SegmentedControl'
import { Btn, PanelSectionHeader, ContentSkeleton } from '../../components/ui'
import SideChat from './SideChat'
import WorkflowSidebarRow, { type WfRunRow } from './WorkflowSidebarRow'
import { runBelongsToSlot } from '../../components/workflows/runModel'
import { workflowRunsPollInterval } from './workflowRunsPoll'

import { ContextBreakdownTab } from '../ContextBreakdownPanel'
import { lazyRetry } from '../../components/lazyRetry'
import { slotRowByKey } from '../../store/slotIndex'

// The crew log is a drill-in: six fold sections, their own i18n copy and the table
// that draws each one, on a tab most sessions never open. Fetched on first open
// rather than riding in the dashboard shell, the same shape `CapabilitiesPage` uses
// for its templates tab and `DeveloperPanel` for the memory graph. A chunk that
// fails to load (a stale chunk after a deploy) shows its notice in the tab, with
// Try Again, and the rest of the dashboard stays up.
const CrewLogTab = lazyRetry(() => import('./CrewLogPanel'), {
  layout: 'page',
  title: () => i18nT('pages.chat.crewLog.tab_load_failed'),
  scope: 'crew-log',
})
// Remote-environment sessions only. A chunk that fails to load shows its notice
// in the Git tab, with Try Again.
// No hand-off: the chat composer and open files may hold unsaved drafts.
const RemoteGitPanel = lazyRetry(() => import('./RemoteGitPanel'), {
  layout: 'page',
  title: () => i18nT('sessionEnvironments.remoteGit.panelLoadFailed'),
  scope: 'remote-git',
  askAgent: false,
})
import SessionSummaryTab from './SessionSummaryTab'
import ThinkingBlock from './ThinkingBlock'
import { followsAfterScroll, tailPosition, type TailPosition } from './tailFollow'
import { i18nT } from '../../i18n/t'
import { isNeverStarted, neverStartedKind, queuedWaitText } from './subagentQueuedReason'
import GitReposPanel from '../../components/GitReposPanel'
import { fmtDateFields, fmtElapsed } from '../../i18n/format'
import { isModelDowngrade } from '../../lib/subagentCompletion'
import { normalizeModelKey } from '../../lib/model'
import { pollWhileVisible } from '../../lib/pollWhileVisible'
import { fmtCredits } from '../../i18n/format'
import { formatCost } from '../../utils/formatCost'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import { KasChatRuns } from '../../components/workflows/kas/kasChatParts'
import { useKasSidebarActivity, useKasWorkflowsEnabled } from '../../components/workflows/kas/useKasWorkflows'
import { findReport, type ErrorReport } from '../../utils/errorReport'

const STATUS = {
  pending: <Lock size={12} className="text-muted" />,
  running: <LoaderIcon size={12} className="text-accent animate-spin" />,
  tool: <Wrench size={12} className="text-warn" />,
  done: <CheckCircle size={12} className="text-ok" />,
  error: <AlertCircle size={12} className="text-danger" />,
  stopped: <Square size={12} className="text-muted" />,
} as const

// Resource-link type ('cr' | 'issue' | 'other', from extractChatLinks) is
// encoded on the ResourceRow ICON — a pull-request glyph in accent for code
// reviews, a filled-dot glyph in ok for provider issues, a link glyph in muted
// for everything else — rather than a leading text badge. An icon is
// fixed-width, so every row's label starts at the same left text edge; a
// badge's width varies with its label and would ragged them. The icon is the
// only VISUAL type signal, so each row also carries the type as sr-only text —
// translated, because it is the only signal a screen-reader user gets.
const resourceTypeLabel = (type: string): string =>
  type === 'cr' ? i18nT('pages.chat.activityViewer.resource_type_pr')
    : type === 'issue' ? i18nT('pages.chat.activityViewer.resource_type_issue')
      : i18nT('pages.chat.activityViewer.resource_type_link')

function fmtTime(ts: number) {
  return fmtDateFields(ts, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

/* ── Subagent pane ── */

/** Lazy-load subagent output from disk on demand (memory-friendly).
 *  Backend GET /api/spawn/{id} applies _redact() (redact_exfiltration_urls + redact_credentials)
 *  — see messaging.py:api_spawn_status line 109. */
function DiskLoader({ id, autoLoad }: { id: string; autoLoad?: boolean }) {
  const [text, setText] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(false)
  const ctrlRef = useRef<AbortController | null>(null)
  useEffect(() => () => { ctrlRef.current?.abort() }, [])
  const load = useCallback(() => {
    ctrlRef.current?.abort()
    const ctrl = ctrlRef.current = new AbortController()
    setLoading(true); setError(false)
    api.spawnStatus(id, { signal: ctrl.signal })
      .then(d => { if (!ctrl.signal.aborted) setText(d.result || '(no output)') })
      .catch(() => { if (!ctrl.signal.aborted) setError(true) })
      .finally(() => { if (!ctrl.signal.aborted) setLoading(false) })
  }, [id])
  // 1-click transcript: a chip-selected card loads its output immediately
  // instead of waiting for the manual button press.
  useEffect(() => {
    if (autoLoad && text === null && !loading && !error) load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoLoad])
  if (text !== null) return <MarkdownRenderer content={text} softBreaks readOnlyCode />
  if (loading) return <span className="text-muted/30 italic">{i18nT('pages.chat.activityViewer.loading')}</span>
  // Retry and hand-off are two separate controls: the notice carries the
  // agent hand-off (a side-panel read failure, nothing to lose), the button
  // stays the retry. Folding "click to retry" into the error text made the
  // notice itself the only affordance and left the failure a dead end.
  if (error) return (
    <span className="inline-flex flex-wrap items-center gap-2 font-body">
      <ErrorNotice variant="inline" message={i18nT('pages.chat.activityViewer.output_load_failed')} askAgent />
      <button type="button" className="text-accent/70 hover:text-accent text-[12px] underline cursor-pointer bg-transparent border-none p-0" onClick={e => { e.stopPropagation(); load() }}>{i18nT('pages.chat.activityViewer.retry')}</button>
    </span>
  )
  return <button className="text-accent/70 hover:text-accent text-[12px] underline cursor-pointer bg-transparent border-none p-0 font-mono" onClick={e => { e.stopPropagation(); load() }}>{i18nT('pages.chat.activityViewer.load_output_from_disk')}</button>
}

const RUNNING_PREFIX = /^Running: /

function SubagentToolCalls({ a, isRunning }: { a: SubagentActivity; isRunning: boolean }) {
  const calls = a.toolCalls ?? []
  // Follow the newest call the way the output body does: stay pinned to the
  // bottom unless the user scrolled up to read an earlier one.
  const listRef = useRef<HTMLOListElement>(null)
  const follow = useRef(true)
  // Rows scrolled out above the box are cut mid-line; fade that edge so the
  // cut reads as "more above" rather than a rendering fault.
  const [fadeTop, setFadeTop] = useState(false)
  const newestTool = calls[calls.length - 1]?.tool
  useEffect(() => {
    const el = listRef.current
    if (el && follow.current) el.scrollTop = el.scrollHeight
    if (el) setFadeTop(el.scrollTop > 0)
  }, [calls.length, newestTool])
  if (!calls.length) return null
  // `toolCount` is the backend's own count; the timeline is capped and can
  // miss frames the scale coalescer merged, so say how many it leaves out
  // instead of implying the list is the whole run. The count sits in the
  // heading, outside the scroller: the list follows the newest call, so a row
  // at its top would scroll away on exactly the long, capped runs it is for.
  const unlisted = Math.max(0, (a.toolCount ?? 0) - calls.length)
  const fade = fadeTop ? 'linear-gradient(to bottom,transparent,#000 24px)' : undefined
  return (
    <div className="px-3 pb-2" data-testid="subagent-tool-calls">
      <div className="text-[10px] text-muted/40 uppercase tracking-wider mb-1">
        {i18nT('pages.chat.activityViewer.tool_calls')}
        {unlisted > 0 && <span className="normal-case tracking-normal text-muted/70" data-testid="subagent-tool-calls-unlisted"> · {i18nT('pages.chat.activityViewer.tool_calls_not_listed', { count: unlisted })}</span>}
      </div>
      {/* The solid box stays put; only the inner scroller is masked, so the
          fade dims rows sliding out of view rather than the box's own edge. */}
      <div className="px-2.5 py-2 bg-bg rounded-md">
      <ol ref={listRef} onScroll={e => { const el = e.currentTarget; follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 8; setFadeTop(el.scrollTop > 0) }} data-fade-top={fadeTop || undefined} style={fade ? { maskImage: fade, WebkitMaskImage: fade } : undefined} className="text-[12px] font-mono max-h-[144px] overflow-y-auto space-y-0.5 list-none m-0 p-0">
        {calls.map((c, i) => {
          const current = isRunning && i === calls.length - 1
          const tool = sanitizeLlmOutput(c.tool)
          // Native titles carry kiro-cli's "Running: " status prefix. It is
          // false on finished rows and redundant on the live one, which the
          // spinner, accent colour and aria-current already mark.
          const label = tool.replace(RUNNING_PREFIX, '')
          return (
            <li key={i} className={`truncate ${current ? 'text-accent' : 'text-muted/70'}`} title={label} aria-current={current ? 'step' : undefined}>
              {current
                ? <LoaderIcon className="lucide-inline animate-spin" aria-hidden="true" />
                : <Wrench className="lucide-inline" aria-hidden="true" />} {label}
            </li>
          )
        })}
      </ol>
      </div>
    </div>
  )
}

/**
 * The card header's elapsed figure. Its own component so the live 1 Hz clock
 * repaints this text, not the whole card and its streamed body.
 *
 * A running card whose start time was only ASSUMED has no elapsed figure to
 * show: the agent may have been running long before the frame that minted its
 * entry, so a number here would be wrong rather than merely imprecise. A
 * `subagent_done` or snapshot frame supplies real timing and this resolves.
 * Whole seconds, matching the progress-bar row, so one run reads the same
 * figure in both places (and `1h 9m 32s`, not `69m 32s`, past an hour).
 */
function CardElapsed({ running, startedAt, assumed, finalSecs }: { running: boolean; startedAt: number; assumed?: boolean; finalSecs?: number }) {
  const live = running && !assumed
  const liveSecs = useSecondClock(now => Math.max(0, Math.floor((now - startedAt) / 1000)), live)
  if (running && assumed) return <>--</>
  const secs = running ? liveSecs : Math.round(finalSecs || 0)
  return <>{fmtElapsed(secs * 1000, { wholeSeconds: true })}</>
}

function SubagentPane({ a, slot, onClick, selected }: { a: SubagentActivity; slot: string; onClick: () => void; selected?: boolean }) {
  const bodyRef = useRef<HTMLDivElement>(null)
  const cardRef = useRef<HTMLDivElement>(null)
  const autoScroll = useRef(true)
  // Position as of the last scroll event or pin (see followsAfterScroll).
  const lastPos = useRef<TailPosition | null>(null)
  const isPending = a.status === 'pending'
  const isDone = a.status === 'done' || a.status === 'error' || a.status === 'stopped'
  // Native cards have no SubagentManager record to lazy-load from disk; their
  // output arrives inline on the done event (a.result).
  const isNative = a.id.startsWith('native:')
  const [collapsed, setCollapsed] = useState(isDone)
  // Auto-collapse when transitioning to done (not on mount)
  const wasDone = useRef(isDone)
  useEffect(() => {
    if (isDone && !wasDone.current) { const t = setTimeout(() => setCollapsed(true), 2000); wasDone.current = true; return () => clearTimeout(t) }
  }, [isDone])
  const isRunning = a.status === 'running' || a.status === 'tool'

  // Approval handling for pending subagents
  const dispatch = useAppDispatch()
  // Outcome of the last approve / reject / cancel round-trip that FAILED. The
  // Redux flags only roll back the busy state, which left a refused decision
  // indistinguishable from one that never happened. `gone` marks the refusal
  // that found the approval gone: status, not an error.
  const [actionError, setActionError] = useState<{ message: string; gone: boolean } | null>(null)
  // WHICH approval is gone, not merely that one was: keyed by the request's
  // target (`approvalGoneKey`), so a later live request here, even one that
  // reuses the recurring id, is never suppressed by it. Kept beside the store
  // marker because this card renders the `a` its PROPS carry: a host whose
  // `subagents` prop is not the live store slice (or lags it by a render)
  // would otherwise re-offer the buttons the press just proved dead. The store
  // marker covers every other surface.
  const [goneFor, setGoneFor] = useState<string | null>(null)
  // A failed read of the spawn inventory while this card's liveness is open.
  // Reported, not swallowed: the composer and Reload stay blocked until it
  // resolves, so a silent failure would read as a hang.
  const [livenessError, setLivenessError] = useState<string | null>(null)
  const checkLiveness = useCallback((approvalId: string) => {
    if (!slot) return
    dispatch(reconcileGoneSubagent({ slot, id: a.id, approval_id: approvalId })).unwrap()
      .then(() => setLivenessError(null))
      .catch(() => setLivenessError(i18nT('pages.chat.subagentProgressBar.liveness_check_failed')))
  }, [a.id, slot, dispatch])
  // 1-click transcript: chip selection expands the card, scrolls it into
  // view, and (via DiskLoader autoLoad) fetches the output — then clears the
  // selection so a later re-click re-triggers.
  useEffect(() => {
    if (!selected) return
    setCollapsed(false)
    cardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    const t = setTimeout(() => dispatch(selectSubagent(null)), 800)
    return () => clearTimeout(t)
  }, [selected, dispatch])
  const onApprove = useCallback((e: React.MouseEvent, action: 'approve' | 'reject') => {
    e.stopPropagation()
    if (!a.approval_id) return
    setActionError(null)
    // Bound to the request the spawn was raised for (types/approvalTarget).
    const target = a.approval_target
    if (!target) {
      // Nothing live to decide, so nothing is sent: the same gone verdict a
      // refused press records, settled by the spawn inventory.
      setGoneFor(approvalGoneKey(a.approval_id, null))
      setActionError({ gone: true, message: i18nT('components.approvalCard.approval_no_longer_pending') })
      dispatch(markSubagentApprovalGone({ id: a.id, approval_id: a.approval_id, target: null }))
      checkLiveness(a.approval_id)
      return
    }
    dispatch(markSubagentApproving({ id: a.id, approving: true }))
    api.decideApproval(target, action).then(() => {
      // See the matching note in ChatInput's resolveOneSpawn: the backend's
      // `approval_resolved` frame carries no slot, so the WS handler that would
      // terminate the card is skipped. An approved spawn converges on its own
      // spawn/chunk/done stream; a rejected one never runs and emits nothing
      // further, leaving the card stuck on "Resolving…" without this dispatch.
      if (action === 'reject' && slot) {
        dispatch(sseSubagentDone({ slot, id: a.id, elapsed: 0, error: 'rejected' }))
      }
    }).catch((e: unknown) => {
      dispatch(markSubagentApproving({ id: a.id, approving: false }))
      const gone = isTerminalApprovalRefusal(e)
      setGoneFor(gone ? approvalGoneKey(a.approval_id, target) : null)
      // The composer banner resolves this same id from the store.
      if (gone && a.approval_id) {
        dispatch(markSubagentApprovalGone({ id: a.id, approval_id: a.approval_id, target }))
        checkLiveness(a.approval_id)
      }
      const reason = e instanceof Error ? e.message : ''
      setActionError({ gone, message: gone
        ? i18nT('components.approvalCard.approval_no_longer_pending')
        : reason
          ? i18nT('components.approvalCard.decision_not_recorded_error', { error: reason })
          : i18nT('components.approvalCard.decision_failed') })
    })
  }, [a.approval_id, a.approval_target, a.id, slot, dispatch, checkLiveness])

  // A refusal found through the composer banner lands here via the store, so
  // this card withdraws the same approval. The refused request reports itself
  // once, on the surface that sent it: the composer already said why, so this
  // card adds only its neutral status. A transient failure from an older press
  // here is superseded by that verdict, and its retry advice is now false.
  const retired = isSpawnApprovalRetired(a)
  const storeGone = isSpawnApprovalGone(a) || retired
  const shownError = storeGone && goneFor !== approvalGoneKey(a.approval_id, a.approval_target) ? null : actionError
  // SubagentProgressBar owns the periodic re-read of a gone approval's
  // liveness, but it is unmounted while this tab is open. This card keeps that
  // retry going on the same cadence until the inventory settles the card.
  const livenessOpen = isSpawnApprovalGone(a) && !retired && !!slot && !!a.approval_id
  useEffect(() => {
    if (!livenessOpen || !a.approval_id) return
    const approvalId = a.approval_id
    return pollWhileVisible(() => checkLiveness(approvalId), 30_000)
  }, [livenessOpen, a.approval_id, checkLiveness])
  const shownLivenessError = livenessOpen ? livenessError : null

  useEffect(() => {
    const el = bodyRef.current
    if (el && autoScroll.current) {
      el.scrollTop = el.scrollHeight
      lastPos.current = tailPosition(el)
    }
  }, [a.streaming, a.lastTool])

  const onScroll = useCallback(() => {
    const el = bodyRef.current
    if (!el) return
    autoScroll.current = followsAfterScroll(el, lastPos.current, autoScroll.current)
    lastPos.current = tailPosition(el)
  }, [])

  const onCancel = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    setActionError(null)
    // The card converges through the spawn/done stream on success; a refused
    // delete leaves it running, so say so instead of letting the press vanish.
    api.spawnDelete(a.id).catch(() => setActionError({ gone: false, message: i18nT('pages.chat.activityViewer.cancel_failed') }))
  }, [a.id])

  // What the header calls this agent. An entry recovered from an incremental
  // frame has no agent name, and showing nothing left two such cards reading as
  // the same "Running Tool" with no way to tell them apart -- the same complaint
  // the progress row had, so the same fallback answers it. This is not a redesign
  // of the header, only a refusal to leave the recovered state anonymous.
  const identity = a.agent || (a.id ? `agent #${a.id.slice(-6)}` : '')
  // Short, stable wave tag. Follows the `agent #…` identity chip's raw-literal
  // convention in this file rather than a new catalog string (#759 item 4).
  const waveTag = a.batchId ? `wave #${a.batchId.slice(-6)}` : ''
  const terminalCredits = isDone && typeof a.credits === 'number' && Number.isFinite(a.credits) && a.credits > 0
    ? a.credits
    : null
  // A dollar-billed harness reports zero credits and a cost; the card shows
  // that cost the way the chat's own turn line does.
  const terminalCost = isDone && typeof a.costUsd === 'number' && Number.isFinite(a.costUsd) && a.costUsd > 0
    ? a.costUsd
    : null

  // Inside the Subagents tab the "Subagent" prefix is redundant, and in a
  // narrow rail it was the part that survived truncation while the actual
  // status got clipped. Show the status; keep the full phrase as the tooltip.
  // A gone approval's card says what is still open: whether it started. A card
  // the inventory retired says only what the inventory found, no record: an
  // absent row can also be a run the gateway no longer retains.
  const statusLabel = storeGone
    ? i18nT(retired ? 'pages.chat.activityViewer.no_record' : 'pages.chat.subagentProgressBar.checking_whether_it_started')
    : isPending ? i18nT('pages.chat.activityViewer.pending_approval')
    : a.status === 'tool' ? i18nT('pages.chat.activityViewer.running_tool')
      : a.status === 'running' ? (a.streaming ? i18nT('pages.chat.activityViewer.running') : i18nT('pages.chat.activityViewer.starting'))
        : a.status === 'done' ? i18nT('pages.chat.activityViewer.complete')
          : a.status === 'stopped' ? i18nT('pages.chat.activityViewer.stopped')
            : a.error?.includes('Cancelled') ? i18nT('pages.chat.activityViewer.cancelled')
              // A run a memory wait ended never ran, so the header says that rather
              // than "Error". It still counts under "Retry failed": retrying it is
              // the way out its notice names.
              : isNeverStarted(a.error) ? i18nT('pages.chat.activityViewer.never_started')
                : i18nT('pages.chat.activityViewer.error')

  // The gate's terminal for a run that never started is written for every
  // reader (the parent agent, Slack, the CLI), none of which has this panel's
  // "Retry failed" control. Here the notice names the reason the run ended with
  // and that control instead.
  const neverStarted = neverStartedKind(a.error)
  const errorMessage = neverStarted === 'memory_pressure'
    ? i18nT('pages.chat.activityViewer.never_started_memory_pressure_reason')
    : neverStarted === 'low_memory'
      ? i18nT('pages.chat.activityViewer.never_started_low_memory_reason')
      : a.error
  // The rewording is for the reader; "Ask the agent" still hands off the
  // backend terminal, so the agent sees what the gate actually reported.
  const errorReport: ErrorReport | undefined = neverStarted && a.error
    ? findReport(a.error) ?? {
      id: `subagent-never-started-${a.id}`,
      at: 0,
      source: 'system',
      message: a.error,
      route: typeof location === 'undefined' ? '' : location.pathname,
    }
    : undefined

  return (
    // Card-level mouse convenience that selects the subagent; it wraps its own
    // interactive controls (Cancel, collapse header) which carry the real
    // keyboard/AT semantics. The outer div carries the scroll-to anchor for
    // chip-selected cards.
    <div ref={cardRef}>
    <Clickable className={`mx-2 mb-3 rounded-lg border bg-card overflow-hidden shadow-sm transition-all animate-scale-in ${isRunning || isPending ? 'border-border-strong' : 'border-border opacity-60'}${selected ? ' ring-1 ring-accent' : ''}`} onClick={onClick}>
      {/* Header — collapse toggle when the subagent is done */}
      <div
        className={`flex items-center gap-2 px-3 py-2.5${isDone ? ' cursor-pointer select-none hover:bg-bg-hover transition-colors' : ''}`}
        {...(isDone
          ? {
              role: 'button' as const,
              tabIndex: 0,
              'aria-expanded': !collapsed,
              onClick: () => setCollapsed(c => !c),
              onKeyDown: (e: React.KeyboardEvent) => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setCollapsed(c => !c) }
              },
            }
          : {})}
      >
        <span className="shrink-0 flex items-center">{STATUS[a.status]}</span>
        <span className="text-[13px] font-semibold text-text truncate min-w-0" title={i18nT('pages.chat.activityViewer.subagent', { label: statusLabel })}>{statusLabel}</span>
        {identity && <code className="text-[11px] text-muted/50 bg-bg-hover px-1.5 py-0.5 rounded shrink-[3] min-w-0 max-w-[6.5rem] truncate inline-block align-middle" title={identity}>{identity}</code>}
        {waveTag && <code data-testid="subagent-batch" data-batch={a.batchId} className="text-[11px] text-muted/40 bg-bg-hover px-1.5 py-0.5 rounded shrink-[3] min-w-0 max-w-[6.5rem] truncate inline-block align-middle" title={waveTag}>{waveTag}</code>}
        {(() => {
          const resolvedKnown = !!a.model
          const display = a.model || a.requestedModel || ''
          if (!display) return null
          const liveDowngrade = resolvedKnown && isModelDowngrade(a.requestedModel ?? '', a.model!)
          // Requested-only (model not yet resolved): render a muted chip only
          // for the 'auto' sentinel — the user asked "whatever the server picks"
          // and that deserves a visible label. For a concrete pinned id, render
          // nothing: showing an unconfirmed pin as fact is misleading; the chip
          // appears once the model actually resolves.
          if (!resolvedKnown && !liveDowngrade && normalizeModelKey(display) !== 'auto') return null
          return (
            <code
              className={`text-[11px] px-1.5 py-0.5 rounded shrink-[4] min-w-0 max-w-[10rem] inline-flex items-center align-middle${liveDowngrade ? ' bg-warn-subtle border border-warn/20 text-warn-text' : resolvedKnown ? ' text-accent/70 bg-accent/10' : ' text-muted bg-bg-hover'}`}
              data-testid="subagent-model"
              // The downgrade meaning rides on the amber colour + the AlertCircle
              // glyph (aria-hidden), and the id's [direction:rtl] truncation can
              // reorder how a screen reader voices the id — so mirror the tooltip
              // text into an aria-label. Otherwise AT users hear only the bare
              // (possibly truncated) model id with no requested-vs-served context,
              // the exact fact this chip exists to surface. Parallels the sibling
              // SubagentCompletionCard's role="status" downgrade banner.
              aria-label={liveDowngrade
                ? i18nT('pages.chat.activityViewer.model_downgraded', { requested: a.requestedModel, resolved: a.model })
                : resolvedKnown
                  ? i18nT('pages.chat.activityViewer.model_label', { model: a.model })
                  : i18nT('pages.chat.activityViewer.model_effective', { model: display })}
              title={liveDowngrade
                ? i18nT('pages.chat.activityViewer.model_downgraded', { requested: a.requestedModel, resolved: a.model })
                : resolvedKnown
                  ? i18nT('pages.chat.activityViewer.model_label', { model: a.model })
                  : i18nT('pages.chat.activityViewer.model_effective', { model: display })}
            >
              {liveDowngrade && <AlertCircle size={10} aria-hidden className="shrink-0 mr-0.5" />}
              {/* Left-truncate the id only: long ids share a prefix
                  (claude-opus-…, us.anthropic.claude-…), so clipping the END hides
                  the one part that says WHICH model. The span is rtl so its
                  ellipsis falls on the left, and the id sits in an ltr <bdi> so its
                  glyphs keep their order. Not `unicode-bidi: plaintext`: that
                  re-derives the direction from the (LTR) id and puts the ellipsis
                  back on the right. The rtl box is the span, not the chip, so the
                  glyph stays put. */}
              <span className="min-w-0 truncate [direction:rtl] text-left"><bdi dir="ltr">{display}</bdi></span>
            </code>
          )
        })()}
        {!isPending && !retired && <span
          data-testid="subagent-run-stats"
          className="text-[11px] text-muted/40 ml-auto font-mono shrink-0 whitespace-nowrap tabular-nums"
        ><CardElapsed running={isRunning} startedAt={a.startedAt} assumed={a.startedAtAssumed} finalSecs={a.elapsed} /></span>}
        {/* No Cancel on an engine sub-agent: nothing stops it alone, so the card
            says below what does. */}
        {isRunning && !a.engine && <button data-testid="subagent-cancel-btn" className="text-[11px] px-1.5 py-0.5 rounded border border-danger/40 text-danger/70 hover:bg-danger-subtle hover:text-danger-text cursor-pointer transition-all shrink-0 whitespace-nowrap inline-flex items-center" onClick={onCancel}><X className="lucide-inline" /> {i18nT('pages.chat.activityViewer.cancel')}</button>}
        {isDone && <span className="text-[14px] text-muted bg-bg-hover px-1.5 py-0.5 rounded shrink-0 ml-1">{collapsed ? <ChevronRight className="lucide-inline" /> : <ChevronDown className="lucide-inline" />}</span>}
      </div>
      {/* A recovered terminal entry can have usage but no task yet. Keep the
          usage visible while withholding an empty input block. */}
      {isRunning && a.engine && (
        <div data-testid="subagent-engine-note" role="note" className="px-3 pb-1 text-[11px] leading-4 text-muted">
          {i18nT('pages.chat.subagentProgressBar.engine_stops_with_answer')}
        </div>
      )}
      {!collapsed && (a.task || (isDone && !retired && (!isNative || a.engine))) && (
        <div className="px-3 pt-1 pb-2">
          {/* The engine reports no credits or model for one sub-agent, so the
              card says that in words where a managed card shows its figure. */}
          {isDone && a.engine && (
            <div data-testid="subagent-engine-usage" className="text-[12px] text-muted break-words mb-2">
              {i18nT('pages.chat.activityViewer.engine_usage_not_reported')}
            </div>
          )}
          {isDone && !isNative && !retired && (
            <div data-testid="subagent-credit-usage" className="text-[12px] text-muted font-mono tabular-nums break-words mb-2">
              {terminalCredits !== null
                ? i18nT('pages.chat.activityViewer.credits_used', {
                    credits: fmtCredits(terminalCredits),
                  })
                : terminalCost !== null
                  ? i18nT('pages.chat.activityViewer.cost_used', { cost: formatCost(terminalCost) })
                  : i18nT('pages.chat.activityViewer.credits_not_reported')}
            </div>
          )}
          {a.task && <>
            <div className="text-[10px] text-muted/40 uppercase tracking-wider mb-1">{i18nT('pages.chat.activityViewer.input')}</div>
            <div className="px-2.5 py-2 bg-bg rounded-md text-[12px] break-words max-h-[120px] overflow-y-auto text-muted/80 leading-relaxed"><MarkdownRenderer content={a.task} softBreaks readOnlyCode /></div>
          </>}
        </div>
      )}
      {/* Approval buttons for pending */}
      {isPending && !a.approving && goneFor !== approvalGoneKey(a.approval_id, a.approval_target) && !storeGone && (
        <div className="px-3 pb-2 flex gap-1.5">
          <button className="px-2.5 py-1 rounded-md border border-border bg-transparent text-muted text-[12px] cursor-pointer hover:text-text hover:border-border-strong hover:bg-bg-hover transition-all" onClick={e => onApprove(e, 'approve')}><CheckCircle className="lucide-inline" /> {i18nT('pages.chat.activityViewer.approve')}</button>
          <button className="px-2.5 py-1 rounded-md border border-border bg-transparent text-muted text-[12px] cursor-pointer hover:text-danger hover:border-danger transition-all" onClick={e => onApprove(e, 'reject')}><Ban className="lucide-inline" /> {i18nT('pages.chat.activityViewer.reject')}</button>
        </div>
      )}
      {isPending && a.approving && <div className="px-3 pb-2 text-[12px] text-muted/50">{i18nT('pages.chat.activityViewer.resolving')}</div>}
      {/* Activity panel, no draft to lose → hand-off on. Also covers a refused
          Cancel on a running card. */}
      {shownError && (
        <div className="px-3 pb-2">
          {shownError.gone
            ? <StatusNotice tone="info" message={shownError.message} />
            : <ErrorNotice variant="inline" message={shownError.message} askAgent />}
        </div>
      )}
      {shownLivenessError && (
        <div className="px-3 pb-2">
          <ErrorNotice variant="inline" message={shownLivenessError} askAgent />
        </div>
      )}
      {/* Output (streaming body) */}
      {!isPending && !retired && !collapsed && (
      <>
      {/* The agent's reasoning, collapsed like the transcript's; never part of Output. */}
      {a.thinking && <div className="px-3 pb-1" data-testid="subagent-thinking"><ThinkingBlock content={a.thinking} /></div>}
      <div className="px-3 pb-2">
        <div className="text-[10px] text-muted/40 uppercase tracking-wider mb-1">{i18nT('pages.chat.activityViewer.output')}</div>
        {/* Sub-agent output is usually markdown (fences, lists, tables): render it
            the way the transcript's completion card does. `streaming` holds a
            half-typed fence until it closes. */}
        <div ref={bodyRef} onScroll={onScroll} data-testid="subagent-output-body" className="px-2.5 py-2 bg-bg rounded-md text-[12px] break-words max-h-[240px] overflow-y-auto text-muted/80 leading-relaxed">
          {(a.streaming || a.result) ? <MarkdownRenderer content={a.streaming || a.result || ''} streaming={isRunning && !!a.streaming} softBreaks readOnlyCode /> : (isDone ? (a.engine ? <span className="text-muted/70 italic">{i18nT('pages.chat.activityViewer.engine_no_output')}</span> : isNative ? <span className="text-muted/30 italic">{i18nT('pages.chat.activityViewer.output_shown_in_chat')}</span> : isNeverStarted(a.error) ? <span className="text-muted/70 italic">{i18nT('pages.chat.activityViewer.no_output_never_started')}</span> : <DiskLoader id={a.id} autoLoad={selected} />) : <span className="text-muted/30 italic">{i18nT('pages.chat.activityViewer.waiting_for_output')}</span>)}
          {a.lastTool && !a.toolCalls?.length && <div className="text-accent mt-1 font-mono"><Wrench className="lucide-inline" /> {sanitizeLlmOutput(a.lastTool)}</div>}
        </div>
      </div>
      <SubagentToolCalls a={a} isRunning={isRunning} />
      {/* Error details — a backend-reported subagent failure, so it takes the
          shared notice (hand-off on: nothing in this panel is unsaved). */}
      {a.error && (
        <div className="px-3 py-1.5 text-[12px] border-t border-border/20 space-y-0.5">
          <ErrorNotice variant="inline" message={errorMessage ?? a.error} report={errorReport} askAgent />
          {a.lastTool && <div className="text-muted/40">{i18nT('pages.chat.activityViewer.last_tool')} {a.lastTool}</div>}
        </div>
      )}
      </>
      )}
    </Clickable>
    </div>
  )
}

/* ── Tool entries are now rendered inline inside chat messages (see ToolCallLine.tsx).
 *    The activity viewer only hosts subagents, logs, and the file browser. ── */

const isSpawnApproval = (e: ToolActivity) => (e.type === 'approval' || e.type === 'approval_resolved') && e.approval_type != null && e.approval_type !== 'chat'

/* ── Approval entry ── */

function ApprovalEntry({ entry }: { entry: ToolActivity }) {
  const resolved = entry.type === 'approval_resolved'
  const [localDecision, setLocalDecision] = useState<string | null>(null)
  const isResolved = resolved || !!localDecision
  const [acting, setActing] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  // WHICH approval is gone, not merely that one was: keyed by the request's
  // target (`approvalGoneKey`), so a later live request here, even one that
  // reuses the recurring id, is never suppressed by it.
  const [goneFor, setGoneFor] = useState<string | null>(null)
  const onAction = useCallback(async (action: string) => {
    setActing(true)
    setActionError(null)
    setLocalDecision(action)
    try {
      // Bound to the request the entry was raised for (types/approvalTarget);
      // an entry that names none has nothing live to decide.
      if (!entry.approval_target) throw noPendingApprovalError()
      await api.decideApproval(entry.approval_target, toApiDecision(action))
    } catch (e: unknown) {
      setLocalDecision(null); setActing(false)
      const gone = isTerminalApprovalRefusal(e)
      setGoneFor(gone ? approvalGoneKey(entry.approval_id, entry.approval_target) : null)
      const reason = e instanceof Error ? e.message : ''
      setActionError(gone
        ? i18nT('components.approvalCard.approval_no_longer_pending')
        : reason
          ? i18nT('components.approvalCard.decision_not_recorded_error', { error: reason })
          : i18nT('components.approvalCard.decision_failed'))
    }
  }, [entry.approval_id, entry.approval_target])

  // This card mounts only for non-chat approvals (see the `isSpawnApproval`
  // filter at the render site), which resolve through a coordinator `api.decideApproval` —
  // an endpoint with no trust verb, so the only decisions this card can carry
  // out are a one-shot approve or reject. Offering trust tiers here (or
  // labelling a decision "Trusted") would overstate the grant: the next
  // identical call prompts again (#5400).
  //
  // `onAction` above maps through the shared fail-closed `toApiDecision` rather
  // than the inline `action === 'rejected' ? 'reject' : 'approve'` it used to
  // spell. That ternary was fail-OPEN — any verb but `rejected` became an
  // `approve` — and was safe only because the two buttons below pass literals.
  // It was the last in-tree instance of the shape #5400/#5434/#5486 each shipped
  // (#8193): a render gate is one edit away from being widened, and the mapping
  // is what decides whether a widened gate grants or denies.
  const gone = goneFor === approvalGoneKey(entry.approval_id, entry.approval_target)
  const decisionLabel: Record<string, ReactNode> = { approved: <><CheckCircle className="lucide-inline" /> {i18nT('pages.chat.activityViewer.approved')}</>, rejected: <><Ban className="lucide-inline" /> {i18nT('pages.chat.activityViewer.rejected')}</> }
  const btnClass = 'px-2.5 py-1 rounded-md border border-border bg-transparent text-muted text-[12px] cursor-pointer hover:text-text hover:border-border-strong hover:bg-bg-hover transition-all'
  return (
    <div className={`mx-2 mb-2 rounded-lg border overflow-hidden shadow-sm transition-all ${isResolved ? 'border-ok/40 bg-card' : gone ? 'border-border bg-card' : 'border-warn/40 bg-warn/5'}`}>
      <div className="flex items-center gap-2 px-3 py-2">
        <span className="shrink-0 flex items-center">{isResolved ? <CheckCircle size={15} className="text-ok" /> : gone ? <CircleMinus size={15} className="text-muted" /> : <Lock size={15} className="text-muted" />}</span>
        {/* A press refused as gone leaves nothing needed: the header reads
            "No longer pending" under a neutral icon, as the Subagents card
            does, and the refusal sentence below says why. */}
        <span className="text-[13px] font-semibold text-text truncate min-w-0">{isResolved ? (decisionLabel[localDecision || ''] || i18nT('pages.chat.activityViewer.resolved')) : gone ? i18nT('pages.chat.activityViewer.no_longer_pending') : i18nT('pages.chat.activityViewer.approval_needed')}</span>
        <span className="text-[11px] text-muted/40 font-mono ml-auto shrink-0">{fmtTime(entry.ts)}</span>
      </div>
      {!isResolved && <div className="px-3 pb-2 text-[13px] text-muted/70">{entry.text}</div>}
      {!isResolved && !acting && !gone && (
        <div className="px-3 pb-2 flex gap-1.5">
          <button className={btnClass} onClick={() => onAction('approved')}><CheckCircle className="lucide-inline" /> {i18nT('pages.chat.activityViewer.approve')}</button>
          <button className={btnClass + ' hover:!text-danger hover:!border-danger'} onClick={() => onAction('rejected')}><Ban className="lucide-inline" /> {i18nT('pages.chat.activityViewer.reject')}</button>
        </div>
      )}
      {acting && <div className="px-3 pb-2 text-[12px] text-muted/50">{i18nT('pages.chat.activityViewer.resolving')}</div>}
      {/* Approval card in the activity panel: no draft → hand-off on. A
          refused decide renders here; a gone one as status. */}
      {actionError && (
        <div className="px-3 pb-2">
          {gone
            ? <StatusNotice tone="info" message={actionError} />
            : <ErrorNotice variant="inline" message={actionError} askAgent />}
        </div>
      )}
    </div>
  )
}

/* ── Links tab ────────────────────────────────────────────────────────────────
 * One scannable list of the links this session surfaced, with a search box that
 * filters by label and URL. Files are NOT listed here: the pinned Files tab
 * browses the project tree and its git working-tree status, which is the
 * general "what changed" view — this tab is only the URLs the conversation
 * referenced. */
function LinksTab({
  sources, issues, navLinks, navResolving,
}: {
  sources?: PullRequestLink[]
  issues?: PullRequestLink[]
  navLinks?: ExtractedLink[]
  navResolving?: boolean
}) {
  const [query, setQuery] = useState('')

  // Hide links that already have a RICH panel of their own — the Changes tab's
  // `sources` and the Issues tab's `issues`. Keep every other link, including
  // cr-classified hosts (Bitbucket, self-hosted, code reviews) and
  // non-allowlisted issue hosts that neither parser can render, so they stay
  // reachable here instead of vanishing from the panel.
  const richUrls = new Set([...(sources || []), ...(issues || [])].map(s => resourceKey(s.url)))
  const resourceLinks = dedupResourceLinks((navLinks || []).filter(l => !richUrls.has(resourceKey(l.url))))

  const q = query.trim().toLowerCase()
  const filteredLinks = q
    ? resourceLinks.filter(l => (l.label || '').toLowerCase().includes(q) || l.url.toLowerCase().includes(q))
    : resourceLinks

  const isEmpty = resourceLinks.length === 0
  const noMatches = !isEmpty && filteredLinks.length === 0
  // Only offer the search box once the list is long enough that scanning it by
  // eye stops being the faster option — a short list needs no filter. The
  // `query` clause matters: the box must stay mounted while a query is active,
  // or a filter that shrinks the list below the threshold would unmount its own
  // input and keep filtering invisibly, with no way to clear it.
  const showSearch = resourceLinks.length > 5 || query !== ''
  return (
    <div className="flex-1 flex flex-col overflow-hidden">
      {showSearch && (
        <div className="px-3 pt-2 pb-0.5 shrink-0">
          <div className="relative">
            <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted/60 pointer-events-none" />
            <input
              type="text"
              value={query}
              onChange={e => setQuery(e.target.value)}
              placeholder={i18nT('pages.chat.activityViewer.search_files')}
              className="w-full h-7 pl-8 pr-8 rounded-md bg-bg-elevated border border-border text-[12px] text-text placeholder:text-muted/50 focus:outline-hidden focus-visible:border-border-strong transition-colors"
              aria-label={i18nT('pages.chat.activityViewer.search_files')}
            />
            {query && (
              <button
                onClick={() => setQuery('')}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 p-1 rounded text-muted/50 hover:text-text transition-colors bg-transparent border-none cursor-pointer"
                title={i18nT('pages.chat.activityViewer.clear')}
                aria-label={i18nT('pages.chat.activityViewer.clear')}
              >
                <X size={12} />
              </button>
            )}
          </div>
        </div>
      )}
      <div className="flex-1 overflow-y-auto py-1.5">
        {isEmpty ? (
          <div className="flex-1 flex items-center justify-center text-muted text-[13px] py-8">{i18nT('pages.chat.activityViewer.no_links_yet')}</div>
        ) : noMatches ? (
          <div className="flex-1 flex items-center justify-center text-muted text-[13px] py-8">{i18nT('pages.chat.activityViewer.no_matches')}</div>
        ) : (
          <div className="px-3 mb-2">
            <PanelSectionHeader
              label={i18nT('pages.chat.activityViewer.resources')}
              count={filteredLinks.length}
              className="mt-1 mb-0.5"
              trailing={navResolving
                ? <span className="text-[10px] text-accent animate-pulse">{i18nT('pages.chat.activityViewer.resolving_2')}</span>
                : undefined}
            />
            <div className="flex flex-col">
              {filteredLinks.map((link, i) => (
                <ResourceRow key={i} link={link} />
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

// Re-exported so the symbol `ActivityViewer` exported before this extraction
// stays importable from here; the implementation lives in `utils/diffLineCounts`
// so a pure test need not pull this page's module graph.
export { countDiffStats }

/* ── Main component ── */

/* ── Resource-link list row ──────────────────────────────────────────────────
 * One row of the Links tab, left to right: a fixed-width type icon (pull-request
 * glyph in accent for code reviews, a filled dot in ok for provider issues, link
 * glyph in muted otherwise), the link label, the host as a dimmed subtitle, and
 * a trailing external-link arrow in the row's right slot. The whole row is the
 * anchor, so any part of it opens the link in a new tab. */
function ResourceRow({ link }: { link: ExtractedLink }) {
  const { Icon, colorCls } = link.type === 'cr'
    ? { Icon: GitPullRequest, colorCls: 'text-accent' }
    : link.type === 'issue'
      ? { Icon: CircleDot, colorCls: 'text-ok' }
      : { Icon: LinkIcon, colorCls: 'text-muted' }
  const typeLabel = resourceTypeLabel(link.type)
  let host = ''
  try { host = new URL(link.url).hostname.replace(/^www\./, '') } catch { host = link.url }
  return (
    <a
      href={link.url}
      target="_blank"
      rel="noopener noreferrer"
      className="group flex items-center gap-2 px-2 py-1 rounded-md hover:bg-bg-hover transition-colors no-underline"
      title={link.url}
    >
      <Icon size={14} className={`shrink-0 ${colorCls}`} aria-hidden="true" />
      {/* The icon carries the type VISUALLY; this keeps a text alternative so
       *  the type is not conveyed by shape/colour alone (it would otherwise be
       *  invisible to a screen reader). sr-only costs no layout, so it does not
       *  shift the label off the row's left text edge. */}
      <span className="sr-only">{typeLabel}</span>
      <span className="min-w-0 flex-1 flex flex-col leading-tight">
        <span className="text-[12.5px] text-text truncate">{link.label}</span>
        {host && <span className="text-[10.5px] text-muted/80 truncate">{host}</span>}
      </span>
      <ExternalLink size={12} className="shrink-0 text-muted/40 group-hover:text-muted transition-colors" />
    </a>
  )
}

/* ── SessionArtifactsTab ─────────────────────────────────────────────────────
 *
 * Two sections, so the tab is both a session view AND a library browser:
 *
 *  A. "This session" — everything this session was involved with, from TWO
 *     inputs:
 *       1. Artifacts scoped by `?touched_by=` — the session's *involvement*
 *          scope, not just its output: artifacts it created, read, edited,
 *          iterated on or reverted (the backend unions the create-time
 *          `session_key` with every event's `session_id`). Includes each
 *          `<mcwidget>` the agent emitted, which the backend auto-registers
 *          unpinned (kiro_crew/widget_artifacts.py). These have no filesystem
 *          path — a widget's HTML lives inline in the message.
 *       2. The session's bound companion artifact, if any. A session started
 *          from an artifact's detail page carries `slot.artifact`, persisted in
 *          the history meta line — so the binding still resolves after the user
 *          leaves the detail page, picks the session up on the main chat page,
 *          and opens this tab. Listed even when the agent never touched the
 *          artifact, because the binding itself is the association.
 *
 *  B. "From your library" — a search field that pulls a SPECIFIC prior artifact
 *     into this session (results de-duped against section A), plus a link to the
 *     full /artifacts page. This replaces the old inline library mirror: the
 *     panel stays scoped to the conversation, and the /artifacts page remains
 *     the home for browsing the whole library.
 *
 * Every row is a real artifact RECORD. This tab used to also list "session
 * documents" — plain files the agent wrote, admitted purely on their extension
 * (`.md`/`.txt`/`.rst`/…) — which meant any scratch note appeared here as if it
 * were an artifact. Files belong to the Files tab; the library is curated, so
 * getting into it is an explicit act. Plain-file rows are gone, and with them the
 * doc↔artifact-twin reconciliation the two overlapping inputs required.
 */
type SessionArtifactRow = {
  key: string
  name: string
  sub: string
  slug: string
  /** True only for a chat-emitted widget the store auto-registered and that is
   *  still unpinned — the one state where the row offers "save permanently".
   *  See `savePermanently` on the row component for why nothing else does. */
  offerSave: boolean
}

/** `Btn` restyled as an inline text link, for the tab's navigation controls. */
const PANEL_LINK_BTN = 'border-transparent bg-transparent text-accent hover:underline hover:border-transparent hover:bg-transparent'

/** Cap on library search results shown inline — the panel is a ~460px rail, so
 *  a search that matches half the library still shows a readable slice, and the
 *  "Browse all" link goes to the full /artifacts page for the rest. */
const LIBRARY_SEARCH_CAP = 20

/** Project one artifact record onto a row. Single mapper so a section-A row and
 *  its section-B twin can never disagree about what the row offers. */
const toRow = (a: Artifact): SessionArtifactRow => ({
  key: `artifact:${a.slug}`,
  name: a.name || a.slug,
  sub: a.kind,
  slug: a.slug,
  offerSave: !!a.auto_registered && !a.pinned,
})

function SessionArtifactsTab({ slot, onArtifactOpen }: { slot: string; onArtifactOpen?: (slug: string) => void }) {
  const qc = useQueryClient()
  // Artifact rows have no filesystem path, so the file-open path can't
  // serve them; `onArtifactOpen` is their twin and opens an artifact tab in this
  // same panel. It is optional because this tab also renders outside a chat (no
  // panel to open into), where the standalone detail page stays the target.
  const navigate = useNavigate()
  // Under the ['artifacts'] prefix, so every frame that re-reads the library below
  // (`artifact_update`, a refresh, a reconnect) re-reads this chat's list with it.
  const { data: artifactData, isFetching: artifactsFetching, isError: artifactsError } = useQuery<{ artifacts: Artifact[] }>({
    queryKey: ['artifacts', 'session-records', slot],
    queryFn: () => api.artifacts({ touchedBy: slot }),
    enabled: !!slot,
  })
  // The whole library, for section B. Its own query key so the session query's
  // invalidations don't force a refetch of the (larger) library list and vice
  // versa; both still refresh on the shared ['artifacts'] invalidation below.
  const { data: libraryData, isFetching: libraryFetching, isError: libraryError } = useQuery<{ artifacts: Artifact[] }>({
    queryKey: ['artifacts', 'panel-library'],
    queryFn: () => api.artifacts({}),
  })
  // Companion binding for this slot. Narrowed to the primitive so an unrelated
  // slot field changing (message count, running flag) can't re-render the tab.
  const boundArtifactSlug = useAppSelector(
    s => slotRowByKey(s.dashboard.slots, slot)?.artifact || '',
  )
  // The sidebar folder this chat is filed in, if any: it adds a "Browse this
  // folder" link that opens the library scoped to the chats in that folder and
  // its sub-folders.
  const slotFolderId = useAppSelector(
    s => slotRowByKey(s.dashboard.slots, slot)?.folder_id || '',
  )
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ['artifacts'] })
  }
  const pinMut = useMutation({
    // Real session key, not the transport's shared placeholder: this pin is made
    // on behalf of THIS chat slot, so a restricted (incognito) slot must be gated.
    mutationFn: (slug: string) =>
      api.setArtifactPinned(slug, true, slot ? `dashboard:${slot}` : undefined),
    onSuccess: invalidate,
  })
  const busySlug = pinMut.isPending ? (pinMut.variables as string) : null
  // A refused save used to just un-busy the row. The backend reason (when it
  // gives one) is the journal key, so it goes in `message`; the fixed lead is
  // the title.
  const pinErrorReason = pinMut.isError ? (pinMut.error instanceof Error ? pinMut.error.message : '') : ''

  const rows = useMemo<SessionArtifactRow[]>(() => {
    const out: SessionArtifactRow[] = (artifactData?.artifacts || []).map(toRow)
    // The bound companion artifact belongs in this section even if the agent
    // never touched it, so it is added when the touched_by scan didn't already
    // return it. Its metadata comes from the library list rather than a second
    // query; if the library hasn't loaded (or the artifact was deleted while the
    // binding lingers) there is nothing to render, so skip it rather than
    // inventing a placeholder row.
    if (boundArtifactSlug && !out.some(r => r.slug === boundArtifactSlug)) {
      const bound = (libraryData?.artifacts || []).find(a => a.slug === boundArtifactSlug)
      if (bound) out.unshift(toRow(bound))
    }
    return out
  }, [artifactData, boundArtifactSlug, libraryData])

  // Section B: the library minus whatever section A already shows. Both sides
  // are artifact records now, so slug is the whole join — the extra
  // `source_path` join this used to carry existed only to reconcile a
  // file-backed artifact against its plain-file twin row, and there are no
  // plain-file rows left to reconcile against.
  const libraryRows = useMemo<SessionArtifactRow[]>(() => {
    const shownSlugs = new Set(rows.map(r => r.slug).filter(Boolean))
    return (libraryData?.artifacts || [])
      .filter(a => !shownSlugs.has(a.slug))
      .map(a => ({ ...toRow(a), key: `lib:${a.slug}` }))
  }, [libraryData, rows])

  const loading = artifactsFetching
  const libraryTotal = libraryData?.artifacts?.length ?? 0
  // Search the library (section-A items already excluded) as a pull-in
  // affordance. Results appear ONLY while a query is present — an empty query
  // never dumps the whole library inline; that is what the /artifacts page is for.
  const [libQuery, setLibQuery] = useState('')
  const filteredLibrary = useMemo<SessionArtifactRow[]>(() => {
    const q = libQuery.trim().toLowerCase()
    if (!q) return []
    return libraryRows.filter(r => r.name.toLowerCase().includes(q)).slice(0, LIBRARY_SEARCH_CAP)
  }, [libQuery, libraryRows])

  const openRow = useCallback((r: SessionArtifactRow) => {
    if (!r.slug) return
    // Panel tab when a host provided one (the chat case); otherwise fall back
    // to the standalone page so this row is never a dead click.
    if (onArtifactOpen) onArtifactOpen(r.slug)
    else navigate(`/artifacts/${r.slug}`)
  }, [onArtifactOpen, navigate])
  const savePermanently = useCallback((r: SessionArtifactRow) => {
    if (r.slug) pinMut.mutate(r.slug)
  }, [pinMut])
  const rowBusy = useCallback(
    (r: SessionArtifactRow) => !!r.slug && busySlug === r.slug,
    [busySlug],
  )

  // Still loading with nothing resolved yet — show a single spinner line rather
  // than flashing the empty hero before data lands.
  if ((loading || libraryFetching) && rows.length === 0 && libraryTotal === 0) {
    return (
      <div className="flex-1 overflow-y-auto py-1.5">
        <div className="flex-1 flex items-center justify-center text-muted text-[13px] py-8">
          {i18nT('pages.chat.activityViewer.loading')}
        </div>
      </div>
    )
  }

  return (
    <div className="flex-1 overflow-y-auto py-1.5">
      <div className="px-3 flex flex-col">
        {/* Read failures first: without these a failed load rendered as the
            "nothing touched yet" hero, which is a claim the panel cannot make.
            Side panel with no draft → hand-off on for all three. */}
        {artifactsError && (
          <ErrorNotice className="mb-2" message={i18nT('pages.chat.activityViewer.artifacts_load_failed')} askAgent />
        )}
        {libraryError && (
          <ErrorNotice className="mb-2" message={i18nT('pages.chat.activityViewer.library_load_failed')} askAgent />
        )}
        {pinMut.isError && (
          <ErrorNotice
            className="mb-2"
            title={pinErrorReason ? i18nT('pages.chat.activityViewer.artifact_save_failed') : undefined}
            message={pinErrorReason || i18nT('pages.chat.activityViewer.artifact_save_failed')}
            askAgent
            onDismiss={() => pinMut.reset()}
          />
        )}
        {/* Section A — this session. When the session has touched nothing yet, a
            short hero explains what the panel collects instead of an empty heading. */}
        {rows.length > 0 ? (
          <>
            <PanelSectionHeader
              label={i18nT('pages.chat.activityViewer.artifacts_this_session')}
              count={rows.length}
              className="mt-0.5 mb-0.5"
              trailing={slot ? (
                <Btn
                  type="button"
                  onClick={() => navigate(`/artifacts?touched_by=${encodeURIComponent(slot)}`)}
                  className={`shrink-0 px-1 py-0 text-[11px] ${PANEL_LINK_BTN}`}
                >
                  {i18nT('pages.chat.activityViewer.artifacts_open_session_in_library')}
                </Btn>
              ) : undefined}
            />
            {rows.map(r => (
              <ArtifactListRow key={r.key} row={r} busy={rowBusy(r)} onOpen={openRow} onSave={savePermanently} />
            ))}
          </>
        ) : (
          <div className="flex flex-col items-center text-center px-4 pt-6 pb-1">
            <Component size={22} className="text-muted/50" />
            <div className="mt-2.5 text-[13px] font-medium text-text">
              {i18nT('pages.chat.activityViewer.artifacts_empty_title')}
            </div>
            <div className="mt-1 text-[12px] text-muted leading-snug max-w-[260px]">
              {i18nT('pages.chat.activityViewer.artifacts_empty_hint')}
            </div>
          </div>
        )}
        {/* Section B — bridge to the wider library: search to pull a specific
            artifact into this session, plus a link to the full /artifacts page.
            Replaces the old inline library mirror. */}
        {libraryTotal > 0 && (
          <div className={rows.length > 0 ? 'mt-3' : 'mt-4'}>
            <PanelSectionHeader
              label={i18nT('pages.chat.activityViewer.artifacts_from_library')}
              className="mb-1.5"
            />
            <div className="relative">
              <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted pointer-events-none" />
              <input
                type="text"
                value={libQuery}
                onChange={e => setLibQuery(e.target.value)}
                placeholder={i18nT('pages.chat.activityViewer.artifacts_search_library')}
                aria-label={i18nT('pages.chat.activityViewer.artifacts_search_library')}
                className="w-full text-[12px] pl-7 pr-2.5 py-1.5 rounded-md bg-bg border border-border text-text placeholder:text-muted focus:outline-hidden focus-visible:border-accent transition-colors"
              />
            </div>
            {libQuery.trim() && (
              filteredLibrary.length > 0 ? (
                <div className="mt-1">
                  {filteredLibrary.map(r => (
                    <ArtifactListRow key={r.key} row={r} busy={rowBusy(r)} onOpen={openRow} onSave={savePermanently} />
                  ))}
                </div>
              ) : (
                <div className="mt-2 px-2 text-[11.5px] text-muted">
                  {i18nT('pages.chat.activityViewer.no_matches')}
                </div>
              )
            )}
            <div className="self-start mt-1.5 flex flex-wrap items-center gap-x-1">
              {slotFolderId && (
                <Btn
                  type="button"
                  onClick={() => navigate(`/artifacts?chat_folder=${encodeURIComponent(slotFolderId)}`)}
                  className={`px-2 py-1 text-[11.5px] ${PANEL_LINK_BTN}`}
                >
                  {i18nT('pages.chat.activityViewer.artifacts_browse_folder')}
                </Btn>
              )}
              <Btn
                type="button"
                onClick={() => navigate('/artifacts')}
                className={`px-2 py-1 text-[11.5px] ${PANEL_LINK_BTN}`}
              >
                {i18nT('pages.chat.activityViewer.artifacts_browse_all', { count: libraryTotal })}
              </Btn>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

/** One row of the Artifacts tab — always a real artifact record.
 *  Module-scope (not nested in SessionArtifactsTab): a nested definition would
 *  be a new component type on every render, remounting every row and dropping
 *  the save button's pending state mid-flight. */
function ArtifactListRow({ row, busy, onOpen, onSave }: {
  row: SessionArtifactRow
  busy: boolean
  onOpen: (row: SessionArtifactRow) => void
  onSave: (row: SessionArtifactRow) => void
}) {
  return (
    <div className="flex items-center gap-2 px-2 py-1 rounded-md hover:bg-bg-hover transition-colors">
      <button
        type="button"
        onClick={() => onOpen(row)}
        className="flex items-center gap-2 min-w-0 flex-1 text-left bg-transparent border-none cursor-pointer p-0"
        title={i18nT('pages.chat.activityViewer.open_artifact')}
      >
        {/* Identity glyph. Deliberately NOT reused as the action icon on the
            right: two of the same glyph in one row, only one of them clickable,
            reads as a rendering bug. */}
        <Component size={14} className="text-accent shrink-0" />
        <span className="min-w-0 flex-1 leading-tight">
          <span className="block text-[12.5px] text-text truncate">{row.name}</span>
          <span className="block text-[10.5px] text-muted/80 truncate">{row.sub}</span>
        </span>
      </button>
      {/* "Save permanently", and ONLY for a chat-emitted widget that is still
          unpinned. That is the single case where the flag changes an outcome:
          the store sweeps auto-registered widgets oldest-first past
          MAX_AUTO_WIDGET_ARTIFACTS (200) unless they are pinned
          (kiro_crew/artifacts.py — prune_auto_widgets). For an explicitly
          created artifact nothing sweeps it, so the same control would promise
          safety it isn't providing. One-way by design: there is no un-save
          affordance here, because the only thing un-saving buys is
          eligibility for deletion. */}
      {row.offerSave && (
        <button
          type="button"
          disabled={busy}
          data-testid={`artifact-save-${row.slug}`}
          onClick={() => onSave(row)}
          className="shrink-0 p-1 rounded transition-colors bg-transparent border-none cursor-pointer disabled:cursor-default text-muted/50 hover:text-accent"
          title={i18nT('pages.chat.activityViewer.artifact_save_permanently')}
          aria-label={i18nT('pages.chat.activityViewer.artifact_save_permanently_aria', { name: row.name })}
        >
          {busy ? <LoaderIcon size={13} className="animate-spin" /> : <BookmarkPlus size={13} />}
        </button>
      )}
    </div>
  )
}

export default function ActivityViewer({ subagents, toolLog, open, onToggle, slot, onFileOpen, onFolderOpen, onArtifactOpen, navLinks, navResolving, view, sources, selectedSourceUrl, onSelectSource, onReconcileSource, onDismissSource, issues, selectedIssueUrl, onSelectIssue, onReconcileIssue, onAddToChat, pins, pinsLoading, onJumpToPin, onPutPinInComposer, onUnpin, slotTitle, chatMode, remoteEnvironmentName }: {
  /** Set when the session runs on a remote environment: the Git view then
   *  shows the guest's checkout instead of the gateway's local one. */
  remoteEnvironmentName?: string
  subagents: Record<string, SubagentActivity>; toolLog: ToolActivity[]; open: boolean; onToggle: () => void; slot: string
  onFileOpen?: (path: string) => void; onArtifactOpen?: (slug: string) => void
  /** Side Chat's folder opener: a folder a side reply names opens as a panel tab. */
  onFolderOpen?: (path: string) => void
  navLinks?: ExtractedLink[]; navResolving?: boolean
  sources?: PullRequestLink[]; selectedSourceUrl?: string; onSelectSource?: (url: string) => void; onReconcileSource?: (url: string) => void; onDismissSource?: (url: string) => void; onAddToChat?: (text: string) => void
  /** Issue links mentioned in this session, plus the Issues tab's own selection. */
  issues?: PullRequestLink[]; selectedIssueUrl?: string; onSelectIssue?: (url: string) => void; onReconcileIssue?: (url: string) => void
  /** Pinned messages for this session (Pins tab). Passed down rather than
   *  queried here so the jump stays with ChatPage, which owns the transcript
   *  and can page older history in when the target is out of the loaded window.
   *  `slotTitle` / `chatMode` only shape the copyable deep link. */
  pins?: ChatPin[]
  pinsLoading?: boolean
  onJumpToPin?: (messageTs: string, mid?: string) => void
  onPutPinInComposer?: (messageTs: string, mid?: string) => boolean | void
  onUnpin?: (id: string) => void
  slotTitle?: string
  chatMode?: string
  /** When set, render ONLY this view and hide the internal SegmentedControl.
   *  Used by SidePanel, which owns the top-level tab strip. */
  view?: 'changes' | 'issues' | 'subagents' | 'logs' | 'crewlog' | 'context' | 'links' | 'artifacts' | 'side' | 'workflows' | 'git' | 'summary' | 'pins'
}) {
  const dispatch = useAppDispatch()
  const [, setSelected] = useState(0)
  const reduxTab = useAppSelector(s => s.chat.activityTab)
  const [tab, setTab] = useState<'changes' | 'issues' | 'subagents' | 'workflows' | 'logs' | 'links' | 'side' | 'artifacts'>(reduxTab === ('nav' as string) ? 'changes' : reduxTab)
  const hasSources = (sources?.length || 0) > 0
  const hasIssues = (issues?.length || 0) > 0
  const explicitTab = useRef(false)
  const containerRef = useRef<HTMLDivElement>(null)
  // Exception-first ordering: agents needing attention (failed, stalled,
  // retrying, pending approval) sort to the top; the healthy/finished
  // majority follows. Stable within a rank (insertion order preserved).
  const ids = useMemo(() => {
    const rank = (a: SubagentActivity | undefined) => {
      if (!a) return 9
      if (a.status === 'error') return 0
      if (a.retrying) return 1
      if (a.stalled) return 2
      if (a.status === 'pending') return 3
      if (a.status === 'running' || a.status === 'tool') return 4
      if (a.status === 'stopped') return 5
      return 6 // done
    }
    return Object.keys(subagents).sort((x, y) => rank(subagents[x]) - rank(subagents[y]))
  }, [subagents])
  const hasSubagents = ids.length > 0
  // Agents accepted but not yet started — queued behind the concurrency cap /
  // stagger gate, so they have no per-agent entry in `subagents` yet. Without
  // this the panel renders "No subagents running" during the entire ramp of a
  // freshly-accepted wave, which is flatly false and the single most confusing
  // state this panel had.
  const queuedCount = useAppSelector(s => s.chat.subagentQueued?.[slot] ?? 0)
  // Why they wait, when the gateway said (memory floor, critical posture, a
  // paused adaptive cap); undefined keeps the concurrency text below.
  const queuedReason = useAppSelector(s => s.chat.subagentQueuedReason?.[slot])
  // Render cap: bounds DOM at 60-100 agents; exceptions are always within
  // the cap thanks to the ordering above.
  const [showAllSubagents, setShowAllSubagents] = useState(false)
  const visibleIds = showAllSubagents ? ids : ids.slice(0, 30)
  const cappedCount = ids.length - visibleIds.length
  // 1-click transcript: a chip row click selects an agent — ensure it is
  // rendered (even past the cap), scrolled to, expanded, and disk-loaded.
  const selectedSubagentId = useAppSelector(s => s.chat.selectedSubagentId)
  const dispatchRedux = useAppDispatch()
  useEffect(() => {
    if (selectedSubagentId && !visibleIds.includes(selectedSubagentId) && ids.includes(selectedSubagentId)) {
      setShowAllSubagents(true)
    }
  }, [selectedSubagentId, visibleIds, ids])
  const terminalIds = useMemo(
    () => ids.filter(id => ['done', 'error', 'stopped'].includes(subagents[id]?.status ?? '')),
    [ids, subagents],
  )
  const failedRetryableIds = useMemo(
    () => ids.filter(id => subagents[id]?.status === 'error' && !id.startsWith('native:')),
    [ids, subagents],
  )
  const [retryingFailed, setRetryingFailed] = useState(false)
  // Outcome of the last batch control (retry-failed / dismiss-done) that did
  // not fully succeed. Both used to discard their settled results, so a
  // rejected retry or a refused delete was invisible.
  const [batchError, setBatchError] = useState<string | null>(null)
  const retryFailed = useCallback(() => {
    setRetryingFailed(true)
    setBatchError(null)
    Promise.allSettled(failedRetryableIds.map(id => api.spawnRetry(id)))
      .then(results => {
        // A `409 retry_superseded` means the run already has a successor, so it
        // is not a failure to report; an all-benign batch shows no notice.
        const rejected = results.filter(r => r.status === 'rejected' && !isBenignSupersededRetry(r.reason)).length
        if (rejected > 0) setBatchError(i18nT('pages.chat.activityViewer.retry_failed_error', { count: rejected }))
      })
      .finally(() => setRetryingFailed(false))
  }, [failedRetryableIds])
  const dismissDone = useCallback(() => {
    // Slot-scoped by construction: delete exactly this slot's terminal cards
    // by id via DELETE /api/spawn/{id}. There is no global clear route, so a
    // cross-session wipe is not reachable from here.
    // The local clear stays optimistic; a delete the gateway refuses while it
    // still holds the card is reported, so the user knows the card can return.
    setBatchError(null)
    // A retired card is one the inventory already showed the backend holds no
    // record of, so it is cleared locally only: a DELETE would 404.
    const serverIds = terminalIds.filter(id => !isSpawnApprovalRetired(subagents[id]))
    void Promise.allSettled(serverIds.map(id => api.spawnDelete(id))).then(results => {
      // A 404 means the gateway holds no record that could draw the card again
      // (a native card from an earlier turn, a run with no folder or log entry),
      // so the local clear was the whole dismissal. Any other refusal leaves a
      // record that can bring the card back, and is reported.
      if (results.some(r => r.status === 'rejected' && !isNotFoundError(r.reason))) {
        setBatchError(i18nT('pages.chat.activityViewer.dismiss_failed'))
      }
    })
    dispatchRedux(clearTerminalSubagents({ slot }))
  }, [dispatchRedux, slot, terminalIds, subagents])

  // A cron or channel tab's runs carry its linked session key (`runBelongsToSlot`).
  const linkedSessionKey = useAppSelector(s => slotRowByKey(s.dashboard.slots, slot)?.linked_session_key || '')
  // Dynamic Workflow runs (M6) — dedup + caching + self-managed polling.
  // Through the api client, which REJECTS on a non-OK response (its doc comment
  // states the rule: "never as 'no runs'") and carries the backend body as an
  // ApiError — the journal context the hand-off exists to recover. The raw
  // fetch this replaces mapped a failure to `{ runs: [] }`.
  const { data: wfRuns = [], isError: wfRunsError } = useQuery<WfRunRow[]>({
    queryKey: ['workflow-runs'],
    queryFn: () => api.workflowRuns().then(d => (Array.isArray(d?.runs) ? (d.runs as WfRunRow[]) : [])),
    enabled: open,
    // Fast only on the Workflows view or while this chat has a running run;
    // a slow heal tick otherwise, and no tick at all on a hidden tab.
    refetchInterval: query => workflowRunsPollInterval(view ?? tab, query.state.data, slot, linkedSessionKey),
    refetchIntervalInBackground: false,
  })
  const wfRunsForSlot = wfRuns.filter(r => runBelongsToSlot(r.session_key, slot, linkedSessionKey))
  // The tab's badge counts this chat's live KAS runs too (like the IDE's
  // "Workflows 1"); inert unless the KAS workflows preview is on.
  const kasLive = useKasSidebarActivity(slot ?? '')
  const { enabled: kasEnabled } = useKasWorkflowsEnabled()
  const wfRunningCount = wfRunsForSlot.filter(r => r.status === 'running').length + (kasLive?.count ?? 0)

  // Subagent events are subscribed eagerly at WS connect time — no need to toggle here.

  useEffect(() => { setTab(reduxTab === ('nav' as string) ? 'changes' : reduxTab); explicitTab.current = true }, [reduxTab])

  useEffect(() => {
    if (!open) return
    const handler = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault(); onToggle()
    }
    const el = containerRef.current
    el?.addEventListener('keydown', handler)
    return () => el?.removeEventListener('keydown', handler)
  }, [open, onToggle])

  // Auto-switch to subagents tab when subagents or spawn approvals first appear
  const hadSubagents = useRef(false)
  const hasSpawnApprovals = toolLog.some(e => e.type === 'approval' && isSpawnApproval(e))
  const hasSubagentActivity = hasSubagents || hasSpawnApprovals
  useEffect(() => {
    if (hasSubagentActivity && !hadSubagents.current && !explicitTab.current) setTab('subagents')
    hadSubagents.current = hasSubagentActivity
    explicitTab.current = false
  }, [hasSubagentActivity])

  if (!open) return null

  // When a `view` prop is supplied, SidePanel owns the tab strip — render only
  // that view and skip the internal SegmentedControl.
  const requestedTab = view ?? tab
  // The internal SegmentedControl lists a Changes segment only when there are
  // sources, so a `changes` selection with none left falls back to Links — the
  // segment that is always in the strip. The `!view` guard confines that to the
  // internal strip: under `view` mode SidePanel owns the strip and Changes is a
  // PINNED tab that is always present, so it stays on `changes` and renders its
  // own PR empty state, mirroring how the (unpinned) Issues view owns its empty
  // state. Every call site in the app passes `view`, so the internal strip — and
  // this fallback with it — is reachable only without one.
  const effectiveTab = requestedTab === 'changes' && !hasSources && !view ? 'links' : requestedTab

  const TABS: { key: typeof tab; label: string; icon: ReactNode; count?: number }[] = [
    ...(hasSources ? [{ key: 'changes' as const, label: i18nT('pages.chat.activityViewer.changes'), icon: <GitPullRequest size={13} />, count: sources!.length }] : []),
    ...(hasIssues ? [{ key: 'issues' as const, label: i18nT('pages.chat.activityViewer.issues'), icon: <CircleDot size={13} />, count: issues!.length }] : []),
    { key: 'links', label: i18nT('pages.chat.activityViewer.links'), icon: <LinkIcon size={13} />, count: navLinks?.length || 0 },
    { key: 'artifacts', label: i18nT('pages.chat.activityViewer.artifacts'), icon: <Component size={13} /> },
    { key: 'subagents', label: i18nT('pages.chat.activityViewer.subagents'), icon: <Bot size={13} />, count: ids.length + toolLog.filter(isSpawnApproval).length },
    { key: 'workflows', label: i18nT('pages.chat.activityViewer.workflows'), icon: <Workflow size={13} />, count: wfRunningCount },
    { key: 'logs', label: i18nT('pages.chat.activityViewer.logs'), icon: <ScrollText size={13} /> },
    { key: 'side', label: i18nT('pages.chat.activityViewer.side'), icon: <MessageCircleQuestionMark size={13} /> },
  ]

  return (
    // Focusable container so the imperative Escape keydown listener (attached to
    // containerRef in the effect above) has a focus target; the panel itself is
    // a region, not an interactive control.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
    <div ref={containerRef} role="region" aria-label={i18nT('pages.chat.activityViewer.activity')} className="flex flex-col h-full bg-bg relative" tabIndex={0}>
      {/* Tab bar — hidden when SidePanel drives the view via the `view` prop. */}
      {!view && (
        <div className="px-3 py-2 shrink-0 flex justify-center">
          <SegmentedControl
            segments={TABS}
            value={effectiveTab === 'context' || effectiveTab === 'crewlog' || effectiveTab === 'git' || effectiveTab === 'summary' || effectiveTab === 'pins' ? tab : effectiveTab}
            onChange={t => { setTab(t); explicitTab.current = true; dispatch(openActivityToTab(t)) }}
            layoutId="activity-tab"
          />
        </div>
      )}

      {/* Changes (pull request sources) view */}
      {effectiveTab === 'changes' && (
        <div className="flex-1 min-h-0 overflow-hidden">
          {hasSources ? (
            <PullRequestPanel
              sources={sources!}
              selectedUrl={selectedSourceUrl || ''}
              onSelect={onSelectSource || (() => {})}
              onReconcile={onReconcileSource}
              onDismiss={onDismissSource}
              onAddToChat={onAddToChat || (() => {})}
            />
          ) : (
            <div className="text-muted text-[13px] pt-8 px-6 text-center">
              {i18nT('pages.chat.activityViewer.no_pull_requests_yet')}
              {/* Says what the tab holds, so a first-time reader who expected
                  edited files under "Changes" learns where those live. */}
              <div className="mt-1 text-[12px] leading-snug">
                {i18nT('pages.chat.activityViewer.changes_empty_hint')}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Git: every repository this chat works in, the project's first */}
      {effectiveTab === ('git' as string) && (
        <div className="flex-1 min-h-0 overflow-hidden">
          {remoteEnvironmentName && slot ? (
            // A remote session's working tree is in its guest workspace.
            <RemoteGitPanel slot={slot} name={remoteEnvironmentName} loading={<ContentSkeleton rows={6} />} />
          ) : (
            <GitReposPanel slotKey={slot} onFileOpen={onFileOpen} />
          )}
        </div>
      )}

      {/* Issues (issue sources) view */}
      {effectiveTab === 'issues' && (
        <div className="flex-1 min-h-0 overflow-hidden">
          {hasIssues ? (
            <IssuePanel
              issues={issues!}
              selectedUrl={selectedIssueUrl || ''}
              onSelect={onSelectIssue || (() => {})}
              onReconcile={onReconcileIssue}
              onAddToChat={onAddToChat}
            />
          ) : (
            <div className="flex-1 flex items-center justify-center h-full text-muted text-[13px] py-8 px-6 text-center">
              {i18nT('pages.chat.activityViewer.no_issues_in_this_session_yet_mention_a_github_o')}
            </div>
          )}
        </div>
      )}

      {/* Subagents tab */}
      {effectiveTab === 'subagents' && (
        <div className="flex-1 overflow-y-auto py-2">
          {/* Batch controls (scale): retry failures, clear the finished pile */}
          {(failedRetryableIds.length > 0 || terminalIds.length > 0) && (
            <div className="mx-2 mb-2 flex flex-wrap items-center gap-1.5">
              {failedRetryableIds.length > 0 && (
                <button
                  className="flex items-center gap-1 text-[11px] px-2 py-1 rounded border border-accent/40 text-accent/80 hover:bg-accent/10 hover:text-accent cursor-pointer transition-all bg-transparent disabled:opacity-50 shrink-0 whitespace-nowrap"
                  onClick={retryFailed}
                  disabled={retryingFailed}
                  data-testid="retry-failed-btn"
                >
                  <RotateCcw size={11} className={retryingFailed ? 'animate-spin' : ''} /> {i18nT('pages.chat.activityViewer.retry_failed_count', { count: failedRetryableIds.length })}
                </button>
              )}
              {terminalIds.length > 0 && (
                <button
                  className="flex items-center gap-1 text-[11px] px-2 py-1 rounded border border-border text-muted hover:text-text hover:border-border-strong cursor-pointer transition-all bg-transparent shrink-0 whitespace-nowrap"
                  onClick={dismissDone}
                  data-testid="dismiss-done-btn"
                >
                  <X size={11} /> {i18nT('pages.chat.activityViewer.dismiss_done_count', { count: terminalIds.length })}
                </button>
              )}
            </div>
          )}
          {/* Batch-control outcome. Activity panel, no draft → hand-off on. */}
          {batchError && (
            <div className="mx-2 mb-2">
              <ErrorNotice message={batchError} askAgent onDismiss={() => setBatchError(null)} />
            </div>
          )}
          {/* Pending approvals */}
          {toolLog.filter(isSpawnApproval).map((entry, i) => (
            <ApprovalEntry key={entry.approval_id || `a${i}`} entry={entry} />
          ))}
          {/* Accepted-but-not-started banner: the only signal for a wave still
              behind the concurrency cap. Shown alongside started agents too,
              since a staggered ramp has both at once. */}
          {queuedCount > 0 && (
            <div
              className="mx-2 mb-2 flex items-center gap-1.5 text-[12px] text-muted rounded border border-dashed border-border px-2 py-1.5"
              data-testid="subagent-queued-banner"
              role="status"
            >
              <Clock size={12} className="shrink-0" aria-hidden />
              <span>
                {queuedCount} {queuedWaitText(queuedReason) ?? i18nT('pages.chat.activityViewer.waiting_to_start_queued_behind_the_concurrency_l')}
              </span>
            </div>
          )}
          {hasSubagents ? (
            <>
              {visibleIds.map((id, i) => (
                <SubagentPane
                  key={id}
                  a={subagents[id]}
                  slot={slot}
                  onClick={() => setSelected(i)}
                  selected={id === selectedSubagentId}
                />
              ))}
              {cappedCount > 0 && (
                <button
                  className="mx-2 mb-3 w-[calc(100%-16px)] text-[12px] text-muted hover:text-text py-2 rounded border border-dashed border-border cursor-pointer bg-transparent transition-colors"
                  onClick={() => setShowAllSubagents(true)}
                  data-testid="show-all-subagents"
                >
                  {i18nT('pages.chat.activityViewer.show_all_count', { count: ids.length })}
                </button>
              )}
            </>
          ) : toolLog.filter(isSpawnApproval).length === 0 && queuedCount === 0 && (
            <div className="flex flex-col items-center justify-center h-full text-muted/30 gap-2">
              <span className="text-[24px]"><Bot className="lucide-inline" /></span>
              <span className="text-[13px]">{i18nT('pages.chat.activityViewer.no_subagents_running')}</span>
            </div>
          )}
        </div>
      )}

      {/* Workflows tab (M6): live dynamic-workflow runs */}
      {effectiveTab === 'workflows' && (
        // No bottom padding under a step chat's composer, the panel's bottom
        // bar (`PANEL_BOTTOM_BAR` in KasStepComposer.tsx).
        <div className="flex-1 overflow-y-auto py-2 px-3 flex flex-col gap-2 has-[[data-panel-bottom-bar]]:pb-0">
          {/* A failed list read is not "no runs": say so above whatever the
              cache still holds. Status panel, no draft → hand-off on. */}
          {wfRunsError && (
            <ErrorNotice message={i18nT('pages.chat.activityViewer.workflow_runs_load_failed')} askAgent />
          )}
          {/* KAS runs this chat parents, above the Crew runs (only while the KAS
              workflows preview is on, the backend is KAS, and runs exist). */}
          <KasChatRuns slotKey={slot}>
            {hasKasRuns =>
              wfRunsForSlot.length === 0 ? (
                hasKasRuns ? null : (
                  <div className="flex flex-col items-center justify-center h-full text-muted/30 gap-2">
                    <span className="text-[24px]"><Workflow className="lucide-inline" /></span>
                    <span className="text-[13px]">{i18nT('pages.chat.activityViewer.no_workflow_runs')}</span>
                    <span className="text-[11px] text-center px-4">
                      {kasEnabled
                        ? i18nT('apps.workflows.kas.empty_hint')
                        : i18nT('pages.chat.activityViewer.ask_me_to_use_a_dynamic_workflow_to_runs_from_th')}
                    </span>
                  </div>
                )
              ) : (
                wfRunsForSlot.map(r => <WorkflowSidebarRow key={r.run_id} row={r} />)
              )
            }
          </KasChatRuns>
        </div>
      )}

      {/* Logs tab — LogViewer is an edge-to-edge page component; give it a
          little breathing room inside the panel. */}
      {effectiveTab === 'logs' && (
        <div className="flex-1 min-h-0 flex flex-col px-2 pb-2 pt-1">
          <LogViewer compact />
        </div>
      )}

      {/* Links tab */}
      {effectiveTab === 'links' && (
        <LinksTab
          sources={sources}
          issues={issues}
          navLinks={navLinks}
          navResolving={navResolving}
        />
      )}

      {/* Artifacts tab (in-session documents) */}
      {effectiveTab === 'artifacts' && <SessionArtifactsTab slot={slot} onArtifactOpen={onArtifactOpen} />}

      {/* Side tab */}
      {/* Sits next to Logs on purpose: both answer "what actually happened
          in THIS session" — Logs for the tool calls, this for the context
          that was injected around them. */}
      {effectiveTab === 'context' && <ContextBreakdownTab slot={slot} subagents={subagents} />}

      {/* Crew log — the five folds over this session's append-only record. Sits
          beside Logs and Context for the same reason they sit together: all
          three answer "what actually happened in THIS session", this one from
          the record the gateway wrote rather than from live client state. */}
      {effectiveTab === 'crewlog' && <CrewLogTab key={slot} slot={slot} loading={<ContentSkeleton rows={6} />} />}

      {/* Session summary — the goal-level view of this session, so returning to
          it does not mean re-reading the transcript. */}
      {effectiveTab === 'summary' && <SessionSummaryTab key={slot} slot={slot} />}

      {/* Pinned messages — the user's own bookmarks in this transcript. Grouped
          with Summary rather than given its own dock: both are ways back into
          the conversation, and a second right-hand column competing with this
          one is what made the standalone panel hard to place. */}
      {effectiveTab === 'pins' && (
        <div className="flex-1 min-h-0 overflow-hidden">
          <PinnedMessagesPanel
            pins={pins ?? []}
            loading={!!pinsLoading}
            slotKey={slot}
            slotTitle={slotTitle}
            mode={chatMode}
            onJumpToMessage={onJumpToPin ?? (() => {})}
            onPutInComposer={onPutPinInComposer}
            onUnpin={onUnpin ?? (() => {})}
          />
        </div>
      )}

      {effectiveTab === 'side' && <SideChat slot={slot} onFileOpen={onFileOpen} onFolderOpen={onFolderOpen} onArtifactOpen={onArtifactOpen} />}

      {/* Scroll to bottom button (tools tab only) */}
    </div>
  )
}
