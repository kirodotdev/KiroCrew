/**
 * Gateway updates and restart: the update check, changelog and releases,
 * apply/auto/channel, restart without update, the in-app update arm with its
 * status and dismissal, cancel and simulate.
 */

import type { UpdateCheckResult } from '../../types'
import { askAppConfirm } from '../../lib/appConfirm'
import { clearGatewayRestart, noteGatewayRestart } from '../../lib/gatewayRestart'
import { withDeadline } from '../../lib/withDeadline'
import { i18nT } from '../../i18n/t'
import { asWorkInFlight, WorkConfirmDeclined, workInFlightNotice, type WorkInFlight } from '../../utils/workInFlight'
import { withChatTitles, type BotRow } from '../../utils/workHolderTitles'
import { ApiError } from '../apiError'
import type { ClientTransport } from './transport'

/**
 * What no answer from the gateway is read as: one item of "work that could not be checked".
 * The count of 1 is on purpose: the gateway itself counts work it cannot read as one
 * active item, so the dialog says the same whichever side could not read it.
 */
const NO_ANSWER = { status: 'deferred', busy: 1, holders: [{ kind: 'unreadable', count: 1 }] }

/** The lists the restart question takes its chat titles and Bot names from. */
export interface WorkNameLists {
  chats: () => Promise<unknown>
  bots: () => Promise<{ members?: BotRow[] }>
}

export function createUpdatesEndpoints({ get, post, del, j, jfetch: fetch }: ClientTransport, names: WorkNameLists) {
  /**
   * The one confirmation for a restart that would cut running work. Every
   * caller of `restartGateway` gets it from here: the gateway answers with what
   * is running, this shows it, and `force: true` goes out only after the person
   * says yes. A "no" throws `WorkConfirmDeclined`, which callers treat as a quiet
   * cancel, not an error.
   */
  const confirmRestartUnderWork = async (work: WorkInFlight): Promise<void> => {
    const holders = await withChatTitles(work.holders, names)
    const ok = await askAppConfirm({
      title: i18nT('components.updateFoundModal.work_running_title'),
      body: workInFlightNotice({ ...work, holders }),
      confirmLabel: i18nT('components.updateFoundModal.restart_anyway'),
      layer: 'top',
    })
    if (!ok) throw new WorkConfirmDeclined(i18nT('components.updateFoundModal.restart_cancelled'))
  }

  /**
   * Restart the gateway without updating. Asked with `force: false` first: while
   * work is running the gateway answers 409 `work_in_flight` and restarts nothing.
   * The connection drops as the process image is replaced, so callers must treat
   * a network failure after a 200 as the expected path rather than an error.
   * `keepTab`: the caller waits through the restart in this tab, so its
   * `restarting` step arms no reload latch (a changed bundle still reloads).
   */
  const restartGateway = async ({ keepTab = false }: { keepTab?: boolean } = {}) => {
    // Noted before asking: the socket can drop before this call answers.
    noteGatewayRestart(Date.now(), { keepTab })
    try {
      let res = await post('/api/restart', { force: false })
      if (res.status === 409) {
        const work = asWorkInFlight(await res.clone().json().catch(() => null))
        if (work) {
          await confirmRestartUnderWork(work)
          // Renewed: a reconnect or the TTL can drop the note while the dialog is open.
          noteGatewayRestart(Date.now(), { keepTab })
          res = await post('/api/restart', { force: true })
        }
      }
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
   * is the person's own act, and the gateway may be what is broken. A 409 is the
   * gateway's refusal (its policy file cannot be read) and is thrown: the new
   * gateway would not start. Read again after a "yes", as the file can break while
   * the question is open; work that runs is not asked about twice.
   * With `answerWithinMs` no answer is asked about too: a read that fails, and one that
   * takes longer. A connection that breaks while a script runs looks the same as a
   * gateway that is gone.
   */
  const confirmRestartIfWorkRunning = async (answerWithinMs?: number): Promise<void> => {
    const ask = (signal?: AbortSignal) => get('/api/restart', undefined, signal).then(j)
    // `keepRefusal`: a 409 whose body never ends is still the refusal.
    const read = () => (answerWithinMs === undefined ? ask()
      : withDeadline(answerWithinMs, undefined, ask, { keepRefusal: true })).catch((err: unknown) => {
      if (err instanceof ApiError && err.status === 409) throw err
      return answerWithinMs === undefined ? null : NO_ANSWER
    })
    const work = asWorkInFlight(await read())
    if (!work) return
    await confirmRestartUnderWork(work)
    await read()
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
