/**
 * Local telemetry and usage readouts: crew-log projections, startup
 * telemetry, the per-session context trace and per-turn usage, WakaTime stats
 * and export, the beacon and collection privacy posture, and Kiro credit and
 * provider usage.
 *
 * The Kiro usage payload types stay defined in `api/client.ts`, next to the
 * view model normalized from them, so they are imported from there as types.
 *
 * `wakatimeExportDownload` is defined in `api/client.ts`: it reads
 * `api.wakatimeExportUrl` at call time, as it always has.
 */

import type { KiroUsagePayload, KiroUsageRefreshResponse } from '../client'
import type { ClientTransport } from './transport'

/** WakaTime coding-stats payload (GET /api/wakatime/stats). When the
 *  integration is off the endpoint returns { configured: false } instead. */
/** One row of a chat's spend split (`GET /api/usage/chat-spend`'s `by_*` lists).
 *  `usd` is present when the chat billed in both units: the row's dollar part. */
export type ChatSpendRow = { name: string; credits: number; turns: number; share_pct: number; usd?: number }

/** `GET /api/usage/chat-spend`: one chat's spend since its first turn. `credits`
 *  amounts are counted in `unit`; `usd` is the dollar part of a chat billed in both. */
export type ChatSpend = {
  slot: string
  unit: 'credits' | 'usd'
  credits: number
  turns: number
  credits_subagents: number | null
  /** True while the sub-agent part is being read for the first time. */
  subagents_pending: boolean
  usd: { credits: number } | null
  first_ts: number | null
  last_ts: number | null
  tokens: { input: number; output: number; cache_create: number; cache_read: number }
  tokens_reported: number
  by_model: ChatSpendRow[]
  by_agent: ChatSpendRow[]
  by_purpose: ChatSpendRow[]
}

export type WakaTimeStatsEntry = { name: string; total_seconds: number }

export type WakaTimeStats = {
  configured: boolean
  range?: string
  stats?: {
    total_seconds?: number
    daily_average?: number
    // WakaTime's headline and the dashboard's Languages bars count the
    // uncategorised "Other" bucket; total_seconds / daily_average omit it. On
    // an account that sends most time without a recognised language (agent
    // heartbeats land in Other), the classified-only figure is a fraction of
    // the real total. These are the include-other variants WakaTime.com's own
    // headline uses; they can be null on free accounts, so the reader falls
    // back to the classified field.
    total_seconds_including_other_language?: number | null
    daily_average_including_other_language?: number | null
    languages?: WakaTimeStatsEntry[]
    projects?: WakaTimeStatsEntry[]
  }
}

/** WakaTime OAuth connection state (GET /api/wakatime/oauth/status). `connected`
 *  gates the Disconnect control; `client_configured` tells the UI whether an
 *  OAuth app client id is set so it can prompt for setup before offering Connect. */
export type WakaTimeOauthStatus = {
  connected: boolean
  client_configured: boolean
}

/** Stacking dimensions `GET /api/usage/series` accepts. */
export type UsageSeriesDimension = 'channel' | 'agent' | 'model' | 'cohort'

/** One stack layer: a per-day value for every entry of the payload's `dates`.
 *  `kind` separates a real bucket from the two reserved layers (`other`, the
 *  fold of everything past the top-N, which carries how many buckets it holds;
 *  `unattributed`, rows whose dimension value was never recorded). */
export type UsageSeriesLayer = {
  key: string
  kind: 'bucket' | 'other' | 'unattributed'
  values: number[]
  total: number
  members?: number
}

/** What the series stacks: each turn's credits (kiro-cli, KAS) or its dollar
 *  cost (a harness that bills in dollars, such as Claude Code). */
export type UsageSeriesMetric = 'credits' | 'cost'

/** Dense local-day axis plus layers in stack order, bottom first. `truncated`
 *  says the window held more turns than the server retains; `dropped_rows` is
 *  how many of the oldest it left out and `complete_from` the first day it kept
 *  whole (null when none is), so the chart can say so rather than present a
 *  shortened window as the whole one. */
