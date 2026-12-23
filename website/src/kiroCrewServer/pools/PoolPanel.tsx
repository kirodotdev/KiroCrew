/**
 * One runner pool on the Runners page: what it has online, what waits, how far
 * its autoscaler wants it to grow, its runners (drain or take back, open one)
 * and the tokens that enroll runners or let an autoscaler read its demand.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { Boxes, KeyRound, Pause, Pencil, Play, Plus, Trash2 } from 'lucide-react'
import { Link } from 'react-router-dom'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn, IconButton, PanelSectionHeader } from '../../components/ui'
import { Badge } from '../Badge'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { CardSkeletons } from '../art'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { runnerPath } from '../routes'
import { ago, when } from '../time'
import { CloudSandboxes } from './CloudSandboxes'
import { PoolCleanup } from './PoolCleanup'
import { factsLabel, seconds } from './poolModel'
import type { Pool, PoolRunner, PoolToken } from '../types'

const TAP = 'mc-touch-hit'
const LIST = 'overflow-hidden rounded-lg border border-border [&>*]:px-3 [&>*]:py-2.5 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border'

function scaleLabel(pool: Pool): string {
  const scale = pool.settings?.autoscale
  if (!scale || !scale.max) return i18nT('kiroCrewServer.pools.fixed')
  return i18nT('kiroCrewServer.pools.autoscaled', { min: fmtNumber(scale.min), max: fmtNumber(scale.max) })
}

function RunnerLine({ runner, busy, onDrain }: { runner: PoolRunner; busy: boolean; onDrain: () => void }) {
  const kind = factsLabel(runner.facts)
  return (
    <div className="flex items-center gap-3" data-testid="pool-runner">
      <span
        role="status"
        aria-label={runner.online ? i18nT('kiroCrewServer.runners.online') : i18nT('kiroCrewServer.runners.offline')}
        className={`h-2 w-2 shrink-0 rounded-full ${runner.online ? (runner.draining ? 'bg-warn' : 'bg-ok') : 'bg-muted'}`}
      />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <Link to={runnerPath(runner.id)} className="truncate text-[13px] font-medium text-text-strong hover:underline" data-testid="pool-runner-link">{runner.name}</Link>
          {runner.draining && <Badge variant="warn">{i18nT('kiroCrewServer.pools.draining')}</Badge>}
          {runner.ephemeral && <Badge variant="muted">{i18nT('kiroCrewServer.pools.ephemeral')}</Badge>}
          {runner.retiring && <Badge variant="muted">{i18nT('kiroCrewServer.pools.retiring')}</Badge>}
        </div>
        <div className="truncate text-[12px] text-muted" title={when(runner.last_seen_at)}>
          {[kind, i18nT('kiroCrewServer.runners.load', { used: fmtNumber(runner.load), capacity: fmtNumber(runner.capacity) }),
            runner.last_seen_at ? i18nT('kiroCrewServer.runners.seen', { when: ago(runner.last_seen_at) }) : i18nT('kiroCrewServer.runners.never_seen'),
          ].filter(Boolean).join(' · ')}
        </div>
      </div>
      <Btn
        aria-label={runner.draining ? i18nT('kiroCrewServer.pools.undrain_named', { name: runner.name }) : i18nT('kiroCrewServer.pools.drain_named', { name: runner.name })}
        onClick={onDrain}
        busy={busy}
        className={`${TAP} whitespace-nowrap`}
        data-testid="pool-runner-drain"
      >
        {runner.draining ? <Play className="lucide-inline" aria-hidden="true" /> : <Pause className="lucide-inline" aria-hidden="true" />}
        {runner.draining ? i18nT('kiroCrewServer.pools.undrain') : i18nT('kiroCrewServer.pools.drain')}
      </Btn>
    </div>
  )
}

function TokenLine({ token, onRevoke }: { token: PoolToken; onRevoke: () => void }) {
  return (
    <div className="flex items-center gap-3" data-testid="pool-token">
      <KeyRound size={14} className={token.live ? 'text-accent' : 'text-muted'} aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <span className="truncate text-[13px] text-text-strong">{token.name || token.id}</span>
          <Badge variant="muted">{token.kind === 'enroll' ? i18nT('kiroCrewServer.pools.kind_enroll') : i18nT('kiroCrewServer.pools.kind_scale')}</Badge>
          {!token.live && <Badge variant="muted">{token.revoked_at ? i18nT('kiroCrewServer.pools.revoked') : i18nT('kiroCrewServer.pools.expired')}</Badge>}
        </div>
        <div className="truncate text-[12px] text-muted">
          {[
            i18nT('kiroCrewServer.pools.uses', { n: fmtNumber(token.uses) }),
            token.last_used_at ? i18nT('kiroCrewServer.pools.used', { when: ago(token.last_used_at) }) : '',
            token.live ? i18nT('kiroCrewServer.pools.expires', { when: when(token.expires_at) }) : '',
          ].filter(Boolean).join(' · ')}
        </div>
      </div>
      {token.live && (
        <IconButton aria-label={i18nT('kiroCrewServer.pools.revoke_named', { name: token.name || token.id })} onClick={onRevoke} className={TAP} data-testid="pool-token-revoke">
          <Trash2 size={14} />
        </IconButton>
      )}
    </div>
  )
}

export function PoolPanel({ pool, index, onEdit, onAddRunners, onDelete }: {
  pool: Pool; index: number; onEdit: () => void; onAddRunners: () => void; onDelete: () => void
}) {
  const client = useQueryClient()
  const tokens = useQuery({ queryKey: QK.poolTokens(pool.id), queryFn: () => portalApi.listPoolTokens(pool.id) })
  const { confirm, confirmDialog } = useConfirm()
  const drain = useMutation({
    mutationFn: (runner: PoolRunner) => portalApi.drainRunner(runner.id, !runner.draining),
    onSuccess: (_v, runner) => {
      void client.invalidateQueries({ queryKey: QK.pools })
      void client.invalidateQueries({ queryKey: QK.runners })
      notify(!runner.draining ? i18nT('kiroCrewServer.pools.drained', { name: runner.name }) : i18nT('kiroCrewServer.pools.undrained', { name: runner.name }))
    },
  })
  const revoke = useMutation({
    mutationFn: (token: PoolToken) => portalApi.revokePoolToken(pool.id, token.id),
    onSuccess: (_v, token) => {
      void client.invalidateQueries({ queryKey: QK.poolTokens(pool.id) })
      notify(i18nT('kiroCrewServer.pools.token_revoked', { name: token.name || token.id }))
    },
  })
  const askRevoke = async (token: PoolToken) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.pools.revoke_title', { name: token.name || token.id }),
      body: token.kind === 'enroll' ? i18nT('kiroCrewServer.pools.revoke_enroll_body') : i18nT('kiroCrewServer.pools.revoke_scale_body'),
      confirmLabel: i18nT('kiroCrewServer.pools.revoke'),
    })
    if (ok) revoke.mutate(token)
  }
  const runners = pool.runners ?? []
  const sandboxed = !!pool.cloud_provider
  const desired = pool.demand?.desired_runners
  const failed = drain.isError ? errorText(drain.error, i18nT('kiroCrewServer.pools.drain_failed'))
    : revoke.isError ? errorText(revoke.error, i18nT('kiroCrewServer.pools.revoke_failed')) : null

  return (
    <motion.section
      layout="position"
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: index * 0.05 }}
      aria-label={pool.name}
      data-testid="pool-panel"
      className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4"
    >
      <div className="flex flex-wrap items-start gap-3 sm:items-center">
        <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent-subtle text-accent"><Boxes size={16} aria-hidden="true" /></span>
        <div className="min-w-0 flex-1 basis-[14rem]">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <h3 className="truncate text-[14px] font-semibold text-text-strong">{pool.name}</h3>
            <Badge variant="aim">{scaleLabel(pool)}</Badge>
            {pool.desktop && pool.settings && !pool.settings.everyone && <Badge variant="muted">{i18nT('kiroCrewServer.pools.restricted')}</Badge>}
            {(pool.settings?.labels ?? []).map(l => <Badge key={l} variant="muted" data-testid="pool-label">{l}</Badge>)}
          </div>
          <div className="text-[12px] text-muted">
            {i18nT('kiroCrewServer.pools.summary', {
              online: fmtNumber(pool.runners_online),
              free: fmtNumber(pool.free),
              capacity: fmtNumber(pool.capacity),
            })}
          </div>
        </div>
        <div className="ml-auto flex shrink-0 items-center gap-1.5 [&_button]:whitespace-nowrap">
          {/* Members' desktops join the desktops' pool by connecting; the server refuses it a token and its removal. A sandbox service starts its pool's runners itself. */}
          {!pool.desktop && !sandboxed && <Btn onClick={onAddRunners} className={TAP} data-testid="pool-add-runners"><Plus className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.pools.add_runners')}</Btn>}
          <IconButton aria-label={i18nT('kiroCrewServer.pools.edit_named', { name: pool.name })} onClick={onEdit} className={TAP} data-testid="pool-edit"><Pencil size={14} /></IconButton>
          {!pool.desktop && <IconButton aria-label={i18nT('kiroCrewServer.pools.delete_named', { name: pool.name })} onClick={onDelete} className={TAP} data-testid="pool-delete"><Trash2 size={14} /></IconButton>}
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3 border-t border-border pt-3 sm:grid-cols-4">
        {[
          [i18nT('kiroCrewServer.pools.waiting'), fmtNumber(pool.waiting)],
          [i18nT('kiroCrewServer.pools.held'), fmtNumber(pool.held)],
          [i18nT('kiroCrewServer.machines.typical_wait'), seconds(pool.typical_wait_seconds)],
          [i18nT('kiroCrewServer.pools.desired'), desired === undefined ? '—' : fmtNumber(desired)],
        ].map(([label, value]) => (
          <div key={label} className="min-w-0">
            <div className="text-[11px] uppercase tracking-wide text-muted">{label}</div>
            <div className="text-[15px] font-semibold tabular-nums text-text-strong">{value}</div>
          </div>
        ))}
      </div>
      <ErrorNotice message={failed} noHandoffReason="the portal runs no agent" />
      {sandboxed && <CloudSandboxes pool={pool} onEdit={onEdit} />}
      <PanelSectionHeader label={i18nT('kiroCrewServer.pools.runners')} count={fmtNumber(runners.length)} />
      {runners.length === 0 ? (
        <p className="m-0 text-[12px] text-muted">{sandboxed ? i18nT('kiroCrewServer.pools.no_sandboxes') : i18nT('kiroCrewServer.pools.no_runners')}</p>
      ) : (
        <div className={LIST}>
          {runners.map(r => <RunnerLine key={r.id} runner={r} busy={drain.isPending && drain.variables?.id === r.id} onDrain={() => drain.mutate(r)} />)}
        </div>
      )}
      {!pool.desktop && pool.settings && <PoolCleanup pool={pool} />}
      {/* A sandbox gets its own token from the server, so an empty list here says nothing. */}
      {(!sandboxed || (tokens.data?.length ?? 0) > 0 || tokens.isError) && (
        <>
          <PanelSectionHeader label={i18nT('kiroCrewServer.pools.tokens')} count={tokens.data ? fmtNumber(tokens.data.length) : undefined} />
          {tokens.isPending ? <CardSkeletons count={1} /> : tokens.isError ? (
            <ErrorNotice message={errorText(tokens.error, i18nT('kiroCrewServer.pools.tokens_failed'))} noHandoffReason="the portal runs no agent" />
          ) : tokens.data.length === 0 ? (
            <p className="m-0 text-[12px] text-muted">{i18nT('kiroCrewServer.pools.no_tokens')}</p>
          ) : (
            <div className={LIST}>
              {tokens.data.map(t => <TokenLine key={t.id} token={t} onRevoke={() => { void askRevoke(t) }} />)}
            </div>
          )}
        </>
      )}
      {confirmDialog}
    </motion.section>
  )
}
