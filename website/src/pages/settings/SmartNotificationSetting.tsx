/**
 * Settings > Notifications: the Smart notification switch (`dashboard.smart_notification`,
 * default off), at the top of the page. A gateway setting read at each delivery, so
 * the next note follows a flip with no restart; the bell reads the same key off the
 * shared config query (`utils/smartNotification.ts`).
 */
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { SettingsCard, SettingsToggle } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { saveFailureText } from '../../api/apiError'
import { SMART_NOTIFICATION_KEY, useSmartNotification } from '../../utils/smartNotification'
import { setConfigPathValue, useOptimisticConfigPaths } from './useOptimisticConfigPaths'

type SmartCfg = { dashboard?: { smart_notification?: boolean } }

export function SmartNotificationSetting() {
  const qc = useQueryClient()
  const overlay = useOptimisticConfigPaths(qc)
  const [error, setError] = useState<string | null>(null)
  const held = useSmartNotification()
  const mut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig(SMART_NOTIFICATION_KEY, value),
    path: () => SMART_NOTIFICATION_KEY,
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as SmartCfg, SMART_NOTIFICATION_KEY, value),
    onFailure: (err: unknown) => setError(saveFailureText(err, i18nT('pages.settings.notificationsPanel.smart_notification_save_failed'))),
    onSupersede: () => setError(null),
  }))
  const on = overlay.shown(SMART_NOTIFICATION_KEY, held)
  return (
    <SettingsCard>
      <SettingsToggle
        configKey="dashboard.smart_notification"
        label={i18nT('pages.settings.notificationsPanel.smart_notification')}
        description={i18nT('pages.settings.notificationsPanel.smart_notification_hides')}
        hint={i18nT('pages.settings.notificationsPanel.smart_notification_hint')}
        checked={on}
        onChange={value => { if (value !== on) mut.mutate(value) }}
        disabled={mut.isPending}
      />
      <ErrorNotice message={error} variant="inline" askAgent />
    </SettingsCard>
  )
}
