import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Check, Zap } from 'lucide-react'
import { api } from '../api/client'
import { ApiError, apiErrorCode } from '../api/apiError'
import { Btn, Input, SendBtn } from './ui'
import { SettingsToggle } from './settings'
import AgentSelector, { crewDisplayName, type KiroCrewAgent } from './AgentSelector'
import SegmentedControl from './SegmentedControl'
import SimpleSelect from './SimpleSelect'
import JobApprovalSelect from './JobApprovalSelect'
import TelegramDestinationSelect, { TELEGRAM_CHANNEL } from './TelegramDestinationSelect'
import type { ChatFolder, CronJob } from '../types'
import { orderFoldersWithPaths } from '../utils/folderTree'
import { mateHomeOf } from '../utils/mateFolders'
import { useFolderSortMode } from '../hooks/useFolderSortMode'
import type { CronPrefill } from '../utils/schedulePresets'
import { SaveCreateLabel, expandDow } from '../utils/cronUtils'
import { adviseCronMode } from '../utils/cronModeAdvice'
import { LOCAL_ZONE, isLocalZone } from '../utils/tz'
import { cronZonesQuery } from '../api/cronZonesQuery'

import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'
import { fmtDuration, fmtWeekday } from '../i18n/format'
import ErrorNotice from './ErrorNotice'
import { reportForError, type ErrorReport } from '../utils/errorReport'
/** The picker's value while the default zone is unknown; Radix refuses an empty value. */
const DEFAULT_ZONE_CHOICE = '__default__'
export const TIMEZONES = ['America/Los_Angeles','America/Phoenix','America/Denver','America/Chicago','America/New_York','America/Sao_Paulo','Europe/London','Europe/Berlin','Europe/Paris','Asia/Kolkata','Asia/Shanghai','Asia/Tokyo','Australia/Sydney','Pacific/Auckland','UTC']
/** Monday-first weekday labels. A function, not a module-level array: a const
 *  array of translated strings would freeze at the boot language. The index
 *  contract is unchanged — grid index `i` still maps through GRID_TO_CRON_DOW. */
const dayNames = () => [1, 2, 3, 4, 5, 6, 7].map((iso) => fmtWeekday(iso))
const GRID_TO_CRON_DOW = [0, 1, 2, 3, 4, 5, 6, 0] // grid 1-7 → cron dow
const CRON_DOW_TO_GRID: Record<number, number> = { 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 0: 7, 7: 7 }

/** What a job runs as: a custom agent (template) or a crewmate. */
type RunsAs = 'template' | 'member'
/** A roster row's kind, read the way AgentSelector groups it. */
const runsAsOf = (a: KiroCrewAgent): RunsAs => a.selection_kind ?? 'member'


/** The pinned crew, rendered as a fact rather than a disabled selector — a
 * greyed-out control asks to be re-enabled; a value does not. Shrink-wrapped
 * so it cannot read as an editable input among the real ones, and the hint
 * says WHY it is fixed, replacing the picker's own hint line. */
function LockedAgentValue({ name, member, hint: hostHint }: { name: string; member?: boolean; hint?: string }) {
  // The hint names the thing the HOST calls it. A member surface says "member"
  // throughout, so a hint saying "crew" there made one binding read as two — the
  // blind reader could not tell whether member, crew and agent were one thing or
  // three. Same sentence, the noun the reader already has. A host with a third
  // noun (the crewmate Profile card) hands the whole sentence in.
  const hint = hostHint || i18nT(member
    ? 'components.jobForm.member_pinned_hint'
    : 'components.jobForm.agent_pinned_hint')
  return (
    <span className="flex flex-col items-start gap-1">
      <span className="text-[11px] text-muted">{hint}</span>
      <span
        className="inline-flex max-w-full break-all items-center rounded-full border border-border bg-bg-hover px-2.5 py-0.5 font-mono text-[12px] text-text-strong"
        title={hint}
        data-testid="jobform-locked-agent"
      >
        {name}
      </span>
    </span>
  )
}

/** Job execution kind. 'message' runs the agent; 'script'/'command' are
 * LLM-less (Python callable / shell) and have no message, agent, or approval. */
export type JobKind = 'message' | 'script' | 'command'

/** Derive the execution kind of a job from which field it carries. */
export function jobKindOf(job?: CronJob): JobKind {
  if (job?.script) return 'script'
  if (job?.command) return 'command'
  return 'message'
}

/** The form's own label for the field each refusal code of the cron routes names.
 *  `invalid_at_time` is left out: its text can say the zone's clocks skip the picked
 *  time, which "too long or not valid" would hide. */
const REFUSED_FIELD_LABELS: Record<string, () => string> = {
  invalid_name: () => i18nT('components.jobForm.name'),
  invalid_message: () => i18nT('components.jobForm.message'),
  invalid_schedule: () => i18nT('components.jobForm.schedule'),
  invalid_cron_expression: () => i18nT('components.jobForm.cron_expression'),
  invalid_channel: () => i18nT('components.jobForm.channel_id'),
  invalid_timezone: () => i18nT('components.jobForm.timezone'),
  invalid_agent: () => i18nT('components.jobForm.agent'),
  invalid_model: () => i18nT('components.jobForm.model'),
}

/** The localized sentence for a refusal that names one field by its `code`;
 *  null for any other failure, which the caller words. */
function fieldRefusalText(e: unknown): string | null {
  const code = apiErrorCode(e)
  if (code === 'at_in_past') return i18nT('components.jobForm.run_time_in_past')
  if (code === 'at_out_of_range') return i18nT('components.jobForm.run_time_out_of_range')
  const label = REFUSED_FIELD_LABELS[code]
  return label ? i18nT('components.jobForm.field_refused', { field: label() }) : null
}

/** Highest auto-pause and alert-after limit the backend accepts (`_AUTO_PAUSE_MAX`). */
const AUTO_PAUSE_MAX = 10000

/** A run's time limit when the job sets none: the cron service's own
 *  `_JOB_TIMEOUT_SECS`. */
export const DEFAULT_RUN_LIMIT_SECS = 1800
/** The largest limit the cron service accepts (`timeout_secs` 1..86400), in minutes. */
export const MAX_RUN_LIMIT_MIN = 1440

/** A run limit in whole minutes, as the form shows it. */
export function runLimitMinutes(secs: number): number {
  return Math.min(MAX_RUN_LIMIT_MIN, Math.max(1, Math.round(secs / 60)))
}

/** The stored limit as written, `1s` or `16m 40s`, when the minutes field can
 *  only show it rounded; null when it is a whole number of minutes. */
export function unroundedRunLimit(secs: number): string | null {
  if (secs % 60 === 0) return null
  return fmtDuration([[Math.floor(secs / 60), 'minute'], [secs % 60, 'second']], { dropZero: true })
}

/** The stored interval as written, `1m 30s` or `1h 30m 30s`, when the interval
 *  fields can only show it rounded; null when it is a whole number of minutes. */
export function unroundedInterval(secs: number): string | null {
  if (secs % 60 === 0) return null
  return fmtDuration([[Math.floor(secs / 3600), 'hour'], [Math.floor(secs / 60) % 60, 'minute'], [secs % 60, 'second']], { dropZero: true })
}

/** The interval fields a stored interval opens as. The unit is the largest one
 *  that divides `secs` evenly, not the largest one `secs` reaches: 5400 s is 90
 *  minutes, where hours would round it to 2. When none divides it (90 s), the
 *  nearest-magnitude unit shows it rounded, and buildBody leaves the stored value
 *  out of an edit while the fields still show that rounding. */
function intervalFields(secs: number) {
  const evenUnit = secs % 86400 === 0 ? 'days' as const
    : secs % 3600 === 0 ? 'hours' as const
    : secs % 60 === 0 ? 'minutes' as const
    : null
  const intUnit = evenUnit ?? (secs >= 86400 ? 'days' as const : secs >= 3600 ? 'hours' as const : 'minutes' as const)
  return { intUnit, intVal: Math.max(1, Math.round(intUnit === 'days' ? secs / 86400 : intUnit === 'hours' ? secs / 3600 : secs / 60)) }
}

/** Parse a CronJob into initial form state */
function parseJobDefaults(job?: CronJob) {
  if (!job) return { name: '', message: '', savedName: '', savedMessage: '', agent: '', model: '', channel: '', telegramTarget: '', savedTelegramTarget: '', approvalMode: '', silent: false, strictSchedule: false, waitForHostSignIn: null as boolean | null, savedWaitForHostSignIn: null as boolean | null, hideInChat: false, minimalContext: false, freshSession: false, savedFreshSession: false, chatFolderId: '', newChatPerRun: false, freshTab: false, jobKind: 'message' as JobKind, crewApiSchedule: false, schedMode: 'interval' as const, intVal: 1, intUnit: 'hours' as const, savedEverySecs: 0, weekDays: [] as number[], weekTime: '09:00', cronExpr: '', onceAt: '', savedTimeoutSecs: DEFAULT_RUN_LIMIT_SECS, timeLimitMin: runLimitMinutes(DEFAULT_RUN_LIMIT_SECS) }
  const isInterval = !!(job.every_secs || (job.schedule || '').match(/^every\s+\d+/))
  const secs = job.every_secs || (() => { const m = (job.schedule || '').match(/^every\s+(\d+)\s*([smh])/); if (!m) return 3600; return parseInt(m[1]) * (m[2] === 'h' ? 3600 : m[2] === 'm' ? 60 : 1) })()
  const { intVal, intUnit } = intervalFields(secs)
  const cronRaw = job.cron_expr || ''
  const cronParts = cronRaw.split(/\s+/)
  // Weekly mode can only represent a single plain minute/hour pair plus a day
  // set expandDow understands. A list, range, or step in the minute or hour
  // field (e.g. `0 9,12,15 * * 1-5`) must fall through to cron mode, where the
  // raw expression round-trips verbatim — parseInt would silently truncate
  // '9,12,15' to 9 and a save would drop the other run times (#8469).
  // /^\d{1,2}$/ matches cronClock's plain-field grammar in cronUtils so the
  // list view and the editor classify the same job the same way.
  const isPlainField = (s: string, max: number) => /^\d{1,2}$/.test(s) && parseInt(s, 10) <= max
  // The day-of-week field must be FULLY representable: expandDow drops
  // segments it cannot parse (`1,3-5/2` expands to just [1]), so a whole-field
  // non-empty check would still collapse the unsupported part on save. Each
  // comma segment must expand on its own, and numeric tokens must stay in
  // cron's 0-7 range — parseDowToken wraps 8 to Monday via % 7, which would
  // silently rewrite the expression.
  const isRepresentableDow = (field: string) => field.split(',').every(seg =>
    !seg.split('-').some(tok => /^\d+$/.test(tok) && parseInt(tok, 10) > 7) && expandDow(seg).length > 0)
  const isWeekly = !isInterval && cronParts.length === 5 && cronParts[4] !== '*' && cronParts[2] === '*' && cronParts[3] === '*'
    && isPlainField(cronParts[0], 59) && isPlainField(cronParts[1], 23) && isRepresentableDow(cronParts[4])
  // A one-shot job carries neither a cron expression nor an interval, and the
  // server renders its run time as "at …". The form has no editor for that time,
  // so it shows the stored text and leaves the schedule out of the save (#25898).
  const isOneShot = !isInterval && !cronRaw && /^at\s/.test(job.schedule || '')
  const schedMode = isOneShot ? 'once' as const : isInterval ? 'interval' as const : isWeekly ? 'weekly' as const : 'cron' as const
  // Read cron time and days directly (stored in job timezone, not UTC)
  let weekDays: number[] = []
  let weekTime = '09:00'
  if (isWeekly) {
    const h = parseInt(cronParts[1]), m = parseInt(cronParts[0])
    weekDays = expandDow(cronParts[4]).map(d => CRON_DOW_TO_GRID[d] || 1)
    weekTime = `${h.toString().padStart(2, '0')}:${m.toString().padStart(2, '0')}`
  }
  // Only a Telegram pin is shown; a pin on another channel is left as it is.
  const telegramTarget = job.channel_type === TELEGRAM_CHANNEL ? job.target_id || '' : ''
  const waitForHostSignIn = job.wait_for_host_sign_in === undefined ? null : job.wait_for_host_sign_in !== false
  return { name: job.name, message: job.message, savedName: job.name, savedMessage: job.message, agent: job.agent || '', model: job.model || '', channel: job.channel || '', telegramTarget, savedTelegramTarget: telegramTarget, approvalMode: job.approval_mode || '', silent: job.silent || false, strictSchedule: job.strict_schedule || false, waitForHostSignIn, savedWaitForHostSignIn: waitForHostSignIn, hideInChat: job.hide_in_chat || false, minimalContext: job.minimal_context || false, freshSession: job.persistent_session === false, savedFreshSession: job.persistent_session === false, chatFolderId: job.chat_folder_id || '', newChatPerRun: job.new_chat_per_run || false, freshTab: job.on_tab_close === 'fresh', jobKind: jobKindOf(job), crewApiSchedule: !!job.crew_api_schedule, schedMode, intVal, intUnit, savedEverySecs: isInterval ? secs : 0, weekDays, weekTime, cronExpr: cronRaw, onceAt: '', savedTimeoutSecs: job.timeout_secs || DEFAULT_RUN_LIMIT_SECS, timeLimitMin: runLimitMinutes(job.timeout_secs || DEFAULT_RUN_LIMIT_SECS) }
}

