import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Braces, ListChecks, Plus, Trash2 } from 'lucide-react'
import { api } from '../../api/client'
import { frontUntilRead } from '../../api/readGate'
import AgentSpecNotRewrittenNotice, { agentSpecNotRewritten } from '../../components/AgentSpecNotRewrittenNotice'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import { Btn, Checkbox, ContentSkeleton, IconButton, Input, Textarea, Toggle } from '../../components/ui'
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { McpCustomSpec } from '../../types'
import { guideAnchor, maybe } from '../../uiLocations/targetRegistry'
import McpPolicyNote, { isBlockedByPolicy } from './McpPolicyNote'
import { draftFromSaved, draftToSpec, isReference, isSecretName, isStrayed, isUnfilled, keepsSaved, keepTyped, newKeyRow, originOf, prefixOf, readOwnServers, twiceKey, twiceNamed, withClearedHeaders, type KeyRow, type OwnServerDraft } from './mcpOwnServer'
import { takenName } from './mcpServerModel'

const MONO = 'font-mono text-[12px]'

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="mb-3 block text-[13px]">
      <span className="mb-1 block font-medium text-text-strong">{label}</span>
      {children}
    </label>
  )
}

/** The word Kiro Crew puts in front of a typed value (`Bearer`), so what is saved is on screen. */
function KeyPrefix({ row }: { row: KeyRow }) {
  const prefix = prefixOf(row)
  return prefix ? <code className={`shrink-0 self-center text-muted ${MONO}`} data-testid="mcp-key-prefix">{prefix}</code> : null
}

/** The headers or environment variables of one server. A saved value is never
 *  shown: its field stays empty and says so, and leaving it empty keeps it. A header
 *  typed for another address is not sent to this one, so its field asks for it again. */
function KeyRows({ server, focusEmpty, retype, onChange }: {
  server: OwnServerDraft
  /** Opened to fill a value in, so the field that is missing takes the focus. Off
   *  beside the paste box, where someone may still be typing. */
  focusEmpty: boolean
  /** The address changed, so a saved value can no longer be kept. */
  retype: boolean
  onChange: (rows: KeyRow[]) => void
}) {
  const { keys: rows, remote } = server
  const set = (id: string, patch: Partial<KeyRow>) => onChange(rows.map(r => (r.id === id ? { ...r, ...patch } : r)))
  const firstEmpty = focusEmpty ? rows.find(r => !r.value && !r.saved)?.id : undefined
  return (
    <fieldset className="m-0 mb-3 min-w-0 border-0 p-0">
      <legend className="mb-1 p-0 text-[13px] font-medium text-text-strong">
        {remote ? i18nT('pages.mcpServers.own_headers') : i18nT('pages.mcpServers.own_keys')}
      </legend>
      {rows.map(r => {
        const strayed = isStrayed(r, server)
        return <div key={r.id} className="mb-2 flex gap-2" data-testid="mcp-key-row">
          <Input
            aria-label={i18nT('pages.mcpServers.own_key_name')} placeholder={i18nT('pages.mcpServers.own_key_name')}
            className={`w-[38%] min-w-0 ${MONO}`} value={r.name}
            onChange={e => set(r.id, { name: e.target.value })}
          />
          <KeyPrefix row={r} />
          <Input
            aria-label={r.name ? i18nT('pages.mcpServers.own_value_of', { name: r.name }) : i18nT('pages.mcpServers.own_key_value')}
            autoFocus={r.id === firstEmpty && !!r.name}
            type={isSecretName(r.name) && !isReference(r.value) ? 'password' : 'text'} autoComplete="off" className="min-w-0 flex-1" value={strayed ? '' : r.value}
            placeholder={strayed || (r.saved && (retype || !keepsSaved(r))) ? i18nT('pages.mcpServers.own_type_again') : r.saved ? i18nT('pages.mcpServers.own_saved') : i18nT('pages.mcpServers.own_key_value')}
            onChange={e => set(r.id, { value: e.target.value, typedFor: originOf(server) })}
          />
          <IconButton aria-label={i18nT('pages.mcpServers.own_remove_key', { name: r.name })} onClick={() => onChange(rows.filter(x => x.id !== r.id))}><Trash2 size={14} /></IconButton>
        </div>
      })}
      <Btn onClick={() => onChange([...rows, newKeyRow()])}><Plus size={13} /> {i18nT(remote ? 'pages.mcpServers.own_add_header' : 'pages.mcpServers.own_add_key')}</Btn>
    </fieldset>
  )
}

