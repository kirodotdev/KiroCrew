/**
 * The Members page's groups an admin keeps by hand on this server, beside the
 * identity provider's: name one, pick who is in it, rename or delete it. A
 * share, pool or compute group names it as `local:<name>`, the same way it
 * names a provider's group, so it is picked wherever groups are.
 */
import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { MoreHorizontal, Pencil, Plus, Trash2, Users } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsField } from '../../components/settings'
import { Btn, Checkbox, IconButton, Input, PanelSectionHeader, SearchInput } from '../../components/ui'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import type { Member, MemberGroup } from '../types'

const label = (m: { name: string; email: string; id: string }) => m.name || m.email || m.id

function GroupDialog({ group, open, members, onClose }: { group: MemberGroup | null; open: boolean; members: readonly Member[]; onClose: () => void }) {
  const client = useQueryClient()
  const [name, setName] = useState(group?.name ?? '')
  const [chosen, setChosen] = useState<string[]>(group ? group.members.map(m => m.id) : [])
  const [filter, setFilter] = useState('')
  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), members: chosen }
      return group ? portalApi.updateMemberGroup(group.id, body) : portalApi.createMemberGroup(body)
    },
    onSuccess: (saved) => {
      void client.invalidateQueries({ queryKey: QK.memberGroups })
      void client.invalidateQueries({ queryKey: QK.members })
      notify(group ? i18nT('kiroCrewServer.memberGroups.saved', { name: saved.name }) : i18nT('kiroCrewServer.memberGroups.created', { name: saved.name }))
      onClose()
    },
  })
  const close = () => { save.reset(); onClose() }
  const submit = (e?: FormEvent) => { e?.preventDefault(); if (name.trim()) save.mutate() }
  const toggle = (id: string, on: boolean) => setChosen(list => (on ? [...list, id] : list.filter(x => x !== id)))
  const needle = filter.trim().toLowerCase()
  const shown = needle ? members.filter(m => `${m.name} ${m.email}`.toLowerCase().includes(needle)) : members

  return (
    <Modal
      deferInitialFocus
      open={open}
      onClose={close}
      title={group ? i18nT('kiroCrewServer.memberGroups.edit_title', { name: group.name }) : i18nT('kiroCrewServer.memberGroups.add')}
      maxWidth={520}
      guardAccidentalDismiss={!group && (name.trim() !== '' || chosen.length > 0)}
      footer={(
        <>
          <Btn onClick={close}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
          <Btn primary busy={save.isPending} disabled={save.isPending || !name.trim()} onClick={() => submit()} data-testid="member-group-save">
            {group ? i18nT('kiroCrewServer.common.save') : i18nT('kiroCrewServer.memberGroups.create')}
          </Btn>
        </>
      )}
    >
      <form className="flex flex-col gap-3" onSubmit={submit} data-testid="member-group-dialog">
        {/* No hand-off: the dialog holds the group being filled in. */}
        <ErrorNotice message={save.isError ? errorText(save.error, i18nT('kiroCrewServer.memberGroups.save_failed')) : null} noHandoffReason="unsaved group form" />
        <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={i18nT('kiroCrewServer.memberGroups.name')} controlId="pcs-member-group-name">
          <Input id="pcs-member-group-name" value={name} onChange={e => setName(e.target.value)} maxLength={64} autoFocus={!group} />
        </SettingsField>
        <fieldset className="m-0 border-0 p-0">
          <legend className="mb-1.5 flex w-full items-center gap-2 text-[13px] font-semibold text-text">
            <span>{i18nT('kiroCrewServer.memberGroups.people')}</span>
            <span className="font-mono text-[11px] font-normal tabular-nums text-muted">{fmtNumber(chosen.length)}</span>
          </legend>
          <SearchInput className="mb-2" placeholder={i18nT('kiroCrewServer.members.filter')} aria-label={i18nT('kiroCrewServer.members.filter')} value={filter} onChange={e => setFilter(e.target.value)} />
          <div className="max-h-[280px] overflow-y-auto rounded-lg border border-border">
            {shown.map(m => (
              <label key={m.id} className="flex cursor-pointer items-center gap-2.5 border-t border-border px-3 py-2 text-[13px] text-text first:border-t-0 hover:bg-bg-hover">
                <Checkbox checked={chosen.includes(m.id)} onChange={e => toggle(m.id, e.target.checked)} data-testid="member-group-person" />
                <span className="min-w-0 flex-1 truncate">{label(m)}</span>
                {m.name && m.email && <span className="hidden min-w-0 shrink truncate text-[12px] text-muted sm:inline">{m.email}</span>}
              </label>
            ))}
            {shown.length === 0 && <p className="m-0 px-3 py-2 text-[12px] text-muted">{i18nT('kiroCrewServer.memberGroups.no_matches')}</p>}
          </div>
        </fieldset>
      </form>
    </Modal>
  )
}

