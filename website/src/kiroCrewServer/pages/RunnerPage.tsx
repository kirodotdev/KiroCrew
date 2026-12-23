/**
 * One runner (administrators only): what it is (its facts and agent), what it
 * serves (the leases it holds) and its settings: its name, how many leases it
 * runs at once (with what its CPU and memory recommend), its labels (beside the
 * tags its facts give it and its pool's labels) and which isolations placement
 * may use it for. Drain or remove it from here too.
 */
import { useEffect, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Pause, Play, Trash2 } from 'lucide-react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsField, SettingsToggle } from '../../components/settings'
import { Btn, Input, PanelSectionHeader } from '../../components/ui'
import { Badge } from '../Badge'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { ART, CardSkeletons, PortalPageHeader, StatRow } from '../art'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { POOLS_SECTION, ROUTES } from '../routes'
import { ago, when } from '../time'
import { LeaseStateBadge, factsLabel, leaseTitle } from '../pools/poolModel'
import { LabelEditor, labelsInUse } from '../pools/LabelEditor'
import { ISOLATIONS, isolationHint, isolationLabel, nestedLabel } from '../pools/runnerIsolation'
import type { Runner, RunnerChange, RunnerIsolation } from '../types'

interface Form { name: string; capacity: string; isolations: RunnerIsolation[]; labels: string[] }

const formOf = (runner: Runner): Form => ({
  name: runner.name,
  capacity: String(runner.capacity),
  isolations: [...(runner.isolations?.offered ?? [])],
  labels: [...runner.labels].sort(),
})

/** Only what changed, so a save never writes back a setting it did not touch. */
function changeOf(form: Form, runner: Runner): RunnerChange {
  const change: RunnerChange = {}
  if (form.name.trim() && form.name.trim() !== runner.name) change.name = form.name.trim()
  const capacity = Math.floor(Number(form.capacity))
  if (!runner.ephemeral && capacity >= 1 && capacity !== runner.capacity) change.capacity = capacity
  const offered = runner.isolations?.offered ?? []
  const same = form.isolations.length === offered.length && form.isolations.every(i => offered.includes(i))
  if (!same && form.isolations.length) change.isolations = ISOLATIONS.filter(i => form.isolations.includes(i))
  if (form.labels.join(',') !== [...runner.labels].sort().join(',')) change.labels = form.labels
  return change
}

function fact(runner: Runner, key: string): string {
  const value = runner.facts?.[key]
  return value === undefined || value === null || value === '' ? '—' : String(value)
}

