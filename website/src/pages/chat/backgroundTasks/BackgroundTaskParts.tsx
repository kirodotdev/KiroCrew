/**
 * The pieces every background-task surface shares: the kind icon, the status
 * badge, the run-time figure, the small action buttons, the Stop action, and
 * a shell task's whole command with the hover title that carries it.
 * The dock section above the composer, the side panel's list and the tool row
 * draw a task with these, so a task reads the same wherever it appears.
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { AlertCircle, Bot, CheckCircle, CircleDashed, CircleSlash, Clock, Loader2, PauseCircle, Square, TerminalSquare, Wrench } from 'lucide-react'
import { api } from '../../../api/client'
import type { BackgroundTask, BackgroundTaskList } from '../../../api/client/backgroundTasks'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { fmtElapsed, fmtTime } from '../../../i18n/format'
import { useAppSelector, type AppDispatch } from '../../../store'
import { openActivityPanel, selectSlotMessages, selectSlotToolLog, selectSlotTurnRunning } from '../../../store/chatSlice'
import type { ChatMessage, ToolActivity } from '../../../types'
import { openPanelView } from '../../../hooks/usePanelTabs'
import { focusTaskOutput } from './taskFocus'
import { sanitizeLlmOutput } from '../../../utils/sanitize'
import { shellCommandOf } from '../../../utils/toolCallTitle'
import { showInvisible } from '../../../utils/invisibleText'
import { selectToolRowIndex, type ToolRowIndex } from '../toolRowIndex'
import { isEndUnknown, isTaskRunning, useBgQueryClient, useLiveWakeTurn } from './backgroundTasksData'
import { turnIsWake } from './wakeTurns'

export function TaskKindIcon({ kind, size = 13 }: { kind: BackgroundTask['kind']; size?: number }) {
  if (kind === 'subagent') return <Bot size={size} className="shrink-0 text-accent" />
  if (kind === 'tool') return <Wrench size={size} className="shrink-0 text-accent" />
  return <TerminalSquare size={size} className="shrink-0 text-accent" />
}

/** The task's own words, or its kind when the backend gave none. */
export function taskLabel(t: BackgroundTask): string {
  const d = sanitizeLlmOutput(t.description).trim()
  if (d) return d
  if (t.kind === 'subagent') return i18nT('pages.chat.backgroundTasks.kind_subagent')
  if (t.kind === 'tool') return i18nT('pages.chat.backgroundTasks.kind_tool')
  return i18nT('pages.chat.backgroundTasks.kind_shell')
}

/** The whole command a shell task runs, which its name may not show: the
 *  gateway folds a name to one line of 200 characters. Read from the input of
 *  the call's tool row: the live log entry, else the newest saved row from
 *  which a command parses, as a live copy cut past its size limit does not
 *  parse. Masked as the name is, being text shown outside the transcript. Null
 *  when the chat holds neither, as for a call older than the loaded history. */
export function taskCommand(rows: ToolRowIndex, task: BackgroundTask): string | null {
  if (task.kind !== 'shell' || !task.tool_call_id) return null
  const saved = rows.toolMsgsById.get(task.tool_call_id)?.findLast(m => shellCommandOf({ rawInput: m.meta?.input }) !== undefined)
  const command = shellCommandOf({ rawInput: rows.logById.get(task.tool_call_id)?.input }) ?? shellCommandOf({ rawInput: saved?.meta?.input })
  return command ? sanitizeLlmOutput(command) : null
}

const NO_MESSAGES: ChatMessage[] = []
const NO_TOOL_LOG: ToolActivity[] = []

/** Each task's whole command (`taskCommand`) by task id, read from the chat's
 *  tool rows once per transcript or list change, not on each second the run
 *  time ticks. */
