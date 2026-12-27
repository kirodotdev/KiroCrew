import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Braces, ListChecks, Plus, Trash2 } from 'lucide-react'
import { ApiError } from '../../api/apiError'
import { api } from '../../api/client'
import AgentSpecNotRewrittenNotice, { agentSpecNotRewritten } from '../../components/AgentSpecNotRewrittenNotice'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import { Btn, Checkbox, ContentSkeleton, IconButton, Input, Textarea } from '../../components/ui'
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { McpCustomSpec } from '../../types'
import { guideAnchor, maybe } from '../../uiLocations/targetRegistry'
import McpPolicyNote, { isBlockedByPolicy } from './McpPolicyNote'
import { draftFromSaved, draftToSpec, isSecretName, keepsSaved, keepTyped, newKeyRow, readOwnServers, type KeyRow, type OwnServerDraft } from './mcpOwnServer'

const MONO = 'font-mono text-[12px]'

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="mb-3 block text-[13px]">
      <span className="mb-1 block font-medium text-text-strong">{label}</span>
      {children}
    </label>
  )
}

/** The headers or environment variables of one server. A saved value is never
 *  shown: its field stays empty and says so, and leaving it empty keeps it. */
function KeyRows({ rows, remote, focusEmpty, retype, onChange }: {
  rows: KeyRow[]
  remote: boolean
  /** Opened to fill a value in, so the field that is missing takes the focus. Off
   *  beside the paste box, where someone may still be typing. */
  focusEmpty: boolean
  /** The address changed, so a saved value can no longer be kept. */
  retype: boolean
  onChange: (rows: KeyRow[]) => void
}) {
  const set = (id: string, patch: Partial<KeyRow>) => onChange(rows.map(r => (r.id === id ? { ...r, ...patch } : r)))
  const firstEmpty = focusEmpty ? rows.find(r => !r.value && !r.saved)?.id : undefined
  return (
    <fieldset className="m-0 mb-3 min-w-0 border-0 p-0">
      <legend className="mb-1 p-0 text-[13px] font-medium text-text-strong">
        {remote ? i18nT('pages.mcpServers.own_headers') : i18nT('pages.mcpServers.own_keys')}
      </legend>
      {rows.map(r => (
        <div key={r.id} className="mb-2 flex gap-2" data-testid="mcp-key-row">
          <Input
            aria-label={i18nT('pages.mcpServers.own_key_name')} placeholder={i18nT('pages.mcpServers.own_key_name')}
            className={`w-[38%] min-w-0 ${MONO}`} value={r.name}
            onChange={e => set(r.id, { name: e.target.value })}
          />
          <Input
            aria-label={r.name ? i18nT('pages.mcpServers.own_value_of', { name: r.name }) : i18nT('pages.mcpServers.own_key_value')}
            autoFocus={r.id === firstEmpty && !!r.name}
            type={isSecretName(r.name) ? 'password' : 'text'} autoComplete="off" className="min-w-0 flex-1" value={r.value}
            placeholder={r.saved ? i18nT(retype || !keepsSaved(r) ? 'pages.mcpServers.own_type_again' : 'pages.mcpServers.own_saved') : i18nT('pages.mcpServers.own_key_value')}
            onChange={e => set(r.id, { value: e.target.value })}
          />
          <IconButton aria-label={i18nT('pages.mcpServers.own_remove_key', { name: r.name })} onClick={() => onChange(rows.filter(x => x.id !== r.id))}><Trash2 size={14} /></IconButton>
        </div>
      ))}
      <Btn onClick={() => onChange([...rows, newKeyRow()])}><Plus size={13} /> {i18nT(remote ? 'pages.mcpServers.own_add_header' : 'pages.mcpServers.own_add_key')}</Btn>
    </fieldset>
  )
}

interface Props {
  open: boolean
  onClose: () => void
  /** Where focus goes on close, when a menu item opened this. */
  returnFocusTo?: React.RefObject<HTMLElement | null>
  /** The saved server to edit, or null to add one. */
  editName?: string | null
  /** Off while the page holds staged edits a chat hand-off would drop. */
  askAgent?: boolean
  /** The servers now saved, for the page to check and show. */
  onSaved: (names: string[]) => void
}

/**
 * Add your own server, or edit one. Adding takes whatever the server's own guide
 * gives: a web address, a command, or a JSON block. Pressing Add is the consent
 * to run it, so the form always shows the exact address or command first, and
 * the server is on once added. Editing never changes whether it is on.
 */