/** True when the typed cron text has the five fields the save check asks for. */
const hasFiveCronFields = (text: string) => text.trim().split(/\s+/).length === 5

type JobFormValues = ReturnType<typeof parseJobDefaults>
/** What an edit's controls were seeded from, and the zone the job opened in. */
type EditBaseline = JobFormValues & { tz: string | null }

/** Build the API body from form state. Returns null if validation fails (sets error).
 *  `baseline` makes it an edit, which sends a field only when it moved from the
 *  baseline: `PATCH /api/crons/{id}` writes every key it is sent, so a value the
 *  form opened with would undo a change made since (an agent's `cron_update`). */
function buildBody(
  f: JobFormValues,
  tz: string | null,
  setError: (e: string) => void,
  baseline?: EditBaseline,
  prefill?: CronPrefill,
): Record<string, string | number | boolean> | null {
  const isEdit = baseline !== undefined
  // Always for a new job; for an edit, only a control that moved.
  const sends = (key: keyof JobFormValues) => !baseline || f[key] !== baseline[key]
  const isLlmless = f.jobKind === 'script' || f.jobKind === 'command'
  // Script/command crons have no agent message — only the agent/message kind
  // requires one. For LLM-less jobs we omit message/agent/model/approval entirely
  // so the partial PATCH preserves the script/command binding (the update endpoint
  // does not accept script/command, so we never send them — only the fields it
  // supports: schedule, channel, silent, strict, hide-in-chat, timezone).
  if (!f.name) { setError(i18nT('components.jobForm.name_is_required')); return null }
  if (!isLlmless && !f.message) { setError(i18nT('components.jobForm.message_is_required')); return null }
  // An edit sends the name and message only when they moved. The list masks
  // every credential in both, so the form opens on the masked copy, and sending
  // it back unchanged would store the mask in place of the value.
  const body: Record<string, string | number | boolean> = {}
  if (!isEdit || f.name !== f.savedName) body.name = f.name
  if (!isLlmless) {
    if (!isEdit || f.message !== f.savedMessage) body.message = f.message
    if (sends('agent')) body.agent = f.agent
  }
  // A Crew API schedule's run reads none of these, nor the channel, Hide in chat
  // or folder below, and the update refuses a new value for any of them, so its
  // save sends none.
  const crewApi = f.crewApiSchedule
  if (!isLlmless && !crewApi) {
    // An edit sends a cleared override ("" = inherit) too, so clearing it
    // persists; create mode omits it when empty like other optional fields.
    if (isEdit ? sends('model') : f.model) body.model = f.model
    if (isEdit ? sends('approvalMode') : f.approvalMode) body.approval_mode = f.approvalMode
    // Only the agent kind has an injected context to trim. A script or command
    // job takes no agent turn, so sending this would store a flag that can
    // never do anything.
    if (sends('minimalContext')) body.minimal_context = f.minimalContext
    // Sent as false too, so turning it off persists. Only an agent job opens a
    // chat tab, which is why a script or command job never carries it.
    if (sends('newChatPerRun')) body.new_chat_per_run = f.newChatPerRun
    // Sent only when the reader chose it: a new job already defaults to one
    // session (a fresh one per run under a new chat per run), and an edit that
    // leaves the switch alone must not re-persist the job.
    if (isEdit ? (f.freshSession || f.newChatPerRun) !== f.savedFreshSession : f.freshSession) {
      body.persistent_session = !(f.freshSession || f.newChatPerRun)
    }
    if (sends('freshTab')) body.on_tab_close = f.freshTab ? 'fresh' : 'resume'
  }
  // The Slack channel and the Telegram pick are one choice of destination, and
  // the PATCH refuses a job holding both. So an edit that moved either sends the
  // whole choice, clearing the other side another writer may have stored; one
  // that moved neither sends none, so it never re-vets a destination (and never
  // fails because Telegram is offline right now).
  const telegramMoved = f.telegramTarget !== f.savedTelegramTarget
  const destinationMoved = isEdit && !crewApi && (sends('channel') || telegramMoved)
  if (!crewApi && (isEdit ? destinationMoved : f.channel)) body.channel = f.channel
  if (telegramMoved || destinationMoved) {
    body.channel_type = f.telegramTarget ? TELEGRAM_CHANNEL : ''
    body.target_id = f.telegramTarget
  }
  if (sends('silent')) body.silent = f.silent
  if (sends('strictSchedule')) body.strict_schedule = f.strictSchedule
  // Offered only where the gateway names it (an edition with a host sign-in).
  // null (the switch was never offered) reads as the default, on, so only a
  // value that differs from what is stored, or from on for a new job, is sent.
  if (f.waitForHostSignIn !== null && f.waitForHostSignIn !== (isEdit ? (f.savedWaitForHostSignIn ?? true) : true)) body.wait_for_host_sign_in = f.waitForHostSignIn
  if (!crewApi && sends('hideInChat')) body.hide_in_chat = f.hideInChat
  // Sent only when the minutes moved. The field shows whole minutes, so a limit
  // set elsewhere in seconds (the CLI, an agent) reads rounded here, and sending
  // it back unchanged would rewrite the stored value on an unrelated edit.
  if (f.timeLimitMin !== runLimitMinutes(f.savedTimeoutSecs)) body.timeout_secs = f.timeLimitMin * 60
  // "" is the real value for "do not file this job's runs", so an edit sends it
  // whenever it differs from the stored folder: omitting it when empty would make
  // clearing the picker a no-op on the PATCH and leave the job filed into a
  // folder the user just unset. A new job always sends it. The backend refuses an
  // id naming no folder, which is why the picker only ever offers folders the
  // sidebar currently has.
  //
  // A script/command job sends "" because it never gets a tab for a folder to
  // point at, and storing a setting that cannot do anything is how a setting
  // starts lying -- the same reason `minimal_context` is omitted for it.
  //
  // `hide_in_chat` is deliberately NOT in that list. It SUSPENDS filing rather
  // than cancelling it: the runtime already ignores the folder for a hidden job
  // (`cron_run_gets_tab`), so keeping the value costs nothing, and wiping it would
  // make the form's own hint false -- "turn off Hide in chat to use this" promises
  // that unchecking restores what was there, and a reader who checks the box,
  // saves, and unchecks it later would instead find the folder silently gone.
  //
  // An edit that changes the session mode names the folder too: the update clears
  // the folder when a job stops keeping its session unless the request names one.
  const chatFolderId = isLlmless ? '' : f.chatFolderId
  const sessionMoved = 'persistent_session' in body || 'new_chat_per_run' in body
  if (!crewApi && (!baseline || sessionMoved || chatFolderId !== baseline.chatFolderId)) body.chat_folder_id = chatFolderId
  // Provenance stamp, create-only: the template this job was seeded from, plus
  // the template's prompt AS IT WAS when picked (the snapshot the Schedule page
  // compares against the template's current prompt to detect a template change,
  // independent of any edit the user makes to the Message field below). The
  // PATCH endpoint does not accept either (provenance is fixed at creation), so
  // they are never sent on edit.
  if (!isEdit && prefill?.sourcePreset) {
    body.source_preset = prefill.sourcePreset
    body.source_template_prompt = prefill.sourceTemplatePrompt ?? ''
  }
  // An edit leaves the schedule out until its mode or its fields moved. While the
  // interval fields still show the stored interval as it opened, it stays as
  // stored: 90 s shows as 2 minutes, and an unrelated edit must not store 120 s.
  // The zone of a weekly pick or a cron expression counts apart from its fields:
  // an edit sends it only when it moved, and alone when only it moved, which the
  // PATCH applies to the stored expression.
  const sameDays = (a: number[], b: number[]) => [...a].sort().join() === [...b].sort().join()
  const scheduleMoved = !baseline || f.schedMode !== baseline.schedMode || (
    f.schedMode === 'once' ? false
      : f.schedMode === 'interval' ? f.intVal !== baseline.intVal || f.intUnit !== baseline.intUnit
        : f.schedMode === 'weekly' ? f.weekTime !== baseline.weekTime || !sameDays(f.weekDays, baseline.weekDays)
          : f.cronExpr.trim() !== baseline.cronExpr.trim())
  const sendsZone = tz !== null && (!baseline || tz !== baseline.tz)
  if (!scheduleMoved) {
    if ((f.schedMode === 'weekly' || f.schedMode === 'cron') && sendsZone) body.timezone = tz
    return body
  }
  if (f.schedMode === 'once') {
    // The PATCH keeps the stored run time and timezone when none is sent. A new
    // one-shot sends its wall clock as `at_time`, read in the job's zone.
    if (!isEdit) {
      // The form shows its own hint (`onceHint`) before it calls this.
      if (!f.onceAt) return null
      body.at_time = f.onceAt
      if (tz !== null) body.timezone = tz
    }
  } else if (f.schedMode === 'interval') {
    body.every = f.intVal * (f.intUnit === 'minutes' ? 60 : f.intUnit === 'hours' ? 3600 : 86400)
  } else if (f.schedMode === 'weekly') {
    if (f.weekDays.length === 0) { setError(i18nT('components.jobForm.select_at_least_one_day')); return null }
    const [h, m] = f.weekTime.split(':').map(Number)
    body.cron = `${m} ${h} * * ${f.weekDays.map(d => GRID_TO_CRON_DOW[d]).join(',')}`
    if (sendsZone) body.timezone = tz
  } else {
    const expr = f.cronExpr.trim()
    if (!hasFiveCronFields(expr)) { setError(i18nT('components.jobForm.enter_a_valid_5_field_cron_expression')); return null }
    body.cron = expr
    if (sendsZone) body.timezone = tz
  }
  return body
}

