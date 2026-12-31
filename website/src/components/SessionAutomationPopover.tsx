import { useEffect, useId, useRef, useState } from 'react'
import { offlineProps } from '../utils/offline'
import { usePaneOnline } from '../lib/offlineReading'
import { Activity, ChevronLeft, Goal, Radar, RotateCw, Square, Trash2, X } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, type MonitorWrite } from '../api/client'
import {
  deriveAutomationStatus,
  isBuiltInPullRequestMonitorKind,
  MONITOR_STATUS_KEYS,
  normalizePullRequestMonitorTarget,
  normalizeAutomationRecord,
  STRUCTURED_MONITOR_DEFAULTS,
  STRUCTURED_MONITOR_LIMITS,
  type AutomationRecord,
  type LegacyGoalLoop,
  type StructuredMonitor,
} from '../monitoring/automation'
import { fmtDateTimeNumeric, fmtNumber, fmtUnit, type FormatUnit } from '../i18n/format'
import { Badge, Btn, IconButton, Input, SendBtn } from './ui'
import { uiLocation } from '../uiLocations/uiLocation'
import { useGuidePredicate } from '../guide/guidePredicates'
import AutoNudgePopover, { type AutoNudgeLoop } from './AutoNudgePopover'
import { i18nT } from '../i18n/t'
import MonitorRadar from './MonitorRadar'
import MonitorAlsoWakeList from './MonitorAlsoWakeList'
import ErrorNotice from './ErrorNotice'
import { useQueryIsFetching } from '../hooks/useQueryIsFetching'
import WakeupsList from './wakeups/WakeupsList'
import AddWakeupMenu, { type AddWakeupItem } from './wakeups/AddWakeupMenu'
import { wakeupCountText, wakeupRows } from './wakeups/wakeupRows'
import WakeupsSurface, { SheetHeader } from './wakeups/WakeupsSurface'
import { useChatSchedules, useWakeupActions } from './wakeups/useChatWakeups'
import ReadNotice from './wakeups/ReadNotice'
import { useGuide } from '../guide/GuideContext'

interface Props {
  slotKey: string
  automation: AutomationRecord | null
  open: boolean
  onOpenChange: (open: boolean) => void
  onChange: (automation: AutomationRecord | null) => void
  /** True only after both per-slot REST reads prove creation cannot replace an unseen record. */
  creationReady?: boolean
  /** The cold snapshot failed: the bounded view shows its notice, and the goal view withholds its create form. */
  snapshotFailed?: boolean
  /** The cold snapshot has not yet proven that nothing is armed (first read, or the loop store still loading). */
  absenceUnproven?: boolean
  interrupted?: boolean
  /** Crew/member sessions route ingress through their crew and cannot host direct monitor turns. */
  sessionMode?: string
}

type Draft = {
  target: string
  cadence: string
  runtime: string
  turns: string
  tokens: string
  providerErrors: string
  wakeInstructions: string
}

type EditorState = {
  draft: Draft
  dirty: Partial<Record<keyof Draft, true>>
  sourceId: string | null
}

/** `targetRequest` is the backend's refusal of the link itself, kept apart from
 * `target` (the browser's own check) so a failed submission is announced as a
 * blocking ErrorNotice beside the field rather than as a polite field hint. */
type FormErrors = Partial<Record<keyof Draft | 'request' | 'targetRequest', string>>

type Mutation = ({ captured: AutomationRecord | null; slotKey: string; editorKey: string } & (
  | { action: 'create'; payload: Parameters<typeof api.monitorCreate>[0] }
  | { action: 'update'; id: string; payload: MonitorWrite }
  | { action: 'stop'; id: string }
  | { action: 'clear'; id: string }
  | { action: 'restart'; id: string }
))

/** A backend refusal of the link itself on a create or update is shown under
 * the link field; any other failure is shown at the bottom of the form. */
function monitorRequestError(failure: unknown, action: Mutation['action']): FormErrors {
  const requestFailed = { request: i18nT('components.sessionAutomationPopover.request_failed') }
  if (!(failure instanceof ApiError) || failure.status !== 400) return requestFailed
  let code = ''
  try {
    const body = JSON.parse(failure.body) as unknown
    if (body && typeof body === 'object' && !Array.isArray(body)) {
      const rawCode = (body as Record<string, unknown>).code
      code = typeof rawCode === 'string' ? rawCode : ''
    }
  } catch {
    return requestFailed
  }
  if (code === 'gitlab_host_not_allowed') {
    return { request: i18nT('components.sessionAutomationPopover.gitlab_host_not_allowed') }
  }
  if (code === 'invalid_pull_request_url') {
    const message = i18nT('components.sessionAutomationPopover.invalid_pull_request_url')
    // Only a create or update sends a link; the link field is not shown for
    // the other actions, so their refusal stays at the bottom.
    return action === 'create' || action === 'update' ? { targetRequest: message } : { request: message }
  }
  return requestFailed
}

const defaults = (): Draft => ({
  target: '',
  cadence: String(STRUCTURED_MONITOR_DEFAULTS.cadenceSecs),
  runtime: String(STRUCTURED_MONITOR_DEFAULTS.maxRuntimeSecs),
  turns: String(STRUCTURED_MONITOR_DEFAULTS.maxAgentTurns),
  tokens: String(STRUCTURED_MONITOR_DEFAULTS.maxTokens),
  providerErrors: String(STRUCTURED_MONITOR_DEFAULTS.maxProviderErrors),
  wakeInstructions: '',
})

const DRAFT_FIELDS = Object.keys(defaults()) as (keyof Draft)[]

function monitorDraft(monitor: StructuredMonitor): Draft {
  return {
    target: monitor.target,
    cadence: String(monitor.cadenceSecs),
    runtime: String(monitor.budgets.maxRuntimeSecs),
    turns: String(monitor.budgets.maxAgentTurns),
    tokens: String(monitor.budgets.maxTokens),
    providerErrors: String(monitor.budgets.maxProviderErrors),
    wakeInstructions: monitor.wakeInstructions,
  }
}

/** Rebuild the popover's loop shape from the record the session holds.
 *
 * Every field is named here, so a field the record gains is invisible to the
 * popover until it is named here too -- which is why the judge's three ride along
 * explicitly rather than by spread: the popover draws its judge line from them,
 * and their absence reads to it as a loop armed with no judge at all. */
function legacyWire(loop: LegacyGoalLoop): AutoNudgeLoop {
  return {
    id: loop.id,
    slot_key: loop.slotKey,
    message: loop.message,
    idle_secs: loop.idleSecs,
    max_cycles: loop.maxCycles,
    cycle_count: loop.cycleCount,
    active: loop.active,
    last_fire_ts: loop.lastFireAt,
    next_due_ts: loop.nextDueAt ?? 0,
    // The goal editor words a paused loop by this field; dropping it rendered
    // every inactive loop, a fresh pause included, as a bare stop.
    stopped_reason: loop.stoppedReason,
    // Done is worded by the pair: a finished pull-request watch reads merged or
    // closed without merging, any other finished watch reads as a subject.
    monitor_outcome: loop.monitorOutcome,
    monitor_kind: loop.monitorKind,
    // A held loop reads and acts paused only when this rides along.
    ...(loop.approvalStalled ? { approval_stalled: true } : {}),
    ...(loop.waitingOnPerson ? { waiting_on_person: true } : {}),
    ...(loop.stopSentinelPath !== undefined ? { stop_sentinel_path: loop.stopSentinelPath } : {}),
    ...(loop.judge !== undefined ? { judge: loop.judge } : {}),
    ...(loop.judge_last_verdict !== undefined
      ? { judge_last_verdict: loop.judge_last_verdict }
      : {}),
  }
}

