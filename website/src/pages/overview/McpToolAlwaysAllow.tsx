import { useId, useState } from 'react'
import { flushSync } from 'react-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import type { McpToolGrants } from '../../api/client/mcp'
import ErrorNotice from '../../components/ErrorNotice'
import { Toggle } from '../../components/ui'
import type { McpServer } from '../../types'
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
    /** Only the grant list allows it, not the default agent. */
    onlyListed: listed && !byAgent,
    /** Whether Ask can take the grant away. */
    canAsk: !!ref && (listed ? data?.refusal !== 'set_elsewhere' : !data?.askRefusal),
  }
}

function allows(pattern: string, tool: string): boolean {
  const parts = pattern.split('*').map(part => part.replace(/[\\.+?^${}()|[\]]/g, '\\$&'))
  return new RegExp(`^${parts.join('.*')}$`, 's').test(tool)
}

/** The one reason above a tool list: why Ask, or else Always allow, is not on offer. */
export function toolGrantsNote(data: McpToolGrants | undefined): string {
  return refusalText(data?.askRefusal || data?.refusal)
}

/** What a failed grant change says: the server's reason when trying again cannot help. */
export function toolGrantErrorText(error: unknown, otherwise: string): string {
  const code = apiErrorCode(error)
  return code === 'set_elsewhere' || code === 'allowed_elsewhere' ? refusalText(code) : otherwise
}

/** Take a tool's Always allow away, going by what the gateway holds now: another tab
 *  can have given one since this page read them. Asked past the query cache, which would
 *  join a read that started before the press. Rejects when the answer is not known. */
export async function revokeToolGrant(server: string, tool: string): Promise<McpToolGrants | undefined> {
  const ref = toolGrantRef(server, tool)
  if (!ref) return undefined
  const held = await api.mcpToolGrants(server)
  return toolGrantState(held, server, tool).granted ? api.mcpToolGrantSet(ref, false) : held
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
        message={toolGrantErrorText(off.error, i18nT('pages.overview.mcpTab.always_allow_failed'))}
        report={reportForError(off.error)}
        askAgent={!handoffWouldLoseEdits}
        handoffHint={handoffHint}
      /></span> : null}
    </div>
  )
}
