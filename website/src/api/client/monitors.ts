/**
 * Session watch loops: auto-nudge goal loops and structured monitors, listed
 * in aggregate and per slot, with create/update/stop/clear/restart.
 */

import type { AutoNudgeListResponse } from '../../components/autoNudgeLoop'
import type { ClientTransport } from './transport'

export type MonitorWrite = {
  slot_key?: string
  kind?: 'github_pull_request'
    | 'gitlab_merge_request'
    | 'azure_devops_pull_request'
    | 'bitbucket_pull_request'
  objective?: 'review_ready'
  target?: string
  cadence_secs?: number
  max_runtime_secs?: number
  max_agent_turns?: number
  max_tokens?: number
  max_provider_errors?: number
  wake_instructions?: string
}

export type MonitorResponse = { ok: true; monitor: unknown }

/** One schedule the chat's agent set with the `schedule` tool, as
 *  `GET /api/chat-schedules/slot/{slot}` lists it. */
export type ChatSchedule = {
  id: string
  /** `once`: one time; `repeat`: a cron rule; `quiet`: after each quiet time. */
  kind: 'once' | 'repeat' | 'quiet'
  text: string
  at_ts: number | null
  every_secs: number | null
  cron_expr: string | null
  next_ts: number | null
  active: boolean
  paused_by_user: boolean
  running: boolean
  last_run_ts: number | null
  failed: boolean
  /** A wake-up of it was sent and has not ended yet. */
  pending: boolean
}

export type ChatSchedulesResponse = { enabled: boolean; schedules: ChatSchedule[] }

export function createMonitorsEndpoints({ post, patch, del, j, jfetch: fetch }: ClientTransport) {
  const chatSchedule = (slot: string, id: string) =>
    '/api/chat-schedules/slot/' + encodeURIComponent(slot) + '/' + encodeURIComponent(id)
  const loops = {
    /** The schedules of one chat. `enabled: false` on a gateway with no chat inbox. */
    chatSchedules: (slot: string): Promise<ChatSchedulesResponse> =>
      fetch('/api/chat-schedules/slot/' + encodeURIComponent(slot)).then(j),
    /** Pause (`false`) or resume (`true`) one schedule; nothing else of it changes. */
    chatScheduleSetActive: (slot: string, id: string, active: boolean): Promise<{ ok: true; schedule: ChatSchedule | null }> =>
      patch(chatSchedule(slot, id), { active }).then(j) as Promise<{ ok: true; schedule: ChatSchedule | null }>,
    /** Wake the chat with this schedule's text now. A paused one answers 409. */
    chatScheduleRun: (slot: string, id: string): Promise<{ ok: true }> =>
      post(chatSchedule(slot, id) + '/run').then(j) as Promise<{ ok: true }>,
    /** Stop and remove the schedule, as the agent's `cancel` tool does. */
    chatScheduleRemove: (slot: string, id: string): Promise<{ ok: true }> =>
      del(chatSchedule(slot, id)).then(j) as Promise<{ ok: true }>,
    /** Run a goal loop's next cycle now (the goal editor's Nudge now sends the same request). */
    autonudgeFire: (id: string): Promise<{ loop: unknown }> =>
      post('/api/autonudge/' + encodeURIComponent(id) + '/fire').then(j) as Promise<{ loop: unknown }>,
    /** Remove a goal loop for good (the popover's clear). */
    autonudgeClear: (id: string): Promise<unknown> =>
      del('/api/autonudge/' + encodeURIComponent(id) + '?intent=clear').then(j),
    /** All goal loops across sessions — every record the service holds, ACTIVE
     *  OR STOPPED (a stopped loop keeps `active: false` + `stopped_reason`, which
     *  is how a surface can say WHY a patrol went quiet). Returns
     *  `{enabled:false, loops:[]}` when the auto-nudge feature flag is off, so
     *  callers need no flag check. */
    autonudgeList: (): Promise<AutoNudgeListResponse> =>
      fetch('/api/autonudge').then(j),
    /** `starting`: the loop store is still loading, so `loop: null` proves nothing. */
    autonudgeForSlot: (slot: string): Promise<{ enabled: boolean; loop: unknown | null; starting?: boolean }> =>
      fetch('/api/autonudge/slot/' + encodeURIComponent(slot)).then(j),
    /** Pause (`active: false`) or resume (`active: true`) a goal loop in place.
     *  The body carries ONLY `active`: a pause is not a save, and the service
     *  records a pause as `stopped_reason: "manual"`. A resume on a loop a bound
     *  stopped resets only the spent bound's counter (the popover's Play does the
     *  same write), so nothing has to be raised. Returns the written record. */
    autonudgeSetActive: (id: string, active: boolean): Promise<{ loop: unknown }> =>
      patch('/api/autonudge/' + encodeURIComponent(id), { active }).then(j) as Promise<{ loop: unknown }>,
    /** Structured monitor records include terminal outcomes for inspection. */
    monitorsList: (): Promise<{ enabled: boolean; monitors: unknown[]; starting?: boolean }> =>
      fetch('/api/monitors').then(j),
    /** `max_runtime_ceiling_secs` is the LIVE operator ceiling
     *  (`monitoring.max_runtime_secs`), which a default install sets far below the
     *  contract's absolute maximum; the popover bounds its runtime input by it. */
    monitorForSlot: (slot: string): Promise<{
      enabled: boolean
      monitor: unknown | null
      starting?: boolean
      max_runtime_ceiling_secs?: number
    }> =>
      fetch('/api/monitors/slot/' + encodeURIComponent(slot)).then(j),
    /** Without `kind` the backend infers it from `target`: a kind an edition
     *  contributed has no client-side parser to name it. */
    monitorCreate: (
      body: Required<Omit<MonitorWrite, 'kind'>> & Pick<MonitorWrite, 'kind'>,
    ): Promise<MonitorResponse> =>
      post('/api/monitors', body).then(j) as Promise<MonitorResponse>,
    monitorUpdate: (id: string, body: MonitorWrite): Promise<MonitorResponse> =>
      patch('/api/monitors/' + encodeURIComponent(id), body).then(j) as Promise<MonitorResponse>,
    monitorStop: (id: string): Promise<MonitorResponse> =>
      post('/api/monitors/' + encodeURIComponent(id) + '/stop').then(j) as Promise<MonitorResponse>,
    /** Remove an already-STOPPED monitor's record. `monitorStop` retains its
     *  outcome for inspection, and a retained stop refuses a re-arm, so this is
     *  the only way the session's slot is freed to watch a different subject --
     *  `monitorRestart` revives the same one. Irreversible; the response carries
     *  `monitor: null`, which is how every read here spells "nothing armed". */
    monitorClear: (id: string): Promise<MonitorResponse> =>
      post('/api/monitors/' + encodeURIComponent(id) + '/clear').then(j) as Promise<MonitorResponse>,
    monitorRestart: (id: string): Promise<MonitorResponse> =>
      post('/api/monitors/' + encodeURIComponent(id) + '/restart').then(j) as Promise<MonitorResponse>,
    /** The monitor data contract the gateway builds at runtime -- the same shape
     *  as the bundled `contract.json`, but with the kinds an edition contributed
     *  at boot included in `pullRequestMonitorKinds`. The dashboard
     *  prefers it over the bundled snapshot so a contributed kind is not shown as
     *  blocked; an older gateway has no such route and 404s, and the
     *  caller then keeps the bundled contract. */
    monitorContract: (): Promise<{ pullRequestMonitorKinds?: string[] } & Record<string, unknown>> =>
      fetch('/api/monitor-contract').then(j),
  }

  return { loops }
}