export type UsageSeriesPayload = {
  dates: string[]
  /** The value stacked; a server that predates the field stacks credits. */
  metric?: UsageSeriesMetric
  series: UsageSeriesLayer[]
  total: number
  truncated: boolean
  dropped_rows: number
  complete_from: string | null
}

/** The agent-rendered controls a click can be reported for. Mirrors
 *  `UI_CONTROL_VALUES` in `src/kiro_crew/metrics/feature_usage.py`; the server
 *  counts any other value as `other`. */
export type UiControl =
  | 'option_chip'
  | 'question_card_answer'
  | 'question_card_freetext'
  | 'followup_start_worktree'
  | 'followup_start_chat'
  | 'followup_add_session'
  | 'followup_skip'

/** The first-run steps the dashboard reports, and how each can end. Mirrors
 *  `ONBOARDING_REPORTED_STEP_VALUES` and `ONBOARDING_ACTION_VALUES` in
 *  `src/kiro_crew/metrics/feature_usage.py`; the server counts any other value
 *  as `other`. */
export type OnboardingStepReport =
  | { step: 'start'; action: 'sign_in' | 'kiro_cli' | 'own_harness' | 'skip' }
  | { step: 'import' | 'tour'; action: 'done' | 'skip' }

/** One app view the dashboard reports (POST /api/telemetry/app-view). The server
 *  resolves the app's public id and version from `app` itself and counts any
 *  other `surface` as `other`; mirrors `APP_OPENED_SURFACE_VALUES` and
 *  `APP_FOREGROUND_SURFACE_VALUES` in `src/kiro_crew/metrics/feature_usage.py`,
 *  less `shortcut`, which only the desktop shell sends (`electron/app-window-host.js`). */
export type AppViewReport =
  | { app: string; surface: 'page' | 'popout' | 'desktop'; event: 'opened' }
  | { app: string; surface: 'page' | 'popout'; event: 'foreground'; seconds: number }

