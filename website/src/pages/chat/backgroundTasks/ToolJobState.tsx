/**
 * A tool row's background-task state: the pill's own icon follows the task
 * (a spinner while it runs, then how it ended), the line under the pill names
 * the end and offers the record's actions, and a running shell row the backend
 * can move offers Move to background.
 */
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { AlertCircle, CheckCircle, CircleDashed, CircleSlash, Clock, FileText, LoaderCircle, MoveRight, Square } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { api } from '../../../api/client'
import type { BackgroundTask, MoveToBackgroundOutcome } from '../../../api/client/backgroundTasks'
import { useAppDispatch } from '../../../store'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { isEndUnknown, useBgQueryClient } from './backgroundTasksData'
import { StopLeftNotice, StopTaskBtn, TaskRunFigure, TaskStatusBadge, openBackgroundTasks, smallBtn, taskStopCause, taskTone, useStopTask, useTick } from './BackgroundTaskParts'

/** The pill icon and its colour for a row whose call is a background task. */
export function taskPillIcon(task: BackgroundTask): { Icon: LucideIcon; className: string } {
  if (isEndUnknown(task)) return { Icon: CircleDashed, className: 'text-muted' }
  switch (taskTone(task)) {
    case 'run': return { Icon: LoaderCircle, className: 'text-accent animate-spin' }
    case 'ok': return { Icon: CheckCircle, className: 'text-ok' }
    case 'bad': return { Icon: task.status === 'timed_out' ? Clock : AlertCircle, className: 'text-danger' }
    default: return { Icon: task.status === 'cancelled' || task.status === 'stopped' ? Square : CircleSlash, className: 'text-muted' }
  }
}

/** The line under a tool pill whose call moved to the background. */
export function ToolJobLine({ slot, task }: { slot: string; task: BackgroundTask }) {
  const dispatch = useAppDispatch()
  const now = useTick(task.status === 'running' && !isEndUnknown(task))
  const { stop, pendingId, failed, left, reset } = useStopTask(slot)
  const cause = taskStopCause(task)
  return (
    <>
    <div className="ml-5 mt-1 flex flex-wrap items-center gap-1.5 min-w-0 text-[12px] leading-5 text-muted" data-testid="tool-job-line">
      <TaskStatusBadge task={task} />
      <TaskRunFigure task={task} now={now} />
      {cause && <span data-testid="tool-job-cause">{cause}</span>}
      {task.can_read_output && (
        <Btn className={smallBtn} onClick={() => openBackgroundTasks(dispatch, slot, task.id)} data-testid="tool-job-output">
          <FileText size={11} /> {i18nT('pages.chat.backgroundTasks.view_output')}
        </Btn>
      )}
      <StopTaskBtn task={task} onStop={stop} pending={pendingId === task.id} />
    </div>
    {/* Its own row: the notice brings two controls of its own. */}
    {failed && <div className="ml-5 mt-1"><ErrorNotice variant="inline" message={i18nT('pages.chat.backgroundTasks.stop_failed')} askAgent onDismiss={reset} testId="tool-job-stop-error" /></div>}
    {left && <div className="ml-5 mt-1"><StopLeftNotice text={left} testId="tool-job-stop-left" /></div>}
    </>
  )
}

const OUTCOME_KEY: Record<Exclude<MoveToBackgroundOutcome, 'moved'>, string> = {
  ended: 'pages.chat.backgroundTasks.move_ended',
  not_movable: 'pages.chat.backgroundTasks.move_not_movable',
  move_failed: 'pages.chat.backgroundTasks.move_failed',
}

/** Move a running call to the background. The task itself arrives on the
 *  live channel; the button reports only an answer other than `moved`. */
export function MoveToBackgroundBtn({ slot, toolCallId }: { slot: string; toolCallId: string }) {
  const [outcome, setOutcome] = useState<Exclude<MoveToBackgroundOutcome, 'moved'> | null>(null)
  const client = useBgQueryClient()
  const move = useMutation({
    mutationFn: () => api.backgroundTaskMove(slot, toolCallId),
    onSuccess: r => {
      const o = r?.outcome
      setOutcome(o === 'ended' || o === 'not_movable' || o === 'move_failed' ? o : null)
    },
  }, client)
  return (
    <div className="ml-5 mt-1 flex flex-wrap items-center gap-1.5 text-[12px] leading-5" data-testid="tool-move-bg">
      {!outcome && !move.isError && (
        <Btn className={smallBtn} busy={move.isPending} onClick={() => move.mutate()} data-testid="tool-move-bg-btn">
          <MoveRight size={11} /> {i18nT('pages.chat.backgroundTasks.move_to_background')}
        </Btn>
      )}
      {outcome && outcome !== 'move_failed' && <span className="text-muted" role="status" data-testid="tool-move-bg-outcome">{i18nT(OUTCOME_KEY[outcome])}</span>}
      {/* A failure notice takes the row alone: it brings two controls of its own. */}
      {outcome === 'move_failed' && <ErrorNotice variant="inline" message={i18nT(OUTCOME_KEY.move_failed)} askAgent onDismiss={() => setOutcome(null)} testId="tool-move-bg-error" />}
      {move.isError && <ErrorNotice variant="inline" message={i18nT(OUTCOME_KEY.move_failed)} askAgent onDismiss={() => move.reset()} testId="tool-move-bg-error" />}
    </div>
  )
}
