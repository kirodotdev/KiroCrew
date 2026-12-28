import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { useId, useState } from 'react'
import { flushSync } from 'react-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import type { McpToolGrants } from '../../api/client/mcp'
import ErrorNotice from '../../components/ErrorNotice'
import { Toggle } from '../../components/ui'
import type { McpServer } from '../../types'
import { fmtNumber } from '../../i18n/format'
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

const toolGrantsPrefix = ['mcp-tool-grants']
export const toolGrantsKey = (server: string) => [...toolGrantsPrefix, server]

export function useToolGrants(server: string) {
  return useQuery({ queryKey: toolGrantsKey(server), queryFn: () => api.mcpToolGrants(server) })
}

/** The one line above a server's tools when its tools cannot be always allowed. */
export function McpToolGrantsNote({ server }: { server: string }) {
  const { data, error } = useToolGrants(server)
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  const text = refusalText(data?.refusal)
  if (error) return (
    // No hand-off: navigating away would discard the MCP list's staged scope/tool edits.
    <ErrorNotice variant="inline" message={error.message} report={reportForError(error)} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} />
  )
  if (!text) return null
  return <div className="text-[12px] text-muted mb-1" data-testid="mcp-always-allow-refusal">{text}</div>
}

/** How many of the listed tools are always allowed, so the open list says it
 *  without reading every switch. It counts only tools that show a switch (a
 *  name that forms an exact grant), and says nothing until the grants have
 *  loaded, or when a refusal disables every switch and none is on. */
export function McpToolGrantsCount({ server, tools }: { server: string; tools: string[] }) {
  const { data } = useToolGrants(server)
  if (!data) return null
  const granted = new Set(data.grants.map(g => g.ref.toLowerCase()))
  const refs = tools.map(t => toolGrantRef(server, t)).filter(Boolean)
  const on = refs.filter(ref => granted.has(ref.toLowerCase())).length
  if (!refs.length || (refusalText(data.refusal) && on === 0)) return null
  return (
    <div className="text-[12px] text-muted mb-1" data-testid="mcp-always-allow-count">
      {i18nT('pages.overview.mcpTab.always_allow_on_count', { on: fmtNumber(on), total: fmtNumber(refs.length) })}
    </div>
  )
}

export default function McpToolAlwaysAllow({ server, tool, toolOff }: { server: string; tool: string; toolOff?: boolean }) {
  const qc = useQueryClient()
  const descriptionId = useId()
  const { data } = useToolGrants(server)
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  const ref = toolGrantRef(server, tool)
  const on = !!ref && !!data?.grants.some(g => g.ref.toLowerCase() === ref.toLowerCase())
  const held = useOwnerOnlyAction('security_policy.write')
  const refusal = held ? i18nT('sharedCrew.owner_only') : refusalText(data?.refusal)
  const set = useMutation({
    mutationFn: (next: boolean) => api.mcpToolGrantSet(ref, next),
    onSuccess: (snap: McpToolGrants) => { qc.setQueryData(toolGrantsKey(server), snap) },
    // Every copy re-reads after each write; the last read sees them all.
    onSettled: () => qc.invalidateQueries({ queryKey: toolGrantsPrefix }),
  })
  // An off tool shows its switch only while granted, and keeps it once pressed, so the focus stays.
  if (!ref || (toolOff && !on && set.isIdle)) return null
  // Existing base grants stay removable; an overlay-owned list cannot be changed here.
  const refused = held || (!!refusal && (!on || data?.refusal === 'set_elsewhere'))
  const description = refused ? refusal : i18nT(on ? 'pages.overview.mcpTab.always_allow_undo' : 'pages.overview.mcpTab.always_allow_hint')
  // `contents`: the switch sits in the tool's own grid cell beside the tool name,
  // and the hint and error take the cell's full width under both.
  return (
    <span className="contents">
      {/* Hover names an off switch, which shows no words. */}
      <span className="inline-flex items-center gap-2" title={on ? undefined : i18nT('pages.overview.mcpTab.always_allow')}>
        <Toggle
          checked={on}
          disabled={!data || refused}
          busy={set.isPending}
          label={i18nT('pages.overview.mcpTab.always_allow')}
          describedBy={descriptionId}
          onChange={next => set.mutate(next)}
        />
        {/* The words show only beside a switch that is on, so on and off read
            apart without comparing knobs; the switch keeps its name either way.
            Their slot is kept when off, so turning one on never moves it. */}
        <span className={`text-[12px] text-text ${on ? '' : 'invisible'}`}>{i18nT('pages.overview.mcpTab.always_allow')}</span>
        {/* The tool's own state, apart from the grant's name. */}
        {toolOff ? <span className="text-[12px] text-muted">{i18nT('pages.overview.mcpTab.always_allow_tool_off')}</span> : null}
      </span>
      <span id={descriptionId} className={on && !refused ? 'col-span-2 text-[12px] text-muted' : 'sr-only'}>{description}</span>
      {/* No hand-off: navigating away would discard the MCP list's staged scope/tool edits. */}
      {set.isError ? <span className="col-span-2"><ErrorNotice variant="inline" message={i18nT('pages.overview.mcpTab.always_allow_failed')} report={reportForError(set.error)} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} /></span> : null}
    </span>
  )
}

/** Every Always allow grant the page offers no switch for: a server whose tools it
 *  cannot list, a tool its list does not show, a server that is off, a server with
 *  no row (a project's own MCP config). A tool that is off keeps its switch in its
 *  tool list. Each switch only turns its grant off: one turned on here would not
 *  be bound to the launches the card's grant was given for. */
export function McpOtherToolGrants({ servers, listsTools }: {
  /** Every server row, unfiltered; undefined until the list has loaded. */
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
    .map(t => toolGrantRef(s.name, t).toLowerCase())))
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
  const held = useOwnerOnlyAction('security_policy.write')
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
  const code = apiErrorCode(off.error)
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] content-start items-center gap-x-2 gap-y-0.5 min-w-0">
      <code id={refId} className="text-[12px] font-mono break-all">{grantRef}</code>
      <span className="inline-flex items-center gap-2">
        <Toggle
          checked={granted}
          disabled={!granted || held}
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
        message={code === 'set_elsewhere' ? refusalText(code) : i18nT('pages.overview.mcpTab.always_allow_failed')}
        report={reportForError(off.error)}
        askAgent={!handoffWouldLoseEdits}
        handoffHint={handoffHint}
      /></span> : null}
    </div>
  )
}