function RunnerSettings({ runner }: { runner: Runner }) {
  const client = useQueryClient()
  const [form, setForm] = useState<Form>(() => formOf(runner))
  useEffect(() => { setForm(formOf(runner)) }, [runner])
  const save = useMutation({
    mutationFn: (change: RunnerChange) => portalApi.updateRunner(runner.id, change),
    onSuccess: saved => {
      client.setQueryData(QK.runner(runner.id), (old: Runner | undefined) => ({ ...old, ...saved }))
      void client.invalidateQueries({ queryKey: QK.runners })
      void client.invalidateQueries({ queryKey: QK.pools })
      notify(i18nT('kiroCrewServer.runners.saved', { name: saved.name }))
    },
  })
  const runners = useQuery({ queryKey: QK.runners, queryFn: portalApi.listRunners, staleTime: 60_000 })
  const pools = useQuery({ queryKey: QK.pools, queryFn: portalApi.listPoolsAdmin, staleTime: 60_000 })
  const change = changeOf(form, runner)
  const dirty = Object.keys(change).length > 0
  const supported = runner.isolations?.supported ?? null
  const recommended = runner.recommended_capacity ?? null
  const nested = nestedLabel(runner.isolations?.nested ?? null)
  const toggle = (isolation: RunnerIsolation) => (on: boolean) => setForm(f => ({
    ...f,
    isolations: on ? [...f.isolations, isolation] : f.isolations.filter(i => i !== isolation),
  }))
  const submit = (e?: FormEvent) => { e?.preventDefault(); if (dirty) save.mutate(change) }

  return (
    <form className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4" onSubmit={submit} data-testid="runner-settings">
      {/* No hand-off: the form holds the runner's unsaved settings. */}
      <ErrorNotice message={save.isError ? errorText(save.error, i18nT('kiroCrewServer.runners.save_failed')) : null} noHandoffReason="unsaved runner settings" />
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.name')} controlId="pcs-runner-name">
          <Input id="pcs-runner-name" value={form.name} maxLength={63} onChange={e => setForm(f => ({ ...f, name: e.target.value }))} />
        </SettingsField>
        <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */
          label={i18nT('kiroCrewServer.runners.slots')}
          hint={runner.ephemeral ? i18nT('kiroCrewServer.runners.slots_ephemeral') : i18nT('kiroCrewServer.runners.slots_hint')}
          controlId="pcs-runner-slots"
        >
          <div className="flex items-center gap-2">
            <Input
              id="pcs-runner-slots"
              type="number"
              inputMode="numeric"
              min={1}
              max={256}
              disabled={runner.ephemeral}
              value={form.capacity}
              onChange={e => setForm(f => ({ ...f, capacity: e.target.value }))}
              className="w-24"
            />
            {recommended !== null && !runner.ephemeral && (
              <Btn
                onClick={() => setForm(f => ({ ...f, capacity: String(recommended) }))}
                disabled={form.capacity === String(recommended)}
                data-testid="runner-use-recommended"
              >
                {i18nT('kiroCrewServer.runners.use_recommended', { n: fmtNumber(recommended) })}
              </Btn>
            )}
          </div>
        </SettingsField>
      </div>
      <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.labels.own')} hint={i18nT('kiroCrewServer.labels.hint')} controlId="pcs-runner-labels">
        <LabelEditor
          id="pcs-runner-labels"
          value={form.labels}
          onChange={labels => setForm(f => ({ ...f, labels }))}
          tags={runner.tags ?? []}
          inherited={runner.pool_labels ?? []}
          suggestions={labelsInUse(runners.data, pools.data)}
        />
      </SettingsField>
      <PanelSectionHeader label={i18nT('kiroCrewServer.sandboxes.isolation')} />
      {supported === null && <StatusNotice tone="info" message={i18nT('kiroCrewServer.runners.isolation_unknown')} />}
      <div className="flex flex-col gap-1" data-testid="runner-isolations">
        {ISOLATIONS.map(isolation => {
          const can = supported === null ? form.isolations.includes(isolation) : supported.includes(isolation)
          const on = form.isolations.includes(isolation)
          return (
            <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
              key={isolation}
              label={isolationLabel(isolation)}
              labelBadge={isolation === 'container_nested' && nested ? <Badge variant="muted">{nested}</Badge> : undefined}
              hint={isolationHint(isolation)}
              description={can ? undefined : i18nT('kiroCrewServer.runners.isolation_unsupported')}
              checked={on}
              // The last one stays: a runner offered for nothing would serve nothing.
              disabled={!can || (on && form.isolations.length === 1)}
              onChange={toggle(isolation)}
              anchor={false}
            />
          )
        })}
      </div>
      {form.isolations.includes('process') && <StatusNotice tone="warn" message={i18nT('kiroCrewServer.runners.process_warning')} />}
      {runner.isolations?.nested === 'privileged' && form.isolations.includes('container_nested') && (
        <StatusNotice tone="warn" message={i18nT('kiroCrewServer.runners.privileged_warning')} />
      )}
      <div className="flex flex-wrap items-center justify-end gap-2">
        {runner.isolations?.chosen && (
          <Btn onClick={() => save.mutate({ isolations: null })} disabled={save.isPending} data-testid="runner-isolation-reset">
            {i18nT('kiroCrewServer.runners.isolation_reset')}
          </Btn>
        )}
        <Btn primary type="submit" busy={save.isPending} disabled={!dirty || save.isPending} data-testid="runner-save">
          {i18nT('kiroCrewServer.pools.save')}
        </Btn>
      </div>
    </form>
  )
}

