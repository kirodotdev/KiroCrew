/**
 * Automation triggers: agent lifecycle hooks (including kiro hooks) and
 * inbound webhooks with their tokens, contexts, test delivery and on/off
 * switch.
 */

import type { ClientTransport } from './transport'
import { createWatchEndpoints } from './watches'

/* ── Inbound webhooks (GET /api/webhooks) ──
 * Shapes mirror the pinned backend contract. Both one-time secrets — the bearer
 * token and the HMAC signing secret — only ever appear in
 * `WebhookTokenCreated`, from the create call; `GET /api/webhooks` never echoes
 * either one. */

export type WebhookFreshness = 'fresh' | 'stale' | 'expired'

export type WebhookOutcome =
  | 'completed' | 'degraded' | 'timeout' | 'error' | 'rejected_capacity' | 'unauthorized'
  | 'disabled'
  /** A message to a connection's chat or Bot: taken, or refused with the reason in `detail`. */
  | 'delivered' | 'undelivered'

/** The one place a connection's messages go: `chat` (id = slot key), `bot` (id = slug)
 *  or `new`, a new chat for each message (id = agent name, '' for the default agent). */
export type WebhookTargetKind = 'chat' | 'bot' | 'new'

export interface WebhookTarget {
  kind: WebhookTargetKind
  id: string
  /** The chat's title now, or the name at creation when the chat is not loaded; a Bot's
   *  config name. */
  label: string
  /** A Bot only: the name people see. From the list, not from a create or rotate answer. */
  display_name?: string
}

export interface WebhookTokenEntry {
  id: string
  label: string
  /** Leading, non-secret slice of the raw token, e.g. `kc_whk_4f2b`. */
  display_prefix: string
  last4: string
  created_at: number
  /** null / 0 until the token authorizes its first call. */
  last_used_at: number | null
  /** True when a caller using this token must also send a timestamp + HMAC
   *  signature of the raw body. The signing secret itself is never in this
   *  payload — it is returned once, from the create call. Legacy config tokens
   *  have no signing secret, so they report false. */
  require_signature: boolean
  /** True for the legacy `hooks.webhook_token` config scalar, which cannot be
   *  deleted from the dashboard. */
  legacy: boolean
  /** Operator-owned destination. Empty only for legacy or pre-routing rows. */
  agent: string
  /** Per-source admission switch; absent historical rows normalize to true. */
  enabled: boolean
  /** Set on a connection (Settings > Webhooks); null on a token that starts isolated
   *  runs through `/api/hooks/agent`. Absent from an older gateway, like the rest below. */
  target?: WebhookTarget | null
  /** What the agent is asked to do with each message; '' for none. */
  instruction?: string
  /** '' when the owner made it, `app:<name>` for an app, else the session key of the
   *  agent that did. */
  created_by?: string
  /** Epoch seconds; null when it has no end date. */
  expires_at?: number | null
  rotated_at?: number | null
  /** Until when the token a rotation replaced still works; null when it does not. */
  previous_until?: number | null
}

export interface WebhookContextEntry {
  hook_id: string
  session_key: string
  registered_at: number
  age_seconds: number
  freshness: WebhookFreshness
  context_summary: string
  context_chars: number
  /** The memory store the hook runs on; absent from an older gateway, empty
   *  when the row has no execution record. */
  store_id?: string
}

export interface WebhookRunRecord {
  id: string
  /** null for a 401 — the caller is unknown at that point. */
  hook_id: string | null
  session_key: string
  name?: string
  outcome: WebhookOutcome
  started_at: number
  duration_ms: number
  result_chars: number
  token_id: string | null
  delivered: boolean
  detail?: string
}

