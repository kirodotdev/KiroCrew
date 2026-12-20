/** The `dashboard` status frame, and reloading a tab whose bundle is stale
 *  after a gateway update.
 *
 *  A status frame is stored unless it proves the bundle stale. Two
 *  independent signals: the `dashboard` status frame's `version` and
 *  served-bundle hash moving between pushes, which reaches every open tab;
 *  and the per-tab restart latch an in-app update (or a plain restart, unless
 *  the tab that asked waits through it) arms on its `restarting` step, which
 *  the next reconnect consumes, so the tab that watched the update reloads at
 *  once, before any status frame arrives. */
import { useMemo, useRef } from 'react'
import type { AppDispatch, RootState } from '../../store'
import { sseStatus, setUpdateProgress } from '../../store/dashboardSlice'
import { noteSignInCommand } from '../../api/signInCommand'
import type { StatusData } from '../../types'
import type { FrameData } from './frames'
import { reprobeStaleShellOnFirstFrame } from '../../lib/staleShellHeal'
import { clearShellHttpCache } from '../../lib/shellHttpCache'
import { UPDATE_RESTART_LATCH_TTL_MS, clearGatewayRestart, noteGatewayRestart, takeRestartKeepsTab } from '../../lib/gatewayRestart'

/** sessionStorage key latched when an in-app update, or a plain restart the
 *  tab that asked for it does not wait through, reaches its `restarting`
 *  step. The gateway then execs itself and the socket drops; on the next
 *  successful reconnect the latch tells this tab to reload — the signal the
 *  version comparison cannot give when a git checkout rebuilds the SAME
 *  version. Its value is the time it was armed and the page load that armed
 *  it: only that page needs it (other tabs recover via the bundle-id
 *  comparison), and sessionStorage outlives the page, into a reload or a tab
 *  duplicated from it. */
export const UPDATE_RESTART_LATCH_KEY = 'mc-update-restarting'

/** How long the latch stays honored. A restart resolves in seconds; a latch
 *  older than this belongs to an update the user cancelled or that died
 *  before exec, and reloading over an unrelated later reconnect would look
 *  like the app randomly refreshing itself. Defined with the shell's pending
 *  restart (`lib/gatewayRestart`), which honours a request the same time. */
export { UPDATE_RESTART_LATCH_TTL_MS }

/** This page load: Resource Timing's origin of this document, the id
 *  main.tsx gives the stale-chunk reload budget. Another load that reads the
 *  latch began after it was armed, so after the arming page had booted and
 *  connected: their origins lie that far apart, far wider than any browser
 *  coarsens this clock. */
const thisPageLoad = (): string => String(performance.timeOrigin)

/** Read-and-clear the restart latch. True only when a fresh latch this page
 *  load armed existed — the caller reloads exactly once per latched update.
 *  Clears a stale latch too, so an abandoned update cannot linger into a
 *  later session, and one another page load armed (or one with no page, as
 *  an older bundle writes it, which only a later load can read with this
 *  code): that load has its own ways onto the new bundle, the bundle-id
 *  comparison below and the stale-shell heal. */
export function consumeUpdateRestartLatch(now: number = Date.now()): boolean {
  let raw: string | null = null
  try { raw = sessionStorage.getItem(UPDATE_RESTART_LATCH_KEY) } catch { return false }
  if (raw === null) return false
  try { sessionStorage.removeItem(UPDATE_RESTART_LATCH_KEY) } catch { /* best effort */ }
  const [armedAt, armedBy] = raw.split(' ')
  const at = Number(armedAt)
  return armedBy === thisPageLoad() && Number.isFinite(at) && now - at < UPDATE_RESTART_LATCH_TTL_MS
}

/** An `update_progress` frame: arm or clear the latch, then show the step. */
export function handleUpdateProgress(dispatch: AppDispatch, data: FrameData): void {
  const prog = data as { step: string; detail: string }
  // `cleared`: an apply ended with no terminal frame of its own (deferred,
  // stopped, incompatible), and the gateway dropped its progress. Nothing is
  // installing, so the store holds none, as the status read for a new tab does.
  if (prog.step === 'cleared') {
    dispatch(setUpdateProgress(null))
    return
  }
  // `restarting` is the last event before the gateway execs itself
  // and this socket dies — latch it so the reconnect handler knows
  // the next successful connect is a post-update gateway and this
  // tab's bundle must be reloaded (a same-version rebuild moves
  // neither `version` nor anything else the tab compares).
  if (prog.step === 'restarting') {
    if (!takeRestartKeepsTab()) {
      try { sessionStorage.setItem(UPDATE_RESTART_LATCH_KEY, `${Date.now()} ${thisPageLoad()}`) } catch { /* best effort */ }
    }
    noteGatewayRestart()
  } else if (prog.step === 'failed' || prog.step === 'error' || prog.step === 'done') {
    // A failure AFTER `restarting` was pushed (invalid exe path) means
    // no exec is coming — an armed latch would reload over the next
    // unrelated blip. `done` ends a staged install: no exec is coming, same cleanup.
    try { sessionStorage.removeItem(UPDATE_RESTART_LATCH_KEY) } catch { /* best effort */ }
    clearGatewayRestart()
  }
  // `done` is kept, not cleared: a staged install (the new version waits for the
  // next restart) ends on it, and the update flow reads it to say so.
  dispatch(setUpdateProgress(prog))
}