export function createTelemetryEndpoints({ get, post, j, jfetch: fetch }: ClientTransport) {
  const usageReadouts = {
    /** Count one click on an agent-rendered control (POST
     *  /api/telemetry/ui-control, 204). Only the control's kind is sent. */
    reportUiControlClick: (control: UiControl) => post('/api/telemetry/ui-control', { control }),
    /** Count one finished first-run step (POST /api/telemetry/onboarding-step,
     *  owner only, 204). Only the step and how it ended are sent. */
    reportOnboardingStep: (report: OnboardingStepReport) => post('/api/telemetry/onboarding-step', report),
    /** Count one app open or one foreground span (POST /api/telemetry/app-view,
     *  owner only, 204). `keepalive`, so a span sent from `pagehide` outlives the
     *  page; the body is well under the browser's keepalive cap. */
    reportAppView: (report: AppViewReport) =>
      fetch('/api/telemetry/app-view', {
        method: 'POST',
        keepalive: true,
        headers: { 'Content-Type': 'application/json', 'X-Session-Key': 'dashboard:ui' },
        body: JSON.stringify(report),
      }),
    /** The five session folds of a crew log, keyed by name, in ONE request.
     *
     *  The batch route is what makes the answer coherent: it resolves the session
     *  once and folds once, so all five values come from the same file at the same
     *  moment. Five per-name requests could not promise that -- a session replaced
     *  while they were in flight would leave some describing the unit going away and
     *  some the one arriving, and the panel would show a mix it cannot detect.
     *
     *  Each fold still carries its OWN `seq`, because they really do differ: an entry
     *  advances the folds it belongs to and leaves the rest where they were. */
    sessionCrewLogProjections: async (slot: string) => {
      const body = await fetch(`/api/sessions/${encodeURIComponent(slot)}/crew-log/projections`).then(j)
      const read = body as {
        projections?: Record<string, unknown>
        unit?: unknown
        resolved?: unknown
        writes_drained?: unknown
        recording?: unknown
        flag_value?: unknown
        flag_recognised?: unknown
        env_file?: unknown
      }
      return {
        folds: read.projections ?? {},
        // The unit these folds came from. A pushed `session_projection` frame names
        // its unit and is applied only when it names this one. Empty from an older
        // gateway, which pushes no such frame.
        unit: typeof read.unit === 'string' ? read.unit : '',
        // Whether a unit was NAMED for the id sent. An empty fold cannot say why it
        // is empty, and the two reasons need different words on screen: a slot that
        // never recorded anything, versus one whose ACP session was torn down and
        // whose record is still on disk under the retired id.
        resolved: read.resolved !== false,
        // False when the writer still owed this process entries as the fold was
        // taken, so the value may be behind the record. Absent reads as drained: an
        // older gateway does not send the field and did not race either.
        writesDrained: read.writes_drained !== false,
        // False only when the gateway says recording is switched off. Absent reads as
        // on: an older gateway does not send the field.
        recording: read.recording !== false,
        // The KIROCREW_CREW_LOG value that switched it off, so the panel can quote it.
        // Empty when the gateway does not send one.
        flagValue: typeof read.flag_value === 'string' ? read.flag_value : '',
        // False when that value is not one of the switch-off spellings.
        flagRecognised: read.flag_recognised !== false,
        // The `.env` the gateway reads; the default home's when the gateway sends none.
        envFile: typeof read.env_file === 'string' && read.env_file ? read.env_file : '~/.kiro/crew/.env',
      }
    },
    /** The conductor's accepted work, not worker-reported completion. */
    sessionWorkProjection: (slot: string) =>
      get(`/api/sessions/${encodeURIComponent(slot)}/crew-log/projection/work`).then(j),
    /** The Telemetry panel's payload. `range` is a query string (`days=7`, or
     *  `since=<epoch>&until=<epoch>`); the gateway clamps it and echoes the window
     *  it actually used as `window_days` / `window_start` / `window_end`. */
    telemetryStartup: (range = '') => fetch('/api/telemetry/startup' + (range ? '?' + range : '')).then(j),
    // Per-turn context injection breakdown for one session. Independent of the
    // telemetry main switch: the usage rows it reads are always written.
    telemetryContextTrace: (slot: string) =>
      fetch('/api/telemetry/context-trace?slot=' + encodeURIComponent(slot)).then(j),
    /** One kept turn's whole panel, read when the Context panel picks a past turn:
     *  the trace carries only the chart's numbers per turn. 404 once the turn has
     *  left the 30 kept turns. */
    telemetryContextTurn: (slot: string, turn: number) =>
      fetch('/api/telemetry/context-trace?slot=' + encodeURIComponent(slot) + '&turn=' + encodeURIComponent(String(turn))).then(j),
    /** The text one turn sent the agent, secrets masked; the dashboard owner only.
     *  403 `owner_only` for anyone else, 404 `not_kept` once the gateway no longer
     *  holds it (newest turns only, in memory, none for a restricted chat), 404
     *  `too_long` when the prompt was over the gateway's size cap and never kept. */
    telemetryPromptAsSent: (slot: string, turn: number): Promise<{ text: string }> =>
      fetch('/api/telemetry/prompt-as-sent?slot=' + encodeURIComponent(slot) + '&turn=' + encodeURIComponent(String(turn))).then(j),
    /** Per-turn usage rows for one session — the Spend table's drill-down.
     *  Same always-written row store as the context trace; the dashboard reads
     *  every row (the endpoint's app-ownership filter applies to app callers).
     *  `range` is the same query string the panel's payload was fetched with. */
    usageTurns: (slot: string, range = '') =>
      fetch('/api/usage/turns?slot=' + encodeURIComponent(slot) + (range ? '&' + range : '')).then(j),
    /** One chat's spend since its first turn, from the same rows as `usageTurns`:
     *  totals, tokens, compactions, and the split by model, agent and purpose. */
    usageChatSpend: (slot: string) =>
      get('/api/usage/chat-spend?slot=' + encodeURIComponent(slot)).then(j) as Promise<ChatSpend>,
    /** The Usage tab's stacked spend-over-time series: whole-install credits by
     *  one dimension; the same always-written row store as `usageTurns`, with no
     *  slot filter, which is why the route refuses app tokens. */
    usageSeries: (by: UsageSeriesDimension, metric: UsageSeriesMetric = 'credits') =>
      get(`/api/usage/series?by=${encodeURIComponent(by)}${metric === 'credits' ? '' : `&metric=${metric}`}`).then(j) as Promise<UsageSeriesPayload>,
    /** WakaTime coding stats for a named range. Returns { configured: false }
     *  when the integration is off; a 502 body carries { code: 'upstream_unavailable' }. */
    wakatimeStats: (range: string) =>
      fetch('/api/wakatime/stats?range=' + encodeURIComponent(range)).then(j) as Promise<WakaTimeStats>,
    /** Download URL for the billable-hours export. The browser navigates to it so
     *  the CSV/JSON arrives via the endpoint's own Content-Disposition. */
    wakatimeExportUrl: (start: string, end: string, format: 'csv' | 'json') =>
      `/api/wakatime/export?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}&format=${format}`,
    /** OAuth connection state for the settings Connect/Disconnect control. */
    wakatimeOauthStatus: () =>
      fetch('/api/wakatime/oauth/status').then(j) as Promise<WakaTimeOauthStatus>,
    /** Start the OAuth read-auth flow. Returns the WakaTime authorize URL the
     *  browser navigates to; the backend sets the CSRF state cookie on this call. */
    wakatimeOauthAuthorize: () =>
      post('/api/wakatime/oauth/authorize').then(j) as Promise<{ authorize_url: string }>,
    /** Revoke and clear the stored tokens, returning the integration to API-key auth. */
    wakatimeOauthDisconnect: () =>
      post('/api/wakatime/oauth/disconnect').then(j) as Promise<{ disconnected: boolean }>,
  }

  const privacyPosture = {
    beaconStatus: () => fetch('/api/telemetry/beacon').then(j),
    /** Local metric-collection posture for the Privacy panel's recording switch.
     *  Separate from telemetryStartup(), which parses every shard in the window. */
    collectionStatus: () => fetch('/api/telemetry/collection').then(j),
  }

  const creditUsage = {
    /** `account` is an opaque tag of the signed-in account (absent when unknown). */
    sessionsUsage: () => fetch('/api/sessions/usage').then(j) as Promise<{ usage?: KiroUsagePayload; account?: string }>,
    /**
     * Refresh the credit reading now (the account modal's Refresh button). Same
     * `{usage}` envelope as `sessionsUsage`, so `parseKiroUsagePayload` reads
     * both. `skipped: 'scrape_parked'` (with `retry_after` seconds) means the
     * free API returned no plan and the gateway has parked the `/usage` scrape
     * after repeated failures, so no new reading was fetched: `usage` is a
     * same-identity prior reading dimmed `stale`, or an unavailable marker. The
     * one refusal is 409 `refresh_in_flight` while a refresh is already running.
     */
    sessionsUsageRefresh: () => post('/api/sessions/usage/refresh').then(j) as Promise<KiroUsageRefreshResponse>,
    providerUsage: () => fetch('/api/usage').then(j),
  }

  const kiroUsage = {
    // A graceful no-op on a public install, where Kiro usage is stubbed; the
    // panels render empty when the feature is absent.
    kiroUsage: () => fetch('/api/usage/kiro').then(j),
    /** One calendar year's totals for the Wrapped story and share images. */
    usageWrapped: (year: number) => fetch(`/api/usage/wrapped?year=${year}`).then(j),
  }

  return { usageReadouts, privacyPosture, creditUsage, kiroUsage }
}
