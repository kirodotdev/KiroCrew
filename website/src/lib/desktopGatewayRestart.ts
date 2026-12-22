/**
 * The desktop app's own restart of the gateway it runs, in one place: whether the
 * app runs the gateway this page shows, and the restart through it.
 *
 * `window.gatewayRestartAPI` is the bridge the app's preload exposes
 * (electron/preload.js). The app restarts its gateway by stopping it and starting
 * a new process (electron/runtime/gateway/user-restart.js), never with the
 * gateway's own `POST /api/restart`, which execs in place: same pid, and a restart
 * the app's supervisor cannot follow. `api.restartGateway` and Settings → About's
 * row (`DesktopGatewayRestartRow`) both restart through here.
 */
import { ApiError } from '../api/apiError'
import { i18nT } from '../i18n/t'

/** Whether the desktop app runs the gateway this page shows: true only in the
 *  app's main window, on a gateway the app spawned and still runs. A plain
 *  browser, a window on a remote crew, a gateway the app only adopted, a bridge
 *  with no `available`, a refusal and any answer but `true` read as no. */
export async function desktopGatewayRestartAvailable(): Promise<boolean> {
  const bridge = typeof window === 'undefined' ? undefined : window.gatewayRestartAPI
  if (typeof bridge?.available !== 'function') return false
  try {
    return (await bridge.available()) === true
  } catch {
    return false
  }
}

/** A restart the gateway granted for the app's stop, and how to give it back. */
export interface DesktopRestartClaim {
  claim: string
  giveBack: () => Promise<void>
}

/**
 * Restart the gateway through the desktop app. `before` runs first and throws to
 * stop: the running-work question. It may resolve to a claim on the gateway, which
 * `api.restartGateway` takes: the app sends it with its stop, so a claim that has
 * expired stops nothing, and it is given back when the app does not take the
 * restart. About's row asks only the question
 * (`api.confirmRestartIfWorkRunning`): its restart goes on during a worktree
 * removal or a cutover, as quitting the app does.
 * Resolves `{ok: true, status: "restarting"}` once the app has taken the restart:
 * its splash then replaces this page. An app that cannot restart now, or a bridge
 * that fails, rejects with an `ApiError` (409, `desktop_restart_unavailable`), as
 * a refused POST does: no restart is coming.
 */
export async function restartGatewayThroughDesktopApp(
  before: () => Promise<void | DesktopRestartClaim>,
): Promise<{ ok: true; status: 'restarting' }> {
  const claimed = await before()
  const bridge = typeof window === 'undefined' ? undefined : window.gatewayRestartAPI
  const answer = typeof bridge?.restart === 'function'
    ? await (claimed ? bridge.restart(claimed.claim) : bridge.restart()).catch(() => 'unavailable')
    : 'unavailable'
  if (answer === 'restarting') return { ok: true, status: 'restarting' }
  if (claimed) await claimed.giveBack()
  const error = i18nT('pages.settings.aboutPanel.desktop_restart_unavailable')
  throw new ApiError(409, error, JSON.stringify({ ok: false, error, code: 'desktop_restart_unavailable' }))
}
