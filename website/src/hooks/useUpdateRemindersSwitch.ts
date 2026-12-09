/**
 * "Remind me about updates" as Settings → About reads and writes it, in the
 * same shape as `useGatewayAutoUpdate`. What the switch hides, and who reads
 * it, is `hooks/useUpdateReminders`; this half is apart from it so the shell,
 * which loads the readers, does not load the save.
 *
 * `held` only while the first read is in flight; after a failed read the
 * switch stays usable at its default, on, since it is still the way to turn
 * reminders off. A save shows its value while in flight.
 */
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { failedWithNoData } from '../api/queryState'
import { setConfigPathValue, useOptimisticConfigPaths } from '../pages/settings/useOptimisticConfigPaths'
import { i18nT } from '../i18n/t'
import { UPDATE_REMINDERS_CONFIG_KEY, UPDATE_REMINDERS_PATH, useSavedUpdateReminders } from './useUpdateReminders'
import type { SwitchState } from './useGatewayAutoUpdate'
import { saveFailureText } from '../api/apiError'
import { reportForError, type ErrorReport } from '../utils/errorReport'

export function useUpdateRemindersSwitch(): SwitchState {
  const qc = useQueryClient()
  const q = useSavedUpdateReminders()
  const { shown, mutationOpts } = useOptimisticConfigPaths(qc)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [saveReport, setSaveReport] = useState<ErrorReport>()
  const save = useMutation(mutationOpts<boolean>({
    queryKey: UPDATE_REMINDERS_CONFIG_KEY,
    mutationFn: next => api.patchConfig(UPDATE_REMINDERS_PATH, next),
    path: () => UPDATE_REMINDERS_PATH,
    displayValue: next => next,
    applyToCache: (cached, next) => setConfigPathValue(cached, UPDATE_REMINDERS_PATH, next),
    onFailure: (err: unknown) => {
      setSaveReport(reportForError(err))
      setSaveError(saveFailureText(err, i18nT('pages.settings.aboutPanel.update_reminders_save_failed')))
    },
    onSupersede: () => { setSaveError(null); setSaveReport(undefined) },
  }))
  const readFailed = failedWithNoData(q)
  // A save in flight: the switch shows the click, so no read notice applies.
  const clicked = shown<boolean | undefined>(UPDATE_REMINDERS_PATH, undefined)
  return {
    checked: clicked ?? q.data ?? true,
    held: q.data === undefined && !readFailed,
    readFailed: readFailed && clicked === undefined,
    refreshFailed: null,
    readError: q.error ?? undefined,
    set: next => save.mutate(next),
    saveError,
    saveReport: saveError ? saveReport : undefined,
  }
}
