/**
 * Add or edit a runner pool, whole, in one dialog: its name, where its runners
 * come from (machines of one's own, an E2B-compatible service or an autoscaler), that choice's
 * settings, its limits, and the rest under *More settings*. A new pool then shows
 * its next step in the same dialog: the command that enrolls a machine, the
 * autoscaler's address, or whether the sandbox service answered.
 */
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Cloud, Scaling, Server } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import { RadioChipGroup, radioChip } from '../../components/RadioChipGroup'
import StatusNotice from '../../components/StatusNotice'
import { SettingsField, SettingsToggle } from '../../components/settings'
import { Btn, Input } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { CardSkeletons } from '../art'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import type { NewPoolToken, Pool } from '../types'
import { CloudFields, CloudMoreFields, NumberField } from './CloudFields'
import { LabelEditor } from './LabelEditor'
import { PoolConnection } from './PoolConnection'
import { TokenResult } from './PoolDialogs'
import {
  POOL_SOURCES, cloudChangeOf, offers, poolFormOf, ready, settingsOf, sourceHint, sourceLabel,
  type CloudForm, type PoolForm, type PoolSource,
} from './poolForm'

const SOURCE_ICON: Record<PoolSource, typeof Server> = { own: Server, e2b: Cloud, scaler: Scaling }

function SourcePicker({ value, onChange }: { value: PoolSource; onChange: (source: PoolSource) => void }) {
  return (
    <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.source')}>
      <RadioChipGroup ariaLabel={i18nT('kiroCrewServer.pools.source')} className="grid grid-cols-1 gap-2 sm:grid-cols-3" data-testid="pool-source">
        {POOL_SOURCES.map(source => {
          const Icon = SOURCE_ICON[source]
          const on = source === value
          return (
            <Btn
              key={source}
              type="button"
              {...radioChip(on)}
              aria-label={sourceLabel(source)}
              aria-describedby={`pcs-pool-source-${source}`}
              onClick={() => onChange(source)}
              className={`!flex !h-auto !items-start !justify-start gap-2.5 !whitespace-normal !px-3 !py-2.5 text-left ${on ? '!border-accent !bg-accent-subtle' : ''}`}
              data-testid={`pool-source-${source}`}
            >
              <Icon size={16} className={`mt-0.5 shrink-0 ${on ? 'text-accent' : 'text-muted'}`} aria-hidden="true" />
              <span className="min-w-0">
                <span className="block text-[13px] font-semibold text-text-strong">{sourceLabel(source)}</span>
                <span id={`pcs-pool-source-${source}`} className="block text-[12px] font-normal text-muted">{sourceHint(source)}</span>
              </span>
            </Btn>
          )
        })}
      </RadioChipGroup>
    </SettingsField>
  )
}

/** A pool just made, and what its admin does next. */
interface Made {
  pool: Pool
  source: PoolSource
  offered: boolean
  /** What did not work once the pool was there; none of it undoes the pool. */
  problem: string | null
  tokens: NewPoolToken[]
}

