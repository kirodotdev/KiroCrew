/**
 * Dev Fleet API client — thin fetch wrapper for the routes the page calls.
 *
 * Most routes are served by the SPAWNED backend, reverse-proxied at
 * `/apps/dev-fleet/api/...`. Five are served by the gateway process itself under
 * `/api/apps/dev-fleet/...`: `pod-token` mints a pod's dashboard token, which the
 * pod refuses to issue to the sandboxed backend; `create-release-worktree`
 * checks out the newest stable tag, which must run at a strict tier with
 * credentials bind-masked: only a gateway-driven spawn gets that; and `pod-up`,
 * `pod-restart` and `pod-down` start, restart and stop a pod's unit, which the
 * sandbox may hide from the backend. `postGateway` targets that namespace, and the
 * manifest declares each route by its `permissions.api` entry.
 *
 * Make live and Restart are the gateway's own routes, which name no app:
 * `CUTOVER_PATH` (the live-target cutover, owner only) and `RESTART_PATH` (the
 * dashboard's restart). `postHost` sends them with the page's session; the
 * manifest declares each by its exact `permissions.api` entry.
 *
 * Failures are raised as the dashboard's own `ApiError` (from `api/client`),
 * which already carries the status and the raw body: this module only needs the
 * error SHAPE, not that client's request pipeline.
 */
import { apiErrorCode } from '../../api/apiError'
import { toApiError } from '../../api/client'

const BASE = '/apps/dev-fleet/api'
export const GATEWAY_BASE = '/api/apps/dev-fleet'

// eslint-disable-next-line @typescript-eslint/no-explicit-any
async function request<T = any>(path: string, opts?: RequestInit, base: string = BASE): Promise<T> {
  const url = base + path
  const res = await fetch(url, { credentials: 'same-origin', ...opts })
  if (!res.ok) {
    // Reuse the dashboard's own error shape rather than a second one: some
    // refusals are states to act on, not failures to report, and the caller
    // needs the STATUS to tell which -- the sync single-flight 409 names the run
    // already in flight, which is what lets the page attach its progress
    // stepper to it. Going through the shared factory rather than wording the
    // message here is what makes an interposed proxy's sign-in page reach a
    // toast as a remedy instead of as its own markup.
    throw await toApiError(res)
  }
  return res.json()
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function get<T = any>(path: string): Promise<T> {
  return request<T>(path)
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function post<T = any>(path: string, body: unknown): Promise<T> {
  return request<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

/** POST to a route the GATEWAY process serves (`/api/apps/dev-fleet/...`). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function postGateway<T = any>(path: string, body: unknown): Promise<T> {
  return request<T>(
    path,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    GATEWAY_BASE,
  )
}

/** The gateway's live-target cutover: Make live, its staged cancel and its undo. */
export const CUTOVER_PATH = '/api/gateway/live-target/cutover'
/** The dashboard's own restart, the one Settings → About uses. */
export const RESTART_PATH = '/api/restart'

/** POST to one of the gateway's own routes (`CUTOVER_PATH`, `RESTART_PATH`). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function postHost<T = any>(path: typeof CUTOVER_PATH | typeof RESTART_PATH, body: unknown): Promise<T> {
  return request<T>(
    '',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    path,
  )
}

/**
 * The live gateway's start identity now: `POST /api/restart` names none, so the page
 * waits for a different one. Null when the backend reports none or cannot be read.
 */
export async function gatewayStartId(): Promise<string | null> {
  try {
    const j = await get<{ start_id?: unknown }>('/health')
    const id = j?.start_id
    return typeof id === 'string' || typeof id === 'number' ? String(id) : null
  } catch {
    return null
  }
}

/**
 * Whether a refused restart was the gateway waiting out a worktree removal: it
 * answers `POST /api/restart` with 409 `removal_in_progress` while one runs, since
 * the restart would cut its `git worktree remove` mid-way.
 */
export function restartHeldByRemoval(e: unknown): boolean {
  return apiErrorCode(e) === 'removal_in_progress'
}
