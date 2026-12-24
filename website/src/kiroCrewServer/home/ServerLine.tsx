/**
 * An administrator's one line on the server: runners online, pools, chats
 * waiting for a runner and active members, with the Runners and Monitoring
 * pages one click away. Members do not see it.
 */
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ChevronRight } from 'lucide-react'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK } from '../queries'
import { ROUTES } from '../routes'

function Count({ value, label, testId }: { value: number | undefined; label: string; testId: string }) {
  return (
    <div className="flex items-baseline gap-1.5 whitespace-nowrap" data-testid={testId}>
      <dt className="text-[12px] text-muted">{label}</dt>
      <dd className="m-0 text-[14px] font-semibold text-text-strong">{value === undefined ? '—' : fmtNumber(value)}</dd>
    </div>
  )
}

export function ServerLine() {
  const pools = useQuery({ queryKey: QK.pools, queryFn: portalApi.listPoolsAdmin, refetchInterval: 15_000 })
  const members = useQuery({ queryKey: QK.members, queryFn: portalApi.listMembers })
  const list = pools.data
  const online = list?.reduce((n, p) => n + p.runners_online, 0)
  const waiting = list?.reduce((n, p) => n + p.waiting, 0)
  const active = members.data?.filter(m => m.status === 'active').length
  return (
    <div className="mb-5 flex flex-wrap items-center gap-x-5 gap-y-1.5 rounded-xl border border-border bg-card px-4 py-2.5" data-testid="home-server-line">
      <span aria-hidden="true" className={`h-2 w-2 shrink-0 rounded-full ${online ? 'bg-ok' : 'bg-warn'}`} />
      <dl className="m-0 flex flex-wrap items-baseline gap-x-5 gap-y-1">
        <Count value={online} label={i18nT('kiroCrewServer.home.server_runners')} testId="server-runners" />
        <Count value={list?.length} label={i18nT('kiroCrewServer.home.server_pools')} testId="server-pools" />
        <Count value={waiting} label={i18nT('kiroCrewServer.home.server_waiting')} testId="server-waiting" />
        <Count value={active} label={i18nT('kiroCrewServer.home.server_members')} testId="server-members" />
      </dl>
      <span className="ml-auto flex items-center gap-3 text-[12px]">
        <Link to={ROUTES.runners} className="text-muted no-underline hover:text-text">{i18nT('kiroCrewServer.nav.runners')}</Link>
        <Link to={ROUTES.monitoring} className="inline-flex items-center text-muted no-underline hover:text-text">
          {i18nT('kiroCrewServer.nav.monitoring')}<ChevronRight className="lucide-inline" aria-hidden="true" />
        </Link>
      </span>
    </div>
  )
}
