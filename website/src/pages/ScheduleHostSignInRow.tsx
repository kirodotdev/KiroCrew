/**
 * The switch for `cron.wait_for_host_sign_in` on the Schedule page.
 *
 * Only an edition whose tools sign in with the host's own credential can hold a
 * scheduled run for that sign-in, and only it can name the sign-in. The gateway
 * lists the key in `GET /api/config/schema` (an `allSettings` record) only on
 * such an edition, with the edition's own label and help
 * (`IdentityProvider.host_sign_in_setting`), so this row draws nothing anywhere
 * else and shows that text as it is. A record that is not `edit` (a key an
 * organization's policy locks) draws the switch read-only. The value is read
 * from `GET /api/config/kirocrew` and saved through `PATCH /api/config/kirocrew`.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { saveFailureText } from '../api/apiError'
import ErrorNotice from '../components/ErrorNotice'
import { SettingsCard, SettingsToggle } from '../components/settings'
import { useConfigSchemaQuery } from '../components/settingRef/useConfigSchema'
import { i18nT } from '../i18n/t'

export const HOST_SIGN_IN_KEY = 'cron.wait_for_host_sign_in'
/** The full config read the app shell already holds. */
const CONFIG_QUERY_KEY = ['kirocrewConfig'] as const

interface CronConfigBody { cron?: { wait_for_host_sign_in?: boolean } }

export default function ScheduleHostSignInRow() {
  const queryClient = useQueryClient()
  const { schema, error: schemaError } = useConfigSchemaQuery()
  const entry = schema?.get(HOST_SIGN_IN_KEY)
  const label = entry?.allSettings ? entry.label : undefined
  const cfg = useQuery<CronConfigBody>({ queryKey: CONFIG_QUERY_KEY, queryFn: () => api.kirocrewConfig(), enabled: !!label })
  const save = useMutation({
    mutationFn: (want: boolean) => api.patchConfig(HOST_SIGN_IN_KEY, want),
    onSuccess: (_data, want) => {
      queryClient.setQueryData<CronConfigBody>(CONFIG_QUERY_KEY, old =>
        old ? { ...old, cron: { ...old.cron, wait_for_host_sign_in: want } } : old)
    },
  })
  // A failed schema read cannot tell whether this edition has the switch, so say
  // so instead of drawing nothing as an edition without it does. A non-owner is
  // refused the schema (403) and could not use the switch anyway: draw nothing.
  const refused = (schemaError as { status?: unknown } | null)?.status === 403
  if (!schema && schemaError && !refused) {
    return <ErrorNotice className="mb-3" message={i18nT('settings.advanced.load_error')} askAgent testId="schedule-host-sign-in-error" />
  }
  if (!entry || !label) return null
  const editable = entry.allSettings?.mode === 'edit'
  const read = cfg.data?.cron?.wait_for_host_sign_in
  const saved = read === undefined ? entry.default !== false : read
  const on = save.isPending ? (save.variables ?? saved) : saved
  const loadFailed = cfg.isError && !cfg.data
  const saveFailed = save.isError && !save.isPending
  const failed = i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')
  return (
    <div className="mb-3" data-testid="schedule-host-sign-in">
      <SettingsCard>
        <SettingsToggle
          configKey={HOST_SIGN_IN_KEY}
          label={label}
          description={entry.help}
          checked={on}
          onChange={v => save.mutate(v)}
          busy={save.isPending}
          disabled={!cfg.data || !editable}
        />
      </SettingsCard>
      <ErrorNotice
        message={loadFailed ? i18nT('settings.advanced.load_error') : saveFailed ? saveFailureText(save.error, failed) : null}
        askAgent
        testId="schedule-host-sign-in-error"
      />
    </div>
  )
}
