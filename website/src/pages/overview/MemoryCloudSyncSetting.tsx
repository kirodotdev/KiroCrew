import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import ErrorNotice from '../../components/ErrorNotice'
import { SETTINGS_CONTENT_MAX_W, SettingsToggle } from '../../components/settings'
import { Badge, Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'

/** The config field this switch writes (`MemoryConfig.cloud_sync_enabled`). */
export const MEMORY_CLOUD_SYNC_KEY = 'memory.cloud_sync_enabled'

/**
 * What the security policy (`capabilities.memory_cloud_sync`) says about account
 * sync, as far as this page knows: `memory_cloud_sync_permitted` on
 * `GET /api/dashboard/config`.
 *
 * - `loading`: the read has not answered.
 * - `permitted` / `forbidden`: the answer, a boolean.
 * - `unknown`: the read ended without one (it failed, or the answer does not
 *   name the policy).
 */
export type MemoryCloudSyncPolicy = 'loading' | 'permitted' | 'forbidden' | 'unknown'

/**
 * Only `permitted` lets the switch be pressed. The config PATCH refuses an
 * enabling write under a policy that forbids sync, but a page that offers that
 * write shows a control that does nothing, so every other state keeps the switch
 * disabled: a forbidden Crew never sends one, however slowly the policy answers.
 *
 * *settled* is whether the read has ended (with data or an error). A kept answer
 * outranks a later failed re-read.
 */
export function memoryCloudSyncPolicy(answer: unknown, settled: boolean): MemoryCloudSyncPolicy {
  const permitted = (answer as { memory_cloud_sync_permitted?: unknown } | null | undefined)?.memory_cloud_sync_permitted
  if (permitted === true) return 'permitted'
  if (permitted === false) return 'forbidden'
  return settled ? 'unknown' : 'loading'
}

/**
 * Settings > Memory > Settings: whether this Crew exchanges its saved memory
 * with the signed-in Kiro account (`memory.cloud_sync_enabled`).
 *
 * The switch shows this Crew's own setting, read from the shared
 * `['kirocrewConfig']` query: on only when the stored value is exactly `true`;
 * the gateway's default is off. It says nothing about the sign-in or the account's own
 * memory sync switch, which only a request to Kiro answers and this page makes
 * none; the tip names that second switch instead.
 *
 * The switch can be pressed only once both reads have answered and the policy
 * permits sync (`memoryCloudSyncPolicy`). Until then it is disabled and marked
 * busy, with its ordinary description: no policy line is shown before the policy
 * has answered. A read that ends without an answer keeps it disabled and says so,
 * with Retry.
 *
 * Under a security policy that forbids account sync the switch is off and
 * disabled with the policy line, as the tailnet card does: nothing is synced
 * then, whatever the config holds, and an enabling write would be refused.
 *
 * Below the switch, when this Crew holds a batch of removals (the account lists
 * memories as deleted and they were most of what this Crew synced), a line says
 * how many are kept here and one button deletes them on this machine
 * (`POST /api/memory/cloud-sync/held/apply`). The count and the batch id come from
 * the Crew's sync state on every read, so the line is there with sync off too.
 * Nothing is shown otherwise.
 *
 * Saved through the ordinary config PATCH. The switch moves only when the
 * re-read config says so, so a refused or failed save leaves it at the saved
 * value.
 */
export default function MemoryCloudSyncSetting() {
  const qc = useQueryClient()
  const cfgQ = useQuery<{ memory?: { cloud_sync_enabled?: unknown } }>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const policyQ = useQuery<{ memory_cloud_sync_permitted?: boolean }>({
    queryKey: ['dashboardConfig'],
    queryFn: fetchDashboardConfig,
  })
  const save = useMutation({
    mutationFn: (value: boolean) => api.patchConfig(MEMORY_CLOUD_SYNC_KEY, value),
    // Both reads: a 403 means the policy changed under this page, and the
    // re-read then disables the switch with the reason.
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }),
      qc.invalidateQueries({ queryKey: ['dashboardConfig'] }),
    ]),
  })
  // The held batch: removals kept here because they were most of what this Crew
  // synced. A read that fails shows nothing: the count is not a setting.
  const heldQ = useQuery<{ removals?: number; batch?: string }>({
    queryKey: ['memoryCloudSyncHeld'],
    queryFn: () => api.memoryCloudSyncHeld(),
    retry: false,
  })
  const applyHeld = useMutation({
    // The id of the batch the count on screen belongs to: when the batch changed
    // since, the apply is refused (409) and the re-read shows the new count
    // before anything is deleted.
    mutationFn: (batch: string) => api.applyMemoryCloudSyncHeld(batch),
    onSettled: () => qc.invalidateQueries({ queryKey: ['memoryCloudSyncHeld'] }),
  })
  const heldRemovals = typeof heldQ.data?.removals === 'number' && heldQ.data.removals > 0 ? heldQ.data.removals : 0
  const policy = memoryCloudSyncPolicy(policyQ.data, policyQ.isSuccess || policyQ.isError)
  const forbidden = policy === 'forbidden'
  const usable = policy === 'permitted' && cfgQ.isSuccess
  const loading = policy === 'loading' || cfgQ.isPending
  const checked = usable && cfgQ.data?.memory?.cloud_sync_enabled === true
  const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error))
  const loadFailure = cfgQ.isError
    ? errorText(cfgQ.error)
    : policy !== 'unknown' ? null
      : policyQ.isError ? errorText(policyQ.error) : i18nT('api.client.unexpected_server_response')
  const reload = () => {
    if (!cfgQ.isSuccess) void cfgQ.refetch()
    if (policy === 'unknown') void policyQ.refetch()
  }
  return (
    // The card is as wide as the page. Held to the Settings content width, the
    // switch stays beside the text it belongs to instead of at the card's far edge.
    <div className={`basis-full mt-2 ${SETTINGS_CONTENT_MAX_W}`} data-testid="memory-cloud-sync">
      <SettingsToggle
        // A literal: the settings registry reads only literal props.
        configKey="memory.cloud_sync_enabled"
        label={i18nT('pages.overview.memoryTab.account_sync')}
        labelBadge={forbidden ? <Badge variant="muted">{i18nT('pages.settings.securityPanel.disabled_by_policy')}</Badge> : undefined}
        description={forbidden ? i18nT('privacyDisclosure.governanceOverrideNote') : i18nT('pages.overview.memoryTab.account_sync_desc')}
        hint={i18nT('pages.overview.memoryTab.account_sync_account_switch')}
        checked={checked}
        onChange={value => { if (usable) save.mutate(value) }}
        disabled={!usable}
        busy={save.isPending || loading}
      />
      {/* No hand-off, for the same unsaved drafts as the card's other notices. */}
      <ErrorNotice
        title={i18nT('pages.overview.memoryTab.settings_load_failed')}
        message={loadFailure}
        askAgent={false}
        footer={<Btn type="button" onClick={reload}>{i18nT('pages.developer.agentBackendTab.retry')}</Btn>}
      />
      <ErrorNotice
        title={i18nT('pages.overview.memoryTab.settings_save_failed')}
        message={save.error ? saveFailureText(save.error, errorText(save.error)) : null}
        onDismiss={() => save.reset()}
        askAgent={false}
      />
      {heldRemovals > 0 && (
        <div className="mt-2 flex flex-wrap items-center gap-2" data-testid="memory-cloud-sync-held">
          <p className="text-[13px] text-warn" role="status">
            {i18nT('pages.overview.memoryTab.account_sync_held', { n: heldRemovals })}
          </p>
          <Btn type="button" danger busy={applyHeld.isPending} onClick={() => applyHeld.mutate(heldQ.data?.batch ?? '')}>
            {i18nT('pages.overview.memoryTab.account_sync_held_apply')}
          </Btn>
        </div>
      )}
      <ErrorNotice
        title={i18nT('pages.overview.memoryTab.account_sync_held_failed')}
        message={applyHeld.error ? errorText(applyHeld.error) : null}
        onDismiss={() => applyHeld.reset()}
        askAgent={false}
      />
    </div>
  )
}
