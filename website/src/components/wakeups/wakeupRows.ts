/**
 * The rows of the chat's wake-up list: everything that wakes this chat on its own, one row
 * each, built from the record each kind already has. A row says what it is and which actions
 * its kind supports; `WakeupsList` draws every row the same way and asks the row's kind for
 * the writes (`WakeupKindActions`). A new kind (an Event watch) is a new `WakeupKind`, a
 * builder here and an entry in that table, and nothing else on the page changes.
 */
import type { ChatSchedule } from '../../api/client/monitors'
import type { AutomationRecord } from '../../monitoring/automation'
import { fmtDateTime, fmtTime } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { cycleText, intervalText, loopFinished, nextCycleText } from '../autoNudgeLoop'

export type WakeupKind = 'goal_loop' | 'pull_request_watch' | 'schedule'

/** One row's state, which decides its controls and its tone. */
export type WakeupState = 'running' | 'paused' | 'failed' | 'done'

export interface WakeupRow {
  /** Unique across kinds. */
  key: string
  kind: WakeupKind
  id: string
  name: string
  /** The short line under the name: the kind, then when or why. */
  detail: string
  state: WakeupState
  /** Shown in an ErrorNotice under the row when `state` is `failed`. */
  failure?: string
  /** Why a held row waits, under the row, in the editor's own words. */
  note?: string
  /** A watch's pull request: a removal acts only while the watch still names it. */
  target?: string
  /** A schedule's wake-up already sent that a removal does not take back. */
  onItsWay?: boolean
  can: {
    runNow: boolean
    pause: boolean
    resume: boolean
    /** Resume opens the editor instead, which says what the resume changes or asks. */
    resumeInEditor?: boolean
    /** Opens the row in today's editor. */
    edit: boolean
  }
}

/** The goal's first line, which is what a person typed first. */
function firstLine(text: string): string {
  return text.split('\n').map(line => line.trim()).find(Boolean) ?? ''
}

/** The paused reasons that are a failure, as the goal editor words them in its error box. */
const FAILED_LOOP_REASONS = new Set([
  'structural_terminal', 'session_start_failures', 'claim_unsaved', 'consecutive_failures', 'model_refused',
])

export function loopRow(record: AutomationRecord, nowTs: number): WakeupRow {
  if (record.kind === 'structured_monitor') {
    const kindWord = i18nT('components.wakeupsList.kind_pull_request_watch')
    const running = !record.terminal
    const failed = !!record.terminal && record.terminal.outcome === 'blocked'
    return {
      key: `pull_request_watch:${record.id}`,
      kind: 'pull_request_watch',
      id: record.id,
      name: record.target,
      detail: [
        kindWord,
        running
          ? i18nT('components.wakeupsList.checks_every', { interval: intervalText(record.cadenceSecs) })
          : i18nT(record.terminal?.outcome === 'success' ? 'components.wakeupsList.done' : 'components.wakeupsList.stopped'),
      ].join(' · '),
      state: failed ? 'failed' : running ? 'running' : record.terminal?.outcome === 'success' ? 'done' : 'paused',
      failure: failed ? i18nT('components.wakeupsList.watch_failed') : undefined,
      target: record.target,
      can: {
        runNow: false,
        pause: running,
        resume: !running && record.actionable,
        // A restart drops the extra pull requests; the watch view says so first.
        resumeInEditor: !!record.alsoWakeOn?.length,
        edit: true,
      },
    }
  }
  const kindWord = i18nT('components.wakeupsList.kind_goal_loop')
  const finished = loopFinished({ active: record.active, stopped_reason: record.stoppedReason })
  const failed = !record.active && FAILED_LOOP_REASONS.has(record.stoppedReason)
  const cycle = cycleText({ cycle_count: record.cycleCount, max_cycles: record.maxCycles })
  const parts = [kindWord]
  const held = record.active && record.approvalStalled === true
  const unverified = !record.active && record.stoppedReason === 'unverified_row'
  if (held || unverified) {
    parts.push(i18nT('components.wakeupsList.paused'))
  } else if (record.active) {
    parts.push(i18nT('components.wakeupsList.every', { interval: intervalText(record.idleSecs) }))
    parts.push(i18nT('components.wakeupsList.cycle', { cycle }))
    // While it waits on a person its next check starts no cycle, as the editor says.
    const next = record.waitingOnPerson ? '' : nextCycleText({
      id: record.id,
      slot_key: record.slotKey,
      message: record.message,
      idle_secs: record.idleSecs,
      max_cycles: record.maxCycles,
      cycle_count: record.cycleCount,
      active: record.active,
      last_fire_ts: record.lastFireAt,
      next_due_ts: record.nextDueAt ?? 0,
    }, nowTs)
    if (next) parts.push(next)
  } else if (finished) {
    parts.push(i18nT('components.wakeupsList.done'))
  } else if (!failed) {
    parts.push(i18nT(record.stoppedReason === 'manual'
      ? 'components.wakeupsList.paused_by_you'
      : 'components.wakeupsList.paused'))
  }
  return {
    key: `goal_loop:${record.id}`,
    kind: 'goal_loop',
    id: record.id,
    name: firstLine(record.message) || kindWord,
    detail: parts.join(' · '),
    state: failed ? 'failed' : finished ? 'done' : record.active && !held ? 'running' : 'paused',
    failure: failed ? i18nT('components.wakeupsList.goal_failed') : undefined,
    note: held
      ? i18nT('components.autoNudgePopover.paused_approval_hold')
      : unverified
        ? i18nT('components.autoNudgePopover.paused_unverified_row')
        : record.active && record.waitingOnPerson
          ? i18nT('components.autoNudgePopover.waiting_on_person_hold')
          : undefined,
    can: {
      // A held loop's Run now releases its hold first, as the editor's Play does.
      runNow: record.active,
      pause: record.active,
      resume: !record.active && !finished,
      // A changed record is checked in the editor before it runs again.
      resumeInEditor: unverified,
      edit: true,
    },
  }
}

