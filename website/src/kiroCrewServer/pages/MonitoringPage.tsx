/**
 * Monitoring (administrators only): how long chats wait for a runner, what
 * each pool has online, the failure counters an alert would fire on, and the
 * scrape tokens a Prometheus or CloudWatch agent reads `/metrics` with. The
 * numbers are the same ones `/metrics` exports.
 */
import { useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { KeyRound, Plus, Trash2 } from 'lucide-react'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import Modal from '../../components/Modal'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsField } from '../../components/settings'
import { Btn, IconButton, Input, PanelSectionHeader } from '../../components/ui'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../../components/ui/table'
import { fmtNumber } from '../../i18n/format'
import { spacedBytes } from '../pools/poolModel'
import { i18nT } from '../../i18n/t'
import { ART, CardSkeletons, PortalEmpty, PortalPageHeader, StatRow } from '../art'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { ago, when } from '../time'
import { seconds } from '../pools/poolModel'
import type { MetricsCounter, MetricsSnapshot, MetricsToken } from '../types'

const BOX = 'overflow-hidden rounded-xl border border-border bg-card'

/** The counters an alert pack fires on, in the order they show. */
function counterLabel(name: string): string | null {
  switch (name) {
    case 'pcs_lease_failures_total': return i18nT('kiroCrewServer.monitoring.c_lease_failures')
    case 'pcs_runners_lost_total': return i18nT('kiroCrewServer.monitoring.c_runners_lost')
    case 'pcs_holds_expired_total': return i18nT('kiroCrewServer.monitoring.c_holds_expired')
    case 'pcs_snapshot_failures_total': return i18nT('kiroCrewServer.monitoring.c_snapshot_failures')
    case 'pcs_runner_auth_failures_total': return i18nT('kiroCrewServer.monitoring.c_auth_failures')
    case 'pcs_runner_token_rotations_total': return i18nT('kiroCrewServer.monitoring.c_rotations')
    default: return null
  }
}

const COUNTERS = [
  'pcs_lease_failures_total', 'pcs_runners_lost_total', 'pcs_holds_expired_total',
  'pcs_snapshot_failures_total', 'pcs_runner_auth_failures_total', 'pcs_runner_token_rotations_total',
]

function counterTotals(counters: MetricsCounter[]): { name: string; label: string; value: number }[] {
  return COUNTERS.map(name => ({
    name,
    label: counterLabel(name) ?? name,
    value: counters.filter(c => c.name === name).reduce((n, c) => n + c.value, 0),
  }))
}

/** A column heading over numbers: right-aligned, as its cells are. */
function NumberHead({ children }: { children: ReactNode }) {
  return <TableHead><div className="text-right">{children}</div></TableHead>
}

function NumberCell({ warn, title, children }: { warn?: boolean; title?: string; children: ReactNode }) {
  return <TableCell title={title}><div className={`text-right tabular-nums ${warn ? 'text-warn-text' : ''}`}>{children}</div></TableCell>
}

