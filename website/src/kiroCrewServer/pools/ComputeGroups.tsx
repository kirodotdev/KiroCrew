/**
 * Shared compute, on the Runners page: the compute groups people pick from.
 * A group names pools (or every pool, so a new one joins it), says who may use
 * it, and whether it is offered split by OS and architecture. Each card shows
 * the choices members see now. Adding or editing a group opens its form in
 * place of the card, not in a dialog.
 */
import { useEffect, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion } from 'framer-motion'
import { Layers, Pencil, Plus, Trash2, Users, X } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsField, SettingsInput, SettingsToggle } from '../../components/settings'
import { Btn, Checkbox, IconButton, Input } from '../../components/ui'
import { Badge } from '../Badge'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { CardSkeletons } from '../art'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import type { ComputeGroup, ComputeGroupChange, Pool } from '../types'

const TAP = 'mc-touch-hit'

type Grantee = { type: 'member' | 'group'; id: string; label: string }

interface GroupForm {
  name: string
  allPools: boolean
  pools: string[]
  split: boolean
  everyone: boolean
  members: Grantee[]
  /** Minutes, as typed; empty leaves it to each pool. */
  idle: string
}

/** The most a group may let a lease idle, as the server's MAX_IDLE_MINUTES. */
const MAX_IDLE_MINUTES = 10080

function formOf(group: ComputeGroup | null): GroupForm {
  return {
    name: group?.name ?? '',
    allPools: group?.all_pools ?? true,
    pools: group && !group.all_pools ? group.pools.map(p => p.id) : [],
    split: group?.split ?? true,
    everyone: group?.everyone ?? true,
    members: group ? group.members.map(m => ({ ...m })) : [],
    idle: group?.max_idle_minutes ? String(group.max_idle_minutes) : '',
  }
}

function changeOf(form: GroupForm, order: string[]): ComputeGroupChange & { name: string } {
  return {
    name: form.name.trim(),
    all_pools: form.allPools,
    // The order a lease tries them: the order the pools list shows.
    pools: form.allPools ? [] : order.filter(id => form.pools.includes(id)),
    split: form.split,
    everyone: form.everyone,
    members: form.everyone ? [] : form.members.map(({ type, id }) => ({ type, id })),
    max_idle_minutes: idleOf(form.idle),
  }
}

function idleOf(typed: string): number {
  const n = Number.parseInt(typed, 10)
  return Number.isFinite(n) && n > 0 ? Math.min(n, MAX_IDLE_MINUTES) : 0
}

/** Search people and groups to add, and the ones added as chips to take away. */
function PeoplePicker({ value, onChange }: { value: Grantee[]; onChange: (next: Grantee[]) => void }) {
  const [q, setQ] = useState('')
  const query = q.trim()
  const found = useQuery({
    queryKey: ['pcs', 'directory', query],
    queryFn: ({ signal }) => portalApi.directory(query, signal),
    enabled: query.length > 0,
    staleTime: 30_000,
  })
  const taken = new Set(value.map(v => `${v.type}:${v.id}`))
  const options: Grantee[] = [
    ...(found.data?.members ?? []).map(m => ({ type: 'member' as const, id: m.id, label: m.name || m.email })),
    ...(found.data?.groups ?? []).map(g => ({ type: 'group' as const, id: g, label: g.split(':').slice(1).join(':') || g })),
  ].filter(o => !taken.has(`${o.type}:${o.id}`))
  const add = (g: Grantee) => { onChange([...value, g]); setQ('') }
  return (
    <div className="flex flex-col gap-2" data-testid="group-people">
      {value.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {value.map(v => (
            <span key={`${v.type}:${v.id}`} className="inline-flex items-center gap-1 rounded-full border border-border bg-bg-elevated py-0.5 pl-2.5 pr-1 text-[12px] text-text" data-testid="group-person">
              {v.type === 'group' && <Users className="lucide-inline text-muted" aria-hidden="true" />}
              {v.label}
              <IconButton aria-label={i18nT('kiroCrewServer.groups.remove_named', { name: v.label })} onClick={() => onChange(value.filter(x => x !== v))} className={TAP}>
                <X size={12} />
              </IconButton>
            </span>
          ))}
        </div>
      )}
      <Input
        value={q}
        onChange={e => setQ(e.target.value)}
        placeholder={i18nT('kiroCrewServer.groups.people_search')}
        aria-label={i18nT('kiroCrewServer.groups.people_search')}
        data-testid="group-people-search"
      />
      {query && found.isSuccess && (
        options.length === 0 ? (
          <p className="m-0 text-[12px] text-muted">{i18nT('kiroCrewServer.groups.no_matches')}</p>
        ) : (
          <div className="overflow-hidden rounded-lg border border-border">
            {options.slice(0, 8).map(o => (
              <Btn
                key={`${o.type}:${o.id}`}
                type="button"
                onClick={() => add(o)}
                className="!flex w-full !justify-start !rounded-none !border-0 !border-t !border-border text-left first:!border-t-0"
                data-testid="group-people-option"
              >
                {o.type === 'group' ? <Users className="lucide-inline text-muted" aria-hidden="true" /> : <Plus className="lucide-inline text-muted" aria-hidden="true" />}
                {o.label}
              </Btn>
            ))}
          </div>
        )
      )}
    </div>
  )
}