/** The values one of several pasted servers still needs, under its line in the list: also
 *  a header that was typed for another address than the server now has. */
function NeededKeys({ server, onChange }: { server: OwnServerDraft; onChange: (keys: KeyRow[]) => void }) {
  return server.keys.filter(k => k.needed || isStrayed(k, server)).map(k => {
    const strayed = isStrayed(k, server)
    return (
      <div key={k.id} className="flex items-center gap-2 pb-2 pl-10 pr-3 text-[13px]">
        <code className={`w-[38%] shrink-0 [overflow-wrap:anywhere] text-text ${MONO}`}>{k.name}</code>
        <KeyPrefix row={k} />
        <Input
          aria-label={i18nT('pages.mcpServers.own_value_for', { name: k.name, server: server.name })}
          type={isSecretName(k.name) && !isReference(k.value) ? 'password' : 'text'} autoComplete="off" className="min-w-0 flex-1" value={strayed ? '' : k.value}
          placeholder={i18nT(strayed ? 'pages.mcpServers.own_type_again' : 'pages.mcpServers.own_key_value')}
          // Needed from here on, so the field stays while it is typed in.
          onChange={e => onChange(server.keys.map(x => (x.id === k.id ? { ...x, value: e.target.value, needed: true, typedFor: originOf(server) } : x)))}
        />
        <IconButton aria-label={i18nT('pages.mcpServers.own_remove_key', { name: k.name })} onClick={() => onChange(server.keys.filter(x => x.id !== k.id))}><Trash2 size={14} /></IconButton>
      </div>
    )
  })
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
  /** The servers now saved, for the page to check and show. `applied`: false when the
   *  agent's own config did not get them. `on`: false when they were added switched off. */
  onSaved: (names: string[], applied: boolean, on: boolean) => void
}

