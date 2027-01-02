import { useId, useState } from 'react'
import { flushSync } from 'react-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Lock } from 'lucide-react'
import { api } from '../../api/client'
import { apiErrorCode, apiErrorField } from '../../api/apiError'
import type { McpToolGrants } from '../../api/client/mcp'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { Toggle } from '../../components/ui'
import type { McpServer } from '../../types'
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { refusalText } from '../../utils/toolGrantRefusal'
import { reportForError } from '../../utils/errorReport'
import { useMcpHandoffHint, useMcpHandoffWouldLoseEdits } from '../connections/mcpStagedEditsContext'

/** Per-tool "Always allow" on a server's tool list. The same `@server/tool` grant
 *  an approval card's "Always allow this tool" records, so both show and revoke
 *  one list. The server decides eligibility: its `refusal` code disables every
 *  toggle of that server and names why, in the note above the list. */

/** Server and tool names a grant can name exactly: no wildcard, no `/`. */
export function toolGrantRef(server: string, tool: string): string {
  const exact = (name: string) => !!name && !['*', '?', '[', '/'].some(ch => name.includes(ch)) && name.trim() === name
  return exact(server) && exact(tool) ? `@${server}/${tool}` : ''
}

export const toolGrantsPrefix = ['mcp-tool-grants']
export const toolGrantsKey = (server: string) => [...toolGrantsPrefix, server]

export function useToolGrants(server: string) {
  return useQuery({ queryKey: toolGrantsKey(server), queryFn: () => api.mcpToolGrants(server) })
}

/** How one tool stands: the one reading of the answer both tool lists use, so neither
 *  says Ask for a tool that runs without asking. */
export function toolGrantState(data: McpToolGrants | undefined, server: string, tool: string) {
  const ref = toolGrantRef(server, tool)
  const listed = !!ref && !!data?.grants.some(grant => grant.ref.toLowerCase() === ref.toLowerCase())
  const byAgent = !!data?.agentAllows?.some(pattern => allows(pattern, tool))
  return {
    granted: listed || byAgent,
    /** Only the grant list allows it, not the default agent or another setting. */
    onlyListed: listed && !byAgent,
    /** Whether Ask can take the grant away. */
    canAsk: !!ref && (listed ? data?.refusal !== 'set_elsewhere' : !data?.askRefusal && !data?.askLocked?.some(pattern => allows(pattern, tool))),
  }
}

function allows(pattern: string, tool: string): boolean {
  const parts = pattern.split('*').map(part => part.replace(/[\\.+?^${}()|[\]]/g, '\\$&'))
  return new RegExp(`^${parts.join('.*')}$`, 's').test(tool)
}

/** Why Ask is not on offer for the locked tools, with the file or setting that keeps it
 *  off where there is one to change. */
function askLockedText(data: McpToolGrants | undefined): string {
  if (data?.askLockedBy?.length) return i18nT('pages.overview.mcpTab.ask_refused_by_source', { source: fmtList(data.askLockedBy) })
  return refusalText(data?.askRefusal || (data?.askLocked?.length ? 'allowed_elsewhere' : ''))
}

/** The line above a tool list: why Ask is not on offer for its locked tools, and why
 *  Always allow is not, which says nothing where every tool is allowed already. */
export function toolGrantsNote(data: McpToolGrants | undefined): string {
  return [askLockedText(data), data?.askRefusal && data.agentAllows?.includes('*') ? '' : refusalText(data?.refusal)].filter(Boolean).join(' ')
}

/** The mark on a tool whose Ask is not on offer, readable before its choice is opened. */
export function ToolAskLocked({ data }: { data: McpToolGrants | undefined }) {
  const why = askLockedText(data) || refusalText(data?.refusal)
  return (
    <span title={why} className="ml-auto inline-flex shrink-0 items-center gap-1 text-[12px] text-muted" data-testid="mcp-tool-ask-locked">
      <Lock className="lucide-inline" aria-hidden />{i18nT('pages.overview.mcpTab.ask_locked')}
    </span>
  )
}

/** The saved grant is gone and the tool still runs without asking: its message says why. */
class ToolStillAllowed extends Error {}

/** What a failed grant change on *server* says: its reason when trying again cannot help. */
export function toolGrantErrorText(error: unknown, server: string, otherwise: string): string {
  if (error instanceof ToolStillAllowed) return error.message
  const code = apiErrorCode(error)
  return code === 'set_elsewhere' || code === 'allowed_elsewhere' || code === 'no_tool_list' || code === 'no_tools_now' || code === 'new_chat_first' || code === 'tool_name_not_kept'
    ? refusalText(code, server, apiErrorField(error, 'tools')) : otherwise
}

