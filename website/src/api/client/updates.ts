/**
 * Gateway updates and restart: the update check, changelog and releases,
 * apply/auto/channel, restart without update, the in-app update arm with its
 * status and dismissal, cancel and simulate.
 */

import type { UpdateCheckResult } from '../../types'
import { askAppConfirm } from '../../lib/appConfirm'
import {
  desktopGatewayRestartAvailable, restartGatewayThroughDesktopApp, type DesktopRestartClaim,
} from '../../lib/desktopGatewayRestart'
import { clearGatewayRestart, noteGatewayRestart } from '../../lib/gatewayRestart'
import { i18nT } from '../../i18n/t'
import { asWorkInFlight, WorkConfirmDeclined, workInFlightNotice, type WorkInFlight } from '../../utils/workInFlight'
import type { ClientTransport } from './transport'

export function createUpdatesEndpoints({ get, post, del, j, jfetch: fetch }: ClientTransport) {
  /**
   * The one confirmation for a restart that would cut running work. Every
   * caller of `restartGateway` gets it from here: the gateway answers with what
   * is running, this shows it, and `force: true` goes out only after the person
   * says yes. A "no" throws `WorkConfirmDeclined`, which callers treat as a quiet
   * cancel, not an error.
   */
  const confirmRestartUnderWork = async (work: WorkInFlight): Promise<void> => {
    const ok = await askAppConfirm({
      title: i18nT('components.updateFoundModal.work_running_title'),
      body: workInFlightNotice(work),
      confirmLabel: i18nT('components.updateFoundModal.restart_anyway'),
      layer: 'top',
    })
    if (!ok) throw new WorkConfirmDeclined(i18nT('components.updateFoundModal.restart_cancelled'))
  }

  /** `POST /api/restart` with `force: false`, then `force: true` once the person says yes. */
  const postRestart = async (extra: { desktop_stop?: true }, onConfirmed?: () => void): Promise<Response> => {
    const res = await post('/api/restart', { force: false, ...extra })
    if (res.status !== 409) return res
    const work = asWorkInFlight(await res.clone().json().catch(() => null))
    if (!work) return res
    await confirmRestartUnderWork(work)
    onConfirmed?.()
    return post('/api/restart', { force: true, ...extra })
  }

  /**
   * Claim the restart on the gateway for the desktop app's stop. The claim is the
   * last thing before that stop, after the running-work question, so a worktree
   * removal or a cutover that began while the dialog was open still refuses the
   * restart, and no such work, new turn or app update can begin while it is held.
   * The gateway drops an abandoned claim by itself, and refuses the app's stop then.
   */
  const claimDesktopRestart = async (): Promise<DesktopRestartClaim> => {
    const { claim } = await j(await postRestart({ desktop_stop: true })) as { claim: string }
    return { claim, giveBack: async () => { await post('/api/restart', { release: claim }).catch(() => null) } }
  }

  /**
   * Restart the gateway without updating. Asked with `force: false` first: while
   * work is running the gateway answers 409 `work_in_flight` and restarts nothing.
   * The connection drops as the process image is replaced, so callers must treat
   * a network failure after a 200 as the expected path rather than an error.
   * `keepTab`: the caller waits through the restart in this tab, so its
   * `restarting` step arms no reload latch (a changed bundle still reloads).
   *
   * In the desktop app, on a gateway the app runs, the app restarts it instead
   * (`restartGatewayThroughDesktopApp`): a new process, so a new pid and none of the old
   * process's memory or threads. `POST /api/restart` replaces the process image
   * in place with `execv`, which keeps the pid and its start time, and the app's
   * supervisor cannot follow it (`DesktopGatewayRestartRow`). A `keepTab` caller
   * keeps the in-place restart: the app's restart replaces this page.
   */
  const restartGateway = async ({ keepTab = false }: { keepTab?: boolean } = {}) => {
    if (!keepTab && (await desktopGatewayRestartAvailable())) {
      return restartGatewayThroughDesktopApp(claimDesktopRestart)
    }
    // Noted before asking: the socket can drop before this call answers.
    noteGatewayRestart(Date.now(), { keepTab })
    try {
      // Renewed: a reconnect or the TTL can drop the note while the dialog is open.
      const res = await postRestart({}, () => noteGatewayRestart(Date.now(), { keepTab }))
      if (!res.ok) clearGatewayRestart()
      return await j(res)
    } catch (err) {
      if (err instanceof WorkConfirmDeclined) clearGatewayRestart()
      throw err
    }
  }

  /**
   * The same question for a restart that does not go through `/api/restart`
   * (the desktop app's own stop and respawn): `GET /api/restart` reads what is
   * running and restarts nothing. Resolves when nothing is, or the person
   * confirms; a "no" throws `WorkConfirmDeclined`. A read that fails asks
   * nothing, as the POST restarts when its census cannot be read: the restart
   * is the person's own act, and the gateway may be what is broken.
   */
  const confirmRestartIfWorkRunning = async (): Promise<void> => {
    const work = asWorkInFlight(await get('/api/restart').then(j).catch(() => null))
    if (work) await confirmRestartUnderWork(work)
  }

  const lifecycle = {
    // Update
    /** `manual` (a click in About) POSTs, so the owner's git config may sign the fetch in. */
    checkUpdate: (opts?: { manual?: boolean }) =>
      (opts?.manual ? post('/api/update/check') : fetch('/api/update/check')).then(j) as Promise<UpdateCheckResult>,
    changelog: () => fetch('/api/changelog').then(j),
    releases: () => fetch('/api/releases').then(j),
    /**
     * Update when I restart: ARMS the update. Nothing installs and nothing restarts
     * now, whatever is running; the gateway applies it at its next start, before it
     * serves anything. Answers `202 {armed: true, version}`.
     */
    applyUpdate: () => post('/api/update', { when: 'next-start' }).then(j) as Promise<{ armed?: boolean; version?: string }>,
    /** Take the armed update back: the next start applies nothing. */
    disarmUpdate: () => post('/api/update', { when: 'cancel' }).then(j) as Promise<{ armed?: boolean }>,
    setAutoUpdate: (enabled: boolean) => post('/api/update/auto', { enabled }).then(j),
    /**
     * Whether config.local.json pins `overnight_update`, and whose entry it is (`overlay_source`
     * `user` or `policy`, with the policy's `{label, detail}`), read without running a check.
     */
    autoUpdatePin: () => fetch('/api/update/auto').then(j) as Promise<{ overlay_override?: unknown; overlay_source?: unknown; overlay_policy?: unknown; overnight_update_applies?: unknown }>,
    /**
     * Move this install onto another release channel. Changes which feed the next
     * check compares against; it never installs anything, so the response is the
     * re-run check against the NEW channel.
     */
    setUpdateChannel: (channel: string) => post('/api/update/channel', { channel }).then(j) as Promise<UpdateCheckResult>,
    restartGateway,
    confirmRestartIfWorkRunning,
    // In-app wheel update step-up: arming records the request and returns the
    // host command to run; the approval nonce never reaches this client.
    //
    // The gateway RE-CHECKS the feed before arming, so the armed `version` can
    // outrank the one the panel was offering (that verdict is refreshed only
    // every 12h). `version_display` is the armed version folded for display, and
    // is what the armed copy must name — the raw one keeps a promoted build's rc
    // stamp.
    // `offered`: the version the clicked button named. The gateway reads it only
    // to tell an upgrade click from a channel-move click; it arms its own fresh
    // verdict either way.
    // A newer release of this build's own channel installs with the click itself:
    // the answer is then `status: "applying"` (or `"armed"` for the next start on
    // a gateway that runs from the stable link) and carries no approve command.
    armUpdate: (offered?: string) => post('/api/update/arm', offered ? { offered } : undefined).then(j) as Promise<{ ok?: boolean; status?: 'applying' | 'armed'; armed?: boolean; request_id?: string; version?: string; version_display?: string; expires_in?: number; approve_command?: string; error?: string; code?: string }>,
    armStatus: () => fetch('/api/update/arm').then(j) as Promise<{ armed: boolean; managed_by?: string; request_id?: string; version?: string; version_display?: string; requested_by?: string; armed_at?: number; expires_in?: number; approve_command?: string }>,
    // Decline a packaged-app update request. Removes a nudge, grants nothing.
    dismissUpdateArm: (requestId: string) => del(`/api/update/arm?request_id=${encodeURIComponent(requestId)}`).then(j) as Promise<{ ok?: boolean; armed?: boolean; dismissed?: boolean }>,
    cancelUpdate: () => post('/api/update/cancel').then(j),
    simulateUpdate: (opts?: { delay?: number; fail_at?: string }) => post('/api/update/simulate', opts || {}).then(j),
  }

  return { lifecycle }
}