/**
 * Status fields that move on every push while the dashboard is idle, and that
 * no dashboard surface reads from the store. The gateway sends them for the
 * CLI and other `/api/status` clients; Overview and Services derive uptime
 * from `start_time` with their own clock.
 */
const VOLATILE_STATUS_KEYS: ReadonlySet<string> = new Set([
  'uptime', 'uptime_secs', 'messages_received', 'cron', 'stats', 'stats_summary',
  'gateway_rss_mb', 'yolo_remaining_secs', 'server_now',
])

/** A comparable key for a frame's non-volatile fields. */
function stableStatusKey(data: StatusData): string {
  return JSON.stringify(data, (key, value) => (VOLATILE_STATUS_KEYS.has(key) ? undefined : value))
}

/** Reload this tab onto the gateway's new build. In the desktop shell the
 *  dashboard origin's HTTP cache is evicted first (lib/shellHttpCache): a
 *  reload reads that cache, and an entry the old build left there can bring
 *  the window back blank. A browser reloads at once, as before. `pending` is
 *  set while the shell purges, so the frames that arrive meanwhile change
 *  nothing on a page that is about to leave. It is cleared once the purge
 *  settles, before the reload: a `beforeunload` guard (an unsaved editor) can
 *  cancel that reload and keep the page open, and its later frames must then
 *  flow again, as they did when a cancelled reload had no purge before it. */
function reloadOntoNewBuild(pending: { current: boolean }): void {
  const cleared = clearShellHttpCache()
  if (!cleared) {
    window.location.reload()
    return
  }
  pending.current = true
  void cleared.then(() => {
    pending.current = false
    window.location.reload()
  })
}

export interface BundleReload {
  /** A `dashboard` status frame: reload on a new version or bundle, else
   *  store the status. */
  onDashboardStatus(data: StatusData): void
}

export function useBundleReload(
  dispatch: AppDispatch,
  getDashboard?: () => Pick<RootState['dashboard'], 'status'>,
): BundleReload {
  // The last status frame's version and served-bundle hash. Kept across
  // reconnects on purpose, so a restarted gateway with a new version or
  // bundle reloads this tab on its first status frame. A same-version
  // rebuild (a git checkout's in-app update) moves the bundle id while
  // `version` stays put, so it is the cross-push comparison that catches the
  // case the version check cannot — and it reaches every open tab, not just
  // the one that clicked Update. '' from the server means "no built bundle /
  // unknown" and is never treated as a change in either direction.
  const lastVersionRef = useRef<string | null>(null)
  const lastBundleIdRef = useRef<string | null>(null)
  // The non-volatile key of the last frame this hook stored, and the status
  // object the store held right after it. A frame is skipped only while both
  // still describe the store: no other writer (an `/api/status` reply) has
  // replaced the status.
  const lastStoredRef = useRef<{ key: string; status: StatusData | null } | null>(null)
  // Set while a reload onto a new build waits for the shell's cache purge.
  const reloadingRef = useRef(false)

  return useMemo<BundleReload>(() => ({
    onDashboardStatus(data) {
      // Every frame, ahead of the skip below: the sign-in sentences read it
      // outside the store.
      noteSignInCommand(data.sign_in_command)
      if (reloadingRef.current) return
      // Detect server version change → full reload (actual update)
      const prev = lastVersionRef.current
      const next = data.version
      if (next) lastVersionRef.current = next
      // Same rule for the served-bundle hash: a git checkout's in-app
      // update rebuilds the SAME version, so `version` never moves and
      // only the bundle id records that this tab's JS is now stale.
      const prevBundle = lastBundleIdRef.current
      const nextBundle = data.bundle_id
      if (nextBundle) lastBundleIdRef.current = nextBundle
      if ((prev && next && prev !== next)
          || (prevBundle && nextBundle && prevBundle !== nextBundle)) {
        reloadOntoNewBuild(reloadingRef)
        return
      }
      // This frame is the baseline, so the comparison above cannot tell a
      // shell older than the gateway apart. The stale-shell heal can, if its
      // boot probe ran before this socket connected (a tab opened while the
      // gateway restarted boots the service worker's cached shell).
      if (prev === null) reprobeStaleShellOnFirstFrame()
      // The gateway pushes every 5 s and each frame differs from the last only
      // in its counters. Storing such a frame replaces `status` and runs every
      // store subscriber for no visible change, hidden tabs included. Skip it
      // when nothing a surface reads has changed.
      const key = stableStatusKey(data)
      const held = getDashboard?.()
      const last = lastStoredRef.current
      if (held && last && held.status != null && held.status === last.status && last.key === key) {
        return
      }
      dispatch(sseStatus(data))
      lastStoredRef.current = { key, status: getDashboard?.().status ?? null }
    },
  }), [dispatch, getDashboard])
}
