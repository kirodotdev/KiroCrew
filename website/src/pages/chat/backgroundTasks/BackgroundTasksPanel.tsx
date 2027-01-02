/**
 * The side panel's Background tasks view: every background task of the chat,
 * grouped Running and Ended, each with its state, run time, exit code, the
 * prompt whose turn started it, and the actions the record allows (Jump to
 * card, View output, Stop). A task whose finish started a turn that now waits
 * for an approval links to that card instead of repeating it.
 */
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { useMutation } from '@tanstack/react-query'
import { CornerDownRight, Eye, FileText, Hand } from 'lucide-react'
import type { BackgroundTask } from '../../../api/client/backgroundTasks'
import { useAppDispatch, useAppSelector } from '../../../store'
import { closeActivityPanel, openActivityToTool, selectSlotMessages } from '../../../store/chatSlice'
import { COMMAND_WRAP, CommandText, CuedScrollBox } from '../../../components/chat-input/CuedScrollBox'
import ErrorNotice from '../../../components/ErrorNotice'
import InfoTip from '../../../components/InfoTip'
import { Btn, PanelSectionHeader } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { fmtElapsed } from '../../../i18n/format'
import { useLanguageGeneration } from '../../../i18n/useLanguageGeneration'
import { useFocusMode, useFocusModeOffered } from '../../../hooks/useFocusMode'
import { useIsMobile } from '../../../hooks/useIsMobile'
import type { ChatMessage } from '../../../types'
import { isEndUnknown, isTaskRunning, useBackgroundTaskOutput, useBackgroundTasks, useBackgroundTasksRead, useBgQueryClient, useLiveWakeTurn } from './backgroundTasksData'
import { StopTaskBtn, TaskKindIcon, TaskStatusBadge, WakePausedNotice, smallBtn, stopAllTasks, taskLabel, taskRunMs, taskStopCause, useStopTask, useTaskCommands, useTick, useWakeRunning } from './BackgroundTaskParts'
import { pendingWakeApproval, promptBeforeTool } from './wakeTurns'
import { clearTaskFocus, useTaskFocus } from './taskFocus'
import { useDockRestore } from './dockHidden'
import { dockTasks } from './ActivityDock'
import { SHORTCUTS_ENABLED_KEY } from '../../../hooks/useKeyboardShortcuts'
import { safeGetItem } from '../../../utils/safeStorage'
import { eventKeyToken } from '../../../lib/shortcutRegistry'

const NO_MESSAGES: ChatMessage[] = []
const NO_IDS: ReadonlySet<string> = new Set()

/** Whether keyboard shortcuts are on (Settings → Shortcuts), as the page handler reads it. */
function shortcutsOn(): boolean {
  return safeGetItem(SHORTCUTS_ENABLED_KEY) !== '0'
}

/** A bare letter key with no modifier but Shift, pressed outside a text field. */
function panelKey(e: KeyboardEvent, shift: boolean): boolean {
  if (!shortcutsOn() || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey !== shift || e.repeat) return false
  const el = e.target as HTMLElement | null
  if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return false
  // The physical X key on any layout (a Cyrillic one types ч), as every other shortcut reads it.
  return eventKeyToken(e) === 'x'
}


/** The launcher tile's running count. */
export function BackgroundTasksLauncherBadge({ slot }: { slot: string }) {
  const list = useBackgroundTasks(slot)
  const n = list ? list.tasks.filter(t => isTaskRunning(t) && !isEndUnknown(t)).length : 0
  if (n === 0) return null
  return (
    <span className="ml-auto text-[10px] px-2 py-0.5 rounded-full bg-accent-subtle text-accent font-medium shrink-0" data-testid="background-tasks-launcher-badge">
      {i18nT('pages.chat.backgroundTasks.count_running', { count: n })}
    </span>
  )
}

/** The task's newest output lines, read once a second while it is shown. */
export function TaskOutputView({ slot, task }: { slot: string; task: BackgroundTask }) {
  const q = useBackgroundTaskOutput(slot, task, true)
  if (q.isError) {
    return <ErrorNotice variant="inline" message={i18nT('pages.chat.backgroundTasks.output_failed')} askAgent testId="background-task-output-error" />
  }
  const out = q.data
  if (!out) return null
  const lines = out.lines
  return (
    <div className="rounded-md bg-bg-hover px-2 py-1.5 font-mono text-[11px] leading-4 text-muted max-h-56 overflow-auto" data-testid="background-task-output" aria-live="polite">
      {lines.length === 0 && <div>{i18nT('pages.chat.backgroundTasks.no_output')}</div>}
      {lines.map((line, i) => (
        <div key={i}>
          {out.gap && out.gap.at === i && <div className="text-muted/70 italic">{i18nT('pages.chat.backgroundTasks.output_gap')}</div>}
          <div className="whitespace-pre-wrap break-all">{line}</div>
        </div>
      ))}
      {out.gap && out.gap.at >= lines.length && lines.length > 0 && <div className="text-muted/70 italic">{i18nT('pages.chat.backgroundTasks.output_gap')}</div>}
    </div>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <span className="text-muted">{label}</span>
      <span className="min-w-0 truncate text-text">{children}</span>
    </>
  )
}