export function useTaskCommands(slot: string | null, tasks: readonly BackgroundTask[]): ReadonlyMap<string, string | null> {
  const messages = useAppSelector(s => (slot ? selectSlotMessages(s, slot) : NO_MESSAGES))
  const toolLog = useAppSelector(s => (slot ? selectSlotToolLog(s, slot) : NO_TOOL_LOG))
  return useMemo(() => {
    const rows = selectToolRowIndex(messages, toolLog)
    return new Map(tasks.map(t => [t.id, taskCommand(rows, t)]))
  }, [messages, toolLog, tasks])
}

/** A task's native hover title: its whole name and, on the next line, the
 *  whole command when the chat holds it, hidden characters drawn as codes. */
export function taskTitle(task: BackgroundTask, command: string | null | undefined): string {
  return command ? `${taskLabel(task)}\n${showInvisible(command)}` : taskLabel(task)
}

/** One word for the task's state. */
export function taskStatusLabel(t: BackgroundTask): string {
  if (isEndUnknown(t)) return i18nT('pages.chat.backgroundTasks.status_launched')
  switch (t.status) {
    case 'running': return i18nT('pages.chat.backgroundTasks.status_running')
    case 'completed': return i18nT('pages.chat.backgroundTasks.status_completed')
    case 'failed': return i18nT('pages.chat.backgroundTasks.status_failed')
    case 'cancelled':
    case 'stopped': return i18nT('pages.chat.backgroundTasks.status_stopped')
    case 'timed_out': return i18nT('pages.chat.backgroundTasks.status_timed_out')
    case 'detached': return i18nT('pages.chat.backgroundTasks.status_detached')
    default: return i18nT('pages.chat.backgroundTasks.status_unknown')
  }
}

/** Who or what stopped a stopped task, or null when nothing says. */
export function taskStopCause(t: BackgroundTask): string | null {
  if (t.status !== 'cancelled') return null
  switch (t.stop_reason) {
    case 'user': return i18nT('pages.chat.backgroundTasks.stopped_by_user')
    case 'model': return i18nT('pages.chat.backgroundTasks.stopped_by_agent')
    case 'session_close': return i18nT('pages.chat.backgroundTasks.stopped_session_close')
    case 'shutdown': return i18nT('pages.chat.backgroundTasks.stopped_shutdown')
    case 'memory_watchdog': return i18nT('pages.chat.backgroundTasks.stopped_memory')
    case 'trust_expired': return i18nT('pages.chat.backgroundTasks.stopped_trust_expired')
    case 'time_limit': return i18nT('pages.chat.backgroundTasks.stopped_time_limit')
    case 'run_deadline': return i18nT('pages.chat.backgroundTasks.stopped_run_deadline')
    default: return null
  }
}

type Tone = 'run' | 'ok' | 'bad' | 'muted'
export function taskTone(t: BackgroundTask): Tone {
  if (isEndUnknown(t)) return 'muted'
  if (t.status === 'running') return 'run'
  if (t.status === 'completed') return t.exit_code ? 'bad' : 'ok'
  if (t.status === 'failed' || t.status === 'timed_out') return 'bad'
  return 'muted'
}

const TONE_CLASS: Record<Tone, string> = {
  run: 'text-accent bg-accent-subtle',
  ok: 'text-ok-text bg-ok-subtle',
  bad: 'text-danger-text bg-danger-subtle',
  muted: 'text-muted bg-bg-hover',
}

export function TaskStatusIcon({ task, size = 10 }: { task: BackgroundTask; size?: number }) {
  if (isEndUnknown(task)) return <CircleDashed size={size} className="shrink-0" />
  switch (taskTone(task)) {
    case 'run': return <Loader2 size={size} className="shrink-0 animate-spin" />
    case 'ok': return <CheckCircle size={size} className="shrink-0" />
    case 'bad': return task.status === 'timed_out' ? <Clock size={size} className="shrink-0" /> : <AlertCircle size={size} className="shrink-0" />
    default: return task.status === 'cancelled' || task.status === 'stopped' ? <Square size={size} className="shrink-0" /> : <CircleSlash size={size} className="shrink-0" />
  }
}

