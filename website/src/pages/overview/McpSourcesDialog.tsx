import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Ellipsis, KeyRound, Lock, Pencil, Plus, PowerOff, Trash2 } from 'lucide-react'
import { ApiError } from '../../api/apiError'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import { Btn, ContentSkeleton, IconButton, Input, Toggle } from '../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { i18nT } from '../../i18n/t'
import type { McpSource } from '../../types'

/** The gateway's refusal in the reader's words; an unknown one keeps its own text. */
function sourceError(err: unknown): string | null {
  if (!err) return null
  let code = ''
  if (err instanceof ApiError) try { code = String(JSON.parse(err.body)?.code ?? '') } catch { /* not JSON: the message below says it */ }
  switch (code) {
    case 'invalid_url': return i18nT('pages.mcpServers.source_err_url')
    case 'url_has_query': return i18nT('pages.mcpServers.source_err_query')
    case 'url_has_credentials': return i18nT('pages.mcpServers.source_err_credentials')
    case 'duplicate': return i18nT('pages.mcpServers.source_err_duplicate')
    case 'name_taken': return i18nT('pages.mcpServers.source_err_name')
    case 'unreachable': return i18nT('pages.mcpServers.source_err_unreachable')
    case 'not_a_registry': return i18nT('pages.mcpServers.source_err_not_registry')
    case 'needs_key': return i18nT('pages.mcpServers.source_err_key')
    case 'blocked_by_policy': return `${i18nT('pages.mcpServers.source_err_policy')} ${i18nT('pages.mcpServers.ask_admin')}`
    default: return err instanceof Error ? err.message : String(err)
  }
}

function hostOf(url: string): string {
  try { return new URL(url).host } catch { return '' }
}

/** Add a registry, or change one. A saved key is never shown: its field stays
 *  empty and says so, and leaving it empty keeps it. */
function SourceForm({ source, onDone }: { source: McpSource | null; onDone: () => void }) {
  const queryClient = useQueryClient()
  const [url, setUrl] = useState(source?.url ?? '')
  const [name, setName] = useState(source?.name ?? '')
  const [key, setKey] = useState('')
  // A built-in source keeps its name and address; only its key is the user's.
  const keyOnly = !!source && !source.editable
  const address = url.trim() && !/^[a-z]+:\/\//i.test(url.trim()) ? `https://${url.trim()}` : url.trim()
  const save = useMutation({
    mutationFn: async () => {
      const typed = key.trim() ? { key: key.trim() } : {}
      if (!source) return api.mcpSourceAdd({ name: name.trim() || hostOf(address), url: address, ...typed })
      return api.mcpSourceUpdate(source.id, keyOnly ? { ...typed, enabled: true } : { name: name.trim() || hostOf(address), url: address, ...typed })
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['mcp-sources'] })
      void queryClient.invalidateQueries({ queryKey: ['mcp-discover'] })
      onDone()
    },
  })
  const label = 'mb-1 block font-medium text-text-strong'
  return (
    <form
      className="mt-4 rounded-xl border border-border p-4" data-testid="mcp-source-form"
      onSubmit={e => { e.preventDefault(); if (!save.isPending) save.mutate() }}
    >
      {!keyOnly && (
        <>
          <label className="mb-3 block text-[13px]"><span className={label}>{i18nT('pages.mcpServers.source_url')}</span>
            <Input autoFocus className="w-full" readOnly={save.isPending} inputMode="url" spellCheck={false} value={url} onChange={e => setUrl(e.target.value)} placeholder="https://" />
          </label>
          <label className="mb-3 block text-[13px]"><span className={label}>{i18nT('pages.mcpServers.own_name')}</span>
            <Input className="w-full" readOnly={save.isPending} value={name} onChange={e => setName(e.target.value)} placeholder={hostOf(address)} />
          </label>
        </>
      )}
      <label className="mb-3 block text-[13px]"><span className={label}>{keyOnly ? i18nT('pages.mcpServers.source_key_for', { name: source.name }) : i18nT('pages.mcpServers.source_key')}</span>
        <Input className="w-full" readOnly={save.isPending} autoFocus={keyOnly} type="password" autoComplete="off" value={key} onChange={e => setKey(e.target.value)} placeholder={source?.keySet ? i18nT('pages.mcpServers.own_saved') : ''} />
      </label>
      {/* No hand-off: the typed address, name and key are not saved yet. */}
      <ErrorNotice className="mb-3" message={sourceError(save.error)} testId="mcp-source-error" />
      <div className="flex justify-end gap-2">
        <Btn type="button" onClick={onDone} disabled={save.isPending}>{i18nT('pages.mcpServers.cancel')}</Btn>
        <Btn type="submit" primary busy={save.isPending} disabled={save.isPending || (keyOnly ? !key.trim() : !hostOf(address))}>{source ? i18nT('pages.mcpServers.source_save') : i18nT('pages.mcpServers.add')}</Btn>
      </div>
    </form>
  )
}