const TaskCard = memo(function TaskCard({ slot, task, now, command, prompt, approvalToolCallId, outputOpen, onToggleOutput, onStop, onJump, cardLoaded, reveal, stopping }: {
  slot: string
  task: BackgroundTask
  now: number
  /** The whole command a shell task runs, when the chat holds it (`taskCommand`). */
  command: string | null
  prompt: string | null
  approvalToolCallId: string | null
  outputOpen: boolean
  onToggleOutput: (id: string) => void
  onStop: (id: string) => void
  onJump: (toolCallId: string) => void
  /** The task's card is in the loaded transcript, so a jump can reach it. */
  cardLoaded: boolean
  /** View output named this task from the dock or a tool row: bring it into view. */
  reveal: boolean
  stopping: boolean
}) {
  const ms = isEndUnknown(task) ? null : taskRunMs(task, now)
  const cause = taskStopCause(task)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => { if (reveal) ref.current?.scrollIntoView?.({ block: 'nearest' }) }, [reveal])
  return (
    // The ring marks the card X stops: the one holding keyboard focus.
    <div ref={ref} className="rounded-lg border border-border bg-card p-3 space-y-2 focus-within:ring-2 focus-within:ring-accent/60" data-task-id={task.id} data-testid="background-task-card">
      <div className="flex items-center gap-2 min-w-0">
        <TaskKindIcon kind={task.kind} size={14} />
        <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-text-strong" title={taskLabel(task)}>{taskLabel(task)}</span>
        <TaskStatusBadge task={task} />
        {/* shortcut: no jump to a card older than the loaded history; load it first once the transcript can fetch a row by id. */}
        {task.tool_call_id && cardLoaded && (
          <Btn
            className={`${smallBtn} border-none px-1`}
            onClick={() => onJump(task.tool_call_id as string)}
            aria-label={i18nT('pages.chat.backgroundTasks.jump_to_card')}
            title={i18nT('pages.chat.backgroundTasks.jump_to_card')}
            data-testid="background-task-jump"
          >
            <CornerDownRight size={12} />
          </Btn>
        )}
      </div>
      {command && (
        <CuedScrollBox testId="background-task-command" label={i18nT('pages.chat.backgroundTasks.kind_shell')} className={`max-h-56 rounded-md bg-bg-hover px-2 py-1.5 font-mono text-[11px] leading-4 text-text whitespace-pre-wrap ${COMMAND_WRAP}`}>
          <CommandText text={command} />
        </CuedScrollBox>
      )}
      <div className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[12px]">
        {ms !== null && <Field label={i18nT('pages.chat.backgroundTasks.run_time')}><span className="font-mono tabular-nums">{fmtElapsed(ms, { wholeSeconds: true })}</span></Field>}
        {task.exit_code !== null && (
          <Field label={i18nT('pages.chat.backgroundTasks.exit_code')}>
            <span className={`font-mono ${task.exit_code ? 'text-danger' : ''}`} data-testid="background-task-exit">{task.exit_code}</span>
          </Field>
        )}
        {prompt && <Field label={i18nT('pages.chat.backgroundTasks.started_in')}><span className="text-muted">{prompt}</span></Field>}
      </div>
      {cause && <div className="text-[12px] text-muted" data-testid="background-task-cause">{cause}</div>}
      {isEndUnknown(task) && <div className="text-[12px] text-muted" data-testid="background-task-end-unknown">{i18nT('pages.chat.backgroundTasks.end_not_reported')}</div>}
      {approvalToolCallId && (
        <Btn className={`${smallBtn} text-warn border-warn/40`} onClick={() => onJump(approvalToolCallId)} data-testid="background-task-approval-link">
          <Hand size={11} /> {i18nT('pages.chat.backgroundTasks.waiting_for_approval')}
        </Btn>
      )}
      {outputOpen && task.can_read_output && <TaskOutputView slot={slot} task={task} />}
      <div className="flex flex-wrap items-center gap-1.5">
        {task.can_read_output && (
          <Btn className={smallBtn} onClick={() => onToggleOutput(task.id)} aria-expanded={outputOpen} data-testid="background-task-output-toggle">
            <FileText size={11} /> {outputOpen ? i18nT('pages.chat.backgroundTasks.hide_output') : i18nT('pages.chat.backgroundTasks.view_output')}
          </Btn>
        )}
        <span className="ml-auto" />
        <StopTaskBtn task={task} onStop={onStop} pending={stopping} />
      </div>
    </div>
  )
})