/** Take a tool's Always allow away, going by what the gateway holds now: another tab
 *  can have given one since this page read them. Asked past the query cache, which would
 *  join a read that started before the press. Rejects when the answer is not known, and
 *  when another setting still lets the tool run without asking. */
export async function revokeToolGrant(server: string, tool: string): Promise<McpToolGrants | undefined> {
  const ref = toolGrantRef(server, tool)
  if (!ref) return undefined
  const held = await api.mcpToolGrants(server)
  if (!toolGrantState(held, server, tool).granted) return held
  const left = await api.mcpToolGrantSet(ref, false)
  if (toolGrantState(left, server, tool).granted) throw new ToolStillAllowed(askLockedText(left) || refusalText('allowed_elsewhere'))
  return left
}

/** The one line above a server's tools when its tools cannot be always allowed. */
export function McpToolGrantsNote({ server }: { server: string }) {
  const { data, error } = useToolGrants(server)
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  // A teammate writes a tool grant as the owner does (no owner-only row covers it).
  const text = toolGrantsNote(data)
  if (error) return (
    // No hand-off: navigating away would discard the MCP list's staged scope/tool edits.
    <ErrorNotice variant="inline" message={error.message} report={reportForError(error)} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} />
  )
  if (!text) return null
  return <div className="text-[12px] text-muted mb-1" data-testid="mcp-always-allow-refusal">{text}</div>
}

/** Whether a tool the server gains later asks first, above its tool list. The tools it has
 *  now keep their rules. The switch shows only where the gateway says this page decides
 *  it, the note about damaged choices always. */
export function McpLaterTools({ server, noTools = false, locked = false, handOff = true }: {
  server: string
  /** The last check listed none, so there are no rules below to keep. */
  noTools?: boolean
  locked?: boolean
  /** Off where leaving the page would lose a draft it cannot see. */
  handOff?: boolean
}) {
  const id = useId()
  const exceptId = useId()
  const qc = useQueryClient()
  const { data } = useToolGrants(server)
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  const save = useMutation({
    mutationFn: (ask: boolean) => api.mcpToolGrantsLater(server, ask),
    onSuccess: snap => qc.setQueryData(toolGrantsKey(server), snap),
    onSettled: () => qc.invalidateQueries({ queryKey: toolGrantsPrefix }),
  })
  const offered = typeof data?.askLater === 'boolean'
  if (!data || (!offered && !data.choicesUnreadable)) return null
  const label = i18nT('pages.overview.mcpTab.ask_later')
  const named = (data.laterAllowedBy ?? []).map(pattern => {
    const but = data.laterAllowedBut?.[pattern]
    return but?.length ? i18nT('pages.overview.mcpTab.ask_later_pattern_but', { pattern, but: fmtList(but) }) : pattern
  })
  const except = data.askLater && named.length
    ? i18nT('pages.overview.mcpTab.ask_later_except', { patterns: fmtList(named), setting: fmtList(data.laterAllowedIn ?? []) }) : ''
  const unreadable = [i18nT('pages.overview.mcpTab.choices_unreadable'), offered && !locked && i18nT('pages.overview.mcpTab.choices_unreadable_fix', { label })].filter(Boolean).join(' ')
  return (
    <div className="mb-1.5" data-testid="mcp-later-tools">
      {data.choicesUnreadable && <ErrorNotice variant="inline" className="mb-1" message={unreadable} askAgent={handOff && !handoffWouldLoseEdits} handoffHint={handoffHint} />}
      {offered && <div className="flex items-center justify-between gap-3">
        <span className="flex items-center gap-1">
          <label htmlFor={id} className="text-[13px] text-text">{label}</label>
          {/* Not over choices that cannot be read: turning it on then makes the tools ask. */}
          {!data.choicesUnreadable && !noTools && <InfoTip placement="top" text={i18nT('pages.overview.mcpTab.ask_later_hint')} />}
        </span>
        <Toggle id={id} checked={!!data.askLater} disabled={locked} busy={save.isPending} describedBy={except ? exceptId : undefined} onChange={ask => save.mutate(ask)} />
      </div>}
      {except && <p id={exceptId} className="m-0 mt-0.5 text-[12px] text-muted">{except}</p>}
      {/* A choice that was saved, with only its answer lost, needs no second try. */}
      {save.isError && data.askLater !== save.variables && <ErrorNotice variant="inline" message={toolGrantErrorText(save.error, server, i18nT('pages.overview.mcpTab.ask_later_failed'))} report={reportForError(save.error)} askAgent={handOff && !handoffWouldLoseEdits} handoffHint={handoffHint} />}
    </div>
  )
}

