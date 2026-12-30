/**
 * Settings > Notifications: the Smart notification switch (`dashboard.smart_notification`,
 * default off), at the top of the page, and while it is on the one under it for remote
 * crews (`dashboard.smart_notification_remote_crews`, default on). Gateway settings read
 * at each use, so a flip needs no restart; the bell reads the same keys off the shared
 * config query (`utils/smartNotification.ts`).
 */
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { SettingsCard, SettingsToggle } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { saveFailureText } from '../../api/apiError'
import { SMART_NOTIFICATION_KEY, SMART_NOTIFICATION_REMOTE_KEY, useSmartNotification, useSmartNotificationRemoteCrews } from '../../utils/smartNotification'
import { setConfigPathValue, useOptimisticConfigPaths } from './useOptimisticConfigPaths'

type SmartCfg = { dashboard?: { smart_notification?: boolean; smart_notification_remote_crews?: boolean } }
type SmartKey = typeof SMART_NOTIFICATION_KEY | typeof SMART_NOTIFICATION_REMOTE_KEY

/** One of the two switches: what it shows, and its save. */
function useSwitch(key: SmartKey, held: boolean, setError: (error: string | null) => void) {
  const qc = useQueryClient()
  const overlay = useOptimisticConfigPaths(qc)
  const mut = useMutation(overlay.mutationOpts<boolean>({
    queryKey: ['kirocrewConfig'],
    mutationFn: (value: boolean) => api.patchConfig(key, value),
    path: () => key,
    displayValue: v => v,
    applyToCache: (cached, value) => setConfigPathValue(cached as SmartCfg, key, value),
    onFailure: (err: unknown) => setError(saveFailureText(err, i18nT('pages.settings.notificationsPanel.smart_notification_save_failed'))),
    onSupersede: () => setError(null),
  }))
  const checked = overlay.shown(key, held)
  return { checked, onChange: (value: boolean) => { if (value !== checked) mut.mutate(value) }, disabled: mut.isPending }
}

export function SmartNotificationSetting() {
  const [error, setError] = useState<string | null>(null)
  const smart = useSwitch(SMART_NOTIFICATION_KEY, useSmartNotification(), setError)
  const remote = useSwitch(SMART_NOTIFICATION_REMOTE_KEY, useSmartNotificationRemoteCrews(), setError)
  return (
    <SettingsCard>
      <SettingsToggle
        configKey="dashboard.smart_notification"
        label={i18nT('pages.settings.notificationsPanel.smart_notification')}
        description={i18nT('pages.settings.notificationsPanel.smart_notification_hides')}
        hint={i18nT('pages.settings.notificationsPanel.smart_notification_hint')}
        {...smart}
      />
      {smart.checked && <SettingsToggle
        configKey="dashboard.smart_notification_remote_crews"
        label={i18nT('pages.settings.notificationsPanel.smart_notification_remote')}
        hint={i18nT('pages.settings.notificationsPanel.smart_notification_remote_hint')}
        {...remote}
      />}
      <ErrorNotice message={error} variant="inline" askAgent />
    </SettingsCard>
  )
}
