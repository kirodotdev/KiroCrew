/**
 * Running for you: the person's live leases, from `GET /api/v1/leases`, with
 * *Release* on an active lease that has a hold, *Resume* on a kept or saved
 * one and *End* (confirmed) on any live one. A waiting lease says why, by pool name.
 */
import { useMutation, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { AnimatePresence, motion } from 'framer-motion'
import { Cpu, LogOut, Play, X } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn } from '../../components/ui'
import { CardSkeletons } from '../art'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { ago, until } from '../time'
import { LeaseStateBadge, factsLabel, leaseTitle, waitingReason } from '../pools/poolModel'
import type { RunnerLease, SharedFolder } from '../types'
import { SharedIcon } from './SharedSections'
import { EmptyLine, RowCard, RowIcon, SectionTitle, TAP } from './parts'

type LeaseAction = 'release' | 'resume' | 'end'

const LIVE = new Set(['active', 'held', 'waiting', 'starting', 'parked'])

function leaseLine(lease: RunnerLease): string {
  if (lease.state === 'held' && lease.hold_until) return i18nT('kiroCrewServer.machines.kept_until', { when: until(lease.hold_until) })
  if (lease.state === 'waiting') return i18nT('kiroCrewServer.machines.waiting_since', { when: ago(lease.requested_at) })
  if (lease.state === 'parked' && lease.parked_until) return i18nT('kiroCrewServer.machines.saved_until', { when: until(lease.parked_until) })
  if (lease.started_at) return i18nT('kiroCrewServer.machines.since', { when: ago(lease.started_at) })
  return ''
}

function LeaseRow({ lease, poolNames, sharedByLease, busy, onAction }: {
  lease: RunnerLease
  poolNames: ReadonlyMap<string, string>
  sharedByLease: ReadonlyMap<string, SharedFolder>
  busy: LeaseAction | null
  onAction: (a: LeaseAction) => void
}) {
  const shared = sharedByLease.get(lease.id)
  const title = shared?.name ?? leaseTitle(lease)
  const where = [lease.pool_name, factsLabel(lease.runner_facts), lease.runner_name].filter(Boolean).join(' · ')
  const line = leaseLine(lease)
  return (
    <motion.div layout="position" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="flex flex-wrap items-start gap-3 sm:items-center" data-testid="lease-row" data-state={lease.state}>
      <RowIcon live={lease.state === 'active'}>
        {shared ? <SharedIcon kind={shared.kind} /> : <Cpu size={16} aria-hidden="true" />}
      </RowIcon>
      <div className="min-w-0 flex-1 basis-[14rem]">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="truncate text-[13px] font-semibold text-text-strong" title={title}>{title}</span>
          <LeaseStateBadge state={lease.state} />
        </div>
        <div className="mt-0.5 flex min-w-0 flex-wrap gap-x-2 text-[12px] text-muted">
          {where && <span className="truncate">{where}</span>}
          {line && <span>{line}</span>}
        </div>
        {lease.detail && <p className={`m-0 mt-0.5 text-[12px] ${lease.state === 'failed' ? 'text-danger-ink' : 'text-muted'}`} data-testid="lease-detail">{lease.state === 'waiting' ? waitingReason(lease.detail, poolNames) : lease.detail}</p>}
      </div>
      <div className="ml-12 flex shrink-0 items-center gap-1.5 sm:ml-auto [&_button]:whitespace-nowrap">
        {lease.state === 'active' && lease.hold_minutes > 0 && (
          <Btn onClick={() => onAction('release')} busy={busy === 'release'} disabled={busy !== null} className={TAP} data-testid="lease-release">
            <LogOut className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.machines.release')}
          </Btn>
        )}
        {(lease.state === 'held' || lease.state === 'parked') && (
          <Btn primary onClick={() => onAction('resume')} busy={busy === 'resume'} disabled={busy !== null} className={TAP} data-testid="lease-resume">
            <Play className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.machines.resume')}
          </Btn>
        )}
        {LIVE.has(lease.state) && (
          <Btn aria-label={i18nT('kiroCrewServer.machines.end_named', { name: title })} onClick={() => onAction('end')} busy={busy === 'end'} disabled={busy !== null} className={TAP} data-testid="lease-end">
            <X className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.machines.end')}
          </Btn>
        )}
      </div>
    </motion.div>
  )
}

export function RunningSection({ leases, poolNames, sharedByLease }: {
  leases: UseQueryResult<RunnerLease[]>
  poolNames: ReadonlyMap<string, string>
  /** The shared folder or session by the id of the lease it runs on. */
  sharedByLease: ReadonlyMap<string, SharedFolder>
}) {
  const client = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  const change = useMutation({
    mutationFn: ({ lease, action }: { lease: RunnerLease; action: LeaseAction }) =>
      action === 'release' ? portalApi.releaseLease(lease.id).then(() => undefined) : action === 'resume' ? portalApi.resumeLease(lease.id).then(() => undefined) : portalApi.endLease(lease.id),
    onSuccess: (_v, { lease, action }) => {
      void client.invalidateQueries({ queryKey: QK.leases })
      void client.invalidateQueries({ queryKey: QK.myPools })
      void client.invalidateQueries({ queryKey: QK.folders })
      const name = sharedByLease.get(lease.id)?.name ?? leaseTitle(lease)
      notify(action === 'release'
        ? i18nT('kiroCrewServer.machines.released', { name })
        : action === 'resume' ? i18nT('kiroCrewServer.machines.resumed', { name }) : i18nT('kiroCrewServer.machines.ended', { name }))
    },
  })
  const act = async (lease: RunnerLease, action: LeaseAction) => {
    if (action === 'end') {
      const ok = await confirm({
        title: i18nT('kiroCrewServer.machines.end_title', { name: sharedByLease.get(lease.id)?.name ?? leaseTitle(lease) }),
        body: i18nT('kiroCrewServer.machines.end_body'),
        confirmLabel: i18nT('kiroCrewServer.machines.end'),
      })
      if (!ok) return
    }
    change.mutate({ lease, action })
  }
  const busyFor = (lease: RunnerLease): LeaseAction | null =>
    change.isPending && change.variables?.lease.id === lease.id ? change.variables.action : null
  const mine = leases.data ?? []

  return (
    <section data-testid="home-running">
      <SectionTitle first label={i18nT('kiroCrewServer.home.running')} count={leases.data ? mine.length : undefined} />
      <ErrorNotice message={change.isError ? errorText(change.error, i18nT('kiroCrewServer.machines.change_failed')) : null} className="mb-3" noHandoffReason="the portal runs no agent" />
      {leases.isPending ? <CardSkeletons count={1} /> : leases.isError ? (
        <ErrorNotice message={errorText(leases.error, i18nT('kiroCrewServer.machines.leases_failed'))} noHandoffReason="the portal runs no agent" />
      ) : mine.length === 0 ? (
        <EmptyLine testId="no-leases">{i18nT('kiroCrewServer.home.running_none')}</EmptyLine>
      ) : (
        <RowCard>
          <AnimatePresence initial={false}>
            {mine.map(l => <LeaseRow key={l.id} lease={l} poolNames={poolNames} sharedByLease={sharedByLease} busy={busyFor(l)} onAction={a => { void act(l, a) }} />)}
          </AnimatePresence>
        </RowCard>
      )}
      {confirmDialog}
    </section>
  )
}
