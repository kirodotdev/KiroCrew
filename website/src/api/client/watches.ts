/**
 * Event watches (`/api/watches`): places the gateway checks on a schedule, each waking
 * one chat or Bot when something new appears. Owner-only on the gateway.
 */

import type { WebhookTarget } from './hooks'
import type { ClientTransport } from './transport'

export interface WatchEntry {
  id: string
  label: string
  source: string
  params: Record<string, string>
  target: WebhookTarget
  instruction: string
  interval_seconds: number
  enabled: boolean
  /** Why it is off: `owner`, or the code of the failure that paused it. */
  paused_reason: string
  created_at: number
  state: {
    /** False until the first check recorded what is there. */
    baseline: boolean
    /** That check could not record every open request. */
    partial: boolean
    failures: number
    error_code: string
    error: string
    /** Null also after a restart, until the next check: a quiet one is not stored. */
    last_checked_at: number | null
    last_woke_at: number | null
  }
}

export interface WatchSourceField {
  name: string
  label: string
  required: boolean
  help: string
  choices: string[]
}

export interface WatchSource {
  kind: string
  label: string
  min_interval_seconds: number
  fields: WatchSourceField[]
}

export interface WatchPreset {
  id: string
  label: string
  server_project: string
  params: Record<string, string>
}

export interface WatchesView {
  watches: WatchEntry[]
  sources: WatchSource[]
  presets: WatchPreset[]
  /** The connected MCP servers a watch may use. */
  servers: string[]
  /** The one switch for webhooks and watches. */
  switch_enabled: boolean
  max_watches: number
  default_interval_seconds: number
  max_interval_seconds: number
}

export interface NewWatch {
  label: string
  source: string
  params: Record<string, string>
  target: Pick<WebhookTarget, 'kind' | 'id'>
  instruction: string
  interval_seconds: number
}

/** What a check finds now; it wakes nobody. */
export type WatchTestResult =
  | { ok: false; code: string; error: string }
  | {
    ok: true
    count: number
    new: number
    baseline: boolean
    partial: boolean
    items: { id: string; title: string; status: string; url: string }[]
  }

export type WatchToolsResult =
  | { ok: false; code: string; error: string }
  /** With `error` the server has more tools than the list shows. */
  | { ok: true; tools: { name: string; description: string }[]; error?: string }

export function createWatchEndpoints({ post, patch, del, j, jfetch }: ClientTransport) {
  const path = (id: string) => `/api/watches/${encodeURIComponent(id)}`
  return {
    watches: (): Promise<WatchesView> => jfetch('/api/watches').then(j),
    createWatch: (watch: NewWatch): Promise<{ ok: boolean; watch: WatchEntry }> => post('/api/watches', watch).then(j),
    testWatch: (what: { id: string } | Pick<NewWatch, 'source' | 'params'>): Promise<WatchTestResult> =>
      post('/api/watches/test', what).then(j),
    updateWatch: (
      id: string,
      change: { enabled?: boolean; label?: string; instruction?: string; interval_seconds?: number },
    ): Promise<{ ok: boolean; watch: WatchEntry }> => patch(path(id), change).then(j),
    deleteWatch: (id: string): Promise<{ ok: boolean }> => del(path(id)).then(j),
    watchTools: (server: string): Promise<WatchToolsResult> =>
      jfetch(`/api/watches/tools?server=${encodeURIComponent(server)}`).then(j),
  }
}
