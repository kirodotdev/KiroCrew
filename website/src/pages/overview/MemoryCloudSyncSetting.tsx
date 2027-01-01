import { useId } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import ErrorNotice from '../../components/ErrorNotice'
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import { SettingsToggle } from '../../components/settings'
import { Badge, Btn } from '../../components/ui'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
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
 * then, whatever the config holds, and an enabling write would be refused. The
 * line sits under the row, which is dimmed while disabled, and describes the
 * switch from there.
 *
 * Saved through the ordinary config PATCH. The switch moves only when the
 * re-read config says so, so a refused or failed save leaves it at the saved
 * value.
 *
 * Only the Crew's owner changes it: the gateway keeps this key for the owner
 * (`data_sharing.consent`). A Shared Crew teammate reads the saved value with
 * the owner-only notice above a switch that cannot be pressed, and sends no
 * write the gateway would refuse.
 */
export default function MemoryCloudSyncSetting() {
  const qc = useQueryClient()
  const policyNoteId = useId()
  const held = useOwnerOnlyAction('data_sharing.consent')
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
  const policy = memoryCloudSyncPolicy(policyQ.data, policyQ.isSuccess || policyQ.isError)
  const forbidden = policy === 'forbidden'
  const usable = policy === 'permitted' && cfgQ.isSuccess
  const editable = usable && !held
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
    // The wrapper of the card's other switch rows (`LessonSweepNoticeToggle`), so
    // this row's switch sits at the card's right edge in line with theirs.
    <div className="basis-full mt-2" data-testid="memory-cloud-sync">
      {held && <OwnerOnlyNotice />}
      <SettingsToggle
        // A literal: the settings registry reads only literal props.
        configKey="memory.cloud_sync_enabled"
        label={i18nT('pages.overview.memoryTab.account_sync')}
        labelBadge={forbidden ? <Badge variant="muted">{i18nT('pages.settings.securityPanel.disabled_by_policy')}</Badge> : undefined}
        description={forbidden ? undefined : i18nT('pages.overview.memoryTab.account_sync_desc')}
        describedBy={forbidden ? policyNoteId : undefined}
        hint={i18nT('pages.overview.memoryTab.account_sync_account_switch')}
        checked={checked}
        onChange={value => { if (editable) save.mutate(value) }}
        disabled={!editable}
        busy={save.isPending || loading}
      />
      {forbidden && (
        <p id={policyNoteId} className="text-[12px] text-muted mt-1">
          {i18nT('privacyDisclosure.governanceOverrideNote')}
        </p>
      )}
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
    </div>
  )
}