/**
 * Add your own server, or edit one. Adding takes whatever the server's own guide
 * gives: a web address, a command, or a JSON block. Pressing Add is the consent
 * to run it, so the form always shows the exact address or command first. The server
 * is on once added, unless its switch here is turned off first. Editing never changes
 * whether it is on.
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
  const [on, setOn] = useState(true)
  const [json, setJson] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  const [notApplied, setNotApplied] = useState(false)
  // The last text that named a server and the form it became. JSON is broken while
  // it is being edited, and what was typed below must outlive that.
  const basis = useRef<{ form: OwnServerDraft[]; text: OwnServerDraft[] }>({ form: [], text: [] })
  // The saved setup the form was filled from, and whether a later read found another one.
  const filledFrom = useRef<{ name: string; spec: McpCustomSpec } | undefined>(undefined)
  const [changedElsewhere, setChangedElsewhere] = useState(false)

  // The FULL entry: the server list leaves the environment out, so a form filled
  // from it would drop those variables on save.
  const spec = useQuery({
    queryKey: ['mcp-custom-spec', editName],
    queryFn: ctx => frontUntilRead(ctx, () => api.mcpCustomGet(editName!)),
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

  const one = drafts.length === 1 ? drafts[0] : null
  // One server has no box to tick again, so what was unticked in a longer list is in here.
  const chosen = one ? drafts : drafts.filter(d => !skipped.has(d.name))
  // A saved header value belongs to the address it was typed for, so it is not
  // sent to another one: it has to be typed again.
  const moved = !!one?.remote && savedUrl !== undefined && one.target.trim() !== savedUrl
  const strayed = chosen.some(d => d.keys.some(k => isStrayed(k, d)))
  const mustRetype = strayed || (moved && !!one?.keys.some(k => k.saved && !k.value))
  // Neither is a value under a new name, which the gateway cannot look up.
  const renamed = one?.keys.find(k => k.saved && k.name.trim() && !k.value && !keepsSaved(k))
  const twice = twiceNamed(chosen)
  const keyTwice = chosen.map(twiceKey).find(Boolean)
  const unfilled = chosen.flatMap(d => d.keys.filter(isUnfilled).map(k => k.name.trim()))
  const ready = json !== null
    ? !!jsonSpec
    : chosen.length > 0 && chosen.every(d => d.name.trim() && d.target.trim()) && !twice && !keyTwice && !mustRetype && !renamed && unfilled.length === 0

  const save = useMutation({
    mutationFn: async () => {
      if (editing) {
        const r = await api.mcpCustomUpdate(name, withClearedHeaders(jsonSpec ?? draftToSpec(drafts[0]), saved?.spec))
        return { names: [name], r }
      }
      const servers = Object.fromEntries(chosen.map(d => [d.name.trim(), draftToSpec(d)]))
      return { names: Object.keys(servers), r: await api.mcpCustomAdd(servers, on) }
    },
    onSuccess: ({ names, r }) => {
      void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
      // Sharing reads its own list under staleTime: Infinity.
      void queryClient.invalidateQueries({ queryKey: ['mcpGatewayServers'] })
      // Browse marks the servers that are already here.
      void queryClient.invalidateQueries({ queryKey: ['mcp-discover'] })
      const applied = !agentSpecNotRewritten(r)
      onSaved(names, applied, editing || on)
      if (applied) onClose()
      else setNotApplied(true)
    },
  })
  const { reset } = save
  // What is on its way, or already saved, is not changed here any more.
  const locked = save.isPending || notApplied

  // A reopened dialog never carries the last one's text or error.
  useEffect(() => {
    if (!open) return
    basis.current = { form: [], text: [] }
    filledFrom.current = undefined
    setChangedElsewhere(false)
    setText(''); setDrafts([]); setSkipped(new Set()); setOn(true); setJson(null); setDirty(false); setNotApplied(false); reset()
  }, [open, editName, reset])
  const fillFrom = useCallback((from: { name: string; spec: McpCustomSpec }) => {
    filledFrom.current = from
    const draft = draftFromSaved(from.name, from.spec)
    setDrafts(draft ? [draft] : [])
    setJson(draft ? null : JSON.stringify(from.spec, null, 2))
    setDirty(false)
    setChangedElsewhere(false)
  }, [])
  // Coming back to the window reads the setup again. A changed one never replaces what
  // was typed here: it is offered instead.
  useEffect(() => {
    if (!saved || saved === filledFrom.current) return
    if (filledFrom.current && dirty) setChangedElsewhere(true)
    else fillFrom(saved)
  }, [saved, dirty, fillFrom])

  const patch = (p: Partial<OwnServerDraft>, at = 0) => { setDirty(true); setDrafts(ds => ds.map((d, i) => (i === at ? { ...d, ...p } : d))) }
  const paste = (value: string, replaced: boolean) => {
    const now = readOwnServers(value).drafts
    const empty = value.trim() === ''
    if (drafts.length > 0) basis.current.form = drafts
    const was = basis.current.form
    const next = now.length > 0 ? keepTyped(was, basis.current.text, now, replaced) : []
    if (now.length > 0) basis.current = { form: next, text: now }
    // An emptied box starts over, and so does a server pasted over another one. A server
    // that is still the same stays unticked, also while its JSON is broken.
    if (empty) { basis.current = { form: [], text: [] }; setSkipped(new Set()) }
    else if (replaced && now.length > 0) setSkipped(prev => new Set([...prev].filter(n => next.some(d => d.name === n && was.some(w => w.name === n && w.target === d.target)))))
    setText(value); setDirty(!empty); setDrafts(next); reset()
  }
  const toForm = () => {
    const draft = jsonSpec && draftFromSaved(name!, jsonSpec)
    if (draft) { setDrafts([draft]); setJson(null) }
  }

  const err = save.error
  const blocked = isBlockedByPolicy(err)
  const taken = takenName(err, one?.name ?? '')
  const message = !err || blocked ? null
    : taken ? i18nT('pages.mcpServers.name_in_use', { name: taken })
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
                  : on ? i18nT('pages.mcpServers.own_add') : i18nT('pages.mcpServers.add')}
            </Btn>
          )}
        </div>
      }
    >
      <div data-testid="mcp-own-server" {...maybe(editing ? undefined : 'mcp.custom-form', guideAnchor)}>
        <fieldset disabled={locked} className="m-0 min-w-0 border-0 p-0">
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
          {editing && spec.isError && <ErrorNotice message={spec.error instanceof Error ? spec.error.message : i18nT('pages.mcpServers.own_load_failed')} askAgent={askAgent && !dirty} testId="mcp-own-load-error" />}
          {changedElsewhere && saved && (
            <div role="status" className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-[13px] text-warn-text" data-testid="mcp-own-changed">
              <span className="min-w-0 flex-1 basis-[260px]">{i18nT('pages.mcpServers.own_changed')}</span>
              <Btn onClick={() => fillFrom(saved)}>{i18nT('pages.mcpServers.own_load_new')}</Btn>
            </div>
          )}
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
              <KeyRows server={one} focusEmpty={editing} retype={moved} onChange={keys => patch({ keys })} />
              {!mustRetype && renamed && <p className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-renamed">{i18nT('pages.mcpServers.own_renamed', { name: renamed.savedName })}</p>}
            </>
          )}
          {drafts.length > 1 && (
            <div className="mb-3 overflow-hidden rounded-lg border border-border">
              {drafts.map((d, i) => (
                <div key={d.name} className="border-t border-border first:border-t-0">
                  <label className="flex cursor-pointer items-center gap-3 px-3 py-2 text-[13px]">
                    <Checkbox checked={!skipped.has(d.name)} onChange={() => setSkipped(prev => { const next = new Set(prev); if (!next.delete(d.name)) next.add(d.name); return next })} />
                    <span className="font-medium text-text-strong">{d.name}</span>
                    <code className={`min-w-0 flex-1 truncate text-muted ${MONO}`} title={d.target}>{d.target}</code>
                  </label>
                  {!skipped.has(d.name) && <NeededKeys server={d} onChange={keys => patch({ keys }, i)} />}
                </div>
              ))}
            </div>
          )}
          {json === null && mustRetype && <p className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-retype">{i18nT('pages.mcpServers.own_retype')}</p>}
          {twice && <p role="alert" className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-twice">{i18nT('pages.mcpServers.own_name_twice', { name: twice })}</p>}
          {json === null && keyTwice && <p role="alert" className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-key-twice">{i18nT('pages.mcpServers.own_key_twice', { name: keyTwice })}</p>}
          {json === null && unfilled.length > 0 && <p className="m-0 mb-3 text-[13px] text-warn-text" data-testid="mcp-own-unfilled">{i18nT('pages.mcpServers.own_unfilled', { names: fmtList([...new Set(unfilled)]) })}</p>}
          {json !== null && (
            <Textarea aria-label={i18nT('pages.mcpServers.own_json')} className={`mb-3 min-h-[220px] w-full ${MONO}`} spellCheck={false} value={json} onChange={e => { setJson(e.target.value); setDirty(true); reset() }} />
          )}
          {jsonError && <p role="alert" className="m-0 mb-3 text-[13px] text-warn-text">{jsonError}</p>}
          {editing && saved && (json === null
            ? <Btn onClick={() => setJson(JSON.stringify(draftToSpec(drafts[0]), null, 2))} disabled={!one || !!keyTwice || strayed}><Braces size={13} /> {i18nT('pages.mcpServers.own_as_json')}</Btn>
            : <Btn onClick={toForm} disabled={!jsonSpec || !draftFromSaved(name, jsonSpec)}><ListChecks size={13} /> {i18nT('pages.mcpServers.own_as_form')}</Btn>)}
          {!editing && drafts.length > 0 && (
            <div className="flex items-center gap-3 text-[13px]" data-testid="mcp-own-on">
              <span className="text-muted">{i18nT('pages.mcpServers.add_on_in')}</span>
              <span className="inline-flex items-center gap-2"><Toggle checked={on} disabled={locked} onChange={setOn} label={i18nT('pages.overview.mcpTab.kirocrew')} /> {i18nT('pages.overview.mcpTab.kirocrew')}</span>
            </div>
          )}
        </fieldset>

        {blocked && <McpPolicyNote className="mt-3" />}
        {/* No hand-off: what failed to save is still in the form above. */}
        <ErrorNotice className="mt-3" message={message} testId="mcp-own-save-error" />
        {notApplied && <AgentSpecNotRewrittenNotice className="mt-3" askAgent={askAgent} />}
      </div>
    </Modal>
  )
}
