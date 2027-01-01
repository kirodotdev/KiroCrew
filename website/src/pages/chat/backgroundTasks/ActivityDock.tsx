/**
 * The one pane above the composer that lists a chat's sub-agents and its
 * background tasks together: the sub-agent chip as its first section, the
 * tasks as its second, collapsible.
 *
 * With the feature off for the chat, or no task to show, it renders the
 * sub-agent chip exactly as it renders without the feature, so the dock is the
 * one `main` draws.
 */
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { Activity, AlertCircle, CheckCircle, ChevronRight, EyeOff, FileText, Hand, Loader2, Square } from 'lucide-react'
import type { BackgroundTask, BackgroundTaskList } from '../../../api/client/backgroundTasks'
import { useAppDispatch, useAppSelector } from '../../../store'
import { isActiveSubagent, openActivityToTool, selectSlotMessages, selectSlotSubagents, selectSlotTurnRunning } from '../../../store/chatSlice'
import { Glass } from '../../../components/Glass'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { useLanguageGeneration } from '../../../i18n/useLanguageGeneration'
import { useFocusMode, useFocusModeOffered } from '../../../hooks/useFocusMode'
import { useIsMobile } from '../../../hooks/useIsMobile'
import { useNoticeHidden } from '../../../hooks/useOutageStand'
import { safeGetItem, safeSetItem } from '../../../utils/safeStorage'
import type { ChatMessage } from '../../../types'
import SubagentProgressBar from '../SubagentProgressBar'
import { isEndUnknown, isTaskRunning, useBackgroundTasksRead, useBgQueryClient, useLiveWakeTurn } from './backgroundTasksData'
import { StopLeftNotice, StopTaskBtn, TaskKindIcon, TaskRunFigure, TaskStatusBadge, WakePausedNotice, openBackgroundTasks, smallBtn, stopAllTasks, taskLabel, taskTitle, taskTone, useStopTask, useTaskCommands, useTick } from './BackgroundTaskParts'
import { pendingWakeApproval, turnIsWake } from './wakeTurns'
import { useDockHidden } from './dockHidden'

const COLLAPSE_KEY = 'mc.backgroundTasksDock.collapsed'
/** How long an ended task stays in the dock: long enough to read how it ended. */
const RECENT_END_MS = 10 * 60_000

/** The tasks the dock lists: every running one, and those that ended in the
 *  last ten minutes. A KAS sub-agent job the sub-agent chip already lists is
 *  left out, so it is shown once. */
export function dockTasks(tasks: readonly BackgroundTask[], subagentIds: ReadonlySet<string>, now: number): BackgroundTask[] {
  return tasks.filter(t => {
    if (t.kind === 'subagent' && subagentIds.has(t.id)) return false
    if (isTaskRunning(t)) return true
    const end = t.ended_at ? Date.parse(t.ended_at) : NaN
    return Number.isFinite(end) && now - end < RECENT_END_MS
  })
}

/** A clock that moves once a minute while *on*: the dock's ten-minute window. */
function useMinuteTick(on: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!on) return
    setNow(Date.now())
    const id = setInterval(() => setNow(Date.now()), 60_000)
    return () => clearInterval(id)
  }, [on])
  return now
}

