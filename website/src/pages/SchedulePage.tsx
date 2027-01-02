import { sliceCodePoints } from '../utils/codePoints'
import { safeSetItem } from '../utils/safeStorage'
import { useState, useEffect, useCallback, useRef, useMemo, Fragment, type MutableRefObject, type RefObject } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Trans } from 'react-i18next'
import { useImeGuard } from '../hooks/useImeGuard'
import Clickable from '../components/Clickable'
import { List, CalendarDays, CalendarClock, Plus, ClipboardList, ChevronRight, Globe, History, Trash2, FolderPlus, MoreHorizontal, Pencil, Folder, LayoutGrid, GitPullRequestArrow, Download, KeyRound, Info, X, Loader2, Clock, FileCode2, SquareTerminal } from 'lucide-react'
import { api, type MemberRosterRow } from '../api/client'
import { asFrontRead, frontUntilRead } from '../api/readGate'
import { cronJobsQuery } from '../api/cronJobsQuery'
import { membersRosterQuery } from '../api/membersQuery'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useArmedDelete } from '../hooks/useArmedDelete'
import { PageHeader, Card, Btn, SendBtn, Badge, SearchInput, EmptyState, FilteredEmpty, Skeleton, Input } from '../components/ui'
import { CodeBlock } from '../components/CodeBlock'
import SegmentedControl from '../components/SegmentedControl'
import WeekGrid from '../components/WeekGrid'
import TimezoneSelect from '../components/TimezoneSelect'
import JobForm from '../components/JobForm'
import JobLogsView from '../components/JobLogsView'
import { JobApprovalsError } from '../components/JobApproval'
import ErrorNotice, { HiddenWhileWaiting } from '../components/ErrorNotice'
import { usePublishNavigationStake, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { crewDisplayName, type KiroCrewAgent } from '../components/AgentSelector'
import CrewAvatar from '../components/CrewAvatar'
import SimpleSelect from '../components/SimpleSelect'
import InfoTip from '../components/InfoTip'
import PageIntro from '../components/PageIntro'
import type { CronJob } from '../types'
import { usePageIntro } from '../hooks/usePageIntro'
import { useAgents } from '../hooks/useAgents'
import { useCronActions } from '../hooks/useCronActions'
import RoutineStart from '../components/RoutineStart'
import { useScrollEdges } from '../hooks/useScrollEdges'
import { useTableColumnWidths, type TableColumnSpec } from '../hooks/useTableColumnWidths'
import { useAppSelector, useAppDispatch } from '../store'
import { triggerRefresh } from '../store/dashboardSlice'
import { SaveCreateLabel, scheduleMinutes } from '../utils/cronUtils'
import { fmtListSchedule } from '../cards/scheduleText'
import { runWaitingUntil } from '../utils/cronRunWait'
import { isAutoPaused } from '../appRunState'
import { isPausedOneShot } from '../utils/cronOneShot'
import { useSortableTable } from '../hooks/useSortableTable'
import { SortableTableHead } from '../components/SortableHeader'
import ExecutionsView from '../components/ExecutionsView'
import { sanitizeLlmOutput } from '../utils/sanitize'
import { SCHEDULE_PRESETS, templateUpdate, presetCanonicalPrompt, type CronPrefill, type SchedulePreset } from '../utils/schedulePresets'
import { contentHash } from '../lib/contentHash'
import { groupJobsByFolder, loadCollapsedFolders, saveCollapsedFolders } from '../utils/cronFolders'
import type { CronFolder } from '../utils/cronFolders'
import CronFolderHeader from '../components/CronFolderHeader'
import CronBatchActionsMenu from '../components/CronBatchActionsMenu'
import { useScheduleBatchActions, BatchRunConfirmDialog, TelegramResultNotice } from './SchedulePageBatchActions'
import ScheduleCrewmateRosterNotice from './ScheduleCrewmateRosterNotice'
import ScheduleHostSignInHeld from './ScheduleHostSignInHeld'
import ScheduleBackgroundSessions from './ScheduleBackgroundSessions'
import { useIsMobile } from '../hooks/useIsMobile'
import ScheduleBotSections, { crewmateForJob, crewmateLabel } from './ScheduleBotSections'
import { JobRunText } from './SchedulePageJobRunText'
import { JobWhenCell, PausedOneShotNote, jobStatePill } from './ScheduleJobWhen'
import CronRowActions from '../components/CronRowActions'
import { useConfirm } from '../components/ConfirmDialog'
import DiscardJobDraftDialog from '../components/DiscardJobDraftDialog'
import AddJobSplitButton from '../components/AddJobSplitButton'
import ScheduleDenyRules from './ScheduleDenyRules'
import RunBackgroundJobs from '../components/RunBackgroundJobs'
import { useRenderedLocationIsCurrent } from '../hooks/useRenderedLocationIsCurrent'
import {
  DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem,
} from '../components/ui/dropdown-menu'
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '../components/ui/table'
import {
  Dialog, DialogContent, DialogHeader, DialogBody, DialogFooter, DialogTitle, DialogDescription,
} from '../components/ui/dialog'
import ScheduleTemplateGallery from '../components/ScheduleTemplateGallery'

import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'
import { useGuidePredicate, useGuideSelection } from '../guide/guidePredicates'
import { defaultAgentQuery } from '../api/defaultAgentQuery'
import { agentOrDefaultLabel } from '../utils/agentLabel'
import { compareText, fmtDateTimeNumeric } from '../i18n/format'
import { formatCadence } from '../utils/scheduleCadence'
import { browserTimeZone, isValidTimeZone, jobZoneCaption } from '../utils/tz'
import { guideConfirm, guidePick, guidePickControl } from '../uiLocations/targetRegistry'
import { useHeldReadError } from '../utils/queryReadFailed'
import type { ErrorReport } from '../utils/errorReport'
const RENDER_TZ_STORAGE_KEY = 'kirocrew.schedule.renderTz'

/**
 * Column count of the jobs table — the `colSpan` every full-width row uses
 * (empty states, folder headers, the ungrouped divider, per-folder errors).
 *
 * One constant rather than a literal per row: the folder rows were passing 11
 * against a 10-column table, which a browser tolerates but which silently rots
 * the moment a column is added or removed.
 */
const SCHEDULE_COLUMNS = 6

/**
 * The jobs table's declared min-width in px: the number in its
 * `min-w-[948px]` class. It exists as a constant only so a user's column
 * resize can move it (`JOBS_TABLE_MIN_WIDTH + jobCols.extra`); the class stays
 * the default, and `SchedulePage.columnContract.test.ts` holds the two equal.
 */
const JOBS_TABLE_MIN_WIDTH = 948

/**
 * The user-resizable jobs columns. Each `base` restates that column's
 * `w-[Npx]` class, pinned equal by the columnContract test, so an untouched
 * table is still laid out by the classes alone.
 *
 * Three columns are deliberately absent. The checkbox gutter has nothing to
 * reveal. Message is the residual: it has no width to drag, and it grows by
 * narrowing anything else. Actions is pinned `sticky right-0` and the overflow
 * cue anchors on its literal 148px.
 *
 * Minimums sit a little under each base rather than at a shared floor: a
 * relative time clipped to two glyphs reads as a rendering bug, not as a
 * choice.
 *
 * The row has no ID, Type, Status or Last run column (#52665). The job's id,
 * agent and owning session are its Name's hover text and its detail panel; a
 * script or command shows as code in Message; the status and the last run are
 * the When cell's two lines (`JobWhen`).
 */
const JOB_COLUMNS = {
  name: { base: 176, min: 80, max: 640 },
  schedule: { base: 172, min: 80, max: 480 },
  // Wide enough for the label plus the sort arrow (the jobs open sorted by
  // Next Run) and for a one-line state pill such as "Paused after 5 failures"
  // or "Waiting for sign-in": a pill never wraps.
  nextRun: { base: 236, min: 72, max: 280 },
} satisfies Record<string, TableColumnSpec>

const JOB_COLUMNS_STORAGE_KEY = 'kc:schedule:jobs-column-widths'

/**
 * Literal token the user must type to arm bulk delete.
 *
 * NOT display copy and NOT translatable: it is compared verbatim against the
 * input (`confirmArmed`), so a translated token can never satisfy the check —
 * the button stays disabled and bulk delete becomes unreachable in that
 * language. A zh-CN user typing the displayed 删除 hit exactly that.
 *
 * Exported so the instruction, the placeholder, and the comparison all read the
 * SAME value: they cannot drift, and there is no bare string literal here for
 * the i18n codemod to convert on a future run.
 */
export const BULK_DELETE_TOKEN = 'delete'

/**
 * Message for a React Query `error` — the same shape every catch block on
 * this page already uses (`e instanceof Error ? e.message : 'Failed'`), so a
 * query failure reads like an action failure.
 */
const queryErrorMessage = (e: unknown) =>
  e instanceof Error && e.message ? e.message : i18nT('pages.schedulePage.failed')

/** The catalog key for each reason code a row's `mcp_missing` carries (cron_service/mcp_check). */
const MCP_REASON_KEY: Readonly<Record<string, string>> = {
  not_set_up: 'pages.schedulePage.mcp_reason_not_set_up',
  switched_off: 'pages.schedulePage.mcp_reason_switched_off',
  not_signed_in: 'pages.schedulePage.mcp_reason_not_signed_in',
  program_not_found: 'pages.schedulePage.mcp_reason_program_not_found',
}

/** A missing server's reason in the page's language, or the backend's English
 *  `reason` when its code is absent (an older gateway) or unknown. */
const mcpReason = (m: { reason: string; code?: string }) =>
  m.code && Object.hasOwn(MCP_REASON_KEY, m.code) ? i18nT(MCP_REASON_KEY[m.code]) : m.reason
/**
 * Collapsed-by-default message cell. Shows a 1-line preview with a chevron;
 * click to toggle a <pre> block that preserves whitespace/indentation.
 * Accepts pre-sanitized message to avoid double sanitization (parent memoizes).
 */
export function CollapsibleMessage({ message }: { message: string }) {
  const [open, setOpen] = useState(false)
  const safe = useMemo(() => sanitizeLlmOutput(message), [message])
  const preview = safe.length > 80 ? sliceCodePoints(safe, 0, 80).replace(/\s+/g, ' ') + '…' : safe.replace(/\s+/g, ' ')
  return (
    <div className="text-sm">
      <Btn
        onClick={e => { e.stopPropagation(); setOpen(v => !v) }}
        aria-expanded={open}
        className="!p-0 !border-none !rounded-none flex items-start gap-1 text-left w-full hover:text-text-strong"
        title={open ? i18nT('pages.schedulePage.collapse') : i18nT('pages.schedulePage.expand')}
      >
        <ChevronRight size={14} className={`mt-[3px] shrink-0 transition-transform ${open ? 'rotate-90' : ''}`} />
        <span className={open ? 'text-muted text-[12px] min-w-0' : 'truncate min-w-0'}>{open ? i18nT('pages.schedulePage.hide_message') : preview}</span>
      </Btn>
      {open && (
        // Presentational content block; the handler only stops the click from
        // bubbling to the parent row toggle — it adds no interactive behavior.
        // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/click-events-have-key-events
        <pre
          onClick={e => e.stopPropagation()}
          className="mt-1.5 p-2.5 bg-bg-elevated border border-border rounded-md text-[12px] font-mono whitespace-pre-wrap break-words max-h-[280px] overflow-y-auto leading-relaxed"
        >{safe}</pre>
      )}
    </div>
  )
}


/**
 * Empty-state folder chip with confirm-before-delete, inline rename, and error display.
 * Uses the same inline-edit pattern as CronFolderHeader (Enter=commit, Escape=cancel).
 */
export function EmptyFolderChip({ folder, onRename, onDelete, error }: { folder: CronFolder; onRename: (name: string) => void; onDelete: () => void; error: string | null }) {
  const [confirming, setConfirming] = useState(false)
  const [editing, setEditing] = useState(false)
  const [editName, setEditName] = useState(folder.name)
  const ime = useImeGuard()

  // The chip name is a plain span, so the folder-actions trigger is the only
  // control that opens the rename and stays mounted through it. Closing the
  // editor unmounts the focused input, and a browser then drops focus to
  // `document.body`, so Enter and Escape hand focus back to that trigger. A
  // pointer blur moves nothing: the user already chose where focus goes. The
  // move waits a frame so it runs after the render that closes the editor.
  const triggerRef = useRef<HTMLButtonElement>(null)
  // Set when the Rename item is picked, read once when the menu finishes
  // closing (see `onCloseAutoFocus` below).
  const renamePickedRef = useRef(false)

  const commitRename = () => {
    const trimmed = editName.trim()
    if (trimmed && trimmed !== folder.name) onRename(trimmed)
  }
  const closeEditor = (reason: 'enter' | 'escape' | 'blur') => {
    if (reason !== 'escape') commitRename()
    setEditing(false)
    if (reason !== 'blur') requestAnimationFrame(() => triggerRef.current?.focus({ preventScroll: true }))
  }

  return (
    <div>
      <div className="flex items-center gap-2 px-3 py-2 rounded-md bg-bg-elevated/30 border border-border mb-1.5">
        <Folder size={14} className="text-accent shrink-0" />
        {editing ? (
          <Input
            autoFocus
            aria-label={i18nT('pages.schedulePage.cronFolders.rename')}
            className="bg-bg rounded px-2 py-0.5 flex-none min-w-[120px]"
            value={editName}
            onChange={e => setEditName(e.target.value)}
            {...ime.bindEnter({
              onEnter: () => closeEditor('enter'),
              onEscape: () => closeEditor('escape'),
              onBlur: () => closeEditor('blur'),
            })}
          />
        ) : (
          <span className="text-sm font-medium text-text">{folder.name}</span>
        )}
        <span className="text-[12px] text-muted">{i18nT('pages.schedulePage.cronFolders.job_count', { count: 0 })}</span>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Btn ref={triggerRef} className="!p-1 !border-none ml-auto" aria-label={i18nT('pages.schedulePage.cronFolders.folder_actions')}>
              <MoreHorizontal size={14} />
            </Btn>
          </DropdownMenuTrigger>
          <DropdownMenuContent
            align="end"
            className="min-w-[140px]"
            // Radix restores focus to the trigger when the menu closes, on a
            // timer that runs AFTER the rename input has mounted and taken
            // focus. That restore blurs the input, and the blur commits the
            // unchanged name and closes the editor the user just opened. When
            // Rename was picked the input already holds focus, so skip the
            // restore; Delete keeps it, so its confirmation appears with focus
            // still on the trigger beside it.
            onCloseAutoFocus={e => {
              if (!renamePickedRef.current) return
              renamePickedRef.current = false
              e.preventDefault()
            }}
          >
            <DropdownMenuItem onSelect={() => { setEditName(folder.name); renamePickedRef.current = true; setTimeout(() => setEditing(true), 0) }}>
              <Pencil size={13} className="shrink-0" />
              <span>{i18nT('pages.schedulePage.cronFolders.rename')}</span>
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setConfirming(true)} className="text-danger">
              <Trash2 size={13} className="shrink-0" />
              <span>{i18nT('pages.schedulePage.cronFolders.delete_folder')}</span>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {confirming && (
        <div className="flex items-center gap-3 px-3 py-1.5 mb-1.5 text-sm rounded-md bg-danger/5 border border-danger/20">
          <span className="text-text">{i18nT('pages.schedulePage.cronFolders.confirm_delete_folder', { name: folder.name })}</span>
          {/* The stock Btn is transparent, so on the danger tint it has no edge until hovered. */}
          <Btn danger onClick={() => { setConfirming(false); onDelete() }} className="border-border-strong bg-bg-elevated">
            {i18nT('pages.schedulePage.cronFolders.delete_folder_named', { name: folder.name })}
          </Btn>
          {/* Cancel unmounts the row and itself with it, which would drop
              focus to the page: hand it back to the trigger, as the rename
              editor does, a frame later so the row has gone. */}
          <Btn className="border-border-strong bg-bg-elevated" onClick={() => {
            setConfirming(false)
            requestAnimationFrame(() => triggerRef.current?.focus({ preventScroll: true }))
          }}>
            {i18nT('pages.schedulePage.cancel')}
          </Btn>
        </div>
      )}
      {/* askAgent on: the rename Input commits on submit and the folder is
          already persisted, so the hand-off has no draft to lose. */}
      <ErrorNotice variant="inline" className="px-3 py-1 mb-1.5" message={error} askAgent testId="schedule-empty-folder-error" />
    </div>
  )
}

