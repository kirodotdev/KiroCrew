/**
 * The switch for `cron.wait_for_host_sign_in` on the Schedule page.
 *
 * Only an edition whose tools sign in with the host's own credential can hold a
 * scheduled run for that sign-in, and only it can name the sign-in. The gateway
 * lists the key in `GET /api/config/schema` (an `allSettings` record) only on
 * such an edition, with the edition's own label and help
 * (`IdentityProvider.host_sign_in_setting`), so this row draws nothing anywhere
 * else and shows that text as it is. The value is read from
 * `GET /api/config/kirocrew` and saved through `PATCH /api/config/kirocrew`.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api } from '../api/client'
import ErrorNotice from '../components/ErrorNotice'
import { SettingsCard, SettingsToggle } from '../components/settings'
import { useConfigSchema } from '../components/settingRef/useConfigSchema'

export const HOST_SIGN_IN_KEY = 'cron.wait_for_host_sign_in'
/** The full config read the app shell already holds. */
const CONFIG_QUERY_KEY = ['kirocrewConfig'] as const

interface CronConfigBody { cron?: { wait_for_host_sign_in?: boolean } }

export default function ScheduleHostSignInRow() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const entry = useConfigSchema()?.get(HOST_SIGN_IN_KEY)
  const listed = !!entry?.allSettings && !!entry.label
  const cfg = useQuery<CronConfigBody>({ queryKey: CONFIG_QUERY_KEY, queryFn: () => api.kirocrewConfig(), enabled: listed })
  const save = useMutation({
    mutationFn: (want: boolean) => api.patchConfig(HOST_SIGN_IN_KEY, want),
    onSuccess: (_data, want) => {
      queryClient.setQueryData<CronConfigBody>(CONFIG_QUERY_KEY, old =>
        old ? { ...old, cron: { ...old.cron, wait_for_host_sign_in: want } } : old)
    },
  })
  if (!listed || !entry?.label) return null
  // On unless the saved config says off: the gateway's own default.
  const saved = cfg.data?.cron?.wait_for_host_sign_in !== false
  const on = save.isPending ? (save.variables ?? saved) : saved
  return (
    <div className="mb-3" data-testid="schedule-host-sign-in">
      <SettingsCard>
        <SettingsToggle
          configKey={HOST_SIGN_IN_KEY}
          label={entry.label}
          description={entry.help}
          checked={on}
          onChange={v => save.mutate(v)}
          busy={save.isPending}
          disabled={!cfg.data}
        />
      </SettingsCard>
      <ErrorNotice
        message={save.isError && !save.isPending ? t('pages.settings.crewmatesSection.failed_to_save') : null}
        testId="schedule-host-sign-in-error"
      />
    </div>
  )
}