function TasksSection({ slot, tasks, allTasks, wakeApproval, messages, putAway, onHide, onNotice, panelLinks }: {
  slot: string
  /** False on a host whose side panel does not follow `openActivityPanel` (a
   *  Bot's chat on the Members page): View output, All tasks and the approval
   *  link, which open the chat page's panel, are left out. */
  panelLinks: boolean
  tasks: BackgroundTask[]
  /** Every record of the chat: Stop all also stops a task the rows leave to the chip. */
  allTasks: readonly BackgroundTask[]
  wakeApproval: { taskId: string; toolCallId: string } | null
  messages: readonly ChatMessage[]
  /** Hidden by the person or by Focus mode. The section stays mounted, so a
   *  Stop in flight keeps its state, and it draws only a failed Stop's notice. */
  putAway: boolean
  /** Hides this bar for the chat; the tasks stay in the side panel. */
  onHide: () => void
  /** Whether a failed Stop's notice shows while the bar is put away. */
  onNotice: (shown: boolean) => void
}) {
  const dispatch = useAppDispatch()
  const [collapsed, setCollapsed] = useState(() => safeGetItem(COLLAPSE_KEY) === '1')
  const toggle = useCallback(() => setCollapsed(c => { safeSetItem(COLLAPSE_KEY, c ? '0' : '1'); return !c }), [])
  const running = tasks.filter(t => isTaskRunning(t) && !isEndUnknown(t)).length
  const ok = tasks.filter(t => taskTone(t) === 'ok').length
  const bad = tasks.filter(t => taskTone(t) === 'bad').length
  const stopped = tasks.filter(t => t.status === 'cancelled' || t.status === 'stopped').length
  const reduceMotion = useReducedMotion()
  const now = useTick(running > 0)
  const commands = useTaskCommands(slot, tasks)
  const { stop, pendingId, failed, left, reset } = useStopTask(slot)
  const stoppable = allTasks.filter(t => t.can_cancel)
  // The active chat's turn state lives outside `slotRun`; this selector reads both.
  const slotRunning = useAppSelector(s => selectSlotTurnRunning(s, slot))
  const live = useLiveWakeTurn(slot)
  const wakeRunning = slotRunning && turnIsWake(messages, live)
  // Stop all stops every task it can, and a turn the agent already started for
  // one that finished: what the person asked to stop is the background work.
  const client = useBgQueryClient()
  const stopAll = useMutation({
    mutationFn: () => stopAllTasks(slot, wakeRunning),
    // Sent now or failed now, never held for a reconnect: `all: true` would then
    // also stop a task that started after the press.
    networkMode: 'always',
  }, client)
  const newest = tasks.find(t => isTaskRunning(t)) ?? tasks[0]
  const stopAllShown = stoppable.length > 0 || wakeRunning
  // Hide only puts the bar away. Once every task it lists has ended it sits
  // in the header, where Stop all would be, as its icon alone (the owner's
  // call; its aria-label and tooltip still name it), so a collapsed bar of
  // finished tasks can be put away at once. Otherwise it sits on the rows'
  // line, named in words away from the red Stop buttons (a row holds at most
  // two buttons). None while an approval waits: that state brings the bar back.
  const hideInHeader = !stopAllShown && !wakeApproval && !tasks.some(isTaskRunning)
  // Moving Hide mounts a new button: a Hide that held focus hands it over.
  // (A removed button fires no blur, so the flag still reads true then.)
  // The hand-over is used once, at that move, and only while focus has fallen
  // to the page: it never takes focus from the composer. Put away, there is
  // nothing to hand over to, so the flag is cleared then too.
  const hideRef = useRef<HTMLButtonElement>(null)
  const hideFocused = useRef(false)
  useLayoutEffect(() => {
    const handOver = hideFocused.current && (document.activeElement === null || document.activeElement === document.body)
    hideFocused.current = false
    if (handOver) hideRef.current?.focus()
  }, [hideInHeader])
  useEffect(() => { if (putAway) hideFocused.current = false }, [putAway])
  const hideBtn = (
    <Btn
      ref={hideRef}
      type="button"
      onFocus={() => { hideFocused.current = true }}
      onBlur={() => { hideFocused.current = false }}
      className={`inline-flex items-center gap-1 text-[12px] text-muted hover:text-text bg-transparent hover:bg-transparent border-none rounded-sm focus-ring-accent active:scale-100 ${hideInHeader ? 'justify-center w-6 h-6 p-0' : 'p-0'}`}
      onClick={onHide}
      aria-label={i18nT('pages.chat.backgroundTasks.hide_bar')}
      title={i18nT('pages.chat.backgroundTasks.hide_bar_hint')}
      data-testid="background-tasks-hide"
    >
      <EyeOff size={hideInHeader ? 14 : 12} aria-hidden="true" />{!hideInHeader && <> {i18nT('pages.chat.backgroundTasks.hide_bar_short')}</>}
    </Btn>
  )
  const open = () => openBackgroundTasks(dispatch, slot)
  const stopFailed = failed || stopAll.isError
  // A Stop that stopped its job but left a process running says so here.
  const leftText = [left, stopAll.data ?? ''].filter(Boolean).join(' ')
  const stopNotice = (stopFailed || leftText) && (
    <div className="px-3 pb-1.5">
      {/* askAgent on the chat page: a status pane with no editable field of its own.
          None from a Bot's chat: leaving the Members page drops a staged quote. */}
      {stopFailed && <ErrorNotice variant="inline" message={i18nT('pages.chat.backgroundTasks.stop_failed')} askAgent={panelLinks} onDismiss={() => { reset(); stopAll.reset() }} testId="background-tasks-stop-error" />}
      <StopLeftNotice text={leftText} testId="background-tasks-stop-left" />
    </div>
  )
  const noticeWhileAway = putAway && stopFailed
  useEffect(() => { onNotice(noticeWhileAway) }, [noticeWhileAway, onNotice])
  useEffect(() => () => onNotice(false), [onNotice])
  // Put away: a failed Stop is still told, nothing else is drawn.
  if (putAway) return stopFailed ? <div className="pt-1.5">{stopNotice}</div> : null
  return (
    <div data-testid="background-tasks-section">
      {/* Wraps on a narrow pane: the actions move under the title, never off it. */}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-1.5 text-[13px]">
        {/* The title is the disclosure: one control, named by its own words. */}
        <Btn
          type="button"
          onClick={toggle}
          className="shrink-0 flex items-center gap-2 text-text-strong font-medium text-[13px] bg-transparent hover:bg-transparent border-none p-0 focus-ring-accent rounded-sm active:scale-100"
          aria-expanded={!collapsed}
          title={collapsed ? i18nT('pages.chat.backgroundTasks.expand') : i18nT('pages.chat.backgroundTasks.collapse')}
          data-testid="background-tasks-toggle"
        >
          <ChevronRight size={14} className="text-muted transition-transform" style={{ transform: collapsed ? 'none' : 'rotate(90deg)' }} />
          <Activity size={14} className="text-accent shrink-0" />
          {i18nT('pages.chat.backgroundTasks.title')}
        </Btn>
        <span className="text-text-strong font-medium flex flex-wrap items-center gap-x-2 min-w-0">
          {running > 0 && <span className="inline-flex items-center gap-1 font-normal text-muted" data-testid="background-tasks-running-count"><Loader2 size={12} className="animate-spin text-accent" /> {i18nT('pages.chat.backgroundTasks.count_running', { count: running })}</span>}
          {ok > 0 && <span className="inline-flex items-center gap-1 text-ok" data-testid="background-tasks-ok-count"><CheckCircle size={12} /> <span className="sr-only">{i18nT('pages.chat.backgroundTasks.count_done', { count: ok })}</span><span aria-hidden="true">{ok}</span></span>}
          {bad > 0 && <span className="inline-flex items-center gap-1 text-danger" data-testid="background-tasks-bad-count"><AlertCircle size={12} /> <span className="sr-only">{i18nT('pages.chat.backgroundTasks.count_failed', { count: bad })}</span><span aria-hidden="true">{bad}</span></span>}
          {stopped > 0 && <span className="inline-flex items-center gap-1 text-muted" data-testid="background-tasks-stopped-count"><Square size={11} /> <span className="sr-only">{i18nT('pages.chat.backgroundTasks.count_stopped', { count: stopped })}</span><span aria-hidden="true">{stopped}</span></span>}
        </span>
        <AnimatePresence initial={false}>
          {collapsed && newest && (
            <motion.span
              key="collapsed-line"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={reduceMotion ? { duration: 0 } : { duration: 0.15 }}
              className="min-w-0 flex-1 truncate text-[12px] text-muted"
              data-testid="background-tasks-collapsed-line"
            >
              {taskLabel(newest)}
            </motion.span>
          )}
        </AnimatePresence>
        <span className="ml-auto shrink-0 flex items-center gap-1.5">
          {stopAllShown && (
            <Btn danger className={smallBtn} busy={stopAll.isPending} onClick={() => stopAll.mutate()} data-testid="background-tasks-stop-all">
              {/* It names the reply too when it will stop the agent's own turn. */}
              <Square size={10} /> {i18nT(wakeRunning ? 'pages.chat.backgroundTasks.stop_all_and_answer' : 'pages.chat.backgroundTasks.stop_all')}
            </Btn>
          )}
          {hideInHeader && hideBtn}
        </span>
      </div>
      {panelLinks && wakeApproval && (
        // Its own row: the card it opens is the approval, this only points at it.
        <div className="px-3 pb-1.5">
          <Btn className={`${smallBtn} text-warn border-warn/40`} onClick={() => dispatch(openActivityToTool(wakeApproval.toolCallId))} data-testid="background-tasks-approval-link">
            <Hand size={11} /> {i18nT('pages.chat.backgroundTasks.waiting_for_approval')}
          </Btn>
        </div>
      )}
      {stopNotice}
      {/* The rows fold up into the header line and unfold from it. */}
      <AnimatePresence initial={false}>
      {!collapsed && (
        <motion.div
          key="rows"
          initial={{ height: 0, opacity: 0 }}
          animate={{ height: 'auto', opacity: 1 }}
          exit={{ height: 0, opacity: 0 }}
          transition={reduceMotion ? { duration: 0 } : { height: { duration: 0.18, ease: 'easeOut' }, opacity: { duration: 0.15 } }}
          style={{ overflow: 'hidden' }}
        >
        <div className="px-3 pb-2 space-y-0.5">
          {tasks.map((t, i) => (
            /* Wraps when narrow: the name keeps 6rem, its figures drop under it,
               and Output and Stop drop to a line of their own (320px phones). */
            <div key={t.id} className="flex flex-wrap items-center gap-x-1 gap-y-0.5" data-testid="background-task-row">
              <span aria-hidden="true" className="shrink-0 font-mono text-border select-none text-[12px]">{i === tasks.length - 1 ? '└─' : '├─'}</span>
              <span className="min-w-0 flex-1 basis-48 flex flex-wrap items-center gap-x-1.5 text-[12px]">
                <TaskKindIcon kind={t.kind} size={12} />
                <span className="min-w-24 flex-1 truncate text-text" title={taskTitle(t, commands.get(t.id))} data-testid="background-task-row-name">{taskLabel(t)}</span>
                <TaskRunFigure task={t} now={now} />
                <TaskStatusBadge task={t} />
              </span>
              {panelLinks && t.can_read_output && (
                <Btn className={smallBtn} onClick={() => openBackgroundTasks(dispatch, slot, t.id)} aria-label={i18nT('pages.chat.backgroundTasks.view_output_of', { name: taskLabel(t) })} data-testid="background-task-row-output">
                  <FileText size={11} /> {i18nT('pages.chat.backgroundTasks.view_output')}
                </Btn>
              )}
              <StopTaskBtn task={t} onStop={stop} pending={pendingId === t.id} />
            </div>
          ))}
          {/* Hide is here while the header holds Stop all (see hideBtn). */}
          {(panelLinks || (!hideInHeader && !wakeApproval)) && <div className="ml-5 flex items-center gap-3">
            {panelLinks && <Btn
              type="button"
              className="text-[12px] text-muted hover:text-text bg-transparent hover:bg-transparent border-none p-0 underline-offset-2 hover:underline active:scale-100"
              onClick={open}
              data-testid="background-tasks-all"
            >
              {i18nT('pages.chat.backgroundTasks.all_tasks')}
            </Btn>}
            {!wakeApproval && !hideInHeader && hideBtn}
          </div>}
        </div>
        </motion.div>
      )}
      </AnimatePresence>
    </div>
  )
}

