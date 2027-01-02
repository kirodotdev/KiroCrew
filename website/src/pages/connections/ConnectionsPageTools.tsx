/** A connection's tools: one choice per tool, so "may it run" and "does it ask
 *  first" are never two separate switches. */
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api } from '../../api/client'
import AgentSpecNotRewrittenNotice from '../../components/AgentSpecNotRewrittenNotice'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { NativeSelect } from '../../components/ui/native-select'
import { fmtNumber } from '../../i18n/format'
import { reportForError } from '../../utils/errorReport'
import type { ConnectionServerRow } from './connectionsPageApi'
import { McpToolOffInFile } from '../overview/McpDisabledWhere'
import { listedNoTools } from '../overview/mcpServerModel'
import { McpLaterTools, ToolAskLocked, revokeToolGrant, toolGrantErrorText, toolGrantRef, toolGrantState, toolGrantsKey, toolGrantsNote, useToolGrants } from '../overview/McpToolAlwaysAllow'

type ToolChoice = 'always' | 'ask' | 'off'

/** Tools listed before "Show all": enough to see what a connection does. */
const FIRST_TOOLS = 6

export function ConnectionTools({ server }: { server: ConnectionServerRow }) {
  const { t } = useTranslation()
  const [all, setAll] = useState(false)
  const { data: grants, error: grantsError } = useToolGrants(server.name)
  const tools = server.tools ?? []
  if (!tools.length && !listedNoTools(server)) return null
  // A teammate writes a tool grant as the owner does (no owner-only row covers it).
  const refusal = toolGrantsNote(grants)
  const shown = all ? tools : tools.slice(0, FIRST_TOOLS)
  return (
    <section aria-label={t('pages.connectionsPage.tools')}>
      <h4 className="mb-1.5 mt-0 text-[13px] font-semibold text-text-strong">
        {t('pages.connectionsPage.tools')} <span className="ml-1 font-normal text-muted">{fmtNumber(tools.length)}</span>
      </h4>
      {refusal && <p className="mb-1.5 mt-0 text-[12px] text-muted">{refusal}</p>}
      {/* No hand-off: an unsaved setup draft on this page would be lost. */}
      {grantsError && <ErrorNotice variant="inline" className="mb-1.5" message={grantsError.message} report={reportForError(grantsError)} />}
      {/* No hand-off: an unsaved setup draft on this page would be lost. */}
      <McpLaterTools server={server.name} noTools={!tools.length} locked={server.enabled === false} handOff={false} />
      {tools.length > 0 && <div className="overflow-hidden rounded-lg border border-border">
        {shown.map(tool => <ToolRow key={tool} server={server} tool={tool} />)}
        {!all && tools.length > shown.length && (
          <Btn onClick={() => setAll(true)} className="w-full rounded-none border-0 border-t border-border bg-transparent px-3 py-2 text-[12px] text-accent">
            {t('pages.connectionsPage.show_all', { value: fmtNumber(tools.length) })}
          </Btn>
        )}
      </div>}
    </section>
  )
}

interface ToolApplied {
  rebuild?: { ok?: boolean }
  results?: { error?: string; actions?: { tools_rejected?: unknown } }[]
}

/** Turn one tool on or off in the connection's own entry, with every scope left as
 *  it is. False when it is saved but new chats do not follow it yet. */
async function applyTool(server: string, tool: string, on: boolean): Promise<boolean> {
  const applied = await api.mcpApply([{ name: server, toolOverrides: { [tool]: on } }]) as ToolApplied | undefined
  const result = applied?.results?.[0]
  // The gateway answers 200 for a change it refused.
  if (result?.error) throw new Error(result.error)
  if (result?.actions?.tools_rejected) throw new Error(String(result.actions.tools_rejected))
  return applied?.rebuild?.ok !== false
}

function ToolRow({ server, tool }: { server: ConnectionServerRow; tool: string }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { data } = useToolGrants(server.name)
  const ref = toolGrantRef(server.name, tool)
  const off = !!server.disabledTools?.includes(tool)
  const offInFile = !!server.disabledToolsShared?.includes(tool)
  const { granted, onlyListed, canAsk } = toolGrantState(data, server.name, tool)
  const current: ToolChoice = off ? 'off' : granted ? 'always' : 'ask'
  const set = useMutation({
    mutationFn: async (next: ToolChoice) => {
      // The permission goes first when it is taken away and last when it is given,
      // so a half-done change never leaves a tool freer than the user asked.
      // Ask reads the permissions again and stops where one is left: one given in another
      // tab, or by another setting, would let the tool run without asking.
      if (next === 'ask') await revokeToolGrant(server.name, tool)
      else if (next === 'off' && canAsk && onlyListed) await api.mcpToolGrantSet(ref, false)
      const followed = (next === 'off') === off || await applyTool(server.name, tool, next !== 'off')
      if (!granted && next === 'always') await api.mcpToolGrantSet(ref, true)
      return followed
    },
    onSettled: () => Promise.all([
      queryClient.invalidateQueries({ queryKey: ['mcp-servers'] }),
      queryClient.invalidateQueries({ queryKey: toolGrantsKey(server.name) }),
    ]),
  })
  return (
    <div className="border-t border-border px-3 py-1.5 first:border-t-0">
      <div className="flex items-center justify-between gap-3">
        <code className="min-w-0 truncate font-mono text-[12px] text-text" title={tool}>{tool}</code>
        {granted && !canAsk && <ToolAskLocked data={data} />}
        <NativeSelect
          aria-label={t('pages.connectionsPage.approval_for', { tool })}
          value={set.isPending ? set.variables : current}
          busy={set.isPending}
          aria-disabled={set.isPending || undefined}
          aria-busy={set.isPending || undefined}
          onChange={event => { if (!set.isPending) set.mutate(event.target.value as ToolChoice) }}
          wrapperStyle={{ flexShrink: 0 }}
          variant="compact"
        >
          <option value="always" disabled={offInFile || (!granted && (!ref || !data || !!data.refusal))}>{t('pages.connectionsPage.tool_always')}</option>
          {/* A tool that is off can still hold an Always allow. While the list of
              those is not read, On with "ask" could let it run without asking. */}
          <option value="ask" disabled={offInFile || (granted && !canAsk) || (off && !data)}>{t('pages.connectionsPage.tool_ask')}</option>
          <option value="off">{t('pages.connectionsPage.tool_off')}</option>
        </NativeSelect>
      </div>
      {offInFile && <McpToolOffInFile />}
      {/* No hand-off: an unsaved setup draft on this page would be lost. */}
      {set.isError && (
        <ErrorNotice variant="inline" message={toolGrantErrorText(set.error, server.name, t('pages.connectionsPage.tool_change_failed', { tool }))} report={reportForError(set.error)} className="mt-1" />
      )}
      {set.data === false && <AgentSpecNotRewrittenNotice askAgent={false} className="mt-1" />}
    </div>
  )
}
