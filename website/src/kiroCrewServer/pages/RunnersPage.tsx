/**
 * Runners (administrators only): the machines that serve chats' leases, in two
 * views. *Runners* leads with the shared compute (`ComputeGroups`: the named
 * groups of pools people pick from), then lists the static runners, registered by hand, then the runner
 * pools that enroll and autoscale their own; a runner opens its own page
 * (`RunnerPage`) for its settings and labels. *Add runners* (`?view=deploy`)
 * holds the examples that register a static runner (`RegisterRunner`) and the
 * templates that deploy a pool on ECS, EC2 or Kubernetes (`DeployPool`).
 */
import { useEffect, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { ChevronRight, Plus, Server } from 'lucide-react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import SegmentedControl from '../../components/SegmentedControl'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn } from '../../components/ui'
import { Badge } from '../Badge'
import { ART, CardSkeletons, PortalEmpty, PortalPageHeader, StatRow } from '../art'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { COMPUTE_SECTION, POOLS_SECTION, runnerPath } from '../routes'
import { ago, when } from '../time'
import { ComputeGroups } from '../pools/ComputeGroups'
import { DeployPool, RegisterRunner } from '../pools/DeployTemplates'
import { PoolDialog } from '../pools/PoolDialog'
import { TokenDialog } from '../pools/PoolDialogs'
import { PoolPanel } from '../pools/PoolPanel'
import { labelsInUse } from '../pools/LabelEditor'
import { factsLabel } from '../pools/poolModel'
import { isolationLabel } from '../pools/runnerIsolation'
import type { Pool, Runner } from '../types'

function SectionHeading({ id, title, count, actions }: { id?: string; title: string; count?: number; actions?: ReactNode }) {
  return (
    <div id={id} className="mt-2 flex scroll-mt-4 flex-wrap items-center gap-2">
      <h2 className="m-0 text-[15px] font-semibold text-text-strong">{title}</h2>
      {count !== undefined && <Badge variant="muted">{fmtNumber(count)}</Badge>}
      {actions && <div className="ml-auto flex items-center gap-1.5">{actions}</div>}
    </div>
  )
}

function RunnerRow({ runner }: { runner: Runner }) {
  const load = runner.capacity > 0 ? Math.min(1, runner.load / runner.capacity) : 0
  const offered = runner.isolations?.offered ?? []
  const kind = factsLabel(runner.facts)
  return (
    <Link
      to={runnerPath(runner.id)}
      className="flex items-center gap-3 text-inherit no-underline hover:bg-bg-hover focus-ring"
      data-testid="runner-row"
      aria-label={i18nT('kiroCrewServer.runners.open_named', { name: runner.name })}
    >
      <span className={`relative inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${runner.online ? 'bg-accent-subtle text-accent' : 'bg-bg-elevated text-muted'}`}>
        <Server size={16} aria-hidden="true" />
        <span
          role="status"
          aria-label={runner.online ? i18nT('kiroCrewServer.runners.online') : i18nT('kiroCrewServer.runners.offline')}
          className={`absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-card ${runner.online ? (runner.draining ? 'bg-warn' : 'bg-ok') : 'bg-muted'}`}
        />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <span className="truncate text-[13px] font-semibold text-text-strong">{runner.name}</span>
          {runner.draining && <Badge variant="warn">{i18nT('kiroCrewServer.pools.draining')}</Badge>}
          {offered.map(i => <Badge key={i} variant="aim" data-testid="runner-isolation">{isolationLabel(i)}</Badge>)}
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-1">
          {(runner.tags ?? []).map(t => <Badge key={t} variant="aim">{t}</Badge>)}
          {[...new Set([...(runner.pool_labels ?? []), ...runner.labels])].map(l => <Badge key={l} variant="muted">{l}</Badge>)}
          <span className="truncate text-[12px] text-muted" title={when(runner.last_seen_at)}>
            {[kind, runner.last_seen_at ? i18nT('kiroCrewServer.runners.seen', { when: ago(runner.last_seen_at) }) : i18nT('kiroCrewServer.runners.never_seen')]
              .filter(Boolean).join(' · ')}
          </span>
        </div>
      </div>
      <div className="hidden w-36 shrink-0 sm:block">
        <div className="text-[12px] text-muted">{i18nT('kiroCrewServer.runners.load', { used: fmtNumber(runner.load), capacity: fmtNumber(runner.capacity) })}</div>
        <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-bg-elevated" aria-hidden="true">
          <motion.div className="h-full rounded-full bg-accent" initial={{ width: 0 }} animate={{ width: `${Math.round(load * 100)}%` }} transition={{ duration: 0.5, ease: 'easeOut' }} />
        </div>
      </div>
      <ChevronRight size={16} className="shrink-0 text-muted" aria-hidden="true" />
    </Link>
  )
}

type View = 'runners' | 'deploy'

export function RunnersPage() {
  const client = useQueryClient()
  const location = useLocation()
  const runners = useQuery({ queryKey: QK.runners, queryFn: portalApi.listRunners, refetchInterval: 15_000 })
  const pools = useQuery({ queryKey: QK.pools, queryFn: portalApi.listPoolsAdmin, refetchInterval: 15_000 })
  const { confirm, confirmDialog } = useConfirm()
  // Seeing and editing runners, or adding them: `?view=deploy` opens the second.
  const [params, setParams] = useSearchParams()
  const view: View = params.get('view') === 'deploy' ? 'deploy' : 'runners'
  const setView = (next: View) => setParams(next === 'deploy' ? { view: next } : {}, { replace: true })
  const [editing, setEditing] = useState<Pool | null>(null)
  const [creating, setCreating] = useState(false)
  const [enrolling, setEnrolling] = useState<Pool | null>(null)
  const [addingGroup, setAddingGroup] = useState(false)
  const removePool = useMutation({
    mutationFn: (pool: Pool) => portalApi.deletePool(pool.id),
    onSuccess: (_v, pool) => {
      void client.invalidateQueries({ queryKey: QK.pools })
      void client.invalidateQueries({ queryKey: QK.computeGroups })
      notify(i18nT('kiroCrewServer.pools.deleted', { name: pool.name }))
    },
  })
  const askDelete = async (pool: Pool) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.pools.delete_title', { name: pool.name }),
      body: i18nT('kiroCrewServer.pools.delete_body'),
      confirmLabel: i18nT('kiroCrewServer.pools.delete'),
    })
    if (ok) removePool.mutate(pool)
  }
  const saved = (pool: Pool) => {
    const created = creating
    setCreating(false)
    setEditing(null)
    void client.invalidateQueries({ queryKey: QK.pools })
    void client.invalidateQueries({ queryKey: QK.computeGroups })
    notify(created ? i18nT('kiroCrewServer.pools.created', { name: pool.name }) : i18nT('kiroCrewServer.pools.saved', { name: pool.name }))
  }
  const refreshRunners = () => { void client.invalidateQueries({ queryKey: QK.runners }) }

  // `#pools` lands on the pools section once it has rendered.
  const toPools = location.hash === `#${POOLS_SECTION}` && view === 'runners'
  const poolsReady = pools.isSuccess
  useEffect(() => {
    if (toPools && poolsReady) document.getElementById(POOLS_SECTION)?.scrollIntoView({ block: 'start' })
  }, [toPools, poolsReady])

  const all = runners.data ?? []
  const staticId = pools.data?.find(p => p.static)?.id ?? null
  const statics = all.filter(r => !r.pool_id || r.pool_id === staticId)
  const pooled = (pools.data ?? []).filter(p => !p.static)
  const online = all.filter(r => r.online).length
  const capacity = all.reduce((n, r) => n + (r.online ? r.capacity : 0), 0)
  const used = all.reduce((n, r) => n + (r.online ? r.load : 0), 0)
  const waiting = pooled.reduce((n, p) => n + p.waiting, 0)
  const addPool = <Btn onClick={() => setCreating(true)} data-testid="add-pool"><Plus className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.pools.add')}</Btn>

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="runners-page">
      <PortalPageHeader
        art={ART.runners}
        title={i18nT('kiroCrewServer.runners.title')}
        subtitle={i18nT('kiroCrewServer.runners.subtitle_leases')}
      />
      <div className="flex flex-col gap-3 px-4 md:px-6">
        <div className="flex">
          <SegmentedControl<View>
            layoutId="pcs-runners-view"
            collapse={false}
            value={view}
            onChange={setView}
            ariaLabel={i18nT('kiroCrewServer.runners.title')}
            segments={[
              { key: 'runners', label: i18nT('kiroCrewServer.runners.title') },
              { key: 'deploy', label: i18nT('kiroCrewServer.deploy.tab') },
            ]}
          />
        </div>
        {view === 'deploy' ? (
          <div className="flex flex-col gap-3" data-testid="runners-deploy">
            <RegisterRunner onRegistered={refreshRunners} />
            {pools.isSuccess && <DeployPool pools={pooled.filter(p => !p.desktop)} />}
          </div>
        ) : (
        <>
        {all.length > 0 && (
          <StatRow
            stats={[
              { label: i18nT('kiroCrewServer.runners.stat_runners'), value: all.length },
              { label: i18nT('kiroCrewServer.runners.online'), value: online, tone: online ? 'ok' : 'warn' },
              { label: i18nT('kiroCrewServer.runners.stat_slots_online'), value: capacity, accent: true },
              { label: i18nT('kiroCrewServer.runners.stat_in_use'), value: used },
              ...(waiting ? [{ label: i18nT('kiroCrewServer.pools.waiting'), value: waiting, tone: 'warn' as const }] : []),
            ]}
          />
        )}

        <SectionHeading
          id={COMPUTE_SECTION}
          title={i18nT('kiroCrewServer.groups.title')}
          actions={<Btn onClick={() => setAddingGroup(true)} disabled={addingGroup} data-testid="add-group"><Plus className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.groups.add')}</Btn>}
        />
        <ComputeGroups pools={pools.data ?? []} adding={addingGroup} onAdded={() => setAddingGroup(false)} />

        <SectionHeading title={i18nT('kiroCrewServer.runners.static_title')} count={runners.isSuccess ? statics.length : undefined} />
        {runners.isPending ? <CardSkeletons count={2} /> : runners.isError ? (
          <ErrorNotice message={errorText(runners.error, i18nT('kiroCrewServer.runners.load_failed'))} noHandoffReason="the portal runs no agent" />
        ) : statics.length === 0 ? (
          <PortalEmpty art={ART.runners} title={i18nT('kiroCrewServer.runners.empty_title')} body={i18nT('kiroCrewServer.runners.empty_body_static')} testId="static-runners-empty" />
        ) : (
          <div data-settings-box="" data-testid="static-runners" className="overflow-hidden rounded-xl border border-border bg-card [&>*]:px-4 [&>*]:py-3 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border">
            {statics.map(r => <RunnerRow key={r.id} runner={r} />)}
          </div>
        )}

        <SectionHeading id={POOLS_SECTION} title={i18nT('kiroCrewServer.pools.section_title')} count={pools.isSuccess ? pooled.length : undefined} actions={addPool} />
        <ErrorNotice message={removePool.isError ? errorText(removePool.error, i18nT('kiroCrewServer.pools.delete_failed')) : null} noHandoffReason="the portal runs no agent" />
        {pools.isPending ? <CardSkeletons count={1} /> : pools.isError ? (
          <ErrorNotice message={errorText(pools.error, i18nT('kiroCrewServer.pools.load_failed'))} noHandoffReason="the portal runs no agent" />
        ) : pooled.length === 0 ? (
          <PortalEmpty art={ART.pools} title={i18nT('kiroCrewServer.pools.empty_title')} body={i18nT('kiroCrewServer.pools.empty_body')} testId="pools-empty" />
        ) : (
          pooled.map((p, i) => (
            <PoolPanel key={p.id} pool={p} index={i} onEdit={() => setEditing(p)} onAddRunners={() => setEnrolling(p)} onDelete={() => { void askDelete(p) }} />
          ))
        )}
        </>
        )}
      </div>
      <PoolDialog
        open={creating || editing !== null}
        pool={editing}
        onClose={() => { setCreating(false); setEditing(null) }}
        onSaved={saved}
        suggestions={labelsInUse(runners.data, pools.data)}
      />
      <TokenDialog pool={enrolling} onClose={() => setEnrolling(null)} onCreated={() => { if (enrolling) void client.invalidateQueries({ queryKey: QK.poolTokens(enrolling.id) }) }} />
      {confirmDialog}
    </div>
  )
}