/** One row of `GET /api/models`. The payload is kiro-cli's own `--list-models`
 *  output after the backend's filtering, so nothing here is guaranteed: the
 *  current spelling is `model_name`, `name` is the legacy one, and a row that
 *  carries neither is unusable. */
type ModelRow = { model_name?: string; name?: string; display_name?: string }

interface Props {
  job?: CronJob // if provided, edit mode
  /** Seed values for a NEW job (create mode). Ignored when `job` is set. */
  prefill?: CronPrefill
  agents: KiroCrewAgent[]
  defaultAgent: string
  /** The roster fetch failed — see AgentSelector's prop of the same name. */
  rosterFailure?: { reloading: boolean; onReload: () => void }
  /** The name of the Bot `job.member_id` names. */
  botName?: string
  /** Pin the job to ONE crew: the agent field renders as a fixed value instead
   *  of a selector, and a new job's body always carries this name (an edit,
   *  only when the stored agent differs). For hosts
   *  that embed the form inside a single crew's own surface, where offering a
   *  crew picker would just be a way to file the job in the wrong place. */
  lockedAgent?: string
  /** Durable member identity, distinct from its provider template. */
  memberId?: string
  /** The memory store of the Bot `memberId` names, read by the host; a new job
   *  for that Bot may then be filed in the Bot's home folder. */
  memberStore?: string
  /** The host's own noun for the pinned identity: set it where the surface
   *  says "member" throughout (the Crew Members drawer), so the pinned-value
   *  hint speaks the reader's noun. Left unset, the hint keeps "crew" — the
   *  crew editor's own word. Deliberately a HOST flag rather than derived
   *  from `memberId`: every crew passes `memberId` for identity, so deriving
   *  flipped the crew editor's wording to "member" for plain agents. */
  memberNoun?: boolean
  /** The pinned-value hint, written by the host, for a surface whose noun is
   *  neither "crew" nor "member" — the crewmate Profile card's pushed New
   *  schedule page says "crewmate" throughout. Wins over `memberNoun`. */
  lockedAgentHint?: string
  providerAgent?: string
  onSaved: () => void
  /** Vertical layout for side panel, horizontal for inline create */
  layout?: 'vertical' | 'horizontal'
  /** If true, the component won't render its own submit button (parent renders it) */
  externalSubmit?: boolean
  /** Ref callback — parent can call this to trigger submit */
  submitRef?: React.MutableRefObject<(() => void) | null>
  /** Called when saving state changes */
  onSavingChange?: (saving: boolean) => void
  /** A submit that FAILED, reported outward as well as rendered inline. The
   *  inline error is invisible to a host that has already unmounted this form —
   *  which is exactly the case worth reporting, since the user was told the save
   *  might still land and would otherwise never learn what happened.
   *
   *  `confirmed` says whether the failure is a VERDICT or an unknown. The server
   *  answering (any HTTP status) means it decided, so the schedule was not
   *  created. A request that never got an answer — the connection dropped, the
   *  tab went offline — proves nothing: the POST may well have been applied, and
   *  a host that reports "wasn't created" there states as fact something it
   *  cannot know. Validation refusals do not come through here at all: the form
   *  is on screen for those, so its own message is the right surface.
   *
   *  `jobName` is the name the user typed, so a host reporting the failure away
   *  from this form can say WHICH schedule it was — a member can have several
   *  in flight. Always supplied: the name is validated non-empty before the
   *  request is ever sent.
   *
   *  `report` is the failed request's own report: a localized `message` no longer
   *  matches it, so a host that offers the agent hand-off passes it on. */
  onSubmitError?: (message: string, confirmed: boolean, jobName?: string, report?: ErrorReport) => void
  /** Called when the form's TOUCHED state changes: true once any field has
   *  diverged from its initial value, false when they all match again (or
   *  after a successful create resets them). Hosts that guard destruction
   *  paths key on this rather than on mere open-ness, so looking at an empty
   *  form and backing out never triggers a "your typed work will be lost"
   *  confirm about work that does not exist. */
  onDirtyChange?: (dirty: boolean) => void
}