/** A fire landed (`onFired`): arm the due reading on the record the parent
 *  holds NOW, never on a snapshot. The fire route arms a zero-delay timer and
 *  writes no deadline, and its answer is the live loop serialized after an
 *  audit await, so it can already carry the delivery; a parent measured
 *  against it rolled a delivered cycle back to due for a whole interval.
 *  `pressed` is pre-request by construction, so a parent record that fired
 *  since the press leaves nothing to arm. Null too when the parent's record is
 *  not this loop (the closure outlived it) or is no longer running (another
 *  writer paused it; `fire_now` refuses an inactive loop). */
function armedNow(current: AutomationRecord | null, pressed: AutoNudgeLoop, nowTs: number): LegacyGoalLoop | null {
  if (current?.kind !== 'legacy_goal_loop') return null
  if (String(current.id) !== String(pressed.id) || current.slotKey !== pressed.slot_key) return null
  if (!current.active) return null
  if (current.lastFireAt > (pressed.last_fire_ts || 0)) return null
  return { ...current, nextDueAt: nowTs }
}

/** An https URL with a host and no credentials: the only shape the backend lets
 * any monitored kind, built-in or contributed, claim. Anything else is refused
 * here without a request. */
function isHttpsUrl(raw: string): boolean {
  try {
    const url = new URL(raw)
    return url.protocol === 'https:' && !!url.hostname && !url.username && !url.password
  } catch {
    return false
  }
}

function boundedInteger(
  raw: string,
  limits: { minimum: number; maximum: number },
): number | null {
  if (!/^\d+$/.test(raw)) return null
  const value = Number(raw)
  return Number.isSafeInteger(value)
    && value >= limits.minimum
    && value <= limits.maximum
    ? value
    : null
}

const fieldClass = 'space-y-1 min-w-0'
const labelClass = 'block text-[11px] font-medium text-muted'
const errorClass = 'text-[11px] text-danger'
// Fail closed to the operator ceiling shipped by the backend when its live read is unavailable.
const SHIPPED_RUNTIME_CEILING_SECS = 604_800

/* The runtime bound is typed in seconds, and a seven-digit second count says
   nothing about how long the reader is granting. Glossed with the largest
   whole unit that divides the bound exactly, so the gloss never rounds a
   bound the reader is held to; anything else stays in seconds. */
const DURATION_UNITS: ReadonlyArray<[number, FormatUnit]> = [[86_400, 'day'], [3_600, 'hour'], [60, 'minute']]

function describeDuration(secs: number): string {
  for (const [unitSecs, unit] of DURATION_UNITS) {
    if (secs >= unitSecs && secs % unitSecs === 0) {
      return fmtUnit(secs / unitSecs, unit, { unitDisplay: 'long' })
    }
  }
  return fmtUnit(secs, 'second', { unitDisplay: 'long' })
}

/* The command-line tool each of these kinds reads its provider through, and the
   command that signs it in, for a `provider_setup` stop. Same words as the stop
   notification (`_notify_nudge_expired`). Tool and command names, not copy. */
const PROVIDER_SETUP_TOOLS: Readonly<Record<string, { tool: string; command: string }>> = {
  github_pull_request: { tool: 'gh', command: 'gh auth login' },
  gitlab_merge_request: { tool: 'glab', command: 'glab auth login' },
}

function FieldError({ id, message }: { id: string; message?: string }) {
  return message ? <p id={id} role="status" aria-live="polite" className={errorClass}>{message}</p> : null
}

