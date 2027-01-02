import { lazy, Suspense, type ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { Plug, Server } from 'lucide-react'
import ErrorBoundary from '../../components/ErrorBoundary'
import { SettingsLearnMore } from '../../components/settings'
import { SettingsSubNav, type SubNavItem } from '../../components/SettingsSubNav'
import { parsePathSegments } from '../../components/subNavParams'
import { ContentSkeleton } from '../../components/ui'
import { useConnectionsUiEnabled, useConnectionsUiPending } from '../../hooks/useConnectionsUi'
import { i18nT } from '../../i18n/t'
import { CONNECTION_PROVIDER_PARAM, CONNECTIONS_HREF } from '../connections/connectionsLinks'

/** Lazy: each page (the cards and connect flow, the server list and sharing) is
 *  its own chunk, loaded when its sub page opens. */
const ConnectionsPage = lazy(() => import('../connections/ConnectionsPage'))
const McpSignInsSection = lazy(() => import('./McpSignInsSection').then(m => ({ default: m.McpSignInsSection })))
const McpPage = lazy(() => import('../McpPage'))

type ConnectionsMcpPage = 'connections' | 'mcp-servers'

/** Whether a link names something on the Connections page: one card
 *  (`?provider=`) or one of its settings (`?highlight=`). */
function namesConnection(search: string): boolean {
  const params = new URLSearchParams(search)
  return params.has(CONNECTION_PROVIDER_PARAM) || params.has('highlight')
}

/** A page's name, and where a search for that page lands (`settingId`). */
function PageHeading({ settingId, children }: { settingId: string; children: ReactNode }) {
  return <h2 data-setting-id={settingId} className="mb-3 text-base font-semibold text-text-strong">{children}</h2>
}

/**
 * Settings → Connections & MCP: the Connections page and the MCP Servers page,
 * each on its own sub page. MCP Servers is the page Customize → MCP Servers
 * shows, so both addresses manage the same list.
 *
 * Connections was the whole tab before (`/settings/connections?provider=...`).
 * A phone draws only the two-row list for an address that names no sub page, so
 * a link naming a card is sent on to Connections.
 */
export default function ConnectionsMcpPanel({ basePath }: { basePath: string }) {
  const { pathname, search, hash } = useLocation()
  // The `connections_ui` escape hatch: false empties the Connections page's gallery.
  const servicesEnabled = useConnectionsUiEnabled()
  // Until that config is read, the page cannot know which layout it has: the
  // OAuth-apps-only forms (off) or the gallery (on). Showing the off forms first
  // would drop a draft typed into them when the read flips the page to on.
  const servicesPending = useConnectionsUiPending()

  const [tab, sub] = parsePathSegments(basePath, pathname)
  if (tab === 'connections' && !sub && namesConnection(search)) {
    return <Navigate replace to={{ pathname: CONNECTIONS_HREF, search, hash }} />
  }

  const railItems: SubNavItem<ConnectionsMcpPage>[] = [
    { key: 'connections', label: i18nT('pages.connectionsPage.connections'), icon: <Plug size={16} /> },
    { key: 'mcp-servers', label: i18nT('nav.mcp_servers'), icon: <Server size={16} /> },
  ]

  return (
    <SettingsSubNav
      items={railItems}
      basePath={basePath}
      guideTargetPrefix="settings.sub.connections."
      railWidth={180}
      listLabel={i18nT('settings.tabs.connections.label')}
    >
      {active => {
        switch (active) {
          case 'connections':
            return (
              <>
                <PageHeading settingId="connections.connections">{i18nT('pages.connectionsPage.connections')}</PageHeading>
                <ErrorBoundary>
                  <Suspense fallback={<ContentSkeleton rows={6} />}>
                    {servicesPending ? <ContentSkeleton rows={6} /> : <ConnectionsPage servicesEnabled={servicesEnabled} />}
                    <McpSignInsSection />
                    <SettingsLearnMore doc="connections.md" />
                  </Suspense>
                </ErrorBoundary>
              </>
            )
          case 'mcp-servers':
            return (
              <>
                <PageHeading settingId="connections.mcp-servers">{i18nT('nav.mcp_servers')}</PageHeading>
                <ErrorBoundary>
                  <Suspense fallback={<ContentSkeleton rows={6} />}><McpPage embedded /></Suspense>
                </ErrorBoundary>
              </>
            )
          default:
            return null
        }
      }}
    </SettingsSubNav>
  )
}
