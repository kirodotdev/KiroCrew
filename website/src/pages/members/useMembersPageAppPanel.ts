/** MCP Apps in the Bots page's side panel (`dashboard.mcp_app_panel`, opt-in):
 *  the chat page's rule for the open Bot's thread. A new render opens its own
 *  tab once, and the control in the chat brings a closed tab back. */
import { useCallback, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import { claimAppAutoOpen, placeAppInline, type usePanelTabs } from '../../hooks/usePanelTabs'
import { i18nT } from '../../i18n/t'
import { mcpAppTabTitle, type McpAppRenderPayload } from '../../lib/mcpAppSrcdoc'
import { useAppSelector, useAppStore } from '../../store'
import { mcpAppKey } from '../../store/chatSlice'

const NO_APPS: readonly McpAppRenderPayload[] = []

export function useMembersPageAppPanel({ slot, hold, openApp, reveal }: {
  /** The confirmed thread's slot; empty while there is none. */
  slot: string
  /** The page shows the chat read only, or does not know its view yet: a new
   *  app waits, unopened, until this ends, since opening it runs it. */
  hold: boolean
  openApp: ReturnType<typeof usePanelTabs>['openApp']
  /** Bring the side panel on screen. */
  reveal: () => void
}) {
  const { data, isError } = useQuery<{ mcp_app_panel?: boolean }>({
    queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000,
  })
  // The setting alone: a thread being confirmed again must not run its app in the chat too.
  // Until the first read settles no app starts anywhere, or it would run inline and again in the panel.
  const appInPanel: boolean | 'pending' = data || isError ? data?.mcp_app_panel === true : 'pending'
  const store = useAppStore()
  const apps = useAppSelector(s => {
    if (!slot || !s.chat.mcpApps) return NO_APPS
    const prefix = mcpAppKey(slot, '')
    return Object.entries(s.chat.mcpApps).filter(([k]) => k.startsWith(prefix)).map(([, app]) => app)
  }, (a, b) => a.length === b.length && a.every((app, i) => app === b[i]))

  const open = useCallback((id: string, automatic: boolean) => {
    const payload = store.getState().chat.mcpApps?.[mcpAppKey(slot, id)]
    openApp(id, mcpAppTabTitle(payload, i18nT('pages.chatPage.mcp_app_tab_title')), slot, { automatic, spoolId: payload?.spool_id })
    reveal()
  }, [store, slot, openApp, reveal])

  useEffect(() => {
    if (appInPanel === 'pending' || hold) return
    // An app placed in the chat spends its claim too: turning the setting on later does not move it.
    // Claimed by render, so a later app under the same call ID opens again.
    for (const app of apps) {
      if (!claimAppAutoOpen(slot, app.spool_id)) continue
      if (appInPanel) open(app.tool_call_id, true)
      else placeAppInline(app.spool_id)
    }
  }, [appInPanel, hold, slot, apps, open])

  const revealAppInPanel = useCallback((id: string) => open(id, false), [open])
  // The setting was never read, and this thread has an app it would place.
  const settingUnread = isError && !data && apps.length > 0
  // The panel binds only a confirmed thread, so until then the control cannot open one.
  // `startSlot`: a tab that outlived its frame (a visit to Settings) starts it again only for this chat.
  return { appInPanel, settingUnread, revealAppInPanel: slot ? revealAppInPanel : undefined, startSlot: hold ? '' : slot }
}