/** Every Always allow grant the page offers no switch for: a server whose tools it
 *  cannot list, a tool its list does not show, a server that is off, a server with
 *  no row (a project's own MCP config), a tool that a config file keeps off. Any other
 *  tool that is off keeps its switch in its tool list. Each switch only turns its grant off: one turned on here would not
 *  be bound to the launches the card's grant was given for. */
export function McpOtherToolGrants({ servers, listsTools }: {
  /** Every server the page lists, before its search; undefined until the list has loaded.
   *  One that Connections shows instead is not in it, so its grants are listed here. */
  servers: McpServer[] | undefined
  /** The row's own test for showing its tool list (and so its switches). */
  listsTools: (s: McpServer) => boolean
}) {
  const headingId = useId()
  const { data, error } = useToolGrants('')
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  // A grant turned off here keeps its row, its switch now off, so the row (and the
  // focus on its switch) does not vanish under the press.
  const [turnedOff, setTurnedOff] = useState<readonly string[]>([])
  if (!servers || (!data && !error)) return null
  // No hand-off: navigating away would discard the MCP list's staged scope/tool edits.
  const notice = error ? <ErrorNotice variant="inline" message={error.message} report={reportForError(error)} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} /> : null
  const switched = new Set(servers.filter(s => s.enabled !== false && listsTools(s)).flatMap(s => (s.tools ?? [])
    .filter(t => !s.disabledToolsShared?.includes(t)).map(t => toolGrantRef(s.name, t).toLowerCase())))
  const rows = new Map(turnedOff.map(ref => [ref.toLowerCase(), { ref, granted: false }]))
  for (const g of data?.grants ?? []) rows.set(g.ref.toLowerCase(), { ref: g.ref, granted: true })
  // Sorted, so a row keeps its place when its grant goes.
  const shown = [...rows.entries()].filter(([key]) => !switched.has(key)).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
  // A failed read shows its notice; rows already loaded stay under it, so their switches still work.
  if (!shown.length) return notice && <div className="px-2.5 pt-3">{notice}</div>
  return (
    <div className="px-2.5 pt-3" data-testid="mcp-other-tool-grants" role="group" aria-labelledby={headingId}>
      <div id={headingId} className="text-[12px] text-text">{i18nT('pages.overview.mcpTab.always_allow_other')}</div>
      {notice}
      <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,18rem),1fr))] items-start gap-x-6 gap-y-1">
        {shown.map(([key, row]) => <McpOtherToolGrant key={key} grantRef={row.ref} granted={row.granted} onOff={ref => setTurnedOff(prev => [...prev, ref])} />)}
      </div>
    </div>
  )
}

function McpOtherToolGrant({ grantRef, granted, onOff }: { grantRef: string; granted: boolean; onOff: (ref: string) => void }) {
  const qc = useQueryClient()
  const refId = useId()
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  const off = useMutation({
    mutationFn: () => api.mcpToolGrantSet(grantRef, false),
    // The row is kept (flushSync) before the grant leaves the cache, so no render drops it.
    onSuccess: (snap: McpToolGrants) => {
      flushSync(() => onOff(grantRef))
      qc.setQueryData<McpToolGrants>(toolGrantsKey(''), old => old && { ...old, grants: snap.grants })
    },
    onSettled: () => qc.invalidateQueries({ queryKey: toolGrantsPrefix }),
  })
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] content-start items-center gap-x-2 gap-y-0.5 min-w-0">
      <code id={refId} className="text-[12px] font-mono break-all">{grantRef}</code>
      <span className="inline-flex items-center gap-2">
        <Toggle
          checked={granted}
          disabled={!granted}
          busy={off.isPending}
          label={i18nT('pages.overview.mcpTab.always_allow')}
          describedBy={refId}
          onChange={() => off.mutate()}
        />
        {/* As in a tool list: the words show only while on, their slot kept. */}
        <span className={`text-[12px] text-text ${granted ? '' : 'invisible'}`}>{i18nT('pages.overview.mcpTab.always_allow')}</span>
      </span>
      {/* No hand-off: navigating away would discard the MCP list's staged scope/tool edits. */}
      {off.isError ? <span className="col-span-2"><ErrorNotice
        variant="inline"
        message={toolGrantErrorText(off.error, grantRef.slice(1).split('/')[0], i18nT('pages.overview.mcpTab.always_allow_failed'))}
        report={reportForError(off.error)}
        askAgent={!handoffWouldLoseEdits}
        handoffHint={handoffHint}
      /></span> : null}
    </div>
  )
}
