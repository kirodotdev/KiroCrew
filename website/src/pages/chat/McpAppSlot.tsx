import { AppWindow, PanelRight } from 'lucide-react'
import McpAppFrame from '../../components/McpAppFrame'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import type { McpAppRenderPayload } from '../../lib/mcpAppSrcdoc'

/** A tool call's MCP App (SEP-1865), below the call's row. Presence is driven by
 *  the `mcp_app_render` WS event stored in chat.mcpApps. A Bot's chat, which
 *  draws no tool rows, draws this alone (`crewmateLiveCards`). */
export default function McpAppSlot({ payload, notice, server, toolCallId, appInPanel, onOpenApp, fitView }: {
  payload?: McpAppRenderPayload
  /** The call made an app and this row speaks for it when the app is gone. */
  notice: boolean
  /** The app's server, from the row's own persisted meta. */
  server: string
  toolCallId?: string
  appInPanel?: boolean
  onOpenApp?: (toolCallId: string) => void
  /** `McpAppFrame`'s own. */
  fitView?: boolean
}) {
  /* With dashboard.mcp_app_panel on, the app is hosted by its own side-panel
     tab instead of here. The bubble keeps a compact affordance: a
     historical transcript has no live panel, and an empty gap where a
     diagram used to be reads as a broken render. Clicking it re-focuses —
     or re-creates — the tab, which is the route back after the user closes
     it, since auto-open does not re-open a tab they dismissed. */
  if (payload && appInPanel) {
    return (
      <Btn
        type="button"
        disabled={!onOpenApp}
        onClick={() => { if (toolCallId) onOpenApp?.(toolCallId) }}
        className="mt-1.5 flex items-center gap-2 px-1.5 py-0.5 -ml-1.5 rounded text-[12px] leading-5 text-muted hover:text-text hover:bg-bg-hover bg-transparent border-none cursor-pointer transition-colors focus-ring-accent"
      >
        <PanelRight size={13} aria-hidden />
        <span>{i18nT('pages.chat.toolCallLine.opened_in_the_side_panel')}</span>
      </Btn>
    )
  }
  if (payload) return <McpAppFrame payload={payload} fitView={fitView} />
  if (!notice) return null
  /* The app this call produced is not on screen. Say so where the frame
     would have been: the tool's own text survives a reload and can
     describe a diagram the reader cannot see, and an unmarked gap gives
     them no way to tell a degraded view from a turn that was only ever
     text. The copy names the outcome and the way back rather than the
     cause, because the causes differ (reload, eviction, a guest socket,
     an unattended run) while the remedy is one: ask the agent again.
     Plain content rather than an ErrorNotice -- nothing failed, and this
     is the designed lifecycle. */
  return (
    <div className="mt-1.5 flex items-center gap-2 px-1.5 py-0.5 -ml-1.5 text-[12px] leading-5 text-muted">
      <AppWindow size={13} aria-hidden />
      {/* Name the app when the ROW knows which one it was: the row's own
          persisted `meta.mcp_server` (`_tool_identity_fields`), never the tool
          log's, which a reused `tool_call_id` can point at a newer call's
          server. The backend omits the field when it has no identity, and the
          generic string covers exactly that case. */}
      <span>{server
        ? i18nT('pages.chat.toolCallLine.app_not_viewable_here_named', { server })
        : i18nT('pages.chat.toolCallLine.app_not_viewable_here')}</span>
    </div>
  )
}