/** Run and Cancel take turns as one button. The second half of a double press must not undo the first:
 *  a mouse counts its clicks (`detail`). A key press has no count, so it is a second half within 500 ms of the key press
 *  before on the same button. A click in between clears that.
 *  A held Enter can start repeating later than that; the rows drop its repeats by themselves. */
function useRepeatedPress(): (e: { detail: number; timeStamp: number; currentTarget: Element }) => boolean {
  const last = useRef<{ on: Element | null; ms: number }>({ on: null, ms: 0 })
  return ({ detail, timeStamp, currentTarget }) => {
    const soon = currentTarget === last.current.on && timeStamp - last.current.ms < 500
    last.current = { on: detail === 0 ? currentTarget : null, ms: timeStamp }
    return detail > 1 || (detail === 0 && soon)
  }
}

export default function SchedulePage() {
  const [jobs, setJobs] = useState<CronJob[]>([])
  const intro = usePageIntro('schedule')
  // A held job's note sits in its Next Run cell, or on a phone (that column off
  // screen) on its own row under the job.
  const isMobile = useIsMobile()
  const dispatch = useAppDispatch()
  const { agents, error: rosterError, reload: reloadRoster, reloading: rosterReloading } = useAgents(0)
  // A recovered roster must not be recovered for this form alone. `useAgents`
  // holds PER-INSTANCE state, and the app shell keeps its own copy
  // (shell/shortcuts/shellKeyboard.ts feeds it to the agent-cycle shortcuts), so a retry that refreshed only this
  // page would tell the user the roster is back while another surface still
  // holds the empty one. Bumping the shared refresh trigger — the same channel
  // chat already uses after an agent operation — makes one press recover every
  // consumer.
  const recoverRoster = useCallback(() => {
    reloadRoster()
    dispatch(triggerRefresh())
  }, [reloadRoster, dispatch])
  // Paired at the boundary: the picker is handed a failure it can act on, or
  // nothing at all — never an error with no way out of it.
  const rosterFailure = rosterError ? { reloading: rosterReloading, onReload: recoverRoster } : undefined
  // The default custom agent (a template) -- what an agent-less job runs --
  // comes from the shared, WS-invalidated + focus-refetched query rather than
  // useAgents' one-shot value, so the agent-column label's freshness matches
  // the agents rail's — one source of truth (issue #6495).
  const defaultAgentRead = useQuery({ ...defaultAgentQuery, select: d => d.default_template })
  const defaultAgentData = defaultAgentRead.data
  // Held through the 30s re-read (`refetchWhileFailed`), which clears `error`
  // while it runs: keyed on `isError`, the notice would blink out for each re-read.
  const { failed: defaultAgentFailed, error: defaultAgentError } = useHeldReadError(defaultAgentRead)
  const defaultAgent = defaultAgentData ?? ''
  const [cronFilter, setCronFilter] = useState('')
  // "By crewmate": '' lists every job, a crewmate name lists only that
  // crewmate's own schedules (rows whose `member_id` resolves to it).
  const [crewmateFilter, setCrewmateFilter] = useState('')
  const crewmateRosterRead = useQuery(membersRosterQuery)
  const rosterData = crewmateRosterRead.data
  const roster = useMemo(() => (Array.isArray(rosterData) ? rosterData : []), [rosterData])
  const [selected, setSelected] = useState<CronJob | null>(null)
  /**
   * Whether the job detail dialog is showing for `selected`.
   *
   * Deliberately NOT folded into `selected`: that state also drives the row
   * highlight, the calendar's selected entry, and the Executions view's job
   * filter, and all three must survive dismissing the dialog. The detail view
   * used to be a side panel that could stay open beside those views; a modal
   * cannot, so conflating "which job is selected" with "the detail view is
   * open" would drop the filter the moment the user closed the modal to look
   * at what it was filtering.
   */
  const [detailOpen, setDetailOpen] = useState(false)
  // The tab the detail dialog opens on: `logs` when a link asked for the run log.
  const [detailInitialTab, setDetailInitialTab] = useState<'details' | 'logs'>('details')
  const [creating, setCreating] = useState(false)
  const [prefill, setPrefill] = useState<CronPrefill | null>(null)
  // Whether the seeded preset performs repo/issue writes (shows a notice in the create panel).
  const [prefillWrites, setPrefillWrites] = useState(false)
  // Bumped on every preset pick so re-selecting the same preset remounts the
  // create panel (the panel is keyed on this; without it, edits from a prior
  // pick of the same preset would leak into the "fresh" form).
  const [prefillNonce, setPrefillNonce] = useState(0)
  // Saves that failed after their dialog closed, one per save: the dialog that
  // would have shown the error is gone, so the page says it instead.
  const [lateFailures, setLateFailures] = useState<(LateSaveFailure & { id: number })[]>([])
  const lateFailureSeq = useRef(0)
  // Typed work in the job dialog. Guarded at the page, so an in-app exit or the
  // browser's Back cannot unmount it: the leave is refused, and the draft stays
  // in the dialog already on screen until the user closes it.
  const [draftDirty, setDraftDirty] = useState(false)
  // The job dialog's own way out: it asks before typed work goes.
  const leaveDetailRef = useRef<(() => void) | null>(null)
  useRegisterNavigationLeaveGuard(() => !draftDirty)
  usePublishNavigationStake(draftDirty)
  const [jobsView, setJobsView] = useState<'list' | 'calendar' | 'executions'>('list')
  const [galleryOpen, setGalleryOpen] = useState(false)
  const [renderTz, setRenderTz] = useState<string>(() => {
    try {
      const stored = localStorage.getItem(RENDER_TZ_STORAGE_KEY)
      // A stored zone may be junk ("undefined" from an earlier build that
      // saved a missing browser zone): keep only names Intl accepts.
      if (isValidTimeZone(stored)) return stored
    } catch {
      // localStorage unavailable (private mode) — fall through to default
    }
    return browserTimeZone()
  })
  useEffect(() => {
    try {
      safeSetItem(RENDER_TZ_STORAGE_KEY, renderTz)
    } catch {
      // localStorage unavailable — don't block rendering
    }
  }, [renderTz])
  const [loadError, setLoadError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  // Batch selection + AWS-style bulk delete
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [batchConfirm, setBatchConfirm] = useState(false)
  const [batchDeleting, setBatchDeleting] = useState(false)
  const [batchError, setBatchError] = useState<string | null>(null)
  const [confirmText, setConfirmText] = useState('')
  const sanitizedJobs = useMemo(() => jobs.map(j => ({ ...j, safeMessage: sanitizeLlmOutput(j.message) })), [jobs])

  // ── Cron Folders ──
  // Folder definitions come through React Query (standard data-fetch path).
  // Failure degrades gracefully: jobs still render, prior data is kept on a
  // failed refetch, and `[]` renders the folderless layout — but the failure
  // itself is SAID (page-level notice below), not swallowed: a flat list with
  // no folders is otherwise indistinguishable from a folder fetch that broke.
  const queryClient = useQueryClient()
  const { data: cronFolders = [], isError: foldersFailed, error: foldersError } = useQuery({
    queryKey: ['cronFolders'],
    // Fronted with the jobs' first read (`load`), or the rows would be drawn flat and then regrouped.
    queryFn: async ctx => ((await frontUntilRead(ctx, () => api.cronFolders())) as CronFolder[]) || [],
  })
  const refreshFolders = useCallback(
    () => queryClient.invalidateQueries({ queryKey: ['cronFolders'] }),
    [queryClient],
  )
  const [collapsedFolders, setCollapsedFolders] = useState<Set<string>>(loadCollapsedFolders)
  // Collapsed Bot groups, keyed by `member_id` (not persisted). Held here, not
  // in ScheduleBotSections, so select-all reads the same rule the body renders.
  const [collapsedBots, setCollapsedBots] = useState<ReadonlySet<string>>(() => new Set())
  const toggleBotCollapse = useCallback((memberId: string) => {
    setCollapsedBots(prev => {
      const next = new Set(prev)
      if (next.has(memberId)) next.delete(memberId)
      else next.add(memberId)
      return next
    })
  }, [])
  const [folderModal, setFolderModal] = useState<{ mode: 'create'; resolve?: (id: string | undefined) => void } | null>(null)
  const [folderModalName, setFolderModalName] = useState('')
  const folderNameIme = useImeGuard()
  const batchConfirmIme = useImeGuard()
  const [folderModalError, setFolderModalError] = useState<string | null>(null)
  // One create at a time: a quick second Enter or click would otherwise POST
  // the same name twice. The ref blocks the repeat in the same tick; the state
  // disables Create and Cancel, labels Create "Creating…", and holds the dialog
  // open until the POST settles.
  const folderCreateInFlight = useRef(false)
  const [folderCreating, setFolderCreating] = useState(false)
  const toggleFolderCollapse = useCallback((folderId: string) => {
    setCollapsedFolders(prev => {
      const next = new Set(prev)
      if (next.has(folderId)) next.delete(folderId)
      else next.add(folderId)
      saveCollapsedFolders(next)
      return next
    })
  }, [])

  // Monotonic sequence guard: prevents stale load() responses from overwriting newer state.
  const loadSeq = useRef(0)

  const load = useCallback(async () => {
    const seq = ++loadSeq.current
    try {
      // Keep a prior error visible while its retry is in flight. Clearing it
      // before the successful response would let the ?job= effect consume the
      // deep link against the stale list.
      // Jobs are primary -- folders failure must not break the page.
      // A person waits on the first read, so it goes to the front of the read line. It joins the
      // one the rail has in flight for the same list; every later load is a read of its own.
      const fresh: CronJob[] = seq === 1
        ? await asFrontRead(() => queryClient.fetchQuery({ ...cronJobsQuery, staleTime: 0, retry: false }))
        : (await api.crons()).jobs || []
      if (seq !== loadSeq.current) return // stale response
      setLoadError(null)
      setJobs(fresh)
      setSelected(prev => prev ? fresh.find((j: CronJob) => j.id === prev.id) ?? null : null)
      // Drop any selected IDs that no longer exist (deleted elsewhere / by us).
      setSelectedIds(prev => {
        if (prev.size === 0) return prev
        const live = new Set(fresh.map(j => j.id))
        const next = new Set([...prev].filter(id => live.has(id)))
        return next.size === prev.size ? prev : next
      })
    } catch (e) {
      if (seq !== loadSeq.current) return // stale response
      setLoadError(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed_to_load_jobs'))
    } finally {
      if (seq === loadSeq.current) setLoading(false)
    }
  }, [queryClient])
  useEffect(() => { load() }, [load])

  // Auto-reload when the cron caches go stale: a 'crons' or 'cron_history'
  // refresh (a job starts or ends, a run is cancelled, a job or folder is
  // edited) at once, a turn-end 'history' frame at most once per
  // TURN_END_CRON_REFRESH_MS. Keyed on the kind-blind refreshTrigger, every
  // turn that ended on any session re-read the whole job list.
  const cronRefreshTrigger = useAppSelector(s => s.dashboard.cronRefreshTrigger)
  useEffect(() => { if (cronRefreshTrigger > 0) { load(); refreshFolders() } }, [cronRefreshTrigger, load, refreshFolders])

  const { running, actionError, setActionError, runNow, toggleEnabled, openInChat, cancelling, cancelRun } = useCronActions(load)
  const repeated = useRepeatedPress()
  // Measured overflow state for the jobs table's scroller — drives the fade cue
  // at the pinned Actions column's edge. Measured, not breakpoint-inferred: the
  // table overflows whenever the CONTAINER is narrower than its min-width,
  // which a resizable nav rail can cause at any viewport size.
  const [attachJobsScroller, jobsTableEdges, remeasureJobsEdges] = useScrollEdges<HTMLElement>()
  // Stable wrapper, like the hook's own callback ref: an inline arrow would be
  // a new function every render, and React detaches/reattaches a changed ref —
  // each detach writes edge state, which re-renders, which loops.
  const attachJobsTable = useCallback(
    (el: HTMLTableElement | null) => attachJobsScroller(el?.parentElement ?? null),
    [attachJobsScroller],
  )
  const jobCols = useTableColumnWidths(JOB_COLUMNS_STORAGE_KEY, JOB_COLUMNS)
  // A column resize moves the table's min-width, i.e. its scrollWidth, without
  // resizing the scroller's own box, so no observer reports it.
  useEffect(() => { remeasureJobsEdges() }, [jobCols.extra, remeasureJobsEdges])

  // ── Cron Folder handlers (depend on load) ──
  const handleNewFolder = useCallback(async (moveTo?: boolean): Promise<string | undefined> => {
    return new Promise<string | undefined>((resolve) => {
      setFolderModalName('')
      setFolderModalError(null)
      setFolderModal({ mode: 'create', resolve: moveTo ? resolve : undefined })
      // If not moveTo, resolve immediately (fire-and-forget open modal)
      if (!moveTo) resolve(undefined)
    })
  }, [])
  const handleFolderModalSubmit = useCallback(async () => {
    const name = folderModalName.trim()
    if (!name || folderCreateInFlight.current) return
    folderCreateInFlight.current = true
    setFolderCreating(true)
    try {
      setFolderModalError(null)
      const res = await api.createCronFolder(name) as { id: string }
      await refreshFolders()
      setFolderModal(prev => { prev?.resolve?.(res.id); return null })
    } catch (e) {
      // Keep modal OPEN so user can correct the name — show inline error
      setFolderModalError(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed'))
    } finally {
      folderCreateInFlight.current = false
      setFolderCreating(false)
    }
  }, [folderModalName, refreshFolders])
  const handleMoveJob = useCallback(async (jobId: string, folderId: string) => {
    try {
      await api.updateCron(jobId, { folder_id: folderId })
      // Only this job's own refusal: the slot is shared with other rows' errors.
      setActionError(prev => (prev?.id === jobId ? null : prev))
      // Auto-expand the target folder so moved job stays visible
      if (folderId) {
        setCollapsedFolders(prev => {
          if (!prev.has(folderId)) return prev
          const next = new Set(prev)
          next.delete(folderId)
          saveCollapsedFolders(next)
          return next
        })
      }
      await load()
    } catch (e) {
      setActionError({ id: jobId, msg: e instanceof Error ? e.message : i18nT('pages.schedulePage.failed') })
    }
  }, [load, setActionError])
  const handleDeleteFolder = useCallback(async (folderId: string) => {
    try {
      await api.deleteCronFolder(folderId)
      setActionError(null)
      await Promise.all([refreshFolders(), load()])
    } catch (e) {
      setActionError({ id: `folder-${folderId}`, msg: e instanceof Error ? e.message : i18nT('pages.schedulePage.failed') })
    }
  }, [load, refreshFolders, setActionError])

  // A row's Delete lives in its ⋯ menu, which closes on select, so the
  // confirm is a dialog rather than an armed second click on the row.
  // performDelete reports its own errors, so askDelete never rejects.
  const { confirm: confirmAction, confirmDialog } = useConfirm()
  const [deletingIds, setDeletingIds] = useState<ReadonlySet<string>>(() => new Set())
  const performDelete = useCallback(async (id: string) => {
    setDeletingIds(prev => new Set(prev).add(id))
    try {
      await api.deleteCron(id)
      setSelected(prev => prev?.id === id ? null : prev)
      await load()
    } catch (e: unknown) {
      setActionError({ id, msg: e instanceof Error ? e.message : i18nT('pages.schedulePage.delete_failed') })
    } finally {
      setDeletingIds(prev => { const next = new Set(prev); next.delete(id); return next })
    }
  }, [load, setActionError])
  const askDelete = useCallback(async (job: CronJob, returnFocusTo: RefObject<HTMLElement | null>) => {
    const yes = await confirmAction({
      title: i18nT('pages.schedulePage.delete_named_job', { name: job.name }),
      body: i18nT('pages.schedulePage.this_will_permanently_remove_the_scheduled_job_t'),
      confirmLabel: i18nT('pages.schedulePage.delete_job'),
      returnFocusTo,
    })
    if (yes) await performDelete(job.id)
  }, [confirmAction, performDelete])
  // The crewmates that own at least one listed job, for the filter.
  const crewmateOptions = useMemo(() => {
    const byName = new Map<string, MemberRosterRow>()
    for (const j of jobs) {
      const row = crewmateForJob(j.member_id, roster)
      if (row) byName.set(row.name, row)
    }
    return [...byName.values()].sort((a, b) => compareText(a.name, b.name))
  }, [jobs, roster])
  // The filter applies only while its crewmate is still an option: once that
  // crewmate's last job is deleted or the crewmate is gone, the list shows every
  // job again and the dropdown reads "All crewmates", rather than filtering to
  // nothing behind a trigger that says otherwise.
  const activeCrewmate = crewmateOptions.find(r => r.name === crewmateFilter)
  const filteredJobs = useMemo(() => sanitizedJobs.filter(j => {
    const row = crewmateForJob(j.member_id, roster)
    const crewmate = row?.name || ''
    // Searchable by the label the row shows as well as the internal name.
    const crewmateText = row ? `${row.name} ${crewDisplayName(row)}` : ''
    return (!activeCrewmate || crewmate === activeCrewmate.name) &&
      (!cronFilter.trim() || (j.name+' '+j.safeMessage+' '+(j.agent||'')+' '+crewmateText+' '+(j.model||'')+' '+(j.session_key||'')).toLowerCase().includes(cronFilter.trim().toLowerCase()))
  }), [sanitizedJobs, cronFilter, activeCrewmate, roster])
  const filterActive = !!cronFilter.trim() || !!activeCrewmate
  const scheduleComparators = useMemo(() => ({
    name: (a: CronJob, b: CronJob) => compareText(a.name, b.name),
    // Clock time first, so `9:00 AM` precedes `1:00 PM` -- the label sorts wrongly
    // as text. Rows with no clock (raw fallback, intervals) go last, then by label.
    schedule: (a: CronJob, b: CronJob) => {
      const ka = scheduleMinutes(a), kb = scheduleMinutes(b)
      if (ka === null || kb === null) {
        if (ka !== kb) return ka === null ? 1 : -1
        return compareText(fmtListSchedule(a), fmtListSchedule(b))
      }
      return ka - kb || compareText(fmtListSchedule(a), fmtListSchedule(b))
    },
    nextRun: (a: CronJob, b: CronJob) => (a.next_run_ts ?? Infinity) - (b.next_run_ts ?? Infinity),
  }), [])
  const { sorted: sortedScheduleJobs, sort: schedSort, toggle: toggleSchedSort } = useSortableTable(filteredJobs, 'cron-schedule', scheduleComparators, { key: 'nextRun', dir: 'asc' }, { resetUnknownKey: true })

  // ── Batch selection helpers (operate over the currently visible/filtered rows) ──
  // Rows actually visible in the table, by the rule the body renders: a Bot
  // job is hidden only by its collapsed Bot group (it sits there even with a
  // folder_id, so folder collapse does not apply), the user's own job only by
  // its collapsed folder; a filter bypasses both. Select-all must not silently
  // include a hidden row, nor skip a shown one.
  const visibleScheduleJobs = useMemo(
    () => filterActive
      ? sortedScheduleJobs
      : sortedScheduleJobs.filter(j => j.member_id
        ? !collapsedBots.has(j.member_id)
        : !(j.folder_id && collapsedFolders.has(j.folder_id))),
    [sortedScheduleJobs, filterActive, collapsedFolders, collapsedBots],
  )
  const allVisibleSelected = visibleScheduleJobs.length > 0 && visibleScheduleJobs.every(j => selectedIds.has(j.id))
  const someVisibleSelected = visibleScheduleJobs.some(j => selectedIds.has(j.id))
  const toggleOne = useCallback((id: string) => {
    setSelectedIds(prev => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n })
  }, [])
  const toggleAllVisible = useCallback(() => {
    setSelectedIds(prev => {
      const allSel = visibleScheduleJobs.length > 0 && visibleScheduleJobs.every(j => prev.has(j.id))
      const n = new Set(prev)
      if (allSel) visibleScheduleJobs.forEach(j => n.delete(j.id))
      else visibleScheduleJobs.forEach(j => n.add(j.id))
      return n
    })
  }, [visibleScheduleJobs])
  const clearSelection = useCallback(() => setSelectedIds(new Set()), [])
  const selectedJobs = useMemo(() => jobs.filter(j => selectedIds.has(j.id)), [jobs, selectedIds])
  // Guide facts: the job table is drawn in the List view only, and a guide's
  // "choose the job" step completes once a job's panel is open (whether one
  // is, and whether any exists; never which).
  useGuidePredicate('schedule_list_view', jobsView === 'list')
  useGuidePredicate('has_schedules', jobs.length > 0)
  useGuideSelection('job_open', { selected: detailOpen && !!selected, available: jobs.length > 0, name: selected?.name })
  // A move to a folder moves every checked job, so a guide moving one job
  // goes on only while exactly that one is checked.
  useGuideSelection('one_job_checked', { selected: selectedJobs.length === 1, available: jobs.length > 0, name: selectedJobs.length === 1 ? selectedJobs[0].name : undefined })
  const openBatchConfirm = useCallback(() => { setBatchError(null); setConfirmText(''); setBatchConfirm(true) }, [])
  const runBatchDelete = useCallback(async () => {
    const ids = Array.from(selectedIds)
    if (ids.length === 0) return
    setBatchDeleting(true); setBatchError(null)
    try {
      const res = await api.batchDeleteCron(ids)
      const failed: string[] = Array.isArray(res?.failed) ? res.failed : []
      setSelected(prev => prev && selectedIds.has(prev.id) && !failed.includes(prev.id) ? null : prev)
      await load()
      if (failed.length) {
        // Keep the failures selected so the user can retry; surface the count.
        setSelectedIds(new Set(failed))
        // `count` (the total) drives plural-category selection; `{{failed}}` is
        // interpolation-only. Catalog values must keep the noun agreeing with
        // {{count}}, not {{failed}}.
        setBatchError(i18nT('pages.schedulePage.job_could_not_be_deleted', { count: ids.length, failed: failed.length }))
      } else {
        setSelectedIds(new Set())
        setBatchConfirm(false)
      }
    } catch (e) {
      setBatchError(e instanceof Error ? e.message : i18nT('pages.schedulePage.batch_delete_failed'))
    } finally {
      setBatchDeleting(false)
    }
  }, [selectedIds, load])
  const confirmArmed = confirmText.trim().toLowerCase() === BULK_DELETE_TOKEN

  const { batchBusy, routinesHeld, runConfirmIds, runSkipped, batchMenuLayer, closeRunConfirm, closeBatchConfirm, applyBatch, onBatchAction, sendToTelegram, telegramResult } =
    useScheduleBatchActions({ selectedJobs, running, load, setSelectedIds, setActionError, setBatchConfirm })

  // Open the create panel blank (from "Create your first job" / "Add Job").
  const openBlankCreate = useCallback(() => { setSelected(null); setDetailOpen(false); setPrefill(null); setCreating(true) }, [])
  // Open the create panel seeded from a pre-canned schedule card.
  const openPreset = useCallback((p: SchedulePreset) => { setSelected(null); setDetailOpen(false); setPrefill({ ...p.prefill, sourcePreset: p.id, sourceTemplatePrompt: presetCanonicalPrompt(p.id) }); setPrefillWrites(!!p.writes); setPrefillNonce(n => n + 1); setCreating(true) }, [])
  // Open the detail dialog on a job (row click / calendar entry click).
  const openDetail = useCallback((job: CronJob, tab: 'details' | 'logs' = 'details') => { setCreating(false); setPrefill(null); setSelected(job); setDetailInitialTab(tab); setDetailOpen(true) }, [])
  // `?job=<id>` opens that job's detail once the list has loaded, then drops the
  // param so a reload or Back does not reopen it. A Crewmate Profile's schedule
  // row links here; an id that no longer exists simply lands on the list.
  // `&tab=logs` opens the dialog on that job's run log.
  const [searchParams, setSearchParams] = useSearchParams()
  const deepLinkJob = searchParams.get('job')
  const deepLinkTab = searchParams.get('tab') === 'logs' ? 'logs' : 'details'
  // `&denyRule=<rule>`: a refusal note's link; the dialog offers to allow that rule.
  const deepLinkDenyRule = searchParams.get('denyRule')
  const [denyOffer, setDenyOffer] = useState<string | null>(null)
  const locationIsCurrent = useRenderedLocationIsCurrent()
  useEffect(() => {
    // A failed list read has not answered whether the requested job exists.
    // Preserve the param so a successful retry can still resolve it.
    if (!deepLinkJob || loading || loadError) return
    // A render that lags a newer navigation must not open the old job or
    // replace the newer entry; it runs again once the router catches up.
    if (!locationIsCurrent()) return
    const job = jobs.find((j) => j.id === deepLinkJob)
    if (job) { setDenyOffer(deepLinkDenyRule); openDetail(job, deepLinkTab) }
    setSearchParams((prev) => { const next = new URLSearchParams(prev); next.delete('job'); next.delete('tab'); next.delete('denyRule'); return next }, { replace: true })
  }, [deepLinkJob, deepLinkTab, deepLinkDenyRule, loading, loadError, jobs, openDetail, setSearchParams, locationIsCurrent])
  // Dismiss the dialog. `selected` survives on purpose — see its declaration.
  const closeDetail = useCallback(() => { setDetailOpen(false); setCreating(false); setPrefill(null); setPrefillWrites(false); setDenyOffer(null) }, [])
  // The dialog is bound to `selected` existing, so a job deleted underneath us
  // (its row removed by `load()`) closes the dialog without a second signal.
  const detailDialogOpen = creating || (detailOpen && !!selected)

  // When the templates empty state is showing, use an 8px bottom pad (matching
  // the left-nav panel's m-2 edge) so the card row's bottom lines up with the
  // sidebar's bottom. The list/table view keeps the standard pb-8.
  const showEmptyState = !loading && !loadError && jobs.length === 0 && !creating

  return (
    <div className="flex flex-1 min-h-0 overflow-hidden">
      <div className="flex-1 min-w-0 flex flex-col min-h-0">
        {/* View switching is NAVIGATION, so it sits at page level rather than in
            the list's own toolbar — next to three action buttons it read as
            three more of them. `collapse={false}`: this lives in the header's
            flex row whose width it contributes to, so the responsive
            measurement would be circular (same reason the Crews page passes
            it). */}
        {/* `subtitle` is ONE key, never a sentence assembled from two: the i18n
            render gate's `fragment/multi-unit` rule fires on a visible text run
            built from several catalog lookups, and rightly — a translator cannot
            reorder across the seam. The chat affordance the deleted banner
            carried moved into the Add Job menu, where it is its own text unit. */}
        <PageHeader
          title={i18nT('pages.schedulePage.schedule')}
          subtitle={i18nT('pages.schedulePage.manage_recurring_cron_jobs_and_scheduled_tasks')}
          actions={
            <SegmentedControl
              segments={[
                { key: 'list' as const, label: i18nT('pages.schedulePage.view_list'), icon: <List size={14} /> },
                { key: 'calendar' as const, label: i18nT('pages.schedulePage.view_calendar'), icon: <CalendarDays size={14} /> },
                { key: 'executions' as const, label: i18nT('pages.schedulePage.view_executions'), icon: <History size={14} />, ...uiLocation('schedule.view-executions') },
              ]}
              value={jobsView}
              onChange={setJobsView}
              layoutId="schedule-view"
              collapse={false}
            />
          }
        />
        <div ref={intro.contentRef} tabIndex={intro.focusable ? -1 : undefined} className={`flex-1 overflow-y-auto px-3 sm:px-6 min-h-0 ${intro.focusable ? 'outline-none' : ''} ${showEmptyState ? 'pb-2' : 'pb-8'} ${showEmptyState && intro.shown ? 'sm:flex sm:flex-col' : ''}`}>
          {intro.shown && <PageIntro page="schedule" className="-ml-3 sm:-ml-6 pl-rail-offset-4 md:pl-rail-offset-6" onClose={intro.close} onTurnOff={intro.turnOff} />}
          {/* Read failures that used to be silent on the list page: a failed
              agent roster was only forwarded into the job dialog, and a failed
              folder or default-agent fetch fell back to a flat list / the
              literal 'default' with nothing to say why. All three are
              load/list reads and the dialog with the only draft on this page
              is closed while they show, so askAgent is on. The roster notice
              hides while the dialog is open: the agent picker inside it
              renders the same failure with the same Retry, and two copies of
              one report would be noise. */}
          {rosterError && !detailDialogOpen && (
            <div className="flex flex-wrap items-center gap-2 mb-3">
              <ErrorNotice className="flex-1 min-w-0" message={i18nT('components.agentSelector.roster_load_failed')} askAgent testId="schedule-roster-error" />
              {/* `aria-disabled` plus the guard, NOT `disabled`, which leaves the tab
                  order and drops a keyboard user's focus to the page while it runs. */}
              <Btn
                onClick={() => { if (!rosterReloading) recoverRoster() }}
                aria-disabled={rosterReloading || undefined}
                aria-busy={rosterReloading}
                className="aria-disabled:opacity-30 aria-disabled:cursor-default"
              >
                {rosterReloading ? i18nT('components.agentSelector.retrying') : i18nT('components.agentSelector.retry')}
              </Btn>
            </div>
          )}
          {/* Only when a listed job needs the roster: with no crewmate job the
              failed read costs the page nothing worth reporting. */}
          <ScheduleCrewmateRosterNotice read={crewmateRosterRead} show={jobs.some(j => j.member_id) && !detailDialogOpen} errorMessage={queryErrorMessage} />
          {lateFailures.map(f => (
            <ErrorNotice
              key={f.id}
              className="mb-3"
              title={f.confirmed ? i18nT('pages.schedulePage.late_save_failed', { job: f.name }) : i18nT('pages.schedulePage.late_save_unconfirmed', { job: f.name })}
              message={f.message}
              report={f.report}
              footer={f.report && f.report.message !== f.message && <span className="text-muted">{f.report.message}</span>}
              askAgent
              onDismiss={() => setLateFailures(prev => prev.filter(x => x.id !== f.id))}
              testId="schedule-late-save-error"
            />
          ))}
          {foldersFailed && (
            <ErrorNotice className="mb-3" message={queryErrorMessage(foldersError)} askAgent testId="schedule-folders-error" />
          )}
          {defaultAgentFailed && (
            <ErrorNotice className="mb-3" message={queryErrorMessage(defaultAgentError)} askAgent testId="schedule-default-agent-error" />
          )}
          {loadError ? (
            <div className="flex flex-col items-center justify-center py-20 text-center">
              <ErrorNotice message={loadError} askAgent className="mb-3" />
              <HiddenWhileWaiting message={loadError}><Btn onClick={load}>{i18nT('pages.schedulePage.retry')}</Btn></HiddenWhileWaiting>
            </div>
          ) : loading ? (
            <div className="flex items-center justify-center py-20"><Skeleton className="h-6 w-32 rounded" /></div>
          ) : jobs.length === 0 && !creating ? (
            // Under a page guide this shrinks to the room left, never below its content.
            <div className="flex flex-col sm:h-full">
              {cronFolders.length > 0 && (
                <div className="mb-4">
                  {cronFolders.map(f => (
                    <EmptyFolderChip
                      key={`empty-fh-${f.id}`}
                      folder={f}
                      onRename={async (name) => { try { await api.updateCronFolder(f.id, { name }); await refreshFolders() } catch (e) { setActionError({ id: `folder-${f.id}`, msg: e instanceof Error ? e.message : i18nT('pages.schedulePage.failed') }) } }}
                      onDelete={() => handleDeleteFolder(f.id)}
                      error={actionError?.id === `folder-${f.id}` ? actionError.msg : null}
                    />
                  ))}
                </div>
              )}
              <div className="sm:flex-1 flex flex-col items-center sm:justify-center text-center min-h-0 py-4 sm:py-8">
                <CalendarClock className="w-16 h-16 text-muted/20 mb-4" strokeWidth={1} aria-hidden="true" />
                <div className="text-muted text-sm font-medium">{i18nT('pages.schedulePage.no_scheduled_jobs_yet')}</div>
                <p className="text-sm text-muted max-w-[360px] mb-5 mt-2">{i18nT('pages.schedulePage.schedule_recurring_tasks_to_run_automatically_ch')}</p>
                <SendBtn onClick={openBlankCreate} {...uiLocation('schedule.create-first')}>
                  <span className="flex items-center gap-1.5">
                    <Plus size={14} aria-hidden="true" />
                    {i18nT('pages.schedulePage.create_your_first_job')}
                  </span>
                </SendBtn>
                <p className="text-[12px] text-muted mt-3">{i18nT('pages.schedulePage.or')} <a href="/chat" className="text-accent hover:underline">{i18nT('pages.schedulePage.ask_in_chat')}</a> {i18nT('pages.schedulePage.try_remind_me_to_check_my_pipeline_every_morning')}</p>
              </div>

              {/* Pre-canned schedules pinned to the bottom: click to open the
                  create flow pre-filled. Only FEATURED presets surface here so
                  the empty state stays compact as the full catalog grows — the
                  rest live in the "Browse all templates" gallery. */}
              <div className="w-full shrink-0 pt-4 sm:pt-6">
                <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                  <div className="text-left text-[12px] font-medium uppercase tracking-[.04em] text-muted">{i18nT('pages.schedulePage.start_from_a_pre_made_schedule')}</div>
                  <Btn onClick={() => setGalleryOpen(true)} {...uiLocation('schedule.templates')}>
                    <span className="flex items-center gap-1.5"><LayoutGrid size={14} aria-hidden="true" /> {i18nT('pages.schedulePage.browse_all_templates')}</span>
                  </Btn>
                </div>
                <div className="grid gap-4 grid-cols-1 sm:grid-cols-2 xl:grid-cols-4">
                  {SCHEDULE_PRESETS.filter(p => p.featured).map(p => (
                    <Clickable
                      key={p.id}
                      onClick={() => openPreset(p)}
                      className="group flex flex-col items-start gap-2 text-left px-5 py-5 rounded-[20px] bg-card border border-border hover:border-accent/50 hover:bg-bg-hover transition-colors focus-ring cursor-pointer"
                    >
                      <span className="text-accent shrink-0">{p.icon}</span>
                      <span className="text-[15px] font-semibold text-text-strong leading-snug">{p.title}</span>
                      <span className="text-[13px] leading-[18px] text-muted">{p.description}</span>
                      <span className="flex items-center gap-2 mt-auto">
                        <span className="text-[12px] text-muted font-medium">{formatCadence(p.prefill)}</span>
                        {p.writes && (
                          <span className="inline-flex items-center gap-1 text-[11px] font-medium text-warn-text bg-warn-subtle rounded-full px-2 py-0.5" title={i18nT('pages.schedulePage.writes_badge_tooltip')}>
                            <GitPullRequestArrow size={11} aria-hidden="true" />
                            {i18nT('pages.schedulePage.writes_to_your_repos')}
                          </span>
                        )}
                      </span>
                    </Clickable>
                  ))}
                </div>
              </div>
            </div>
          ) : (<>
          {/* Create lives ABOVE the view switch so it survives Calendar and
              Executions — it used to sit in the card header, which every view
              shared. Filter, batch actions and New folder are list-only: there
              is nothing to filter or select in the other two. */}
          <div className="mb-3 flex flex-wrap items-center gap-2">
            {jobsView === 'list' && (<>
              <div className="flex-1 min-w-[140px] sm:min-w-[200px]"><SearchInput placeholder={i18nT('pages.schedulePage.filter_jobs')} value={cronFilter} onChange={e => setCronFilter(e.target.value)} /></div>
              {crewmateOptions.length > 0 && (
                <SimpleSelect
                  aria-label={i18nT('pages.schedulePage.filter_by_crewmate')}
                  options={crewmateOptions.map(r => r.name)}
                  optionLabels={crewmateOptions.map(r => crewDisplayName(r))}
                  optionIcons={crewmateOptions.map(r => <CrewAvatar key={r.name} seed={r.name} avatar={r.avatar} size={16} />)}
                  value={activeCrewmate?.name ?? ''}
                  onChange={setCrewmateFilter}
                  clearLabel={i18nT('pages.schedulePage.all_crewmates')}
                  className="shrink-0 w-auto min-w-[160px]"
                />
              )}
              {selectedIds.size > 0 && (
                <div className="flex items-center gap-2 shrink-0">
                  <span className="text-[13px] text-muted whitespace-nowrap">{i18nT('pages.schedulePage.n_selected', { count: selectedIds.size })}</span>
                  <Btn onClick={clearSelection}>{i18nT('pages.schedulePage.clear')}</Btn>
                  <CronBatchActionsMenu
                    jobs={selectedJobs}
                    running={running}
                    routinesHeld={routinesHeld}
                    busy={batchBusy}
                    layer={batchMenuLayer}
                    onAction={onBatchAction}
                    folders={cronFolders}
                    deleteCount={selectedIds.size}
                    onDelete={openBatchConfirm}
                    onMove={async (folderId) => {
                      const ids = Array.from(selectedIds)
                      const results = await Promise.allSettled(ids.map(id => api.updateCron(id, { folder_id: folderId })))
                      const failedIds = ids.filter((_, i) => results[i].status === 'rejected')
                      if (failedIds.length > 0) {
                        // Keep the failures selected so the user can retry the move.
                        setSelectedIds(new Set(failedIds))
                        setActionError({ id: 'batch-move', msg: i18nT('pages.schedulePage.cronFolders.batch_move_failed', { count: failedIds.length, total: ids.length }) })
                      } else {
                        setSelectedIds(new Set())
                        setActionError(prev => (prev?.id === 'batch-move' ? null : prev))
                      }
                      if (folderId) {
                        setCollapsedFolders(prev => {
                          if (!prev.has(folderId)) return prev
                          const next = new Set(prev)
                          next.delete(folderId)
                          saveCollapsedFolders(next)
                          return next
                        })
                      }
                      await load()
                    }}
                    onNewFolder={handleNewFolder}
                    onSendToTelegram={sendToTelegram}
                  />
                </div>
              )}
              <Btn onClick={() => handleNewFolder()} {...uiLocation('schedule.new-folder')}>
                <span className="flex items-center gap-1.5">
                  <FolderPlus size={14} aria-hidden="true" />
                  {i18nT('pages.schedulePage.cronFolders.new_folder')}
                </span>
              </Btn>
            </>)}
            <span className={jobsView === 'list' ? '' : 'ml-auto'}>
              <AddJobSplitButton onBlank={openBlankCreate} onBrowseTemplates={() => setGalleryOpen(true)} />
            </span>
          </div>
          {jobsView === 'calendar' ? (<>
              <div className="flex items-center gap-2 mb-3 text-[13px] text-muted">
                <Globe className="lucide-inline" />
                {/* Control is correctly associated via htmlFor+id (the select can't be nested); label-has-for's nesting requirement is a false positive here. */}
                <label htmlFor="schedule-render-tz" className="mr-1">{i18nT('pages.schedulePage.render_in')}</label>
                <TimezoneSelect id="schedule-render-tz" value={renderTz} onChange={setRenderTz} />
                <InfoTip text={i18nT('pages.schedulePage.changes_only_how_the_calendar_grid_is_displayed')} />
              </div>
              <WeekGrid jobs={jobs} selectedId={selected?.id} onSelect={openDetail} renderTz={renderTz} />
            </>) : jobsView === 'executions' ? (
              <ExecutionsView job={selected ?? undefined} onClearJob={() => setSelected(null)} />
            ) : (<>
            {/* The table sits in a Card so the data section reads as one framed
                block, matching the repo's page-layout pattern (HooksPage). No
                CardTitle: the page header already names this surface, and the
                view switcher next to it says which of the three views is on —
                a "Jobs" heading between them would restate both. */}
            <Card className="p-3 mb-0 overflow-x-auto">
            {/* Not behind the job dialog: its Logs tab shows the same notice, and its Details tab may hold a draft. */}
            <JobApprovalsError running={!detailDialogOpen && jobs.some(j => j.is_running && runWaitingUntil(j) === null)} />
            {/* askAgent on: the jobs a batch move touches are already persisted,
                and the failed ids stay selected across the hand-off's return. */}
            {actionError?.id === 'batch-move' && (
              <ErrorNotice className="mb-2" message={actionError.msg} askAgent testId="schedule-batch-move-error" />
            )}
            {actionError?.id === 'batch-action' && (
              <ErrorNotice className="mb-2" message={actionError.msg} askAgent testId="schedule-batch-action-error" />
            )}
            {actionError?.id === 'batch-telegram' && <TelegramResultNotice failed={actionError.msg} result={telegramResult} />}
            {/* `table-fixed`: the column widths below are a CONTRACT, not a
                hint. With auto layout a single long cell (an agent name, a cron
                expression) widens the whole table past its container and the
                Actions column walks off the right edge — which is what happened
                once cells stopped wrapping. Fixed layout makes horizontal
                overflow structurally impossible: over-long values truncate with
                a tooltip instead of pushing their neighbours.

                Every column carries a px width EXCEPT Message, which is the sole
                residual: it is the one column whose value has no natural length,
                so it should absorb every pixel the viewport has spare. Two rules
                keep that from turning into a collapse, both pinned by
                `SchedulePage.columnContract.test.ts`:

                - No PERCENTAGE widths. A percentage column grows with the table,
                  so it takes a share of exactly the width the residual column
                  needs. With the previous 15%/13%/12% the residual was
                  `0.6 × width − 540px`, i.e. ZERO at the table's own 900px
                  min-width — and a fixed layout does not shrink content to fit,
                  it overlaps the next cell. That is what put the Message chevron
                  and preview on top of the Status badge at phone widths, and on a
                  1280px desktop with the nav rail open (measured 0px there too).
                - `min-w` covers the nine px columns (1014px, border-box, so the
                  `p-2`/`px-2` is inside each) PLUS a 180px floor for Message —
                  enough for the 14px chevron and a one-line preview. A narrower
                  container scrolls the table, which is honest; voiding a column
                  silently is not. Widening any px column means moving `min-w` by
                  the same amount: the two numbers are one statement, and editing
                  only the column takes the difference out of Message. */}
            <div className="@container relative">
            {/* The scroller is the shadcn Table's own wrapper (the table's
                parentElement — `relative w-full overflow-x-auto` in
                ui/table.tsx); `sticky right-0` on the Actions cells resolves
                against it, so the overflow measurement must read the same box.
                `className` stays the FIRST attribute: the columnContract test
                anchors on the literal `<Table className="table-fixed` opener.

                The inline min-width exists only once the user has resized a
                column, and restates the rule above mechanically: the px
                columns moved by `extra`, so min-width moves by the same
                amount and Message keeps its floor. */}
            <Table className="table-fixed min-w-[948px]" style={jobCols.extra ? { minWidth: JOBS_TABLE_MIN_WIDTH + jobCols.extra } : undefined} aria-label={i18nT('pages.schedulePage.jobs_table')} {...uiLocation('schedule.job-list', attachJobsTable)}>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead className="w-[36px] px-2 text-center">
                    <input
                      type="checkbox"
                      aria-label={i18nT('pages.schedulePage.select_all_jobs')}
                      title={i18nT('pages.schedulePage.select_deselect_all_jobs_matching_the_current_fi')}
                      className="accent-accent cursor-pointer align-middle"
                      checked={allVisibleSelected}
                      onChange={toggleAllVisible}
                      {...uiLocation('schedule.select-all', el => { if (el instanceof HTMLInputElement) el.indeterminate = !allVisibleSelected && someVisibleSelected })}
                    />
                  </TableHead>
                  <SortableTableHead label={i18nT('pages.schedulePage.name')} sortKey="name" sort={schedSort} onToggle={toggleSchedSort} className="w-[176px] relative" style={jobCols.style('name')} resizer={jobCols.resizer('name')} />
                  {/* 172px: the value is a repeat plus a clock. The Next Run
                      column took 104px so a state pill fits on one line, paid
                      from here (60px) and from Name (44px), not from Message, which keeps its
                      floor. A long value such as `Monthly on day 1 · 10:00 AM`
                      is cut, with the whole text in the cell's hover. */}
                  <SortableTableHead label={i18nT('pages.schedulePage.schedule')} sortKey="schedule" sort={schedSort} onToggle={toggleSchedSort} className="w-[172px] relative" style={jobCols.style('schedule')} resizer={jobCols.resizer('schedule')} />
                  <TableHead>{i18nT('pages.schedulePage.message')}</TableHead>
                  <SortableTableHead label={i18nT('pages.schedulePage.next_run')} sortKey="nextRun" sort={schedSort} onToggle={toggleSchedSort} className="w-[236px] relative" style={jobCols.style('nextRun')} resizer={jobCols.resizer('nextRun')} />
                  {/* 148px: under `table-fixed` a column width is a CONTRACT,
                      so a cell whose controls need more than it spills OUT of
                      the table instead of widening it. The two inline controls
                      (Run or Cancel, the ⋯ menu) fit in 148px with Cancel, the
                      wider of the two labels. Delete is a ⋯ menu item.

                      `sticky right-0`: Actions is the last of six columns, so in
                      a container narrower than the table's min-width it starts
                      past the scroll edge and every Run/Delete costs a horizontal
                      scroll. Pinning it to the scrollport's right edge keeps row
                      actions reachable while the other columns scroll under it —
                      which is why the cell needs an OPAQUE `bg-card` (the Card's
                      own surface): the default cell background is transparent and
                      the scrolling columns would show through. Sticky changes
                      paint position, not column width, so the `w-[148px]`
                      contract above still holds. The seam is TWO parts, both
                      gated on the measured overflow flag so a full-width table
                      renders neither: a 1px child div in this cell (legible over
                      whitespace, where a fade into the same surface colour
                      vanishes — a child div and not `border-l`, because under
                      Preflight's `border-collapse: collapse` a cell border
                      belongs to the collapsed table grid and stays at the
                      cell's layout slot instead of travelling with the sticky
                      cell) and the gradient painted after the table (says
                      "content continues", which a 1px rule alone does not). */}
                  <TableHead className="sticky right-0 w-[148px] bg-card text-right">
                    {jobsTableEdges.right && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
                    {i18nT('pages.schedulePage.actions')}
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>{jobs.length === 0
              ? <TableRow className="hover:bg-transparent"><TableCell colSpan={SCHEDULE_COLUMNS}><EmptyState icon={<ClipboardList className="lucide-inline" />} title={i18nT('pages.schedulePage.no_cron_jobs')} /></TableCell></TableRow>
              : sortedScheduleJobs.length === 0
              ? <TableRow className="hover:bg-transparent"><TableCell colSpan={SCHEDULE_COLUMNS}><FilteredEmpty query={cronFilter.trim() || (activeCrewmate ? crewDisplayName(activeCrewmate) : '')} onClear={() => { setCronFilter(''); setCrewmateFilter('') }} noun={i18nT('pages.schedulePage.jobs_noun')} /></TableCell></TableRow>
              : <ScheduleBotSections jobs={sortedScheduleJobs} roster={roster} colSpan={SCHEDULE_COLUMNS} filterActive={filterActive} collapsed={collapsedBots} onToggleCollapse={toggleBotCollapse} renderJobs={(list, withFolders) => {
                const groups = groupJobsByFolder(list, withFolders ? cronFolders : [], { omitEmpty: filterActive })
                const hasFolders = withFolders && cronFolders.length > 0
                return groups.map(group => {
                  const folderId = group.folder?.id
                  // Fix #3: bypass persisted collapse state while filter is active
                  const isCollapsed = filterActive ? false : (folderId ? collapsedFolders.has(folderId) : false)
                  return (
                    <Fragment key={`group-${folderId || 'ungrouped'}`}>{group.folder && (
                      <CronFolderHeader
                        key={`fh-${folderId}`}
                        folder={group.folder}
                        jobCount={group.jobs.length}
                        collapsed={isCollapsed}
                        onToggleCollapse={() => folderId && toggleFolderCollapse(folderId)}
                        onRename={async (name) => { if (folderId) { try { await api.updateCronFolder(folderId, { name }); await refreshFolders() } catch (e) { setActionError({ id: `folder-${folderId}`, msg: e instanceof Error ? e.message : i18nT('pages.schedulePage.failed') }) } } }}
                        onDelete={() => folderId && handleDeleteFolder(folderId)}
                        colSpan={SCHEDULE_COLUMNS}
                      />
                    )}
                    {group.folder && actionError?.id === `folder-${folderId}` && (
                      <TableRow key={`fe-${folderId}`} className="border-danger/20 hover:bg-transparent">
                        <TableCell colSpan={SCHEDULE_COLUMNS} className="px-4 py-1.5">
                          {/* askAgent on: a rename commits on submit and a delete
                              has no inputs, so the folder holds no draft. */}
                          <ErrorNotice variant="inline" message={actionError.msg} askAgent testId="schedule-folder-error" />
                        </TableCell>
                      </TableRow>
                    )}
                    {!group.folder && hasFolders && group.jobs.length > 0 && (
                      <TableRow key="ungrouped-header" className="bg-bg-elevated/30 hover:bg-transparent">
                        <TableCell colSpan={SCHEDULE_COLUMNS} className="px-2.5 py-1.5 text-[12px] text-muted font-medium">
                          {i18nT('pages.schedulePage.cronFolders.ungrouped')}
                        </TableCell>
                      </TableRow>
                    )}
                    {!isCollapsed && group.jobs.map(j => (
              <Fragment key={j.id}>
              <TableRow key={j.id} className={`group/jobrow cursor-pointer ${selected?.id === j.id ? 'bg-accent-subtle' : ''} ${selectedIds.has(j.id) ? 'bg-accent-subtle/60' : ''} ${selected?.id === j.id || selectedIds.has(j.id) ? '[&_button.border-border]:[--border:var(--border-strong)]' : ''} ${deletingIds.has(j.id) ? 'opacity-60' : ''}`} aria-busy={deletingIds.has(j.id) || undefined} {...guidePick(j.name)} onClick={() => openDetail(j)}>
                <TableCell className="px-2 text-center" onClick={e => e.stopPropagation()}>
                  <input
                    type="checkbox"
                    aria-label={i18nT('pages.schedulePage.select', { name: j.name })}
                    // What a guide's "tick the job" step outlines: pressing the row opens it instead.
                    {...guidePickControl('one_job_checked')}
                    className="accent-accent cursor-pointer align-middle"
                    checked={selectedIds.has(j.id)}
                    onChange={() => toggleOne(j.id)}
                  />
                </TableCell>
                {/* The hover text carries what the row no longer spells out:
                    who runs the job (agent and model, the Bot, or script /
                    command) and its owning session. "No owning session" stays
                    explicit, because it is the fact that explains why a job is
                    invisible to cron_list in chat. */}
                <TableCell className="truncate text-text-strong" title={[
                  j.name,
                  j.script ? i18nT('pages.schedulePage.script_python') : j.command ? i18nT('pages.schedulePage.command_shell')
                    : `${j.member_id ? crewmateLabel(j.member_id, roster) : agentOrDefaultLabel(j.agent, defaultAgent)}${j.model ? ` · ${j.model}` : ''}`,
                  j.session_key ? i18nT('pages.schedulePage.owning_session_tooltip', { key: j.session_key }) : i18nT('pages.schedulePage.no_owning_session'),
                ].join('\n')}>
                  <span className="flex items-center gap-1.5 min-w-0">
                    <span className="block truncate min-w-0">{j.name}</span>
                    {/* A pending secret request otherwise lives only inside the
                        detail dialog (the chat card is best-effort), so the row
                        carries the signal that something awaits approval. */}
                    {j.secret_env_pending && Object.keys(j.secret_env_pending).length > 0 && (
                      <Badge variant="warn" title={i18nT('pages.schedulePage.secrets_pending_badge')}>
                        <KeyRound size={11} className="lucide-inline" aria-hidden="true" />
                        <span className="sr-only">{i18nT('pages.schedulePage.secrets_pending_badge')}</span>
                      </Badge>
                    )}
                  </span>
                  {j.mcp_missing?.length ? <Badge variant="warn" className="max-w-full text-[11px]" data-testid="cron-mcp-missing"><span className="truncate min-w-0">{i18nT('pages.schedulePage.mcp_missing', { names: j.mcp_missing.map(m => m.server).join(', ') })}</span><InfoTip text={j.mcp_missing.map(m => `${m.server}: ${mcpReason(m)}`).join('; ')} /></Badge> : null}
                </TableCell>
                {/* The compact label in the cell, the verbose one in the
                    tooltip. `schedule` is cron_descriptor prose -- 53 chars for
                    `0 0 30 2 *` -- so at any width this column can afford, it
                    renders as "At 12:00 AM ...", which is the SAME string for
                    every midnight job: the part identifying the schedule is
                    exactly the part that gets clipped.

                    Derived HERE from the already-shipped `cron_expr` and
                    `every_secs` rather than minted server-side, so the words
                    translate with the dashboard through the catalog and `Intl`
                    instead of pinning English into the API. The repeat leads
                    (`Every hour`, `Mon-Fri · 9:00 AM`): a list is scanned for
                    how often each job runs. A one-shot keeps the backend string.

                    No `<code>`: the short form is prose, and monospace is the
                    WIDEST rendering available for the least code-like value on
                    the page -- it was spending the column's pixels to fit fewer
                    characters. `fmtCron`'s raw-expression fallback stays legible
                    without it. */}
                <TableCell className="truncate" title={j.schedule}>{fmtListSchedule(j)}{jobZoneCaption(j, renderTz) && <span className="block truncate text-[11px] text-muted">{jobZoneCaption(j, renderTz)}</span>}{j.strict_schedule && <span className="flex items-center gap-1 text-[11px] text-muted" title={i18nT('pages.schedulePage.enable_strict_schedule_no_jitter')} data-testid="schedule-strict-badge"><Clock size={11} className="shrink-0" aria-hidden="true" />{i18nT('pages.schedulePage.strict_badge')}</span>}</TableCell>
                {/* A script or command is the one kind the row marks: its file or
                    shell line in code, after the kind's icon. An agent job is
                    the default, and a Bot's job sits under its Bot's header. */}
                <TableCell>{j.script || j.command
                  ? <span className="flex items-center gap-1.5 min-w-0" title={j.script ? i18nT('pages.schedulePage.script_python') : i18nT('pages.schedulePage.command_shell')}>
                      {j.script
                        ? <FileCode2 size={14} className="shrink-0 text-accent" aria-label={i18nT('pages.schedulePage.script_python')} />
                        : <SquareTerminal size={14} className="shrink-0 text-warn-text" aria-label={i18nT('pages.schedulePage.command_shell')} />}
                      <code className="truncate min-w-0 text-[12px] text-muted">{j.script || j.command}</code>
                    </span>
                  : <CollapsibleMessage message={j.safeMessage} />}</TableCell>
                <JobWhenCell job={j} pillInRow={isMobile} onOpenLog={() => openDetail(j, 'logs')}>{!isMobile && <PausedOneShotNote job={j} />}{!isMobile && !(j.script || j.command) && <ScheduleHostSignInHeld job={j} onChanged={load} />}</JobWhenCell>
                {/* Run (Cancel while it runs, Resume once it paused itself after failing, unless it is a one-shot) plus the overflow menu, which holds Delete.
                    Anything wider than this is what pushed the column off
                    screen; see CronRowActions.
                    Pinned like the header cell above, on an OPAQUE `bg-card`.
                    The row's hover/selected tints live on the <tr>, which the
                    opaque base would hide, so the overlay div re-applies the
                    SAME tokens above the base and below the controls (`-z-10`
                    inside the stacking context every sticky cell creates):
                    `--accent-subtle` is translucent, so composited over
                    `bg-card` it matches the rest of the row exactly. A selected
                    row also re-points `--border` so the buttons keep an edge on
                    that tint (the hovered-row rule in focus-and-state-cues.css). */}
                <TableCell className="sticky right-0 whitespace-nowrap bg-card" onClick={e => e.stopPropagation()}>
                  <div aria-hidden className={`absolute inset-0 -z-10 transition-colors group-hover/jobrow:bg-bg-hover ${selected?.id === j.id ? 'bg-accent-subtle' : ''} ${selectedIds.has(j.id) ? 'bg-accent-subtle/60' : ''}`} />
                  {jobsTableEdges.right && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
                  {/* Right-aligned: Run and Cancel differ in width, so a
                      left-aligned pair puts each row's ⋯ at a different x.
                      Pinned to the right edge, every ⋯ lines up with the
                      others and with the folder header's ⋯ above them. */}
                  <RoutineStart job={j}>{startHeld => <div role="presentation" className="flex items-center justify-end gap-1.5" onKeyDown={e => { if (e.repeat && e.key === 'Enter') e.preventDefault() }}>
                    {j.is_running
                      ? <span title={runWaitingUntil(j) !== null ? i18nT('pages.schedulePage.cancel_waiting_run') : i18nT('pages.schedulePage.cancel_running_execution')}><Btn danger onClick={e => { if (!repeated(e) && !cancelling.has(j.id)) cancelRun(j.id) }} aria-disabled={cancelling.has(j.id) || undefined} aria-busy={cancelling.has(j.id) || undefined} className="relative aria-disabled:cursor-progress">{cancelling.has(j.id) && <Loader2 aria-hidden className="absolute inset-0 m-auto lucide-inline motion-safe:animate-spin" />}<span className={cancelling.has(j.id) ? 'opacity-0' : undefined}>{i18nT('pages.schedulePage.cancel')}</span></Btn></span>
                      : isAutoPaused(j) && !isPausedOneShot(j) ? <span><Btn onClick={e => { if (!repeated(e)) void toggleEnabled(j.id, true) }} disabled={startHeld} data-testid="schedule-row-resume">{i18nT('pages.schedulePage.resume')}</Btn></span>
                      : <span title={j.enabled || isPausedOneShot(j) ? i18nT('pages.schedulePage.run_now_2') : i18nT('pages.schedulePage.resume_to_run')}><Btn onClick={e => { if (!repeated(e) && !running.has(j.id)) runNow(j.id) }} disabled={startHeld || (!j.enabled && !isPausedOneShot(j))} aria-disabled={running.has(j.id) || undefined} aria-busy={running.has(j.id) || undefined} className="relative aria-disabled:cursor-progress" {...uiLocation('schedule.row-run')}>{running.has(j.id) && <Loader2 aria-hidden className="absolute inset-0 m-auto lucide-inline motion-safe:animate-spin" />}<span className={running.has(j.id) ? 'opacity-0' : undefined}>{i18nT('pages.schedulePage.run')}</span></Btn></span>}
                    <CronRowActions
                      job={j}
                      startHeld={startHeld}
                      folders={cronFolders}
                      running={running.has(j.id)}
                      cancelling={cancelling.has(j.id)}
                      onRun={() => runNow(j.id)}
                      onCancelRun={() => cancelRun(j.id)}
                      onOpenInChat={() => openInChat(j.id)}
                      onToggleEnabled={() => void toggleEnabled(j.id, !j.enabled)}
                      onToggleStrict={async () => { try { await api.updateCron(j.id, { strict_schedule: !j.strict_schedule }); load() } catch (e: unknown) { setActionError({ id: j.id, msg: e instanceof Error ? e.message : i18nT('pages.schedulePage.failed') }) } }}
                      onMove={fid => handleMoveJob(j.id, fid)}
                      onNewFolder={handleNewFolder}
                      deleting={deletingIds.has(j.id)}
                      onDelete={opener => void askDelete(j, opener)}
                    />
                  </div>}</RoutineStart>
                </TableCell>
              </TableRow>
              {isMobile && <ScheduleHostSignInHeld job={j} onChanged={load} colSpan={SCHEDULE_COLUMNS} pill={jobStatePill(j) && <>{jobStatePill(j)}<PausedOneShotNote job={j} /></>} />}
              {/* Own full-width row, sticky and wrapping at the scroller's width (100cqw of the @container above). askAgent: job is persisted. */}
              {actionError?.id === j.id && (
                <TableRow>
                  <TableCell colSpan={SCHEDULE_COLUMNS}>
                    <div className="sticky left-4 inline-flex max-w-[calc(100cqw-2rem)] whitespace-normal" data-testid="schedule-job-action-error-pin">
                      <ErrorNotice variant="inline" message={actionError.msg} askAgent testId="schedule-job-action-error" />
                    </div>
                  </TableCell>
                </TableRow>
              )}</Fragment>
                    ))}</Fragment>
                  )
                })
              }} />}</TableBody></Table>
            {/* Seam cue for the pinned Actions column, same measured treatment
                as the strips that already ship it (SessionRefStrip, FollowUpBar,
                SidePanelLayout): a gradient says columns continue beneath the
                pinned cell, because the opaque base otherwise hard-clips its
                neighbour mid-word with no sign the table scrolls. Anchored to
                the non-scrolling wrapper (a child of the scroller would travel
                with the content) at the pinned column's left edge, and painted
                ONLY while the scroller actually hides columns — a full-width
                table shows nothing. `from-card` blends the clipped content into
                the pinned cell's own surface. */}
            {jobsTableEdges.right && (
              <div aria-hidden="true" data-testid="jobs-table-cue-right" className="pointer-events-none absolute right-[148px] top-0 bottom-0 w-6 bg-gradient-to-l from-card to-transparent" />
            )}
            </div>
            </Card>
            <ScheduleBackgroundSessions />
            </>)}
          </>)}
        </div>
      </div>

      <Dialog open={detailDialogOpen} onOpenChange={next => { if (!next) leaveDetailRef.current?.() }}>
        {detailDialogOpen && (
          <JobDetailDialog
            key={creating ? (prefill ? `preset#${prefillNonce}` : 'new') : selected?.id}
            job={creating ? undefined : selected || undefined}
            initialTab={creating ? 'details' : detailInitialTab}
            prefill={creating ? prefill || undefined : undefined}
            prefillWrites={creating && !!prefill && prefillWrites}
            agents={agents}
            defaultAgent={defaultAgent}
            rosterFailure={rosterFailure}
            roster={roster}
            onClose={closeDetail}
            leaveRef={leaveDetailRef}
            onChanged={load}
            onDirtyChange={setDraftDirty}
            onLateFailure={f => setLateFailures(prev => [...prev, { ...f, id: ++lateFailureSeq.current }])}
            denyOffer={creating ? null : denyOffer}
            onDismissDenyOffer={() => setDenyOffer(null)}
          />
        )}
      </Dialog>

      <Dialog
        open={!!folderModal}
        onOpenChange={next => { if (!next && !folderCreating) setFolderModal(prev => { prev?.resolve?.(undefined); return null }) }}
      >
        <DialogContent maxWidth={360}>
          <DialogHeader>
            <DialogTitle>{i18nT('pages.schedulePage.cronFolders.new_folder')}</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <Input
              autoFocus
              aria-label={i18nT('pages.schedulePage.cronFolders.new_folder_name')}
              value={folderModalName}
              onChange={e => setFolderModalName(e.target.value)}
              {...folderNameIme.bindComposition()}
              onKeyDown={e => {
                if (e.key !== 'Enter') return
                // Rule 1: single-line input; emptiness stays outside the guard.
                if (folderNameIme.isComposing(e)) return
                if (folderModalName.trim()) handleFolderModalSubmit()
              }}
              placeholder={i18nT('pages.schedulePage.cronFolders.new_folder_name')}
              className="w-full"
            />
            {/* No hand-off: folderModalName input is unsaved */}
            <ErrorNotice className="mt-3" message={folderModalError} testId="schedule-folder-create-error" />
          </DialogBody>
          <DialogFooter>
            <Btn onClick={() => { setFolderModal(prev => { prev?.resolve?.(undefined); return null }) }} disabled={folderCreating}>{i18nT('pages.schedulePage.cancel')}</Btn>
            <SendBtn onClick={handleFolderModalSubmit} disabled={!folderModalName.trim() || folderCreating}>
              {folderCreating ? i18nT('pages.schedulePage.cronFolders.creating') : i18nT('pages.schedulePage.cronFolders.create')}
            </SendBtn>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ScheduleTemplateGallery
        open={galleryOpen}
        onClose={() => setGalleryOpen(false)}
        onPick={p => { setGalleryOpen(false); openPreset(p) }}
      />

      <Dialog open={batchConfirm} onOpenChange={next => { if (!next && !batchDeleting) closeBatchConfirm() }}>
        <DialogContent maxWidth={460} onCloseAutoFocus={batchMenuLayer.onDialogCloseAutoFocus}>
          <DialogHeader>
            <Trash2 size={16} className="text-danger shrink-0" aria-hidden="true" />
            <DialogTitle>
              {i18nT('pages.schedulePage.delete_n_scheduled_jobs_title', { count: selectedIds.size })}
            </DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription className="mb-3">{i18nT('pages.schedulePage.bulk_delete_removes_jobs_and_history', { count: selectedIds.size })}</DialogDescription>
            <div className="max-h-[168px] overflow-y-auto rounded-md border border-border bg-bg divide-y divide-border/60 mb-4">
              {selectedJobs.map(jb => (
                <div key={jb.id} className="flex items-center gap-2 px-3 py-1.5 text-[13px]">
                  <code className="text-muted shrink-0">{jb.id}</code>
                  <span className="truncate text-text">{jb.name}</span>
                </div>
              ))}
            </div>
            <label htmlFor="batch-delete-confirm" className="block text-[13px] text-muted mb-1.5">
              {/* `delete` is a LITERAL safety token compared verbatim against the
                  input (see `confirmArmed`), not display copy. Translating it
                  makes the confirm button impossible to arm in that language —
                  a zh-CN user typed the displayed 删除 and bulk delete stayed
                  disabled. Keep it untranslated.

                  The sentence is ONE key with a `<token/>` slot, so each
                  language places the token where its word order needs it
                  (ja/ko put the verb after it). It is not the `type` key used
                  by the table header above: English "Type" is both a noun (the
                  column) and an imperative verb (this instruction), and sharing
                  one key made es/pt render the NOUN here. */}
              <Trans
                i18nKey="pages.schedulePage.type_token_to_confirm"
                components={{ token: <code className="text-text font-semibold">{BULK_DELETE_TOKEN}</code> }}
              />
            </label>
            <input
              id="batch-delete-confirm"
              autoFocus
              value={confirmText}
              onChange={e => setConfirmText(e.target.value)}
              {...batchConfirmIme.bindEnter({
                onEnter: () => { if (confirmArmed && !batchDeleting) runBatchDelete() },
              })}
              placeholder={BULK_DELETE_TOKEN}
              className="w-full px-3 py-2 rounded-md bg-bg border border-border text-sm text-text outline-hidden focus-visible:border-accent"
            />
            {/* askAgent on: the only input here is the typed confirm token,
                which is a safety gesture, not a draft worth protecting — the
                jobs it guards are already persisted. */}
            <ErrorNotice className="mt-2" message={batchError} askAgent testId="schedule-batch-delete-error" />
          </DialogBody>
          <DialogFooter>
            <Btn onClick={closeBatchConfirm} disabled={batchDeleting}>{i18nT('pages.schedulePage.cancel')}</Btn>
            <Btn danger disabled={batchDeleting || !confirmArmed} onClick={runBatchDelete}>
              {batchDeleting ? i18nT('pages.schedulePage.deleting') : i18nT('pages.schedulePage.delete_2', { n: selectedIds.size })}
            </Btn>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <BatchRunConfirmDialog ids={runConfirmIds} skipped={runSkipped} busy={batchBusy} onClose={closeRunConfirm} onCloseAutoFocus={batchMenuLayer.onDialogCloseAutoFocus} onConfirm={ids => void applyBatch('run', ids)} />
      {confirmDialog}
    </div>
  )
}

/**
 * Collapsed-by-default source view for a script cron's callable.
 *
 * Collapsed so the detail dialog does not grow taller for every job, and the
 * source is fetched lazily on first expand (React Query holds `enabled: false`
 * until then), so opening the dialog costs no extra request. The backend
 * derives the file path from the job's own stored `script` field — the job id
 * is the only input this component sends.
 */
function ScriptSourcePanel({ jobId }: { jobId: string }) {
  const [open, setOpen] = useState(false)
  const { data, isPending, isError, error } = useQuery({
    queryKey: ['cronScript', jobId],
    queryFn: async () => (await api.cronScript(jobId)) as CronScriptSource,
    enabled: open,
    // The file on disk can change between expands (scripts are agent-editable),
    // and the app-wide default is staleTime: Infinity — opt this query out so
    // re-expanding always refetches the current source.
    staleTime: 0,
  })
  const download = useCallback(() => {
    if (!data) return
    const blob = new Blob([data.source], { type: 'text/x-python' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = data.file || 'script.py'
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  }, [data])
  return (
    <div className="flex flex-col gap-1.5">
      <Clickable
        className="flex items-center gap-1 w-fit text-[12px] text-muted font-medium hover:text-text cursor-pointer"
        onClick={() => setOpen(o => !o)}
        aria-expanded={open}
      >
        <ChevronRight size={14} className={`lucide-inline transition-transform ${open ? 'rotate-90' : ''}`} aria-hidden="true" />
        {i18nT('pages.schedulePage.script_source')}
      </Clickable>
      {open && isPending && <Skeleton className="h-16 rounded-xl" />}
      {open && isError && (
        <>
          {/* No hand-off: rendered inside the job dialog next to JobForm's unsaved edits */}
          <ErrorNotice
            message={error instanceof Error && error.message ? error.message : i18nT('pages.schedulePage.script_source_failed')}
            testId="schedule-script-source-error"
          />
        </>
      )}
      {open && data && (
        <>
          <CodeBlock
            code={data.source}
            lang="python"
            complete
            headerActions={
              <Btn
                className="p-1 border-0 rounded text-muted hover:text-text hover:bg-bg-hover"
                onClick={download}
                title={i18nT('pages.schedulePage.script_source_download')}
                aria-label={i18nT('pages.schedulePage.script_source_download')}
              >
                <Download size={13} className="lucide-inline" aria-hidden="true" />
              </Btn>
            }
          />
          {data.truncated && (
            <div className="text-[12px] text-muted">{i18nT('pages.schedulePage.script_source_truncated')}</div>
          )}
        </>
      )}
    </div>
  )
}

/** Shape of GET /api/crons/{id}/script. */
type CronScriptSource = {
  source: string
  file: string
  function: string
  truncated: boolean
  /**
   * Server verdict that the displayed source IS the raw body (not truncated,
   * decoded losslessly, nothing masked by redaction). Only a reviewable body
   * is approvable — the server re-derives this on approve, so this flag is a
   * UX gate, not the enforcement.
   */
  reviewable: boolean
  /** Digest of the raw source bytes; an approval must echo it back. */
  sha256: string
}

/**
 * Vault-secret grants for a script/command job — the operator half of the
 * agent-first flow. Renders the agent's pending request as an approve/deny
 * banner (approval re-verifies the request's code pin server-side), the
 * active grant, and a small direct-grant editor. Env-var names and vault
 * secret NAMES only; values never reach this page.
 */
export function JobSecretsPanel({ job, onSaved }: { job: CronJob; onSaved: () => void }) {
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const pending = job.secret_env_pending ?? null
  const active = job.secret_env ?? {}
  // The script the approval would bless, loaded INSIDE the banner and keyed
  // to the pending request's revision: an agent can rewrite the script and
  // re-issue the request while this page is open, and the job refresh that
  // swaps the banner to the new request must swap the source with it — a
  // source view cached by job id alone would keep showing the old code under
  // the new request's approve button. Approval stays disabled until this
  // exact revision's source has rendered, and the approve call echoes its
  // digest so the server refuses to promote code the operator did not see.
  const source = useQuery({
    queryKey: ['cronScript', job.id, 'pending', job.secret_env_pending_ts ?? 0],
    queryFn: async () => (await api.cronScript(job.id)) as CronScriptSource,
    enabled: pending !== null,
    staleTime: 0,
  })
  const reviewed = source.data && source.data.reviewable ? source.data : null
  const grant = useMutation({
    mutationFn: (body: Parameters<typeof api.cronSecretsGrant>[1]) =>
      api.cronSecretsGrant(job.id, body),
    onMutate: () => setError(null),
    onSuccess: () => onSaved(),
    onError: (e: unknown) =>
      setError(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed')),
  })
  const busy = grant.isPending
  const act = (body: Parameters<typeof api.cronSecretsGrant>[1]) => grant.mutate(body)
  // Revoking is one click with an expensive recovery (the agent must
  // re-request, the operator must re-review and re-approve), so it takes the
  // same arm-then-confirm gesture the page's Delete already uses.
  const revoke = useArmedDelete(async () => {
    setError(null)
    try {
      await api.cronSecretsGrant(job.id, { secret_env: {} })
      onSaved()
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed'))
    }
  })
  const revokeArmed = revoke.armedId === job.id
  // Both lists read "ENV ← vault name"; the arrow alone carries the direction
  // (and is hidden from assistive tech), so the caption states it in words.
  const directionCaption = (
    <div className="text-[11px] text-muted">{i18nT('pages.schedulePage.secrets_direction_caption')}</div>
  )
  return (
    <div className="flex flex-col gap-1.5">
      {pending && (
        <div className="flex flex-col gap-2 px-3 py-2.5 rounded-lg bg-warn-subtle text-warn-text" role="note">
          <div className="flex items-center gap-1.5 text-[13px] font-semibold">
            <KeyRound size={14} className="lucide-inline shrink-0" aria-hidden="true" />
            {i18nT('pages.schedulePage.secrets_pending_title')}
          </div>
          {directionCaption}
          <ul className="flex flex-col gap-0.5 text-[12.5px] font-mono">
            {Object.entries(pending).map(([env, name]) => (
              <li key={env} className="min-w-0 break-all">{env} ← {name}</li>
            ))}
          </ul>
          <div className="text-[12px] opacity-90">{i18nT('pages.schedulePage.secrets_pending_help')}</div>
          <div className="text-[12px] font-medium">{i18nT('pages.schedulePage.secrets_pending_source')}</div>
          {source.isPending && (
            <>
              <Skeleton className="h-16 rounded-xl" />
              <div className="text-[12px] opacity-90">{i18nT('pages.schedulePage.secrets_pending_source_loading')}</div>
            </>
          )}
          {source.isError && (
            <ErrorNotice message={i18nT('pages.schedulePage.secrets_pending_source_failed')} askAgent />
          )}
          {/* Truncated / unreviewable are verdicts on a fetch that SUCCEEDED —
              the source arrived, it just cannot be approved as shown. That is
              status, not an error, so it reads as part of this warn note
              rather than dressed as a failure. */}
          {source.data && source.data.truncated && (
            <div className="text-[12px] font-medium" data-testid="schedule-secrets-source-truncated">{i18nT('pages.schedulePage.secrets_pending_source_truncated')}</div>
          )}
          {source.data && !source.data.truncated && !source.data.reviewable && (
            <div className="text-[12px] font-medium" data-testid="schedule-secrets-source-unreviewable">{i18nT('pages.schedulePage.secrets_pending_source_unreviewable')}</div>
          )}
          {source.data && <CodeBlock code={source.data.source} lang="python" complete />}
          <div className="flex gap-2">
            <SendBtn
              disabled={busy || !reviewed}
              {...uiLocation('schedule.secret-approve')}
              onClick={() =>
                reviewed &&
                act({
                  approve_pending: true,
                  // Restate what THIS banner displayed: the backend refuses
                  // (409 stale_request) if the pending request was replaced
                  // after render, so an unseen request can never be approved.
                  expected_secret_env: pending,
                  expected_ts: job.secret_env_pending_ts ?? undefined,
                  // ...and the digest of the source rendered above (409
                  // stale_source if the file no longer matches it).
                  expected_source_sha256: reviewed.sha256,
                })
              }
            >
              {i18nT('pages.schedulePage.secrets_approve')}
            </SendBtn>
            {/* The stock Btn is transparent, so on the warn tint it has no edge until hovered. */}
            <Btn
              danger
              disabled={busy}
              className="border-border-strong bg-bg-elevated"
              onClick={() =>
                act({
                  deny_pending: true,
                  expected_secret_env: pending,
                  // The timestamp distinguishes a REISSUED request with an
                  // identical mapping from the one this banner displayed —
                  // a stale denial must not delete the reissue.
                  expected_ts: job.secret_env_pending_ts ?? undefined,
                })
              }
            >
              {i18nT('pages.schedulePage.secrets_deny')}
            </Btn>
          </div>
        </div>
      )}
      <Clickable
        className="flex items-center gap-1 w-fit text-[12px] text-muted font-medium hover:text-text cursor-pointer"
        onClick={() => setOpen(o => !o)}
        aria-expanded={open}
      >
        <ChevronRight size={14} className={`lucide-inline transition-transform ${open ? 'rotate-90' : ''}`} aria-hidden="true" />
        {i18nT('pages.schedulePage.secrets_section')}
        {Object.keys(active).length > 0 && <Badge variant="ok">{Object.keys(active).length}</Badge>}
      </Clickable>
      {open && (
        <div className="flex flex-col gap-2">
          {Object.keys(active).length === 0 && (
            <div className="text-[12.5px] text-muted">
              {i18nT('pages.schedulePage.secrets_none')}{' '}
              {/* Grants are minted only by an agent-side request, so the empty
                  state has to say where the first grant comes from. */}
              {i18nT('pages.schedulePage.secrets_none_hint')}
            </div>
          )}
          {Object.keys(active).length > 0 && directionCaption}
          {Object.entries(active).map(([env, name]) => (
            <div key={env} className="flex items-start gap-2 text-[12.5px] min-w-0">
              <code className="font-mono text-text min-w-0 break-all">{env}</code>
              <span className="text-muted shrink-0" aria-hidden="true">←</span>
              <code className="font-mono text-muted min-w-0 break-all">{name}</code>
            </div>
          ))}
          <div className="text-[12px] text-muted">{i18nT('pages.schedulePage.secrets_active_help')}</div>
          {Object.keys(active).length > 0 && (
            <Btn
              danger
              disabled={busy}
              aria-disabled={revoke.isDeleting(job.id) || undefined}
              aria-busy={revoke.isDeleting(job.id) || undefined}
              className="w-fit relative aria-disabled:cursor-progress"
              title={revokeArmed ? i18nT('pages.schedulePage.click_again_to_confirm') : undefined}
              onClick={() => { if (revokeArmed) void revoke.confirm(job.id); else revoke.arm(job.id) }}
            >
              {revoke.isDeleting(job.id) && <Loader2 aria-hidden className="absolute inset-0 m-auto lucide-inline motion-safe:animate-spin" />}
              <span className={revoke.isDeleting(job.id) ? 'opacity-0' : undefined}>
                {revokeArmed
                  ? i18nT('pages.schedulePage.secrets_revoke_all_confirm')
                  : i18nT('pages.schedulePage.secrets_revoke_all')}
              </span>
            </Btn>
          )}
        </div>
      )}
      <ErrorNotice message={error} askAgent />
    </div>
  )
}

/**
 * Job detail / create view, rendered as a shadcn (Radix) dialog.
 *
 * Was a resizable side panel pinned to the right of the job list. The dialog
 * form factor follows the same migration the Crews page already made
 * (`KiroCrewAgentsPage`): one modal surface, focus trap, Escape-to-dismiss and
 * overlay behaviour owned by Radix instead of a hand-rolled backdrop.
 *
 * Two capabilities of the old panel are deliberately gone with it: the drag
 * splitter (a modal has a fixed width) and viewing the form side by side with
 * the list. The job selection they were paired with is NOT gone — the caller
 * keeps `selected` alive across dismissal so the calendar highlight and the
 * Executions filter survive.
 */
/**
 * "This template changed since you saved" hint on a saved job's detail panel.
 *
 * Attribution: `templateUpdate` compares the job's SAVED template snapshot
 * against the template's current prompt, so this fires only when the TEMPLATE
 * moved -- never when the user edited their own copy (see schedulePresets).
 *
 * Dismissible: an un-clearable notice becomes wallpaper. The dismissal is
 * persisted against the value we compared (job id + the current template
 * prompt), so clearing it silences THIS change but the hint returns if the
 * template moves AGAIN -- a later prompt yields a different key. localStorage
 * access is guarded (private mode throws); a storage failure just means the
 * notice is not remembered as dismissed, never a crash.
 */
function TemplateUpdatedNotice({ job }: { job: CronJob }) {
  const update = templateUpdate(job)
  // Key the dismissal on the CANONICAL prompt -- the same locale-stable
  // operand detection uses -- so dismissing then switching language does not
  // resurrect the notice, and a genuine later template change (new canonical
  // prompt -> new key) re-shows it.
  const key = update
    ? `kc-tpl-upd-dismissed:${job.id}:${contentHash(presetCanonicalPrompt(job.source_preset || ''))}`
    : ''
  const [dismissed, setDismissed] = useState(() => {
    if (!key) return false
    try { return localStorage.getItem(key) === '1' } catch { return false }
  })
  if (!update || dismissed) return null
  const dismiss = () => {
    safeSetItem(key, '1')
    setDismissed(true)
  }
  return (
    <div className="flex items-start gap-2 px-3 py-2 rounded-lg bg-accent-subtle text-[12.5px] text-muted" role="note" data-testid="schedule-template-updated-notice">
      <Info size={14} className="shrink-0 mt-0.5" aria-hidden="true" />
      <span className="flex-1">{i18nT('pages.schedulePage.template_updated_notice', { name: update.title })}</span>
      <Btn
        onClick={dismiss}
        aria-label={i18nT('pages.schedulePage.template_updated_dismiss')}
        title={i18nT('pages.schedulePage.template_updated_dismiss_hint')}
        data-testid="schedule-template-updated-dismiss"
        className="shrink-0 -mr-1 -mt-0.5 border-0 px-1 py-0.5 text-muted hover:bg-accent-hover hover:text-text"
      >
        <X size={13} aria-hidden="true" />
      </Btn>
    </div>
  )
}

/** `confirmed`: the server refused the save, so it was not saved. */
type LateSaveFailure = { name: string; message: string; confirmed: boolean; report?: ErrorReport }

export function JobDetailDialog({ job, initialTab = 'details', prefill, prefillWrites, agents, defaultAgent, rosterFailure, roster = [], onClose, leaveRef, onChanged, onDirtyChange, onLateFailure, denyOffer = null, onDismissDenyOffer = () => {} }: {
  job?: CronJob; initialTab?: 'details' | 'logs'; prefill?: CronPrefill; prefillWrites?: boolean; agents: KiroCrewAgent[]; defaultAgent: string; rosterFailure?: { reloading: boolean; onReload: () => void }; roster?: MemberRosterRow[]; onClose: () => void; leaveRef?: MutableRefObject<(() => void) | null>; onChanged: () => void; onDirtyChange: (dirty: boolean) => void; onLateFailure: (f: LateSaveFailure) => void; denyOffer?: string | null; onDismissDenyOffer?: () => void
}) {
  const bot = crewmateForJob(job?.member_id, roster)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [panelError, setPanelError] = useState<string | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [detailTab, setDetailTab] = useState<'details' | 'logs'>(initialTab)
  const submitRef = useRef<(() => void) | null>(null)
  // Closing never cancels a request, so an answer can arrive after this dialog
  // is gone. It still refreshes the list, but only a live dialog closes: a late
  // one must not close the dialog open by then.
  const live = useRef(true)
  useEffect(() => { live.current = true; return () => { live.current = false } }, [])
  const onSaved = () => { onChanged(); if (live.current) onClose() }
  const dirty = useRef(false)
  const tabNow = useRef(detailTab)
  tabNow.current = detailTab
  // After Pause, Run now and the like the dialog closes, but never over typed work or a tab opened since the press.
  const onActed = () => { onChanged(); if (live.current && !dirty.current && tabNow.current === detailTab) onClose() }
  // One press at a time. The next one starts from what the last ones did: the refreshed job comes later, or not at all when its read fails.
  const [acting, setActing] = useState(false)
  const repeated = useRepeatedPress()
  const [did, setDid] = useState<Pick<Partial<CronJob>, 'enabled' | 'is_running'> | null>(null)
  useEffect(() => { setDid(null) }, [job])
  const { enabled, is_running } = { ...job, ...did }
  const act = async (send: () => Promise<{ ok?: boolean } | undefined>, next: typeof did, refused = '') => {
    setActing(true)
    setPanelError(null)
    try {
      if ((await send())?.ok === false && refused) setPanelError(refused)
      else { setDid(prev => ({ ...prev, ...next })); onActed() }
    } catch (e: unknown) { setPanelError(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed')) }
    finally { setActing(false) }
  }
  const [askDiscard, setAskDiscard] = useState<'close' | 'logs' | null>(null)
  // Escape, a press outside, the X and Cancel. During a save the strip above the
  // footer says what closing means, so nothing is asked then.
  const leave = () => { if (dirty.current && !saving) setAskDiscard('close'); else onClose() }
  if (leaveRef) leaveRef.current = leave
  // A live form shows its own error; a closed one hands it to the page.
  const onSubmitError = (message: string, confirmed: boolean, name = '', report?: ErrorReport) => { if (!live.current) onLateFailure({ name, message, confirmed, report }) }

  return (
    <DialogContent maxWidth={720} className="max-h-[86vh]">
      <DialogHeader>
        <DialogTitle className="truncate">{job ? job.name : (prefill?.name || i18nT('pages.schedulePage.new_job'))}</DialogTitle>
      </DialogHeader>
      <DialogBody className="flex flex-col gap-4">
        {job && (
          <div className="flex items-center justify-between">
            <SegmentedControl
              segments={[
                { key: 'details' as const, label: i18nT('pages.schedulePage.details_tab') },
                // Logs unmounts the form, which would drop a save's error mid-flight
                // (and Save is off on Logs, where no form is on screen to report one).
                { key: 'logs' as const, label: i18nT('pages.schedulePage.logs_tab'), disabled: saving },
              ]}
              value={detailTab}
              // Logs takes the form away, and what was typed with it.
              onChange={tab => { if (tab === 'logs' && dirty.current) setAskDiscard('logs'); else setDetailTab(tab) }}
              layoutId="panel-tab"
            />
            {/* The dialog can stay open, with Resume where Pause was. So a double press (`detail` counts its
                clicks) and a held Enter (it clicks on each key repeat) do what their first press does. */}
            <RoutineStart job={job}>{startHeld => <div role="presentation" className="flex gap-2" onClickCapture={e => { if (e.detail > 1) e.stopPropagation() }} onKeyDown={e => { if (e.repeat && e.key === 'Enter') e.preventDefault() }}>
              <Btn {...uiLocation('schedule.pause')} busy={acting} disabled={startHeld && !enabled} onClick={() => act(() => api.toggleCron(job.id, !enabled), { enabled: !enabled }, enabled ? i18nT('hooks.useCronActions.failed_to_pause_job') : i18nT('hooks.useCronActions.failed_to_resume_job'))}>{enabled ? i18nT('pages.schedulePage.pause') : i18nT('pages.schedulePage.resume')}</Btn>
              {is_running
                ? <Btn danger {...uiLocation('schedule.cancel-run')} busy={acting} onClick={e => { if (!repeated(e)) void act(() => api.cancelCron(job.id), { is_running: false }) }}>{i18nT('pages.schedulePage.cancel_run')}</Btn>
                // A Btn too, with SendBtn's look: React then keeps the one button, and its focus, when the two swap.
                : <Btn primary className="btn-sweep border-none rounded-lg px-4 min-h-9 text-sm font-semibold hover:shadow-[0_0_20px_var(--accent-glow)] disabled:after:hidden aria-disabled:after:hidden" {...uiLocation('schedule.run-now')} busy={acting} disabled={startHeld} onClick={e => { if (!repeated(e)) void act(() => api.runCron(job.id), { is_running: true }) }}>{i18nT('pages.schedulePage.run_now')}</Btn>}
            </div>}</RoutineStart>
          </div>
        )}
        {!job && (
          <div className="flex items-center justify-between">
            <Badge variant="ok">{i18nT('pages.schedulePage.new')}</Badge>
          </div>
        )}
        {/* A running run's KAS background jobs, each with its Stop.
            Hand-off on Logs only: Details holds JobForm's unsaved edits. */}
        {job?.is_running && <RunBackgroundJobs source="cron" id={job.id} askAgent={detailTab === 'logs'} />}
        {detailTab === 'logs' && job ? (
          <JobLogsView jobId={job.id} jobName={job.name} canHideIdle={!!job.script} isRunning={job.is_running} runningSince={job.running_since} waitingUntil={runWaitingUntil(job)} cancelError={panelError} onCancel={async () => { setPanelError(null); try { await api.cancelCron(job.id); onSaved() } catch (e: unknown) { setPanelError(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed')) } }} />
        ) : (
          <>
            {job && <TemplateUpdatedNotice job={job} />}
            {job && <ScheduleDenyRules job={job} offerRule={denyOffer} onDismissOffer={onDismissDenyOffer} onSaved={onChanged} />}
            {prefillWrites && (
              <div className="flex items-start gap-2 px-3 py-2 rounded-lg bg-warn-subtle text-[12.5px] text-warn-text" role="note" data-testid="schedule-writes-notice">
                <GitPullRequestArrow size={14} className="shrink-0 mt-0.5" aria-hidden="true" />
                <span>{i18nT('pages.schedulePage.writes_notice')}</span>
              </div>
            )}
            <JobForm job={job} prefill={prefill} agents={agents} defaultAgent={defaultAgent} rosterFailure={rosterFailure} botName={bot && crewDisplayName(bot)} onSaved={onSaved} layout="vertical" externalSubmit submitRef={submitRef} onSavingChange={setSaving} onSubmitError={onSubmitError} onDirtyChange={d => { dirty.current = d; onDirtyChange(d) }} />
            {/* No hand-off: JobForm draft */}
            <ErrorNotice message={panelError} testId="schedule-job-panel-error" />
            {job?.script && <ScriptSourcePanel jobId={job.id} />}
            {job && job.script && <JobSecretsPanel job={job} onSaved={onActed} />}
            {job && <JobRunText job={job} />}
            {job?.last_run_ts && (
              <div className="flex flex-col gap-1.5">
                <div className="text-[12px] text-muted font-medium">{i18nT('pages.schedulePage.last_run')}</div>
                <span className="text-sm text-text">{fmtDateTimeNumeric(job.last_run_ts)}</span>
              </div>
            )}
            {/* The row's owner line truncates; here the full key is readable.
                The ownerless copy stays italic-vs-mono distinguishable, same
                treatment as the table row. The helper sentence renders ONLY in
                the ownerless state: it explains that state's consequence (the
                job is invisible to cron_list in chat) and remedy, and under a
                live key the same sentence would read as a warning about the
                job in front of the reader. aria-describedby ties it to the
                value so a screen reader hears it as a hint, not a second
                label. */}
            {job && (
              <div className="flex flex-col gap-1.5">
                <div className="text-[12px] text-muted font-medium">{i18nT('pages.schedulePage.owning_session')}</div>
                {job.session_key
                  ? <code className="text-[12px] font-mono break-all text-text">{job.session_key}</code>
                  : <>
                      <span className="text-sm italic text-muted" aria-describedby="owning-session-help">{i18nT('pages.schedulePage.no_owning_session')}</span>
                      <span id="owning-session-help" className="text-[12px] text-muted">{i18nT('pages.schedulePage.owning_session_help')}</span>
                    </>}
              </div>
            )}
          </>
        )}
      </DialogBody>
      {/* Between body and footer, so it is always in view and the buttons do not move. */}
      {saving && (
        <div className="shrink-0 border-t border-border bg-warn-subtle px-5 py-2 text-[11.5px] text-warn-text" role="status">
          {job ? i18nT('pages.schedulePage.close_wont_cancel_edit') : i18nT('pages.schedulePage.close_wont_cancel_create')}
        </div>
      )}
      <DialogFooter className="justify-between">
        {job ? (
          <Btn danger disabled={saving} onClick={() => setConfirmDelete(true)} {...uiLocation('schedule.delete')}>
            <span className="flex items-center gap-1.5">
              <Trash2 size={14} aria-hidden="true" />
              {i18nT('pages.schedulePage.delete')}
            </span>
          </Btn>
        ) : <div />}
        <div className="flex items-center gap-2">
          <Btn onClick={leave}>{saving ? i18nT('app.close') : i18nT('pages.schedulePage.cancel')}</Btn>
          <SendBtn onClick={() => submitRef.current?.()} disabled={saving || detailTab === 'logs'}>
            <SaveCreateLabel isEdit={!!job} saving={saving} />
          </SendBtn>
        </div>
      </DialogFooter>
      <DiscardJobDraftDialog open={!!askDiscard} isEdit={!!job} onKeep={() => setAskDiscard(null)} onDiscard={() => { setAskDiscard(null); if (askDiscard === 'logs') setDetailTab('logs'); else onClose() }} />
      {/* Nested confirm. `z-[110]` clears the parent dialog's z-[101] — the same
          stacking the Crews page uses for its create-dialog-over-detail case. */}
      {job && (
        <Dialog open={confirmDelete} onOpenChange={next => { if (!next && !deleting) setConfirmDelete(false) }}>
          <DialogContent maxWidth={360} className="z-[110]">
            <DialogHeader>
              <DialogTitle>{i18nT('pages.schedulePage.delete_named_job', { name: job.name })}</DialogTitle>
            </DialogHeader>
            <DialogBody>
              <DialogDescription>{i18nT('pages.schedulePage.this_will_permanently_remove_the_scheduled_job_t')}</DialogDescription>
              {/* askAgent on: a delete has no inputs of its own, and the JobForm
                  edits beneath this confirm belong to a job the user has just
                  chosen to remove — a draft for a job they are deleting is not
                  one the hand-off needs to protect. */}
              <ErrorNotice className="mt-2" message={deleteError} askAgent testId="schedule-job-delete-error" />
            </DialogBody>
            <DialogFooter>
              <Btn onClick={() => setConfirmDelete(false)} disabled={deleting}>{i18nT('pages.schedulePage.cancel')}</Btn>
              <Btn danger disabled={deleting} {...guideConfirm()} onClick={async () => { try { setDeleteError(null); setDeleting(true); await api.deleteCron(job.id); onSaved() } catch (e: unknown) { setDeleteError(e instanceof Error ? e.message : i18nT('pages.schedulePage.delete_failed')) } finally { setDeleting(false) } }}>{deleting ? i18nT('pages.schedulePage.deleting_2') : i18nT('pages.schedulePage.delete')}</Btn>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </DialogContent>
  )
}