export function RunnerPage() {
  const { id = '' } = useParams()
  const client = useQueryClient()
  const navigate = useNavigate()
  const { confirm, confirmDialog } = useConfirm()
  const runner = useQuery({ queryKey: QK.runner(id), queryFn: () => portalApi.getRunner(id), refetchInterval: 15_000 })
  const drain = useMutation({
    mutationFn: (r: Runner) => portalApi.drainRunner(r.id, !r.draining),
    onSuccess: (_v, r) => {
      void client.invalidateQueries({ queryKey: QK.runners })
      void client.invalidateQueries({ queryKey: QK.pools })
      notify(!r.draining ? i18nT('kiroCrewServer.pools.drained', { name: r.name }) : i18nT('kiroCrewServer.pools.undrained', { name: r.name }))
    },
  })
  const remove = useMutation({
    mutationFn: (r: Runner) => portalApi.removeRunner(r.id),
    onSuccess: (_v, r) => {
      void client.invalidateQueries({ queryKey: QK.runners })
      void client.invalidateQueries({ queryKey: QK.pools })
      notify(i18nT('kiroCrewServer.runners.removed', { name: r.name }))
      navigate(ROUTES.runners)
    },
  })
  const askRemove = async (r: Runner) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.runners.remove_title', { name: r.name }),
      body: i18nT('kiroCrewServer.runners.remove_body_leases'),
      confirmLabel: i18nT('kiroCrewServer.runners.remove'),
    })
    if (ok) remove.mutate(r)
  }
  const back = (
    <Link to={ROUTES.runners} className="inline-flex items-center gap-1 text-[13px] text-muted hover:text-text" data-testid="runner-back">
      <ArrowLeft className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.runners.title')}
    </Link>
  )
  const r = runner.data
  const failed = drain.isError ? errorText(drain.error, i18nT('kiroCrewServer.pools.drain_failed'))
    : remove.isError ? errorText(remove.error, i18nT('kiroCrewServer.runners.remove_failed')) : null

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="runner-page">
      <div className="px-4 pt-4 md:px-6">{back}</div>
      {runner.isPending ? <div className="px-4 pt-4 md:px-6"><CardSkeletons count={2} /></div> : runner.isError || !r ? (
        <div className="px-4 pt-4 md:px-6">
          <ErrorNotice message={errorText(runner.error, i18nT('kiroCrewServer.runners.load_one_failed'))} noHandoffReason="the portal runs no agent" />
        </div>
      ) : (
        <>
          <PortalPageHeader
            art={ART.runners}
            title={r.name}
            subtitle={factsLabel(r.facts) || undefined}
            actions={(
              <>
                <Btn onClick={() => drain.mutate(r)} busy={drain.isPending} data-testid="runner-drain">
                  {r.draining ? <Play className="lucide-inline" aria-hidden="true" /> : <Pause className="lucide-inline" aria-hidden="true" />}
                  {r.draining ? i18nT('kiroCrewServer.pools.undrain') : i18nT('kiroCrewServer.pools.drain')}
                </Btn>
                <Btn onClick={() => { void askRemove(r) }} data-testid="runner-remove">
                  <Trash2 className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.runners.remove')}
                </Btn>
              </>
            )}
          />
          <div className="flex flex-col gap-3 px-4 md:px-6">
            <ErrorNotice message={failed} noHandoffReason="the portal runs no agent" />
            <div className="flex flex-wrap items-center gap-1.5" data-testid="runner-badges">
              <Badge variant={r.online ? 'ok' : 'muted'}>{r.online ? i18nT('kiroCrewServer.runners.online') : i18nT('kiroCrewServer.runners.offline')}</Badge>
              {r.draining && <Badge variant="warn">{i18nT('kiroCrewServer.pools.draining')}</Badge>}
              {r.ephemeral && <Badge variant="muted">{i18nT('kiroCrewServer.pools.ephemeral')}</Badge>}
              {r.pool_name && (
                <Link to={`${ROUTES.runners}#${POOLS_SECTION}`} className="no-underline"><Badge variant="muted">{r.pool_name}</Badge></Link>
              )}
              <span className="text-[12px] text-muted" title={when(r.last_seen_at)}>
                {r.last_seen_at ? i18nT('kiroCrewServer.runners.seen', { when: ago(r.last_seen_at) }) : i18nT('kiroCrewServer.runners.never_seen')}
              </span>
            </div>
            <StatRow
              stats={[
                { label: i18nT('kiroCrewServer.runners.stat_in_use'), value: i18nT('kiroCrewServer.runners.load', { used: fmtNumber(r.load), capacity: fmtNumber(r.capacity) }) },
                { label: i18nT('kiroCrewServer.runners.cpu'), value: fact(r, 'cpu') },
                { label: i18nT('kiroCrewServer.runners.memory'), value: r.facts?.memory_gb ? i18nT('kiroCrewServer.runners.memory_gb', { n: fmtNumber(Number(r.facts.memory_gb)) }) : '—' },
                { label: i18nT('kiroCrewServer.runners.recommended'), value: r.recommended_capacity ?? '—', accent: true },
              ]}
            />
            <RunnerSettings runner={r} />
            <PanelSectionHeader label={i18nT('kiroCrewServer.runners.leases')} count={fmtNumber(r.leases?.length ?? 0)} />
            {(r.leases ?? []).length === 0 ? (
              <p className="m-0 text-[12px] text-muted">{i18nT('kiroCrewServer.runners.no_leases')}</p>
            ) : (
              <div className="overflow-hidden rounded-lg border border-border [&>*]:px-3 [&>*]:py-2.5 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border">
                {(r.leases ?? []).map(lease => (
                  <div key={lease.id} className="flex items-center gap-3" data-testid="runner-lease">
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[13px] text-text-strong">{leaseTitle(lease)}</div>
                      <div className="truncate text-[12px] text-muted">
                        {[lease.owner_label, lease.started_at ? i18nT('kiroCrewServer.runners.started', { when: ago(lease.started_at) }) : ''].filter(Boolean).join(' · ')}
                      </div>
                    </div>
                    <LeaseStateBadge state={lease.state} />
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
      {confirmDialog}
    </div>
  )
}
