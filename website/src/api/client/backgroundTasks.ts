/**
 * A chat's background tasks (`/api/chat/slots/{slot}/background-tasks`): the
 * list, Stop, Stop all, Move to background and the output read. The live updates ride the
 * dashboard WebSocket (`background_task_update`, `background_tasks_reset`,
 * `background_wake_state`, and `background_wake_turn` / `background_wake_turn_end`
 * when a turn the agent starts for a task begins and ends); `pages/chat/backgroundTasks/backgroundTasksData.ts`
 * folds them into the list query this module's read fills.
 */

import type { ClientTransport } from './transport'

/** A task's state. The KAS words, plus `stopped` (Claude Code's stop or kill). */
export type BackgroundTaskStatus =
  | 'running' | 'completed' | 'failed' | 'cancelled' | 'timed_out' | 'outcome_unknown' | 'detached' | 'stopped'

/** Who stopped a `cancelled` task. */
export type BackgroundTaskStopReason = 'user' | 'model' | 'session_close' | 'shutdown' | 'memory_watchdog' | 'trust_expired' | 'job_cap' | 'job_time_limit' | 'run_deadline'

/** One background task of a chat, whatever backend runs it. Every field is
 *  present; `null` means the backend did not say. */
export interface BackgroundTask {
  id: string
  slot: string
  backend: string
  kind: 'shell' | 'subagent' | 'tool'
  description: string
  status: BackgroundTaskStatus
  stop_reason: BackgroundTaskStopReason | null
  started_at: string | null
  ended_at: string | null
  duration_ms: number | null
  exit_code: number | null
  tool_call_id: string | null
  can_cancel: boolean
  can_read_output: boolean
  updated_at: string
}

/** What the slot's current backend can do. */
export interface BackgroundTaskActions {
  cancel: boolean
  move: boolean
  output: boolean
}

export interface BackgroundTaskList {
  slot: string
  /** Jobs are on for this chat. Off: `tasks` is empty and every action is false. */
  enabled: boolean
  backend: string | null
  actions: BackgroundTaskActions
  tasks: BackgroundTask[]
  /** The gateway stopped starting turns for finished tasks until then (ISO 8601), or null. */
  wake_paused_until: string | null
}

export type MoveToBackgroundOutcome = 'moved' | 'ended' | 'not_movable' | 'move_failed'

export interface BackgroundTaskOutput {
  task_id: string
  status: BackgroundTaskStatus
  lines: string[]
  gap: { at: number } | null
}

const base = (slot: string) => '/api/chat/slots/' + encodeURIComponent(slot) + '/background-tasks'

export function createBackgroundTasksEndpoints({ get, post, j }: ClientTransport) {
  const backgroundTasks = {
    backgroundTasks: (slot: string, signal?: AbortSignal): Promise<unknown> =>
      get(base(slot), undefined, signal).then(j),
    backgroundTaskCancel: (slot: string, taskId: string): Promise<unknown> =>
      post(base(slot) + '/' + encodeURIComponent(taskId) + '/cancel', {}).then(j),
    /** Every running task of the chat, in one engine call (`all: true`); with
     *  *wake*, also the turn the agent started for a finished task, when that is
     *  the turn running (checked by the gateway, which never escalates it). */
    backgroundTaskCancelAll: (slot: string, wake = false): Promise<unknown> =>
      post(base(slot) + '/cancel-all', wake ? { wake: true } : {}).then(j),
    backgroundTaskMove: (slot: string, toolCallId: string): Promise<{ outcome?: MoveToBackgroundOutcome; task_id?: string | null }> =>
      post(base(slot) + '/move', { tool_call_id: toolCallId }).then(j),
    backgroundTaskOutput: (slot: string, taskId: string, lines = 100, signal?: AbortSignal): Promise<unknown> =>
      get(base(slot) + '/' + encodeURIComponent(taskId) + '/output?lines=' + lines, undefined, signal).then(j),
  }
  return { backgroundTasks }
}
