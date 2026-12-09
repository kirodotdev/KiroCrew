/**
 * WorkflowsRuns — the "Runs" view of the Workflows tab (M6.5).
 *
 * Lists every workflow-backed run (newest-first), whether driven directly by a
 * dynamic workflow or published by TaskRunner. Each run loads the same event,
 * source, lifecycle-control, and save-to-library surfaces.
 *
 * Unlike the author/validate/run flow — which is proxied through the workflows
 * builtin-app backend at `/apps/workflows/api/*` — the run registry is served by
 * the gateway CORE API at `/api/workflows/*`. We poll the list every ~2s while
 * mounted (no WebSocket needed).
 *
 * Backend contract:
 *   GET  /api/workflows/runs            -> { runs: RunSummary[] }   (newest first)
 *   GET  /api/workflows/runs/{id}       -> RunDetail                (with events[])
 *   POST /api/workflows/runs/{id}/cancel -> { run_id, cancelled }
 */
import { useCallback, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Workflow as WorkflowIcon,
  CheckCircle2,
  XCircle,
  Loader2,
  Ban,
  ListTree,
  PauseCircle,
  Save,
} from 'lucide-react'
import { api } from '../../api/client'
import Modal from '../../components/Modal'
import ErrorNotice from '../../components/ErrorNotice'
import { Badge, Btn, Input } from '../../components/ui'
// Import shared view-model helpers from runModel directly (NOT from WorkflowsPage)
// so this module and WorkflowsPage do not form an import cycle.
import { isTerminalRunStatus, latestBudget, type WfEvent } from './runModel'
import type { RunPlan } from './planModel'
import WorkflowRunTree from './WorkflowRunTree'
import WorkflowRunGraph from './WorkflowRunGraph'
import WorkflowSourceCode from './WorkflowSourceCode'

import { i18nT } from '../../i18n/t'
import { RadioChipGroup, radioChip } from '../../components/RadioChipGroup'
import { apiTransport } from '../../api/apiTransport'
import { reportForError } from '../../utils/errorReport'
// Gateway CORE API base — distinct from the builtin-app proxy used by the
// author/validate/run flow (`/apps/workflows/api/*`).
const CORE_API_BASE = '/api/workflows'

const POLL_MS = 2000

async function coreGet<T>(path: string): Promise<T> {
  const r = await fetch(`${CORE_API_BASE}${path}`, { credentials: 'same-origin' })
  if (!r.ok) throw new Error(`GET ${path} → ${r.status}`)
  return r.json() as Promise<T>
}

async function corePost<T>(path: string): Promise<T> {
  const r = await apiTransport.request(`${CORE_API_BASE}${path}`, {
    method: 'POST',
    credentials: 'same-origin',
  })
  if (!r.ok) throw new Error(`POST ${path} → ${r.status}`)
  return r.json() as Promise<T>
}

// ---------------------------------------------------------------------------
// Contract types
// ---------------------------------------------------------------------------

export type RunStatus = 'running' | 'paused' | 'finished' | 'failed' | 'cancelled'

export interface RunSummary {
  run_id: string
  name: string
  status: RunStatus
  error: string | null
  error_code?: string | null
  author: string | null
  session_key: string | null
  event_count: number
  source_format?: 'python' | 'task-plan'
  driver?: 'workflow' | 'taskrunner' | string
  task_id?: string
  capabilities?: string[]
  workflow_id?: string
  workflow_slug?: string
  workflow_revision?: number
}

export interface RunDetail extends RunSummary {
  result: unknown
  source?: string
  /** What the script SAYS it will do, read off `source` by the backend. Absent when
   *  no plan is readable, which is why the graph reports "no plan" separately from
   *  "an empty plan". */
  plan?: RunPlan
  events: WfEvent[]
}

interface RunsListResponse {
  runs: RunSummary[]
}

interface CancelResponse {
  run_id: string
  cancelled: boolean
}

// ---------------------------------------------------------------------------
// Pure view-model helpers (unit-tested in WorkflowsRuns.test)
// ---------------------------------------------------------------------------

export interface StatusBadgeSpec {
  /** Badge variant accepted by the shared <Badge> component. */
  variant: 'ok' | 'err' | 'warn' | 'aim'
  label: string
  /** Whether this run is still in flight (and thus cancellable). */
  active: boolean
}

/**
 * Map a run status to its badge presentation. Unknown/missing statuses fall
 * back to a neutral "warn" badge so the list never renders a blank cell.
 */