function scheduleWhen(schedule: ChatSchedule, nowTs: number): string {
  if (schedule.kind === 'quiet' && schedule.every_secs) {
    return i18nT('components.wakeupsList.after_quiet', { interval: intervalText(schedule.every_secs) })
  }
  if (schedule.next_ts) {
    const at = new Date(schedule.next_ts * 1000)
    // Today's time alone, as a clock reads; another day also names the day.
    const time = at.toDateString() === new Date(nowTs * 1000).toDateString() ? fmtTime(at) : fmtDateTime(at)
    return i18nT('components.wakeupsList.next_at', { time })
  }
  return i18nT('components.wakeupsList.not_again')
}

const SCHEDULE_KIND_KEY = {
  once: 'components.wakeupsList.kind_one_time',
  repeat: 'components.wakeupsList.kind_repeating',
  quiet: 'components.wakeupsList.kind_repeating',
} as const satisfies Record<ChatSchedule['kind'], string>

export function scheduleRow(schedule: ChatSchedule, nowTs: number): WakeupRow {
  const kindWord = i18nT(SCHEDULE_KIND_KEY[schedule.kind])
  const failed = schedule.failed && !schedule.running
  const detail = schedule.running
    ? i18nT('components.wakeupsList.running_now')
    : !schedule.active
      ? i18nT(schedule.paused_by_user ? 'components.wakeupsList.paused_by_you' : 'components.wakeupsList.paused')
      : scheduleWhen(schedule, nowTs)
  return {
    key: `schedule:${schedule.id}`,
    kind: 'schedule',
    id: schedule.id,
    name: firstLine(schedule.text) || kindWord,
    detail: `${kindWord} · ${detail}`,
    state: failed ? 'failed' : schedule.active ? 'running' : 'paused',
    failure: failed ? i18nT('components.wakeupsList.schedule_failed') : undefined,
    // A quiet-time schedule's sent wake-up is dropped with it (ChatWakes.cancel).
    onItsWay: schedule.pending && schedule.kind !== 'quiet',
    // Edit is left out: a schedule's grant is signed over its text and time.
    can: { runNow: schedule.active && !schedule.running, pause: schedule.active, resume: !schedule.active, edit: false },
  }
}

/** Every wake-up of the chat: its goal loop or pull request watch first, then its schedules. */
export function wakeupRows(record: AutomationRecord | null, schedules: ChatSchedule[], nowTs: number): WakeupRow[] {
  return [...(record ? [loopRow(record, nowTs)] : []), ...schedules.map(item => scheduleRow(item, nowTs))]
}

/** The chip's count with its unit ("3 wake-ups"), so the chip alone says what it counts. */
export function wakeupCountText(count: number): string {
  return i18nT('components.wakeupsList.chip_count', { count })
}