function GroupRow({ group, onEdit, onDelete }: { group: MemberGroup; onEdit: () => void; onDelete: () => void }) {
  const names = group.members.map(label)
  return (
    <div className="flex items-center gap-3" data-testid="member-group-row">
      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-bg-hover text-muted">
        <Users size={15} aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <div className="truncate text-[13px] font-semibold text-text-strong">{group.name}</div>
        <div className="truncate text-[12px] text-muted" title={names.join(', ')}>
          {i18nT('kiroCrewServer.memberGroups.people_n', { n: fmtNumber(names.length) })}
          {names.length > 0 && ` · ${names.join(', ')}`}
        </div>
      </div>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <IconButton aria-label={i18nT('kiroCrewServer.members.actions', { name: group.name })} className="mc-touch-hit">
            <MoreHorizontal size={15} />
          </IconButton>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-[180px]">
          <DropdownMenuItem onSelect={onEdit}>
            <Pencil size={13} className="shrink-0 text-muted" />
            <span>{i18nT('kiroCrewServer.memberGroups.edit')}</span>
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={onDelete}>
            <Trash2 size={13} className="shrink-0 text-danger" />
            <span className="text-danger">{i18nT('kiroCrewServer.memberGroups.delete')}</span>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}

/** The groups section: a row per group, and the dialog that makes or edits one. */
export function MemberGroups({ members }: { members: readonly Member[] }) {
  const client = useQueryClient()
  const groups = useQuery({ queryKey: QK.memberGroups, queryFn: portalApi.listMemberGroups })
  const { confirm, confirmDialog } = useConfirm()
  // `undefined`: closed; `null`: a new group; a group: editing it.
  const [editing, setEditing] = useState<MemberGroup | null | undefined>(undefined)
  const remove = useMutation({
    mutationFn: (group: MemberGroup) => portalApi.deleteMemberGroup(group.id),
    onSuccess: (_v, group) => {
      client.setQueryData<MemberGroup[]>(QK.memberGroups, list => (list ?? []).filter(g => g.id !== group.id))
      void client.invalidateQueries({ queryKey: QK.members })
      notify(i18nT('kiroCrewServer.memberGroups.deleted', { name: group.name }))
    },
  })
  const askDelete = async (group: MemberGroup) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.memberGroups.delete_title', { name: group.name }),
      body: i18nT('kiroCrewServer.memberGroups.delete_body'),
      confirmLabel: i18nT('kiroCrewServer.memberGroups.delete'),
    })
    if (ok) remove.mutate(group)
  }
  const list = groups.data ?? []

  return (
    <section data-testid="member-groups">
      <PanelSectionHeader
        label={i18nT('kiroCrewServer.memberGroups.title')}
        count={groups.isSuccess ? list.length : undefined}
        trailing={(
          <Btn onClick={() => setEditing(null)} data-testid="member-group-add">
            <Plus size={13} aria-hidden />
            {i18nT('kiroCrewServer.memberGroups.add')}
          </Btn>
        )}
      />
      <ErrorNotice
        message={groups.isError ? errorText(groups.error, i18nT('kiroCrewServer.memberGroups.load_failed')) : remove.isError ? errorText(remove.error, i18nT('kiroCrewServer.memberGroups.delete_failed')) : null}
        className="mt-2"
        noHandoffReason="the portal runs no agent"
      />
      {list.length > 0 && (
        <div data-settings-box="" className="mb-5 mt-2 overflow-hidden rounded-xl border border-border bg-card [&>*]:px-4 [&>*]:py-3 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border">
          {list.map(g => <GroupRow key={g.id} group={g} onEdit={() => setEditing(g)} onDelete={() => { void askDelete(g) }} />)}
        </div>
      )}
      {groups.isSuccess && list.length === 0 && <p className="mb-5 mt-2 text-[12px] text-muted">{i18nT('kiroCrewServer.memberGroups.empty')}</p>}
      {editing !== undefined && (
        <GroupDialog key={editing?.id ?? 'new'} group={editing} open members={members} onClose={() => setEditing(undefined)} />
      )}
      {confirmDialog}
    </section>
  )
}