export default function McpOwnServerDialog({ open, onClose, editName = null, returnFocusTo, askAgent = true, onSaved }: Props) {
  const queryClient = useQueryClient()
  // The name stays through the closing animation, so the title does not flip.
  const [name, setName] = useState(editName)
  if (open && name !== editName) setName(editName)
  const editing = name !== null
  const [text, setText] = useState('')
  const [drafts, setDrafts] = useState<OwnServerDraft[]>([])
  const [skipped, setSkipped] = useState<ReadonlySet<string>>(() => new Set())
  const [json, setJson] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  const [notApplied, setNotApplied] = useState(false)
  // The last text that named a server and the form it became. JSON is broken while
  // it is being edited, and what was typed below must outlive that.
  const basis = useRef<{ form: OwnServerDraft[]; text: OwnServerDraft[] }>({ form: [], text: [] })

  // The FULL entry: the server list leaves the environment out, so a form filled
  // from it would drop those variables on save.
  const spec = useQuery({
    queryKey: ['mcp-custom-spec', editName],
    queryFn: () => api.mcpCustomGet(editName!),
    enabled: open && !!editName,
    staleTime: 0,
    gcTime: 0,
  })
  const saved = open && editing ? spec.data : undefined
  const savedUrl = saved?.spec.url

  const read = editing ? { drafts, ignored: [] } : readOwnServers(text)
  let jsonSpec: McpCustomSpec | undefined
  let jsonError = ''
  if (json !== null) {
    try {
      const v: unknown = JSON.parse(json)
      if (v && typeof v === 'object' && !Array.isArray(v)) jsonSpec = v as McpCustomSpec
      else jsonError = i18nT('pages.mcpServers.json_no_server')
    } catch (e) { jsonError = i18nT('pages.mcpServers.json_invalid', { reason: e instanceof Error ? e.message : String(e) }) }
  }

  const chosen = drafts.filter(d => !skipped.has(d.name))
  const one = drafts.length === 1 ? drafts[0] : null
  // A saved header value belongs to the address it was typed for, so it is not
  // sent to another one: it has to be typed again.
  const moved = !!one?.remote && savedUrl !== undefined && one.target.trim() !== savedUrl
  const mustRetype = moved && one.keys.some(k => k.saved && !k.value)
  // Neither is a value under a new name, which the gateway cannot look up.
  const renamed = one?.keys.find(k => k.saved && k.name.trim() && !k.value && !keepsSaved(k))
  const ready = json !== null
    ? !!jsonSpec
    : chosen.length > 0 && chosen.every(d => d.name.trim() && d.target.trim()) && !mustRetype && !renamed

  const save = useMutation({
    mutationFn: async () => {
      if (editing) {
        const r = await api.mcpCustomUpdate(name, jsonSpec ?? draftToSpec(drafts[0]))
        return { names: [name], r }
      }
      const servers = Object.fromEntries(chosen.map(d => [d.name.trim(), draftToSpec(d)]))
      return { names: Object.keys(servers), r: await api.mcpCustomAdd(servers, true) }
    },
    onSuccess: ({ names, r }) => {
      void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
      // Sharing reads its own list under staleTime: Infinity.
      void queryClient.invalidateQueries({ queryKey: ['mcpGatewayServers'] })
      onSaved(names)
      if (agentSpecNotRewritten(r)) setNotApplied(true)
      else onClose()
    },
  })
  const { reset } = save

  // A reopened dialog never carries the last one's text or error.
  useEffect(() => {
    if (!open) return
    basis.current = { form: [], text: [] }
    setText(''); setDrafts([]); setSkipped(new Set()); setJson(null); setDirty(false); setNotApplied(false); reset()
  }, [open, editName, reset])
  useEffect(() => {
    if (!saved) return
    const draft = draftFromSaved(saved.name, saved.spec)
    setDrafts(draft ? [draft] : [])
    setJson(draft ? null : JSON.stringify(saved.spec, null, 2))
  }, [saved])

  const patch = (p: Partial<OwnServerDraft>) => { setDirty(true); setDrafts(ds => ds.map((d, i) => (i === 0 ? { ...d, ...p } : d))) }
  const paste = (value: string, replaced: boolean) => {
    const now = readOwnServers(value).drafts
    if (drafts.length > 0) basis.current.form = drafts
    const next = now.length > 0 ? keepTyped(basis.current.form, basis.current.text, now, replaced) : []
    if (now.length > 0) basis.current = { form: next, text: now }
    setText(value); setDirty(value.trim() !== ''); setDrafts(next); setSkipped(new Set()); reset()
  }
  const toForm = () => {
    const draft = jsonSpec && draftFromSaved(name!, jsonSpec)
    if (draft) { setDrafts([draft]); setJson(null) }
  }

  const err = save.error
  const blocked = isBlockedByPolicy(err)
  const message = !err || blocked ? null
    : err instanceof ApiError && err.status === 409 && one ? i18nT('pages.mcpServers.name_in_use', { name: one.name })
      : err instanceof Error ? err.message : String(err)

  return (
    <Modal
      open={open}
      onClose={onClose}
      deferInitialFocus
      returnFocusTo={returnFocusTo}
      // Typed values are lost on close, so Escape or a stray click must not take them.
      guardAccidentalDismiss={dirty && !notApplied}
      dismissDisabled={save.isPending}
      title={editing ? i18nT('pages.mcpServers.own_edit_title', { name }) : i18nT('pages.mcpServers.own_title')}
      maxWidth={560}
      footer={
        <div className="flex justify-end gap-2">
          <Btn onClick={onClose} disabled={save.isPending}>{notApplied ? i18nT('app.close') : i18nT('pages.mcpServers.cancel')}</Btn>
          {!notApplied && (
            <Btn primary busy={save.isPending} disabled={!ready || save.isPending} onClick={() => save.mutate()}>
              {editing ? i18nT('pages.mcpServers.own_save')
                : chosen.length > 1 ? i18nT('pages.mcpServers.own_add_many', { count: chosen.length })
                  : i18nT('pages.mcpServers.own_add')}
            </Btn>
          )}
        </div>
      }
    >
      <div data-testid="mcp-own-server" {...maybe(editing ? undefined : 'mcp.custom-form', guideAnchor)}>
        {!editing && (
          <Field label={i18nT('pages.mcpServers.own_paste')}>
            {/* On a box of its own: `Textarea` keeps its ref for sizing itself. */}
            <span className="block" {...maybe('mcp.custom-json', guideAnchor)}><Textarea
              autoFocus className={`min-h-[72px] w-full ${MONO}`} rows={text.includes('\n') ? 8 : 2} spellCheck={false}
              value={text} onChange={e => paste(e.target.value, (e.nativeEvent as InputEvent).inputType === 'insertFromPaste')} placeholder={i18nT('pages.mcpServers.own_paste_example')}
            /></span>
          </Field>
        )}
        {editing && spec.isLoading && <ContentSkeleton rows={3} />}
        {editing && spec.isError && <ErrorNotice message={spec.error instanceof Error ? spec.error.message : i18nT('pages.mcpServers.own_load_failed')} testId="mcp-own-load-error" />}
        {read.error && <p role="alert" className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-parse-error">{read.error}</p>}
        {read.ignored.length > 0 && <p className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-ignored">{i18nT('pages.mcpServers.own_ignored', { count: read.ignored.length, names: fmtList(read.ignored) })}</p>}

        {one && json === null && (
          <>
            <div className="grid gap-x-3 sm:grid-cols-[180px_minmax(0,1fr)]">
              {!editing && <Field label={i18nT('pages.mcpServers.own_name')}><Input className="w-full" value={one.name} onChange={e => { patch({ name: e.target.value }); reset() }} /></Field>}
              <div className={editing ? 'sm:col-span-2' : ''}>
                <Field label={i18nT(one.remote ? 'pages.mcpServers.own_address' : 'pages.mcpServers.own_command')}>
                  <Input className={`w-full ${MONO}`} spellCheck={false} value={one.target} onChange={e => patch({ target: e.target.value })} />
                </Field>
              </div>
            </div>
            <KeyRows rows={one.keys} remote={one.remote} focusEmpty={editing} retype={moved} onChange={keys => patch({ keys })} />
            {mustRetype && <p className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-retype">{i18nT('pages.mcpServers.own_retype')}</p>}
            {!mustRetype && renamed && <p className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-renamed">{i18nT('pages.mcpServers.own_renamed', { name: renamed.savedName })}</p>}
          </>
        )}
        {drafts.length > 1 && (
          <div className="mb-3 overflow-hidden rounded-lg border border-border">
            {drafts.map(d => (
              <label key={d.name} className="flex cursor-pointer items-center gap-3 border-t border-border px-3 py-2 text-[13px] first:border-t-0">
                <Checkbox checked={!skipped.has(d.name)} onChange={() => setSkipped(prev => { const next = new Set(prev); if (!next.delete(d.name)) next.add(d.name); return next })} />
                <span className="font-medium text-text-strong">{d.name}</span>
                <code className={`min-w-0 flex-1 truncate text-muted ${MONO}`} title={d.target}>{d.target}</code>
              </label>
            ))}
          </div>
        )}
        {json !== null && (
          <Textarea aria-label={i18nT('pages.mcpServers.own_json')} className={`mb-3 min-h-[220px] w-full ${MONO}`} spellCheck={false} value={json} onChange={e => { setJson(e.target.value); setDirty(true); reset() }} />
        )}
        {jsonError && <p role="alert" className="m-0 mb-3 text-[13px] text-warn-text">{jsonError}</p>}
        {editing && saved && (json === null
          ? <Btn onClick={() => setJson(JSON.stringify(draftToSpec(drafts[0]), null, 2))} disabled={!one}><Braces size={13} /> {i18nT('pages.mcpServers.own_as_json')}</Btn>
          : <Btn onClick={toForm} disabled={!jsonSpec || !draftFromSaved(name, jsonSpec)}><ListChecks size={13} /> {i18nT('pages.mcpServers.own_as_form')}</Btn>)}

        {blocked && <McpPolicyNote className="mt-3" />}
        {/* No hand-off: what failed to save is still in the form above. */}
        <ErrorNotice className="mt-3" message={message} testId="mcp-own-save-error" />
        {notApplied && <AgentSpecNotRewrittenNotice className="mt-3" askAgent={askAgent} />}
      </div>
    </Modal>
  )
}
