/**
 * A sandbox pool's service, on the pool's panel: which one starts its runners, what
 * runs now and what was stopped recently, and why, with a switch to stop starting
 * them. Its settings are the pool dialog's (`PoolDialog`), where a pool gets one.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Cloud } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { SettingsToggle } from '../../components/settings'
import { Btn, PanelSectionHeader } from '../../components/ui'
import { Badge } from '../Badge'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { ago, when } from '../time'
import type { CloudStopReason, Pool, PoolCloudChange } from '../types'
import { cloudChangeOf, cloudFormOf, serviceName } from './poolForm'

function reasonText(reason: CloudStopReason): string {
  switch (reason) {
    case 'lifetime': return i18nT('kiroCrewServer.pools.cloud.reason_lifetime')
    case 'never_enrolled': return i18nT('kiroCrewServer.pools.cloud.reason_never_enrolled')
    case 'runner_revoked': return i18nT('kiroCrewServer.pools.cloud.reason_runner_revoked')
    case 'runner_gone': return i18nT('kiroCrewServer.pools.cloud.reason_runner_gone')
    case 'lease_ended': return i18nT('kiroCrewServer.pools.cloud.reason_lease_ended')
    case 'scale_in': return i18nT('kiroCrewServer.pools.cloud.reason_scale_in')
    case 'pool_removed': return i18nT('kiroCrewServer.pools.cloud.reason_pool_removed')
    case 'turned_off': return i18nT('kiroCrewServer.pools.cloud.reason_turned_off')
    default: return reason
  }
}

export function CloudSandboxes({ pool, onEdit }: { pool: Pool; onEdit: () => void }) {
  const client = useQueryClient()
  const answer = useQuery({ queryKey: QK.poolCloud(pool.id), queryFn: () => portalApi.getPoolCloud(pool.id), refetchInterval: 15_000 })
  const cloud = answer.data?.cloud ?? null
  const [removing, setRemoving] = useState(false)
  const refresh = () => {
    void client.invalidateQueries({ queryKey: QK.poolCloud(pool.id) })
    void client.invalidateQueries({ queryKey: QK.pools })
  }
  const save = useMutation({
    mutationFn: (change: PoolCloudChange) => portalApi.setPoolCloud(pool.id, change),
    onSuccess: saved => {
      client.setQueryData(QK.poolCloud(pool.id), saved)
      refresh()
      notify(i18nT('kiroCrewServer.pools.cloud.saved'))
    },
  })
  const remove = useMutation({
    mutationFn: () => portalApi.deletePoolCloud(pool.id),
    onSuccess: () => { setRemoving(false); refresh(); notify(i18nT('kiroCrewServer.pools.cloud.removed')) },
  })
  const toggle = (enabled: boolean) => { if (cloud) save.mutate(cloudChangeOf(cloudFormOf(cloud), enabled)) }
  const autoscaled = (pool.settings?.autoscale.max ?? 0) > 0
  const status = cloud?.status ?? null
  const failed = save.isError ? errorText(save.error, i18nT('kiroCrewServer.pools.cloud.save_failed'))
    : remove.isError ? errorText(remove.error, i18nT('kiroCrewServer.pools.cloud.save_failed')) : null

  return (
    <div className="flex flex-col gap-2" data-testid="pool-cloud">
      <PanelSectionHeader label={i18nT('kiroCrewServer.pools.cloud.title')} />
      {answer.isError && <ErrorNotice message={errorText(answer.error, i18nT('kiroCrewServer.pools.cloud.load_failed'))} noHandoffReason="the portal runs no agent" />}
      <ErrorNotice message={failed} noHandoffReason="the portal runs no agent" />
      {cloud && (
        <div className="rounded-lg border border-border px-3 py-2.5" data-testid="pool-cloud-card">
            <div className="flex flex-col gap-2" data-testid="pool-cloud-summary">
              <div className="flex flex-wrap items-center gap-2">
                <Cloud size={14} className={cloud.enabled ? 'text-accent' : 'text-muted'} aria-hidden="true" />
                <span className="text-[13px] font-medium text-text-strong">{serviceName(cloud.api_url)}</span>
                <code className="truncate text-[12px] text-muted">{cloud.template}</code>
                <Badge variant="muted">{i18nT('kiroCrewServer.pools.cloud.one_lease')}</Badge>
                {!cloud.enabled && <Badge variant="muted">{i18nT('kiroCrewServer.pools.cloud.off')}</Badge>}
                <div className="ml-auto flex items-center gap-1.5 [&_button]:whitespace-nowrap">
                  <Btn onClick={onEdit} data-testid="pool-cloud-edit">{i18nT('kiroCrewServer.pools.cloud.edit')}</Btn>
                  <Btn onClick={() => setRemoving(true)} data-testid="pool-cloud-remove">{i18nT('kiroCrewServer.pools.cloud.remove')}</Btn>
                </div>
              </div>
              {removing && (
                <div className="flex flex-wrap items-center gap-2" data-testid="pool-cloud-remove-confirm">
                  <span className="text-[12px] text-text-strong">{i18nT('kiroCrewServer.pools.cloud.remove_confirm')}</span>
                  <Btn danger busy={remove.isPending} onClick={() => remove.mutate()} data-testid="pool-cloud-remove-yes">{i18nT('kiroCrewServer.pools.cloud.remove')}</Btn>
                  <Btn onClick={() => setRemoving(false)}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
                </div>
              )}
              <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
                label={i18nT('kiroCrewServer.pools.cloud.on')}
                checked={cloud.enabled}
                onChange={toggle}
                busy={save.isPending}
                anchor={false}
              />
              <div className="text-[12px] text-muted" title={status?.checked_at ? when(status.checked_at) : undefined}>
                {[
                  i18nT('kiroCrewServer.pools.cloud.key_saved', { hint: cloud.key_hint ?? '' }),
                  i18nT('kiroCrewServer.pools.cloud.lifetime_short', { n: fmtNumber(cloud.max_lifetime_minutes) }),
                  status ? i18nT('kiroCrewServer.pools.cloud.summary', { running: fmtNumber(status.running), booting: fmtNumber(status.booting), wanted: fmtNumber(status.wanted) }) : '',
                  status?.suspended ? i18nT('kiroCrewServer.pools.cloud.suspended', { n: fmtNumber(status.suspended) }) : '',
                ].filter(Boolean).join(' · ')}
              </div>
              {status?.error && <ErrorNotice message={status.error} noHandoffReason="the sandbox provider's answer, not an agent task" />}
              {cloud.enabled && !autoscaled && <StatusNotice tone="info" message={i18nT('kiroCrewServer.pools.cloud.not_autoscaled')} />}
              {status && status.recent_stops.length > 0 && (
                <ul className="m-0 flex list-none flex-col gap-0.5 p-0 text-[12px] text-muted" aria-label={i18nT('kiroCrewServer.pools.cloud.stops')} data-testid="pool-cloud-stops">
                  {status.recent_stops.map(stop => (
                    <li key={`${stop.sandbox}-${stop.at}`} className="truncate">
                      <code>{stop.sandbox}</code>{' · '}{reasonText(stop.reason)}{' · '}{ago(stop.at)}
                    </li>
                  ))}
                </ul>
              )}
            </div>
        </div>
      )}
    </div>
  )
}
