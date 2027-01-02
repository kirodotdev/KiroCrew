import { useState, useEffect, useCallback, useRef, type ReactNode } from 'react'
import { useReducedMotion } from '../hooks/useReducedMotion'
import { Hourglass, ClipboardList, ClipboardCheck, RefreshCw, CheckCircle, XCircle, Square, Sparkles, FileText, Settings, X, MessageSquare, Pencil, Clock, Pause, Play, RotateCcw, Plus, PanelLeftOpen, Zap, Workflow } from 'lucide-react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useAppSelector, useAppDispatch } from '../store'
import { openCreatedSlot } from '../store/chatSlice'
import { api } from '../api/client'
import type { TaskRunnerStatus, ProjectRun } from '../types'
import { SendBtn, Btn, Checkbox, Input, Badge } from '../components/ui'
import ResizeHandle from '../components/ResizeHandle'
import { useColumnResize, type CollapseConfig } from '../hooks/useColumnResize'
import { useIsMobile } from '../hooks/useIsMobile'
import AgentSelector from '../components/AgentSelector'
import { useAgents } from '../hooks/useAgents'
import { triggerRefresh } from '../store/dashboardSlice'
import ProjectDetailPage, { type StepToAnswer } from './ProjectDetailPage'
import {
  COLLAPSED_RAIL_WIDTH, MAX_RAIL_WIDTH, MIN_RAIL_WIDTH,
  RAIL_COLLAPSED_KEY, RAIL_WIDTH_KEY, loadRailCollapsed, loadRailWidth,
} from './projectsLayout'

import { i18nT } from '../i18n/t'
import { Trans } from 'react-i18next'
import { useImeGuard } from '../hooks/useImeGuard'
import ErrorNotice from '../components/ErrorNotice'
import { useConfirm } from '../components/ConfirmDialog'
import { useGuardedLeave, useMayLeaveForNavigation, useNavigationStakeNow } from '../components/NavigationLeaveGuard'
import StatusNotice from '../components/StatusNotice'
import { RadioChipGroup, radioChip } from '../components/RadioChipGroup'
import { pollWhileVisible } from '../lib/pollWhileVisible'
import { KasTaskRunnerWorkflowsTab, useKasTaskRunnerWorkflows } from '../components/workflows/kas/KasTaskRunnerSection'
import { KasAllRunsRailRow, KasTaskRunnerRailRow } from '../components/workflows/kas/KasTaskRunnerRuns'
import { runRecency } from '../components/workflows/kas/kasModel'
import type { KasRunRow } from '../api/client'
import { safeGetSessionItem, safeRemoveSessionItem, safeSetSessionItem } from '../utils/safeStorage'
import { smartNotificationOn } from '../utils/smartNotification'
/** The compose area's tab: the Task Runner's three ways to state a task, and
 *  Kiro Agent's workflows, which exist only while Kiro Agent owns workflows. */
type Mode = 'compose' | 'spec' | 'yaml' | 'workflows'

/** Human text for a caught failure: the `ApiError` / `Error` message, else the value itself. */
const errText = (e: unknown): string => (e instanceof Error ? e.message : String(e))

/** The `{ ok, error }` envelope the task-runner endpoints answer with. */
type ActionResult = { ok?: boolean; error?: string } | null | undefined

// Module-level so the resize hook's memoised resolver isn't invalidated every render.
// `whenNarrow` because this page implements the whole mobile drill-down
// below (full-width rail, detail steps aside, collapse on select). A page
// that only got the strip would hand the user an expand button that leads
// straight back into the squeeze.
const RAIL_COLLAPSE: CollapseConfig = {
  width: COLLAPSED_RAIL_WIDTH, storageKey: RAIL_COLLAPSED_KEY, whenNarrow: true,
}


function TextInputPanel({ text, setText, rows, placeholder, accept, onUpload, onRun, onPlan, disabled, isPlanning, onCancel, planError, banner }: {
  text: string; setText: (v: string) => void; rows: number; placeholder: string; accept: string
  onUpload: (e: React.ChangeEvent<HTMLInputElement>) => void; onRun: () => void; onPlan: () => void
  disabled: boolean; isPlanning: boolean; onCancel: () => void; planError: string | null; banner?: React.ReactNode
}) {
  return (
    <div className="space-y-3">
      {banner}
      <textarea aria-label={placeholder} className="w-full bg-bg-elevated border border-border rounded-md px-3 py-2.5 text-text text-sm font-mono outline-hidden transition-colors focus-ring resize-y min-h-[120px]" rows={rows} placeholder={placeholder} value={text} onChange={e => setText(e.target.value)} disabled={disabled} />
      <div className="flex gap-2 items-center flex-wrap">
        <input type="file" aria-label={i18nT('pages.projectsPage.upload_a_file')} accept={accept} onChange={onUpload} disabled={disabled} className="text-sm text-muted file:mr-2 file:py-1 file:px-3 file:rounded-md file:border file:border-border file:bg-bg-elevated file:text-text file:text-sm file:cursor-pointer" />
        <SendBtn onClick={onRun} disabled={!text.trim() || disabled}><Play className="lucide-inline" /> {i18nT('pages.projectsPage.run')}</SendBtn>
        <Btn onClick={onPlan} disabled={!text.trim() || disabled}>{disabled ? <Hourglass className="lucide-inline" /> : <ClipboardList className="lucide-inline" />} {i18nT('pages.projectsPage.plan')}</Btn>
      </div>
      {isPlanning && <PlanningBanner onCancel={onCancel} />}
      {/* No hand-off: the agent picked above this panel is unsaved local state
          (the `text` draft and the workspace folder are mirrored to
          sessionStorage by the parent, so they are not what the hand-off would
          lose). */}
      <ErrorNotice message={planError} className="mt-2" testId="projects-plan-error" />
    </div>
  )
}

/** The run's state in the app language. A status the runner adds later still
 *  shows, verbatim, rather than disappearing. */
export function runStatusLabel(run: Pick<ProjectRun, 'running' | 'status'>): string {
  if (run.running) return i18nT('pages.projectsPage.running')
  switch (run.status) {
    case 'completed': return i18nT('pages.projectsPage.status_completed')
    case 'failed': return i18nT('pages.projectsPage.status_failed')
    case 'cancelled': return i18nT('pages.projectsPage.status_cancelled')
    case 'planned': return i18nT('pages.projectsPage.status_planned')
    case 'planning': return i18nT('pages.projectsPage.planning')
    case 'running': return i18nT('pages.projectsPage.running')
    case 'paused': return i18nT('pages.projectsPage.status_paused')
    case 'pausing': return i18nT('pages.projectsPage.status_pausing')
    default: return run.status
  }
}

/** The refined spec to show for the gateway's `text`: the person's edits of that very
 *  text when they made any (`editRefined`), else the text. */
function editedSpec(text: string): string {
  try {
    const kept: unknown = JSON.parse(safeGetSessionItem('tr-refined-edit') || 'null')
    if (Array.isArray(kept) && kept[0] === text && typeof kept[1] === 'string') return kept[1]
  } catch { /* unreadable: no edits */ }
  return text
}

