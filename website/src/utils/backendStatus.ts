/**
 * Banner copy for an app whose backend is repeatedly failing to restart.
 *
 * The gateway's health supervisor restarts an enabled app's backend after an
 * unexpected exit (see `_restart_exited_backend` in the backend). After a bounded
 * fast ramp it drops to a slow steady retry cadence and records that state on the
 * app's `backend_status.restart_exhausted`. There is no terminal give-up — retries
 * continue while the app is enabled — so this is "repeatedly failing to come back",
 * not "gave up".
 *
 * This module turns that status fact into the `{ title, message }` a backend-
 * unavailable `ErrorNotice` renders, so the banner names the condition and the
 * toggle-to-retry action instead of the generic "unavailable". It is pure: no
 * network, no React, no side effects — a formatter the callers can unit-test and
 * render.
 */
import { i18nT } from '../i18n/t'

/** The restart-exhausted block the gateway puts on `backend_status`. */
export interface RestartExhausted {
  /** The fast-attempt ceiling the ramp exhausted before dropping to the steady cadence. */
  attempts: number
}

/** The `backend_status` block the dashboard reads from `GET /api/apps`. */
export interface BackendStatus {
  running?: boolean
  /** The gateway started a moment ago and its start of this server is not over yet. */
  starting?: boolean
  port?: number
  healthy?: boolean
  pid?: number
  restart_exhausted?: RestartExhausted | null
}

export interface BackendUnavailableNotice {
  title: string
  message: string
}

/** How often a page that shows an app's server reads the list again while one starts. */
const STARTING_REREAD_MS = 3_000

/** `refetchInterval` for the app list on such a page: nothing says when a start ends, so the
 *  list is read again until none is under way. */
export function startingRereadMs(apps: { enabled?: boolean; backend_status?: BackendStatus }[] | undefined): number | false {
  return Array.isArray(apps) && apps.some(app => app.enabled && app.backend_status?.starting) ? STARTING_REREAD_MS : false
}

/** The notice of an enabled app whose own server does not run, or `null` while it runs or starts. */
export function serverDownNotice(appLabel: string, status: BackendStatus | null | undefined): BackendUnavailableNotice | null {
  // A restart that worked runs again before its failed tries are cleared.
  if (status?.running || status?.starting) return null
  const repeated = restartExhaustedNotice(appLabel, status)
  if (repeated || status?.running !== false) return repeated
  return { title: i18nT('apps.backend.server_down'), message: i18nT('apps.backend.server_down_retry', { app: appLabel }) }
}

/**
 * The restart-exhausted banner copy for `appLabel`, or `null` when the backend is
 * not in that state. `appLabel` is the app's display name (what the user sees),
 * not its slug. Returning `null` keeps the caller rendering its generic
 * backend-unavailable copy when nothing special is happening.
 */
export function restartExhaustedNotice(
  appLabel: string,
  status: BackendStatus | null | undefined,
): BackendUnavailableNotice | null {
  const exhausted = status?.restart_exhausted
  if (!exhausted) return null
  // `attempts` is the count the ramp exhausted; a non-finite or non-positive value
  // is a malformed payload, so fall back to 1 for a sensible plural rather than
  // rendering "failed 0 restarts".
  const count =
    Number.isFinite(exhausted.attempts) && exhausted.attempts > 0
      ? Math.floor(exhausted.attempts)
      : 1
  return {
    title: i18nT('apps.backend.restart_exhausted_title', { app: appLabel }),
    message: i18nT('apps.backend.restart_exhausted_message', { app: appLabel, count }),
  }
}