const NO_TASKS: readonly BackgroundTask[] = []

/** The merged pane, mounted for as long as the chat has a slot, whether or not
 *  the chat has tasks: the sub-agent chip keeps one place in the tree, so a
 *  task that appears or ends never remounts it (and drops its notices). The
 *  pane hides itself while it holds nothing. */
function MergedDock({ slot, list, readFailed, retry, showSubagents, showTasks, panelLinks }: {
  slot: string
  /** Null while the gateway answers that the feature is off for the chat. */
  list: BackgroundTaskList | null
  /** The last read of the list failed; a list shown is the one read before. */
  readFailed: boolean
  retry: () => void
  showSubagents: boolean
  showTasks: boolean
  panelLinks: boolean
}) {
  const messages = useAppSelector(s => selectSlotMessages(s, slot))
  const subagents = useAppSelector(s => selectSlotSubagents(s, slot))
  // Only the sub-agents the chip lists now: a finished one leaves the chip, and
  // its task record then shows here for its ten minutes.
  const subagentIds = useMemo(() => new Set(Object.values(subagents).filter(isActiveSubagent).map(a => a.id)), [subagents])
  const all = showTasks && list ? list.tasks : NO_TASKS
  const now = useMinuteTick(all.length > 0)
  const tasks = useMemo(() => dockTasks(all, subagentIds, now), [all, subagentIds, now])
  const live = useLiveWakeTurn(slot)
  const wakeApproval = useMemo(() => pendingWakeApproval(messages, all, live), [all, messages, live])
  // Hidden by the person, or by Focus mode; an approval shows it in both.
  // Hidden takes the pause and read-failure notices with it: the side panel
  // shows both.
  // Read from the whole list, also while the side panel shows Background
  // tasks and the dock lists none: a task or approval that arrives then still
  // counts when the panel closes.
  const listed = list ? list.tasks : NO_TASKS
  const anyApproval = useMemo(() => pendingWakeApproval(messages, listed, live) !== null, [listed, messages, live])
  const { hidden, hide } = useDockHidden(slot, listed, anyApproval)
  const focusMode = useFocusMode().enabled
  const focusActive = useFocusModeOffered(useIsMobile()) && focusMode
  const putAway = hidden || (focusActive && !wakeApproval)
  // The wake-pause notice is the runtime's own words: a Bot's chat leaves it out,
  // as that chat draws no runtime notice
  // (docs/decisions/2026-12-21-a-bots-chat-draws-the-background-tasks-bar.md).
  const paused = panelLinks && showTasks && !putAway && !!list?.wake_paused_until
  // The side panel says it itself while it shows Background tasks.
  const readFailure = showTasks && !putAway && readFailed ? i18nT('pages.chat.backgroundTasks.list_failed') : null
  const readHidden = useNoticeHidden(readFailure, true)
  const failedNotice = readFailure !== null && !readHidden
  const [stopNoticeShown, setStopNoticeShown] = useState(false)
  const ours = (tasks.length > 0 && (!putAway || stopNoticeShown)) || paused || failedNotice
  const [chipShown, setChipShown] = useState(false)
  const shown = ours || (showSubagents && chipShown)
  return (
    // The sub-agent chip's own placement: `z-[46]` keeps the pane above every
    // theme overlay (see SubagentProgressBar). Hidden, not unmounted, while it
    // holds nothing, so the chip inside keeps its place in the tree.
    <div className={`px-4 mx-auto w-full relative z-[46]${shown ? '' : ' hidden'}`} style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-testid={ours ? 'activity-dock' : undefined}>
      <Glass variant="chip" thickness="thick" radius={8} className="mb-1 glass-accent animate-slide-up">
        <div className="overflow-hidden rounded-[inherit]">
          {showSubagents && <SubagentProgressBar slot={slot} embedded onShown={setChipShown} />}
          {failedNotice && (
            <div className="px-3 py-1.5">
              {/* askAgent on the chat page: nothing typed here is lost. None from a Bot's chat (see above).
                  Tasks still shown are the last read's. */}
              <ErrorNotice
                impact={list ? 'partial' : undefined}
                message={readFailure}
                read
                askAgent={panelLinks}
                actions={<Btn className={smallBtn} onClick={retry} data-testid="background-tasks-dock-retry">{i18nT('pages.chat.backgroundTasks.retry')}</Btn>}
                testId="background-tasks-dock-error"
              />
            </div>
          )}
          {paused && list && <div className="px-3 pt-1.5"><WakePausedNotice list={list} /></div>}
          {tasks.length > 0 && <TasksSection slot={slot} tasks={tasks} allTasks={all} wakeApproval={wakeApproval} messages={messages} putAway={putAway} onHide={hide} onNotice={setStopNoticeShown} panelLinks={panelLinks} />}
        </div>
      </Glass>
    </div>
  )
}

const ActivityDock = memo(function ActivityDock({ slot, showSubagents, showTasks, panelLinks = true }: {
  slot: string | null
  /** False while the side panel shows Sub-agents: the chip would repeat it. */
  showSubagents: boolean
  /** False while the side panel shows Background tasks. */
  showTasks: boolean
  /** False for a Bot's chat on the Members page, whose side panel does not
   *  follow `openActivityPanel`: no panel links, no runtime notice, no hand-off. */
  panelLinks?: boolean
}) {
  void useLanguageGeneration()
  const { list, failed, refetch } = useBackgroundTasksRead(slot)
  if (!slot) return showSubagents ? <SubagentProgressBar slot={slot} /> : null
  return <MergedDock slot={slot} list={list} readFailed={failed} retry={refetch} showSubagents={showSubagents} showTasks={showTasks} panelLinks={panelLinks} />
})

export default ActivityDock