function SourceRow({ source: s, held, askAgent, editing, onEdit }: {
  source: McpSource
  askAgent: boolean
  held: boolean
  /** A form is open below: opening another one here would drop what is typed in it. */
  editing: boolean
  onEdit: () => void
}) {
  const queryClient = useQueryClient()
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['mcp-sources'] })
    void queryClient.invalidateQueries({ queryKey: ['mcp-discover'] })
  }
  const toggle = useMutation({ mutationFn: (enabled: boolean) => api.mcpSourceUpdate(s.id, { enabled }), onSuccess: refresh })
  const remove = useMutation({ mutationFn: () => api.mcpSourceRemove(s.id), onSuccess: refresh })
  const wantsKey = s.status === 'needs_key'
  const hasMenu = (s.editable || s.removable) && !held
  // A row has two controls at most. Beside Add key and the menu, the menu takes the switch.
  const switchInMenu = wantsKey && hasMenu
  const note = s.status === 'blocked' ? i18nT('pages.mcpServers.reason_source_blocked') : ''
  const failed = s.status === 'unreachable' ? (s.message || i18nT('pages.mcpServers.source_err_unreachable')) : null
  return (
    <div data-testid="mcp-source" data-source={s.id} data-status={s.status} className="border-t border-border px-4 py-2.5 first:border-t-0">
      <div className="flex items-center gap-3">
        <div className="min-w-0 flex-1">
          <div className="truncate text-[14px] font-medium text-text-strong">{s.name}</div>
          <div className="truncate text-[12px] text-muted" title={note || s.url}>{note || hostOf(s.url) || s.url}</div>
        </div>
        {wantsKey && !held && <Btn onClick={onEdit} disabled={editing}><KeyRound size={13} /> {i18nT('pages.mcpServers.source_add_key')}</Btn>}
        {hasMenu && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild disabled={editing}><IconButton disabled={editing} aria-label={i18nT('pages.mcpServers.more_for', { name: s.name })}><Ellipsis size={16} /></IconButton></DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {s.editable && <DropdownMenuItem onSelect={onEdit}><Pencil size={13} /> {i18nT('pages.mcpServers.source_edit')}</DropdownMenuItem>}
              {switchInMenu && s.enabled && <DropdownMenuItem disabled={toggle.isPending} onSelect={() => toggle.mutate(false)}><PowerOff size={13} /> {i18nT('pages.mcpServers.source_turn_off')}</DropdownMenuItem>}
              {s.removable && <DropdownMenuItem onSelect={() => remove.mutate()}><span className="flex items-center gap-2 text-danger-text"><Trash2 size={13} /> {i18nT('pages.mcpServers.remove')}</span></DropdownMenuItem>}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
        {s.status === 'blocked'
          ? <Lock size={14} className="mx-3 shrink-0 text-muted" aria-hidden="true" />
          : !switchInMenu && (!wantsKey || s.enabled) && <Toggle checked={s.enabled} disabled={held} busy={toggle.isPending} onChange={v => toggle.mutate(v)} label={i18nT('pages.mcpServers.use_source', { name: s.name })} />}
      </div>
      <ErrorNotice className="mt-2" message={sourceError(toggle.error ?? remove.error) ?? failed} askAgent={askAgent && !editing} testId="mcp-source-row-error" />
    </div>
  )
}

/** Where Browse looks: the built-in registries, the edition's, and the user's own. */
export default function McpSourcesDialog({ open, sources, loading, error, askAgent = true, onClose }: {
  open: boolean
  /** Off while the page holds staged edits a chat hand-off would drop. */
  askAgent?: boolean
  sources: McpSource[]
  loading: boolean
  error: string | null
  onClose: () => void
}) {
  // The source being changed, `null` for a new one, undefined for none.
  const [form, setForm] = useState<McpSource | null | undefined>(undefined)
  useEffect(() => { if (open) setForm(undefined) }, [open])
  // A source holds a key and names who gets it, so only the Crew's owner changes one.
  const held = useOwnerOnlyAction('saved_credentials.write')
  return (
    <Modal
      open={open} onClose={onClose} deferInitialFocus guardAccidentalDismiss={form !== undefined}
      title={i18nT('pages.mcpServers.sources')} maxWidth={560}
      footer={<div className="flex justify-end"><Btn primary={form === undefined} disabled={form !== undefined} onClick={onClose}>{i18nT('pages.mcpServers.sources_done')}</Btn></div>}
    >
      {held && <OwnerOnlyNotice />}
      {loading && <ContentSkeleton rows={3} />}
      <ErrorNotice className="mb-3" message={error} askAgent={askAgent && form === undefined} testId="mcp-sources-error" />
      {sources.length > 0 && (
        <div className="overflow-hidden rounded-xl border border-border">
          {sources.map(s => <SourceRow key={s.id} source={s} held={held} askAgent={askAgent} editing={form !== undefined} onEdit={() => setForm(s)} />)}
        </div>
      )}
      {form !== undefined
        ? <SourceForm key={form?.id ?? 'new'} source={form} onDone={() => setForm(undefined)} />
        : !held && <Btn className="mt-4" onClick={() => setForm(null)}><Plus size={13} /> {i18nT('pages.mcpServers.source_add')}</Btn>}
    </Modal>
  )
}