export function statusBadge(status: string | null | undefined): StatusBadgeSpec {
  switch (status) {
    case 'running':
      return { variant: 'aim', label: i18nT('pages.projectsPage.running'), active: true }
    case 'paused':
      return { variant: 'warn', label: i18nT('pages.aidlc.dagView.paused'), active: false }
    case 'finished':
      return { variant: 'ok', label: i18nT('pages.devFleetPage.finished'), active: false }
    case 'failed':
      return { variant: 'err', label: i18nT('pages.agentsPage.failed'), active: false }
    case 'cancelled':
      return { variant: 'warn', label: i18nT('pages.chat.activityViewer.cancelled'), active: false }
    default:
      return { variant: 'warn', label: status ? String(status) : i18nT('apps.workflows.workflowsRuns.unknown'), active: false }
  }
}

export function canSaveRun(run: RunDetail | null | undefined): boolean {
  return !!(
    run?.source &&
    !run.workflow_id &&
    run.capabilities?.includes('save') &&
    (run.status === 'paused' || run.status === 'finished')
  )
}

function workflowSlug(name: string): string {
  return name
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64)
}

/** True when a run can be cancelled (i.e. it is still running). */
export function isCancellable(status: string | null | undefined): boolean {
  return statusBadge(status).active
}

/**
 * Whether the open run's detail is still polled. A workflow run cannot change once
 * it has ended (a rerun gets a new id), except for its checkpoint error, which the
 * final write sets or clears just after the status flips; the list row carries that
 * error, so a row that disagrees is read again. A host run (a TaskRunner project)
 * keeps polling: its host can retry it or edit its plan under the same id after it
 * ends. Until the list has loaded, and while its read is failing (its last row may
 * then be stale), the poll goes on; so does a listed run whose last detail read
 * failed, until a read succeeds and clears the error. A run gone from a loaded list
 * is polled until a read fails, so a deleted run's 404 is shown rather than its last
 * snapshot.
 */
function pollsRunDetail(
  detail: RunDetail | undefined,
  readFailed: boolean,
  list: { loaded: boolean; row: RunSummary | undefined },
): boolean {
  if (!list.loaded) return true
  if (!list.row) return !readFailed
  if (readFailed) return true
  return !(detail?.driver === 'workflow' && isTerminalRunStatus(detail.status) && detail.error === list.row.error)
}

export interface RunRow {
  run_id: string
  /** Display name, falling back to the run id when no name is set. */
  name: string
  status: RunStatus
  badge: StatusBadgeSpec
  author: string | null
  /** Number of agent_started events seen for this run. */
  agentCount: number
  eventCount: number
  cancellable: boolean
}

/**
 * Reduce the raw run list into render-ready rows: resolve a display name,
 * derive the status badge, and count agents (best-effort from event_count when
 * a per-agent count is not separately provided by the contract).
 *
 * The contract gives us `event_count` but not a separate agent count, so we
 * surface `event_count` as the event tally and expose `agentCount` derived
 * from any `agent_count`/`agents` field the gateway may attach — defaulting to
 * 0 when absent. This keeps the pure helper resilient to the frozen shape.
 */
export function summarizeRuns(runs: RunSummary[] | null | undefined): RunRow[] {
  if (!runs) return []
  return runs.map(r => {
    const badge = statusBadge(r.status)
    // The frozen summary shape only guarantees event_count. Some gateways
    // additionally attach an agent tally; read it defensively without
    // assuming a shape the contract does not promise.
    const extra = r as RunSummary & { agent_count?: number; agents?: unknown[] }
    const agentCount =
      typeof extra.agent_count === 'number'
        ? extra.agent_count
        : Array.isArray(extra.agents)
          ? extra.agents.length
          : 0
    return {
      run_id: r.run_id,
      name: r.name && r.name.trim() ? r.name : r.run_id,
      status: r.status,
      badge,
      author: r.author ?? null,
      agentCount,
      eventCount: typeof r.event_count === 'number' ? r.event_count : 0,
      cancellable: badge.active,
    }
  })
}

/**
 * The contract says the list arrives newest-first. We keep that order but make
 * it explicit/idempotent: pin any still-running runs to the top (so live work
 * is always visible) while otherwise preserving the server's order. Pure and
 * non-mutating — returns a new array.
 */
