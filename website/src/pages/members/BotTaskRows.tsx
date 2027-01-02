/**
 * A Bot's running background tasks as rows of its Sessions list: the task's name,
 * a small "task" tag, its run time and Stop. An ended task leaves the list; the
 * Bot's own reply says how it went, and the side panel's Background tasks view
 * keeps its output and exit code.
 */
import { useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import type { BackgroundTask } from '../../api/client/backgroundTasks'
import { Btn } from '../../components/ui'
import { fmtDuration, fmtElapsed } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { isEndUnknown, isTaskRunning, useBackgroundTasks } from '../chat/backgroundTasks/backgroundTasksData'
import { taskLabel, taskRunMs, taskTitle } from '../chat/backgroundTasks/BackgroundTaskParts'

/** The chat's running tasks, newest first. A launch whose end is never reported
 *  is left out: it would stay in the list for good. */
export function useRunningBotTasks(slot: string): BackgroundTask[] {
  const list = useBackgroundTasks(slot)
  return useMemo(() => (list?.tasks ?? []).filter(t => isTaskRunning(t) && !isEndUnknown(t)), [list])
}

/** Whole minutes past the first, so the figure does not move every second. */
function runTime(ms: number): string {
  if (ms < 60_000) return fmtElapsed(ms, { wholeSeconds: true })
  const minutes = Math.floor(ms / 60_000)
  return fmtDuration([[Math.floor(minutes / 60), 'hour'], [minutes % 60, 'minute']], { dropZero: true })
}

/** The name a row shows. When the agent gave none, the engine sent the command's
 *  own first line as the name: the row then says what it is, "Shell command". */
export function botTaskName(task: BackgroundTask, command: string | null): { name: string; unnamed: boolean } {
  const label = taskLabel(task)
  const first = command?.split('\n', 1)[0].trim().replace(/\s+/g, ' ')
  const unnamed = !!first && (label === first || (label.endsWith('…') && first.startsWith(label.slice(0, -1))))
  return { name: unnamed ? i18nT('pages.chat.backgroundTasks.kind_shell') : label, unnamed }
}

export default function BotTaskRow({ task, command, now, stopping, onStop }: {
  task: BackgroundTask
  /** The whole command, when the chat holds it. */
  command: string | null
  now: number
  stopping: boolean
  onStop: (id: string) => void
}) {
  const { t } = useTranslation()
  const ms = taskRunMs(task, now)
  const label = taskLabel(task)
  const { name, unnamed } = botTaskName(task, command)
  return (
    <li className="flex items-center gap-2 border-t border-border first:border-t-0 pl-3.5 pr-2 py-2 min-h-[46px]" data-testid="bot-task-row">
      <span className="flex-1 min-w-0 leading-tight" title={taskTitle(task, command)}>
        <span className="block text-[13px] font-semibold truncate">{name}</span>
        {unnamed && <span className="block text-[11.5px] text-muted truncate">{label}</span>}
      </span>
      <span className="shrink-0 rounded-md border border-border px-1.5 text-[11px] leading-4 text-muted">{t('pages.membersPage.sessions_task_tag')}</span>
      {ms !== null && <span className="shrink-0 text-[11.5px] text-muted tabular-nums">{runTime(ms)}</span>}
      {task.can_cancel && (
        <Btn small busy={stopping} onClick={() => onStop(task.id)}
          aria-label={t('pages.chat.backgroundTasks.stop_task', { name: label })}
          className="mc-touch-hit shrink-0 border-transparent px-1.5 py-1 text-[12px] text-muted hover:text-text hover:border-transparent"
          data-testid="background-task-stop">
          {t('pages.chat.backgroundTasks.stop')}
        </Btn>
      )}
    </li>
  )
}
