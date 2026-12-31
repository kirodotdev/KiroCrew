/**
 * "Remind me about updates" (`dashboard.update_reminders`): the one switch in
 * Settings → About that hides the update reminder: the top-bar update pill in
 * each of its forms.
 *
 * - On by default. Only a saved literal `false` turns reminders off, so a
 *   gateway without the key, a config not read yet and a failed read all show
 *   what an install without the switch shows.
 * - A required update (`update_required`: the install is below the minimum
 *   version) is shown whatever the switch says; `useUpdateRemindersShown` is
 *   the test the pill and the shell's copy use.
 * - Stored in gateway config, not the browser, so it holds across browsers
 *   and the desktop app.
 *
 * These are the readers, which the shell loads. The switch that writes the key
 * is `hooks/useUpdateRemindersSwitch`.
 */
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { failedWithNoData } from '../api/queryState'
import { updateInfoQuery } from '../api/updateInfoQuery'
import { useAppSelector } from '../store'

export const UPDATE_REMINDERS_PATH = 'dashboard.update_reminders'
/** The shared config entry the key is read from. */
export const UPDATE_REMINDERS_CONFIG_KEY = ['kirocrewConfig'] as const

type KirocrewConfigUpdateReminders = { dashboard?: { update_reminders?: unknown } }

/** The saved value off the shared config entry: `undefined` until it has been read. */
export function useSavedUpdateReminders(enabled = true) {
  return useQuery<KirocrewConfigUpdateReminders, Error, boolean>({
    queryKey: UPDATE_REMINDERS_CONFIG_KEY,
    queryFn: () => api.kirocrewConfig(),
    // `select` keeps a reader from re-rendering on every other config change.
    select: cfg => cfg?.dashboard?.update_reminders !== false,
    enabled,
  })
}

/**
 * The saved switch.
 * - `on`: false only once a literal `false` has been read.
 * - `read`: the config has answered, so `on` is the saved value, not the default.
 * - `settled`: the config has answered or failed to.
 *
 * `enabled: false` reads the shared config entry from cache only and starts no
 * request.
 */
export function useUpdateReminders({ enabled = true }: { enabled?: boolean } = {}): { on: boolean; read: boolean; settled: boolean } {
  const q = useSavedUpdateReminders(enabled)
  const read = q.data !== undefined
  return { on: q.data !== false, read, settled: read || failedWithNoData(q) }
}

/** Whether this window shows update reminders: the switch is on, or the update is required. */
export function useUpdateRemindersShown(opts: { enabled?: boolean } = {}): boolean {
  const required = useAppSelector(s => s.dashboard.status?.update_required === true)
  return useUpdateReminders(opts).on || required
}

/** The live states whose `version` is an update on offer. */
const OFFER_STATES = new Set<UpdateState['state']>(['found', 'available', 'downloading', 'downloaded', 'installing'])

/**
 * Whether the desktop app's last install did not land and nothing newer has
 * come since. Two sources, both cache-only and filled by
 * `useUpdateSubscription`: the failed version that `getInfo()` reports after the
 * app opened again on the old one, and an install error in the live state, for
 * an install that was undone without a restart.
 */
export function useFailedInstall(): boolean {
  const { data: failed } = useQuery({ ...updateInfoQuery, enabled: false, select: info => info?.installRetryFailed })
  const { data: live } = useQuery<UpdateState | null>({
    queryKey: ['update-state'], queryFn: () => null, enabled: false, staleTime: Infinity,
  })
  if (live?.state === 'error' && live.phase === 'install') return true
  // Another version on offer, or one that did not download: nobody tried to
  // install that one yet. Other states carry the running version, which says
  // nothing about an offer.
  const offers = live && (OFFER_STATES.has(live.state) || (live.state === 'error' && live.phase === 'download'))
  const offered = offers ? live.version : undefined
  return !!failed && !(offered && offered !== failed)
}