export default function ProjectsPage() {
  const ime = useImeGuard()
  const refreshTrigger = useAppSelector(s => s.dashboard.refreshTrigger)
  const catalogRefreshTrigger = useAppSelector(s => s.dashboard.catalogRefreshTrigger)
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const dispatch = useAppDispatch()
  const [data, setData] = useState<TaskRunnerStatus | null>(null)
  const [selectedRun, setSelectedRun] = useState<ProjectRun | null>(null)
  // The run a header action is for, read by `runAction` after its await.
  const selectedRunIdRef = useRef<string | null>(null)
  useEffect(() => { selectedRunIdRef.current = selectedRun?.task_id ?? null }, [selectedRun?.task_id])
  const [mode, setMode] = useState<Mode>(() => (safeGetSessionItem('tr-mode') as Mode) || 'compose')
  const workflows = useKasTaskRunnerWorkflows()
  // The tab drawn: a remembered Workflows tab reads as Compose while Kiro
  // Agent does not own workflows, and comes back once it does, so `mode` keeps it.
  const tab: Mode = mode === 'workflows' && !workflows.enabled ? 'compose' : mode
  const [userInput, setUserInput] = useState(() => safeGetSessionItem('tr-input') || '')
  const [specText, setSpecText] = useState(() => safeGetSessionItem('tr-spec') || '')
  const [yamlText, setYamlText] = useState(() => safeGetSessionItem('tr-yaml') || '')
  const [agent, setAgent] = useState('')
  // The shared roster hook, not a direct `/api/agents` fetch: the hook is where
  // a failed fetch becomes readable state (`error`) instead of a silently empty
  // list, which #5990 showed is indistinguishable from a one-agent install.
  // `catalogRefreshTrigger` keeps the existing behaviour of re-fetching the roster
  // whenever the dashboard-wide refresh fires for something that can change it.
  const {
    agents, defaultAgent: defaultAgentName,
    error: rosterError, reload: reloadRoster, reloading: rosterReloading,
  } = useAgents(catalogRefreshTrigger)
  // A recovered roster must not be recovered for this page alone. `useAgents`
  // holds per-instance state and the app shell keeps its own copy, so the retry
  // bumps the shared refresh trigger — the same shape SchedulePage ships — and
  // one press recovers every consumer.
  const recoverRoster = useCallback(() => {
    reloadRoster()
    dispatch(triggerRefresh())
  }, [reloadRoster, dispatch])
  // Paired at the boundary: the picker is handed a failure it can act on, or
  // nothing at all — never an error with no way out of it.
  const rosterFailure = rosterError ? { reloading: rosterReloading, onReload: recoverRoster } : undefined
  // The user's explicit per-run workspace override. Starts empty and is only
  // populated when the user actually types — an untouched field means "no
  // override" so the backend keeps its per-run isolated scratch dir (and
  // Execute/Resume can never silently re-target an existing plan). The backend
  // default is shown as a placeholder only (defaultWorkspaceDir), never as a value.
  const [workspaceDir, setWorkspaceDir] = useState(() => safeGetSessionItem('tr-workspace') || '')
  const [defaultWorkspaceDir, setDefaultWorkspaceDir] = useState('')
  const [isPlanning, setIsPlanning] = useState(() => safeGetSessionItem('tr-planning') === '1')
  const [planError, setPlanError] = useState('')
  const [editingName, setEditingName] = useState(false)
  const [editNameValue, setEditNameValue] = useState('')
  const [projectRenameAnnouncement, setProjectRenameAnnouncement] = useState('')
  // Close-reason contract for project rename: Enter and Escape restore focus to
  // the title trigger; a pointer blur moves nothing (WCAG 3.2.2). Mirrors the
  // pattern in SessionTitleControl.
  const nameTriggerRef = useRef<HTMLSpanElement | null>(null)
  const renameInputRef = useRef<HTMLInputElement | null>(null)
  const enterRenameRef = useRef(false)
  const cancelRenameRef = useRef(false)
  const [refined, setRefined] = useState('')
  const [autoApprove, setAutoApprove] = useState(false)
  // Compose-panel auto-approve intent. Distinct from `autoApprove` above, which
  // is the run-detail toggle (bound to the selected run's live grant via the
  // sync effect below). This one is a per-session, compose-scoped intent — the
  // user declares "trust the tool calls of the next Run I kick off from here"
  // BEFORE any plan exists. Slice 2 threads this into the auto-run path via a
  // ref captured at click time (see `pendingAutoApproveRef`) so the sync effect
  // cannot clobber it, and it never leaks across runs.
  const [composeAutoApprove, setComposeAutoApprove] = useState(false)
  const [refineStatus, setRefineStatus] = useState<string>('idle')
  const [refineError, setRefineError] = useState('')
  // The runs poll's last failure. Cleared by the next successful poll, so a
  // gateway blip reads as a blip and a dead gateway keeps the notice up.
  const [loadError, setLoadError] = useState('')
  // The last header / rail action that failed (execute, pause, cancel, delete,
  // rename, retry, schedule, hand-off to chat). Every one of these used to
  // drop its rejection or its `{ ok: false }` body on the floor, so a refused
  // action was indistinguishable from a slow one.
  const [actionError, setActionError] = useState('')
  const [statusNotice, setStatusNotice] = useState<{ message: string; tone: 'warn' | 'info'; runId: string | null } | null>(null)
  const mountedRef = useRef(true)
  const loadingRef = useRef(false)
  const appliedRef = useRef<string | null>(null)
  // The step a `?step=` link names: a new object per link, so following the same
  // link twice opens it twice.
  const appliedStepRef = useRef<StepToAnswer | null>(null)
  const [stepToAnswer, setStepToAnswer] = useState<StepToAnswer | null>(null)
  const autoRunRef = useRef<string | null>(null)
  // Compose-time auto-approve intent, keyed to the ORIGINATING task_id so it
  // is structurally per-run. Written atomically alongside `autoRunRef` inside
  // `doPlan`'s planTask-success branch; read by the auto-run useEffect only
  // when `pending.taskId === selectedRun.task_id`, falling back to `false`
  // otherwise. This solves three failure modes:
  //   1) sync-effect race — the ref is a slot the sync effect never touches;
  //   2) stale-`true` leak across sequential runs — cleared on read;
  //   3) leak via a status-fetch failure + subsequent URL-triggered auto-run
  //      on a DIFFERENT task — the URL trigger overwrites `autoRunRef` but
  //      the stored `taskId` still points to the aborted originating run,
  //      so the id-match falls through to `false` (GPT reviewer Issue B).
  const pendingAutoApproveRef = useRef<{ taskId: string; autoApprove: boolean } | null>(null)
  const activePlanRef = useRef(false)
  // Run rail geometry — a real resizable column with drag-past-minimum collapse,
  // the same primitive Issue Radar's rail uses.
  const rail = useColumnResize(
    RAIL_WIDTH_KEY, loadRailWidth, MIN_RAIL_WIDTH, MAX_RAIL_WIDTH, RAIL_COLLAPSE, loadRailCollapsed,
  )
  const isMobile = useIsMobile()
  // On a phone the rail and the pane beside it cannot share the width, so the two
  // become a drill-down, the same shape WebhooksPage uses: the rail opens
  // full-width to browse, and picking a run collapses it back to the strip and
  // hands the screen to the detail. Without this, expanding the rail to choose a
  // run drops the detail back into the ~124px squeeze this page just fixed, and
  // the only ways out are a 6px drag handle or arrow keys.
  const mobileRailOpen = isMobile && !rail.collapsed
  // Collapsed while narrow: the rail becomes a bar ACROSS THE TOP rather than a
  // strip down the side. A left/right split has to give the information pane the
  // FULL width on a phone: horizontal is the only axis with nothing to spare, and
  // a strip keeps spending it, while vertical room is what a phone can give.
  // This is a body-text rule in EVERY language, not a CJK one — the cost is
  // measured in how much width the prose column gets. What differs is only the
  // symptom: Latin refuses to break below its longest word and overflows, while
  // scripts that break per character collapse into a ribbon at the same width and
  // report no overflow at all.
  const railBar = isMobile && rail.collapsed
  // The open run's detail page reports whether it holds unsaved task edits;
  // opening another run or New task replaces it, so that asks first.
  const detailDirtyRef = useRef(false)
  const onDetailDirtyChange = useCallback((dirty: boolean) => { detailDirtyRef.current = dirty }, [])
  const { confirm, confirmDialog } = useConfirm()
  const guardedLeave = useGuardedLeave()
  // Asked again after a Chat request resolves: edits typed while it ran are at stake too.
  const mayLeave = useMayLeaveForNavigation()
  const stakeNow = useNavigationStakeNow()
  // The one way another run is opened, by hand or by a link; answers whether it was.
  const selectRun = useCallback(async (next: ProjectRun | null, step: StepToAnswer | null = null) => {
    if (detailDirtyRef.current && next?.task_id !== selectedRun?.task_id && !(await confirm({
      title: i18nT('pages.artifactDetailPage.discard_unsaved_changes'),
      confirmLabel: i18nT('pages.artifactDetailPage.discard_changes_button'),
    }))) return false
    // A link opens a run with no press on this page, so a name still being typed is
    // saved here, for the run it was typed for.
    renameInputRef.current?.blur()
    setSelectedRun(next)
    setStepToAnswer(step)
    setEditingName(false)
    if (isMobile) rail.collapse()
    return true
  }, [isMobile, rail, selectedRun?.task_id, confirm])
  // A run picked in the rail replaces the new-task page, whose Kiro Agent launch form asks first.
  const pickRun = (run: ProjectRun) => {
    if (selectedRun) void selectRun(run)
    else guardedLeave(() => { void selectRun(run) })
  }
  const selectRunRef = useRef(selectRun)
  selectRunRef.current = selectRun
  const runShownRef = useRef(false)
  runShownRef.current = !!selectedRun
  // A run that opens with no press on it: one a link leads to, or a plan that is ready.
  // Smart notification's bell opens a step to type in while a plan is made or a link
  // loads, so with it on this asks before it drops what was typed; not awaited, so the
  // caller goes on meanwhile. A run the person did not go to is not started later. With
  // no run open, text typed into the Workflows tab's form is asked about first, as
  // `pickRun` does.
  const openRun = useCallback((run: ProjectRun, step: StepToAnswer | null = null) => {
    // After the person left, the guard below speaks for the page they are on now.
    if (!mountedRef.current) return
    const autoRun = autoRunRef.current === run.task_id
    const open = () => {
      if (autoRun) autoRunRef.current = run.task_id
      if (!smartNotificationOn()) { setSelectedRun(run); return }
      void selectRunRef.current(run, step).then(opened => {
        if (!opened && autoRunRef.current === run.task_id) autoRunRef.current = null
      })
    }
    if (runShownRef.current || mayLeave(open)) open()
    else if (autoRun) autoRunRef.current = null
  }, [mayLeave])
  // The page of a discarded or cancelled run closes; with Smart notification on, not the
  // one the bell opened while the request was on its way.
  const closeRun = (id: string) => setSelectedRun(open => (open?.task_id === id || !smartNotificationOn() ? null : open))

  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false } }, [])

  const load = useCallback(async () => {
    if (loadingRef.current) return
    loadingRef.current = true
    const linkedBefore = appliedRef.current
    try {
      const d = await api.taskRunnerStatus()
      setLoadError('')
      setData(d)
      // Surface the backend's default workspace folder as a PLACEHOLDER only —
      // never as the field's value — so an untouched field stays empty ("no
      // override") and doesn't collapse per-run workspace isolation.
      if (d.default_workspace_dir) setDefaultWorkspaceDir(d.default_workspace_dir)
      // If ?applied set a pending selection, pick it up here
      const pending = appliedRef.current
      const linked = pending ? d.runs?.find((r: ProjectRun) => r.task_id === pending) : undefined
      // A link that came while this list was read can name a run it does not have yet:
      // with Smart notification on, the next read looks for it once more.
      if (linked || pending === linkedBefore || !smartNotificationOn()) appliedRef.current = null
      setSelectedRun(prev => prev ? d.runs?.find((r: ProjectRun) => r.task_id === prev.task_id) || null : null)
      if (linked) openRun(linked, appliedStepRef.current)
    } catch (e) {
      // Kept out of `finally`'s way on purpose: this poll fires every 3s, and an
      // uncaught rejection here used to leave the rail silently stale/empty.
      setLoadError(errText(e))
    } finally { loadingRef.current = false }
  }, [openRun])

  /**
   * Run one header / rail action. A rejected request AND a resolved
   * `{ ok: false }` envelope both land in `actionError`; `onOk` (usually the
   * reload) runs only when the action actually took.
   */
  // One action per run at a time: a fast second click on Execute, Restart or
  // Schedule would otherwise start a second run or a second cron job, and a
  // second Discard would report the first one's success as a failure. `key`
  // names the run the action is for (the selected run by default); `null`
  // leaves the call unguarded, for a rename that must never be dropped.
  const busyRunsRef = useRef<Set<string>>(new Set())
  const [busyRuns, setBusyRuns] = useState<ReadonlySet<string>>(() => new Set())
  const runAction = useCallback(async (request: () => Promise<ActionResult>, onOk?: () => void, key?: string | null) => {
    const guard = key === undefined ? selectedRunIdRef.current : key
    if (guard !== null) {
      if (busyRunsRef.current.has(guard)) return
      busyRunsRef.current.add(guard)
      setBusyRuns(new Set(busyRunsRef.current))
    }
    setActionError('')
    setStatusNotice(null)
    try {
      const r = await request()
      if (r && r.ok === false) { setActionError(r.error || i18nT('pages.projectsPage.action_failed')); return }
      onOk?.()
    } catch (e) { setActionError(errText(e)) } finally {
      if (guard !== null) {
        busyRunsRef.current.delete(guard)
        if (mountedRef.current) setBusyRuns(new Set(busyRunsRef.current))
      }
    }
  }, [])

  useEffect(() => {
    load()
    return pollWhileVisible(load, 3000)
  }, [load, refreshTrigger])

  // Starts the planned run `id` as the person asked when they pressed Run.
  const startPlan = useCallback((id: string) => {
    autoRunRef.current = null
    // Read + clear the intent. Consume ONLY if the stored task_id matches the
    // run we're about to execute — a URL trigger for a different task cannot
    // inherit trust granted for the aborted originating run. Cleared before
    // read to keep the "consumed exactly once" invariant regardless of match.
    const pending = pendingAutoApproveRef.current
    pendingAutoApproveRef.current = null
    const composeAutoApproveIntent = pending?.taskId === id
      ? pending.autoApprove
      : false
    // Workspace is fixed at plan time (planTask baked it into work_dir), so
    // execute never re-sends it.
    void runAction(() => api.executePlan(id, agent, composeAutoApproveIntent), load, id)
  }, [agent, load, runAction])
  // A plan that is ready opens by itself, except over text typed into the Workflows
  // tab's form while it was made. That form stays, and the plan waits in the rail, which
  // a notice says; one the person pressed Run for starts there instead.
  const showPlan = (run: ProjectRun) => {
    if (!mountedRef.current) return
    if (runShownRef.current || !stakeNow()) openRun(run)
    else if (autoRunRef.current === run.task_id) startPlan(run.task_id)
    else setStatusNotice({ message: i18nT('pages.projectsPage.plan_ready', { name: run.name || run.spec_name || run.task_id }), tone: 'info', runId: null })
  }
  const showPlanRef = useRef(showPlan)
  showPlanRef.current = showPlan

  // Recovery: poll for planned run if isPlanning was restored from sessionStorage
  useEffect(() => {
    if (!isPlanning || activePlanRef.current) return
    let cancelled = false
    const poll = async () => {
      for (let i = 0; i < 60 && !cancelled; i++) {
        await new Promise(r => setTimeout(r, 2000))
        if (cancelled || !mountedRef.current) return
        try {
          const d = await api.taskRunnerStatus()
          if (!mountedRef.current || cancelled) return
          setData(d)
          const found = d.runs?.findLast((r: ProjectRun) => r.status === 'planned')
          if (found) { showPlanRef.current(found); setIsPlanning(false); safeRemoveSessionItem('tr-planning'); return }
          const latest = d.runs?.[d.runs.length - 1]
          if (latest?.status === 'failed' && latest.error) { setPlanError(latest.error); setIsPlanning(false); safeRemoveSessionItem('tr-planning'); return }
        } catch { /* retry */ }
      }
      if (!cancelled && mountedRef.current) { setIsPlanning(false); setPlanError(i18nT('pages.projectsPage.planning_timed_out_try_again')); safeRemoveSessionItem('tr-planning') }
    }
    poll()
    return () => { cancelled = true }
  }, [isPlanning])

  // Handle ?applied=TASK_ID from "Use as Plan" in chat, and with &step=N from the
  // bell: the step a paused run waits on, opened at its editor.
  useEffect(() => {
    const appliedId = searchParams.get('applied')
    if (!appliedId) return
    const autoRun = searchParams.get('autoRun') === 'true'
    const step = searchParams.get('step') ?? ''
    setSearchParams({}, { replace: true })
    appliedRef.current = appliedId
    appliedStepRef.current = /^\d+$/.test(step) ? { taskId: appliedId, index: Number(step) } : null
    if (autoRun) autoRunRef.current = appliedId
    // If load() is already in flight, it will pick up appliedRef when it resolves.
    // Otherwise, trigger a fresh load.
    if (!loadingRef.current) load()
  }, [searchParams, setSearchParams, load])

  useEffect(() => { safeSetSessionItem('tr-mode', mode) }, [mode])
  // Reset the compose-panel auto-approve intent whenever the user switches
  // mode. The checkbox is only rendered inside `mode === 'compose'`, but
  // `composeAutoApprove` is component-scoped state that would otherwise
  // survive a mode change — silently governing `handleRun` calls from the
  // spec/yaml Run buttons where no checkbox is on screen. Resetting on mode
  // change ensures the intent cannot outlive its visible control. See Fable
  // Design/UX review Issue C (2026-08-18).
  useEffect(() => { setComposeAutoApprove(false) }, [mode])

  // Auto-execute when a planned run is selected via ?autoRun=true
  useEffect(() => {
    const id = autoRunRef.current
    if (!id || !selectedRun || selectedRun.task_id !== id || selectedRun.status !== 'planned') return
    startPlan(id)
  }, [selectedRun, startPlan])
  // Sync the per-run auto-approve toggle from the selected run (default false).
  // Reflect only a LIVE trust grant (not stale persisted intent), so resuming a
  // paused/planned run — whose grant was torn down — shows unchecked and requires an
  // affirmative re-grant rather than a single click on a pre-checked box.
  useEffect(() => { setAutoApprove((selectedRun?.auto_approve_remaining_secs ?? 0) > 0) }, [selectedRun?.task_id, selectedRun?.auto_approve_remaining_secs])
  useEffect(() => { safeSetSessionItem('tr-input', userInput) }, [userInput])
  useEffect(() => { safeSetSessionItem('tr-spec', specText) }, [specText])
  useEffect(() => { safeSetSessionItem('tr-yaml', yamlText) }, [yamlText])
  useEffect(() => { safeSetSessionItem('tr-workspace', workspaceDir) }, [workspaceDir])

  const doPlan = async (
    input: string,
    source: string,
    spec: string | undefined,
    autoRun: boolean,
    composeAutoApproveIntent: boolean = false,
  ) => {
    setIsPlanning(true); setPlanError(''); safeSetSessionItem('tr-planning', '1'); activePlanRef.current = true
    try {
      const r = await api.planTask(input, source, spec, agent, workspaceDir)
      if (r.ok) {
        if (autoRun && r.task_id) {
          autoRunRef.current = r.task_id
          // Guard the ref-write with the SAME planTask-success branch as
          // `autoRunRef`, keyed to the originating task_id. A URL-triggered
          // auto-run for a DIFFERENT task (see auto-run useEffect above)
          // cannot inherit trust from this run — the id mismatch falls
          // through to false. See fc-01 + GPT Issue B in `.review/findings.md`.
          pendingAutoApproveRef.current = { taskId: r.task_id, autoApprove: composeAutoApproveIntent }
          // Only reset the compose checkbox once the plan actually took.
          // A failed plan leaves the box ticked so the user's retry keeps
          // the grant — otherwise a silent retry after `planTask` failure
          // would drop the intent (Fable UX review Issue D).
          setComposeAutoApprove(false)
        }
        const d = await api.taskRunnerStatus()
        setData(d)
        const planned = d.runs?.find((run: ProjectRun) => run.task_id === r.task_id)
        if (planned) showPlanRef.current(planned)
      } else setPlanError(r.error || i18nT('pages.projectsPage.failed_to_generate_plan'))
    } catch (e) { setPlanError(e instanceof Error ? e.message : i18nT('pages.projectsPage.planning_request_failed'))
    } finally { safeRemoveSessionItem('tr-planning'); activePlanRef.current = false; if (mountedRef.current) setIsPlanning(false) }
  }

  const generatePlan = (input: string, source: string, spec?: string) => {
    // Clear the compose auto-approve checkbox before the plan starts.
    //
    // The Plan -> Review -> Execute path cannot carry compose intent:
    // `handleRun` -> `doPlan(autoRun=true)` captures composeAutoApprove via
    // `capturedComposeIntent`, but `generatePlan` -> `doPlan(autoRun=false)`
    // does not, and the resulting Execute button reads `autoApprove` (the
    // detail-row sync state, seeded from the run's LIVE grant which is 0
    // for a freshly-planned run). If the checkbox stayed visibly ticked, a
    // "hands-off" user would click Execute expecting an unattended run and
    // stall on the first approval prompt.
    //
    // Fable UX Round 4 (2026-08-19) Concern 1 — clear the compose checkbox
    // here so the trust decision is deliberately re-affirmed at Execute
    // time via the detail-row toggle.
    setComposeAutoApprove(false)
    return doPlan(input, source, spec, false)
  }

  const cancelPlan = async () => {
    // A refused cancel leaves the plan running, so the banner stays and says why.
    setPlanError('')
    let r: ActionResult
    try { r = await api.cancelPlan() } catch (e) { setPlanError(errText(e)); return }
    if (r && r.ok === false) { setPlanError(r.error || i18nT('pages.projectsPage.action_failed')); return }
    setIsPlanning(false); safeRemoveSessionItem('tr-planning')
  }

  const handleRun = (input: string, source: string) => {
    // Capture the compose-time intent to a local, NOT to
    // `pendingAutoApproveRef`. The ref-write and the checkbox reset both
    // live inside `doPlan`'s planTask-success branch so:
    //   1) a failed plan leaves the ref at its default null, closing the
    //      URL-triggered-auto-run leak (Spock fc-01 + GPT Issue B);
    //   2) a failed plan leaves the checkbox ticked so the user's retry
    //      still honours the grant (Fable UX Issue D — the previous
    //      handleRun cleared the box unconditionally at click).
    const capturedComposeIntent = composeAutoApprove
    doPlan(input, source, '', true, capturedComposeIntent)
  }


  const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    setStatusNotice(null)
    if (/\.ya?ml$/i.test(file.name)) { setStatusNotice({ message: i18nT('pages.projectsPage.yaml_files_should_be_uploaded_via_the_from_yaml'), tone: 'warn', runId: null }); e.target.value = ''; return }
    const reader = new FileReader()
    reader.onload = () => setSpecText(reader.result as string)
    reader.readAsText(file)
    e.target.value = ''
  }

  const handleYamlUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    setStatusNotice(null)
    if (!/\.ya?ml$/i.test(file.name)) { setStatusNotice({ message: i18nT('pages.projectsPage.only_yaml_yml_files_are_accepted_here_use_the_fr'), tone: 'warn', runId: null }); e.target.value = ''; return }
    const reader = new FileReader()
    reader.onload = () => setYamlText(reader.result as string)
    reader.readAsText(file)
    e.target.value = ''
  }

  // The gateway holds the spec it refined, never what the person made of it, and the
  // page can close under them (a workflow launch opens its chat). So the edits are kept
  // with the text they were made to, and a later refine's text starts clean.
  // The spec stays open while the gateway has one, also when the person has just
  // emptied its box to write it again.
  const [refinedFrom, setRefinedFrom] = useState('')
  const editRefined = (text: string) => {
    setRefined(text)
    safeSetSessionItem('tr-refined-edit', JSON.stringify([refinedFrom, text]))
  }
  const pollingRef = useRef(false)
  const pollRefine = useCallback(async () => {
    if (pollingRef.current) return
    pollingRef.current = true
    try {
      const r = await api.refineStatus()
      setRefinedFrom(r.text || '')
      setRefined(editedSpec(r.text || '')); setRefineStatus(r.status || 'idle'); setRefineError(r.error || '')
      if (r.input && !userInput) setUserInput(r.input)
    } catch (e) { setRefineStatus('idle'); setRefineError(errText(e)) }
    finally { pollingRef.current = false }
  }, [userInput])

  useEffect(() => { if (mode === 'compose') pollRefine() }, []) // eslint-disable-line
  useEffect(() => { pollRefine() }, [refreshTrigger]) // eslint-disable-line

  const refine = async () => {
    if (!userInput.trim() || refineStatus === 'running') return
    setRefineStatus('running'); setRefined(''); setRefinedFrom(''); setRefineError('')
    // Progress arrives through `pollRefine`; only the kick-off can fail HERE, and
    // a failed kick-off must drop `running`, or the row shows "Refining…" forever.
    try {
      const r: ActionResult = await api.refineTaskInput(userInput)
      if (r && r.ok === false) { setRefineStatus('idle'); setRefineError(r.error || i18nT('pages.projectsPage.action_failed')) }
    } catch (e) { setRefineStatus('idle'); setRefineError(errText(e)) }
  }

  const isRefining = refineStatus === 'running'

  const runs = data?.runs || []
  const anyPlanning = isPlanning || runs.some(r => r.status === 'planning')
  // Newest first, like the Workflows tab: the run just started or just finished
  // is the one the user wants. The wire order is the registry's insertion order,
  // so sort on `started_at`; the stable sort over the reversed array keeps the
  // later row first when two stamps are equal (an unstarted plan reads 0).
  const listedRuns = [...runs].reverse().sort((a, b) => (b.started_at || 0) - (a.started_at || 0))
  // The picked project's workflow runs join the list, so a workflow run counts
  // as a run here: each by when it last changed, newest first among the Task
  // Runner's own. The sort is stable, so the Task Runner's order holds among
  // its own runs; a row with no time sits at the bottom.
  const railItems: ({ kind: 'task'; at: number; run: ProjectRun } | { kind: 'workflow'; at: number; row: KasRunRow })[] = [
    ...listedRuns.map(run => ({ kind: 'task' as const, at: (run.started_at || 0) * 1000, run })),
    ...(workflows.enabled ? workflows.railRuns : []).map(row => ({ kind: 'workflow' as const, at: Date.parse(runRecency(row)) || 0, row })),
  ].sort((a, b) => b.at - a.at)
  // Another tab unmounts the Workflows tab, whose launch form asks first.
  const pickMode = (next: Mode) => {
    if (tab === 'workflows' && next !== 'workflows') guardedLeave(() => setMode(next))
    else setMode(next)
  }
  // The rail's last row opens the Workflows tab on the whole list, no card
  // selected, from any tab and from the tab itself; a workflow row opens it on
  // that run's card, selected and scrolled into view. An open run with unsaved
  // edits asks first.
  const openWorkflowsTab = async (then: () => void) => {
    if (!(await selectRun(null))) return
    setMode('workflows')
    then()
  }
  const openAllWorkflowRuns = () => { void openWorkflowsTab(workflows.listAll) }
  const openWorkflowCard = (workflowId: string) => { void openWorkflowsTab(() => workflows.reveal(workflowId)) }
  // New Task opens a task form: from the Workflows tab, which has none, that is Compose.
  const newTask = async () => {
    if (await selectRun(null) && tab === 'workflows') pickMode('compose')
  }

  const projectList = (
    <div className="flex flex-col gap-1.5">
      {railItems.map(item => {
        if (item.kind === 'workflow') {
          const { row } = item
          return (
            <KasTaskRunnerRailRow
              key={`workflow:${row.workflowId}`}
              row={row}
              active={!selectedRun && tab === 'workflows' && workflows.selected === row.workflowId}
              onSelect={() => openWorkflowCard(row.workflowId)}
            />
          )
        }
        const r = item.run
        const name = r.name || r.spec_name || r.task_id
        const icon: ReactNode = r.running ? <RefreshCw className="lucide-inline" /> : r.status === 'completed' ? <CheckCircle className="lucide-inline" /> : r.status === 'failed' ? <XCircle className="lucide-inline" /> : r.status === 'cancelled' ? <Square className="lucide-inline" /> : r.status === 'planned' ? <ClipboardList className="lucide-inline" /> : <Square className="lucide-inline" />
        const pct = r.tasks > 0 ? Math.round((r.completed / r.tasks) * 100) : 0
        const isActive = selectedRun?.task_id === r.task_id
        return (
          <div
            key={r.task_id}
            role="button"
            tabIndex={0}
            aria-label={i18nT('pages.projectsPage.open_project', { name })}
            className={`flex items-center gap-2 px-3 py-2 rounded-lg cursor-pointer transition-all ${isActive ? 'bg-accent/15 border border-accent/40' : 'hover:bg-bg-elevated border border-transparent'}`}
            onClick={() => pickRun(r)}
            onKeyDown={e => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); pickRun(r) } }}
          >
            <span className="text-[14px]">{icon}</span>
            <div className="flex-1 min-w-0">
              <div className="text-[13px] font-semibold text-text-strong truncate">{name}</div>
              {/* Count and state first and never truncated: they wrap (before the
                  "·", which stays with the state) where a long label cannot fit
                  the rail. The id after them gives way first and drops out. */}
              <div className="flex min-w-0 text-[11px] text-muted" title={`${r.task_id} · ${r.completed}/${r.tasks} · ${runStatusLabel(r)}`}>
                <span className="min-w-0 break-words">{r.completed}/{r.tasks} {'·\u00a0'}{runStatusLabel(r)}</span>
                <span className="truncate whitespace-pre basis-0 grow"> · {r.task_id}</span>
              </div>
            </div>
            {/* Auto-approve indicator. Gated on the LIVE grant (matches the
                run-detail toggle sync effect at line 225: "Reflect only a
                LIVE trust grant (not stale persisted intent)") so a paused
                run whose grant expired doesn't assert active trust. Rail
                cards live inside a ~220px sidebar column, so this badge is
                deliberately icon-only — the accessible label is carried by
                `aria-label` and `title`. Uses the shared `Badge` primitive
                (variant='warn' = amber pill) per GPT 5.6 Round 4 review
                (2026-08-19: "hand-rolled status pills bypass the required
                Badge primitive"). A wider detail-page badge in
                ProjectDetailPage keeps the text visible above the `sm`
                viewport breakpoint. */}
            {(r.auto_approve_remaining_secs ?? 0) > 0 && (
              <Badge
                variant="warn"
                role="img"
                className="shrink-0 text-[11px]"
                aria-label={i18nT('pages.projectsPage.auto_approve_tool_calls')}
                title={i18nT('pages.projectsPage.auto_approve_tool_calls')}
                data-testid="auto-approve-badge"
              >
                <Zap className="lucide-inline" />
              </Badge>
            )}
            <div className="w-10 h-1 bg-bg-elevated rounded-full overflow-hidden shrink-0">
              <div className={`h-full rounded-full ${r.status === 'failed' ? 'bg-danger' : 'bg-accent'}`} style={{ width: `${pct}%` }} />
            </div>
            {/* `aria-disabled` while the request runs, not `disabled`: the press
                that started it holds focus here, and a native disabled button
                would drop it to <body>. `runAction` ignores a second press. */}
            <button aria-label={r.running ? i18nT('pages.projectsPage.cancel') : i18nT('pages.projectsPage.delete')} aria-disabled={busyRuns.has(r.task_id)} aria-busy={busyRuns.has(r.task_id)} className="px-1 text-muted text-[11px] cursor-pointer hover:text-danger transition-all shrink-0 bg-transparent border-none aria-disabled:opacity-50 aria-disabled:cursor-default" onClick={e => { e.stopPropagation(); void runAction(() => (r.running ? api.cancelTaskRunner(r.task_id) : api.deleteTaskRun(r.task_id)), load, r.task_id) }}>{r.running ? <Square className="lucide-inline" /> : <X className="lucide-inline" />}</button>
          </div>
        )
      })}
    </div>
  )

  // Mode selection swaps the entire form below it, and the labels are localized:
  // `Depuis une spécification` (fr) measures 157px at 13px where three
  // side-by-side segments get ~51px each, so a segmented row cannot hold them at
  // phone width. Narrow renders the modes as a vertical list of full-width
  // choices; the segmented row returns at `sm:`, where it fits.
  const modeRowClass = (on: boolean) =>
    [
      'flex items-center gap-2 min-h-10 px-3 py-2 rounded-md border-[1.5px] text-left',
      'text-[13px] font-semibold transition-all cursor-pointer',
      'sm:flex-1 sm:justify-center sm:min-h-0 sm:py-1.5 sm:text-center sm:border-transparent',
      on
        ? 'border-accent bg-accent-subtle text-accent sm:bg-accent sm:shadow-sm'
        : 'border-border text-muted hover:text-text hover:bg-bg-elevated',
      anyPlanning ? 'opacity-50 cursor-not-allowed' : '',
    ].join(' ')

  const ModeDot = ({ on }: { on: boolean }) => (
    <span
      aria-hidden
      className={`shrink-0 grid place-items-center size-3.5 rounded-full border-[1.5px] sm:hidden ${
        on ? 'border-accent' : 'border-border-strong'
      }`}
    >
      {on && <span className="size-2 rounded-full bg-accent" />}
    </span>
  )

  const modeTabs: { key: Mode; icon: ReactNode; label: string; testId?: string }[] = [
    { key: 'compose', icon: <Sparkles className="lucide-inline" />, label: i18nT('pages.projectsPage.compose') },
    { key: 'spec', icon: <FileText className="lucide-inline" />, label: i18nT('pages.projectsPage.from_spec') },
    { key: 'yaml', icon: <Settings className="lucide-inline" />, label: i18nT('pages.projectsPage.from_yaml') },
    ...(workflows.enabled ? [{ key: 'workflows' as const, icon: <Workflow className="lucide-inline" />, label: i18nT('apps.workflows.kas.task_runner_title'), testId: 'task-runner-workflows-tab' }] : []),
  ]

  const composePanel = (
    <div className="px-4 md:px-6 py-4">
      <RadioChipGroup className="flex flex-col sm:flex-row items-stretch gap-1.5 sm:gap-1 mb-4 pl-rail-offset-0 pr-rail-offset-0" ariaLabel={i18nT('pages.projectsPage.plan_mode_label')}>
        {/* While a plan is generated the chips keep the person on the tab that
            shows its banner and Cancel. A pick in the run rail can open the
            Workflows tab meanwhile, which has neither, so the way back from it
            stays open. The open tab's text colour is important, because Kiro Dark
            brightens `.text-accent` with a rule that outranks a utility. */}
        {modeTabs.map(({ key, icon, label, testId }) => (
          <button key={key} type="button" onClick={() => pickMode(key)} disabled={anyPlanning && (key === 'workflows' || tab !== 'workflows')} {...radioChip(tab === key)} className={`${modeRowClass(tab === key)} ${tab === key ? 'sm:!text-accent-fg' : ''}`} data-testid={testId}><ModeDot on={tab === key} />{icon} {label}</button>
        ))}
      </RadioChipGroup>
      {/* Wraps at phone width: two labelled controls on one line push the
          workspace field off the right edge otherwise. A workflow takes its
          folder from its Project field and its agents from its recipe, so the
          Workflows tab has no such row. */}
      {tab !== 'workflows' && <div className="flex flex-wrap gap-2 items-center mb-3">
        <span className="text-[13px] text-muted font-medium">{i18nT('pages.projectsPage.agent')}</span>
        <AgentSelector agents={agents} defaultAgent={defaultAgentName} value={agent} onChange={(name) => setAgent(name)} rosterFailure={rosterFailure} />
        <span className="text-[13px] text-muted font-medium ml-2">{i18nT('pages.projectsPage.workspace')}</span>
        <Input
          type="text"
          aria-label={i18nT('pages.projectsPage.workspace_folder')}
          value={workspaceDir}
          onChange={e => setWorkspaceDir(e.target.value)}
          placeholder={defaultWorkspaceDir || i18nT('pages.projectsPage.default_workspace_folder')}
          // The full path first: the field is too narrow to show a long one.
          title={[workspaceDir || defaultWorkspaceDir, i18nT('pages.projectsPage.root_folder_for_a_new_plan_leave_blank_to_use_th')].filter(Boolean).join('\n\n')}
          disabled={anyPlanning}
          // Keeps its 200px floor at every width so a row that cannot fit it
          // WRAPS the field onto its own line, where `flex-1` gives it the full
          // width. Letting it shrink instead would keep it on the line as an
          // unusable sliver. From `sm` up it takes the rest of the row, so a
          // long path stays readable.
          className={`min-w-[200px] flex-1 px-2.5 py-1.5 text-[13px] font-mono ${anyPlanning ? 'opacity-50 cursor-not-allowed' : ''}`}
        />
      </div>}
      {tab === 'compose' ? (
        <div className="space-y-3">
          <textarea aria-label={i18nT('pages.projectsPage.describe_your_task')} className="w-full bg-bg-elevated border border-border rounded-md px-3 py-2.5 text-text text-sm font-body outline-hidden transition-colors focus-ring resize-y min-h-[80px]" rows={3} placeholder={i18nT('pages.projectsPage.describe_your_task_2')} value={userInput} onChange={e => setUserInput(e.target.value)} disabled={isRefining || anyPlanning} />
          <div className="flex flex-col sm:flex-row gap-2 sm:items-center">
            {!isRefining && <button className={`btn-sweep bg-accent text-accent-fg border-none rounded-lg inline-flex flex-wrap items-center justify-center gap-x-1.5 px-4 py-1.5 min-h-9 text-sm font-semibold cursor-pointer hover:bg-accent-hover transition-all font-body ${anyPlanning ? 'opacity-50 cursor-not-allowed' : ''}`} onClick={refine} disabled={!userInput.trim() || anyPlanning}><Sparkles className="lucide-inline" /> {i18nT('pages.projectsPage.refine_into_spec')}</button>}
            {!isRefining && <button className={`inline-flex flex-wrap items-center justify-center gap-x-1.5 px-4 py-1.5 min-h-9 rounded-md border border-accent bg-transparent text-accent text-sm font-semibold cursor-pointer font-body hover:bg-accent hover:text-accent-fg transition-all ${anyPlanning ? 'opacity-50 cursor-not-allowed' : ''}`} onClick={() => generatePlan(userInput, 'text')} disabled={!userInput.trim() || anyPlanning}>{anyPlanning ? <Hourglass className="lucide-inline" /> : <ClipboardList className="lucide-inline" />} {i18nT('pages.projectsPage.plan')}</button>}
            {!isRefining && <label className="flex items-center gap-1.5 text-[12px] text-muted cursor-pointer select-none" title={i18nT('pages.projectsPage.run_unattended_auto_approve_this_run_s_tool_call')}>
              <Checkbox checked={composeAutoApprove} onChange={e => setComposeAutoApprove(e.target.checked)} disabled={anyPlanning} />
              {i18nT('pages.projectsPage.auto_approve_tool_calls')}
            </label>}
            {!isRefining && <button className={`inline-flex flex-wrap items-center justify-center gap-x-1.5 px-4 py-1.5 min-h-9 rounded-lg border-none bg-ok text-ok-fg text-sm font-semibold cursor-pointer font-body hover:brightness-110 transition-all ${anyPlanning ? 'opacity-50 cursor-not-allowed' : ''}`} onClick={() => handleRun(userInput, 'text')} disabled={!userInput.trim() || anyPlanning}><Play className="lucide-inline" /> {i18nT('pages.projectsPage.run')}</button>}
            {isRefining && <>
              <button className="inline-flex flex-wrap items-center justify-center gap-x-1.5 px-4 py-1.5 min-h-9 rounded-md border border-border bg-transparent text-muted text-sm cursor-pointer font-body hover:text-danger hover:border-danger transition-all" onClick={async () => { await api.refineCancel(); setRefineStatus('cancelled') }}><Square className="lucide-inline" /> {i18nT('pages.projectsPage.cancel')}</button>
              <span className="text-accent text-[13px]">{i18nT('pages.projectsPage.refining')}</span>
              {/* Shimmer bar rather than a pulsing label: the motion lives in a
                  placeholder shape, and the text stays legible while it runs. */}
              <span className="skeleton h-1.5 w-24 rounded-full" aria-hidden="true" />
            </>}
          </div>
          {isPlanning && <PlanningBanner onCancel={cancelPlan} />}
          {/* No hand-off: the picked agent and the auto-approve box are unsaved
              local state (the text, the refined spec's edits and the workspace
              folder are mirrored to sessionStorage, so they are not what the
              hand-off would lose). */}
          <ErrorNotice message={planError} className="mt-2" testId="projects-plan-error" />
          {/* Rendered outside the refined-spec block below so a refine that
              failed to START (kick-off rejected, status poll down) is reported
              too — those leave `refined` empty, and the old in-block row never
              mounted for them. */}
          {/* No hand-off: the picked agent and the auto-approve box are unsaved
              local state. */}
          <ErrorNotice variant="inline" title={i18nT('pages.projectsPage.error')} message={refineError} className="mt-1" testId="projects-refine-error" />
          {(refinedFrom || isRefining) && (
            <div>
              <textarea aria-label={i18nT('pages.projectsPage.refined_spec')} className="w-full bg-bg-elevated border border-border rounded-md px-3 py-2.5 text-text text-sm font-mono outline-hidden transition-colors focus-ring resize-y min-h-[120px]" rows={8} value={refined} onChange={e => editRefined(e.target.value)} readOnly={isRefining} />
              {!isRefining && (
                <div className="flex flex-col sm:flex-row gap-2 mt-2">
                  <button className={`btn-sweep bg-accent text-accent-fg border-none rounded-lg inline-flex flex-wrap items-center justify-center gap-x-1.5 px-4 py-1.5 min-h-9 text-sm font-semibold cursor-pointer hover:bg-accent-hover transition-all font-body ${anyPlanning || !refined.trim() ? 'opacity-50 cursor-not-allowed' : ''}`} onClick={() => generatePlan(refined, 'spec')} disabled={anyPlanning || !refined.trim()}><ClipboardList className="lucide-inline" /> {i18nT('pages.projectsPage.plan_from_spec')}</button>
                  <button className={`inline-flex flex-wrap items-center justify-center gap-x-1.5 px-4 py-1.5 min-h-9 rounded-lg border-none bg-ok text-ok-fg text-sm font-semibold cursor-pointer font-body hover:brightness-110 transition-all ${anyPlanning || !refined.trim() ? 'opacity-50 cursor-not-allowed' : ''}`} onClick={() => handleRun(refined, 'spec')} disabled={anyPlanning || !refined.trim()}><Play className="lucide-inline" /> {i18nT('pages.projectsPage.run')}</button>
                  <button className={`inline-flex flex-wrap items-center justify-center gap-x-1.5 px-4 py-1.5 min-h-9 rounded-md border border-border bg-transparent text-muted text-sm cursor-pointer font-body hover:text-text hover:border-border-strong transition-all ${anyPlanning ? 'opacity-50 cursor-not-allowed' : ''}`} onClick={() => { setRefined(''); setRefinedFrom(''); safeRemoveSessionItem('tr-refined-edit'); setRefineStatus('idle'); setRefineError('') }} disabled={anyPlanning}><X className="lucide-inline" /> {i18nT('pages.projectsPage.discard')}</button>
                </div>
              )}
            </div>
          )}
        </div>
      ) : tab === 'spec' ? (
        <TextInputPanel text={specText} setText={setSpecText} rows={6} placeholder={i18nT('pages.projectsPage.paste_spec_content_or_upload_a_file')} accept=".md,.txt" onUpload={handleFileUpload} onRun={() => handleRun(specText, 'spec')} onPlan={() => generatePlan(specText, 'spec')} disabled={anyPlanning} isPlanning={isPlanning} onCancel={cancelPlan} planError={planError} />
      ) : tab === 'yaml' ? (
        <TextInputPanel text={yamlText} setText={setYamlText} rows={8} placeholder={i18nT('pages.projectsPage.paste_yaml_workflow_or_upload_a_yaml_file')} accept=".yaml,.yml" onUpload={handleYamlUpload} onRun={() => handleRun(yamlText, 'yaml')} onPlan={() => generatePlan(yamlText, 'yaml')} disabled={anyPlanning} isPlanning={isPlanning} onCancel={cancelPlan} planError={planError}
          banner={<div className="rounded-md border bg-bg-elevated px-3 py-2 text-[12px] text-text" style={{ borderColor: 'color-mix(in srgb, var(--accent) 40%, transparent)' }}><Settings className="lucide-inline" /> <Trans i18nKey="pages.projectsPage.yaml_workflows_hard_dag" components={{ field: <code>{i18nT('pages.projectsPage.depends_on')}</code> }} /></div>} />
      ) : (
        // Unmounted while another tab shows: the page's hook keeps the
        // project, the picked workflow and the selected card, and the launch
        // form asks before its typed inputs go (`pickMode`).
        <KasTaskRunnerWorkflowsTab workflows={workflows} />
      )}
    </div>
  )

  // Three-part workspace shell, matching Issue Radar: a resizable/collapsible
  // rail, its drag handle, then a flush main column. The rail is present in
  // every state (including "no runs yet") so the page never reflows out from
  // under the pointer the moment the first run appears, and the main column owns
  // its own padding rather than inheriting page gutters.
  const runBusy = !!selectedRun && busyRuns.has(selectedRun.task_id)
  return (
    <div className={`flex h-full bg-bg text-text ${railBar ? 'flex-col' : ''}`}>
      {confirmDialog}
      {rail.collapsed ? (
        <CollapsedRail width={rail.width} onExpand={rail.expand} horizontal={railBar} />
      ) : (
        <aside style={{ width: mobileRailOpen ? '100%' : rail.width }} className="flex-shrink-0 flex flex-col min-h-0 border-r border-border">
          <div className="shrink-0 h-11 pl-rail-offset-3 pr-rail-offset-3 flex items-center gap-2 border-b border-border">
            <ClipboardCheck className="lucide-inline text-accent" />
            <span className="text-[13px] font-semibold text-text-strong truncate min-w-0">{i18nT('pages.projectsPage.task_runner')}</span>
          </div>
          <div className="shrink-0 pl-rail-offset-3 pr-rail-offset-3 pt-3">
            <button onClick={newTask} className="w-full px-3 py-2 rounded-lg text-[13px] font-semibold border cursor-pointer transition-all text-accent bg-accent/10 border-accent/30 hover:bg-accent/20"><Plus className="lucide-inline" /> {i18nT('pages.projectsPage.new_task')}</button>
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto p-3">
            {/* No hand-off: the hand-off unmounts the whole page, and the pane
                beside this rail holds unsaved state: a workflow form's text,
                the picked agent, task-edit drafts (`pendingEdits`) in the run
                detail. The compose drafts mirrored to sessionStorage are not
                the blocker. */}
            <ErrorNotice message={loadError} className="mb-2" testId="projects-runs-error" />
            {railItems.length > 0
              ? projectList
              : <div className="text-[12px] text-muted px-1">{i18nT('pages.projectsPage.no_runs_yet')}</div>}
            {workflows.enabled && <KasAllRunsRailRow onOpen={openAllWorkflowRuns} />}
          </div>
        </aside>
      )}

      {/* Drag handle — resize the run rail. Dragging well past the minimum collapses it.
          Hidden on a phone, as on WebhooksPage: 6px is not a touch target, a stray
          touch mid-scroll would flip the whole screen to the rail, and beside a
          full-width rail it is what makes the row overflow. The drill-down covers
          the same ground there — the strip expands, and picking a run collapses it. */}
      {!isMobile && (
        <ResizeHandle
          handleProps={rail.handleProps}
          label={i18nT('pages.projectsPage.resize_sidebar')}
          onNudge={rail.nudge}
          value={rail.width}
          min={MIN_RAIL_WIDTH}
          max={MAX_RAIL_WIDTH}
        />
      )}

      <div className={`flex-1 min-w-0 min-h-0 flex-col ${mobileRailOpen ? 'hidden' : 'flex'}`}>
        {/* No hand-off: below this sit a workflow form's text and the picked
            agent (compose) or the run's task-edit drafts (`pendingEdits` in the
            detail pane) — unsaved local state the hand-off would unmount. */}
        <ErrorNotice message={actionError} onDismiss={() => setActionError('')} className="mx-4 mt-2 shrink-0" testId="projects-action-error" />
        <StatusNotice message={statusNotice?.runId === (selectedRun?.task_id ?? null) ? statusNotice?.message : undefined} tone={statusNotice?.tone} onDismiss={() => setStatusNotice(null)} className="mx-4 mt-2 shrink-0" testId="projects-status-notice" />
        {/* Project rename announcement — always mounted so it is present before any run is selected. */}
        <span className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="project-rename-status">{projectRenameAnnouncement}</span>
        {selectedRun ? (
          <>
            <div className="pl-rail-offset-4 pr-rail-offset-4 py-2 flex items-center gap-2 border-b border-border shrink-0">
              {editingName ? (
                <input
                  ref={renameInputRef}
                  aria-label={i18nT('pages.projectsPage.project_name')}
                  className="text-[13px] font-semibold bg-transparent border border-accent rounded px-1 py-0 text-text-strong outline-hidden min-w-[120px] focus-ring"
                  autoFocus maxLength={200} value={editNameValue}
                  onChange={e => setEditNameValue(e.target.value)}
                  data-testid="project-rename-input"
                  {...ime.bindComposition({ onBlur: () => {
                    const viaEnter = enterRenameRef.current
                    const cancelled = cancelRenameRef.current
                    enterRenameRef.current = false
                    cancelRenameRef.current = false
                    if (!cancelled) {
                      const v = editNameValue.trim()
                      if (v && v !== (selectedRun.name || selectedRun.spec_name || '')) {
                        setProjectRenameAnnouncement('')
                        void runAction(
                          () => api.renameTaskRun(selectedRun.task_id, v),
                          () => { load(); setProjectRenameAnnouncement(i18nT('pages.projectsPage.project_renamed_to', { name: v })) },
                          null,
                        )
                      }
                    }
                    setEditingName(false)
                    if (viaEnter && !cancelled) {
                      requestAnimationFrame(() => nameTriggerRef.current?.focus({ preventScroll: true }))
                    }
                  } })}
                  onKeyDown={e => {
                    if (e.key === 'Enter') {
                      if (ime.isComposing(e)) return
                      enterRenameRef.current = true
                      ;(e.target as HTMLInputElement).blur()
                    } else if (e.key === 'Escape') {
                      cancelRenameRef.current = true
                      // Explicitly blur so onBlur fires while the input is still
                      // mounted — only onBlur clears cancelRenameRef, and React
                      // does not reliably fire it on an element it is removing.
                      ;(e.target as HTMLInputElement).blur()
                      setEditingName(false)
                      requestAnimationFrame(() => nameTriggerRef.current?.focus({ preventScroll: true }))
                    }
                  }}
                />
              ) : (
                <span
                  ref={nameTriggerRef}
                  role="button"
                  tabIndex={0}
                  data-testid="project-name-trigger"
                  aria-label={i18nT('pages.projectsPage.rename_project')}
                  className="text-[13px] font-semibold text-text-strong truncate cursor-pointer hover:text-accent transition-all"
                  onClick={() => { setEditingName(true); setEditNameValue(selectedRun.name || selectedRun.spec_name || 'Project') }}
                  onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setEditingName(true); setEditNameValue(selectedRun.name || selectedRun.spec_name || 'Project') } }}
                >{selectedRun.name || selectedRun.spec_name || i18nT('pages.projectsPage.project')}</span>
              )}
              {!editingName && <span
                role="button"
                tabIndex={0}
                className="text-[11px] text-muted cursor-pointer opacity-40 hover:opacity-100 hover:text-accent transition-all"
                title={i18nT('pages.projectsPage.rename_project')}
                aria-label={i18nT('pages.projectsPage.rename_project')}
                onClick={() => { setEditingName(true); setEditNameValue(selectedRun.name || selectedRun.spec_name || 'Project') }}
                onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setEditingName(true); setEditNameValue(selectedRun.name || selectedRun.spec_name || 'Project') } }}
              ><Pencil className="lucide-inline" /></span>}
              <span className="text-[12px] text-muted">{selectedRun.status === 'planning' ? <><Hourglass className="lucide-inline" /> {i18nT('pages.projectsPage.planning')}</> : selectedRun.running ? <><RefreshCw className="lucide-inline" /> {i18nT('pages.projectsPage.running')}</> : runStatusLabel(selectedRun)}</span>
              <div className="flex-1" />
              {selectedRun.status === 'planned' && <>
                <label className="flex items-center gap-1.5 text-[12px] text-muted cursor-pointer select-none" title={i18nT('pages.projectsPage.run_unattended_auto_approve_this_run_s_tool_call')}>
                  <Checkbox checked={autoApprove} onChange={e => setAutoApprove(e.target.checked)} />
                  {i18nT('pages.projectsPage.auto_approve_tool_calls')}
                </label>
                <button className="btn-sweep bg-accent text-accent-fg border-none rounded-lg px-4 h-8 text-[13px] font-semibold cursor-pointer hover:bg-accent-hover transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => runAction(() => api.executePlan(selectedRun.task_id, agent, autoApprove), load)}><Play className="lucide-inline" /> {i18nT('pages.projectsPage.execute')}</button>
                <button className="px-3 h-8 rounded-md border border-border text-muted text-[13px] cursor-pointer hover:text-accent hover:border-accent transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => guardedLeave(() => runAction(async () => {
                  // The plan is the task runner's text, not the person's words,
                  // so the server writes it into the run's own chat and sends it
                  // as context.
                  const res = await api.taskRunToChat(selectedRun.task_id)
                  if (!res.slot) return { ok: false, error: res.error }
                  openCreatedSlot(dispatch, res.slot)
                  if (mayLeave()) navigate('/chat')
                  return res
                }))}><MessageSquare className="lucide-inline" /> {i18nT('pages.projectsPage.chat')}</button>
                <button className="px-3 h-8 rounded-md border border-border text-muted text-[13px] cursor-pointer hover:text-danger hover:border-danger transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => runAction(() => api.deleteTaskRun(selectedRun.task_id), () => { closeRun(selectedRun.task_id); load() })}><X className="lucide-inline" /> {i18nT('pages.projectsPage.discard')}</button>
              </>}
              {selectedRun.status === 'planning' && <button className="px-3 h-8 rounded-md border border-border text-muted text-[13px] cursor-pointer hover:text-danger hover:border-danger transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => runAction(() => api.cancelPlan(), () => closeRun(selectedRun.task_id))}><X className="lucide-inline" /> {i18nT('pages.projectsPage.cancel')}</button>}
              {selectedRun.running && <button className="px-3 h-8 rounded-md border border-border text-muted text-[13px] cursor-pointer hover:text-warn hover:border-warn transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => runAction(() => api.pauseTaskRun(selectedRun.task_id), load)}><Pause className="lucide-inline" /> {i18nT('pages.projectsPage.pause')}</button>}
              {selectedRun.running && <button className="px-3 h-8 rounded-md border border-border text-muted text-[13px] cursor-pointer hover:text-danger hover:border-danger transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => runAction(() => api.cancelTaskRunner(selectedRun.task_id), load)}><Square className="lucide-inline" /> {i18nT('pages.projectsPage.cancel')}</button>}
              {!selectedRun.running && selectedRun.status !== 'planned' && selectedRun.status !== 'planning' && <>
                {selectedRun.status === 'paused' && (
                  <>
                    <label className="flex items-center gap-1.5 text-[12px] text-muted cursor-pointer select-none" title={i18nT('pages.projectsPage.run_unattended_auto_approve_this_run_s_tool_call')}>
                      <Checkbox checked={autoApprove} onChange={e => setAutoApprove(e.target.checked)} />
                      {i18nT('pages.projectsPage.auto_approve_tool_calls')}
                    </label>
                    <button className="btn-sweep bg-accent text-accent-fg border-none rounded-lg px-4 h-8 text-[13px] font-semibold cursor-pointer hover:bg-accent-hover transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => runAction(() => api.executePlan(selectedRun.task_id, agent, autoApprove), load)}><Play className="lucide-inline" /> {i18nT('pages.projectsPage.resume')}</button>
                  </>
                )}
                {(selectedRun.status === 'completed' || selectedRun.status === 'cancelled') && (
                  <button className="px-3 h-8 rounded-md border border-accent bg-transparent text-accent text-[13px] font-semibold cursor-pointer hover:bg-accent hover:text-accent-fg transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => guardedLeave(() => runAction(async () => {
                    const res = await api.taskRunToChat(selectedRun.task_id)
                    // No slot means the run was NOT moved — the user clicked and
                    // nothing happened, which is a failure, not a quiet no-op.
                    if (!res.slot) return { ok: false, error: res.error }
                    // The run is already moved to this chat, so the chat is opened either way;
                    // only showing it waits on edits typed while the move ran.
                    openCreatedSlot(dispatch, res.slot)
                    if (mayLeave()) navigate('/chat')
                    return res
                  }))}><MessageSquare className="lucide-inline" /> {i18nT('pages.projectsPage.chat')}</button>
                )}
                {selectedRun.status !== 'paused' && <button className="px-3 h-8 rounded-md border border-accent bg-transparent text-accent text-[13px] font-semibold cursor-pointer hover:bg-accent hover:text-accent-fg transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => runAction(() => api.retryTaskRun(selectedRun.task_id, 1), load)}><RotateCcw className="lucide-inline" /> {i18nT('pages.projectsPage.restart')}</button>}
                <button className="px-3 h-8 rounded-md border border-border text-muted text-[13px] cursor-pointer hover:text-accent hover:border-accent transition-all disabled:opacity-50 disabled:cursor-default" disabled={runBusy} onClick={() => {
                  const name = selectedRun.name || selectedRun.spec_name || selectedRun.task_id
                  const spec = selectedRun.spec_content || selectedRun.original_input || ''
                  const runId = selectedRun.task_id
                  if (!spec) { setStatusNotice({ message: i18nT('pages.projectsPage.no_spec_idea_to_schedule'), tone: 'warn', runId }); return }
                  void runAction(
                    () => api.createCron({ name: `Project: ${name}`, message: `run __inline__:${spec}`, every: 86400 }),
                    () => {
                      if (mountedRef.current && selectedRunIdRef.current === runId) {
                        setStatusNotice({ message: i18nT('pages.projectsPage.scheduled_as_daily_cron_job'), tone: 'info', runId })
                      }
                    },
                  )
                }}><Clock className="lucide-inline" /> {i18nT('pages.projectsPage.schedule')}</button>
              </>}
            </div>
            <div className="flex-1 min-h-0 min-w-0 flex">
              <ProjectDetailPage run={selectedRun} onRetry={(idx) => runAction(() => api.retryTaskRun(selectedRun.task_id, idx), load)} onRefresh={load} onDirtyChange={onDetailDirtyChange} stepToAnswer={stepToAnswer?.taskId === selectedRun.task_id ? stepToAnswer : null} />
            </div>
          </>
        ) : (
          <div className="flex-1 min-h-0 overflow-y-auto">
            {composePanel}
          </div>
        )}
      </div>
    </div>
  )
}