export interface WebhooksView {
  /** Effective state: `has_tokens && switch_on`. */
  enabled: boolean
  /** The kill switch on its own. False ⇒ every inbound call is answered
   *  with 503 before any auth work, while tokens and history are kept. */
  switch_on: boolean
  /** True when at least one token exists (stored or legacy). */
  has_tokens: boolean
  url: string
  /** Where a connection's messages are sent (`POST /api/hooks/send`). */
  send_url?: string
  slots: { in_use: number; max: number }
  limits: {
    session_key_prefix: string
    message_max: number
    timeout_default: number
    timeout_max: number
    max_concurrent: number
    /** Raw request-body cap in bytes. Optional: a server predating the cap
     *  omits it, and the page falls back rather than rendering `undefined`. */
    body_max_bytes?: number
    /** Accepted clock skew, in seconds, for a signed request's timestamp. */
    signature_window_seconds: number
  }
  tokens: WebhookTokenEntry[]
  contexts: WebhookContextEntry[]
  runs: WebhookRunRecord[]
}

export interface WebhookTokenCreated {
  ok: boolean
  /** The raw secret — returned exactly once and unrecoverable afterwards. */
  token: string
  /** The HMAC signing secret — also returned exactly once. Absent when the
   *  token was minted bearer-only (`require_signature: false`). */
  signing_secret?: string
  /** Where to send messages, for a connection's token. */
  url?: string
  entry: WebhookTokenEntry
}

export interface WebhookTestResult {
  ok: boolean
  status: number
  session_key?: string
  error?: string
}

export function createHooksEndpoints(transport: ClientTransport) {
  const { post, put, del, j, jfetch: fetch } = transport
  const triggers = {
    // Hooks
    hooks: () => fetch('/api/hooks').then(j),
    kiroHooks: () => fetch('/api/kiro-hooks').then(j),
    rescanKiroHooks: () => post('/api/kiro-hooks/rescan', {}).then(j) as Promise<{ ok: boolean; agent_spec_rewritten?: boolean }>,
    createHook: (body: object) => post('/api/hooks', body).then(j),
    updateHook: (id: string, body: object) => put('/api/hooks/' + id, body).then(j),
    deleteHook: (id: string) => del('/api/hooks/' + id).then(j),
    toggleHook: (id: string) => post('/api/hooks/' + id + '/toggle', {}).then(j),
    testHook: (id: string, context?: string) => post('/api/hooks/' + id + '/test', { context: context || 'test' }).then(j),
    // Inbound webhooks (POST /api/hooks/agent) — token store, registered
    // contexts, run history. All dashboard-authed; the webhook bearer token is
    // never used from the browser.
    webhooks: () => fetch('/api/webhooks').then(j),
    // `require_signature` defaults to true server-side; a destination is required
    // for every newly created first-class source.
    createWebhookToken: (label: string, requireSignature = true, agent = '') =>
      post('/api/webhooks/tokens', {
        label,
        require_signature: requireSignature,
        agent,
      }).then(j),
    /** A connection: one token bound to one chat, Bot or new chat per message. */
    createWebhookConnection: (body: {
      label: string
      target: { kind: WebhookTargetKind; id: string }
      instruction?: string
      require_signature?: boolean
    }) => post('/api/webhooks/tokens', body).then(j) as Promise<WebhookTokenCreated>,
    /** A new secret for the same token; the old one works for `overlapSeconds` more. */
    rotateWebhookToken: (id: string, overlapSeconds: number) =>
      post('/api/webhooks/tokens/' + encodeURIComponent(id) + '/rotate', {
        overlap_seconds: overlapSeconds,
      }).then(j) as Promise<WebhookTokenCreated>,
    updateWebhookToken: (
      id: string,
      patch: { agent?: string; enabled?: boolean; label?: string; instruction?: string },
    ) => fetch('/api/webhooks/tokens/' + encodeURIComponent(id), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }).then(j),
    deleteWebhookToken: (id: string) => del('/api/webhooks/tokens/' + encodeURIComponent(id)).then(j),
    deleteWebhookContext: (hookId: string) => del('/api/webhooks/contexts/' + encodeURIComponent(hookId)).then(j),
    testWebhook: (message?: string, agent?: string) => post('/api/webhooks/test', { message, agent }).then(j),
    setWebhooksEnabled: (enabled: boolean) => post('/api/webhooks/switch', { enabled }).then(j),
    // Event watches, in Settings > Webhooks beside them.
    ...createWatchEndpoints(transport),
  }

  return { triggers }
}