export function TaskStatusBadge({ task }: { task: BackgroundTask }) {
  return (
    <span className={`shrink-0 inline-flex items-center gap-1 rounded-full px-1.5 py-px text-[11px] leading-4 font-medium ${TONE_CLASS[taskTone(task)]}`} data-testid="background-task-status">
      <TaskStatusIcon task={task} />
      {taskStatusLabel(task)}
    </span>
  )
}

/** Milliseconds the task has run: the backend's figure once it ended, else
 *  the time since it moved to the background. Null when neither is known. */
export function taskRunMs(t: BackgroundTask, now: number): number | null {
  if (t.duration_ms !== null) return t.duration_ms
  const start = t.started_at ? Date.parse(t.started_at) : NaN
  if (!Number.isFinite(start)) return null
  const end = t.ended_at ? Date.parse(t.ended_at) : (isTaskRunning(t) ? now : NaN)
  return Number.isFinite(end) ? Math.max(0, end - start) : null
}

/** A clock that ticks once a second while *on*, and stands still otherwise. */
export function useTick(on: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!on) return
    setNow(Date.now())
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [on])
  return now
}

/** The run time and, when the backend gave one, the exit code. */
export function TaskRunFigure({ task, now }: { task: BackgroundTask; now: number }) {
  // A launch whose end is never reported has no run time worth a clock.
  const ms = isEndUnknown(task) ? null : taskRunMs(task, now)
  const parts: string[] = []
  if (ms !== null) parts.push(fmtElapsed(ms, { wholeSeconds: true }))
  if (task.exit_code !== null) parts.push(i18nT('pages.chat.backgroundTasks.exit_code_short', { code: task.exit_code }))
  if (parts.length === 0) return null
  return <span className="shrink-0 font-mono tabular-nums text-muted/70" data-testid="background-task-figure">{parts.join(' · ')}</span>
}

export const smallBtn = 'shrink-0 gap-1 text-[11px] px-1.5 py-0.5 rounded'

/** Stop one task. The `cancelled` end arrives on the live channel; until then
 *  the button reads as asked. */
export function useStopTask(slot: string) {
  const client = useBgQueryClient()
  // Held here, not read off the mutation: a second Stop pressed before the
  // first settles replaces the observed mutation, and its success would hide
  // the first one's failure.
  const [failed, setFailed] = useState(false)
  // What the last confirmed Stop left running; held for the same reason.
  const [left, setLeft] = useState('')
  const m = useMutation({
    mutationFn: async (taskId: string) => assertStopConfirmed(await api.backgroundTaskCancel(slot, taskId)),
    onSuccess: setLeft,
    onError: () => setFailed(true),
  }, client)
  const stop = useCallback((taskId: string) => m.mutate(taskId), [m])
  const { reset: resetMutation } = m
  const reset = useCallback(() => { setFailed(false); setLeft(''); resetMutation() }, [resetMutation])
  return { stop, pendingId: m.isPending ? m.variables ?? null : null, failed, left, reset }
}

/** Stop every task of the chat at once (one `cancel-all` call, which also stops
 *  a task the list has not shown yet), and with *wake* the turn the agent
 *  started for a finished task: what the person asked to stop is the
 *  background work. The ends arrive on the live channel. */
export async function stopAllTasks(slot: string, wake: boolean): Promise<string> {
  // One request: the gateway stops the agent's turn only while it is the one
  // running, so a queued prompt that took over is left alone, and never as a
  // second (hard) Stop.
  return assertStopConfirmed(await api.backgroundTaskCancelAll(slot, wake))
}

/** What a Stop's answer says it left running, as the run panel words it. */
export interface StopLeft {
  left_running?: { pid: number; cmd?: string }[]
  left_running_total?: number
  left_unchecked?: boolean
}

function hasLeft(r: StopLeft | undefined): boolean {
  return Boolean((Array.isArray(r?.left_running) && r.left_running.length > 0) || r?.left_unchecked === true)
}

/** The line for what one stopped job left: its processes, or that the check could
 *  not run; '' when it left nothing. */
