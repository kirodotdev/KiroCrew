/**
 * Scheduled jobs: cron CRUD and batch delete, run/cancel/toggle/ack, the
 * hand-off to chat, vault secret grants, run history, run detail and scripts,
 * and cron folders.
 */

import type { CronJob } from '../../types'
import { whileSessionLoads } from '../sessionLoading'
import type { ClientTransport } from './transport'

/**
 * One read at a time, with at most one owed behind it: the rule `refreshDashboardReads`
 * keeps for react-query reads, here for the cron list reads, which the Schedule page's
 * `load()` calls directly and the cron caches re-read through a plain `invalidateQueries`
 * that starts a new read beside the one out. A caller that asks while a read is out may have
 * been told of a change that read was sent too early to see, so it waits for that read to end
 * and gets the next one, which it shares with every caller that asked meanwhile.
 */
function latestRead<T>(read: () => Promise<T>): () => Promise<T> {
  let flight: Promise<T> | null = null
  let next: Promise<T> | null = null
  const start = (): Promise<T> => {
    const p = read()
    flight = p
    const end = () => { if (flight === p) flight = null }
    p.then(end, end)
    return p
  }
  const settled = () => undefined
  return () => {
    if (!flight) return start()
    // `end` was attached to the read in flight before this, so by the time the follow-up
    // runs that read has cleared `flight`; a read in `flight` then was sent after it ended.
    next ??= flight.then(settled, settled).then(() => { next = null; return flight ?? start() })
    return next
  }
}

/** One row of `GET /api/automations`: a trigger the Automations tab lists. */
export type AutomationRow = {
  source: string
  id: string
  kind: string
  name: string
  owner: string
  target: string
  next_fire: number | null
  last_fire: number | null
  state: string
  /** An in-app path to the page that controls the row, or null. */
  open: string | null
  /** Kept by a feature, not made by the person: a goal check-in, the stale-wake job, a HEARTBEAT.md task. */
  managed: boolean
}

/** What one trigger store held when `GET /api/automations` read it. */
export type AutomationStore = {
  source: string
  path: string
  state: 'ok' | 'missing' | 'unreadable'
  error: string
  /** Refused for lack of permission, on the file or a folder above it. */
  access_denied?: boolean
  rows: number
}

export type AutomationsResponse = {
  now: number
  stores: AutomationStore[]
  rows: AutomationRow[]
  total: number
}

/** One row of `GET /api/background-sessions`: a session a script cron opened in the background.
 *  Rows come from the gateway's birth records, newest first. `mode` is null once it is closed. */
export type BackgroundSessionRow = {
  key: string
  title: string
  job_id: string
  job_name: string
  created_at: string
  open: boolean
  running: boolean
  mode: 'yolo' | 'trust' | 'trust_reads' | 'normal' | null
  transcript: boolean
}

/** `GET /api/background-sessions`: at most `limit` rows; `more` says older ones were left out. */
export type BackgroundSessionsResponse = { sessions: BackgroundSessionRow[]; limit: number; more: boolean }

