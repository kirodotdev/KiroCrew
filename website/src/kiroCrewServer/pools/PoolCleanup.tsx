/**
 * What a pool does on a runner once a lease there ends for good (after its
 * hold): purge the lease's containers and volumes, and in an autoscaled pool
 * replace the runner that served it with a fresh one. Both are on by default
 * and save as they are switched, in the pool's own panel.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsToggle } from '../../components/settings'
import { PanelSectionHeader } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import type { Pool, PoolCleanupSettings } from '../types'

const DEFAULTS: PoolCleanupSettings = { purge: true, retire_runners: true }

/** Whether the pool's runners are started by an autoscaler that replaces a retired one. */
export function retiresRunners(pool: Pool): boolean {
  const s = pool.settings
  return Boolean(s && s.autoscale.max > 0 && s.isolation !== 'ephemeral')
}

export function PoolCleanup({ pool }: { pool: Pool }) {
  const client = useQueryClient()
  const cleanup = { ...DEFAULTS, ...(pool.settings?.cleanup ?? {}) }
  const save = useMutation({
    mutationFn: (next: PoolCleanupSettings) => portalApi.updatePool(pool.id, { settings: { ...pool.settings, cleanup: next } }),
    onSuccess: () => { void client.invalidateQueries({ queryKey: QK.pools }) },
  })
  // Show the switch where the person put it while the save is on its way.
  const shown = save.isPending && save.variables ? save.variables : cleanup
  const set = (key: keyof PoolCleanupSettings) => (value: boolean) => save.mutate({ ...shown, [key]: value })

  return (
    <div className="flex flex-col" data-testid="pool-cleanup">
      <PanelSectionHeader label={i18nT('kiroCrewServer.pools.cleanup_title')} />
      <ErrorNotice message={save.isError ? errorText(save.error, i18nT('kiroCrewServer.pools.save_failed')) : null} noHandoffReason="the portal runs no agent" />
      <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
        label={i18nT('kiroCrewServer.pools.cleanup_purge')}
        hint={i18nT('kiroCrewServer.pools.cleanup_purge_hint')}
        checked={shown.purge}
        onChange={set('purge')}
        busy={save.isPending}
        anchor={false}
      />
      {retiresRunners(pool) && (
        <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
          label={i18nT('kiroCrewServer.pools.cleanup_retire')}
          hint={i18nT('kiroCrewServer.pools.cleanup_retire_hint')}
          checked={shown.retire_runners}
          onChange={set('retire_runners')}
          busy={save.isPending}
          anchor={false}
        />
      )}
    </div>
  )
}
