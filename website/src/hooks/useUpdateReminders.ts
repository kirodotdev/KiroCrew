/**
 * "Remind me about updates" (`dashboard.update_reminders`): the one switch in
 * Settings → About that hides the update reminders. Those are the update-found
 * popup and the update-ready dialog, the desktop app's system notification,
 * and the top-bar update pill in each of its forms.
 *
 * - On by default. Only a saved literal `false` turns reminders off, so a
 *   gateway without the key, a config not read yet and a failed read all show
 *   what an install without the switch shows.
 * - A required update (`update_required`: the install is below the minimum
 *   version) is shown whatever the switch says. The popup and the ready dialog
 *   keep their own, narrower tests for it; `useUpdateRemindersShown` is the
 *   plain one the pill and the shell's copy use.
 * - Stored in gateway config, not the browser, so it holds across browsers
 *   and the desktop app, like the popup's per-version snooze and skip.
 * - The desktop notification is raised by the shell's main process, before any
 *   window is asked, so the shell keeps a copy of its own:
 *   `useUpdateRemindersMirror` hands it the value each time this window reads
 *   one.
 *
 * These are the readers, which the shell loads. The switch that writes the key
 * is `hooks/useUpdateRemindersSwitch`.
 */
import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { failedWithNoData } from '../api/queryState'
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
 * - `settled`: the config has answered or failed to. The popup waits for this,
 *   so it never opens on the default for a person who turned reminders off.
 *
 * `enabled: false` reads the shared config entry from cache only and starts no
 * request (the popup, until it has an update to ask about).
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

/**
 * Keeps the desktop shell's copy of the switch current, so its system
 * notification follows it. Waits for the gateway's status. A required update
 * is sent as on even if the config is pending or failed, since the shell does
 * not read the gateway's minimum version. Otherwise, sends only a value this
 * window has read, so an unread config cannot overwrite what the shell stored.
 *
 * No-ops in the browser and on a shell without `setUpdateReminders`.
 */
export function useUpdateRemindersMirror() {
  const { on, read } = useUpdateReminders()
  const required = useAppSelector(s => s.dashboard.status?.update_required === true)
  const statusLoaded = useAppSelector(s => s.dashboard.status !== null)
  const shown = on || required
  useEffect(() => {
    if (!statusLoaded || (!read && !required)) return
    // Best-effort: a refused or failed write leaves the shell's last copy.
    void window.updateAPI?.setUpdateReminders?.(shown)?.catch(() => {})
  }, [shown, read, statusLoaded, required])
}