/** `coversChat`: the panel fills the chat column (a phone or a narrow window,
 *  not docked at the bottom), so a jump closes it first or the card stays hidden.
 *  `onClose`: the host's own panel close, used by Show in chat in place of the
 *  store's `closeActivityPanel`, which the Members page's overlay does not follow. */
export default function BackgroundTasksPanel({ slot, coversChat = false, onClose, hasBar = true }: { slot: string | null; coversChat?: boolean; onClose?: () => void; /** False on a Bot's page, whose chat draws no bar to show again. */ hasBar?: boolean }) {
  void useLanguageGeneration()
  const dispatch = useAppDispatch()
  const jump = useCallback((toolCallId: string) => {
    // closeActivityPanel clears focusToolCallId, so it goes first.
    if (coversChat) dispatch(closeActivityPanel())
    dispatch(openActivityToTool(toolCallId))
  }, [coversChat, dispatch])
  const { list, failed: readFailed, refetch } = useBackgroundTasksRead(slot)
  const messages = useAppSelector(s => (slot ? selectSlotMessages(s, slot) : NO_MESSAGES))
  const focused = useTaskFocus(slot)
  const [openOutput, setOpenOutput] = useState<string | null>(null)
  // The task View output named. Kept after the request is consumed, so the
  // card scrolls into view when it mounts, also when the list lands later.
  const [revealId, setRevealId] = useState<string | null>(null)
  useEffect(() => {
    if (!focused || !slot) return
    setOpenOutput(focused)
    setRevealId(focused)
    clearTaskFocus(slot)
  }, [focused, slot])
  const { stop, pendingIds, failed, reset } = useStopTask(slot ?? '')
  const dockRestore = useDockRestore(slot ?? '')
  const wakeRunning = useWakeRunning(slot ?? '', messages)
  const client = useBgQueryClient()
  // Never held for a reconnect, as the dock's Stop all (`networkMode: 'always'`).
  // Always asks for the wake turn too: one the panel has not seen yet is still
  // stopped, and the gateway stops only a turn the agent started for a job.
  const stopAll = useMutation({ mutationFn: () => stopAllTasks(slot ?? '', true), networkMode: 'always' }, client)
  const tasks = useMemo(() => list?.tasks ?? [], [list])
  const commands = useTaskCommands(slot, tasks)
  const running = tasks.filter(isTaskRunning)
  const ended = tasks.filter(t => !isTaskRunning(t))
  const now = useTick(running.some(t => !isEndUnknown(t)))
  const live = useLiveWakeTurn(slot)
  const approval = useMemo(() => pendingWakeApproval(messages, tasks, live), [messages, tasks, live])
  // Offered only when Hide alone keeps the bar down: Focus mode puts it away on
  // its own (unless an approval waits), and leaving Focus mode offers it again.
  const focusOffered = useFocusModeOffered(useIsMobile())
  const focusActive = useFocusMode().enabled && focusOffered
  // And only while the bar would list a task once shown (one ended over ten
  // minutes ago leaves it empty), or the click would bring back nothing.
  const restorable = hasBar && dockRestore.hidden && !(focusActive && !approval) && dockTasks(tasks, NO_IDS, Date.now()).length > 0
  // A task update can remove the focused control (its job ended): focus then goes to
  // the panel, so its keys still work. A control removed by a render sends no blur, so
  // the ref still names it; one the person left does not.
  const panelRef = useRef<HTMLDivElement>(null)
  const focusedControl = useRef<Element | null>(null)
  useLayoutEffect(() => {
    if (!focusedControl.current || focusedControl.current.isConnected) return
    focusedControl.current = null
    if (document.activeElement === null || document.activeElement === document.body) panelRef.current?.focus({ preventScroll: true })
  })
  const loadedCalls = useMemo(() => new Set(messages.map(m => m.meta?.tool_call_id).filter((id): id is string => typeof id === 'string')), [messages])
  if (readFailed && !list) {
    return (
      <div className="p-4">
        {/* askAgent on: a read-only view with nothing typed into it. */}
        <ErrorNotice
          message={i18nT('pages.chat.backgroundTasks.list_failed')}
          askAgent
          actions={<Btn className={smallBtn} onClick={refetch} data-testid="background-tasks-retry">{i18nT('pages.chat.backgroundTasks.retry')}</Btn>}
          testId="background-tasks-list-error"
        />
      </div>
    )
  }
  if (!slot || !list) {
    return <div className="p-4 text-[13px] text-muted" data-testid="background-tasks-panel-off">{i18nT('pages.chat.backgroundTasks.panel_off')}</div>
  }
  const toggle = (id: string) => setOpenOutput(cur => (cur === id ? null : id))
  // Not only what is seen running: a job the list has not shown yet, or the turn that a job
  // that just ended has started (the dock's own window for one), stops too.
  const canStopAll = () => list.actions.cancel || running.some(t => t.can_cancel) || wakeRunning || dockTasks(ended, NO_IDS, Date.now()).some(t => t.status !== 'outcome_unknown')
  const keysOn = canStopAll() && shortcutsOn()
  // The panel's keys, as kiro-cli's jobs view has them: X with focus in a task's
  // card (on one of its controls) stops that task, Shift+X anywhere in the panel
  // stops every task, as the dock's Stop all does.
  const onPanelKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (panelKey(e, true)) {
      if (!canStopAll()) return
      e.preventDefault()
      if (!stopAll.isPending) stopAll.mutate()
      return
    }
    if (!panelKey(e, false)) return
    const id = (e.target as Element | null)?.closest?.('[data-task-id]')?.getAttribute('data-task-id')
    const t = id ? running.find(r => r.id === id) : undefined
    if (!t?.can_cancel) return
    e.preventDefault()
    // As the card's own Stop button: a repeat while the first is pending sends nothing.
    if (!pendingIds.has(t.id)) stop(t.id)
  }
  const card = (t: BackgroundTask) => (
    <TaskCard
      key={t.id}
      slot={slot}
      task={t}
      now={now}
      command={commands.get(t.id) ?? null}
      prompt={promptBeforeTool(messages, t.tool_call_id)}
      approvalToolCallId={approval?.taskId === t.id ? approval.toolCallId : null}
      outputOpen={openOutput === t.id}
      reveal={revealId === t.id}
      onToggleOutput={toggle}
      onStop={stop}
      onJump={jump}
      cardLoaded={!!t.tool_call_id && loadedCalls.has(t.tool_call_id)}
      stopping={pendingIds.has(t.id)}
    />
  )
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- a group, not a control: its keys reach it from the Stop and Output buttons inside it
    <div ref={panelRef} tabIndex={-1} role="group" aria-label={i18nT('pages.chat.backgroundTasks.title')} className="absolute inset-0 overflow-y-auto outline-none" onFocus={e => { focusedControl.current = e.target }} onBlur={() => { focusedControl.current = null }} onKeyDown={onPanelKeyDown} aria-keyshortcuts={keysOn ? 'X Shift+X' : undefined} data-testid="background-tasks-panel">
      <div className="px-4 py-3 space-y-4">
        {/* The undo of the dock's Hide: shown only while this chat's bar is hidden. */}
        {restorable && (
          <div className="flex justify-end">
            {/* Closes this panel too: while it shows Background tasks the
                composer leaves the bar to it, so the bar could not appear. */}
            <Btn className={smallBtn} onClick={() => { dockRestore.show(); if (onClose) onClose(); else dispatch(closeActivityPanel()) }} title={i18nT('pages.chat.backgroundTasks.show_in_chat_hint')} data-testid="background-tasks-show-in-chat">
              <Eye size={11} aria-hidden="true" /> {i18nT('pages.chat.backgroundTasks.show_in_chat')}
            </Btn>
          </div>
        )}
        {/* A refresh that failed after a good read: the list shown is the last one. */}
        {/* Retry here too: with the bar hidden, the dock's Retry is gone. */}
        {/* The boxed form: the inline one draws no actions. */}
        {readFailed && <ErrorNotice impact="partial" message={i18nT('pages.chat.backgroundTasks.list_failed')} askAgent actions={<Btn className={smallBtn} onClick={refetch} data-testid="background-tasks-refresh-retry">{i18nT('pages.chat.backgroundTasks.retry')}</Btn>} testId="background-tasks-refresh-error" />}
        <WakePausedNotice list={list} />
        {(failed || stopAll.isError) && <ErrorNotice variant="inline" message={i18nT('pages.chat.backgroundTasks.stop_failed')} askAgent onDismiss={() => { reset(); stopAll.reset() }} testId="background-task-stop-error" />}
        {tasks.length === 0 && <div className="text-[13px] text-muted" data-testid="background-tasks-empty">{i18nT('pages.chat.backgroundTasks.empty')}</div>}
        {running.length > 0 && (
          <section className="space-y-2" data-testid="background-tasks-running">
            <PanelSectionHeader
              label={i18nT('pages.chat.backgroundTasks.group_running')}
              count={running.length}
              trailing={keysOn ? <span data-testid="background-tasks-keys-hint"><InfoTip text={i18nT('pages.chat.backgroundTasks.panel_keys_tip')} /></span> : undefined}
            />
            {running.map(card)}
          </section>
        )}
        {ended.length > 0 && (
          <section className="space-y-2" data-testid="background-tasks-ended">
            <PanelSectionHeader label={i18nT('pages.chat.backgroundTasks.group_ended')} count={ended.length} />
            {ended.map(card)}
          </section>
        )}
      </div>
    </div>
  )
}