/** The rail turned on its side: app mark plus the name rotated, and the whole
 * strip is the button that reopens it. Mirrors Issue Radar's collapsed rail so a
 * collapsed column looks the same wherever you meet one. */
function CollapsedRail({ width, onExpand, horizontal = false }: {
  width: number
  onExpand?: () => void
  /** Lay the collapsed rail across the TOP instead of down the left edge. Set
   * while narrow, where the strip's width is the one thing the pane beside it
   * cannot spare. */
  horizontal?: boolean
}) {
  if (horizontal) {
    return (
      <aside className="w-full flex-shrink-0 pl-rail-offset-2 pr-rail-offset-2 pt-2">
        <div className="overflow-hidden rounded-xl border border-border-strong bg-bg-elevated shadow-sm">
          <Btn
            onClick={onExpand}
            title={i18nT('pages.projectsPage.expand_sidebar')}
            aria-label={i18nT('pages.projectsPage.expand_sidebar')}
            className="w-full justify-start gap-2 px-3 py-2 rounded-none border-none text-muted hover:text-text hover:bg-bg-hover focus-ring"
          >
            <ClipboardCheck size={16} className="flex-shrink-0 text-accent" />
            <span className="min-w-0 truncate text-[13px] font-medium tracking-[.02em] text-text">
              {i18nT('pages.projectsPage.task_runner')}
            </span>
            <PanelLeftOpen size={15} className="ml-auto flex-shrink-0" />
          </Btn>
        </div>
      </aside>
    )
  }
  return (
    <aside style={{ width }} className="flex-shrink-0 flex flex-col min-h-0 py-2 px-1">
      <div className="flex-1 min-h-0 flex flex-col overflow-hidden rounded-xl border border-border-strong bg-bg-elevated shadow-sm">
        <button
          type="button"
          onClick={onExpand}
          title={i18nT('pages.projectsPage.expand_sidebar')}
          aria-label={i18nT('pages.projectsPage.expand_sidebar')}
          className="flex-1 min-h-0 w-full flex flex-col items-center gap-3 py-3.5 cursor-pointer text-muted hover:text-text hover:bg-bg-hover transition-colors bg-transparent border-none focus-ring"
        >
          <ClipboardCheck size={18} className="flex-shrink-0 text-accent" />
          {/* Rotated clockwise (writing-mode alone) so the name reads top-to-bottom
              starting under the mark, and truncates at the strip's height rather
              than overflowing it. */}
          <span
            className="min-h-0 max-w-full overflow-hidden text-ellipsis whitespace-nowrap text-[13px] font-medium tracking-[.02em]"
            style={{ writingMode: 'vertical-rl' }}
          >
            {i18nT('pages.projectsPage.task_runner')}
          </span>
        </button>
      </div>
    </aside>
  )
}