/** A group's form, in its card's place: create (`group` null) or edit. */
function GroupEditor({ group, pools, onDone }: { group: ComputeGroup | null; pools: Pool[]; onDone: () => void }) {
  const client = useQueryClient()
  const [form, setForm] = useState<GroupForm>(() => formOf(group))
  useEffect(() => { setForm(formOf(group)) }, [group])
  const set = <K extends keyof GroupForm>(key: K) => (value: GroupForm[K]) => setForm(f => ({ ...f, [key]: value }))
  const order = pools.map(p => p.id)
  const save = useMutation({
    mutationFn: () => {
      const change = changeOf(form, order)
      return group ? portalApi.updateComputeGroup(group.id, change) : portalApi.createComputeGroup(change)
    },
    onSuccess: saved => {
      void client.invalidateQueries({ queryKey: QK.computeGroups })
      notify(group ? i18nT('kiroCrewServer.groups.saved', { name: saved.name }) : i18nT('kiroCrewServer.groups.created', { name: saved.name }))
      onDone()
    },
  })
  const ready = form.name.trim() !== '' && (form.allPools || form.pools.length > 0)
  const submit = (e?: FormEvent) => { e?.preventDefault(); if (ready) save.mutate() }
  const prefix = group ? `pcs-group-${group.id}` : 'pcs-group-new'
  const togglePool = (id: string, on: boolean) => set('pools')(on ? [...form.pools, id] : form.pools.filter(p => p !== id))
  return (
    <form className="flex flex-col gap-3" onSubmit={submit} data-testid="group-editor">
      {/* No hand-off: the form holds the group being filled in. */}
      <ErrorNotice message={save.isError ? errorText(save.error, i18nT('kiroCrewServer.groups.save_failed')) : null} noHandoffReason="unsaved group form" />
      <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.groups.name')} controlId={`${prefix}-name`}>
        <Input id={`${prefix}-name`} value={form.name} onChange={e => set('name')(e.target.value)} maxLength={64} autoFocus={!group} data-testid="group-name" />
      </SettingsField>
      <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
        label={i18nT('kiroCrewServer.groups.all_pools')}
        hint={i18nT('kiroCrewServer.groups.all_pools_hint')}
        checked={form.allPools}
        onChange={set('allPools')}
        anchor={false}
      />
      <AnimatePresence initial={false}>
        {!form.allPools && (
          <motion.fieldset
            key="pools"
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: 'auto' }}
            exit={{ opacity: 0, height: 0 }}
            className="m-0 overflow-hidden border-0 p-0"
            data-testid="group-pools"
          >
            <legend className="mb-1.5 text-[13px] font-semibold text-text">{i18nT('kiroCrewServer.groups.pools')}</legend>
            <div className="overflow-hidden rounded-lg border border-border">
              {pools.map(p => (
                <label key={p.id} className="flex cursor-pointer items-center gap-2.5 border-t border-border px-3 py-2 text-[13px] text-text first:border-t-0 hover:bg-bg-hover">
                  <Checkbox checked={form.pools.includes(p.id)} onChange={e => togglePool(p.id, e.target.checked)} data-testid="group-pool" />
                  <span className="min-w-0 flex-1 truncate">{p.name}</span>
                  <span className="shrink-0 text-[12px] text-muted">{i18nT('kiroCrewServer.groups.runners_n', { n: fmtNumber(p.runners_online) })}</span>
                </label>
              ))}
            </div>
          </motion.fieldset>
        )}
      </AnimatePresence>
      <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
        label={i18nT('kiroCrewServer.groups.split')}
        hint={i18nT('kiroCrewServer.groups.split_hint')}
        checked={form.split}
        onChange={set('split')}
        anchor={false}
      />
      <SettingsInput /* no-config-key: a Kiro Crew Server record, not a gateway config path */
        label={i18nT('kiroCrewServer.groups.idle')}
        description={i18nT('kiroCrewServer.groups.idle_hint')}
        type="number"
        min={0}
        max={MAX_IDLE_MINUTES}
        value={form.idle}
        onChange={set('idle')}
      />
      <SettingsToggle /* no-config-key: a Kiro Crew Server record, not a gateway config path */
        label={i18nT('kiroCrewServer.groups.everyone')}
        checked={form.everyone}
        onChange={set('everyone')}
        anchor={false}
      />
      <AnimatePresence initial={false}>
        {!form.everyone && (
          <motion.div key="people" initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: 'auto' }} exit={{ opacity: 0, height: 0 }} className="overflow-hidden">
            <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.groups.people')}>
              <PeoplePicker value={form.members} onChange={set('members')} />
            </SettingsField>
          </motion.div>
        )}
      </AnimatePresence>
      <div className="flex justify-end gap-1.5">
        <Btn type="button" onClick={onDone}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
        <Btn type="submit" primary busy={save.isPending} disabled={save.isPending || !ready} data-testid="group-save">
          {group ? i18nT('kiroCrewServer.groups.save') : i18nT('kiroCrewServer.groups.create')}
        </Btn>
      </div>
    </form>
  )
}