export default function SessionAutomationPopover({
  slotKey,
  automation,
  open,
  onOpenChange,
  onChange,
  creationReady = true,
  snapshotFailed = false,
  absenceUnproven = false,
  interrupted = false,
  sessionMode = '',
}: Props) {
  const paneOnline = usePaneOnline()
  const paneOnlineRef = useRef(paneOnline)
  paneOnlineRef.current = paneOnline
  const monitor = automation?.kind === 'structured_monitor' ? automation : null
  /* WHICH VIEW THIS OPENS ON, and the goal loop is the default. The bounded
     monitor accepts exactly one thing -- a pull request URL, validated against
     four code hosts -- so opening on it put every session that is not about a
     pull request in front of a form it cannot fill, with the surface that
     accepts any objective one unlabelled click away. The monitor is reached by
     asking for it, or by this slot already holding one: an armed record
     outranks the default in either direction, because whichever view is hidden
     is a running automation nothing on screen would report. */
  const [boundedModeSlot, setBoundedModeSlot] = useState<string | null>(
    automation?.kind === 'structured_monitor' ? slotKey : null,
  )
  const editorKey = monitor?.id ?? `new:${slotKey}`
  const incomingEditor = (): EditorState => ({
    draft: monitor ? monitorDraft(monitor) : defaults(),
    dirty: {},
    sourceId: editorKey,
  })
  const [editors, setEditors] = useState<Record<string, EditorState>>(() => ({
    [editorKey]: incomingEditor(),
  }))
  const [errorsByEditor, setErrorsByEditor] = useState<Record<string, FormErrors>>({})
  const editor = editors[editorKey] ?? incomingEditor()
  const errors = errorsByEditor[editorKey] ?? {}
  /* THE WAKE-UP LIST. A chat with a schedule opens on the list of every wake-up it holds;
     one with only a goal loop or a watch opens on that editor, as before. `editor` is a
     row opened from the list, which shows an "All wake-ups" link back. */
  const [wakeupView, setWakeupView] = useState<'list' | 'editor'>('list')
  /** The person pressed "All wake-ups": the list shows even while a guide runs. */
  const [listChosen, setListChosen] = useState(false)
  const [confirmStop, setConfirmStop] = useState(false)
  /* Separate from confirmStop: the two act on different states and one erases.
     A shared flag would let a stop confirmation land on the clear. */
  const [confirmClear, setConfirmClear] = useState(false)
  const id = useId()
  const queryClient = useQueryClient()
  const snapshotFetching = useQueryIsFetching(['session-automation', slotKey])
  const automationRef = useRef(automation)
  automationRef.current = automation
  const slotKeyRef = useRef(slotKey)
  slotKeyRef.current = slotKey
  const sessionModeUnsupported = sessionMode === 'crew' || sessionMode === 'member'
  const legacyView = automation?.kind === 'legacy_goal_loop'
    || (!monitor && boundedModeSlot !== slotKey)
  /* THE RUNTIME INPUT'S REAL CEILING. `contract.json` carries the ABSOLUTE
     maximum any install may configure (30 days), while the create/update
     handlers enforce the LIVE operator ceiling. The form validates against
     the smaller value after the per-slot read lands. Until then, or if the
     read fails, it uses the shipped operator ceiling rather than accepting a
     value a default server will reject after submit. */
  const liveCeiling = useQuery({
    queryKey: ['monitor-runtime-ceiling', slotKey],
    enabled: open && !legacyView,
    queryFn: () => api.monitorForSlot(slotKey),
    select: response => response.max_runtime_ceiling_secs,
    staleTime: 60_000,
    retry: false,
  })
  const ceiling = liveCeiling.isError ? undefined : liveCeiling.data
  const runtimeLimits = {
    minimum: STRUCTURED_MONITOR_LIMITS.maxRuntimeSecs.minimum,
    maximum: typeof ceiling === 'number' && Number.isSafeInteger(ceiling) && ceiling >= 1
      ? Math.min(STRUCTURED_MONITOR_LIMITS.maxRuntimeSecs.maximum, ceiling)
      : SHIPPED_RUNTIME_CEILING_SECS,
  }
  /* Both read-failure notices sit behind the request error: a failed save is
     what the reader must act on first, and stacking a read alert under it puts
     two unrelated errors in front of them at once. A refused link counts only
     while its field is shown: a monitor that stops keeps its id, so the editor
     keeps the refusal, but the terminal view has no field to show or clear it. */
  const targetRequestShown = !!errors.targetRequest && !monitor?.terminal
  const requestFailed = !!errors.request || targetRequestShown
  const ceilingFailed = !requestFailed && liveCeiling.isError
  const snapshotNoticeDue = !requestFailed && snapshotFailed

  useEffect(() => {
    if (!open) return
    /* Each open re-derives the view from the RECORD, so nothing is left
       selected from a previous open. `else if` was wrong here: a slot with no
       automation kept whatever the reader last switched to, so pressing the
       bounded offer and closing made the next open of an unarmed slot show the
       pull-request form -- the exact default this change exists to remove,
       reachable again through the popover's own history. The unsaved bounded
       draft is not lost by this; it stays keyed on the editor and is there
       again the moment the offer is pressed. */
    setBoundedModeSlot(automation?.kind === 'structured_monitor' ? slotKey : null)
    setWakeupView('list')
    setListChosen(false)
    setConfirmStop(false)
    setConfirmClear(false)
  }, [open, automation?.id, automation?.kind, slotKey])

  /* A primed confirmation belongs to the record the reader was LOOKING at. This
     popover re-renders from websocket state without closing, so another client
     can swap that record underneath it -- edit and restart the same monitor,
     then a spent budget stops it again -- and the primed press would act on a
     record the confirmation never described. The open-edge reset above cannot
     see that: the popover never closed. Keyed on the state the two confirms
     each depend on, so either one is dropped the moment its premise moves. */
  useEffect(() => {
    setConfirmStop(false)
    setConfirmClear(false)
  }, [monitor?.id, monitor?.active, monitor?.terminal?.outcome, monitor?.target])

  useEffect(() => {
    if (!open) return
    const incoming = monitor ? monitorDraft(monitor) : defaults()
    setEditors(current => {
      const currentEditor = current[editorKey]
      if (!currentEditor || currentEditor.sourceId !== editorKey) {
        return {
          ...current,
          [editorKey]: { draft: incoming, dirty: {}, sourceId: editorKey },
        }
      }
      const draft = { ...currentEditor.draft }
      for (const field of DRAFT_FIELDS) {
        if (!currentEditor.dirty[field]) draft[field] = incoming[field]
      }
      return { ...current, [editorKey]: { ...currentEditor, draft } }
    })
  }, [editorKey, monitor, open])

  const mutation = useMutation({
    mutationFn: (request: Mutation) => {
      // Every monitor write goes through here; one left open as the pane went
      // offline is refused before its request, and its dialog stays as it is.
      if (!paneOnlineRef.current) return Promise.reject(new Error(i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.set_goals') })))
      if (request.action === 'create') return api.monitorCreate(request.payload)
      if (request.action === 'update') return api.monitorUpdate(request.id, request.payload)
      if (request.action === 'stop') return api.monitorStop(request.id)
      if (request.action === 'clear') return api.monitorClear(request.id)
      return api.monitorRestart(request.id)
    },
    onSuccess: (result, request) => {
      const next = normalizeAutomationRecord(result.monitor)
      const current = automationRef.current
      const responseIsCurrent = request.captured !== null && current === request.captured
      if (responseIsCurrent && next?.kind === 'structured_monitor') {
        onChange(next)
      }
      // Refetch remains authoritative. Only an existing captured identity can
      // safely accept the bounded response; a null create identity cannot be
      // distinguished from a later clear tombstone.
      queryClient.invalidateQueries({ queryKey: ['session-automation', request.slotKey] })
      setEditors(current => {
        const next = { ...current }
        delete next[request.editorKey]
        return next
      })
      setErrorsByEditor(current => {
        const next = { ...current }
        delete next[request.editorKey]
        return next
      })
      if (slotKeyRef.current === request.slotKey) onOpenChange(false)
    },
    onError: (failure, request) => {
      setErrorsByEditor(current => ({
        ...current,
        [request.editorKey]: monitorRequestError(failure, request.action),
      }))
    },
  })

  const terminal = monitor?.terminal ?? null
  const status = monitor ? deriveAutomationStatus(monitor) : 'arm_pending'
  const statusLabel = i18nT(MONITOR_STATUS_KEYS[status])
  const legacyLoop = automation?.kind === 'legacy_goal_loop' ? automation : null
  /* The goal editor with no loop IS the create form. Until the per-slot read
     has proved nothing is armed (a restart can answer before the loop store
     has loaded), it says the state is loading or could not be read instead. A
     background re-read of a proven answer keeps the form. */
  const legacyAbsenceUnknown = legacyLoop ? null
    : snapshotFailed ? 'failed' as const
      : absenceUnproven ? 'loading' as const : null
  const legacyCycle = legacyLoop?.maxCycles
    ? `${legacyLoop.cycleCount}/${legacyLoop.maxCycles}`
    : String(legacyLoop?.cycleCount ?? 0)
  // The goal panel offers Pause while a loop runs; the monitor panel offers
  // Stop monitor until the monitor finishes. A guide to either stops before
  // opening the panel when there is nothing to stop.
  useGuidePredicate('goal_loop_running', !!legacyLoop?.active)
  useGuidePredicate('monitor_running', !!monitor && !terminal)
  const busy = mutation.isPending && mutation.variables?.editorKey === editorKey
  const draft = editor.draft
  const hasDirtyFields = Object.keys(editor.dirty).length > 0
  const editedMonitor = monitor

  function requestOpenChange(nextOpen: boolean) {
    if (!nextOpen && busy) return
    onOpenChange(nextOpen)
  }

  function updateDraft(field: keyof Draft, value: string) {
    setEditors(current => ({
      ...current,
      [editorKey]: {
        ...(current[editorKey] ?? incomingEditor()),
        draft: { ...(current[editorKey] ?? incomingEditor()).draft, [field]: value },
        dirty: { ...(current[editorKey] ?? incomingEditor()).dirty, [field]: true },
      },
    }))
    setErrorsByEditor(current => {
      const slotErrors = current[editorKey] ?? {}
      const clearsTargetRequest = field === 'target' && !!slotErrors.targetRequest
      if (!slotErrors[field] && !slotErrors.request && !clearsTargetRequest) return current
      const next = { ...slotErrors }
      delete next[field]
      delete next.request
      if (field === 'target') delete next.targetRequest
      return { ...current, [editorKey]: next }
    })
  }

  function writeMonitor() {
    // A popover left open as the pane went offline: its launcher is marked,
    // Start is not, so refuse the write here.
    if (sessionModeUnsupported || !paneOnline) return
    if (!editedMonitor && !creationReady) return
    if (editedMonitor && !hasDirtyFields) return
    const cadence = boundedInteger(draft.cadence, STRUCTURED_MONITOR_LIMITS.cadenceSecs)
    const runtime = boundedInteger(draft.runtime, runtimeLimits)
    const turns = boundedInteger(draft.turns, STRUCTURED_MONITOR_LIMITS.maxAgentTurns)
    const tokens = boundedInteger(draft.tokens, STRUCTURED_MONITOR_LIMITS.maxTokens)
    const providerErrors = boundedInteger(
      draft.providerErrors,
      STRUCTURED_MONITOR_LIMITS.maxProviderErrors,
    )
    const nextErrors: FormErrors = {}
    const validates = (field: keyof Draft) => !editedMonitor || !!editor.dirty[field]
    const rangeError = (limits: { minimum: number; maximum: number }) => i18nT(
      'components.sessionAutomationPopover.limit_range',
      { min: fmtNumber(limits.minimum), max: fmtNumber(limits.maximum) },
    )
    // Only the built-in kinds have a client-side parser. A contributed kind's
    // target is sent trimmed for the backend's kind-specific validation and a
    // refusal is surfaced through the mutation's error path: when editing a
    // contributed-kind monitor (`api_monitor_update`), and when creating from an
    // https URL no built-in parser accepts, which goes out with no `kind` for
    // `api_monitor_create` to infer. That create path does not wait for the
    // runtime kind list: the backend tries every registered parser and refuses
    // a URL none accepts, so a missing or late contract cannot block it.
    const editingContributedKind = !!editedMonitor
      && !isBuiltInPullRequestMonitorKind(editedMonitor.monitorKind)
    if (validates('target') && !draft.target.trim()) {
      nextErrors.target = i18nT('components.sessionAutomationPopover.enter_pull_request_url')
    }
    const normalizedTarget = editingContributedKind
      ? null
      : normalizePullRequestMonitorTarget(draft.target.trim())
    const creatingContributedKind = !editedMonitor && !normalizedTarget
      && isHttpsUrl(draft.target.trim())
    if (!editingContributedKind && !creatingContributedKind) {
      if (validates('target') && draft.target.trim() && !normalizedTarget) {
        nextErrors.target = i18nT('components.sessionAutomationPopover.invalid_pull_request_url')
      } else if (validates('target') && editedMonitor && normalizedTarget
        && normalizedTarget.kind !== editedMonitor.monitorKind) {
        nextErrors.target = i18nT(
          'components.sessionAutomationPopover.provider_change_requires_new_monitor',
        )
      }
    }
    // The target value a write sends: the client-canonicalized form for a
    // built-in kind, the trimmed input for a contributed one.
    const targetToSend = normalizedTarget?.target ?? draft.target.trim()
    if (validates('cadence') && cadence === null) {
      nextErrors.cadence = rangeError(STRUCTURED_MONITOR_LIMITS.cadenceSecs)
    }
    if (validates('runtime') && runtime === null) {
      nextErrors.runtime = i18nT(
        'components.sessionAutomationPopover.limit_range_duration',
        {
          min: fmtNumber(runtimeLimits.minimum),
          max: fmtNumber(runtimeLimits.maximum),
          duration: describeDuration(runtimeLimits.maximum),
        },
      )
    }
    if (validates('turns') && turns === null) {
      nextErrors.turns = rangeError(STRUCTURED_MONITOR_LIMITS.maxAgentTurns)
    }
    if (validates('tokens') && tokens === null) {
      nextErrors.tokens = rangeError(STRUCTURED_MONITOR_LIMITS.maxTokens)
    }
    if (validates('providerErrors') && providerErrors === null) {
      nextErrors.providerErrors = rangeError(STRUCTURED_MONITOR_LIMITS.maxProviderErrors)
    }
    if (validates('wakeInstructions') && draft.wakeInstructions.length
      > STRUCTURED_MONITOR_LIMITS.wakeInstructions.maximumLength) {
      nextErrors.wakeInstructions = i18nT(
        'components.sessionAutomationPopover.wake_instructions_too_long',
        { max: fmtNumber(STRUCTURED_MONITOR_LIMITS.wakeInstructions.maximumLength) },
      )
    }
    if (Object.keys(nextErrors).length > 0) {
      setErrorsByEditor(current => ({ ...current, [editorKey]: nextErrors }))
      const first = Object.keys(nextErrors)[0] as keyof Draft
      const suffix = first === 'providerErrors' ? 'errors' : first
      document.getElementById(`${id}-${suffix}`)?.focus()
      return
    }
    setErrorsByEditor(current => ({ ...current, [editorKey]: {} }))
    if (!editedMonitor) {
      mutation.mutate({
        action: 'create',
        payload: {
          slot_key: slotKey,
          ...(normalizedTarget ? { kind: normalizedTarget.kind } : {}),
          objective: 'review_ready',
          target: targetToSend,
          cadence_secs: cadence!,
          max_runtime_secs: runtime!,
          max_agent_turns: turns!,
          max_tokens: tokens!,
          max_provider_errors: providerErrors!,
          wake_instructions: draft.wakeInstructions.trim(),
        },
        captured: automation,
        slotKey,
        editorKey,
      })
      return
    }
    const payload: MonitorWrite = {}
    if (editor.dirty.target) payload.target = targetToSend
    if (editor.dirty.cadence) payload.cadence_secs = cadence!
    if (editor.dirty.runtime) payload.max_runtime_secs = runtime!
    if (editor.dirty.turns) payload.max_agent_turns = turns!
    if (editor.dirty.tokens) payload.max_tokens = tokens!
    if (editor.dirty.providerErrors) {
      payload.max_provider_errors = providerErrors!
    }
    if (editor.dirty.wakeInstructions) {
      payload.wake_instructions = draft.wakeInstructions.trim()
    }
    mutation.mutate({
      action: 'update', id: editedMonitor.id, payload, captured: automation, slotKey, editorKey,
    })
  }

  /** A written loop or watch record from the list (or null once removed), kept only while
   *  the parent still holds the record the press was made on, as `onChange` below. */
  function applyRecord(captured: AutomationRecord | null, next: AutomationRecord | null) {
    if (automationRef.current !== captured) {
      queryClient.invalidateQueries({ queryKey: ['session-automation', slotKey] })
      return
    }
    onChange(next)
  }
  const chatSchedules = useChatSchedules(slotKey, open)
  const wakeupActions = useWakeupActions(slotKey, next => applyRecord(automation, next))
  const listMode = chatSchedules.schedules.length > 0
  /* A running guide whose step points at the editor's Pause or Stop monitor finds it in the
     editor, so the list waits for it, unless the person asked for the list. */
  const guideView = useGuide()?.view
  const guideStatus = guideView?.guide.status
  const guideStep = guideView?.step
  const guideTarget = guideStep?.target.kind === 'location' ? guideStep.target.id : ''
  const guiding = (guideStatus === 'active' || guideStatus === 'target_missing') && (
    guideTarget === 'composer.automation.pause' || guideTarget === 'composer.automation.stop-monitor'
    || !!guideStep?.requires?.some(id => id === 'goal_loop_running' || id === 'monitor_running'))
  const showList = listMode && wakeupView === 'list' && (!guiding || listChosen)
  // The goal loop row's countdown is worded when the rows are built, so it ticks here.
  const [nowTs, setNowTs] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!open || !showList) return
    setNowTs(Date.now() / 1000)
    const timer = setInterval(() => setNowTs(Date.now() / 1000), 1000)
    return () => clearInterval(timer)
  }, [open, showList])
  const rows = wakeupRows(automation, chatSchedules.schedules, nowTs)
  /* What "Add a wake-up" offers: a chat holds one goal loop or one pull request watch, so
     with either one present there is nothing to add, and the line is not shown. */
  const addItems: AddWakeupItem[] = automation ? [] : [
    { kind: 'goal_loop', onSelect: () => { setBoundedModeSlot(null); setWakeupView('editor') } },
    { kind: 'pull_request_watch', onSelect: () => { setBoundedModeSlot(slotKey); setWakeupView('editor') } },
  ]
  const backToList = listMode ? (
    <Btn
      type="button"
      data-testid="wakeups-back"
      onClick={() => { setWakeupView('list'); setListChosen(true) }}
      className="mb-2 gap-0.5 border-none bg-transparent p-0 text-[12px] text-accent hover:bg-transparent hover:underline"
    >
      <ChevronLeft size={14} aria-hidden /> {i18nT('components.wakeupsList.all_wakeups')}
    </Btn>
  ) : null
  /* The schedules could not be read and none is known: the editor below may not be all that
     wakes this chat, so it says so. A chat whose read works shows nothing here. */
  const schedulesUnknown = !listMode && chatSchedules.failed ? (
    /* No hand-off: the editor below may hold an unsaved goal, idle and max-cycle edit. */
    <ReadNotice
      message={i18nT('components.wakeupsList.read_failed_wakeups')}
      onRetry={chatSchedules.refetch}
      testId="wakeups-read-failed"
      handoff={false}
    />
  ) : null
  const editorHeader = backToList || schedulesUnknown ? <>{backToList}{schedulesUnknown}</> : null
  /* The footer sits under the goal editor, so it does not offer the goal loop it already shows. */
  const footerItems = addItems.filter(item => item.kind !== 'goal_loop')
  const addFooter = !listMode && footerItems.length > 0 ? (
    <div className="mt-3 border-t border-border pt-2" data-testid="add-wakeup-footer">
      <AddWakeupMenu items={footerItems} />
    </div>
  ) : null

  return (
    <AutoNudgePopover
      key={legacyLoop?.id ?? `bounded:${slotKey}`}
      slotKey={slotKey}
      loop={legacyLoop ? legacyWire(legacyLoop) : null}
      open={open}
      onOpenChange={requestOpenChange}
      onChange={loop => {
        // Applied only while the parent still holds the record this press was
        // rendered against (object identity, as `responseIsCurrent` above). The
        // record carries no revision, and a response arriving after a frame is a
        // snapshot the frame may have moved past: a PATCH answered before another
        // tab's pause but delivered after the pause's frame put the active record
        // back over the paused one, with nothing to correct it short of a
        // reconnect. Dropped, and the slot's cold read invalidated instead.
        if (automationRef.current !== automation) {
          queryClient.invalidateQueries({ queryKey: ['session-automation', slotKey] })
          return
        }
        onChange(loop ? normalizeAutomationRecord(loop) : null)
      }}
      onFired={pressed => {
        const armed = armedNow(automationRef.current, pressed, Date.now() / 1000)
        if (armed) onChange(armed)
      }}
      onSetUpBoundedMonitor={legacyLoop ? undefined : () => setBoundedModeSlot(slotKey)}
      header={editorHeader}
      footer={addFooter}
      absenceUnknown={legacyAbsenceUnknown}
      startBlocked={!legacyLoop && !creationReady}
      onRetryRead={() => {
        void queryClient.refetchQueries({ queryKey: ['session-automation', slotKey], exact: true })
      }}
      writeDisabled={sessionModeUnsupported}
      interrupted={interrupted}
      trigger={(
        <IconButton
          // Inline, not a variable: the index reads this label's catalog keys.
          /* In the list the number is how many wake-ups the chat holds; the tip says so. */
          {...(listMode ? { title: i18nT('components.wakeupsList.title', { count: rows.length }) } : {})}
          aria-label={listMode
            ? i18nT('components.wakeupsList.title', { count: rows.length })
            : legacyLoop?.active
            ? i18nT(interrupted ? 'components.autoNudgePopover.goal_interrupted_cycle' : 'components.autoNudgePopover.goal_active_cycle', { cycle: legacyCycle })
            : monitor
              ? i18nT('components.sessionAutomationPopover.monitor_status', { status: statusLabel })
              : i18nT('components.autoNudgePopover.set_a_goal')}
          {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.set_goals')))}
          {...uiLocation('composer.automation')}
          variant={monitor?.active || legacyLoop?.active ? 'active' : 'default'}
          /* IconButton is a plain block button, so without a flex row the
             inline glyph sits on the text baseline of this 32px box rather
             than at its centre, and the count would trail it without a gap.
             Same row layout the legacy goal trigger has always used. */
          className="h-8 px-2 rounded-lg shrink-0 flex items-center gap-1"
        >
          {/* The glyph promises the same thing the label does. With nothing
              armed this button opens "Set a goal", whose own panel is headed by
              the Goal icon, so a radar here is the promise-mismatch this change
              fixes in the label -- and there is no probing to depict. Once
              anything IS armed the radar is accurate and carries the
              action-running pulse. */}
          {listMode ? (
            <>
              <MonitorRadar actionRunning={status === 'action_running'} />
              <span className="text-[11px]" data-testid="wakeups-count">{wakeupCountText(rows.length)}</span>
            </>
          ) : monitor || legacyLoop ? (
            <MonitorRadar actionRunning={status === 'action_running'} />
          ) : (
            <Goal className="lucide-inline shrink-0" aria-hidden />
          )}
          {listMode ? null : monitor ? (
            <span className="text-[11px] font-mono">{fmtNumber(monitor.usage.probes)}</span>
          ) : legacyLoop?.cycleCount ? (
            <span className="text-[11px] font-mono">{legacyCycle}</span>
          ) : null}
        </IconButton>
      )}
      content={showList ? (
        <WakeupsList
          rows={rows}
          actions={wakeupActions}
          onEdit={row => {
            setBoundedModeSlot(row.kind === 'pull_request_watch' ? slotKey : null)
            setWakeupView('editor')
          }}
          onClose={() => requestOpenChange(false)}
          // Add only once the slot read proved nothing is armed: a chat holds one loop or watch.
          addItems={snapshotFailed || absenceUnproven ? [] : addItems}
          schedulesReadFailed={chatSchedules.failed}
          onRetrySchedules={chatSchedules.refetch}
          loopReadFailed={snapshotFailed}
          onRetryLoop={() => {
            void queryClient.refetchQueries({ queryKey: ['session-automation', slotKey], exact: true })
          }}
          loopWritesDisabled={sessionModeUnsupported}
        />
      ) : legacyView ? undefined : (
        <WakeupsSurface
          side="top"
          align="start"
          className="w-[min(calc(100vw-1rem),32rem)] max-h-[min(80vh,42rem)] flex flex-col p-0 text-[12px]"
          sheetLabel={i18nT('components.sessionAutomationPopover.title')}
          /* Its own parts are padded, and its action row stays below the scrolling form. */
          flush
        >
        <div className="min-h-0 overflow-y-auto px-4 pt-4 pb-1">
        {editorHeader}
        <SheetHeader className="flex items-start justify-between gap-3 mb-3">
          <div className="min-w-0">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-text">
              <Radar className="lucide-inline text-accent shrink-0" aria-hidden />
              {i18nT('components.sessionAutomationPopover.title')}
            </h2>
            <p className="mt-1 text-[11px] leading-relaxed text-muted">
              {i18nT('components.sessionAutomationPopover.description')}
            </p>
          </div>
          <IconButton aria-label={i18nT('components.sessionAutomationPopover.close')} onClick={() => requestOpenChange(false)}>
            <X className="lucide-inline" aria-hidden />
          </IconButton>
        </SheetHeader>

        {sessionModeUnsupported ? (
          <p
            role="status"
            className="mb-3 rounded-md border border-border bg-bg px-3 py-2 text-[11px] leading-relaxed text-muted"
          >
            {i18nT('components.sessionAutomationPopover.session_mode_unavailable')}
          </p>
        ) : null}

        {monitor ? (
          <div className="mb-4 last:mb-0 rounded-lg border border-border bg-bg p-3 space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={terminal ? (status === 'success' ? 'ok' : status === 'blocked' ? 'err' : 'warn') : 'aim'}>
                {statusLabel}
              </Badge>
              {/* Wraps: a stopped watch hides its URL field, so this is its only full copy. */}
              <span className="min-w-0 break-all text-muted" translate="no">{monitor.target}</span>
            </div>
            {monitor.alsoWakeOn ? (
              <MonitorAlsoWakeList extras={monitor.alsoWakeOn} stopped={!!terminal} />
            ) : null}
            <dl className="grid grid-cols-1 min-[390px]:grid-cols-2 gap-x-3 gap-y-2 text-[11px]">
              <div><dt className="text-muted">{i18nT('components.sessionAutomationPopover.objective')}</dt><dd>{i18nT('components.sessionAutomationPopover.review_ready')}</dd></div>
              <div><dt className="text-muted">{i18nT('components.sessionAutomationPopover.next_probe')}</dt><dd>{monitor.nextProbeAt ? fmtDateTimeNumeric(monitor.nextProbeAt) : i18nT('components.sessionAutomationPopover.not_scheduled')}</dd></div>
              <div>
                <dt className="text-muted">{i18nT('components.sessionAutomationPopover.latest_classification')}</dt>
                <dd translate="no">
                  {monitor.latest.classification || i18nT('components.sessionAutomationPopover.awaiting_first_probe')}
                  {monitor.latest.reasonCode ? ` · ${monitor.latest.reasonCode}` : null}
                </dd>
              </div>
              <div><dt className="text-muted">{i18nT('components.sessionAutomationPopover.latest_decision')}</dt><dd translate="no">{monitor.latest.decision || i18nT('components.sessionAutomationPopover.none_yet')}</dd></div>
              <div><dt className="text-muted">{i18nT('components.sessionAutomationPopover.probe_cadence')}</dt><dd>{fmtNumber(monitor.cadenceSecs)}</dd></div>
              <div><dt className="text-muted">{i18nT('components.sessionAutomationPopover.maximum_runtime')}</dt><dd>{fmtNumber(monitor.budgets.maxRuntimeSecs)}</dd></div>
              {/* 0 is this budget's unlimited sentinel, so the number is not the
                  reading: "Maximum agent turns: 0" says the opposite of what it
                  means. Same treatment the token figure gets when usage is
                  unreported -- a word where no number is the truth. */}
              <div><dt className="text-muted">{i18nT('components.sessionAutomationPopover.maximum_agent_turns')}</dt><dd>{monitor.budgets.maxAgentTurns === 0 ? i18nT('components.sessionAutomationPopover.unlimited') : fmtNumber(monitor.budgets.maxAgentTurns)}</dd></div>
              <div><dt className="text-muted">{i18nT('components.sessionAutomationPopover.maximum_tokens')}</dt><dd>{fmtNumber(monitor.budgets.maxTokens)}</dd></div>
              <div><dt className="text-muted">{i18nT('components.sessionAutomationPopover.maximum_provider_errors')}</dt><dd>{fmtNumber(monitor.budgets.maxProviderErrors)}</dd></div>
            </dl>
            <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted">
              <span>{i18nT('components.sessionAutomationPopover.probes', { count: fmtNumber(monitor.usage.probes) })}</span>
              <span>{i18nT('components.sessionAutomationPopover.wakes', { count: fmtNumber(monitor.usage.wakes) })}</span>
              <span>{i18nT('components.sessionAutomationPopover.agent_turns', { count: fmtNumber(monitor.usage.agentTurns) })}</span>
              <span>{i18nT('components.sessionAutomationPopover.tokens', { count: monitor.usage.tokenUsageKnown ? fmtNumber(monitor.usage.inputTokens + monitor.usage.outputTokens) : i18nT('components.sessionAutomationPopover.unknown') })}</span>
              {monitor.usage.tokenUsageKnown ? (
                <>
                  <span>{i18nT('pages.overview.usageTab.input_tokens')}: {fmtNumber(monitor.usage.inputTokens)}</span>
                  <span>{i18nT('pages.overview.usageTab.output_tokens')}: {fmtNumber(monitor.usage.outputTokens)}</span>
                </>
              ) : null}
              <span>{i18nT('components.sessionAutomationPopover.provider_errors', { count: fmtNumber(monitor.usage.providerErrors) })}</span>
            </div>
            {terminal ? (
              <div className="space-y-2 border-t border-border pt-2">
                {monitor.wakeInstructions ? (
                  <div>
                    <div className="text-muted">{i18nT('components.sessionAutomationPopover.wake_instructions')}</div>
                    <p className="mt-0.5 break-words text-text leading-relaxed">
                      {monitor.wakeInstructions}
                    </p>
                  </div>
                ) : null}
                <div>
                  <div className="text-muted">{i18nT('components.sessionAutomationPopover.terminal_reason')}</div>
                  <div className="mt-0.5 text-text">{statusLabel}</div>
                  <div className="mt-0.5 font-mono break-words text-muted" translate="no">
                    {terminal.reason || terminal.outcome}
                  </div>
                  {terminal.reason === 'provider_setup' && Object.hasOwn(PROVIDER_SETUP_TOOLS, monitor.monitorKind) ? (
                    // A stopped monitor shows no edit form, so the hand-off loses no draft.
                    <ErrorNotice
                      message={i18nT('components.sessionAutomationPopover.provider_setup_hint', PROVIDER_SETUP_TOOLS[monitor.monitorKind])}
                      askAgent
                      className="mt-1"
                      testId="monitor-provider-setup-hint"
                    />
                  ) : null}
                  {terminal.stoppedAt > 0 ? (
                    <div className="mt-0.5 text-muted">{fmtDateTimeNumeric(terminal.stoppedAt)}</div>
                  ) : null}
                </div>
                  {/* The two exits, named where the terminal state is described.
                    Restart alone is not a way out: this record keeps occupying
                    the session and a stopped one refuses a new monitor, so a
                    reader who only sees Restart cannot tell how to watch
                    something else -- and the other exit is irreversible, which
                    nothing else on this surface says. While confirming, it
                    BECOMES the question instead: the buttons it names have left
                    the row, and the confirmation renders no question of its own. */}
                <p data-testid="monitor-terminal-exits" className="text-muted leading-relaxed">
                  {confirmClear
                    ? i18nT('components.sessionAutomationPopover.clear_monitor_question')
                    : i18nT('components.sessionAutomationPopover.terminal_exits')}
                </p>
                {monitor.alsoWakeOn && !confirmClear ? (
                  <p data-testid="monitor-restart-skips-also-wake" className="text-muted leading-relaxed">
                    {i18nT('components.sessionAutomationPopover.restart_skips_also_wake')}
                  </p>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

        {!terminal ? (
          <fieldset disabled={busy || sessionModeUnsupported} className="m-0 min-w-0 space-y-3 border-0 p-0">
            <div className={fieldClass}>
              <div id={`${id}-target-label`} className={labelClass}>{i18nT('components.sessionAutomationPopover.pull_request_url')}</div>
              <Input
                id={`${id}-target`}
                name="monitor-target"
                type="url"
                autoComplete="url"
                value={draft.target}
                onChange={event => updateDraft('target', event.target.value)}
                placeholder={i18nT('components.sessionAutomationPopover.pull_request_url_placeholder')}
                aria-labelledby={`${id}-target-label`}
                aria-invalid={!!errors.target || !!errors.targetRequest}
                aria-describedby={[
                  `${id}-target-help`,
                  errors.target ? `${id}-target-error` : '',
                  errors.targetRequest ? `${id}-target-request-error` : '',
                ].filter(Boolean).join(' ')}
              />
              <p id={`${id}-target-help`} className="text-[11px] text-muted">
                {i18nT('components.sessionAutomationPopover.supported_source_providers')}
              </p>
              <FieldError id={`${id}-target-error`} message={errors.target} />
              {/* No hand-off: navigating away would discard the unsaved monitor draft. */}
              <ErrorNotice
                id={`${id}-target-request-error`}
                message={errors.targetRequest}
                testId="monitor-target-request-error"
              />
            </div>
            <div className="grid grid-cols-1 min-[390px]:grid-cols-2 gap-3">
              <div className={fieldClass}>
                <div id={`${id}-cadence-label`} className={labelClass}>{i18nT('components.sessionAutomationPopover.probe_cadence')}</div>
                <Input
                  id={`${id}-cadence`}
                  name="monitor-cadence"
                  type="number"
                  inputMode="numeric"
                  autoComplete="off"
                  min={STRUCTURED_MONITOR_LIMITS.cadenceSecs.minimum}
                  max={STRUCTURED_MONITOR_LIMITS.cadenceSecs.maximum}
                  step={1}
                  value={draft.cadence}
                  aria-labelledby={`${id}-cadence-label`}
                  onChange={event => updateDraft('cadence', event.target.value)}
                  aria-invalid={!!errors.cadence}
                  aria-describedby={errors.cadence ? `${id}-cadence-error` : undefined}
                />
                <FieldError id={`${id}-cadence-error`} message={errors.cadence} />
              </div>
              <div className={fieldClass}>
                <div id={`${id}-runtime-label`} className={labelClass}>{i18nT('components.sessionAutomationPopover.maximum_runtime')}</div>
                <Input
                  id={`${id}-runtime`}
                  name="monitor-runtime"
                  type="number"
                  inputMode="numeric"
                  autoComplete="off"
                  min={runtimeLimits.minimum}
                  max={runtimeLimits.maximum}
                  step={1}
                  value={draft.runtime}
                  aria-labelledby={`${id}-runtime-label`}
                  onChange={event => updateDraft('runtime', event.target.value)}
                  aria-invalid={!!errors.runtime}
                  aria-describedby={errors.runtime ? `${id}-runtime-error` : undefined}
                />
                <FieldError id={`${id}-runtime-error`} message={errors.runtime} />
              </div>
              <div className={fieldClass}>
                <div id={`${id}-turns-label`} className={labelClass}>{i18nT('components.sessionAutomationPopover.maximum_agent_turns')}</div>
                <Input
                  id={`${id}-turns`}
                  name="monitor-turns"
                  type="number"
                  inputMode="numeric"
                  autoComplete="off"
                  min={STRUCTURED_MONITOR_LIMITS.maxAgentTurns.minimum}
                  max={STRUCTURED_MONITOR_LIMITS.maxAgentTurns.maximum}
                  step={1}
                  value={draft.turns}
                  aria-labelledby={`${id}-turns-label`}
                  onChange={event => updateDraft('turns', event.target.value)}
                  aria-invalid={!!errors.turns}
                  aria-describedby={
                    errors.turns ? `${id}-turns-error` : `${id}-turns-hint`
                  }
                />
                {/* On a "maximum" field, entering 0 reads as "none allowed".
                    The hint carries the sentinel's meaning, the way the legacy
                    cycle cap spells it in its own label. */}
                <div id={`${id}-turns-hint`} className="text-[11px] text-muted">
                  {i18nT('components.sessionAutomationPopover.wake_budget_zero_hint')}
                </div>
                <FieldError id={`${id}-turns-error`} message={errors.turns} />
              </div>
              <div className={fieldClass}>
                <div id={`${id}-tokens-label`} className={labelClass}>{i18nT('components.sessionAutomationPopover.maximum_tokens')}</div>
                <Input
                  id={`${id}-tokens`}
                  name="monitor-tokens"
                  type="number"
                  inputMode="numeric"
                  autoComplete="off"
                  min={STRUCTURED_MONITOR_LIMITS.maxTokens.minimum}
                  max={STRUCTURED_MONITOR_LIMITS.maxTokens.maximum}
                  step={1}
                  value={draft.tokens}
                  aria-labelledby={`${id}-tokens-label`}
                  onChange={event => updateDraft('tokens', event.target.value)}
                  aria-invalid={!!errors.tokens}
                  aria-describedby={errors.tokens ? `${id}-tokens-error` : undefined}
                />
                <FieldError id={`${id}-tokens-error`} message={errors.tokens} />
              </div>
              <div className={fieldClass}>
                <div id={`${id}-errors-label`} className={labelClass}>{i18nT('components.sessionAutomationPopover.maximum_provider_errors')}</div>
                <Input
                  id={`${id}-errors`}
                  name="monitor-provider-errors"
                  type="number"
                  inputMode="numeric"
                  autoComplete="off"
                  min={STRUCTURED_MONITOR_LIMITS.maxProviderErrors.minimum}
                  max={STRUCTURED_MONITOR_LIMITS.maxProviderErrors.maximum}
                  step={1}
                  value={draft.providerErrors}
                  aria-labelledby={`${id}-errors-label`}
                  onChange={event => updateDraft('providerErrors', event.target.value)}
                  aria-invalid={!!errors.providerErrors}
                  aria-describedby={errors.providerErrors ? `${id}-errors-error` : undefined}
                />
                <FieldError id={`${id}-errors-error`} message={errors.providerErrors} />
              </div>
            </div>
            <div className={fieldClass}>
              <div id={`${id}-wake-label`} className={labelClass}>{i18nT('components.sessionAutomationPopover.wake_instructions')}</div>
              <textarea
                id={`${id}-wake`}
                name="monitor-wake-instructions"
                autoComplete="off"
                rows={3}
                maxLength={STRUCTURED_MONITOR_LIMITS.wakeInstructions.maximumLength}
                value={draft.wakeInstructions}
                aria-labelledby={`${id}-wake-label`}
                onChange={event => updateDraft('wakeInstructions', event.target.value)}
                aria-invalid={!!errors.wakeInstructions}
                aria-describedby={errors.wakeInstructions ? `${id}-wake-error` : undefined}
                className="focus-ring w-full resize-y rounded-md border border-border bg-bg-elevated px-3 py-2 text-sm text-text"
              />
              <FieldError id={`${id}-wake-error`} message={errors.wakeInstructions} />
            </div>
          </fieldset>
        ) : null}

        {/* No hand-off: navigating away would discard the unsaved monitor draft. */}
        <ErrorNotice message={errors.request} className="mt-3" testId="monitor-request-error" />
        {ceilingFailed || snapshotNoticeDue ? (
          <div className="mt-3 space-y-2">
            {/* ONE notice for the two reads that can fail together. The snapshot
               and the live ceiling are separate queries with the same failure
               mode and the same wording, so a notice per read puts two
               identical alerts with two identical buttons in front of the
               reader. One button retries whichever reads failed. */}
            {/* No hand-off: a failed refresh must preserve the unsaved monitor draft. */}
            <ErrorNotice
              message={i18nT('components.sessionAutomationPopover.snapshot_failed')}
              testId="monitor-read-error"
            />
            <Btn
              type="button"
              disabled={(ceilingFailed && liveCeiling.isFetching) || (snapshotNoticeDue && snapshotFetching)}
              onClick={() => {
                if (ceilingFailed) void liveCeiling.refetch()
                if (snapshotNoticeDue) {
                  void queryClient.refetchQueries({ queryKey: ['session-automation', slotKey], exact: true })
                }
              }}
            >
              {i18nT('components.sessionAutomationPopover.retry_snapshot')}
            </Btn>
          </div>
        ) : null}
        </div>

        {/* Outside the scroll body, so a tall panel cannot push these actions
            below its edge, where no scrollbar shows at rest. The body's 4px
            bottom plus this row's 12px top make the 16px gap above it, with
            room for the last field's focus ring. */}
        <div className="flex shrink-0 flex-wrap justify-end gap-2 px-4 pb-4 pt-3">
          {!monitor ? (
            <>
              <Btn
                type="button"
                /* NOT gated on the session mode. This button only changes which
                   view is showing -- it writes nothing, so there is nothing for
                   an unsupported mode to refuse -- and it is the only labelled
                   way back to the default view. Disabling it stranded a
                   crew/member reader on the bounded form: the offer that brings
                   them here carries no mode gate, so they could arrive and then
                   find the exit dead, with Close as the only move. Every
                   control that WRITES on this form stays gated. */
                onClick={() => setBoundedModeSlot(null)}
              >
                {i18nT('components.sessionAutomationPopover.use_legacy_costly')}
              </Btn>
              <SendBtn
                type="button"
                disabled={busy || !creationReady || sessionModeUnsupported || !paneOnline}
                onClick={writeMonitor}
              >
                {i18nT('components.sessionAutomationPopover.start_monitor')}
              </SendBtn>
            </>
          ) : terminal ? (
            confirmClear ? (
              <>
                <Btn type="button" disabled={busy} onClick={() => setConfirmClear(false)}>{i18nT('components.sessionAutomationPopover.cancel')}</Btn>
                <Btn
                  type="button"
                  danger
                  disabled={busy || !paneOnline}
                  data-testid="monitor-confirm-clear"
                  onClick={() => mutation.mutate({
                    action: 'clear',
                    id: monitor.id,
                    captured: automation,
                    slotKey,
                    editorKey,
                  })}
                >
                  {i18nT('components.sessionAutomationPopover.confirm_clear')}
                </Btn>
              </>
            ) : (
              <>
                {/* A stopped monitor's record keeps occupying the session, and a
                    retained stop REFUSES a re-arm, so Restart alone leaves the
                    session able to watch only the subject the user stopped
                    watching. Clearing is the other exit, and the only one that
                    frees the slot. Behind a confirm because it is irreversible,
                    matching the stop control's own confirm. */}
                <Btn
                  type="button"
                  danger
                  disabled={busy || sessionModeUnsupported}
                  data-testid="monitor-clear"
                  onClick={() => setConfirmClear(true)}
                >
                  <Trash2 className="lucide-inline" aria-hidden /> {i18nT('components.sessionAutomationPopover.clear_monitor')}
                </Btn>
                <SendBtn
                  type="button"
                  disabled={busy || !monitor.actionable || sessionModeUnsupported || !paneOnline}
                  onClick={() => mutation.mutate({
                    action: 'restart',
                    id: monitor.id,
                    captured: automation,
                    slotKey,
                    editorKey,
                  })}
                >
                  <RotateCw className="lucide-inline" aria-hidden /> {i18nT('components.sessionAutomationPopover.restart_monitor')}
                </SendBtn>
              </>
            )
          ) : confirmStop ? (
            <>
              <Btn type="button" disabled={busy} onClick={() => setConfirmStop(false)}>{i18nT('components.sessionAutomationPopover.cancel')}</Btn>
              <Btn type="button" danger disabled={busy || !paneOnline} onClick={() => mutation.mutate({ action: 'stop', id: monitor.id, captured: automation, slotKey, editorKey })}>{i18nT('components.sessionAutomationPopover.confirm_stop')}</Btn>
            </>
          ) : (
            <>
              <Btn type="button" danger disabled={busy || !paneOnline} onClick={() => setConfirmStop(true)} {...uiLocation('composer.automation.stop-monitor')}><Square className="lucide-inline" aria-hidden /> {i18nT('components.sessionAutomationPopover.stop_monitor')}</Btn>
              <SendBtn
                type="button"
                disabled={busy || !monitor.actionable || !hasDirtyFields || sessionModeUnsupported || !paneOnline}
                onClick={writeMonitor}
              >
                <Activity className="lucide-inline" aria-hidden />{' '}
                {i18nT('components.sessionAutomationPopover.save_changes')}
              </SendBtn>
            </>
          )}
        </div>
        </WakeupsSurface>
      )}
    />
  )
}