function PlanningBanner({ onCancel }: { onCancel: () => void }) {
  const [dots, setDots] = useState('')
  // Ticking text is motion too: under reduced motion the line holds still,
  // and the static copy below it still says the plan is being built.
  const reduceMotion = useReducedMotion()
  useEffect(() => {
    if (reduceMotion) return
    const iv = setInterval(() => setDots(d => d.length >= 3 ? '' : d + '.'), 500)
    return () => clearInterval(iv)
  }, [reduceMotion])
  return (
    <div className="relative overflow-hidden rounded-lg border border-accent/50 bg-accent/10 px-4 py-3 mt-2">
      <div className="absolute inset-0 bg-gradient-to-r from-transparent via-accent/10 to-transparent animate-shimmer" />
      <div className="relative flex items-center gap-3">
        {/* Static glyph: the shimmer sweep and the ticking dots already carry the
            "work in flight" signal, so nothing here needs to spin. */}
        <Hourglass size={18} className="text-accent shrink-0" />
        <div className="flex-1">
          <div className="text-accent text-[14px] font-semibold">{i18nT('pages.projectsPage.generating_execution_plan')}{reduceMotion ? '' : dots}</div>
          <div className="text-muted text-[12px] mt-0.5">{i18nT('pages.projectsPage.analyzing_task_and_building_step_by_step_plan')}</div>
        </div>
        <button className="px-3 h-7 rounded-md border border-border bg-transparent text-muted text-[12px] cursor-pointer font-body hover:text-danger hover:border-danger transition-all shrink-0" onClick={onCancel}><X className="lucide-inline" /> {i18nT('pages.projectsPage.cancel')}</button>
      </div>
    </div>
  )
}