function GroupSummary({ group, onEdit, onDelete }: { group: ComputeGroup; onEdit: () => void; onDelete: () => void }) {
  const who = group.everyone ? i18nT('kiroCrewServer.groups.everyone_badge') : group.members.map(m => m.label).join(', ') || i18nT('kiroCrewServer.groups.admins_only')
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-start gap-3 sm:items-center">
        <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent-subtle text-accent"><Layers size={16} aria-hidden="true" /></span>
        <div className="min-w-0 flex-1 basis-[14rem]">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <h3 className="truncate text-[14px] font-semibold text-text-strong">{group.name}</h3>
            <Badge variant={group.everyone ? 'aim' : 'muted'} data-testid="group-who">{who}</Badge>
            {group.split && <Badge variant="muted">{i18nT('kiroCrewServer.groups.split_badge')}</Badge>}
            {group.max_idle_minutes > 0 && <Badge variant="muted" data-testid="group-idle">{i18nT('kiroCrewServer.groups.idle_badge', { n: fmtNumber(group.max_idle_minutes) })}</Badge>}
          </div>
          <div className="truncate text-[12px] text-muted" data-testid="group-pools-line">
            {group.all_pools ? i18nT('kiroCrewServer.groups.all_pools') : group.pools.map(p => p.name).join(' · ')}
          </div>
        </div>
        <div className="ml-auto flex shrink-0 items-center gap-1.5">
          <IconButton aria-label={i18nT('kiroCrewServer.groups.edit_named', { name: group.name })} onClick={onEdit} className={TAP} data-testid="group-edit"><Pencil size={14} /></IconButton>
          <IconButton aria-label={i18nT('kiroCrewServer.groups.delete_named', { name: group.name })} onClick={onDelete} className={TAP} data-testid="group-delete"><Trash2 size={14} /></IconButton>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border pt-3" data-testid="group-choices">
        <span className="mr-1 text-[11px] uppercase tracking-wide text-muted">{i18nT('kiroCrewServer.groups.offered')}</span>
        {group.choices.length === 0 ? (
          <span className="text-[12px] text-muted">{i18nT('kiroCrewServer.groups.nothing_offered')}</span>
        ) : group.choices.map(c => (
          <span key={c.id} className="inline-flex items-center gap-1.5 rounded-full border border-border bg-bg-elevated px-2.5 py-0.5 text-[12px] text-text" data-testid="group-choice">
            {c.name}
            <span className="tabular-nums text-muted">{fmtNumber(c.runners)}</span>
          </span>
        ))}
      </div>
    </div>
  )
}

