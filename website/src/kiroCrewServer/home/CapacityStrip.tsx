/**
 * Machines you can use: one cell per pool `GET /api/v1/pools` lists, with its
 * free slots and the kinds of machine it has (`targets`). How long a wait is
 * shows only where nothing is free. The pools' own settings are the Runners
 * page's.
 */
import type { UseQueryResult } from '@tanstack/react-query'
import { Cpu } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { Badge } from '../Badge'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { errorText } from '../queries'
import { seconds } from '../pools/poolModel'
import type { Pool } from '../types'
import { EmptyLine, SectionTitle } from './parts'

function PoolCell({ pool }: { pool: Pool }) {
  return (
    <div className="min-w-0 bg-card px-4 py-3" data-testid="pool-cell">
      <div className="flex min-w-0 items-center gap-2">
        <span className="truncate text-[13px] font-semibold text-text-strong" title={pool.name}>{pool.name}</span>
        <Badge variant={pool.free > 0 ? 'ok' : 'warn'} data-testid="pool-free">{i18nT('kiroCrewServer.pools.free', { n: fmtNumber(pool.free) })}</Badge>
      </div>
      {pool.targets.length > 0 ? (
        <ul className="m-0 mt-2 flex list-none flex-wrap gap-1.5 p-0" aria-label={i18nT('kiroCrewServer.machines.kinds')}>
          {pool.targets.map(t => (
            <li key={t.label} data-testid="pool-target" className={`inline-flex items-center gap-1.5 rounded-md border border-border px-2 py-0.5 text-[12px] ${t.free > 0 ? 'text-text-strong' : 'text-muted'}`}>
              <Cpu className="lucide-inline" aria-hidden="true" />
              <span>{t.label === 'unknown' ? i18nT('kiroCrewServer.pools.unknown_kind') : t.label}</span>
              <span className="text-muted">{fmtNumber(t.free)}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="m-0 mt-2 text-[12px] text-muted">{i18nT('kiroCrewServer.machines.none_online')}</p>
      )}
      {pool.free === 0 && pool.typical_wait_seconds ? (
        <p className="m-0 mt-2 text-[12px] text-muted" data-testid="pool-wait">{i18nT('kiroCrewServer.home.typical_wait', { wait: seconds(pool.typical_wait_seconds) })}</p>
      ) : null}
    </div>
  )
}

export function CapacityStrip({ pools }: { pools: UseQueryResult<Pool[]> }) {
  const list = pools.data ?? []
  return (
    <section data-testid="home-capacity">
      <SectionTitle label={i18nT('kiroCrewServer.home.capacity')} count={pools.data ? list.length : undefined} />
      {pools.isPending ? null : pools.isError ? (
        <ErrorNotice message={errorText(pools.error, i18nT('kiroCrewServer.machines.pools_failed'))} noHandoffReason="the portal runs no agent" />
      ) : list.length === 0 ? (
        <EmptyLine testId="no-pools">{i18nT('kiroCrewServer.machines.empty_body')}</EmptyLine>
      ) : (
        <div className="grid gap-px overflow-hidden rounded-xl border border-border bg-border [grid-template-columns:repeat(auto-fit,minmax(16rem,1fr))]">
          {list.map(p => <PoolCell key={p.id} pool={p} />)}
        </div>
      )}
    </section>
  )
}
