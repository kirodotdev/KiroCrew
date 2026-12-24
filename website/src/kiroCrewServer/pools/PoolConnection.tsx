/**
 * Whether a sandbox pool just saved reached its service: the server's sandbox loop
 * asks at once, and this reads its answer until one newer than the save is in.
 */
import { useQuery } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import type { PoolCloud } from '../types'
import { serviceName } from './poolForm'

/** Whether the loop has looked since the setting was last saved. */
function checked(cloud: PoolCloud | null | undefined): boolean {
  return !!cloud?.status?.checked_at && cloud.status.checked_at >= cloud.updated_at
}

export function PoolConnection({ poolId, name, offered }: { poolId: string; name: string; offered: boolean }) {
  const answer = useQuery({
    queryKey: QK.poolCloud(poolId),
    queryFn: () => portalApi.getPoolCloud(poolId),
    refetchInterval: query => (checked(query.state.data?.cloud) ? 15_000 : 1_500),
  })
  const cloud = answer.data?.cloud
  if (answer.isError) return <ErrorNotice message={errorText(answer.error, i18nT('kiroCrewServer.pools.cloud.load_failed'))} noHandoffReason="the portal runs no agent" />
  if (!cloud || !checked(cloud)) {
    return (
      <div role="status" className="flex items-center gap-2 py-3 text-[13px] text-muted" data-testid="pool-connection-checking">
        <Loader2 size={14} className="animate-spin" aria-hidden="true" />
        {i18nT('kiroCrewServer.pools.cloud.checking', { provider: cloud ? serviceName(cloud.api_url) : name })}
      </div>
    )
  }
  if (cloud.status?.error) {
    return <ErrorNotice message={i18nT('kiroCrewServer.pools.cloud.check_failed', { provider: serviceName(cloud.api_url), error: cloud.status.error })} noHandoffReason="the sandbox provider's answer, not an agent task" />
  }
  return (
    <StatusNotice
      tone="ok"
      testId="pool-connection-ok"
      message={offered
        ? i18nT('kiroCrewServer.pools.cloud.check_ok_offered', { provider: serviceName(cloud.api_url), name })
        : i18nT('kiroCrewServer.pools.cloud.check_ok', { provider: serviceName(cloud.api_url) })}
    />
  )
}