export function PoolDialog({ open, pool, onClose, onSaved, suggestions = [] }: {
  open: boolean
  /** The pool to edit, or null to make one. */
  pool: Pool | null
  onClose: () => void
  onSaved: (pool: Pool) => void
  /** Labels in use elsewhere, for the label picker. */
  suggestions?: string[]
}) {
  const client = useQueryClient()
  // The static and the desktops' pools take the runners they have, never a source.
  const fixed = !!pool && (!!pool.static || !!pool.desktop)
  const answer = useQuery({
    queryKey: QK.poolCloud(pool?.id ?? ''),
    queryFn: () => portalApi.getPoolCloud(pool!.id),
    enabled: open && !!pool && !fixed,
  })
  const cloud = pool && !fixed ? answer.data?.cloud ?? null : null
  const loaded = !pool || fixed || answer.isSuccess
  const [form, setForm] = useState<PoolForm>(() => poolFormOf(pool, cloud))
  const [made, setMade] = useState<Made | null>(null)
  // What a save already wrote, so trying again after a failure goes on from there.
  const wrote = useRef<{ pool: Pool | null; cloud: boolean; group: boolean; whole: boolean }>({ pool: null, cloud: false, group: false, whole: false })
  // Filled once per opening: a later refetch never overwrites what is being typed.
  const filled = useRef(false)
  useEffect(() => {
    if (!open) { filled.current = false; return }
    if (filled.current || !loaded) return
    filled.current = true
    wrote.current = { pool: null, cloud: !!cloud, group: false, whole: false }
    setMade(null)
    setForm(poolFormOf(pool, cloud))
  }, [open, pool, cloud, loaded])

  const set = <K extends keyof PoolForm>(key: K) => (value: PoolForm[K]) => setForm(f => ({ ...f, [key]: value }))
  const setCloud = <K extends keyof CloudForm>(key: K) => (value: CloudForm[K]) => setForm(f => ({ ...f, cloud: { ...f.cloud, [key]: value } }))
  const refresh = (id: string) => {
    void client.invalidateQueries({ queryKey: QK.pools })
    void client.invalidateQueries({ queryKey: QK.computeGroups })
    void client.invalidateQueries({ queryKey: QK.poolCloud(id) })
    void client.invalidateQueries({ queryKey: QK.poolTokens(id) })
  }

  const save = useMutation({
    mutationFn: async (): Promise<Made> => {
      const name = form.name.trim()
      const sandboxed = form.source === 'e2b'
      const existing = pool ?? wrote.current.pool
      const saved = existing
        ? await portalApi.updatePool(existing.id, { name, settings: settingsOf(form, existing.settings) })
        : await portalApi.createPool(name, settingsOf(form, undefined))
      if (!pool) wrote.current.pool = saved
      if (sandboxed) {
        client.setQueryData(QK.poolCloud(saved.id), await portalApi.setPoolCloud(saved.id, cloudChangeOf(form.cloud, cloud?.enabled ?? true)))
        wrote.current.cloud = true
      } else if (wrote.current.cloud) {
        await portalApi.deletePoolCloud(saved.id)
        wrote.current.cloud = false
      }
      const result: Made = { pool: saved, source: form.source, offered: wrote.current.group, problem: null, tokens: [] }
      if (pool) return result
      // The pool stands from here on: what fails below is said, not undone.
      wrote.current.whole = true
      try {
        if (offers(form) && !wrote.current.group) {
          await portalApi.createComputeGroup({ name, all_pools: false, pools: [saved.id], split: false, everyone: true, members: [] })
          wrote.current.group = true
          result.offered = true
        }
      } catch (err) {
        result.problem = errorText(err, i18nT('kiroCrewServer.pools.offer_failed'))
      }
      try {
        if (!sandboxed) result.tokens.push(await portalApi.createPoolToken(saved.id, { kind: 'enroll' }))
        if (form.source === 'scaler') result.tokens.push(await portalApi.createPoolToken(saved.id, { kind: 'scale' }))
      } catch (err) {
        result.problem = errorText(err, i18nT('kiroCrewServer.pools.token_failed'))
      }
      return result
    },
    onSuccess: result => {
      refresh(result.pool.id)
      if (pool) onSaved(result.pool)
      else setMade(result)
    },
  })
  // A pool whose sandbox service was refused is only half of what was asked for.
  const discard = useMutation({
    mutationFn: (id: string) => portalApi.deletePool(id),
    onSettled: (_v, _e, id) => refresh(id),
  })
  const close = () => {
    const half = wrote.current.pool
    if (half && !wrote.current.whole) discard.mutate(half.id)
    save.reset()
    if (half && wrote.current.whole) onSaved(half)
    else onClose()
  }
  const sandboxed = !fixed && form.source === 'e2b'
  const keySaved = !!cloud?.key_set || (wrote.current.cloud && !!made)
  const can = loaded && (fixed ? form.name.trim() !== '' : ready(form, keySaved))
  const submit = (e?: FormEvent) => { e?.preventDefault(); if (can && !save.isPending) save.mutate() }
  const title = made ? made.pool.name : pool ? i18nT('kiroCrewServer.pools.edit_title', { name: pool.name }) : i18nT('kiroCrewServer.pools.add')

  return (
    <Modal
      deferInitialFocus
      open={open}
      onClose={close}
      title={title}
      maxWidth={640}
      dismissDisabled={save.isPending}
      guardAccidentalDismiss={!pool && form.name.trim() !== ''}
      footer={made ? (
        <>
          {made.source === 'e2b' && <Btn onClick={() => { save.reset(); setMade(null) }} data-testid="pool-back">{i18nT('kiroCrewServer.pools.change_settings')}</Btn>}
          <Btn primary onClick={close} data-testid="pool-done">{i18nT('kiroCrewServer.common.done')}</Btn>
        </>
      ) : (
        <>
          <Btn onClick={close} disabled={save.isPending}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
          <Btn primary busy={save.isPending} disabled={save.isPending || !can} onClick={() => submit()} data-testid="pool-save">
            {pool ? i18nT('kiroCrewServer.pools.save') : i18nT('kiroCrewServer.pools.create')}
          </Btn>
        </>
      )}
    >
      {made ? (
        <div className="flex flex-col gap-3" data-testid="pool-made">
          <ErrorNotice message={made.problem} noHandoffReason="the portal runs no agent" />
          {made.source === 'e2b'
            ? <PoolConnection poolId={made.pool.id} name={made.pool.name} offered={made.offered} />
            : made.tokens.map(t => <TokenResult key={t.token.id} created={t} />)}
        </div>
      ) : !loaded ? (
        answer.isError
          ? <ErrorNotice message={errorText(answer.error, i18nT('kiroCrewServer.pools.cloud.load_failed'))} noHandoffReason="the portal runs no agent" />
          : <CardSkeletons count={2} />
      ) : (
        <form className="flex flex-col gap-3" onSubmit={submit} data-testid="pool-dialog">
          {/* No hand-off: the dialog holds the pool being filled in. */}
          <ErrorNotice message={save.isError ? errorText(save.error, i18nT('kiroCrewServer.pools.save_failed')) : null} noHandoffReason="unsaved pool form" />
          <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.pools.name')} controlId="pcs-pool-name">
            <Input id="pcs-pool-name" value={form.name} onChange={e => set('name')(e.target.value)} maxLength={64} autoFocus={!pool} />
          </SettingsField>
          {!fixed && <SourcePicker value={form.source} onChange={set('source')} />}
          {!sandboxed && !!cloud && <StatusNotice message={i18nT('kiroCrewServer.pools.source_change_warning')} testId="pool-source-warning" />}
          {sandboxed && <CloudFields form={form.cloud} set={setCloud} keyHint={cloud?.key_set ? cloud.key_hint ?? '' : null} />}
          {/* Other pools are shared through compute groups; members' own desktops keep this rule. */}
          {pool?.desktop && (
            <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
              label={i18nT('kiroCrewServer.pools.everyone')}
              description={form.everyone ? undefined : i18nT('kiroCrewServer.pools.everyone_off')}
              checked={form.everyone}
              onChange={set('everyone')}
              anchor={false}
            />
          )}
          {!fixed && form.source !== 'own' && (
            <div className="grid grid-cols-1 items-end gap-3 sm:grid-cols-3" data-testid="pool-limits">
              <NumberField id="pcs-pool-max" min={1} label={sandboxed ? i18nT('kiroCrewServer.pools.max_sandboxes') : i18nT('kiroCrewServer.pools.scale_max')} value={form.scaleMax} onChange={set('scaleMax')} />
              {sandboxed
                ? <NumberField id="pcs-cloud-life" min={5} label={i18nT('kiroCrewServer.pools.cloud.lifetime')} value={form.cloud.lifetime} onChange={setCloud('lifetime')} />
                : <NumberField id="pcs-pool-min" label={i18nT('kiroCrewServer.pools.scale_min')} value={form.scaleMin} onChange={set('scaleMin')} />}
              <NumberField id="pcs-pool-spare" label={i18nT('kiroCrewServer.pools.spare')} hint={i18nT('kiroCrewServer.pools.spare_hint')} value={form.spare} onChange={set('spare')} />
            </div>
          )}
          {!pool && (
            <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
              label={i18nT('kiroCrewServer.pools.offer')}
              hint={i18nT('kiroCrewServer.pools.offer_hint')}
              checked={offers(form)}
              onChange={set('offer')}
              anchor={false}
            />
          )}
          <details className="rounded-lg border border-border px-3 py-2.5" data-testid="pool-more">
            <summary className="cursor-pointer text-[13px] font-semibold text-text">{i18nT('kiroCrewServer.pools.more')}</summary>
            <div className="mt-2 flex flex-col gap-3">
              <div className="grid grid-cols-1 items-end gap-3 sm:grid-cols-3">
                <NumberField id="pcs-pool-hold" label={i18nT('kiroCrewServer.pools.hold_minutes')} hint={i18nT('kiroCrewServer.pools.hold_minutes_hint')} value={form.holdMinutes} onChange={set('holdMinutes')} />
                <NumberField id="pcs-pool-hold-max" label={i18nT('kiroCrewServer.pools.hold_max')} value={form.holdMax} onChange={set('holdMax')} />
                <NumberField id="pcs-pool-holds" label={i18nT('kiroCrewServer.pools.holds_per_person')} value={form.holdsPerPerson} onChange={set('holdsPerPerson')} />
              </div>
              {sandboxed && <NumberField id="pcs-pool-min" label={i18nT('kiroCrewServer.pools.scale_min')} value={form.scaleMin} onChange={set('scaleMin')} />}
              {sandboxed && <CloudMoreFields form={form.cloud} set={setCloud} />}
              <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.labels.own')} hint={i18nT('kiroCrewServer.labels.pool_field_hint')} controlId="pcs-pool-labels">
                <LabelEditor id="pcs-pool-labels" value={form.labels} onChange={set('labels')} suggestions={suggestions} />
              </SettingsField>
            </div>
          </details>
        </form>
      )}
    </Modal>
  )
}