export function orderRuns(rows: RunRow[]): RunRow[] {
  const running = rows.filter(r => r.cancellable)
  const rest = rows.filter(r => !r.cancellable)
  return [...running, ...rest]
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

/** `set` with `id` added (`on`) or removed (`!on`); the same object when unchanged. */
function withMember(set: ReadonlySet<string>, id: string, on: boolean): ReadonlySet<string> {
  if (set.has(id) === on) return set
  const next = new Set(set)
  if (on) next.add(id)
  else next.delete(id)
  return next
}

/** `record` without `key`; the same object when it had none. */
function withoutKey(record: Readonly<Record<string, string>>, key: string): Readonly<Record<string, string>> {
  if (!(key in record)) return record
  const { [key]: _dropped, ...rest } = record
  return rest
}

export default function WorkflowsRuns({ embedded = false }: { embedded?: boolean }) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  // The run the Save dialog is open for (null: closed). Bound when the dialog
  // opens, so a selection change while it is open cannot retarget the save.
  const [saveFor, setSaveFor] = useState<string | null>(null)
  const saveOpen = saveFor !== null
  const saveForRef = useRef(saveFor)
  saveForRef.current = saveFor
  const [saveName, setSaveName] = useState('')
  const [saveSlug, setSaveSlug] = useState('')
  const [saveDescription, setSaveDescription] = useState('')
  // What a Cancel or a Save did, kept per run id. A run shows only its own
  // outcomes: an action on one run can finish while another run is open, and
  // two cancels or two saves can be in flight at once.
  const [cancelling, setCancelling] = useState<ReadonlySet<string>>(() => new Set())
  const [cancelErrors, setCancelErrors] = useState<Readonly<Record<string, string>>>({})
  const [savedSlugs, setSavedSlugs] = useState<Readonly<Record<string, string>>>({})
  const [saveFailed, setSaveFailed] = useState<ReadonlySet<string>>(() => new Set())
  // Tree or graph for the SAME snapshot — a mode on this panel rather than a second
  // tab, so the graph reads one data source and costs nothing when unused. Local, not
  // persisted: which question a reader is asking changes run to run.
  const [viewMode, setViewMode] = useState<'tree' | 'graph'>('tree')
  const queryClient = useQueryClient()

  // Run list — react-query polling (dedup + caching + self-managed cleanup).
  const { data: runs = [], error: listErrorObj, isSuccess: listLoaded } = useQuery({
    queryKey: ['workflow-runs'],
    queryFn: () => coreGet<RunsListResponse>('/runs').then(r => r.runs ?? []),
    refetchInterval: POLL_MS,
  })
  const listError = listErrorObj instanceof Error ? listErrorObj.message : listErrorObj ? String(listErrorObj) : null

  // Selected-run detail — fetched while a run is selected, and polled while it can still
  // change (`pollsRunDetail`). The plan is asked for ONLY in graph mode: deriving it
  // parses the script on the server, and the tree never draws it, so tree polling must
  // not pay for it. The flag is part of the cache key, or switching modes would read a
  // cached planless snapshot back.
  const wantPlan = viewMode === 'graph'
  const list = { loaded: listLoaded, row: runs.find(r => r.run_id === selectedId) }
  const { data: detail = null, error: detailErrorObj } = useQuery({
    queryKey: ['workflow-run-detail', selectedId, wantPlan],
    queryFn: () =>
      coreGet<RunDetail>(
        `/runs/${encodeURIComponent(selectedId!)}${wantPlan ? '?plan=1' : ''}`,
      ),
    enabled: !!selectedId,
    refetchInterval: query =>
      pollsRunDetail(query.state.data, query.state.status === 'error', list) ? POLL_MS : false,
  })

  // Cancel — mutation that invalidates both queries so the list + detail refresh.
  // The hook-level callbacks run for every cancel, not only the latest one.
  const cancelMutation = useMutation({
    mutationFn: (id: string) => corePost<CancelResponse>(`/runs/${encodeURIComponent(id)}/cancel`),
    onMutate: id => {
      setCancelling(prev => withMember(prev, id, true))
      setCancelErrors(prev => withoutKey(prev, id))
    },
    // The failure is shown on the run it is about, so bring that run up: a
    // Cancel pressed on a row other than the open one would otherwise fail with
    // nothing on screen to say so.
    onError: (err, id) => {
      setCancelErrors(prev => ({ ...prev, [id]: err instanceof Error ? err.message : String(err) }))
      // Not while the Save dialog is open: it shows the open run, and moving
      // the selection under it would show another run behind it.
      if (saveForRef.current === null) setSelectedId(id)
    },
    onSettled: (_data, _err, id) => {
      setCancelling(prev => withMember(prev, id, false))
      queryClient.invalidateQueries({ queryKey: ['workflow-runs'] })
      queryClient.invalidateQueries({ queryKey: ['workflow-run-detail'] })
    },
  })
  const saveMutation = useMutation({
    mutationFn: (runId: string) =>
      api.promoteWorkflowRun(runId, {
        name: saveName.trim(),
        description: saveDescription.trim(),
        slug: saveSlug.trim(),
      }),
    onMutate: runId => setSaveFailed(prev => withMember(prev, runId, false)),
    onSuccess: async (result, runId) => {
      setSavedSlugs(prev => ({ ...prev, [runId]: result.definition.slug }))
      // Close the dialog only if it is still open for the run that was saved.
      setSaveFor(current => (current === runId ? null : current))
      await queryClient.invalidateQueries({ queryKey: ['workflow-definitions'] })
    },
    // Kept per run, so a save whose dialog was closed while it was in flight
    // still says it failed, on the run it was for.
    onError: (_err, runId) => setSaveFailed(prev => withMember(prev, runId, true)),
  })
  const cancelMutationError = selectedId ? cancelErrors[selectedId] ?? null : null
  const detailError =
    cancelMutationError ?? (detailErrorObj instanceof Error ? detailErrorObj.message : detailErrorObj ? String(detailErrorObj) : null)
  const savedSlug = selectedId ? savedSlugs[selectedId] ?? '' : ''
  const saveFailedHere = !!selectedId && saveFailed.has(selectedId)

  const select = useCallback((id: string) => {
    setSelectedId(id)
  }, [])
  const cancelRun = useCallback((id: string) => cancelMutation.mutate(id), [cancelMutation])

  const rows = useMemo(() => orderRuns(summarizeRuns(runs)), [runs])

  // Phase-tree folding happens inside <WorkflowRunTree>; here we only keep the
  // budget badge for the detail header.
  const events = useMemo(() => detail?.events ?? [], [detail?.events])
  const budget = useMemo(() => latestBudget(events), [events])
  const beginSave = () => {
    if (!detail) return
    saveMutation.reset()
    setSaveName(detail.name || detail.run_id)
    setSaveSlug(workflowSlug(detail.name || detail.run_id))
    setSaveDescription('')
    setSaveFor(detail.run_id)
  }

  return (
    <div
      className={`${embedded ? '' : 'px-4 md:px-6 pb-8'} grid grid-cols-1 2xl:grid-cols-[minmax(280px,0.8fr)_minmax(0,1.2fr)] gap-6`}
    >
      {/* ----- Runs list ----- */}
      <div className="flex flex-col gap-3">
        <div className="flex items-center gap-2 text-[13px] text-muted">
          <ListTree size={14} /> {i18nT('pages.hooksPage.runs')}
          <span className="ml-auto text-[11px] tabular-nums">{rows.length}</span>
        </div>

        {listError && (
          <ErrorNotice
            message={`${i18nT('apps.workflows.workflowsRuns.could_not_load_runs')} ${listError}`}
            askAgent
          />
        )}

        {rows.length === 0 && !listError && (
          <div className="text-[12px] text-muted border border-dashed border-border rounded p-4">
            {i18nT('apps.workflows.workflowsRuns.no_background_runs_yet_runs_started_in_the_backg')}
          </div>
        )}

        <ul className="flex flex-col gap-1.5">
          {rows.map(row => (
            <li key={row.run_id}>
              {/* The row is a plain container holding two sibling buttons:
                  "open this run" and Cancel. Nesting Cancel inside a
                  role="button" row was invalid, and the row's key handler
                  swallowed Enter/Space meant for Cancel. */}
              <div
                className={`flex items-center gap-2 pr-3 rounded border text-[12px] ${
                  row.run_id === selectedId
                    ? 'border-accent bg-card'
                    : 'border-border hover:bg-bg-hover'
                }`}
              >
                <button
                  type="button"
                  onClick={() => select(row.run_id)}
                  className="flex flex-1 min-w-0 items-center gap-2 pl-3 py-2 text-left cursor-pointer"
                >
                  {row.badge.active ? (
                    <Loader2 size={14} className="text-accent animate-spin shrink-0" />
                  ) : row.status === 'finished' ? (
                    <CheckCircle2 size={14} className="text-ok shrink-0" />
                  ) : row.status === 'paused' ? (
                    <PauseCircle size={14} className="text-warn shrink-0" />
                  ) : row.status === 'failed' ? (
                    <XCircle size={14} className="text-danger shrink-0" />
                  ) : (
                    <Ban size={14} className="text-muted shrink-0" />
                  )}
                  <span className="flex flex-col min-w-0">
                    <span className="font-medium truncate">{row.name}</span>
                    <span className="font-mono text-[10px] text-muted truncate">
                      {row.run_id}
                      {row.author ? ` · ${row.author}` : ''}
                    </span>
                  </span>
                  <span className="ml-auto flex items-center gap-2 shrink-0">
                    <span className="text-[10px] text-muted tabular-nums">
                      {row.agentCount > 0
                        ? i18nT('apps.workflows.workflowsRuns.agents_and_events', {
                            agents: i18nT('apps.workflows.workflowsRuns.agents', { count: row.agentCount }),
                            events: i18nT('apps.workflows.workflowsRuns.events', { count: row.eventCount }),
                          })
                        : i18nT('apps.workflows.workflowsRuns.events', { count: row.eventCount })}
                    </span>
                    <Badge variant={row.badge.variant}>{row.badge.label}</Badge>
                  </span>
                </button>
                {row.cancellable && (
                  <button
                    type="button"
                    onClick={() => cancelRun(row.run_id)}
                    disabled={cancelling.has(row.run_id)}
                    className="flex shrink-0 items-center gap-1 px-2 py-0.5 text-[11px] rounded border border-border disabled:opacity-50"
                    aria-label={cancelling.has(row.run_id)
                      ? i18nT('apps.workflows.workflowsRuns.cancelling_run', { name: row.name })
                      : i18nT('apps.workflows.workflowsRuns.cancel_run', { name: row.name })}
                  >
                    <Ban size={12} /> {cancelling.has(row.run_id) ? i18nT('apps.workflows.workflowsRuns.cancelling') : i18nT('apps.workflows.workflowsRuns.cancel')}
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      </div>

      {/* ----- Selected run detail ----- */}
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2 text-[13px] text-muted">
          <span className="flex min-w-0 flex-1 items-center gap-2">
            <WorkflowIcon size={14} className="shrink-0" />
            <span className="truncate">
              {detail
                ? detail.name || detail.run_id
                : i18nT('apps.workflows.workflowsRuns.run_detail')}
            </span>
          </span>
          {budget && (
            <span className="text-[11px] tabular-nums">
              {i18nT('apps.workflows.workflowsRuns.budget')} {budget.spent}
              {budget.total != null ? ` / ${budget.total}` : ''}
            </span>
          )}
          {detail?.driver ? <Badge variant="muted">{detail.driver}</Badge> : null}
          {detail?.source_format ? (
            <Badge variant="aim">{detail.source_format}</Badge>
          ) : null}
          {savedSlug ? (
            <code className="text-[11px] text-ok">/workflow {savedSlug}</code>
          ) : null}
          {canSaveRun(detail) ? (
            <Btn onClick={beginSave} className="ml-auto">
              <Save className="lucide-inline" />
              {i18nT('pages.chat.workflowRunCard.save_workflow')}
            </Btn>
          ) : null}
        </div>

        {detailError && <ErrorNotice message={detailError} askAgent />}
        {/* The dialog holds its own notice; this one covers a save whose dialog
            was closed before it failed. */}
        {saveFailedHere && !saveOpen ? (
          <ErrorNotice message={i18nT('pages.overview.workflowLibrary.request_failed')} report={reportForError(saveMutation.error)} askAgent />
        ) : null}

        {!selectedId && !detailError && (
          <div className="text-[12px] text-muted border border-dashed border-border rounded p-4">
            {i18nT('apps.workflows.workflowsRuns.select_a_run_to_see_its_phases_agents_and_result')}
          </div>
        )}

        {/* Phase tree + narrator logs + result panel — the shared component, so
            the Author view, this Runs view, and the chat surfaces stay identical
            (and free of copy-paste duplication). The graph mode draws the same
            snapshot as a flow chart instead, with the script's planned phases
            behind what has actually run. */}
        {detail && (
          <RadioChipGroup className="flex items-center gap-1 text-[11px]" ariaLabel={i18nT('apps.workflows.workflowsRuns.view_label')}>
            <button
              type="button"
              onClick={() => setViewMode('tree')}
              {...radioChip(viewMode === 'tree')}
              data-testid="workflow-view-tree"
              className={`px-2 py-0.5 rounded border ${
                viewMode === 'tree' ? 'border-accent text-accent' : 'border-border text-muted'
              }`}
            >
              {i18nT('apps.workflows.workflowsRuns.view_tree')}
            </button>
            <button
              type="button"
              onClick={() => setViewMode('graph')}
              {...radioChip(viewMode === 'graph')}
              data-testid="workflow-view-graph"
              className={`px-2 py-0.5 rounded border ${
                viewMode === 'graph' ? 'border-accent text-accent' : 'border-border text-muted'
              }`}
            >
              {i18nT('apps.workflows.workflowsRuns.view_graph')}
            </button>
          </RadioChipGroup>
        )}

        {detail && viewMode === 'graph' && (
          <WorkflowRunGraph events={events} plan={detail.plan} status={detail.status} />
        )}

        {detail && viewMode === 'tree' && (
          <WorkflowRunTree
            key={detail.run_id}
            runId={detail.run_id}
            events={events}
            status={detail.status}
            result={detail.result}
            error={detail.error}
            errorCode={detail.error_code}
          />
        )}
      </div>
      <Modal
        open={saveOpen}
        onClose={() => setSaveFor(null)}
        title={i18nT('pages.chat.workflowRunCard.save_title')}
        maxWidth={760}
        footer={
          <>
            <Btn onClick={() => setSaveFor(null)}>
              {i18nT('pages.chat.workflowRunCard.cancel')}
            </Btn>
            <Btn
              primary
              onClick={() => { if (saveFor) saveMutation.mutate(saveFor) }}
              disabled={
                saveMutation.isPending || !saveName.trim() || !saveSlug.trim()
              }
            >
              {saveMutation.isPending ? (
                <Loader2 className="lucide-inline animate-spin" />
              ) : (
                <Save className="lucide-inline" />
              )}
              {i18nT('pages.overview.workflowLibrary.save_to_library')}
            </Btn>
          </>
        }
      >
        <div className="space-y-3">
          <div className="block text-[12px] text-muted">
            <span className="block mb-1">
              {i18nT('pages.overview.workflowLibrary.name')}
            </span>
            <Input
              id="workflow-run-save-name"
              aria-label={i18nT('pages.overview.workflowLibrary.name')}
              value={saveName}
              onChange={event => setSaveName(event.target.value)}
              disabled={saveMutation.isPending}
              className="w-full"
            />
          </div>
          <div className="block text-[12px] text-muted">
            <span className="block mb-1">
              {i18nT('pages.overview.workflowLibrary.slug')}
            </span>
            <Input
              id="workflow-run-save-slug"
              aria-label={i18nT('pages.overview.workflowLibrary.slug')}
              value={saveSlug}
              onChange={event => setSaveSlug(event.target.value)}
              disabled={saveMutation.isPending}
              className="w-full font-mono"
            />
          </div>
          <div className="block text-[12px] text-muted">
            <span className="block mb-1">
              {i18nT('pages.overview.workflowLibrary.workflow_description')}
            </span>
            <Input
              id="workflow-run-save-description"
              aria-label={i18nT(
                'pages.overview.workflowLibrary.workflow_description',
              )}
              value={saveDescription}
              onChange={event => setSaveDescription(event.target.value)}
              disabled={saveMutation.isPending}
              className="w-full"
            />
          </div>
          {detail?.source ? (
            <div className="text-[12px] text-muted">
              <span className="block mb-1">
                {i18nT('pages.overview.workflowLibrary.source')}
              </span>
              <WorkflowSourceCode
                source={detail.source}
                sourceFormat={detail.source_format}
                ariaLabel={i18nT('pages.overview.workflowLibrary.source')}
                compact
              />
            </div>
          ) : null}
          {/* The hand-off is offered only while the save form above is empty: the
              name and description typed into it are unsaved until Save succeeds. */}
          {saveMutation.error ? (
            <ErrorNotice
              message={i18nT('pages.overview.workflowLibrary.request_failed')}
              report={reportForError(saveMutation.error)}
              askAgent={!saveName && !saveDescription}
            />
          ) : null}
        </div>
      </Modal>
    </div>
  )
}