const CARD = 'flex flex-col gap-3 rounded-xl border border-border bg-card p-4'

/** The Shared compute section: its groups, an inline form to add or edit one. */
export function ComputeGroups({ pools, adding, onAdded }: { pools: Pool[]; adding: boolean; onAdded: () => void }) {
  const client = useQueryClient()
  const groups = useQuery({ queryKey: QK.computeGroups, queryFn: portalApi.listComputeGroups, refetchInterval: 15_000 })
  const [editing, setEditing] = useState<string | null>(null)
  const { confirm, confirmDialog } = useConfirm()
  const remove = useMutation({
    mutationFn: (group: ComputeGroup) => portalApi.deleteComputeGroup(group.id),
    onSuccess: (_v, group) => {
      void client.invalidateQueries({ queryKey: QK.computeGroups })
      notify(i18nT('kiroCrewServer.groups.deleted', { name: group.name }))
    },
  })
  const askDelete = async (group: ComputeGroup) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.groups.delete_title', { name: group.name }),
      body: i18nT('kiroCrewServer.groups.delete_body'),
      confirmLabel: i18nT('kiroCrewServer.groups.delete'),
    })
    if (ok) remove.mutate(group)
  }
  const shareable = pools.filter(p => !p.desktop)

  return (
    <div className="flex flex-col gap-3" data-testid="compute-groups">
      <ErrorNotice message={remove.isError ? errorText(remove.error, i18nT('kiroCrewServer.groups.delete_failed')) : null} noHandoffReason="the portal runs no agent" />
      <AnimatePresence initial={false}>
        {adding && (
          <motion.section key="new" layout initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} className={CARD} aria-label={i18nT('kiroCrewServer.groups.add')}>
            <GroupEditor group={null} pools={shareable} onDone={onAdded} />
          </motion.section>
        )}
      </AnimatePresence>
      {groups.isPending ? <CardSkeletons count={1} /> : groups.isError ? (
        <ErrorNotice message={errorText(groups.error, i18nT('kiroCrewServer.groups.load_failed'))} noHandoffReason="the portal runs no agent" />
      ) : groups.data.length === 0 && !adding ? (
        <div className={`${CARD} items-start`} data-testid="groups-empty">
          <div className="text-[13px] font-semibold text-text-strong">{i18nT('kiroCrewServer.groups.empty_title')}</div>
          <div className="text-[12px] text-muted">{i18nT('kiroCrewServer.groups.empty_body')}</div>
        </div>
      ) : (
        groups.data.map(g => (
          <motion.section key={g.id} layout="position" className={CARD} aria-label={g.name} data-testid="group-panel">
            {editing === g.id ? (
              <GroupEditor group={g} pools={shareable} onDone={() => setEditing(null)} />
            ) : (
              <GroupSummary group={g} onEdit={() => setEditing(g.id)} onDelete={() => { void askDelete(g) }} />
            )}
          </motion.section>
        ))
      )}
      {confirmDialog}
    </div>
  )
}