function PoolTable({ data }: { data: MetricsSnapshot }) {
  return (
    <div className={BOX}>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>{i18nT('kiroCrewServer.monitoring.pool')}</TableHead>
            <NumberHead>{i18nT('kiroCrewServer.pools.waiting')}</NumberHead>
            <NumberHead>{i18nT('kiroCrewServer.monitoring.oldest_wait')}</NumberHead>
            <NumberHead>{i18nT('kiroCrewServer.monitoring.p50')}</NumberHead>
            <NumberHead>{i18nT('kiroCrewServer.monitoring.p95')}</NumberHead>
            <NumberHead>{i18nT('kiroCrewServer.monitoring.runners')}</NumberHead>
            <NumberHead>{i18nT('kiroCrewServer.monitoring.slots')}</NumberHead>
            <NumberHead>{i18nT('kiroCrewServer.pools.desired')}</NumberHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {data.pools.map(p => (
            <TableRow key={p.id} data-testid="metrics-pool">
              <TableCell><span className="font-medium text-text-strong">{p.name}</span></TableCell>
              <NumberCell warn={p.waiting > 0}>{fmtNumber(p.waiting)}</NumberCell>
              <NumberCell>{p.waiting ? seconds(p.oldest_wait_seconds) : '—'}</NumberCell>
              <NumberCell>{seconds(p.wait_p50_seconds)}</NumberCell>
              <NumberCell>{seconds(p.wait_p95_seconds)}</NumberCell>
              <NumberCell title={i18nT('kiroCrewServer.monitoring.runners_title', {
                busy: fmtNumber(p.runners.busy), draining: fmtNumber(p.runners.draining), offline: fmtNumber(p.runners.offline),
              })}>
                {i18nT('kiroCrewServer.monitoring.online_of', { online: fmtNumber(p.runners.online), total: fmtNumber(p.runners.online + p.runners.offline) })}
              </NumberCell>
              <NumberCell>{i18nT('kiroCrewServer.runners.load', { used: fmtNumber(p.used_slots), capacity: fmtNumber(p.capacity_slots) })}</NumberCell>
              <NumberCell>{fmtNumber(p.desired_runners)}</NumberCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

function ScrapeTokens() {
  const client = useQueryClient()
  const tokens = useQuery({ queryKey: QK.metricsTokens, queryFn: portalApi.listMetricsTokens })
  const { confirm, confirmDialog } = useConfirm()
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState('')
  const [secret, setSecret] = useState<string | null>(null)
  const create = useMutation({
    mutationFn: () => portalApi.createMetricsToken(name.trim()),
    onSuccess: answer => {
      setSecret(answer.secret)
      void client.invalidateQueries({ queryKey: QK.metricsTokens })
    },
  })
  const revoke = useMutation({
    mutationFn: (token: MetricsToken) => portalApi.revokeMetricsToken(token.id),
    onSuccess: (_v, token) => {
      void client.invalidateQueries({ queryKey: QK.metricsTokens })
      notify(i18nT('kiroCrewServer.monitoring.token_revoked', { name: token.name }))
    },
  })
  const close = () => { setAdding(false); setName(''); setSecret(null); create.reset() }
  const askRevoke = async (token: MetricsToken) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.monitoring.revoke_title', { name: token.name }),
      body: i18nT('kiroCrewServer.monitoring.revoke_body'),
      confirmLabel: i18nT('kiroCrewServer.monitoring.revoke'),
    })
    if (ok) revoke.mutate(token)
  }
  const live = (tokens.data ?? []).filter(t => !t.revoked_at)
  const scrape = `${window.location.origin}/metrics`

  return (
    <>
      <PanelSectionHeader
        label={i18nT('kiroCrewServer.monitoring.tokens')}
        count={tokens.data ? fmtNumber(live.length) : undefined}
        className="mb-2 mt-6"
        trailing={<Btn onClick={() => setAdding(true)} data-testid="add-metrics-token"><Plus className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.monitoring.add_token')}</Btn>}
      />
      <ErrorNotice message={revoke.isError ? errorText(revoke.error, i18nT('kiroCrewServer.monitoring.revoke_failed')) : null} className="mb-2" noHandoffReason="the portal runs no agent" />
      {tokens.isPending ? <CardSkeletons count={1} /> : tokens.isError ? (
        <ErrorNotice message={errorText(tokens.error, i18nT('kiroCrewServer.monitoring.tokens_failed'))} noHandoffReason="the portal runs no agent" />
      ) : live.length === 0 ? (
        <p className="m-0 rounded-lg border border-dashed border-border px-4 py-3 text-[13px] text-muted">{i18nT('kiroCrewServer.monitoring.no_tokens')}</p>
      ) : (
        <div className={`${BOX} [&>*]:px-4 [&>*]:py-3 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border`}>
          {live.map(t => (
            <div key={t.id} className="flex items-center gap-3" data-testid="metrics-token">
              <KeyRound size={14} className="text-accent" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <div className="truncate text-[13px] text-text-strong">{t.name}</div>
                <div className="truncate text-[12px] text-muted" title={when(t.last_used_at)}>
                  {t.last_used_at ? i18nT('kiroCrewServer.monitoring.scraped', { when: ago(t.last_used_at) }) : i18nT('kiroCrewServer.monitoring.never_scraped')}
                </div>
              </div>
              <IconButton aria-label={i18nT('kiroCrewServer.monitoring.revoke_named', { name: t.name })} onClick={() => { void askRevoke(t) }} className="mc-touch-hit">
                <Trash2 size={14} />
              </IconButton>
            </div>
          ))}
        </div>
      )}
      <Modal
        deferInitialFocus
        open={adding}
        onClose={close}
        title={i18nT('kiroCrewServer.monitoring.add_token')}
        maxWidth={600}
        guardAccidentalDismiss={secret === null && name.trim() !== ''}
        footer={secret
          ? <Btn primary onClick={close}>{i18nT('kiroCrewServer.common.done')}</Btn>
          : (
            <>
              <Btn onClick={close}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
              <Btn primary busy={create.isPending} disabled={!name.trim()} onClick={() => create.mutate()} data-testid="create-metrics-token">{i18nT('kiroCrewServer.monitoring.create_token')}</Btn>
            </>
          )}
      >
        {secret ? (
          <div className="flex flex-col gap-3" data-testid="metrics-token-created">
            <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={i18nT('kiroCrewServer.monitoring.scrape_url')}>
              <CopyCommand><code>{scrape}</code></CopyCommand>
            </SettingsField>
            <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={i18nT('kiroCrewServer.monitoring.bearer')}>
              <CopyCommand><code>{secret}</code></CopyCommand>
            </SettingsField>
            <StatusNotice message={i18nT('kiroCrewServer.monitoring.secret_once')} />
          </div>
        ) : (
          <form className="flex flex-col gap-3" onSubmit={e => { e.preventDefault(); if (name.trim()) create.mutate() }}>
            {/* No hand-off: the dialog holds the name being typed. */}
            <ErrorNotice message={create.isError ? errorText(create.error, i18nT('kiroCrewServer.monitoring.create_failed')) : null} noHandoffReason="unsaved token name" />
            <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={i18nT('kiroCrewServer.monitoring.token_name')} controlId="pcs-metrics-token-name">
              <Input id="pcs-metrics-token-name" value={name} onChange={e => setName(e.target.value)} placeholder={i18nT('kiroCrewServer.monitoring.token_placeholder')} maxLength={80} autoFocus />
            </SettingsField>
          </form>
        )}
      </Modal>
      {confirmDialog}
    </>
  )
}

export function MonitoringPage() {
  const metrics = useQuery({ queryKey: QK.metrics, queryFn: portalApi.metrics, refetchInterval: 10_000 })
  const data = metrics.data
  const waiting = data?.pools.reduce((n, p) => n + p.waiting, 0) ?? 0
  const oldest = data?.pools.reduce((n, p) => Math.max(n, p.oldest_wait_seconds), 0) ?? 0
  const p95s = (data?.pools ?? []).map(p => p.wait_p95_seconds).filter((v): v is number => v !== null)
  const totals = data ? counterTotals(data.counters) : []

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="monitoring-page">
      <PortalPageHeader art={ART.monitoring} title={i18nT('kiroCrewServer.monitoring.title')} subtitle={i18nT('kiroCrewServer.monitoring.subtitle')} />
      <div className="px-4 md:px-6">
        {metrics.isPending ? <CardSkeletons count={2} /> : metrics.isError ? (
          <ErrorNotice message={errorText(metrics.error, i18nT('kiroCrewServer.monitoring.load_failed'))} noHandoffReason="the portal runs no agent" />
        ) : data && (
          <>
            <StatRow
              stats={[
                { label: i18nT('kiroCrewServer.monitoring.stat_waiting'), value: waiting, tone: waiting ? 'warn' : 'ok' },
                { label: i18nT('kiroCrewServer.monitoring.oldest_wait'), value: waiting ? seconds(oldest) : '—', tone: oldest >= 300 ? 'danger' : undefined },
                { label: i18nT('kiroCrewServer.monitoring.stat_p95'), value: p95s.length ? seconds(Math.max(...p95s)) : '—' },
                { label: i18nT('kiroCrewServer.monitoring.stat_snapshots'), value: spacedBytes(data.snapshot_stored_bytes) },
              ]}
            />
            <PanelSectionHeader label={i18nT('kiroCrewServer.monitoring.pools')} count={fmtNumber(data.pools.length)} className="mb-2" />
            {data.pools.length === 0 ? (
              <PortalEmpty art={ART.monitoring} title={i18nT('kiroCrewServer.monitoring.empty_title')} body={i18nT('kiroCrewServer.monitoring.empty_body')} />
            ) : <PoolTable data={data} />}
            <PanelSectionHeader label={i18nT('kiroCrewServer.monitoring.counters')} className="mb-2 mt-6" />
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3" data-testid="metrics-counters">
              {totals.map(c => (
                <div key={c.name} className="rounded-lg border border-border bg-card px-3 py-2.5" title={c.name}>
                  <div className="truncate text-[12px] text-muted">{c.label}</div>
                  <div className={`text-[17px] font-semibold tabular-nums ${c.value && c.name !== 'pcs_runner_token_rotations_total' ? 'text-warn-text' : 'text-text-strong'}`}>{fmtNumber(c.value)}</div>
                </div>
              ))}
            </div>
          </>
        )}
        <ScrapeTokens />
      </div>
    </div>
  )
}
