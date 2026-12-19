import { AlertTriangle, X, Zap } from 'lucide-react'

import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'

/** The MCP Servers banner for staged changes: how many, and Apply or Discard. */
export default function McpPendingChangesBanner({ count, applying, onApply, onDiscard }: {
  count: number
  applying: boolean
  onApply: () => void
  onDiscard: () => void
}) {
  return (
    <div className="mb-3 p-3 rounded border border-[var(--warn)] bg-warn/20 flex items-center justify-between">
      <div className="text-[13px] text-[var(--warn)]">
        <AlertTriangle className="lucide-inline" /> {i18nT('pages.overview.mcpTab.pending_change', { count })}
        <span className="ml-2 text-muted">{i18nT('pages.overview.mcpTab.apply_commits_to_kirocrew_mcp_json_provider_glob')}</span>
      </div>
      {/* The stock Btn is transparent, so on the warn tint it has no edge until hovered. */}
      <div className="flex gap-2">
        <Btn onClick={onApply} disabled={applying} className="border-border-strong bg-bg-elevated">
          {applying ? <><Zap className="lucide-inline animate-pulse" /> {i18nT('pages.overview.mcpTab.applying')}</> : <><Zap className="lucide-inline" /> {i18nT('pages.overview.mcpTab.apply')}</>}
        </Btn>
        <Btn onClick={onDiscard} disabled={applying} className="border-border-strong bg-bg-elevated"><X className="lucide-inline" /> {i18nT('pages.overview.mcpTab.discard')}</Btn>
      </div>
    </div>
  )
}