export function stopLeftText(left: StopLeft | undefined): string {
  if (!left) return ''
  const shown = Array.isArray(left.left_running) ? left.left_running : []
  const more = (typeof left.left_running_total === 'number' ? left.left_running_total : shown.length) - shown.length
  const processes = shown.map(p => `${p.pid}${p.cmd ? ` (${p.cmd})` : ''}`).join(', ') + (more > 0 ? `, +${more}` : '')
  return [
    shown.length > 0 ? i18nT('components.runBackgroundJobs.stop_left_running', { processes }) : '',
    left.left_unchecked === true ? i18nT('components.runBackgroundJobs.stop_left_unchecked') : '',
  ].filter(Boolean).join(' ')
}

/** Throw unless the engine confirmed the stop: an engine that did not answer in
 *  time (`timed_out`), or a job it found running and could not confirm stopped,
 *  is told through the stop error notice, not taken as done. A job that stopped
 *  but left a process running, or whose check could not run, did stop: its
 *  answer is the line saying what it left ('' when no job left anything). */
export function assertStopConfirmed(answer: unknown): string {
  const a = (answer ?? {}) as { timed_out?: unknown; results?: unknown }
  if (a.timed_out === true) throw new Error('stop not answered')
  const rows = Array.isArray(a.results) ? (a.results as (StopLeft & { was_running?: unknown; confirmed?: unknown })[]) : []
  const ran = rows.filter(r => r?.was_running === true)
  if (ran.some(r => r?.confirmed !== true && !hasLeft(r))) throw new Error('stop not confirmed')
  return ran.filter(hasLeft).map(stopLeftText).join(' ')
}

/** The line under a Stop that stopped its job but left a process running. */
export function StopLeftNotice({ text, testId }: { text: string; testId: string }) {
  if (!text) return null
  // The strong text colour: the dock's glass tint washes out the muted and plain ones.
  return <div className="text-[11px] text-text-strong break-words" role="status" data-testid={testId}>{text}</div>
}

/** Whether the chat runs a turn the agent started for a finished task now. */
export function useWakeRunning(slot: string, messages: readonly ChatMessage[]): boolean {
  // The active chat's turn state lives outside `slotRun`; this selector reads both.
  const slotRunning = useAppSelector(s => selectSlotTurnRunning(s, slot))
  const live = useLiveWakeTurn(slot)
  return slotRunning && turnIsWake(messages, live)
}

export function StopTaskBtn({ task, onStop, pending, iconOnly = false }: { task: BackgroundTask; onStop: (id: string) => void; pending: boolean; iconOnly?: boolean }) {
  if (!task.can_cancel) return null
  const label = i18nT('pages.chat.backgroundTasks.stop_task', { name: taskLabel(task) })
  return (
    <Btn
      danger
      className={smallBtn}
      busy={pending}
      onClick={() => onStop(task.id)}
      aria-label={label}
      title={label}
      data-testid="background-task-stop"
    >
      <Square size={10} />
      {!iconOnly && i18nT('pages.chat.backgroundTasks.stop')}
    </Btn>
  )
}

/** Open the side panel on Background tasks, with *taskId*'s output open. */
export function openBackgroundTasks(dispatch: AppDispatch, slot: string, taskId?: string): void {
  if (taskId) focusTaskOutput(slot, taskId)
  openPanelView(slot, 'background')
  dispatch(openActivityPanel())
}

/** The notice that the gateway stopped starting turns for finished tasks. */
export function WakePausedNotice({ list }: { list: BackgroundTaskList }) {
  if (!list.wake_paused_until) return null
  const until = Date.parse(list.wake_paused_until)
  if (!Number.isFinite(until)) return null
  return (
    <div className="flex items-start gap-1.5 rounded-md border border-warn/40 bg-warn/5 px-2.5 py-1.5 text-[12px] leading-4 text-warn-text" role="status" data-testid="background-wake-paused">
      <PauseCircle size={13} className="shrink-0 mt-px" />
      <span>{i18nT('pages.chat.backgroundTasks.wake_paused', { time: fmtTime(until) })}</span>
    </div>
  )
}
