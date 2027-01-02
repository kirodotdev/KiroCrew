import { useId, useState, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import type { McpToolGrants } from '../../api/client/mcp'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { NativeSelect } from '../../components/ui/native-select'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'
import { refusalText } from '../../utils/toolGrantRefusal'
import { useMcpHandoffHint, useMcpHandoffWouldLoseEdits } from '../connections/mcpStagedEditsContext'
import { McpToolOffInFile } from './McpDisabledWhere'
import { McpLaterTools, McpToolGrantsNote, ToolAskLocked, revokeToolGrant, toolGrantErrorText, toolGrantRef, toolGrantState, toolGrantsKey, toolGrantsPrefix, useToolGrants } from './McpToolAlwaysAllow'

/** What one tool does when a chat calls it. */
type ToolRule = 'always' | 'ask' | 'off'

/** Tools shown before "Show all", so a server with 90 tools does not push the
 *  rest of the page away. */
const FIRST_TOOLS = 8

/**
 * A server's tools, one line each with the one choice there is to make: run it
 * without asking, ask first, or turn it off.
 *
 * The choice writes to two places, because they are two different things on disk.
 * Off is part of the server's setup, so it is staged with the page's other
 * switches and lands with Apply. Always allow is the same `@server/tool` grant an
 * approval card records, so it lands at once, as it does from a card. A server added
 * on this page runs its tools without asking, so they read Always allow too, and Ask
 * takes that away for the one tool. Whether a
 * grant may be given at all is the gateway's answer (`refusal`), said once above
 * the list.
 */
export default function McpToolsPanel({ server, tools, disabledTools, offInFile, pendingTools, locked, notice, onToggleTool }: {
  server: string
  tools: string[]
  disabledTools: string[]
  /** Those of them that the Kiro CLI config file switches off. */
  offInFile: string[]
  /** Staged tool switches for this server, by tool, until Apply. */
  pendingTools: Record<string, boolean> | undefined
  /** The server is off or blocked: its tools reach no chat, so nothing here changes. */
  locked: boolean
  /** What turning one tool off costs on this harness, read before any choice. */
  notice: ReactNode
  onToggleTool: (tool: string, enabled: boolean) => void
}) {
  const [all, setAll] = useState(false)
  const headingId = useId()
  // A staged tool stays in view when the list is short, or Apply would be about
  // a choice that is not on the screen.
  const shown = all ? tools : tools.filter((t, i) => i < FIRST_TOOLS || pendingTools?.[t] !== undefined)
  return (
    <section data-testid="mcp-tools-panel" aria-labelledby={headingId}>
      <h4 id={headingId} className="m-0 mb-1.5 text-[13px] font-semibold text-text-strong">
        {i18nT('pages.mcpServers.tools')} <span className="ml-1 font-normal text-muted">{fmtNumber(tools.length)}</span>
      </h4>
      {tools.length > 0 && notice}
      <McpToolGrantsNote server={server} />
      <McpLaterTools server={server} noTools={!tools.length} locked={locked} />
      {tools.length > 0 && <div className="overflow-hidden rounded-lg border border-border">
        {shown.map(t => (
          <ToolLine
            key={t}
            server={server}
            tool={t}
            enabled={pendingTools?.[t] ?? !disabledTools.includes(t)}
            offInFile={offInFile.includes(t)}
            staged={pendingTools?.[t] !== undefined}
            locked={locked}
            onToggle={enabled => onToggleTool(t, enabled)}
          />
        ))}
        {shown.length < tools.length && (
          <Btn className="w-full justify-start rounded-none border-0 border-t border-border text-accent" onClick={() => setAll(true)}>
            {i18nT('pages.mcpServers.show_all_tools', { n: fmtNumber(tools.length) })}
          </Btn>
        )}
      </div>}
    </section>
  )
}

function ToolLine({ server, tool, enabled, offInFile, staged, locked, onToggle }: {
  server: string
  tool: string
  enabled: boolean
  offInFile: boolean
  staged: boolean
  locked: boolean
  onToggle: (enabled: boolean) => void
}) {
  const qc = useQueryClient()
  const { data, isLoading } = useToolGrants(server)
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  const ref = toolGrantRef(server, tool)
  const { granted, canAsk } = toolGrantState(data, server, tool)
  // A teammate writes a tool grant as the owner does (no owner-only row covers it).
  const refusal = refusalText(data?.refusal)
  // A grant that exists can be taken back even where a new one is refused; a list
  // another file owns cannot be changed from here either way.
  const canGrant = !!data && (granted || (!!ref && !refusal))
  const grant = useMutation({
    mutationFn: ({ next }: { next: boolean; thenOn?: boolean }) => next ? api.mcpToolGrantSet(ref, true) : revokeToolGrant(server, tool),
    // `thenOn` is staged here and not where the choice is made: details closed before the
    // answer take this line with them, and only what is said here still runs.
    onSuccess: (snap: McpToolGrants | undefined, { thenOn }) => {
      if (snap) qc.setQueryData(toolGrantsKey(server), snap)
      if (thenOn) onToggle(true)
    },
    // Every copy re-reads after each write; the last read sees them all.
    onSettled: () => qc.invalidateQueries({ queryKey: toolGrantsPrefix }),
  })
  // Until its grants are read, a tool that is on may run without asking or may not.
  const rule: ToolRule | 'unread' = !enabled ? 'off' : granted ? 'always' : data ? 'ask' : 'unread'
  const choose = (next: ToolRule) => {
    if (next === rule || grant.isPending) return
    if (next === 'off') { onToggle(false); return }
    // Ask must not turn a tool on while it can still run without asking, so there the
    // grant goes first.
    if (next === 'ask') { grant.mutate({ next: false, thenOn: !enabled }); return }
    if (!enabled) onToggle(true)
    if (next === 'always' && !granted) grant.mutate({ next: true })
  }
  return (
    <div className="border-t border-border px-3 py-1.5 first:border-t-0" data-tool={tool} data-staged={staged ? 'true' : undefined}>
      <div className="flex items-center justify-between gap-3">
        <code className={`min-w-0 break-all font-mono text-[12px] ${enabled ? 'text-text' : 'text-muted'}`}>{tool}</code>
        {granted && !canAsk && <ToolAskLocked data={data} />}
        <div className={staged ? 'rounded-md ring-1 ring-warn' : undefined}>
          <NativeSelect
            aria-label={i18nT('pages.mcpServers.tool_rule_for', { tool })}
            value={rule}
            disabled={locked}
            busy={grant.isPending}
            aria-busy={grant.isPending || undefined}
            onChange={e => choose(e.target.value as ToolRule)}
            variant="compact"
          >
            {rule === 'unread' && <option value="unread" disabled>{isLoading ? i18nT('pages.mcpServers.status_checking') : i18nT('pages.mcpServers.tool_unread')}</option>}
            <option value="always" disabled={!canGrant || offInFile}>{i18nT('pages.mcpServers.tool_always')}</option>
            <option value="ask" disabled={(granted && !canAsk) || !data || offInFile}>{i18nT('pages.mcpServers.tool_ask')}</option>
            <option value="off">{i18nT('pages.mcpServers.tool_off')}</option>
          </NativeSelect>
        </div>
      </div>
      {offInFile && <McpToolOffInFile />}
      {!enabled && granted && (
        <p className="m-0 mt-0.5 text-[12px] text-muted">{i18nT('pages.mcpServers.tool_off_keeps_always')}</p>
      )}
      {grant.isError && (
        // No hand-off while edits are staged: navigating away would discard them.
        <ErrorNotice variant="inline" message={toolGrantErrorText(grant.error, server, i18nT('pages.overview.mcpTab.always_allow_failed'))} report={reportForError(grant.error)} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} />
      )}
    </div>
  )
}