export function createCronEndpoints({ post, put, del, j, jfetch: fetch, sessionKeyHeader: _sk }: ClientTransport) {
  const jobs = {
    // Crons
    /** Every trigger store's rows, read-only (Feature Preview `automations`). */
    automations: (): Promise<AutomationsResponse> => fetch('/api/automations').then(j),
    /** Sessions script crons opened in the background. Owner-only server-side. */
    backgroundSessions: (): Promise<BackgroundSessionsResponse> => fetch('/api/background-sessions').then(j),
    crons: latestRead((): Promise<{ jobs?: CronJob[]; server_tz?: string | null; default_tz?: string; host_tz?: string | null; host_sign_in?: boolean }> => fetch('/api/crons').then(j)),
    /** One job, with the whole `last_result` and `last_error` the list cuts to a preview. */
    cron: (id: string): Promise<CronJob> => fetch('/api/crons/' + id).then(j),
    createCron: (body: object) => post('/api/crons', body).then(j),
    deleteCron: (id: string) => del('/api/crons/' + id).then(j),
    batchDeleteCron: (ids: string[]) => del('/api/crons', { ids }).then(j),
    updateCron: (id: string, body: object) =>
      fetch('/api/crons/' + id, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(j),
    runCron: (id: string) => post('/api/crons/' + id + '/run').then(j),
    /** Grant/revoke vault secrets, or act on an agent-requested pending grant.
     * Body: {secret_env: {...}} grants (empty object revokes), or
     * {approve_pending: true, expected_secret_env, expected_ts} /
     * {deny_pending: true}. Approval restates the displayed request; the server
     * refuses with 409 stale_request if it was replaced. Operator-only server-side. */
    cronSecretsGrant: (id: string, body: { secret_env?: Record<string, string>; approve_pending?: boolean; deny_pending?: boolean; expected_secret_env?: Record<string, string> | null; expected_ts?: number; expected_source_sha256?: string }) =>
      put('/api/crons/' + id + '/secrets', body).then(j),
    /** Allow a deny rule for this job, remove it, or allow it once and run the job now.
     *  `rule` is a built-in rule's id or a refusal key. Owner-only server-side. */
    cronDenyRule: (id: string, action: 'allow' | 'remove' | 'once', rule: string, work?: string) =>
      put('/api/crons/' + id + '/deny-rules', { [action]: rule, ...(work === undefined ? {} : { work }) }).then(j),
    cancelCron: (id: string) => post('/api/crons/' + id + '/cancel').then(j),
    cronToChat: (id: string) => whileSessionLoads(() => post('/api/crons/' + id + '/to-chat').then(j)),
    toggleCron: (id: string, enabled: boolean) => post('/api/crons/' + id + '/enable', { enabled }).then(j),
    /** `hideIdle` leaves out scheduled Skip() runs and counts them in `idle_hidden`. */
    cronHistory: (jobId: string, offset?: number, limit?: number, hideIdle?: boolean) => {
      const p = new URLSearchParams()
      if (offset != null) p.set('offset', String(offset))
      if (limit != null) p.set('limit', String(limit))
      if (hideIdle) p.set('hide_idle', '1')
      const qs = p.toString()
      return fetch('/api/crons/' + jobId + '/history' + (qs ? '?' + qs : ''), { headers: { ..._sk } }).then(j)
    },
    cronRunDetail: (jobId: string, runId: string) => fetch('/api/crons/' + jobId + '/history/' + encodeURIComponent(runId), { headers: { ..._sk } }).then(j),
    cronScript: (jobId: string) => fetch('/api/crons/' + jobId + '/script', { headers: { ..._sk } }).then(j),
  }

  const historyAndFolders = {
    ackCron: (id: string, summary: string, ts?: string) => post('/api/crons/' + id + '/ack', { summary, ts }).then(j),
    cronHistoryAll: (opts?: { offset?: number; limit?: number; jobId?: string }) => {
      const p = new URLSearchParams()
      if (opts?.offset != null) p.set('offset', String(opts.offset))
      if (opts?.limit != null) p.set('limit', String(opts.limit))
      if (opts?.jobId) p.set('job_id', opts.jobId)
      return fetch('/api/crons/history' + (p.toString() ? '?' + p : ''), { headers: { ..._sk } }).then(j)
    },

    // Cron Folders
    cronFolders: latestRead(() => fetch('/api/cron-folders').then(j)),
    createCronFolder: (name: string) => post('/api/cron-folders', { name }).then(j),
    updateCronFolder: (id: string, body: { name?: string }) =>
      fetch('/api/cron-folders/' + id, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(j),
    deleteCronFolder: (id: string) => del('/api/cron-folders/' + id).then(j),
  }

  return { jobs, historyAndFolders }
}