export default function JobForm({ job, prefill, agents, defaultAgent, rosterFailure, botName, lockedAgent, memberId, memberStore, memberNoun, lockedAgentHint, providerAgent, onSaved, layout = 'horizontal', externalSubmit, submitRef, onSavingChange, onSubmitError, onDirtyChange }: Props) {
  // "" and undefined both mean unlocked, so render and submit share one truth.
  const boundMember = job?.member_id || memberId
  const privateMember = !!boundMember && boundMember !== 'default'
  const locked = boundMember || lockedAgent || undefined
  const defaults = parseJobDefaults(job)
  // In create mode (no job), a preset can seed the prompt + schedule fields.
  // Edit mode always reflects the job as-stored and ignores any prefill.
  const [init] = useState(!job && prefill
    ? {
      ...defaults,
      name: prefill.name,
      message: prefill.message,
      schedMode: prefill.schedMode,
      intVal: prefill.intVal ?? defaults.intVal,
      intUnit: prefill.intUnit ?? defaults.intUnit,
      weekDays: prefill.weekDays ?? defaults.weekDays,
      weekTime: prefill.weekTime ?? defaults.weekTime,
      cronExpr: prefill.cronExpr ?? defaults.cronExpr,
      silent: prefill.silent ?? defaults.silent,
    }
    : defaults)
  const [name, setName] = useState(init.name)
  const [msg, setMsg] = useState(init.message)
  // What the two fields opened with, held like the Telegram pick: `job` is
  // re-fetched under an open form, and an edit sends a field only when it moved.
  const [savedName] = useState(defaults.savedName)
  const [savedMessage] = useState(defaults.savedMessage)
  // The whole job as the form opened it, held the same way: an edit's save sends
  // only the controls that moved from it (buildBody's `baseline`).
  const [opened] = useState(defaults)
  const [agent, setAgent] = useState(defaults.agent)
  // "Runs as" (#18772): a job either opens a new session on a custom agent (a
  // template) or is a crewmate's own schedule. The Schedule page's roster holds
  // both kinds, so the switch picks the kind and the picker lists only that
  // kind. A crewmate pick still goes out as `agent`; the create endpoint turns
  // it into `member_id`. Hidden where the host pins the agent, and on a roster
  // that does not say which row is which. A job never changes kind, and a
  // crewmate job carries `member_id`, which pins it above (`locked`), so a job
  // that reaches the switch in edit mode is a custom-agent job: the switch is
  // held there. The kind is read from `member_id`, never from `agent`, which
  // the backend empties for a crewmate job.
  const showRunsAs = !locked && agents.some(a => a.selection_kind)
  // Only a crewmate with its own memory: `split_cron_agent_member` makes a
  // crewmate job only for a name with a `member_id`, which exists only with
  // member memory. The stock `default` crew (shared memory) would be saved as
  // a custom-agent job, so it is not offered here.
  const crewmates = useMemo(
    () => agents.filter(a => runsAsOf(a) === 'member' && a.memory_store !== 'default'),
    [agents],
  )
  const templates = useMemo(() => agents.filter(a => runsAsOf(a) === 'template'), [agents])
  const [pickedRunsAs, setPickedRunsAs] = useState<RunsAs>('template')
  const runsAs: RunsAs = job ? 'template' : pickedRunsAs
  // An older job can name a crewmate in `agent` with no `member_id`; it runs as
  // a template, so it edits here, and its own row stays pickable.
  const templatesWithStored = useMemo(() => {
    const stored = job && !templates.some(a => a.name === defaults.agent)
      ? agents.find(a => a.name === defaults.agent)
      : undefined
    return stored ? [...templates, stored] : templates
  }, [job, templates, agents, defaults.agent])
  const changeRunsAs = (next: RunsAs) => {
    // SegmentedControl reports a click on the selected option too; that is no
    // change, so it must not reset the pick.
    if (next === runsAs) return
    setPickedRunsAs(next)
    // '' means the default custom agent; a crewmate job always names one.
    setAgent(next === 'member' ? (crewmates[0]?.name ?? '') : '')
  }
  const runsAsLayoutId = useId()
  const [model, setModel] = useState(defaults.model)
  // Under ['available-models'], so every re-read of the model lists (a session spawn,
  // `models_changed`, a harness switch, a sign-in) re-reads this one with them.
  const { data: modelList = [] } = useQuery<{ name: string; description?: string }[]>({
    queryKey: ['available-models', 'job-form'],
    queryFn: async () => {
      const m = await api.models()
      // A row carrying neither spelling is dropped, not mapped to '': '' is
      // this form's own value for "inherit" (the `clearLabel` row, see
      // `modelOptions` below), so aliasing an unusable row onto it would render
      // a second, duplicate inherit option that silently clears the override.
      if (!Array.isArray(m)) return []
      return m.flatMap((x: ModelRow) => {
        const name = x.model_name || x.name
        return name ? [{ name, description: x.display_name || '' }] : []
      })
    },
  })
  const [channel, setChannel] = useState(defaults.channel)
  const [telegramTarget, setTelegramTarget] = useState(defaults.telegramTarget)
  // Captured once, like `initialAutoPause`: a refresh must not turn an untouched pick into an edit.
  const [initialTelegramTarget] = useState(defaults.telegramTarget)
  // A job has one pinned destination, so filling either field empties the other.
  const pickChannel = (value: string) => { setChannel(value); if (value) setTelegramTarget('') }
  const pickTelegram = (targetId: string) => { setTelegramTarget(targetId); if (targetId) setChannel('') }
  const [approvalMode, setApprovalMode] = useState(defaults.approvalMode)
  const [silent, setSilent] = useState(init.silent)
  const [strictSchedule, setStrictSchedule] = useState(defaults.strictSchedule)
  const [waitForHostSignIn, setWaitForHostSignIn] = useState(defaults.waitForHostSignIn)
  const [savedWaitForHostSignIn] = useState(defaults.waitForHostSignIn)
  const [hideInChat, setHideInChat] = useState(defaults.hideInChat)
  const [minimalContext, setMinimalContext] = useState(defaults.minimalContext)
  const [freshSession, setFreshSession] = useState(defaults.freshSession)
  const [newChatChoice, setNewChatPerRun] = useState(defaults.newChatPerRun)
  const [chatFolderId, setChatFolderId] = useState(defaults.chatFolderId)
  // The stored values the two switches and the folder were seeded from: an edit
  // sends Fresh session only when it moved. Like `timeLimitBase`, they follow a
  // `job` re-fetched while the form is open, and an untouched control follows
  // too, each on its own.
  const [stored, setStored] = useState(defaults)
  if (defaults.freshSession !== stored.freshSession || defaults.newChatPerRun !== stored.newChatPerRun || defaults.chatFolderId !== stored.chatFolderId) {
    if (newChatChoice === stored.newChatPerRun) setNewChatPerRun(defaults.newChatPerRun)
    if (freshSession === stored.freshSession) setFreshSession(defaults.freshSession)
    if (chatFolderId === stored.chatFolderId) setChatFolderId(defaults.chatFolderId)
    setStored(defaults)
  }
  // What one switch implies for the other is derived, never written into the
  // other's choice: undoing the first would then save a value nobody picked.
  // One session picked here (fresh turned off) keeps a new chat per run off, and
  // a new chat per run keeps a fresh session on.
  const newChatPerRun = newChatChoice && (freshSession || !stored.freshSession)
  const runsFresh = freshSession || newChatPerRun
  const [freshTab, setFreshTab] = useState(defaults.freshTab)
  // Edit-only, and only when the gateway reports the job's limit: without the
  // stored value the field would show a guess, and saving it would write that
  // guess back. Held as the typed text so the input can be emptied mid-edit.
  const showAutoPause = !!job && typeof job.auto_pause_after_failures === 'number'
  // The baseline is captured once, when the form opens. A crons refresh can
  // hand this same mounted form a newer `job` (another tab saved a new limit);
  // recomputing the baseline from it would make the untouched field look
  // changed and send the stale value back over the saved one.
  const [initialAutoPause] = useState(() => (showAutoPause ? String(job?.auto_pause_after_failures) : ''))
  const [autoPause, setAutoPause] = useState(initialAutoPause)
  // A validation hint, not an error: nothing failed, the form's own check
  // stopped the save. Kept apart from `error` so it is never shown through
  // ErrorNotice (errors-use-error-notice).
  const [autoPauseHint, setAutoPauseHint] = useState('')
  // A saved limit acts when a later failure is counted and never pauses on Save. When
  // an enabled job's streak already reached a typed limit that Save would send (a
  // whole number from 1 to AUTO_PAUSE_MAX), the note says that, unless a run succeeds
  // first, its next counted failure pauses it. An agent job's note adds that a failure
  // needing a new sign-in never auto-pauses; command and script jobs never fail that way.
  const typedAutoPause = Number(autoPause.trim())
  const autoPauseAtNextFailure = !!job?.enabled && autoPause.trim() !== initialAutoPause &&
    typedAutoPause !== job?.auto_pause_after_failures &&
    Number.isInteger(typedAutoPause) && typedAutoPause >= 1 && typedAutoPause <= AUTO_PAUSE_MAX &&
    typedAutoPause <= (job?.consecutive_failures ?? 0)
  const showAlertAfter = !!job && typeof job.alert_after_failures === 'number'
  const [initialAlertAfter] = useState(() => (showAlertAfter ? String(job?.alert_after_failures) : ''))
  const [alertAfter, setAlertAfter] = useState(initialAlertAfter)
  const [alertAfterHint, setAlertAfterHint] = useState('')
  // The limit the field was seeded from, held in state rather than read off
  // `defaults`: `job` is re-fetched while the form is open (another tab's save,
  // a window refocus), and comparing the stale field against the NEW stored
  // value would read as an edit and send the old limit back on an unrelated save.
  const [timeLimitBase, setTimeLimitBase] = useState(defaults.savedTimeoutSecs)
  // The raw text, so the field can be cleared and retyped; it is clamped on blur.
  const [timeLimitText, setTimeLimitText] = useState(String(defaults.timeLimitMin))
  // The whole text, as the number input means it: parseInt would read '1e2'
  // (100) as 1. Empty is a draft, not a value.
  const parsedLimit = timeLimitText.trim() === '' ? NaN : Number(timeLimitText)
  const timeLimitMin = Number.isNaN(parsedLimit)
    ? runLimitMinutes(timeLimitBase)
    : Math.min(MAX_RUN_LIMIT_MIN, Math.max(1, Math.round(parsedLimit)))
  if (defaults.savedTimeoutSecs !== timeLimitBase) {
    // The stored limit moved under the form. An untouched field follows it; an
    // edited one keeps the user's value, which is then compared to the new one.
    if (timeLimitMin === runLimitMinutes(timeLimitBase)) setTimeLimitText(String(runLimitMinutes(defaults.savedTimeoutSecs)))
    setTimeLimitBase(defaults.savedTimeoutSecs)
  }
  const [schedMode, setSchedMode] = useState(init.schedMode)
  const [intVal, setIntVal] = useState(init.intVal)
  const [intUnit, setIntUnit] = useState(init.intUnit)
  const [weekDays, setWeekDays] = useState(init.weekDays)
  const [weekTime, setWeekTime] = useState(init.weekTime)
  // null = the picker was never touched on a job with no zone of its own: no
  // `timezone` is sent, so a new job takes the default zone and an edit keeps
  // the job's empty zone instead of pinning whatever the picker displayed.
  const [initialTz] = useState<string | null>(() => job?.timezone || null)
  const [tz, setTz] = useState(initialTz)
  const { data: zones, error: zonesError } = useQuery(cronZonesQuery)
  // Until the server names the default, an untouched picker says "Default zone"
  // rather than guessing Local: a configured zone would make that guess wrong.
  const shownTz = tz ?? zones?.defaultTz ?? DEFAULT_ZONE_CHOICE
  const [cronExpr, setCronExpr] = useState(init.cronExpr)
  const [onceAt, setOnceAt] = useState(init.onceAt)
  // A validation hint, not an error, like `autoPauseHint`.
  const [onceHint, setOnceHint] = useState('')
  // Touched = any field diverged from what the form OPENED with. Compared
  // against `init`, held as the form opened (`job` is re-fetched under it), so a
  // value typed and then typed back reads as untouched again — the same rule
  // the crew editor's own dirtyPanes uses. tz is the picked zone, never the
  // default `shownTz` displays, so a default that loads late is not an edit.
  // Reported through an effect keyed on the recomputed boolean, so hosts only
  // hear about EDGES, not every keystroke.
  const dirty =
    name !== init.name || msg !== init.message ||
    agent !== init.agent || model !== init.model ||
    channel !== init.channel || telegramTarget !== initialTelegramTarget ||
    approvalMode !== init.approvalMode ||
    silent !== init.silent || strictSchedule !== init.strictSchedule || (waitForHostSignIn ?? true) !== (savedWaitForHostSignIn ?? true) ||
    hideInChat !== init.hideInChat || schedMode !== init.schedMode ||
    minimalContext !== init.minimalContext || freshSession !== stored.freshSession ||
    chatFolderId !== defaults.chatFolderId || newChatPerRun !== defaults.newChatPerRun ||
    freshTab !== init.freshTab ||
    autoPause !== initialAutoPause || alertAfter !== initialAlertAfter || tz !== initialTz ||
    timeLimitMin !== runLimitMinutes(timeLimitBase) ||
    intVal !== init.intVal || intUnit !== init.intUnit ||
    weekTime !== init.weekTime || cronExpr !== init.cronExpr || onceAt !== init.onceAt ||
    weekDays.length !== init.weekDays.length || weekDays.some((d, i) => d !== init.weekDays[i])
  const dirtyChangeRef = useRef(onDirtyChange)
  dirtyChangeRef.current = onDirtyChange
  useEffect(() => { dirtyChangeRef.current?.(dirty) }, [dirty])
  // Unmount clears the flag for the same reason CrewWakeSection's own
  // cleanup does: the work no longer exists, so no host may keep gating on it.
  useEffect(() => () => { dirtyChangeRef.current?.(false) }, [])
  const [error, setErrorState] = useState('')
  // When the submit control lives in a host's header (`externalSubmit`) the
  // form can be taller than its pane, so a failed submit's notice — rendered
  // at the form's bottom — lands below the fold and the click looks like a
  // dead button. Bring the notice to the failed click, whichever layout. The
  // tick makes a REPEATED identical failure scroll again (batching collapses
  // `setError('')` + same message into no state change); the optional call
  // guards jsdom, which has no scrollIntoView.
  const errorRef = useRef<HTMLDivElement | null>(null)
  const [errorTick, setErrorTick] = useState(0)
  // The gateway's own text, shown muted under a localized `error` that replaced it.
  const [gatewayText, setGatewayText] = useState('')
  // True while `error` is the form's own validation hint: no request was sent.
  const [isHint, setIsHint] = useState(false)
  const setError = (e: string, cause?: unknown) => {
    setErrorState(e)
    setIsHint(false)
    setGatewayText(cause instanceof ApiError && cause.message !== e ? cause.message : '')
    if (e) setErrorTick(t => t + 1)
  }
  // A "required" refusal is stale once its field has a value, so typing clears
  // it rather than leaving it on screen until the next submit.
  const editRequired = (set: (v: string) => void, key: string) => (value: string) => {
    set(value)
    if (value && error === i18nT(key)) setError('')
  }
  // A schedule refusal is stale once the schedule is fixed, or once the mode it
  // was about is no longer shown.
  const clearScheduleError = (key: string) => {
    if (error === i18nT(key)) setError('')
  }
  const clearModeErrors = () => {
    clearScheduleError('components.jobForm.select_at_least_one_day')
    clearScheduleError('components.jobForm.enter_a_valid_5_field_cron_expression')
  }
  const editName = editRequired(setName, 'components.jobForm.name_is_required')
  const editMsg = editRequired(setMsg, 'components.jobForm.message_is_required')
  useEffect(() => {
    if (error) errorRef.current?.scrollIntoView?.({ block: 'nearest' })
  }, [error, errorTick])
  const [saving, setSavingState] = useState(false)
  const setSaving = (v: boolean) => { setSavingState(v); onSavingChange?.(v) }

  // Execution kind is fixed by the job being edited (script/command/message);
  // the create form has no job, so it is always the agent-message kind.
  const jobKind = defaults.jobKind
  // The wait switch: an agent job on an edition with a host sign-in. A stored job
  // says so by carrying the field; a new one by the board's `host_sign_in`. A new
  // job left alone sends nothing and waits, as the gateway's default does.
  const waitSwitchShown = jobKind === 'message' && (waitForHostSignIn !== null || (!job && zones?.hostSignIn === true))
  const isLlmless = jobKind === 'script' || jobKind === 'command'
  // A Crew API schedule runs as that API's own turn, which reads none of the chat,
  // model, approval, minimal-context or channel settings, so the form leaves them out.
  const crewApiSchedule = defaults.crewApiSchedule
  const offersAgentSettings = !isLlmless && !crewApiSchedule
  // A reminder is delivered as written and starts no session to choose.
  const offersFreshSession = offersAgentSettings && !job?.notify_only
  // The store refuses a new chat per run on a job that runs a sequence of agents. A
  // reminder that has it stored keeps the switch: on, it refuses a faster schedule.
  const offersNewChatPerRun = (offersFreshSession || (offersAgentSettings && !!job?.new_chat_per_run)) && (job?.agent_sequence ?? []).length <= 1

  // Recomputed as the prompt is typed, which is why it is a local regex pass
  // and not a round trip. Reads minimalContext too, so the hint stops once the
  // reader has acted on it.
  const advice = useMemo(() => privateMember ? 'none' : adviseCronMode(msg, minimalContext), [msg, minimalContext, privateMember])

  /** The sidebar's own folder tree, for the "file runs in" picker.
   *
   *  Read through the shared `['chat-folders']` query key the sidebar already
   *  owns, so opening this form costs no extra request when the sidebar is
   *  mounted (which is the ordinary case) and one when it is not. A folder
   *  created or renamed while the form is open arrives through the same cache
   *  invalidation the sidebar listens to. */
  const {
    data: chatFolders = [],
    isError: chatFoldersFailed,
    isSuccess: chatFoldersLoaded,
    refetch: refetchChatFolders,
  } = useQuery<ChatFolder[]>({
    queryKey: ['chat-folders'],
    queryFn: () => api.chatFolders(),
    enabled: !isLlmless,
  })
  /** Held here rather than read off `isFetching`: a query with no data goes back
   *  to `pending` while it refetches, so `isError` drops and the notice would
   *  vanish mid-retry, leaving nothing on screen to say a retry is happening.
   *  Same shape as `rosterFailure.reloading`, which the parent holds for the
   *  agent roster's retry above. */
  const [chatFoldersRetrying, setChatFoldersRetrying] = useState(false)
  const retryChatFolders = () => {
    setChatFoldersRetrying(true)
    void refetchChatFolders().finally(() => setChatFoldersRetrying(false))
  }
  const chatFoldersFailure = chatFoldersFailed || chatFoldersRetrying
  /** A job may name a folder that has since been deleted -- the backend treats a
   *  dangling id as "not filed" rather than failing the run. Showing the picker
   *  as empty in that state would be accurate, so it is left to resolve to the
   *  clear row: re-saving then clears the stale id, which is the outcome the
   *  reader is looking at the form to get.
   *
   *  `orderFoldersWithPaths` is the sidebar's own ordering helper, shared with the
   *  move-to-folder submenu and the launcher's folder rows, so this picker lists
   *  folders in the order and with the ancestry labels the reader already knows --
   *  and a fix to either (a cycle guard, a non-string name off disk) reaches all
   *  of them at once.
   *
   *  A mate's home and the folders inside it are left out: they hold only that
   *  mate's sessions, so the save would be refused. The one exception is the
   *  home of the Bot the job runs as, whose store the save route lets in. The
   *  job's own saved folder stays listed, so an existing value is still shown
   *  as it is. */
  const { mode: folderSortMode, error: folderSortError } = useFolderSortMode()
  const savedChatFolderId = job?.chat_folder_id || ''
  const botStore = job
    ? (job.member_id && job.memory_store) || ''
    : privateMember
      ? memberStore || ''
      : runsAs === 'member' ? crewmates.find(a => a.name === agent)?.memory_store || '' : ''
  const folderOptions = useMemo(() => {
    const ordered = orderFoldersWithPaths(chatFolders, folderSortMode).filter(f => {
      const home = mateHomeOf(f.folder, chatFolders)
      return f.folder.id === savedChatFolderId || !home || (!!botStore && home.owner_app === `member:${botStore}`)
    })
    return { values: ordered.map(f => f.folder.id), labels: ordered.map(f => f.path) }
  }, [chatFolders, folderSortMode, savedChatFolderId, botStore])
  /** `hide_in_chat` is the explicit "this job gets no tab" opt-out, and a run with
   *  no tab has nothing to file -- so with it on the picker cannot do anything.
   *  Saying that and refusing input beats accepting a setting whose only
   *  observable effect would be a folder that never fills up.
   *
   *  The stored folder is KEPT while the flag is on, not wiped: the runtime already
   *  ignores it, so suspending the setting costs nothing, and the hint says
   *  "turn off Hide in chat to use this" -- which would be a lie if unchecking
   *  came back to an empty picker. */
  /** A job has a tab to file when it keeps one session or starts each run in a
   *  new chat (each run's newly opened tab is filed). A job on a fresh session
   *  each run (`persistent_session=false`) with the switch off opens no tab, so
   *  the backend refuses a folder on it at save time; saying so here is cheaper
   *  than a 400 under Save. */
  const plainStateless = freshSession && !newChatPerRun
  const chatFolderUnavailable = hideInChat || plainStateless
  /** Which reason the picker is refusing input, or what filing does for this job.
   *  A job with no tab to file is named first: its save drops the folder, so the
   *  Hide in chat hint's "the folder you pick is kept" would not hold for it. */
  const chatFolderHint = plainStateless
    ? i18nT('components.jobForm.chat_folder_needs_persistent_session')
    : hideInChat
      ? i18nT('components.jobForm.chat_folder_hidden_in_chat')
      : newChatPerRun
        ? i18nT('components.jobForm.chat_folder_new_chat_per_run')
        : i18nT('components.jobForm.chat_folder_description')
  /** `new_chat_per_run` needs a fresh session per run. Checking it on a new job
   *  makes the job stateless; an existing job that keeps one session is refused
   *  until "Fresh session each run" is on, rather than silently turned stateless
   *  by a save. Under Hide in chat no run opens a tab at all. */
  const keepsOneSession = !!job && !runsFresh
  const newChatPerRunUnavailable = hideInChat || keepsOneSession
  const newChatPerRunHint = hideInChat
    ? i18nT('components.jobForm.new_chat_per_run_hidden_in_chat')
    : keepsOneSession
      ? i18nT('components.jobForm.new_chat_per_run_keeps_one_session')
      : i18nT('components.jobForm.new_chat_per_run_description')
  /** A new chat per run already starts each run on a fresh session, so while it
   *  is on this switch reads on and takes no input, and the row says why. */
  const freshSessionDescription = i18nT(newChatPerRun ? 'components.jobForm.fresh_session_per_run_new_chat' : 'components.jobForm.fresh_session_per_run_description')
  const freshSessionHint = newChatPerRun ? undefined : i18nT('components.jobForm.fresh_session_per_run_hint')
  /** `on_tab_close` acts on the job's own tab: a job hidden in chat, starting
   *  a new chat per run, or on a fresh session every run has none to reopen.
   *  The no-tab cause is named first: turning Hide in chat off would not lift it. */
  const freshTabNoTab = runsFresh
  const freshTabUnavailable = hideInChat || freshTabNoTab
  const freshTabHint = freshTabNoTab
    ? i18nT('components.jobForm.fresh_tab_after_close_no_tab')
    : hideInChat
      ? i18nT('components.jobForm.fresh_tab_after_close_hidden_in_chat')
      : i18nT('components.jobForm.fresh_tab_after_close_description')
  /** The job's saved folder has been DELETED since it was saved (the list loaded,
   *  and does not offer that id).
   *
   *  The backend treats a dangling id as "not filed" at run time, but REFUSES one
   *  at save time -- so left in state it would ride along on the next unrelated
   *  edit and turn a rename into a 400 the reader cannot act on. The trigger
   *  already reads "Do not file runs" in this state, because `SimpleSelect` falls
   *  back to `clearLabel` for a value it has no option for, so submitting `''`
   *  makes the request agree with what the reader is looking at. Gated on a
   *  SUCCESSFUL load: while the fetch is in flight or failed, every id looks
   *  missing, and clearing on that would unfile a job for being offline. */
  const savedFolderIsGone =
    !!chatFolderId && chatFoldersLoaded && !folderOptions.values.includes(chatFolderId)
  // The store refuses a folder on a job left with no tab to file, and clears it
  // when a filed job's new chat per run goes off. The picked folder stays in
  // state, so turning the switch back on shows it again.
  const submittedChatFolderId = savedFolderIsGone || plainStateless ? '' : chatFolderId

  /** Model-override rows as the two parallel arrays `SimpleSelect` takes.
   *
   *  "" (inherit) is the `clearLabel` row rather than an option, so `options`
   *  holds only real model names. A model already saved on the job that the
   *  backend no longer advertises is prepended — same position the old
   *  `<option>` held — so an existing override never silently disappears from
   *  the picker. Both layouts render this list, so it is built once. */
  const modelOptions = useMemo(() => {
    const values = modelList.map(m => m.name)
    const labels = modelList.map(m => m.description || m.name)
    if (model && !values.includes(model)) { values.unshift(model); labels.unshift(model) }
    return { values, labels }
  }, [modelList, model])

  /** The run time limit, in minutes: the whole run's budget (`timeout_secs`),
   *  after which the run is stopped and reported as timed out. One control for
   *  both layouts. The horizontal row has no field headings, so there it carries
   *  its own label, as its checkbox neighbours do. A stored limit that is not a
   *  whole number of minutes is named beside the field while the field still
   *  holds its rounding, since saving then keeps the stored value. */
  const unroundedLimit = timeLimitMin === runLimitMinutes(timeLimitBase) ? unroundedRunLimit(timeLimitBase) : null
  const timeLimitInput = (width: number, labelled = false) => (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      {labelled && <label htmlFor="jobform-time-limit" className="text-muted text-[13px]">{i18nT('components.jobForm.time_limit')}</label>}
      <Input
        id="jobform-time-limit"
        type="number"
        min={1}
        max={MAX_RUN_LIMIT_MIN}
        style={{ flex: `0 0 ${width}px`, width }}
        aria-label={i18nT('components.jobForm.time_limit_minutes')}
        title={i18nT('components.jobForm.time_limit_description')}
        aria-describedby={unroundedLimit ? 'jobform-time-limit-unrounded' : undefined}
        value={timeLimitText}
        onChange={e => setTimeLimitText(e.target.value)}
        onBlur={() => setTimeLimitText(String(timeLimitMin))}
      />
      <span className="text-muted text-[13px]">{i18nT('components.jobForm.minutes')}</span>
      {unroundedLimit && (
        <span id="jobform-time-limit-unrounded" className="text-[11px] text-muted">
          {i18nT('components.jobForm.time_limit_unrounded', { limit: unroundedLimit })}
        </span>
      )}
    </span>
  )

  /** The stored interval as written, beside the interval fields while they still
   *  show it rounded as the form opened it, since saving then leaves it as stored.
   *  Not shown once a refresh brings another interval: the fields no longer show it. */
  const openedEvery = intervalFields(opened.savedEverySecs)
  const unroundedEvery = defaults.savedEverySecs === opened.savedEverySecs && intVal === openedEvery.intVal && intUnit === openedEvery.intUnit ? unroundedInterval(opened.savedEverySecs) : null

  const submit = async () => {
    setError(''); setSaving(true)
    if (!job && schedMode === 'once' && !onceAt) {
      setOnceHint(i18nT('components.jobForm.pick_a_run_time'))
      setSaving(false)
      return
    }
    const f = { name, message: msg, savedName, savedMessage, agent: locked ?? agent, model, channel, telegramTarget, savedTelegramTarget: initialTelegramTarget, approvalMode, silent, strictSchedule, waitForHostSignIn, savedWaitForHostSignIn, hideInChat, minimalContext, freshSession, savedFreshSession: stored.freshSession, chatFolderId: submittedChatFolderId, newChatPerRun, freshTab, jobKind, crewApiSchedule, schedMode, intVal, intUnit, savedEverySecs: defaults.savedEverySecs, weekDays, weekTime, cronExpr, onceAt, savedTimeoutSecs: timeLimitBase, timeLimitMin }
    // The switches and the folder that follow a re-fetched `job` are compared
    // against what they follow (`stored`), as Fresh session already is. A
    // member's job carries its identity in `agent` here and sends its template
    // from the member block below, so that field never moves.
    const baseline = job && { ...opened, agent: privateMember ? f.agent : opened.agent, newChatPerRun: stored.newChatPerRun, chatFolderId: stored.chatFolderId, tz: initialTz }
    const body = buildBody(f, tz, e => { setError(e); setIsHint(true) }, baseline, job ? undefined : prefill)
    if (!body) { setSaving(false); return }
    // Sent only when changed, so an unrelated edit never rewrites the limit
    // (and never writes an audit row for a value nobody touched).
    if (showAutoPause && autoPause.trim() !== initialAutoPause) {
      const limit = Number(autoPause.trim())
      if (autoPause.trim() === '' || !Number.isInteger(limit) || limit < 0 || limit > AUTO_PAUSE_MAX) {
        setAutoPauseHint(i18nT('components.jobForm.auto_pause_after_failures_invalid'))
        setSaving(false)
        return
      }
      if (limit !== job?.auto_pause_after_failures) body.auto_pause_after_failures = limit
    }
    if (showAlertAfter && alertAfter.trim() !== initialAlertAfter) {
      const limit = Number(alertAfter.trim())
      if (alertAfter.trim() === '' || !Number.isInteger(limit) || limit < 1 || limit > AUTO_PAUSE_MAX) {
        setAlertAfterHint(i18nT('components.jobForm.alert_after_failures_invalid'))
        setSaving(false)
        return
      }
      if (limit !== job?.alert_after_failures) body.alert_after_failures = limit
    }
    if (privateMember && !isLlmless) {
      // Keyed on `privateMember`, not on `boundMember`, and BOTH lines depend on
      // it. The backend refuses `member_id: "default"` as a V1 identity, so the
      // rule lives here rather than in each host — `CrewWakeSection.tsx` was
      // spelling `crew === 'default' ? undefined : crew` to avoid it, and this
      // diff removes that one site rather than adding a second copy of it.
      // The `agent` override belongs to the same condition: for a real member,
      // `agent` carries the provider TEMPLATE while `member_id` carries identity,
      // but the default crew is not a member — overriding its `agent` from
      // "default" to the template would break the attribution `wakesCrew` reads,
      // and its schedule would vanish from the pane that created it.
      // An edit sends either only when it moved, like the fields above.
      const memberAgent = providerAgent || job?.agent || ''
      if (!job || boundMember !== job.member_id) body.member_id = boundMember
      if (!job || memberAgent !== (job.agent || '')) body.agent = memberAgent
    }
    // An edit that moved nothing has nothing to write, and the PATCH refuses an
    // empty body ("no fields to update"), so it ends as a save that changed nothing.
    if (job && Object.keys(body).length === 0) { setSaving(false); onSaved(); return }
    try {
      // `confirmed` rides with the message rather than being inferred later: only
      // here is it still known what the server said. A 4xx is a DECISION about
      // this request, so the schedule was not created. A 5xx is not: a proxy or
      // gateway error can be raised before the app ever saw the POST, or after it
      // applied it and the response was lost. Anything without a status (a dropped
      // connection, an offline tab) reached no verdict either.
      const res = job
        ? await api.updateCron(job.id, body)
        : await api.createCron(body).catch((e: unknown) => ({
          error: fieldRefusalText(e) ?? (e instanceof Error ? e.message : String(e)),
          errorConfirmed: e instanceof ApiError && e.status >= 400 && e.status < 500,
          report: reportForError(e),
          cause: e,
        }))
      if (res.error) {
        setError(res.error, 'cause' in res ? res.cause : undefined)
        onSubmitError?.(res.error, 'errorConfirmed' in res ? !!res.errorConfirmed : true, f.name, 'report' in res ? res.report : undefined)
        setSaving(false)
        return
      }
      if (!job) { setName(''); setMsg(''); setWeekDays([]); setIntVal(1); setChannel(''); setTelegramTarget(''); setModel(''); setApprovalMode(''); setSilent(false); setStrictSchedule(false); setHideInChat(false); setMinimalContext(false); setChatFolderId(''); setFreshSession(false); setNewChatPerRun(false); setFreshTab(false) }
      // Cleared BEFORE onSaved, so `onSavingChange` is symmetric: it reports
      // false on EVERY outcome, not only on failure. An asymmetric version made
      // the flag a host's problem to unlearn — a host that lifts it out of its
      // own dialog (to refuse a dismissal mid-save, say) never heard about
      // success, so one successful save left it stuck saving forever. Ordering
      // matters: onSaved typically unmounts this form, so a clear after it
      // would not run.
      setSaving(false)
      onSaved()
    } catch (e: unknown) {
      const refusal = fieldRefusalText(e)
      const msg = refusal ?? i18nT('components.jobForm.failed_to_save')
      // Reached only when the call threw past the inner handler. Same rule as
      // above: a 4xx is the server deciding, a 5xx or a transport failure is not.
      const decided = e instanceof ApiError && e.status >= 400 && e.status < 500
      // The host shows this after the form is gone, so it gets the server's reason.
      setError(msg, e); onSubmitError?.(refusal ?? (e instanceof Error ? e.message : msg), decided, f.name, reportForError(e)); setSaving(false)
    }
  }

  const toggleDay = (d: number) => {
    setWeekDays(prev => prev.includes(d) ? prev.filter(x => x !== d) : [...prev, d].sort())
    if (!weekDays.includes(d)) clearScheduleError('components.jobForm.select_at_least_one_day')
  }

  // Expose submit to parent via ref
  if (submitRef) submitRef.current = submit

  const vertical = layout === 'vertical'
  const pickedCrewmate = crewmates.find(a => a.name === agent)
  const runsAsField = showRunsAs ? (
    <div className="flex flex-col gap-1">
      <SegmentedControl<RunsAs>
        segments={[
          {
            key: 'template',
            label: i18nT('components.jobForm.runs_as_custom_agent'),
          },
          {
            key: 'member',
            label: i18nT('components.jobForm.runs_as_crewmate'),
            disabled: !!job || crewmates.length === 0,
          },
        ]}
        value={runsAs}
        onChange={changeRunsAs}
        ariaLabel={i18nT('components.jobForm.runs_as')}
        layoutId={runsAsLayoutId}
        collapse={false}
        wrap="hug"
      />
      <span className="text-[11px] text-muted">
        {runsAs === 'member'
          ? i18nT('components.jobForm.runs_as_crewmate_hint', { name: pickedCrewmate ? crewDisplayName(pickedCrewmate) : agent })
          : i18nT('components.jobForm.runs_as_custom_agent_hint')}
      </span>
      {/* Why an option is greyed out, said as text rather than a hover tooltip. */}
      {job
        ? <span className="text-[11px] text-muted">{i18nT('components.jobForm.runs_as_fixed')}</span>
        : crewmates.length === 0 && <span className="text-[11px] text-muted">{i18nT('components.jobForm.runs_as_no_crewmates')}</span>}
      <AgentSelector
        agents={runsAs === 'member' ? crewmates : templatesWithStored}
        defaultAgent={runsAs === 'member' ? '' : defaultAgent}
        value={agent}
        onChange={(name) => setAgent(name)}
        rosterFailure={rosterFailure}
        modal
      />
    </div>
  ) : null

  /** The job's timezone picker, rendered identically by the weekly, the
   *  cron-expression and the new-job Once branch.
   *
   *  `TIMEZONES` is a curated 15-zone fast-pick list, not the IANA set, so this
   *  is a `SimpleSelect` — the searchable variant is for the full host list
   *  (see `TimezoneSelect`). 'local' leads, named with the zone the computer
   *  Kiro Crew runs on is in now; the shown zone follows it so a job saved with
   *  a zone outside the curated list keeps it. */
  const tzOptions = Array.from(new Set([
    ...(shownTz === DEFAULT_ZONE_CHOICE ? [DEFAULT_ZONE_CHOICE] : []),
    LOCAL_ZONE,
    shownTz,
    ...TIMEZONES,
  ]))
  const localLabel = zones?.hostTz
    ? i18nT('components.jobForm.timezone_local', { zone: zones.hostTz.replace(/_/g, ' ') })
    : i18nT('components.jobForm.timezone_local_undetected')
  const tzSelect = (
    <SimpleSelect
      aria-label={i18nT('components.jobForm.timezone')}
      options={tzOptions}
      optionLabels={tzOptions.map(z => (
        z === DEFAULT_ZONE_CHOICE ? i18nT('components.jobForm.timezone_default')
          : isLocalZone(z) ? localLabel : z.replace(/_/g, ' ')))}
      value={shownTz}
      onChange={z => setTz(z === DEFAULT_ZONE_CHOICE ? null : z)}
      // The vertical (Schedule sidebar) layout runs its row at 12px; without this
      // the trigger would sit at the shared `text-sm` default while every sibling
      // stayed 12px. The horizontal layout keeps the default and takes a fixed
      // flex basis instead.
      className={vertical ? 'text-[12px]' : undefined}
      style={vertical ? {} : { flex: '0 0 200px' }}
    />
  )

  return (
    <div className="flex flex-col gap-3">
      {vertical ? (<>
        <div className="flex flex-col gap-1">
          <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.name')}</span>
          <span className="text-[11px] text-muted">{i18nT('components.jobForm.a_short_label_for_this_job')}</span>
          <Input id="jobform-name" aria-label={i18nT('components.jobForm.name')} value={name} onChange={e => editName(e.target.value)} />
        </div>
        <div className="flex flex-col gap-1">
          {job?.script ? (<>
            <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.script')}</span>
            <code className="bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-[12px] font-mono break-all">{job.script}</code>
          </>) : job?.command ? (<>
            <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.command')}</span>
            <code className="bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-[12px] font-mono break-all">{job.command}</code>
          </>) : (
          <div className="flex flex-col gap-1">
            <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.message')}</span>
            <span className="text-[11px] text-muted">{i18nT('components.jobForm.the_prompt_or_task_sent_to_the_agent_when_this_j')}</span>
            <textarea id="jobform-message" aria-label={i18nT('components.jobForm.message')} className="bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm font-body outline-hidden resize-y min-h-[60px] focus-ring" value={msg} onChange={e => editMsg(e.target.value)} />
          </div>)}
        </div>
      </>) : (
        <div className="flex gap-2 items-center flex-wrap">
          <Input aria-label={i18nT('components.jobForm.name')} placeholder={i18nT('components.jobForm.job_name')} value={name} onChange={e => editName(e.target.value)} />
          <Input aria-label={i18nT('components.jobForm.message')} placeholder={i18nT('components.jobForm.message_task')} style={{ flex: 2 }} value={msg} onChange={e => editMsg(e.target.value)} />
          {locked
            ? <LockedAgentValue name={locked} member={memberNoun} hint={lockedAgentHint} />
            : runsAsField ?? <AgentSelector agents={agents} defaultAgent={defaultAgent} value={agent} onChange={(name) => setAgent(name)} rosterFailure={rosterFailure} modal />}
          {!crewApiSchedule && (<>
          <SimpleSelect
            options={modelOptions.values}
            optionLabels={modelOptions.labels}
            value={model}
            onChange={setModel}
            clearLabel={i18nT('components.jobForm.model_inherit')}
            aria-label={i18nT('components.jobForm.model')}
          />
          <Input aria-label={i18nT('components.jobForm.channel_id')} placeholder={i18nT('components.jobForm.channel_id_optional')} style={{ flex: '0 0 170px' }} value={channel} onChange={e => pickChannel(e.target.value)} />
          <TelegramDestinationSelect value={telegramTarget} onChange={pickTelegram} />
          <JobApprovalSelect value={approvalMode} onChange={setApprovalMode} routine={job?.works_in_apps} botTrust={job ? job.bot_trust : false} botName={botName} />
          </>)}
          <label htmlFor="jobform-silent" className="flex items-center gap-1.5 text-muted text-[13px] cursor-pointer"><input id="jobform-silent" aria-label={i18nT('components.jobForm.silent')} type="checkbox" checked={silent} onChange={e => setSilent(e.target.checked)} /> {i18nT('components.jobForm.silent')}</label>
          <label htmlFor="jobform-strict-schedule" className="flex items-center gap-1.5 text-muted text-[13px] cursor-pointer"><input id="jobform-strict-schedule" aria-label={i18nT('components.jobForm.strict_schedule')} type="checkbox" checked={strictSchedule} onChange={e => setStrictSchedule(e.target.checked)} /> {i18nT('components.jobForm.strict_schedule')}</label>
          {waitSwitchShown && <label htmlFor="jobform-wait-host-sign-in" className="flex items-center gap-1.5 text-muted text-[13px] cursor-pointer"><input id="jobform-wait-host-sign-in" aria-label={i18nT('components.jobForm.wait_for_host_sign_in')} type="checkbox" checked={waitForHostSignIn ?? true} onChange={e => setWaitForHostSignIn(e.target.checked)} /> {i18nT('components.jobForm.wait_for_host_sign_in')}</label>}
          {!crewApiSchedule && (<>
          <label htmlFor="jobform-hide-in-chat" className="flex items-center gap-1.5 text-muted text-[13px] cursor-pointer"><input id="jobform-hide-in-chat" aria-label={i18nT('components.jobForm.hide_in_chat')} type="checkbox" checked={hideInChat} onChange={e => setHideInChat(e.target.checked)} /> {i18nT('components.jobForm.hide_in_chat')}</label>
          {offersFreshSession && <label htmlFor="jobform-fresh-session" title={freshSessionDescription} className="flex items-center gap-1.5 text-muted text-[13px] cursor-pointer"><input id="jobform-fresh-session" aria-label={i18nT('components.jobForm.fresh_session_per_run')} type="checkbox" checked={runsFresh} disabled={newChatPerRun} onChange={e => setFreshSession(e.target.checked)} /> {i18nT('components.jobForm.fresh_session_per_run')}</label>}
          {offersNewChatPerRun && <label htmlFor="jobform-new-chat-per-run" title={newChatPerRunHint} className="flex items-center gap-1.5 text-muted text-[13px] cursor-pointer"><input id="jobform-new-chat-per-run" aria-label={i18nT('components.jobForm.new_chat_per_run')} type="checkbox" checked={newChatPerRun} disabled={newChatPerRunUnavailable} onChange={e => setNewChatPerRun(e.target.checked)} /> {i18nT('components.jobForm.new_chat_per_run')}</label>}
          <label htmlFor="jobform-fresh-tab" title={freshTabHint} className="flex items-center gap-1.5 text-muted text-[13px] cursor-pointer"><input id="jobform-fresh-tab" aria-label={i18nT('components.jobForm.fresh_tab_after_close')} type="checkbox" checked={freshTab} disabled={freshTabUnavailable} onChange={e => setFreshTab(e.target.checked)} /> {i18nT('components.jobForm.fresh_tab_after_close')}</label>
          <label htmlFor="jobform-minimal-context" className="flex items-center gap-1.5 text-muted text-[13px] cursor-pointer"><input id="jobform-minimal-context" aria-label={i18nT('components.jobForm.minimal_context')} type="checkbox" checked={minimalContext} onChange={e => setMinimalContext(e.target.checked)} /> {i18nT('components.jobForm.minimal_context')}</label>
          </>)}
          {timeLimitInput(70, true)}
          {!crewApiSchedule && (<>
          <SimpleSelect
            options={folderOptions.values}
            optionLabels={folderOptions.labels}
            value={submittedChatFolderId}
            onChange={setChatFolderId}
            disabled={chatFolderUnavailable}
            clearLabel={i18nT('components.jobForm.chat_folder_none')}
            aria-label={i18nT('components.jobForm.chat_folder')}
          />
          {/* The picker lists folders in the sidebar's folder order
              (dashboard.folder_sort). When that read failed with no body to draw
              from, the list is the stored order, and the reader is told why it is
              not the order they chose and that nothing is asked of them (the read
              retries on its own) -- there is no sidebar on this page to say it.
              No hand-off: the notice sits beside unsaved form input (the job's
              name, message and schedule), and the hand-off navigates away, which
              would discard what the reader typed -- so the line names the chat
              sidebar as where the hand-off lives. A picker: "listed", not the
              sidebar's "arrangement". */}
          {folderSortError && !chatFolderUnavailable && (
            <div className="flex flex-col gap-0.5">
              <ErrorNotice
                variant="inline"
                title={i18nT('pages.chatSidebar.folder_order_unavailable')}
                message={folderSortError}
                messagePlacement="below"
                testId="job-folder-order-unavailable"
              />
              <span className="text-[11px] text-muted">{i18nT('pages.chatSidebar.folder_order_unavailable_detail_picker_ask')}</span>
            </div>
          )}
          </>)}
        </div>
      )}

      {/* Schedule */}
      {vertical && <div className="flex flex-col gap-0.5"><span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.schedule')}</span><span className="text-[11px] text-muted">{i18nT('components.jobForm.how_often_this_job_runs')}</span></div>}
      <div className={`flex gap-2 items-center flex-wrap ${vertical ? '' : ''}`}>
        {schedMode === 'once' && job ? (
          <span className="text-[13px] text-text" data-testid="jobform-one-shot-schedule">{job.schedule}</span>
        ) : (<>
        {/* Once is offered only for a new job: the update route takes no run time. */}
        <SimpleSelect
          options={['interval', 'weekly', 'cron', ...(job ? [] : ['once'])]}
          optionLabels={[i18nT('components.jobForm.every_interval'), i18nT('components.jobForm.weekly_schedule'), i18nT('components.jobForm.cron_expression'), ...(job ? [] : [i18nT('components.jobForm.once')])]}
          value={schedMode}
          onChange={v => { setSchedMode(v as 'interval' | 'weekly' | 'cron' | 'once'); clearModeErrors() }}
          aria-label={i18nT('components.jobForm.schedule')}
          {...uiLocation('schedule.edit-when')}
        />
        {schedMode === 'interval' ? (<>
          <Input type="number" min={1} aria-label={i18nT('components.jobForm.interval_count')} aria-describedby={unroundedEvery ? 'jobform-interval-unrounded' : undefined} style={{ flex: '0 0 70px' }} value={intVal} onChange={e => setIntVal(Math.max(1, parseInt(e.target.value) || 1))} />
          <SimpleSelect
            aria-label={i18nT('components.jobForm.every_interval')}
            options={['minutes', 'hours', 'days']}
            optionLabels={[i18nT('components.jobForm.minutes'), i18nT('components.jobForm.hours'), i18nT('components.jobForm.days')]}
            value={intUnit}
            onChange={v => setIntUnit(v as 'minutes' | 'hours' | 'days')}
          />
          {unroundedEvery && (
            <span id="jobform-interval-unrounded" className="text-[11px] text-muted">
              {i18nT('components.jobForm.interval_unrounded', { interval: unroundedEvery })}
            </span>
          )}
        </>) : schedMode === 'weekly' ? (<>
          {/* Each day is a toggle: aria-pressed carries the state to assistive
              tech, and the check mark carries it to a reader who cannot tell the
              accent fill from the plain one. */}
          <div role="group" aria-label={i18nT('components.jobForm.days_of_week')} className="flex gap-1 flex-wrap">{dayNames().map((d, i) => {
            const on = weekDays.includes(i + 1)
            return (
              <button key={d} type="button" aria-pressed={on} onClick={() => toggleDay(i + 1)} className={`inline-flex items-center gap-0.5 px-2 py-1 rounded-md text-[12px] font-medium border cursor-pointer transition-all ${on ? 'bg-accent text-accent-fg border-accent' : 'bg-bg-elevated text-muted border-border hover:border-border-strong'}`}>{on && <Check aria-hidden="true" size={11} strokeWidth={3} />}{d}</button>
            )
          })}</div>
          <span className="text-muted text-[13px]">{i18nT('components.jobForm.at')}</span>
          <Input type="time" aria-label={i18nT('components.jobForm.time_of_day')} style={{ flex: '0 0 100px' }} value={weekTime} onChange={e => setWeekTime(e.target.value)} />
          {tzSelect}
        </>) : schedMode === 'once' ? (<>
          <Input
            type="datetime-local"
            aria-label={i18nT('components.jobForm.run_at')}
            aria-describedby={onceHint ? 'jobform-once-hint' : undefined}
            aria-invalid={onceHint ? true : undefined}
            style={{ flex: '0 0 210px' }}
            value={onceAt}
            onChange={e => { setOnceAt(e.target.value); setOnceHint('') }}
          />
          {tzSelect}
          {/* Plain text, not an ErrorNotice: see `onceHint`. */}
          {onceHint && <span id="jobform-once-hint" className="text-[11px] text-text">{onceHint}</span>}
        </>) : (<>
          <Input aria-label={i18nT('components.jobForm.cron_expression')} value={cronExpr} onChange={e => { setCronExpr(e.target.value); if (hasFiveCronFields(e.target.value)) clearScheduleError('components.jobForm.enter_a_valid_5_field_cron_expression') }} placeholder="0 9 * * 1-5" />
          {tzSelect}
        </>)}
        </>)}
        {/* No hand-off: the notice sits beside unsaved form input, which a hand-off
            would discard. The picker says "Default zone" meanwhile, and an
            untouched picker sends no zone, so the job still takes the default. */}
        {zonesError && (schedMode === 'weekly' || schedMode === 'cron' || (schedMode === 'once' && !job)) && (
          <ErrorNotice variant="inline" message={i18nT('components.jobForm.timezone_default_unavailable')} />
        )}
        {!vertical && !externalSubmit && <SendBtn onClick={submit} disabled={saving}>{saving ? i18nT('components.jobForm.saving') : (job ? i18nT('components.jobForm.save') : i18nT('components.jobForm.add'))}</SendBtn>}
      </div>

      {/* Vertical-only: agent, channel, actions */}
      {vertical && (<>
        {/* Agent and Approval are agent/message concepts — script/command crons
            run no LLM, so hide them (consistent with the LLM-less create surface). */}
        {!isLlmless && (<>
        <div className="flex flex-col gap-1">
          <span className="text-[12px] text-muted font-medium">{runsAsField ? i18nT('components.jobForm.runs_as') : i18nT('components.jobForm.agent')}</span>
          {locked
            ? <LockedAgentValue name={locked} member={memberNoun} hint={lockedAgentHint} />
            : runsAsField ?? (<>
              <span className="text-[11px] text-muted">{i18nT('components.jobForm.which_agent_handles_this_job_leave_default_for_t')}</span>
              <AgentSelector agents={agents} defaultAgent={defaultAgent} value={agent} onChange={(name) => setAgent(name)} rosterFailure={rosterFailure} modal />
            </>)}
        </div>
        </>)}
        {offersAgentSettings && (
        <div className="flex flex-col gap-1">
          {/* A <span>, not a <label>: the control below renders a button, which
              a <label> cannot associate with — the accessible name rides on
              aria-label instead. Matches every sibling field in this form. */}
          <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.model')}</span>
          <span className="text-[11px] text-muted">{i18nT('components.jobForm.override_the_model_for_this_job_leave_on_inherit')}</span>
          <SimpleSelect
            options={modelOptions.values}
            optionLabels={modelOptions.labels}
            value={model}
            onChange={setModel}
            clearLabel={i18nT('components.jobForm.inherit_from_agent')}
            aria-label={i18nT('components.jobForm.model')}
          />
        </div>
        )}
        {!crewApiSchedule && (<>
          <div className="flex flex-col gap-1">
            <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.channel_id')}</span>
            <span className="text-[11px] text-muted">{i18nT('components.jobForm.slack_channel_to_post_results_to_leave_empty_for')}</span>
            <Input id="jobform-channel" aria-label={i18nT('components.jobForm.channel_id')} value={channel} onChange={e => pickChannel(e.target.value)} placeholder={i18nT('components.jobForm.optional')} />
          </div>
          <TelegramDestinationSelect value={telegramTarget} onChange={pickTelegram} labelled />
        </>)}
        <div className="flex flex-col gap-1">
          <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.time_limit')}</span>
          <span className="text-[11px] text-muted">{i18nT('components.jobForm.time_limit_description')}</span>
          {timeLimitInput(90)}
        </div>
        {offersAgentSettings && (
        <div className="flex flex-col gap-1">
          <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.approval')}</span>
          <span className="text-[11px] text-muted">{i18nT('components.jobForm.how_tool_calls_are_approved_during_execution')}</span>
          <JobApprovalSelect value={approvalMode} onChange={setApprovalMode} routine={job?.works_in_apps} botTrust={job ? job.bot_trust : false} botName={botName} />
        </div>
        )}
        <SettingsToggle
          label={i18nT('components.jobForm.silent_mode')}
          description={i18nT('components.jobForm.suppress_automatic_message_delivery_the_agent_co')}
          checked={silent}
          onChange={setSilent}
        />
        <SettingsToggle
          label={i18nT('components.jobForm.strict_schedule')}
          description={i18nT('components.jobForm.fire_exactly_on_schedule_with_no_jitter_by_defau')}
          checked={strictSchedule}
          onChange={setStrictSchedule}
        />
        {waitSwitchShown && (
          <SettingsToggle
            /* no-config-key: a per-job field, not a config path */
            label={i18nT('components.jobForm.wait_for_host_sign_in')}
            description={i18nT('components.jobForm.wait_for_host_sign_in_hint')}
            checked={waitForHostSignIn ?? true}
            onChange={setWaitForHostSignIn}
          />
        )}
        {!crewApiSchedule && (
          <SettingsToggle
            label={i18nT('components.jobForm.hide_in_chat')}
            description={i18nT('components.jobForm.keep_this_job_s_runs_out_of_the_active_session_l')}
            checked={hideInChat}
            onChange={setHideInChat}
          />
        )}
        {offersFreshSession && (
          <SettingsToggle
            /* no-config-key: a cron job field, not config.json */
            label={i18nT('components.jobForm.fresh_session_per_run')}
            description={freshSessionDescription}
            hint={freshSessionHint}
            checked={runsFresh}
            onChange={setFreshSession}
            disabled={newChatPerRun}
          />
        )}
        {offersNewChatPerRun && (
          <SettingsToggle
            label={i18nT('components.jobForm.new_chat_per_run')}
            description={newChatPerRunHint}
            checked={newChatPerRun}
            onChange={setNewChatPerRun}
            disabled={newChatPerRunUnavailable}
          />
        )}
        {offersAgentSettings && (
          <SettingsToggle
            label={i18nT('components.jobForm.fresh_tab_after_close')}
            description={freshTabHint}
            checked={freshTab}
            onChange={setFreshTab}
            disabled={freshTabUnavailable}
          />
        )}
        {offersAgentSettings && (
        <div className="flex flex-col gap-1">
          <span className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.chat_folder')}</span>
          <span className="text-[11px] text-muted">{chatFolderHint}</span>
          <SimpleSelect
            options={folderOptions.values}
            optionLabels={folderOptions.labels}
            /* Shows the KEPT folder while disabled rather than the clear row: the
               hint under it says the folder is kept, and a trigger reading "Do not
               file runs" would contradict it on the one screen where both are
               visible at once. `disabled` already greys it, which is what says the
               setting is suspended. */
            value={submittedChatFolderId}
            onChange={setChatFolderId}
            disabled={chatFolderUnavailable}
            clearLabel={i18nT('components.jobForm.chat_folder_none')}
            aria-label={i18nT('components.jobForm.chat_folder')}
          />
          {/* A failed folder load renders an empty list, which reads as "you have
              no folders" -- indistinguishable from the real empty tree, and the
              reader would conclude the feature needs a folder they already have.
              The retry refetches the ONE query in place, the same shape as the agent
              roster's `rosterFailure.onReload` above it: no page reload and no
              hand-off, because the notice sits beside unsaved form input and either
              of those would discard what they typed. */}
          {chatFoldersFailure && !chatFolderUnavailable && (
            <div className="flex items-center justify-between gap-2">
              <ErrorNotice
                variant="inline"
                message={i18nT('components.jobForm.chat_folder_list_unavailable')}
              />
              <Btn
                type="button"
                onClick={retryChatFolders}
                disabled={chatFoldersRetrying}
                aria-busy={chatFoldersRetrying}
                className="text-[12px] px-2 py-1 shrink-0"
              >
                {chatFoldersRetrying
                  ? i18nT('components.jobForm.chat_folder_retrying')
                  : i18nT('components.jobForm.chat_folder_retry')}
              </Btn>
            </div>
          )}
          {/* The picker lists folders in the sidebar's folder order
              (dashboard.folder_sort). When that read failed with no body to draw
              from, the list is the stored order, and the reader is told why it is
              not the order they chose and that nothing is asked of them (the read
              retries on its own) -- there is no sidebar on this page to say it.
              No hand-off: the notice sits beside unsaved form input (the job's
              name, message and schedule), and the hand-off navigates away, which
              would discard what the reader typed -- the folder-list notice above
              keeps its Retry in place for the same reason; the line under this
              one names the chat sidebar as where the hand-off lives. */}
          {folderSortError && !chatFolderUnavailable && (
            <div className="flex flex-col gap-0.5">
              <ErrorNotice
                variant="inline"
                title={i18nT('pages.chatSidebar.folder_order_unavailable')}
                message={folderSortError}
                messagePlacement="below"
                testId="job-folder-order-unavailable"
              />
              <span className="text-[11px] text-muted">{i18nT('pages.chatSidebar.folder_order_unavailable_detail_picker_ask')}</span>
            </div>
          )}
          {/* A genuinely empty tree is not an error, but it IS a dead end without
              this: the picker offers nothing and says nothing about where folders
              come from. */}
          {chatFoldersLoaded && folderOptions.values.length === 0 && !chatFolderUnavailable && (
            <span className="text-[11px] text-muted">
              {i18nT('components.jobForm.chat_folder_none_yet')}
            </span>
          )}
          {/* The trigger reads "Do not file runs" here, because the saved id names
              no folder the list offers. Without this line a reader who opened the
              job to change something unrelated sees a setting they never cleared
              and concludes they cleared it. Styled as a warning and announced as a
              status, not dressed as the hint under the picker: the system made this
              reversion, and a line in the hint's own muted grey reads as the reader's
              own choice. */}
          {savedFolderIsGone && !chatFolderUnavailable && (
            <span role="status" className="text-[11px] text-warn">
              {i18nT('components.jobForm.chat_folder_was_deleted')}
            </span>
          )}
        </div>
        )}
        {offersAgentSettings && (
          <div className="flex flex-col gap-1">
            {/* Advice, not a warning, so accent rather than warn. Sits directly
                above the control it refers to: a hint that names a setting the
                reader then has to hunt for is a worse hint. */}
            {advice !== 'none' && (
              <div
                className="flex items-start gap-2 px-3 py-2 rounded-lg bg-accent-subtle text-[12.5px] text-accent"
                role="note"
                aria-live="polite"
                data-testid="jobform-mode-advice"
              >
                <Zap size={14} className="shrink-0 mt-0.5" aria-hidden="true" />
                <span>
                  {advice === 'script'
                    ? i18nT('components.jobForm.mode_advice_script')
                    : i18nT('components.jobForm.mode_advice_minimal_context')}
                </span>
              </div>
            )}
            <SettingsToggle
              label={i18nT('components.jobForm.minimal_context')}
              description={i18nT(privateMember ? 'components.jobForm.private_minimal_context_description' : 'components.jobForm.minimal_context_description')}
              hint={privateMember || !offersFreshSession ? undefined : i18nT('components.jobForm.minimal_context_hint')}
              checked={minimalContext}
              onChange={setMinimalContext}
            />
          </div>
        )}
        {/* Every job kind fails the same way, so this is not gated on the agent kind. */}
        {showAutoPause && (
          <div className="flex flex-col gap-1">
            <label htmlFor="jobform-auto-pause" className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.auto_pause_after_failures')}</label>
            <span id="jobform-auto-pause-help" className="text-[11px] text-muted">{i18nT('components.jobForm.auto_pause_after_failures_description')}</span>
            <Input
              id="jobform-auto-pause"
              type="number"
              inputMode="numeric"
              min={0}
              max={AUTO_PAUSE_MAX}
              step={1}
              aria-describedby={['jobform-auto-pause-help', autoPauseHint && 'jobform-auto-pause-hint', autoPauseAtNextFailure && 'jobform-auto-pause-next'].filter(Boolean).join(' ')}
              aria-invalid={autoPauseHint ? true : undefined}
              className="w-full sm:w-32 flex-none"
              value={autoPause}
              onChange={e => { setAutoPause(e.target.value); setAutoPauseHint('') }}
            />
            {/* Plain text, not an ErrorNotice: see `autoPauseHint`. */}
            {autoPauseHint && (
              <span id="jobform-auto-pause-hint" className="text-[11px] text-text">{autoPauseHint}</span>
            )}
            {autoPauseAtNextFailure && (
              <span id="jobform-auto-pause-next" className="text-[11px] text-text">
                {isLlmless ? i18nT('components.jobForm.auto_pause_after_failures_next_failure') : i18nT('components.jobForm.auto_pause_after_failures_next_failure_sign_in')}
              </span>
            )}
          </div>
        )}
        {showAlertAfter && (
          <div className="flex flex-col gap-1">
            <label htmlFor="jobform-alert-after" className="text-[12px] text-muted font-medium">{i18nT('components.jobForm.alert_after_failures')}</label>
            <span id="jobform-alert-after-help" className="text-[11px] text-muted">{i18nT('components.jobForm.alert_after_failures_description')}</span>
            <Input
              id="jobform-alert-after"
              type="number"
              inputMode="numeric"
              min={1}
              max={AUTO_PAUSE_MAX}
              step={1}
              aria-describedby={alertAfterHint ? 'jobform-alert-after-help jobform-alert-after-hint' : 'jobform-alert-after-help'}
              aria-invalid={alertAfterHint ? true : undefined}
              className="w-full sm:w-32 flex-none"
              value={alertAfter}
              onChange={e => { setAlertAfter(e.target.value); setAlertAfterHint('') }}
            />
            {alertAfterHint && (
              <span id="jobform-alert-after-hint" className="text-[11px] text-text">{alertAfterHint}</span>
            )}
          </div>
        )}
        {vertical && !externalSubmit && (
          <SendBtn onClick={submit} disabled={saving}>
            <SaveCreateLabel isEdit={!!job} saving={saving} />
          </SendBtn>
        )}
      </>)}

      {/* No hand-off: the notice sits beside unsaved form input, and the button
          navigates away — which would discard what the user typed. */}
      <div ref={errorRef}>
        <span role="status" className="text-[11px] text-text">{isHint ? error : ''}</span>
        <ErrorNotice message={isHint ? '' : error} footer={gatewayText && <span className="text-muted">{gatewayText}</span>} />
      </div>
    </div>
  )
}

export { buildBody, parseJobDefaults }
